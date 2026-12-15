"""Checks for following a log line by line. Run with the others: python3 tests/test_agents.py"""
import io, json, os, tempfile, threading, time
from contextlib import contextmanager, ExitStack
from pathlib import Path
from unittest import mock

import agents, places
from test_agents import call, compact, finished, launch, lines_of, make_repo, text, transcript, use_root, user


def _transcript_pieces(at):
    prefix = [launch("fixture", at), {"type": "custom-title", "customTitle": "Fixture title"}, text("padding " * 100)]
    suffix = [call("Bash", "check", command="pytest"), {
        "type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "check", "content": "fixture", "is_error": True}]},
    }]
    return tuple(b"".join(compact(record).encode() + b"\n" for record in records) for records in (prefix, suffix))


class _TranscriptRead:
    def __init__(self, path, stop_at, fault=None):
        self.path, self.stop_at, self.fault = path, stop_at, fault
        self.seeks, self.errors = [], 0

    def interrupt(self, operation):
        if self.fault == operation:
            self.errors += 1
            raise OSError(f"transcript {operation} interrupted")

    def open(self, path, mode):
        if path != self.path or mode != "rb":
            return open(path, mode)
        self.interrupt("open")
        probe = self

        class Reader(io.BufferedReader):
            def seek(self, offset):
                probe.seeks.append(offset)
                if offset == probe.stop_at:
                    probe.interrupt("seek")
                return super().seek(offset)

            def read(self, size):
                if self.tell() == probe.stop_at:
                    probe.interrupt("read")
                return super().read(size)

        return Reader(io.FileIO(path))


@contextmanager
def _follow_fixture(reader):
    with mock.patch.object(agents, "PIECE", reader.stop_at), \
            mock.patch.object(agents, "open", reader.open, create=True), \
            mock.patch.object(agents, "_scan", side_effect=lambda *args: iter(())), \
            mock.patch.dict(agents._followed, clear=True), mock.patch.dict(agents._names, clear=True), \
            mock.patch.dict(agents._digests, clear=True):
        yield


def test_follow_retries_io_errors():
    at = 1_700_000_000
    prefix, suffix = _transcript_pieces(at)
    p, n = len(prefix), len(prefix) + len(suffix)
    assert (p, n) == (1171, 1439)
    for fault in ("read", "seek", "open"):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "fixture.jsonl"
            log.write_bytes(prefix + suffix)
            mtime = log.stat().st_mtime_ns
            reader = _TranscriptRead(log, p, fault)
            real, results = agents.follow, []

            def follow(path):
                result = real(path)
                results.append(result)
                return result

            with _follow_fixture(reader), mock.patch.object(agents, "follow", follow):
                incomplete = agents._cached(log)
                opened = fault != "open"
                assert reader.seeks == ([0, p] if opened else []) and reader.errors == 1
                assert agents._followed[log].offset == (p if opened else 0)
                assert log not in agents._digests, "an interrupted read cannot cache the prefix"
                title = "Fixture title" if opened else None
                assert results == [(None, False, title)]
                assert (incomplete["whole"], incomplete["tasks"], incomplete["trouble"], incomplete["title"]) == (False, [], False, title)

                reader.fault = None
                reader.seeks.clear()
                resumed = agents._cached(log)
                assert reader.seeks == ([p, n] if opened else [0, p, n])
                assert log.stat().st_mtime_ns == mtime
                assert (resumed["whole"], resumed["tasks"], resumed["trouble"], resumed["title"]) == (True, [at], True, "Fixture title")
                assert results[-1] == ([at], True, "Fixture title")
                reader.seeks.clear()
                assert agents._cached(log) is agents._digests[log][1] is resumed
                assert not reader.seeks and len(results) == 2


def test_follow_limit_boundaries():
    at = 1_700_000_000
    prefix, suffix = _transcript_pieces(at)
    p = len(prefix)
    for tail in (suffix, b""):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "fixture.jsonl"
            log.write_bytes(prefix + tail)
            n, mtime = len(prefix + tail), log.stat().st_mtime_ns
            reader = _TranscriptRead(log, p)
            real, results = agents.follow, []

            def follow(path):
                result = real(path)
                results.append(result)
                return result

            with _follow_fixture(reader), mock.patch.object(agents, "READ", p), mock.patch.object(agents, "follow", follow):
                incomplete = agents._cached(log)
                assert reader.seeks == [0] and agents._followed[log].offset == p
                assert results == [(None, False, "Fixture title")]
                assert (incomplete["whole"], incomplete["tasks"], incomplete["trouble"], incomplete["title"]) == (False, [], False, "Fixture title")
                assert log not in agents._digests

                reader.seeks.clear()
                resumed = agents._cached(log)
                assert reader.seeks == ([p, n] if tail else [p])
                assert log.stat().st_mtime_ns == mtime
                assert (resumed["whole"], resumed["tasks"], resumed["trouble"], resumed["title"]) == (True, [at], bool(tail), "Fixture title")
                assert agents._digests[log][1] is resumed


