"""Warm interruption checks through the keyed studio and its poller."""
import contextlib
import copy
import io
import json
import os
import threading
import time
from pathlib import Path
from unittest import mock

import agents
import helpers
import places
import test_refresh_availability as f


TIMEOUT = "Claude Code’s projects folder is slow to open. Showing the last available Claude Code desks."


def test_warm_discovery():
    with f.studio() as (root, home, run, get):
        folder = f.test_agents.make_repo(root, "garden")
        f.claude_log(root, run, folder, [f.test_agents.text("Saved Claude reply")])
        f.log(home, "desk", folder, "Original Codex reply")
        f.board.refresh()
        old_now = f.first_state(get, time.monotonic() + 5)["now"]
        gate = f.Gate()
        with f.gates(directory=gate):
            for i, reply in enumerate(("Revised reply", "A third Codex reply"), 1):
                path = f.log(home, "desk", folder, reply)
                os.utime(path, (f.test_codex.BASE + i, f.test_codex.BASE + i))
                f.log(home, "new", folder, "New desk reply")
                deadline = time.monotonic() + 5
                worker = threading.Thread(target=f.board.refresh)
                worker.start()
                try:
                    assert gate.entered.wait(2)
                    worker.join(max(0, deadline - time.monotonic()))
                    assert not worker.is_alive()
                    state = f.keyed(get, "state.json", deadline)
                    assert old_now < state["now"], "warm discovery froze the keyed state"
                    assert state["claudePending"] is True and state["error"] == TIMEOUT
                    for sid, message in (("desk", reply), ("new", "New desk reply"),
                                         ("claude-desk", "Saved Claude reply")):
                        assert f.keyed(get, f"agent/{sid}.json", deadline)["message"] == message
                    old_now = state["now"]
                finally:
                    worker.join(5)
            assert len(gate.threads) == len(agents._discovery_reads.live) == 1
            assert gate.threads[0].is_alive() and gate.threads[0].daemon and not gate.release.is_set()
            lookup = agents._lookup
            before = copy.deepcopy((f.board.shared, places._labels, agents._rooms,
                                    agents._counted, f.test_agents.lines_of(places.HISTORY)))
            gate.finish()
            assert agents._lookup is lookup
            assert before == (f.board.shared, places._labels, agents._rooms,
                              agents._counted, f.test_agents.lines_of(places.HISTORY))
            assert f.keyed(get, "agent/desk.json", time.monotonic() + 5)["message"] == reply
        f.board.refresh()
        state = f.keyed(get, "state.json", time.monotonic() + 5)
        assert old_now < state["now"]
        assert "error" not in state and "claudePending" not in state


@contextlib.contextmanager
def denied():
    listdir = os.listdir

    def listing(path):
        if path == agents.PROJECTS:
            raise PermissionError("PRIVATE-FOLDER")
        return listdir(path)

    with mock.patch.object(os, "listdir", listing):
        yield


def panel(get, sid):
    return f.keyed(get, f"agent/{sid}.json", time.monotonic() + 5)


