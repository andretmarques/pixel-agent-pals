"""Check which observed desks can credit a folder in local history."""
import copy
import json
import os
import time
from pathlib import Path
from unittest import mock

import test_refresh_availability as f
import test_refresh_outage as outage


def working_log(home, sid, cwd, reply, mtime):
    codex = f.test_codex
    return codex.write_log(home, sid, [
        codex.ev("task_started", 0),
        codex.rec("turn_context", 1, cwd=str(cwd), model="gpt-6"),
        codex.asked("Check the draft.", 1),
        codex.ri("message", 2, role="assistant", content=[{"type": "output_text", "text": reply}]),
    ], mtime=mtime)


def check_private(value):
    if isinstance(value, dict):
        assert not value.keys() & {"folder", "previous_folders", "registered", "observed", "attached"}
        for child in value.values():
            check_private(child)
    elif isinstance(value, list):
        for child in value:
            check_private(child)


def test_fallback_history():
    with f.studio() as (root, home, run, get):
        start = f.test_codex.BASE = f.test_agents.NOON
        garden = f.test_agents.make_repo(root, "garden")
        real = f.test_agents.make_repo(root, "No project")
        main = f.test_agents.make_repo(root, "recoverable-project")
        tree = f.test_agents.make_repo(root, "working-copy", main)
        pointer = tree / ".git"
        messages = {"claude-desk": "Garden reply", "registered": "Registered reply", "fallback": "Fallback reply"}
        claude = f.claude_log(root, run, garden, [f.test_agents.text(messages["claude-desk"])], status="idle")
        os.utime(claude, (start + 2, start + 2))
        registered = working_log(home, "registered", real, messages["registered"], start + 2)
        reads = []
        read_text = Path.read_text

        def read(path, *args, **kwargs):
            if path == pointer:
                reads.append(path)
            return read_text(path, *args, **kwargs)

        def check_page(offset, expected, deadline):
            while time.monotonic() < deadline:
                state = f.keyed(get, "state.json", deadline)
                if state["now"] == start + offset:
                    break
                time.sleep(.01)
            else:
                raise AssertionError("fresh keyed state did not publish within five seconds")
            actual = f.rooms(state)
            assert actual == expected, (actual, expected)
            desks = [desk for room in state["rooms"] for desk in room["agents"]] + state["home"]
            assert len(desks) == len(expected)
            payloads = [state]
            for desk in desks:
                sid = desk["id"]
                if sid != "claude-desk":
                    assert (desk["state"], desk["since"]) == ("Working", start)
                detail = f.keyed(get, f"agent/{sid}.json", deadline)
                assert detail["id"] == sid and detail["message"] == messages[sid]
                payloads.append(detail)
            check_private(payloads)
            payload = json.dumps(payloads)
            assert root.name not in payload and "invented-key" not in payload
            assert get("state.json", deadline, key="wrong-key")[0] == 404
            return state

        accepted = {"registered": "No project", "claude-desk": "garden"}
        with mock.patch.object(time, "time", return_value=start + 10) as clock, mock.patch.object(Path, "read_text", read):
            f.board.refresh()
            check_page(10, accepted, time.monotonic() + 5)
            stalled = working_log(home, "fallback", tree, messages["fallback"], start + 2)
            clock.return_value = start + 20
            gate = f.Gate()
            with f.gates(files={pointer: gate}), f.refreshing(gate) as deadline:
                held = check_page(20, {**accepted, "fallback": "No project"}, deadline)
                assert not gate.release.is_set()
                lookup = f.agents._lookup
                previous = copy.deepcopy(f.board.shared["previous"])
                folders = f.board.shared["previous_folders"].copy()
                counted = f.agents._counted.copy()
                rows = outage.history_rows()

            assert len(gate.threads) == 1 and gate.returned.is_set() and reads == [pointer]
            assert f.agents._lookup is lookup and f.board.shared["state"] == held
            assert f.board.shared["previous"] == previous and f.board.shared["previous_folders"] == folders
            assert f.agents._counted == counted and outage.history_rows() == rows
            check_page(20, {**accepted, "fallback": "No project"}, time.monotonic() + 5)

            clock.return_value = start + 30
            f.board.refresh()
            check_page(30, {**accepted, "fallback": "recoverable-project"}, time.monotonic() + 5)
            assert reads == [pointer, pointer]
            first, = outage.history_rows()
            assert "folder" not in first, "the fallback desk borrowed the registered desk's folder"

            registered.unlink()
            stalled.unlink()
            clock.return_value = start + 40
            f.board.refresh()
            deadline = time.monotonic() + 5
            state = check_page(40, {"claude-desk": "garden"}, deadline)
            rows = outage.history_rows()
            assert rows[0] == first
            assert sorted((r["id"], r["project"], r["at"] - start, r["seconds"], r.get("folder")) for r in rows) == [
                ("fallback", "No project", 30, 30, None),
                ("fallback", "recoverable-project", 40, 10, str(main)),
                ("registered", "No project", 40, 40, str(real)),
            ]
            for sid in ("registered", "fallback"):
                assert get(f"agent/{sid}.json", deadline)[0] == 404
            assert state["today"]["seconds"] == 80
            clock.return_value = start + 50
            f.board.refresh()
            assert check_page(50, {"claude-desk": "garden"}, time.monotonic() + 5)["today"]["seconds"] == 80
            assert outage.history_rows() == rows