def test_aged_follow_retry():
    now = int(time.time())
    at = now - 60
    prefix, suffix = _transcript_pieces(at)
    p = len(prefix)
    old = now - 2 * agents.KEEP_SECONDS
    for next_step in ("finish", "unlist", "delete"):
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            root = Path(tmp)
            log = root / "projects" / "-x-app" / "aged.jsonl"
            log.parent.mkdir(parents=True)
            log.write_bytes(prefix + suffix)
            os.utime(log, (old, old))
            mtime = log.stat().st_mtime_ns
            codex_home = root / "codex"
            codex_home.mkdir()
            reader = _TranscriptRead(log, p, "read")
            rows = [{"sessionId": "aged", "cwd": tmp, "name": "x", "status": "idle", "pid": 1}]
            describe = agents.describe

            def describe_then_delete(agent, now, sessions, path, seen):
                row = describe(agent, now, sessions, path, seen)
                assert path == log and not seen["whole"]
                assert 0 < agents._followed[log].offset < log.stat().st_size
                log.unlink()
                return row

            stack.enter_context(_follow_fixture(reader))
            stack.enter_context(mock.patch.multiple(
                agents, PROJECTS=root / "projects", DATA=root, PLAN=root / "plan.json", HISTORY=root / "history.jsonl", _lookup=None,
            ))
            stack.enter_context(mock.patch.multiple(places, HISTORY=agents.HISTORY, _loaded=[False]))
            stack.enter_context(mock.patch.dict(os.environ, {"CODEX_HOME": str(codex_home)}))
            for cache in (agents._rooms, agents._labels, agents._known, agents.codex._cache):
                stack.enter_context(mock.patch.dict(cache, clear=True))
            stack.enter_context(mock.patch.object(agents, "listing", return_value=rows))
            stack.enter_context(mock.patch.object(agents, "session_info", return_value={"aged": {"nameSource": "derived"}}))
            stack.enter_context(mock.patch.object(agents, "coordinator", return_value=None))
            stack.enter_context(mock.patch.object(agents, "replaced", return_value=set()))
            stack.enter_context(mock.patch.object(agents, "recent_leads", return_value={}))
            if next_step == "delete":
                stack.enter_context(mock.patch.object(agents, "describe", describe_then_delete))

            def shown():
                state = agents.snapshot()
                return next(row for row in state["home"] + [a for room in state["rooms"] for a in room["agents"]] if row["id"] == "aged")

            if next_step == "delete":
                state = agents.snapshot()
                assert [a for room in state["rooms"] for a in room["agents"]] == [], "expected no desks in rooms after deletion"
                assert state["home"] == [], "expected no desks in home after deletion"
            else:
                first = shown()
                assert (first["state"], first["trouble"], first["name"]) == ("Idle", False, "Fixture title")
            assert reader.seeks == [0, p] and reader.errors == 1
            assert log not in agents._digests
            if next_step == "delete":
                assert log not in agents._followed, "deletion wins even for a listed incomplete checkpoint"
                continue
            assert log in agents._followed and agents._followed[log].offset == p, "the current refresh keeps the aged incomplete checkpoint"

            reader.fault = None
            reader.seeks.clear()
            if next_step == "unlist":
                rows.clear()
                agents.snapshot()
                assert not reader.seeks and log not in agents._digests
            else:
                second = shown()
                assert (second["state"], second["trouble"], second["name"]) == ("Waiting", True, "Fixture title")
                assert reader.seeks == [p, len(prefix + suffix)] and log.stat().st_mtime_ns == mtime
                assert agents._digests[log][1]["tasks"] == [at]
            assert log not in agents._followed