def test_warm_panels():
    for tail in (False, True):
        with f.studio() as (root, home, run, get):
            folder = f.test_agents.make_repo(root, "garden")
            t = f.test_agents
            records = [t.call("Read", str(i), description=f"Tool{i}" + "a" * 650) for i in range(10)]
            title = "Review recipe import before the community cookbook goes live"
            records[:0] = [t.user(title), t.user("Count the recipe cards"), *[t.text("Working") for _ in range(61)]]
            path = f.claude_log(root, run, folder, records + [t.call(123, "invalid"), t.text("x" * 650)])
            (agents.SESSIONS / "claude-desk.json").write_text(json.dumps({"sessionId": "claude-desk", "nameSource": "derived"}))
            f.claude_log(root, run, folder, [], sid="no-reply")
            f.log(home, "desk", folder)
            with mock.patch.object(agents, "_cached", wraps=agents._cached) as cached,                     mock.patch.object(agents, "_scan", wraps=agents._scan) as scan:
                f.board.refresh()
                assert sum(c.args[0] == path for c in cached.call_args_list) == 1
                scans = [tuple(c.args[1]) for c in scan.call_args_list if c.args[0] == path]
                assert len(scans) == len(set(scans)) == 5, scans
            agents._digests.clear()
            gate, directory = f.Gate(), f.Gate()
            original = agents._scan if tail else Path.glob

            def held(*args, **kwargs):
                if args[0] == (path if tail else agents.PROJECTS):
                    gate.hold()
                return original(*args, **kwargs)

            def live_detail():
                panel(get, "claude-desk")

            with f.gates(directory=directory), mock.patch.object(
                    agents if tail else Path, "_scan" if tail else "glob", side_effect=held, autospec=True) as read:
                request = threading.Thread(target=live_detail)
                request.start()
                try:
                    assert gate.entered.wait(2)
                    started = time.monotonic()
                    f.board.refresh()
                    assert directory.entered.is_set() and time.monotonic() - started < 5
                    assert not directory.release.is_set()
                    calls = read.call_count
                    with mock.patch.object(agents, "transcript", return_value=None) as search, \
                            mock.patch.object(agents, "session_info", return_value={}) as sessions, \
                            mock.patch.object(agents, "_cached", wraps=agents._cached) as cache:
                        detail = panel(get, "claude-desk")
                        assert panel(get, "no-reply")["message"] is None
                    assert not (search.called or sessions.called or cache.called), "retained panel performed Claude reads"
                    assert (detail.get("title"), detail.get("request")) == (title, "Count the recipe cards")
                    assert detail["message"] == "x" * 600
                    assert len(detail["steps"]) == 8 and max(map(len, detail["steps"])) <= 600
                    assert [step[:5] for step in detail["steps"]] == [f"Tool{i}" for i in range(9, 1, -1)]
                    assert read.call_count == calls and not gate.release.is_set()
                finally:
                    gate.finish()
                    request.join(5)
                    assert not request.is_alive()
            f.board.refresh()
            t.transcript(root, "newer", "claude-desk", [t.user("Check the cookbook"), t.user("Read the list"), t.text("Newest reply")])
            newest = agents.PROJECTS / "newer" / path.name
            os.utime(newest, (path.stat().st_mtime + 1,) * 2)
            detail = panel(get, "claude-desk")
            assert (detail["title"], detail["request"], detail["message"]) == ("Check the cookbook", "Read the list", "Newest reply")