def test_same_name_intervals():
    with f.studio() as (root, home, _, get):
        start = f.test_codex.BASE = f.test_agents.NOON
        real = f.test_agents.make_repo(root, "No project")
        f.places.label(real)
        with mock.patch.object(time, "time") as clock:
            for offset, cwd in ((10, home), (20, real), (30, "relative")):
                clock.return_value = start + offset
                log = working_log(home, "desk", cwd, "Still working", start + offset - 1)
                f.board.refresh()
                state = f.keyed(get, "state.json", time.monotonic() + 5)
                assert state["now"] == start + offset and f.rooms(state) == {"desk": "No project"}
                if offset == 20:
                    observed = outage.history_rows()
                    assert len(observed) == 1, "registration must end the stretch on the first observation"
                    first = observed[0]
                    assert first["at"] == start + 20 and first["seconds"] == 20 and "folder" not in first
            log.unlink()
            clock.return_value = start + 40
            f.board.refresh()
        rows = outage.history_rows()
        assert [(r["seconds"], r.get("folder")) for r in rows] == [(20, None), (10, str(real)), (10, None)], (
            "same-name observations must split at both registration changes"
        )
        assert "folder" not in rows[0] and "folder" not in rows[-1]


def test_chosen_folder():
    for same_name in (False, True):
        with f.studio() as (root, _, run, get):
            start = f.test_codex.BASE = f.test_agents.NOON
            if same_name:
                cwd = root / "scratch-workspaces" / "outside"
                cwd.mkdir(parents=True)
                first, name = None, "No project"
            else:
                first = f.test_agents.make_repo(root, "garden")
                f.places.label(first)
                (first / ".git").rmdir()
                cwd = root / "alias"
                cwd.symlink_to(first, target_is_directory=True)
                name = "garden"
            target = f.test_agents.make_repo(root, "No project" if same_name else "tools")
            sid = "claude-desk"
            with mock.patch.object(time, "time", return_value=start + 10) as clock:
                log = f.claude_log(root, run, cwd, [f.test_agents.text("Earlier")])
                os.utime(log, (start + 2,) * 2)
                outage.set_claude_status(root, sid, start)
                f.board.refresh()
                assert f.rooms(f.keyed(get, "state.json", time.monotonic() + 5)) == {sid: name}

                f.test_agents.transcript(root, "invented", sid, [f.tool_path(target)] * 5 + [f.test_agents.text("Moved")])
                os.utime(log, (start + 12,) * 2)
                for offset in (20, 30):
                    clock.return_value = start + offset
                    f.board.refresh()
                    assert f.rooms(f.keyed(get, "state.json", time.monotonic() + 5)) == {sid: target.name}
                    if offset == 20:
                        moved = outage.history_rows()
                        assert len(moved) == 1, "Claude's five calls must end the stretch on the first observation"
                        assert moved[0]["at"] == start + 20
                run.return_value.stdout = "[]"
                clock.return_value = start + 40
                f.board.refresh()
            rows = outage.history_rows()
            if same_name:
                assert [(r["seconds"], r.get("folder")) for r in rows] == [(20, None), (20, str(target))], (
                    "Claude's five calls changed registration on the first observation"
                )
                assert "folder" not in rows[0]
            else:
                assert [r["folder"] for r in rows] == [str(first), str(target)]