def test_an_agent_whose_command_still_runs_is_waiting():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        now = time.time()
        logs = {
            "cmd": [user("serve it"), launch("t1", now - 3600), launch("t2", now - 60), finished("t2"), text("started")],
            "done": [user("run it"), launch("t3", now - 60), finished("t3", "failed"), text("done")],
            "stop": [user("run it"), launch("t4", now - 60), call("TaskStop", "s1", task_id="t4"), text("stopped")],
            "old": [user("run it"), launch("t5", now - agents.WAIT_SECONDS - 60), text("left running")],
            "gone": [user("run it"), launch("t6", now - 60), text("closed")],
            "help": [user("look around")],
            "rest": [user("hi"), text("hello")],
        }
        for sid, records in logs.items():
            transcript(root, "-x-app", sid, records)
        helper = root / "projects" / "-x-app" / "help" / "subagents" / "agent-1.jsonl"
        helper.parent.mkdir(parents=True)
        helper.write_text(json.dumps(text("busy")) + "\n")
        agents.listing = lambda: [{"sessionId": sid, "cwd": "/x/app", "name": sid, "status": "idle", **({} if sid == "gone" else {"pid": 7})} for sid in logs]
        s = agents.snapshot()
        seen = {a["name"]: (a["state"], a["activity"]) for r in s["rooms"] for a in r["agents"]}
        seen.update({a["name"]: (a["state"], "home") for a in s["home"]})
        assert seen == {"cmd": ("Waiting", "Waiting on 1 background command"), "done": ("Idle", ""), "stop": ("Idle", ""), "old": ("Idle", ""),
                        "gone": ("Idle", ""), "help": ("Waiting", "Waiting on 1 helper"), "rest": ("Idle", "")}, seen
        cmd = next(a for a in s["rooms"][0]["agents"] if a["name"] == "cmd")
        assert cmd["since"] == int(now - 3600), "waiting since the oldest command still running"
        agents._counted.clear()
        agents.record(agents.HISTORY, s, s, s["now"] + 5)
        assert not lines_of(agents.HISTORY), "waiting is not time worked"


def test_a_command_started_long_ago_still_counts():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        now = time.time()
        log = root / "projects" / "-x-app" / "long.jsonl"
        log.parent.mkdir(parents=True)
        filler = (b'{"type":"progress","data":"' + b"c" * 1000 + b'"}\n') * 9500  # about 9.5 MB between the launch and the end
        log.write_bytes(compact(launch("t1", now - 3600)).encode() + b"\n" + filler + compact(text("still going")).encode() + b"\n")
        assert len(agents.follow(log)[0]) == 1, "a launch more than 8 MB back is still running"
        agents.listing = lambda: [{"sessionId": "long", "cwd": "/x/app", "name": "Long", "status": "idle", "pid": 7}]
        assert agents.snapshot()["rooms"][0]["agents"][0]["state"] == "Waiting"
        with log.open("ab") as f:
            f.write(compact(finished("t1")).encode() + b"\n")
        os.utime(log, (time.time() + 1,) * 2)
        assert agents.follow(log)[0] == [], "the next read drops it"
        log.write_bytes(compact(launch("t2", now - 60)).encode() + b"\n")
        assert len(agents.follow(log)[0]) == 1, "a log rewritten shorter is read again from its start"


def test_a_finish_is_read_where_claude_code_writes_it():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        now = time.time()
        notices = {
            "user": finished("user1"),
            "queue": {"type": "queue-operation", "operation": "enqueue", "content": finished("queue1")["message"]["content"]},
            "queued": {"type": "attachment", "attachment": {"type": "queued_command", "prompt": finished("queued1")["message"]["content"]}},
        }
        for name, notice in notices.items():
            transcript(root, "-x-app", name, [launch(f"{name}1", now - 60), notice])
            assert agents.follow(root / "projects" / "-x-app" / f"{name}.jsonl")[0] == [], name
        for name, said in {"bare": "<task-id>quoted1</task-id>", "whole": finished("quoted1")["message"]["content"]}.items():
            for content in (said, [{"type": "text", "text": said}]):
                quoted = {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "bquoted1", "content": content}]}}
                transcript(root, "-x-app", name, [launch("quoted1", now - 60), quoted])
                agents._followed.clear()
                assert len(agents.follow(root / "projects" / "-x-app" / f"{name}.jsonl")[0]) == 1, (name, "a tool result that quotes a notice is not a finish")


def test_a_failed_check_keeps_its_cue_after_large_replies():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        failed = {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "b1", "content": "x", "is_error": True}]}}
        transcript(root, "-x-app", "big", [call("Bash", "b1", command="pytest"), failed, *[text("x" * 500_000) for _ in range(20)]])
        log = root / "projects" / "-x-app" / "big.jsonl"
        assert agents.follow(log)[1] is True, "20 replies of 500 KB after the failed check do not clear it"
        assert agents._followed[log].offset == log.stat().st_size, "the next read starts where this one stopped"