def test_warm_outcomes():
    with f.studio() as (root, home, run, get):
        folder = f.test_agents.make_repo(root, "garden")
        f.claude_log(root, run, folder, [f.test_agents.text("Saved reply")])
        codex = f.log(home, "desk", folder)
        f.board.refresh()
        old = f.board.shared["state"]
        f.log(home, "desk", folder, "Changed reply")
        stderr = io.StringIO()
        with denied(), contextlib.redirect_stderr(stderr), \
                mock.patch.object(agents, "plan", side_effect=AssertionError("blocked plan read")), \
                mock.patch.object(agents, "tokens", wraps=agents.tokens) as tokens:
            f.board.refresh()
            state = f.keyed(get, "state.json", time.monotonic() + 5)
            assert state["now"] > old["now"], "warm denial froze the keyed state"
            assert state["error"] == f.board.BLOCKED and state["claudePending"] is True
            assert panel(get, "desk")["message"] == "Changed reply"
            assert panel(get, "claude-desk")["message"] == "Saved reply"
            f.board.refresh()
            assert [call.kwargs for call in tokens.call_args_list] == [{"here": False}] * 2
            assert stderr.getvalue().count("PermissionError: Claude projects are blocked") == 1
            assert "PRIVATE-FOLDER" not in stderr.getvalue() + json.dumps(state)
            deadline = time.monotonic() + 5
            assert get("agent/unknown.json", deadline)[0] == 404
            assert get("agent/claude-desk.json", deadline, key="wrong")[0] == 404
            last = f.board.shared["state"]["now"]
            codex.unlink()
            f.board.refresh()
            assert f.board.shared["state"]["now"] == last
        f.board.refresh()
        assert "error" not in f.board.shared["state"]
        with mock.patch.object(agents, "listing", side_effect=RuntimeError("unrelated failure")):
            old_now = f.board.shared["state"]["now"]
            f.board.refresh()
            assert f.board.shared["state"]["now"] == old_now
            assert f.board.shared["state"]["error"] == f.board.UNREADABLE

    for outcome in ("empty", "absent", "missing-command"):
        with f.studio() as (root, home, run, get):
            folder = f.test_agents.make_repo(root, "garden")
            f.claude_log(root, run, folder, [f.test_agents.text("Accepted reply")])
            f.log(home, "desk", folder)
            f.board.refresh()
            if outcome == "empty":
                run.return_value.stdout = "[]"
            target = {"absent": {"HOME": root / "absent"}, "missing-command": {"claude": lambda: None}}.get(outcome, {})
            with (mock.patch.multiple(agents, **target) if target else contextlib.nullcontext()), \
                    mock.patch.object(agents, "plan", wraps=agents.plan) as plan, \
                    mock.patch.object(agents, "recent_leads", wraps=agents.recent_leads) as leads:
                f.board.refresh()
            assert plan.call_count == leads.call_count == int(outcome == "empty")
            assert get("agent/claude-desk.json", time.monotonic() + 5)[0] == 404
            with mock.patch.object(agents, "listing", side_effect=agents.Pending):
                f.board.refresh()
            state = f.keyed(get, "state.json", time.monotonic() + 5)
            assert state["claudePending"] is True and "error" not in state
            assert set(f.rooms(state)) == {"desk"}
            assert get("agent/claude-desk.json", time.monotonic() + 5)[0] == 404

    with f.studio() as (root, home, run, get):
        f.claude_log(root, run, root, [f.test_agents.text("Unpublished")])
        f.log(home, "desk", root)
        with denied():
            f.board.refresh()
        state = f.keyed(get, "state.json", time.monotonic() + 5)
        assert state["now"] is None and state["error"] == f.board.BLOCKED
        assert get("agent/desk.json", time.monotonic() + 5)[0] == 404


def test_refresh_cleanup_order():
    with f.studio() as (root, home, _, _):
        f.log(home, "desk", root)
        with denied(), mock.patch.object(agents.codex, "read", wraps=agents.codex.read) as read:
            try:
                agents.build_snapshot()
            except agents._ProjectsBlocked:
                read.assert_not_called()
            else:
                raise AssertionError("cold blocked discovery must stop the refresh")

    with f.studio():
        pending = agents.Pending("discovery pending")
        with mock.patch.object(agents, "listing", side_effect=pending):
            try:
                agents.build_snapshot()
            except agents.Pending as error:
                assert error is pending
            else:
                raise AssertionError("pending discovery without Codex rows must escape")

    with f.studio() as (root, home, run, _):
        f.claude_log(root, run, root, [f.test_agents.text("Saved reply")])
        f.log(home, "desk", root)
        agents.snapshot()
        deleted = (root / "deleted-first.jsonl", root / "deleted-second.jsonl")
        for path in deleted:
            agents._followed[path] = agents._Followed()
        before = list(agents._followed.items())

        for error in (agents.Pending(), agents._ProjectsBlocked()):
            with mock.patch.object(agents, "listing", side_effect=error):
                state = agents.snapshot()
            assert list(agents._followed.items()) == before
            assert set(f.rooms(state)) == {"claude-desk", "desk"}
        with mock.patch.object(agents, "listing", return_value=None):
            state = agents.snapshot()
        assert list(agents._followed.items()) == before
        assert set(f.rooms(state)) == {"desk"}

        run.return_value.stdout = "[]"
        agents._rooms["old"] = ("app", 0)
        failed = RuntimeError("detail assembly failed")
        with mock.patch.object(agents.codex._StudioRows, "for_detail", side_effect=failed):
            try:
                agents.snapshot()
            except RuntimeError as error:
                assert error is failed
            else:
                raise AssertionError("failed detail assembly must escape")
        assert list(agents._followed.items()) == before, "failed detail assembly changed Claude checkpoints"
        assert "old" in agents._rooms

        events = []
        prune_leads, with_leads, plan = agents.prune_leads, agents.with_leads, agents.plan

        def prune(keep):
            events.append("prune")
            assert "old" not in agents._rooms
            assert all(path in agents._followed for path in deleted)
            return prune_leads(keep)

        def leads(rooms, labels):
            events.append("leads")
            assert all(path not in agents._followed for path in deleted)
            return with_leads(rooms, labels)

        def limits(now):
            events.append("plan")
            return plan(now)

        with mock.patch.multiple(agents, prune_leads=prune, with_leads=leads, plan=limits):
            state = agents.snapshot()
        assert events == ["prune", "leads", "plan"]
        assert state["usage"][0] == {"provider": "claude", "limits": None}


