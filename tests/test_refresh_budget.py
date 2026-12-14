"""Combined refresh budgets and reader clock isolation."""
import contextlib
import os
from pathlib import Path
import threading
import time
from types import SimpleNamespace
from unittest import mock

import agents
import common
import places
import test_agents
import test_codex
from test_refresh_availability import Gate, claude_log, first_state, keyed, log, refreshing, rooms, studio


_REAL_METADATA = object()


def join_worker(worker):
    if worker.ident is not None:
        worker.join(3)
        assert not worker.is_alive(), worker


@contextlib.contextmanager
def reader_clock(held, deadline, waits, missed_gates):
    role = threading.local()
    worker_role = object()
    owned = []

    def monotonic():
        return time.monotonic() if getattr(role, "value", None) in (None, _REAL_METADATA) else 0.0

    def completion():
        tag = getattr(role, "value", None)
        if tag in (None, _REAL_METADATA, worker_role):
            return threading.Event()
        caller = threading.current_thread()
        gate = held.get(tag)

        class Completion(threading.Event):
            def wait(self, timeout=None):
                if threading.current_thread() is caller:
                    # Give the fixture worker time to start before spending the real completion wait.
                    if gate is not None and not gate.entered.wait(max(0, deadline - time.monotonic())):
                        missed_gates.append(tag)
                    waits.append((tag, timeout))
                return super().wait(timeout)

        return Completion()

    def worker(*, target, daemon):
        tag = getattr(role, "value", None)
        if tag is None or tag is worker_role:
            return threading.Thread(target=target, daemon=daemon)

        def run():
            previous = getattr(role, "value", None)
            role.value = worker_role
            try:
                target()
            finally:
                role.value = previous

        thread = threading.Thread(target=target if tag is _REAL_METADATA else run, daemon=daemon)
        owned.append(thread)
        cleanup.callback(join_worker, thread)
        return thread

    def tracked(tag, original, key, read, seconds):
        previous = getattr(role, "value", None)
        role.value = tag
        try:
            return original(key, read, seconds)
        finally:
            role.value = previous

    with mock.patch.multiple(
        common, time=SimpleNamespace(monotonic=monotonic),
        threading=SimpleNamespace(Lock=threading.Lock, Event=completion, Thread=worker),
    ), contextlib.ExitStack() as cleanup:
        yield tracked, owned