def test_a_large_log_is_read_over_several_refreshes():
    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(agents, "PIECE", 1000), mock.patch.object(agents, "READ", 3000):
        root, now = use_root(tmp), time.time()
        failed = {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "b1", "content": "x", "is_error": True}]}}
        title = {"type": "custom-title", "customTitle": "Tidy the shop"}
        transcript(root, "-x-app", "long", [launch("t1", now - 60), call("Bash", "b1", command="pytest"), failed, title, *[text("x" * 300) for _ in range(60)]])
        log = root / "projects" / "-x-app" / "long.jsonl"
        size, at, seen = log.stat().st_size, [0], []
        os.utime(log, (now - 2 * agents.KEEP_SECONDS,) * 2)  # also when nobody has changed it for a day
        (root / "sessions" / "1.json").write_text(json.dumps({"sessionId": "long", "nameSource": "derived"}))
        agents.listing = lambda: [{"sessionId": "long", "cwd": str(tmp), "name": "x", "status": "idle", "pid": 1}]
        shown = lambda: next(a for s in [agents.snapshot()] for a in s["home"] + [a for r in s["rooms"] for a in r["agents"]])
        while at[-1] < size:
            a = shown()
            at.append(agents._followed[log].offset if log in agents._followed else size)  # forgotten once it is read
            seen.append((a["state"], a["trouble"], a["name"]))
            assert 0 < at[-1] - at[-2] <= 4000, at
            if len(at) == 3:  # its panel opens, which reads on once
                agents.detail("long")
                assert 0 < agents._followed[log].offset - at[-1] <= 4000, "the panel reads a piece of the log, not two"
                at.append(agents._followed[log].offset)
        a = shown()
        seen.append((a["state"], a["trouble"], a["name"]))
        assert min(b - a for a, b in zip(at, at[1:-1])) >= 3000, "every read but the last uses the whole limit"
        assert len(at) > 5 and set(seen[:-2]) == {("Idle", False, "Tidy the shop")}, seen  # both were in the first read, but a later line could end or fix them
        assert seen[-1] == ("Waiting", True, "Tidy the shop"), "read to its end, though the log did not change"
        with mock.patch.object(agents, "follow", side_effect=AssertionError("read again")):
            assert shown()["trouble"], "then the digest is kept"


def test_a_refresh_that_reaches_the_limit_and_the_end_at_once_is_unfinished():
    with tempfile.TemporaryDirectory() as tmp:
        root, now = use_root(tmp), time.time()
        failed = {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "b1", "content": "x", "is_error": True}]}}
        transcript(root, "-x-app", "edge", [launch("t1", now - 60), call("Bash", "b1", command="pytest"), failed])
        log = root / "projects" / "-x-app" / "edge.jsonl"
        agents.listing = lambda: [{"sessionId": "edge", "cwd": str(tmp), "name": "edge", "status": "idle", "pid": 1}]
        shown = lambda: next(a for s in [agents.snapshot()] for a in s["home"] + [a for r in s["rooms"] for a in r["agents"]])
        with mock.patch.object(agents, "READ", log.stat().st_size):  # the first read reaches the limit on the last byte
            first = shown()
            assert agents._followed[log].offset == log.stat().st_size, "the whole log was read"
            assert (first["state"], first["trouble"]) == ("Idle", False), "a read that stops at the limit cannot know it reached the end"
            second = shown()
            assert (second["state"], second["trouble"]) == ("Waiting", True), "the next refresh finds nothing more"


def test_a_long_log_keeps_its_place_when_its_digest_is_dropped():
    starts, pieces = [], agents._pieces

    def counted(path, state, *limit):
        if path == log and not state.offset:
            starts.append(path)
        yield from pieces(path, state, *limit)

    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(agents, "PIECE", 1000), mock.patch.object(agents, "READ", 3000), \
            mock.patch.object(agents, "KEPT", 1), mock.patch.object(agents, "_pieces", counted):  # two logs and a cache of one: each refresh drops a digest
        root, now = use_root(tmp), time.time()
        failed = {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "b1", "content": "x", "is_error": True}]}}
        transcript(root, "-x-app", "long", [launch("t1", now - 60), call("Bash", "b1", command="pytest"), failed, *[text("x" * 300) for _ in range(60)]])
        transcript(root, "-x-app", "small", [text("hi")])
        log = root / "projects" / "-x-app" / "long.jsonl"
        for name in ("long", "small"):
            os.utime(root / "projects" / "-x-app" / f"{name}.jsonl", (now - 2 * agents.KEEP_SECONDS,) * 2)  # nobody has changed them for a day
        agents.listing = lambda: [{"sessionId": s, "cwd": str(tmp), "name": s, "status": "idle", "pid": 1} for s in ("long", "small")]
        states = []
        for _ in range(20):
            s = agents.snapshot()
            states.append(next(a for a in s["home"] + [a for r in s["rooms"] for a in r["agents"]] if a["name"] == "long")["state"])
        assert "Waiting" in states and set(states[states.index("Waiting"):]) == {"Waiting"}, states
        assert len(starts) == 1, f"read from its start {len(starts)} times"


def test_a_log_read_halfway_goes_on_after_a_missed_listing():
    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(agents, "PIECE", 1000), mock.patch.object(agents, "READ", 3000):
        root = use_root(tmp)
        transcript(root, "-x-app", "half", [text("x" * 300) for _ in range(60)])
        log = root / "projects" / "-x-app" / "half.jsonl"
        listed = lambda: [{"sessionId": "half", "cwd": str(tmp), "name": "half", "status": "idle", "pid": 1}]
        agents.listing = listed
        agents.snapshot()
        at = agents._followed[log].offset
        assert 0 < at < log.stat().st_size, at
        os.utime(log, (time.time() - 2 * agents.KEEP_SECONDS,) * 2)
        agents.listing = lambda: []  # one listing without it, while its log is a day old
        agents.snapshot()
        agents.listing = listed
        agents.snapshot()
        assert log in agents._followed and agents._followed[log].offset > at, "it goes on from where it stopped"