def assert_link(get, parent, child, attached):
    h = f.test_helpers
    parent_panel = panel(get, h.sid(parent))
    projected = [helper for helper in parent_panel["subagents"] if helper["id"] == h.sid(child)]
    assert bool(projected) == attached, "the published helper link has the wrong continuity"
    h.assert_helpers(parent_panel["subagents"], h.sid(child) if attached else None)
    state = f.keyed(get, "state.json", time.monotonic() + 5)
    assert h.desks(state)[h.sid(parent)]["subagents"] == parent_panel["subagents"]
    assert get(f"agent/{h.sid(child)}.json", time.monotonic() + 5)[0] == (404 if attached else 200)


def test_report_continuity():
    h = f.test_helpers
    for parent, child in ((h.CP, h.XC), (h.XP, h.CC)):
        for stamp, fail_recap in ((120, False), (121, False), (122, False), (122, True)):
            with f.studio() as (root, home, run, get), mock.patch.object(time, "time", return_value=h.NOW) as clock:
                fixture = h.Mixed(root, home)
                run.return_value.stdout = json.dumps(fixture.rows)
                helpers.report(root, parent, child, h.NOW, agents.ACTIVE_SECONDS)
                f.board.refresh()
                assert_link(get, parent, child, True)
                with denied():
                    clock.return_value = h.NOW + 120
                    if fail_recap:
                        helpers.report(root, parent, child, h.NOW + 120, agents.ACTIVE_SECONDS)
                        with mock.patch.object(agents, "recap", side_effect=RuntimeError("recap failed")):
                            f.board.refresh()
                        assert f.board.shared["state"]["now"] == h.NOW
                    else:
                        report = fixture.path.read_bytes()
                        fixture.path.unlink()
                        with mock.patch.object(agents, "recap", side_effect=RuntimeError("recap failed")):
                            f.board.refresh()
                        assert_link(get, parent, child, True)
                        fixture.path.write_bytes(report)
                        f.board.refresh()
                        assert f.board.shared["state"]["now"] == h.NOW + 120, "renewal poll froze"
                    assert_link(get, parent, child, True)
                    helpers.report(root, parent, child, h.NOW + stamp, agents.ACTIVE_SECONDS)
                    clock.return_value = h.NOW + 122
                    f.board.refresh()
                    assert_link(get, parent, child, stamp == 120)
                    if stamp == 120:
                        clock.return_value = h.NOW + 240
                        f.board.refresh()
                        assert_link(get, parent, child, True)
                        clock.return_value += 1
                        f.board.refresh()
                        assert_link(get, parent, child, False)
                helpers.report(root, parent, child, clock.return_value, agents.ACTIVE_SECONDS)
                f.board.refresh()
                assert_link(get, parent, child, True)