def test_reader_clock():
    abandoned, overlap, fresh, pending = (common.Reads(1) for _ in range(4))
    old, active, late = Gate(), Gate(), Gate()
    waits, missed_gates = [], []
    samples, outcome = {}, []
    events, untagged = [], []
    sentinel = object()

    def drained():
        assert all(not pool.live for pool in (abandoned, overlap, fresh, pending))

    with contextlib.ExitStack() as recording, contextlib.ExitStack() as cleanup:
        cleanup.callback(drained)
        tracked, owned = cleanup.enter_context(reader_clock({}, None, waits, missed_gates))
        untagged_cleanup = cleanup.enter_context(contextlib.ExitStack())
        monotonic = common.time.monotonic
        make_event, make_thread = common.threading.Event, common.threading.Thread

        def record():
            stamp = monotonic()
            samples.setdefault(threading.current_thread(), []).append(stamp)
            return stamp

        def event():
            ready = make_event()
            events.append(ready)
            return ready

        def worker(*, target, daemon):
            thread = make_thread(target=target, daemon=daemon)
            if thread not in owned:
                untagged.append(thread)
                untagged_cleanup.callback(join_worker, thread)
            return thread

        def read_active():
            active.hold()
            return sentinel

        def call_active():
            try:
                outcome.append(tracked("active", overlap.observe, "active", read_active, 5))
            except BaseException as error:
                outcome.append(error)

        def expect_pending(observe):
            try:
                observe()
            except common.Pending:
                return
            raise AssertionError("held read returned before release")

        caller = threading.current_thread()
        tagged_caller = threading.Thread(target=call_active, daemon=True)
        recording.enter_context(mock.patch.object(common.time, "monotonic", record))
        recording.enter_context(mock.patch.multiple(common.threading, Event=event, Thread=worker))
        try:
            expect_pending(lambda: abandoned.observe("old", old.hold, 0))
            assert old.entered.wait(3) and abandoned.live == {"old"}
            tagged_caller.start()
            assert active.entered.wait(3) and overlap.live == {"active"}

            lower = time.monotonic()
            old.release.set()
            old_worker, = old.threads
            join_worker(old_worker)
            upper = time.monotonic()
            stamps = samples[old_worker]
            assert len(stamps) == 1 and 0 < lower <= stamps[0] <= upper, (
                f"old completion: {stamps} outside [{lower}, {upper}]")

            start = len(samples[caller])
            lower = time.monotonic()
            fresh_worker = fresh.observe("fresh", threading.current_thread, 3)
            upper = time.monotonic()
            caller_samples = samples[caller][start:]
            worker_samples = samples[fresh_worker]
            assert len(caller_samples) == 2 and all(lower <= stamp <= upper for stamp in caller_samples)
            assert len(worker_samples) == 1 and lower <= worker_samples[0] <= upper
            assert untagged == [old_worker, fresh_worker]
            assert all(type(thread) is threading.Thread and thread not in owned for thread in untagged)
            assert type(events[0]) is type(events[2]) is threading.Event
            assert tagged_caller.is_alive() and not outcome and not active.returned.is_set()

            active.release.set()
            join_worker(tagged_caller)
            join_worker(active.threads[0])

            start = len(samples[caller])
            expect_pending(lambda: tracked("late", pending.observe, "late", late.hold, 0))
            caller_samples = samples[caller][start:]
            assert late.entered.wait(3) and pending.live == {"late"}
            late.release.set()
            join_worker(late.threads[0])

            for tag, readings, gate in (("active", samples[tagged_caller], active),
                                         ("late", caller_samples, late)):
                assert readings == [0.0, 0.0], f"tagged {tag} caller samples: {readings}"
                worker_samples = samples[gate.threads[0]]
                assert worker_samples == [0.0], f"tagged {tag} worker samples: {worker_samples}"
            assert owned == active.threads + late.threads
            assert waits == [("active", 5), ("late", 0)] and not missed_gates
            lower = time.monotonic()
            restored = monotonic()
            assert 0 < lower <= restored <= time.monotonic(), restored
            result, = outcome
            if isinstance(result, BaseException):
                raise result
            assert result is sentinel
        finally:
            for gate in (old, active, late):
                gate.release.set()
            join_worker(tagged_caller)