def test_only_the_newest_unanswered_checks_wait_for_a_result():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        log = root / "projects" / "-x-app" / "many.jsonl"
        answer = lambda id, error: {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": id, "content": "x", "is_error": error}]}}
        checks = [call("Bash", f"b{i}", command="pytest") for i in range(200)]
        transcript(root, "-x-app", "many", [call("Bash", "b199", command="pytest"), *checks])  # the newest has the id of the oldest
        agents.follow(log)
        assert len(agents._followed[log].waiting) <= 50, len(agents._followed[log].waiting)
        with log.open("a") as f:
            f.write(compact(answer("b199", True)) + "\n" + json.dumps(answer("b198", False)) + "\n")
        assert agents.follow(log)[1] is True, "the result of the newest check counts, and an older one does not replace it"
        assert not {"b198", "b199"} & agents._followed[log].waiting.keys(), "a result is found with and without a space after its key"


def test_odd_ids_of_checks_do_not_stop_a_read():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        failed = lambda id: {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": id, "content": "x", "is_error": True}]}}
        for n, id in enumerate(("b" * 300, "caf\u00e9", "")):
            log = root / "projects" / "-x-app" / f"{n}.jsonl"
            transcript(root, "-x-app", str(n), [])
            log.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in (call("Bash", "\\", command="pytest"), call("Bash", id, command="pytest"), failed(id))), encoding="utf-8")
            assert agents.follow(log)[1] is True, id
        transcript(root, "-x-app", "half", [call("Bash", "\ud800", command="pytest"), text("on"), call("Bash", "b1", command="pytest"), failed("b1")])
        assert agents.follow(root / "projects" / "-x-app" / "half.jsonl")[1] is True, "an id that is no text does not stop the read"


def test_a_read_of_one_log_holds_up_nothing_else():
    reading, go_on, pieces = threading.Event(), threading.Event(), agents._pieces

    def held(path, state, *limit):  # holds the first read of the large log until the others are done
        if path == large:
            reading.set()
            go_on.wait(60)
        yield from pieces(path, state, *limit)

    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(agents, "_pieces", held):
        root = use_root(tmp)
        folder, done, first = make_repo(tmp, "alpha"), [], []
        large, small = (root / "projects" / "-x-app" / f"{name}.jsonl" for name in ("large", "small"))
        for log in (large, small):
            transcript(root, "-x-app", log.stem, [launch("t1", time.time() - 60)])
        agents.listing = lambda: []
        reader = threading.Thread(target=lambda: first.append(len(agents.follow(large)[0])), daemon=True)
        reader.start()
        try:
            assert reading.wait(30), "the large log is being read"
            for work in (lambda: agents.label(str(folder)), lambda: len(agents.follow(small)[0]), lambda: len(agents.snapshot()["rooms"])):
                worker = threading.Thread(target=lambda: done.append(work()), daemon=True)
                worker.start()
                worker.join(30)
            assert done == ["alpha", 1, 0] and not first, "a name lookup, a read of another log and the pruning do not wait for it"
        finally:
            go_on.set()
            reader.join(30)
        assert first == [1], "and the read itself ends well"


def test_a_read_that_waited_for_another_does_not_start_over():
    class Late:  # another thread reads on between the call and its turn
        def __enter__(self):
            state.lock = threading.Lock()
            with log.open("a") as f:
                f.write(compact(launch("t2", now - 30)) + "\n")
            agents.follow(log)

        def __exit__(self, *_):
            pass

    with tempfile.TemporaryDirectory() as tmp:
        root, now = use_root(tmp), time.time()
        transcript(root, "-x-app", "s1", [launch("t1", now - 60)])
        log = root / "projects" / "-x-app" / "s1.jsonl"
        agents.follow(log)
        state = agents._followed[log]
        state.lock = Late()
        with mock.patch.object(state, "reset") as reset:
            assert len(agents.follow(log)[0]) == 2
        assert not reset.called, "the log grew, so it was not rewritten"


def test_a_missing_log_leaves_no_state():
    with tempfile.TemporaryDirectory() as tmp:
        gone = Path(tmp) / "gone.jsonl"
        assert agents.follow(gone) == ([], False, None) and gone not in agents._followed


def test_a_log_nobody_has_changed_for_a_day_is_forgotten():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        transcript(root, "-x-app", "old", [call("Bash", "b1", command="x")])
        log = root / "projects" / "-x-app" / "old.jsonl"
        agents.follow(log)
        assert log in agents._followed
        os.utime(log, (time.time() - agents.KEEP_SECONDS - 60,) * 2)
        agents.listing = lambda: []
        agents.snapshot()
        assert log not in agents._followed