def test_warm_coordinator_label():
    h, t = f.test_helpers, f.test_agents
    parent, child = h.sid(h.CP), h.sid(h.CC)
    with f.studio() as (root, home, run, get), mock.patch.object(time, "time", return_value=h.NOW) as clock:
        fixture = h.Mixed(root, home)
        run.return_value.stdout = json.dumps(fixture.rows)
        fixture.save((h.XP, h.CC))
        t.transcript(root, "recipes", parent, [
            t.spawned("session_Parent"), t.named("Earlier label", "chan_Parent"), t.text("Earlier reply")])
        t.transcript(root, "recipes", child, [
            t.spawned("session_Child"), t.named("Hidden label", "chan_Child"), t.text("Child reply")])
        f.board.refresh()
        assert_link(get, h.XP, h.CC, True)

        read = agents.codex.read
        replies = []

        def read_codex(*args, **kwargs):
            t.transcript(root, "alternate", parent, [
                t.spawned("session_Parent"), t.named("Renamed during poll", "chan_Parent"), t.text("Newer reply")])
            newer = agents.PROJECTS / "alternate" / f"{parent}.jsonl"
            mtime = (agents.PROJECTS / "recipes" / f"{parent}.jsonl").stat().st_mtime + 1
            os.utime(newer, (mtime, mtime))
            replies.append(panel(get, parent)["message"])
            return read(*args, **kwargs)

        clock.return_value += 1
        with mock.patch.object(agents.codex, "read", side_effect=read_codex):
            f.board.refresh()
        assert replies == ["Newer reply"]
        healthy = f.keyed(get, "state.json", time.monotonic() + 5)
        assert healthy["now"] == h.NOW + 1 and "error" not in healthy
        assert "chan_Child" not in h.desks(healthy)
        published = h.desks(healthy)["chan_Parent"]["model"]

        clock.return_value = h.NOW + 121
        with denied():
            f.board.refresh()
        outage = f.keyed(get, "state.json", time.monotonic() + 5)
        assert outage["now"] == h.NOW + 121 and outage["claudePending"] is True
        retained = h.desks(outage)["chan_Parent"]["model"]
        assert retained == published, f"outage rolled back a published coordinator label: {published!r} to {retained!r}"
        assert published == "Earlier label"
        assert_link(get, h.XP, h.CC, False)
        assert h.desks(outage)["chan_Child"]["model"] == "Hidden label"