def test_combined_budget():
    clock = mock.Mock(wraps=time)
    clock.time.return_value = test_agents.NOON
    with studio() as (root, home, run, get), mock.patch.object(agents, "time", clock):
        test_codex.BASE = test_agents.NOON - 10
        cwd = test_agents.make_repo(root, "coding")
        log(home, "desk", cwd, message="Desk report complete")
        for i in range(47):
            log(home, f"extra-{i}", cwd)
        configs = []
        for i in range(6):
            project = test_agents.make_repo(root, f"seat-{i}")
            claude_log(root, run, project, [test_agents.text("Ready")], sid=f"claude-{i}")
            configs.append(project / ".git/config")
        for i in range(3):
            project = test_agents.make_repo(root, f"usage-{i}")
            sid = f"usage-{i}"
            test_agents.transcript(root, "usage", sid, [{
                "type": "assistant", "sessionId": sid, "cwd": str(project),
                "timestamp": test_codex.iso(i + 1),
                "message": {"id": sid, "usage": {"input_tokens": 99, "output_tokens": 1}},
            }])
            os.utime(agents.PROJECTS / "usage" / (sid + ".jsonl"), (test_agents.NOON,) * 2)
            configs.append(project / ".git/config")

        discover, metadata = agents._discovery_reads.observe, places._reads.observe
        held = {"seat": Gate(), "usage": Gate()}
        observations, exhausted, waits = [], [], []
        missed_gates = []
        elapsed = 0.0

        def observe(key, read, seconds):
            nonlocal elapsed
            fn, args = key
            scope = places._scope.get()
            if scope is not None and scope.end is not None and elapsed >= scope.end:
                exhausted.append((fn.__name__, args, seconds, elapsed, scope.end))
            config = Path(args[0]) / ".git/config" if fn is places._repository else None
            if config not in configs:
                return tracked(_REAL_METADATA, metadata, key, read, seconds)
            group = "seat" if configs.index(config) < 6 else "usage"
            observations.append((group, scope, scope.seconds, seconds))
            elapsed += seconds
            if sum(tag == group for tag, *_ in observations) != (5 if group == "seat" else 2):
                raise agents.Pending

            def blocked():
                held[group].hold()
                return read()

            return tracked(group, metadata, key, blocked, seconds)

        place_clock = SimpleNamespace(time=lambda: test_agents.NOON, monotonic=lambda: elapsed)
        with mock.patch.object(places, "time", place_clock), \
                mock.patch.object(places._reads, "observe", observe), \
                mock.patch.object(agents._discovery_reads, "observe", side_effect=lambda *args: tracked(
                    "claude", discover, *args)) as discovery:
            deadline = time.monotonic() + 5
            with reader_clock(held, deadline, waits, missed_gates) as (tracked, _), refreshing():
                try:
                    state = first_state(get, deadline)
                    discovery.assert_called_once_with("claude", mock.ANY, 1)
                    actual_waits = [(tag, round(seconds, 12) if seconds is not None else None)
                                    for tag, seconds in waits]
                    assert actual_waits[:1] == [("claude", 1)], f"discovery wait: {actual_waits}"
                    assert run.call_count == 1, f"command count: {run.call_args_list}"
                    assert run.call_args.args[0] == ["/x/claude", "agents", "--json"], f"command: {run.call_args}"
                    assert run.call_args.kwargs["timeout"] == 20, f"command timeout: {run.call_args}"
                    seat_scopes = {(scope, budget) for tag, scope, budget, _ in observations if tag == "seat"}
                    usage_scopes = {(scope, budget) for tag, scope, budget, _ in observations if tag == "usage"}
                    assert (len(seat_scopes) == len(usage_scopes) == 1
                            and next(iter(seat_scopes))[0] is not next(iter(usage_scopes))[0]
                            and {budget for _, budget in seat_scopes} == {2}
                            and {budget for _, budget in usage_scopes} == {.5}), (
                        f"metadata scopes: seat={seat_scopes}, usage={usage_scopes}")
                    grants = [(tag, round(seconds, 12)) for tag, _, _, seconds in observations]
                    assert grants == [("seat", .4)] * 5 + [("usage", .4), ("usage", .1)], f"grant trace: {grants}"
                    assert actual_waits[1:] == [("seat", .4), ("usage", .1)], f"metadata waits: {actual_waits}"
                    assert not exhausted, f"exhausted dispatches: {exhausted}"
                    assert not missed_gates, f"gate-entry watchdog expired: {missed_gates}"
                    for group, gate in held.items():
                        assert gate.entered.is_set(), f"{group} gate was not reached before first keyed state"
                        assert not gate.release.is_set() and not gate.returned.is_set(), group
                    assert set(rooms(state)) == {"desk"} | {f"extra-{i}" for i in range(47)} | {f"claude-{i}" for i in range(6)}
                    assert state["tokens"]["total"] == 300
                    assert sum(len(room["agents"]) for room in state["rooms"]) == 54
                    message = keyed(get, "agent/desk.json", deadline)["message"]
                    assert message == "Desk report complete", f"desk reply: {message!r}"
                    neighbor = keyed(get, "agent/extra-0.json", deadline)["message"]
                    assert neighbor == "Ready", f"extra-0 reply: {neighbor!r}"
                    for group, gate in held.items():
                        assert gate.entered.is_set() and not gate.release.is_set() and not gate.returned.is_set(), group
                        assert len(gate.threads) == 1 and gate.threads[0].is_alive(), group
                    assert time.monotonic() <= deadline
                finally:
                    for gate in held.values():
                        gate.release.set()