def test_a_long_whole_log_nobody_lists_for_a_day_keeps_its_place():
    starts, results = [], []
    pieces, real = agents._pieces, agents.follow

    def counted(path, state, *limit):
        if path == log and not state.offset:
            starts.append(path)
        yield from pieces(path, state, *limit)

    def follow(path):
        result = real(path)
        if path == log:
            results.append(result)
        return result

    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(agents, "PIECE", 1000), mock.patch.object(agents, "READ", 3000), \
            mock.patch.object(agents, "_pieces", counted), mock.patch.object(agents, "follow", follow):
        root, now = use_root(tmp), time.time()
        transcript(root, "-x-app", "long", [launch("t1", now - 60), call("Bash", "b1", command="pytest"), *[text("x" * 300) for _ in range(60)]])
        log = root / "projects" / "-x-app" / "long.jsonl"
        listed = lambda: [{"sessionId": "long", "cwd": str(tmp), "name": "long", "status": "idle", "pid": 1}]
        shown = lambda: next(a for s in [agents.snapshot()] for a in s["home"] + [a for r in s["rooms"] for a in r["agents"]])["state"]
        agents.listing = listed
        for _ in range(20):
            agents.snapshot()
        commands, _, _ = results[-1]
        assert commands is not None
        assert agents._followed[log].offset == log.stat().st_size >= agents.READ
        os.utime(log, (time.time() - 2 * agents.KEEP_SECONDS,) * 2)
        agents.listing = lambda: []
        agents.snapshot()
        assert log in agents._followed, "a long log keeps its place: a read from its start would take refreshes"
        starts.clear()
        agents.listing = listed
        assert shown() == "Waiting", "listed again, it shows its running command at once"
        assert not starts, "listed again, it is not read from its start"


def test_completed_large_checkpoints_are_capped_at_128():
    with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(agents._followed, clear=True):
        root = use_root(tmp)
        paths = []
        for n in range(129):
            log = root / "projects" / f"{n}.jsonl"
            log.touch()
            state = agents._followed[log] = agents._Followed()
            state.offset, state.whole = agents.READ, True
            paths.append(log)
        with mock.patch.object(agents, "listing", return_value=agents._Listing()):
            agents.snapshot()
        assert list(agents._followed) == paths[1:], f"expected 128 checkpoints, got {len(agents._followed)}"
        assert agents.FOLLOWED_LIMIT == 128


def _panel_read_during_pruning(reopen):
    at = 1_700_000_000
    prefix, suffix = _transcript_pieces(at)
    limit, eof = len(prefix), len(prefix) + len(suffix)
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        paths = [root / "projects" / f"{n}.jsonl" for n in range(129)]
        old, target, trigger = paths[:3]
        reader = _TranscriptRead(target, limit)
        hits, errors = [], []
        modified = agents.modified
        started = False

        def read_panel(path):
            nonlocal started
            if path == trigger and not started:
                started = True
                hits.append(agents._cached(target, panel=True)["whole"])
            return modified(path)

        def refresh():
            try:
                agents.snapshot()
            except BaseException as error:
                errors.append(error)

        with _follow_fixture(reader), mock.patch.object(agents, "READ", limit), \
                mock.patch.object(agents, "listing", return_value=agents._Listing()):
            for path in paths:
                path.write_bytes(prefix + suffix)
                assert agents._cached(path, panel=True)["whole"] is False
                if path != target or reopen:
                    assert agents._cached(path, panel=True)["whole"] is True
            assert agents._cached(old)["whole"] is True
            oldest, warm = agents._followed[old], agents._digests[old]
            if reopen:
                with target.open("ab") as f:
                    f.write(prefix)
            assert target not in agents._digests
            reader.seeks.clear()
            with mock.patch.object(agents, "modified", read_panel):
                worker = threading.Thread(target=refresh, daemon=True)
                worker.start()
                worker.join(30)
                assert not worker.is_alive(), "checkpoint pruning must allow a panel read during metadata lookup"
                if errors:
                    raise errors[0]

            assert hits == [not reopen]
            assert reader.seeks[:1] == [eof if reopen else limit], reader.seeks
            assert agents._followed[target].offset == eof + (limit if reopen else 0)
            assert all(not state.lock.locked() for state in (*agents._followed.values(), oldest))
            completed = sum(state.whole and state.offset >= limit for state in agents._followed.values())
            assert completed == 128, f"expected 128 completed checkpoints, got {completed}"
            if reopen:
                assert list(agents._followed) == paths
                assert agents._followed[old] is oldest and agents._digests[old] is warm
                reader.seeks.clear()
                resumed = agents._cached(target, panel=True)
                assert reader.seeks == [eof + limit], reader.seeks
                assert (resumed["whole"], resumed["tasks"], resumed["trouble"]) == (True, [at], True)
            else:
                assert list(agents._followed) == paths[1:]
                assert old not in agents._digests