def test_warm_links():
    h = f.test_helpers
    for change in ("expiry", "conflict", "malformed", "missing", "idle", "duplicate", "overlap"):
        with f.studio() as (root, home, run, get), mock.patch.object(time, "time", return_value=h.NOW) as clock:
            fixture = h.Mixed(root, home)
            run.return_value.stdout = json.dumps(fixture.rows)
            pairs = ((h.CP, h.XC), (h.XP, h.CC))
            fixture.save(*pairs)
            t = f.test_agents
            t.transcript(root, "recipes", h.sid(h.CP), [
                t.spawned("session_Invented"), t.named("Published label", "chan_Invented"), t.text("Parent reply")])
            f.board.refresh()
            for parent, child in pairs:
                assert_link(get, parent, child, True)
            t.transcript(root, "alternate", h.sid(h.CP), [
                t.spawned("session_Invented"), t.named("Unpublished label", "chan_Invented"), t.text("Unpublished reply")])
            newer = agents.PROJECTS / "alternate" / (h.sid(h.CP) + ".jsonl")
            os.utime(newer, (newer.stat().st_mtime + 1,) * 2)
            original = agents._lookup
            with mock.patch.object(agents, "recap", side_effect=RuntimeError("recap failed")):
                f.board.refresh()
            assert agents._lookup is original
            assert agents.lead_names["chan_Invented"] == "Unpublished label"
            clock.return_value = h.NOW + 120
            with denied():
                f.board.refresh()
                assert f.board.shared["state"]["now"] == h.NOW + 120, "expiry poll froze"
                for parent, child in pairs:
                    assert_link(get, parent, child, True)
                state = f.keyed(get, "state.json", time.monotonic() + 5)
                assert h.desks(state)["chan_Invented"]["model"] == "Published label"
                assert panel(get, h.sid(h.CP))["message"] == "Parent reply"
                public = json.dumps([state, panel(get, h.sid(h.CP)), panel(get, h.sid(h.XP)), history_rows()])
                for marker in (str(root), "CHILD-MESSAGE", "Unpublished", h.CP, h.CC, h.XP, h.XC):
                    assert marker not in public
                stays = change in ("missing", "idle", "overlap")
                if change == "expiry":
                    clock.return_value += 1
                elif change == "malformed":
                    fixture.path.write_text("invalid report\n")
                elif change == "conflict":
                    fixture.save(*pairs, ("codex:" + "f" * 8 + "-ffff-ffff-ffff-ffffffffffff", h.CC),
                                 ("claude:" + "f" * 8 + "-ffff-ffff-ffff-ffffffffffff", h.XC))
                elif change == "missing":
                    fixture.codex_parent.unlink()
                elif change == "idle":
                    f.log(home, h.sid(h.XC), fixture.codex_room, "Own Codex reply")
                elif change == "overlap":
                    f.log(home, h.sid(h.CP), fixture.codex_room)
                if change != "duplicate":
                    f.board.refresh()
                if change == "missing":
                    assert get(f"agent/{h.sid(h.XP)}.json", time.monotonic() + 5)[0] == 404
                    assert panel(get, h.sid(h.CC))["message"] == "CHILD-MESSAGE"
                    assert_link(get, h.CP, h.XC, True)
                elif change != "duplicate":
                    assert_link(get, h.CP, h.XC, change == "missing")
                    assert_link(get, h.XP, h.CC, stays)
                if change == "conflict":
                    fixture.save(*pairs)
                    f.board.refresh()
                    for parent, child in pairs:
                        assert_link(get, parent, child, False)
            if change == "duplicate":
                run.return_value.stdout = json.dumps([*fixture.rows, fixture.rows[1]])
                f.board.refresh()
                state = f.board.shared["state"]
                assert sum(a["id"] == h.sid(h.CC) for r in state["rooms"] for a in r["agents"]) == 2
                assert_link(get, h.XP, h.CC, False)
                run.return_value.stdout = json.dumps(fixture.rows)
            if change == "overlap":
                next(home.rglob(f"*T10-00-00-{h.sid(h.CP)}.jsonl")).unlink()
            for sid, room in ((h.sid(h.XP), fixture.claude_room), (h.sid(h.XC), fixture.codex_room)):
                x = f.test_codex
                x.write_log(home, sid, x.running(), clock.return_value, {"cwd": str(room)})
            if change == "malformed":
                fixture.path.unlink()
            for parent, child in pairs:
                helpers.report(root, parent, child, clock.return_value, agents.ACTIVE_SECONDS)
            for path in (fixture.native, next(home.rglob("*native-codex.jsonl"))):
                os.utime(path, (clock.return_value,) * 2)
            f.board.refresh()
            for parent, child in pairs:
                assert_link(get, parent, child, True)
                native = "agent-native" if parent == h.CP else "native-codex"
                assert [a["id"] for a in panel(get, h.sid(parent))["subagents"]].count(native) == 1


    for during in ("seating", "recap"):
        with f.studio() as (root, home, run, get), mock.patch.object(time, "time", return_value=h.NOW) as clock:
            fixture = h.Mixed(root, home)
            run.return_value.stdout = json.dumps(fixture.rows)
            fixture.save((h.CP, h.XC))
            f.board.refresh()
            assert_link(get, h.CP, h.XC, True)
            clock.return_value += 120
            owner = "project" if during == "seating" else "recap"
            original = getattr(agents, owner)

            def cross(*args, **kwargs):
                clock.return_value = h.NOW + 121
                return original(*args, **kwargs)

            with denied(), mock.patch.object(agents, owner, side_effect=cross):
                f.board.refresh()
                assert_link(get, h.CP, h.XC, during == "recap")
                f.board.refresh()
                assert_link(get, h.CP, h.XC, False)


def set_claude_status(root, sid, stamp):
    agents.SESSIONS.mkdir(exist_ok=True)
    (agents.SESSIONS / f"{sid}.json").write_text(json.dumps({"sessionId": sid, "statusUpdatedAt": stamp * 1000}))


def history_rows():
    return [e for e in f.test_agents.lines_of(places.HISTORY) if "id" in e]