def test_panel_completes_during_pruning():
    _panel_read_during_pruning(reopen=False)


def test_panel_reopens_during_pruning():
    _panel_read_during_pruning(reopen=True)


def _checkpoint_listing(folder, *paths):
    rows = agents._Listing()
    for path in paths:
        sid = path.stem
        rows.logs[sid] = path
        rows.append({"sessionId": sid, "cwd": folder, "name": sid, "status": "idle", "pid": 1})
    return rows


def test_relisting_protects_the_oldest_large_checkpoint():
    with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(agents._followed, clear=True), \
            mock.patch.dict(agents._digests, clear=True), mock.patch.object(agents, "FOLLOWED_LIMIT", 3):
        root = use_root(tmp)
        locked, relisted, partial, forgotten, newest = paths = [
            root / "projects" / f"{name}.jsonl" for name in ("locked", "relisted", "partial", "forgotten", "newest")
        ]
        for log in paths:
            log.touch()
            state = agents._followed[log] = agents._Followed()
            state.offset, state.whole = agents.READ, log != partial
        old = int(time.time()) - 2 * agents.KEEP_SECONDS
        os.utime(relisted, (old, old))
        agents._digests[relisted] = (old, {**agents.EMPTY, "whole": True})

        with mock.patch.object(agents, "listing", side_effect=agents.Pending):
            try:
                agents.snapshot()
            except agents.Pending:
                pass
            else:
                raise AssertionError("the listing should have failed")
        assert list(agents._followed) == paths, "a failed listing must leave recency and checkpoints intact"
        with mock.patch.object(agents, "listing", return_value=None):
            agents.snapshot()
        assert list(agents._followed) == paths, "an absent listing must leave recency and checkpoints intact"

        with agents._followed[locked].lock, mock.patch.object(agents, "listing", return_value=_checkpoint_listing(tmp, relisted)):
            agents.snapshot()
        assert locked in agents._followed, "a reader holds this checkpoint"
        assert partial in agents._followed, "an incomplete read must keep its checkpoint"
        assert forgotten not in agents._followed, "the first eligible unlisted checkpoint should be evicted"
        assert list(agents._followed) == [locked, partial, newest, relisted]


def _return_after_checkpoint_eviction(changed):
    at = int(time.time()) - 60
    prefix, suffix = _transcript_pieces(at)
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        log, neighbor, newcomer = (root / "projects" / f"{name}.jsonl" for name in ("returning", "neighbor", "newcomer"))
        for path in (log, neighbor, newcomer):
            path.write_bytes(prefix + suffix)
        mtime = log.stat().st_mtime
        reader, other = (_TranscriptRead(path, len(prefix)) for path in (log, neighbor))

        def counted_open(path, mode):
            return (other if path == neighbor else reader).open(path, mode)

        with _follow_fixture(reader), mock.patch.object(agents, "open", counted_open), \
                mock.patch.object(agents, "READ", len(prefix)), mock.patch.object(agents, "FOLLOWED_LIMIT", 2), \
                mock.patch.object(agents, "listing", return_value=_checkpoint_listing(tmp, log, neighbor)) as listing:
            agents.snapshot()
            agents.snapshot()
            assert agents._digests[log][0] == mtime
            warm = agents._digests[log][1]
            assert (warm["whole"], warm["tasks"], warm["trouble"]) == (True, [at], True)
            neighbor_offset = agents._followed[neighbor].offset

            listing.return_value = _checkpoint_listing(tmp, newcomer, neighbor)
            agents.snapshot()
            agents.snapshot()
            checkpoint, cached = log in agents._followed, log in agents._digests
            assert agents._followed[neighbor].offset == neighbor_offset

            for path in (neighbor, log) if changed else (neighbor,):
                with path.open("ab") as f:
                    f.write(compact(finished("fixture")).encode() + b"\n")
                newer = path.stat().st_mtime + 2
                os.utime(path, (newer, newer))
            if not changed:
                assert log.stat().st_mtime == mtime

            reader.seeks.clear()
            other.seeks.clear()
            listing.return_value = _checkpoint_listing(tmp, log, neighbor)
            agents.snapshot()
            assert reader.seeks[:1] == [0], f"expected a seek to byte zero, got {reader.seeks}"
            assert other.seeks[:1] == [neighbor_offset], other.seeks
            assert not checkpoint and not cached, "eviction must remove the checkpoint and its digest together"
            agents.snapshot()
            restored = agents._digests[log][1]
            assert (restored["whole"], restored["tasks"], restored["trouble"]) == (True, [] if changed else [at], True)
            assert agents._followed[neighbor].offset == neighbor.stat().st_size