def test_gap_retry():
    start = f.test_agents.NOON
    x = f.test_codex
    for fail_at in (10, 30):
        with f.studio() as (root, home, run, get), mock.patch.object(time, "time", return_value=start - 10) as clock, \
                mock.patch.object(x, "BASE", start - 10), mock.patch.object(agents, "record", wraps=agents.record) as record:
            folder = f.test_agents.make_repo(root, "garden")
            t = f.test_agents
            f.claude_log(root, run, folder, [t.text("Saved reply")])
            set_claude_status(root, "claude-desk", start - 10)
            x.write_log(home, "desk", x.running(x.rec("turn_context", 3, cwd=str(folder), model="gpt-6")), start - 10)
            for offset in (-10, 0, 10, 20, 30, 40):
                clock.return_value = start + offset
                lookup, old_now = agents._lookup, f.board.shared["state"]["now"]
                if offset == 30:
                    f.claude_log(root, run, folder, [t.text("New desk reply")], sid="new-claude", status="idle")
                    t.transcript(root, "invented", "claude-desk", [t.text("Recovered reply")])
                if offset == 40:
                    run.return_value.stdout = "[]"
                    x.write_log(home, "desk", [x.ev("task_complete", 50)], start + 40, {"cwd": str(folder)})
                with contextlib.ExitStack() as stack:
                    if offset in (10, 20):
                        stack.enter_context(denied())
                    if offset == fail_at:
                        stack.enter_context(mock.patch.object(agents, "recap", side_effect=RuntimeError("recap failed")))
                    f.board.refresh()
                assert f.board.shared["previous"] is record.call_args.args[2]
                if offset == fail_at:
                    assert agents._lookup is lookup and f.board.shared["state"]["now"] == old_now
                    assert get("agent/new-claude.json", time.monotonic() + 5)[0] == 404
                    saved = history_rows()
                    assert [(e["id"], e["at"], e["seconds"]) for e in saved] == [
                        ("claude-desk", start, 10)], "failed recap must preserve the observation cutoff"
                    if fail_at == 30:
                        assert panel(get, "claude-desk")["message"] == "Saved reply"
                        with denied():
                            f.board.refresh()
                        assert panel(get, "claude-desk")["message"] == "Saved reply"
                    else:
                        with denied():
                            f.board.refresh()
                    assert history_rows() == saved
                    if fail_at == 30:
                        clock.return_value += 1
                        f.board.refresh()
            saved = [(e["id"], e["at"] - start, e["seconds"], e["folder"]) for e in history_rows()]
            assert saved == [("claude-desk", 0, 10, str(folder)), ("desk", 40, 50, str(folder)),
                             ("claude-desk", 40, 10 if fail_at == 10 else 9, str(folder))], saved


    with f.studio() as (root, home, run, get), mock.patch.object(time, "time", return_value=start - 10) as clock, \
            mock.patch.object(x, "BASE", start - 10):
        folder = f.test_agents.make_repo(root, "handoff")
        f.claude_log(root, run, folder, [f.test_agents.text("Previous Claude desk")], sid="missing-claude")
        set_claude_status(root, "missing-claude", start - 10)
        for sid in ("handoff", "control"):
            records = [x.ev("task_started", 0), x.rec("turn_context", 1, cwd=str(folder), model="gpt-6"),
                       x.asked("Keep the control running." if sid == "control" else "Prepare the handoff.")]
            x.write_log(home, sid, records, start - 10)
        f.board.refresh()
        clock.return_value = start
        f.board.refresh()
        clock.return_value += 10
        with denied():
            f.board.refresh()
        clock.return_value = start + 30
        run.return_value.stdout = "[]"
        f.claude_log(root, run, folder, [f.test_agents.text("New Claude desk")], sid="handoff")
        run.return_value.stdout = json.dumps([dict(json.loads(run.return_value.stdout)[0], name="New Claude desk")])
        set_claude_status(root, "handoff", start - 10)
        f.board.refresh()
        clock.return_value += 10
        f.board.refresh()
        state = f.keyed(get, "state.json", time.monotonic() + 5)
        project, = state["today"]["projects"]
        assert [(a["name"], a["seconds"]) for a in project["agents"]
                if a["name"] in ("Prepare the handoff.", "New Claude desk")] == [
                    ("Prepare the handoff.", 40), ("New Claude desk", 10)]
        assert f.board.shared["previous"]["deferred"] == {"claude:missing-claude": start}