def test_an_evicted_unchanged_log_reads_from_byte_zero():
    _return_after_checkpoint_eviction(changed=False)


def test_an_evicted_changed_log_reads_from_byte_zero():
    _return_after_checkpoint_eviction(changed=True)


def test_a_half_read_log_that_is_deleted_is_forgotten_on_the_next_refresh():
    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(agents, "PIECE", 1000), mock.patch.object(agents, "READ", 3000):
        root = use_root(tmp)
        transcript(root, "-x-app", "half", [text("x" * 300) for _ in range(60)])
        log = root / "projects" / "-x-app" / "half.jsonl"
        commands, _, _ = agents.follow(log)
        assert commands is None
        assert 0 < agents._followed[log].offset < log.stat().st_size
        log.unlink()
        agents.listing = lambda: []
        agents.snapshot()
        assert log not in agents._followed, "a deleted log is forgotten, also when it was not read to its end"


def test_a_second_reader_cannot_mark_a_half_read_digest_whole():
    at = 1_700_000_000
    prefix, suffix = _transcript_pieces(at)
    with tempfile.TemporaryDirectory() as tmp:
        log = Path(tmp) / "race.jsonl"
        log.write_bytes(prefix + suffix)
        reader = _TranscriptRead(log, len(prefix))
        real = agents.follow

        def finish_before_digest(path):
            first = real(path)
            assert first[0] is None
            assert not agents._followed[path].lock.locked()
            second = real(path)
            assert second == ([at], True, "Fixture title")
            return first

        with _follow_fixture(reader), mock.patch.object(agents, "READ", len(prefix)):
            with mock.patch.object(agents, "follow", side_effect=finish_before_digest) as follow:
                incomplete = agents._cached(log)
            follow.assert_called_once_with(log)
            assert log not in agents._digests, "the later completion cannot cache the first incomplete digest"
            assert (incomplete["whole"], incomplete["tasks"], incomplete["trouble"], incomplete["title"]) == (False, [], False, "Fixture title")
            resumed = agents._cached(log)
            assert (resumed["whole"], resumed["tasks"], resumed["trouble"], resumed["title"]) == (True, [at], True, "Fixture title")
            assert agents._cached(log) is agents._digests[log][1] is resumed


def test_a_notice_the_agent_quotes_does_not_finish_a_command():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        now = time.time()
        transcript(root, "-x-app", "quote", [launch("t1", now - 60), text("<task-notification>\n<task-id>t1</task-id>\n</task-notification>")])
        assert len(agents.follow(root / "projects" / "-x-app" / "quote.jsonl")[0]) == 1, "a notice in the agent's own reply is a quote"


def test_a_log_is_followed_line_by_line():
    with tempfile.TemporaryDirectory() as tmp:
        log = Path(tmp) / "f.jsonl"
        log.write_bytes(b"a\n" + b"x" * 100 + b"\n" + b"b\n" + b"half")
        state = agents._Followed()
        with mock.patch.object(agents, "PIECE", 64):
            got = b"".join(agents._pieces(log, state))
            assert b"a\n" in got and b"b\n" in got and b"half" not in got, "a line over the piece is read whole, a half line waits"
            assert state.offset == len(b"a\n" + b"x" * 100 + b"\n" + b"b\n")
            with log.open("ab") as f:
                f.write(b"-end\n")
            assert b"".join(agents._pieces(log, state)) == b"half-end\n"


def test_a_line_up_to_the_limit_is_read_whole_and_once():
    import io

    class Counting(io.BufferedReader):
        def read(self, *a):
            data = super().read(*a)
            amounts.append(len(data))
            return data

        def readline(self, *a):
            data = super().readline(*a)
            amounts.append(len(data))
            return data

    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(agents, "PIECE", 64), mock.patch.object(agents, "LINE_LIMIT", 200), \
            mock.patch.object(agents, "open", lambda path, mode: Counting(io.FileIO(path)), create=True):
        log, amounts = Path(tmp) / "f.jsonl", []

        def pieces(data, *limit):
            log.write_bytes(data)
            amounts.clear()
            return list(agents._pieces(log, agents._Followed(), *limit))
        longest = b"x" * 199 + b"\n"
        assert pieces(longest) == [longest], "a line of exactly the limit is read"
        assert sum(amounts) == 200, f"its bytes are read once, not {sum(amounts)}"
        assert b"".join(pieces(b"x" * 200 + b"\nnext\n")).endswith(b"\nnext\n"), "the lines after a longer one are read"
        assert longest not in pieces(b"x" + longest), "a line over the limit is not"
        assert pieces(longest[:-1]) == [], "a line without its end waits"
        assert pieces(longest, 10) == [longest], "a line that is begun is finished, even with little of the limit left"
        assert pieces(longest + b"next\n", 10) == [longest], "and nothing is read after it"