def test_child_return():
    h = f.test_helpers
    start = f.test_agents.NOON
    x = f.test_codex
    for parent, child in ((h.CP, h.XC), (h.XP, h.CC)):
        for fail_recap in (False, True):
            with f.studio() as (root, home, run, get), mock.patch.object(time, "time", return_value=start - 10) as clock, \
                    mock.patch.object(x, "BASE", start - 10):
                fixture = h.Mixed(root, home)
                run.return_value.stdout = json.dumps(fixture.rows)
                sid = h.sid(child)
                for cc in (h.CC, h.CP):
                    set_claude_status(root, h.sid(cc), start - 10)
                for cx in (h.XC, h.XP):
                    x.write_log(home, h.sid(cx), x.running(), start - 10, {"cwd": str(fixture.codex_room)})
                for offset in (-10, 0, 10, 20, 30, 40, 50, 60, 70):
                    clock.return_value = start + offset
                    if offset in (-10, 30):
                        helpers.report(root, parent, child, clock.return_value, agents.ACTIVE_SECONDS)
                    if offset == 50:
                        if child == h.CC:
                            run.return_value.stdout = json.dumps([fixture.rows[0]])
                        else:
                            fixture.codex_child.unlink()
                        fixture.path.unlink()
                    if offset == 60:
                        run.return_value.stdout = json.dumps(fixture.rows)
                        if child == h.XC:
                            x.write_log(home, sid, x.running(), start + 60, {"cwd": str(fixture.codex_room)})
                    if offset == 70:
                        if child == h.CC:
                            run.return_value.stdout = json.dumps([fixture.rows[0]])
                        else:
                            fixture.codex_child.unlink()
                    with contextlib.ExitStack() as stack:
                        if offset in (10, 20):
                            stack.enter_context(denied())
                        if offset == 30 and fail_recap:
                            stack.enter_context(mock.patch.object(agents, "recap", side_effect=RuntimeError("recap failed")))
                        f.board.refresh()
                    if offset == 40:
                        assert f.board.shared["previous"]["deferred"][child] == start + 40, "a still-attached child lost its latest observation"
                    if offset == 60:
                        current = f.board.shared["state"]
                        where = f.rooms(current)[sid]
                        child_row = next(a for r in current["rooms"] if r["project"] == where for a in r["agents"] if a["id"] == sid)
                        assert agents._counted.get(sid) == start + 60, "child return backfilled unobserved work"
                        assert f.keyed(get, "state.json", time.monotonic() + 5)["today"] == current["today"]
                        assert child_row["state"] == "Working"
                assert [(e["at"] - start, e["seconds"]) for e in history_rows() if e["id"] == sid] == [(70, 10)]


    with f.studio() as (root, home, run, get), mock.patch.object(time, "time", return_value=start - 10) as clock, \
            mock.patch.object(x, "BASE", start - 10):
        fixture = h.Mixed(root, home)
        run.return_value.stdout = json.dumps(fixture.rows)
        child = h.sid(h.XC)
        for sid in (child, h.sid(h.XP)):
            x.write_log(home, sid, x.running(), start - 10, {"cwd": str(fixture.codex_room)})
        helpers.report(root, h.CP, h.XC, clock.return_value, agents.ACTIVE_SECONDS)
        f.board.refresh()
        assert_link(get, h.CP, h.XC, True)
        clock.return_value = start + 10
        with denied():
            fixture.path.unlink()
            f.board.refresh()
            assert_link(get, h.CP, h.XC, False)
            assert agents._counted[child] == start + 10
            clock.return_value += 10
            fixture.codex_child.unlink()
            f.board.refresh()
        assert [(e["at"] - start, e["seconds"]) for e in history_rows() if e["id"] == child] == [(20, 10)]

    for extra in (0, 1):
        with f.studio() as (root, home, run, get), mock.patch.object(time, "time", return_value=start) as clock, \
                mock.patch.object(x, "BASE", start):
            f.claude_log(root, run, root, [f.test_agents.text("Working")], sid="missing-claude")
            set_claude_status(root, "missing-claude", start)
            f.log(home, "control", root)
            f.board.refresh()
            clock.return_value += 10
            with denied():
                f.board.refresh()
            run.return_value.stdout = "[]"
            clock.return_value += 10
            f.board.refresh()
            assert f.board.shared["previous"]["deferred"] == {"claude:missing-claude": start}
            clock.return_value = start + agents.KEEP_SECONDS + extra
            f.board.refresh()
            assert f.board.shared["previous"]["deferred"] == ({} if extra else {"claude:missing-claude": start})
