"""Checks that Codex sessions sit in the snapshot, the detail and the recap beside Claude's agents. Run with the others: python3 tests/test_agents.py"""
import ast, io, json, os, re, tempfile, time
from pathlib import Path
from unittest import mock

import agents, codex, common, demo, places, test_codex, test_readme
import server as board
from test_agents import LISTING, NOON, lines_of, make_repo, text, transcript, use_root, user, within
from test_codex import ESC, PLAIN, call, codex_home, ctx, ev, item, rec, ri, running, write_log


def test_codex_sessions_sit_beside_claude():
    now = time.time()
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home, mock.patch.object(test_codex, "BASE", int(now) - 100):
        root = use_root(tmp)
        transcript(root, "-x-app", "s1", [text("hi")])
        rows = [{"sessionId": "s1", "cwd": "/x/app", "name": "Alpha", "status": "busy"}]
        with mock.patch.object(agents, "listing", return_value=rows):
            assert agents.detail("a") is None
            write_log(home, "w", running(item("CommandExecution", 2)))
            write_log(home, "a", running(call(2, "c1", ESC)))
            write_log(home, "f", running(ev("task_complete", 5)))
            write_log(home, "sub", running(), meta={"source": {"subagent": {"thread_spawn": {}}}})
            write_log(home, "old", [ev("task_started", -4100), ctx(t=-4099), ev("task_complete", -4000)])
            write_log(home, "dup-old", running(), mtime=now - 50, meta={"id": "dup"})
            write_log(home, "dup-new", running(ev("task_complete", 5)), mtime=now - 10, meta={"id": "dup"})
            write_log(home, "missing", [ev("task_started", 0)], meta={"cwd": None})
            for sid, cwd in (("empty", ""), ("relative", "x/app"), ("nul", "/x/\0bad"),
                             ("long", "/" + "a" * 5000), ("surrogate", "/x/\udc80")):
                write_log(home, sid, [ev("task_started", 0), rec("turn_context", 1, model="gpt-6.2-sol", cwd=cwd)])
            state = agents.snapshot()
            rooms = {r["project"]: r["agents"] for r in state["rooms"]}
            app = {a["id"]: a for a in rooms["app"]}
            assert app.keys() >= {"s1", "w", "a", "f", "dup"}, app.keys()
            ids = [a["id"] for _, a in agents.people(state)]
            assert ids.count("dup") == 1, ids
            assert "sub" not in ids, ids
            assert (app["w"]["state"], app["w"]["activity"]) == ("Working", "Running a command")
            assert (app["a"]["state"], app["a"]["activity"]) == ("Needs you", "Allow mkdir in build?")
            for sid in ("f", "dup"):
                assert app[sid]["state"] == "Idle" and app[sid]["done"] is True, app[sid]
            assert [(a["id"], a["project"]) for a in state["home"]] == [("old", "app")]
            unplaced = {a["id"] for a in rooms.get("No project", [])}
            assert unplaced >= {"missing", "empty", "relative", "nul", "long", "surrogate"}, unplaced
            assert agents.detail("a") == {**app["a"], "steps": [], "message": None, "title": "Please fix the login page."}
            assert agents.detail("sub") is None
            write_log(home, "dup-resumed", [ev("task_started", 0)], mtime=now - 5,
                      meta={"id": "dup", "cwd": "/x/other"})
            resumed_rooms = [project for project, a in agents.people(agents.snapshot()) if a["id"] == "dup"]
            assert resumed_rooms == ["other"], resumed_rooms
            with mock.patch.dict(os.environ, {"CODEX_HOME": str(home / "missing")}):
                agents.snapshot()
                assert agents.detail("a") is None


def test_studio_codex_helpers():
    now = int(time.time())
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home, mock.patch.object(test_codex, "BASE", now):
        root = use_root(tmp)
        transcript(root, "-x-app", "claude", [text("Claude reply.")])
        claude = {"sessionId": "claude", "cwd": "/x/app", "name": "Alpha", "status": "busy"}
        write_log(home, "root", running(ev("task_complete", -agents.HOME_SECONDS - 1)), now)
        write_log(home, "worker", running(test_codex.asked("Helper 1")), now)
        for i, parent in enumerate(("root", "helper-0", "root")):
            write_log(home, f"helper-{i}", [ctx("gpt-6-luna", "low"),
                      item("CommandExecution", 2, command=["ruff", "check"], exit_code=1)], now - 120,
                      test_codex.spawned(parent, f"Helper {i + 1}"))
        write_log(home, "orphan", running(), now, test_codex.spawned("absent", "Orphan"))
        for listing, ids in ((None, ["root", "worker"]), ([claude], ["claude", "root", "worker"])):
            with mock.patch.object(agents, "listing", return_value=listing), mock.patch.object(agents.time, "time", return_value=now):
                state = agents.snapshot()
                detail = agents.detail("root")
                assert [h["name"] for h in detail["subagents"]] == ["Helper 1", "Helper 2", "Helper 3"]
                assert detail["trouble"] is False and all("trouble" not in h for h in detail["subagents"])
                desks = [a for _, a in agents.people(state)]
                assert sorted(a["id"] for a in desks) == ids
                assert next(a for a in desks if a["id"] == "root")["subagents"] == detail["subagents"]
                assert agents.detail("worker")["subagents"] == []
                assert agents.detail("helper-0") is None
        with mock.patch.object(agents, "listing", return_value=None), mock.patch.object(agents.time, "time", return_value=now + 1):
            state = agents.snapshot()
            assert [a["id"] for a in state["home"]] == ["root"]
            assert agents.detail("root")["subagents"] == []


def test_studio_codex_fields():
    now = int(time.time())
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home, mock.patch.object(test_codex, "BASE", now - 10):
        use_root(tmp)
        hidden = [{"type": "output_text", "text": "MARKER-MESSAGE"}]
        path = write_log(home, "root", running(
            ri("message", 2, role="assistant", content=[{"type": "output_text", "text": "Visible reply."}]),
            ri("reasoning", 3, content=hidden), ri("custom_tool_call_output", 4, output="MARKER-OUTPUT"),
            item("CommandExecution", 5, command="gh pr create /srv/MARKER-DIR/project",
                 aggregated_output="https://github.com/orchard/bench/pull/42"),
            ev("token_count", 6, info={"last_token_usage": {"total_tokens": 25_000}, "model_context_window": 100_000,
                                       "total_token_usage": {"total_tokens": 900_000}},
               rate_limits={"marker": "MARKER-RATE"}),
            ri("message", 7, role="developer", content=hidden), ri("message", 8, role="user", content=hidden),
            ri("message", 9, role="assistant", phase="private", content=hidden),
            ev("message", 10, role="assistant", content=hidden),
            ri("message", 11, role="assistant", content=[{"type": "input_text", "text": "MARKER-INPUT"}, []]),
            ri("message", 12, role="assistant", content=hidden[0]),
            item("CommandExecution", 13, command=["/bin/zsh", "-lc", "pytest -q /srv/MARKER-TEST/path",
                                                   "MARKER-POSITIONAL"], aggregated_output="MARKER-FAILURE", exit_code=2),
            item("FileChange", 14, changes=[{"path": "src/notes.py", "diff": "MARKER-DIFF"}]),
            ev("token_count", 10, rate_limits={"limit_id": "codex", "primary": {
                "window_minutes": 300, "used_percent": 11, "resets_at": now + 60, "account": "MARKER-ACCOUNT"}}),
        ), now)
        with mock.patch.object(agents, "listing", return_value=None), mock.patch.object(codex, "read", wraps=codex.read) as read, \
                mock.patch.object(codex, "_projects", wraps=codex._projects) as projects, mock.patch.object(agents.time, "time", return_value=now):
            state = agents.snapshot()
            desk = next(a for _, a in agents.people(state) if a["id"] == "root")
            path.unlink()
            detail = agents.detail("root")
            assert detail["message"] == "Visible reply."
            assert detail == agents.detail("root")
            assert desk["context"] == detail["context"] == 0.25, (desk["context"], detail["context"])
            assert (detail["steps"], detail["pulls"]) == (
                ["Editing notes.py", "Running checks", "Running a command"], [])
            assert desk["trouble"] is detail["trouble"] is True
            assert state["usage"] == [{"provider": "codex", "limits": {"hours": {"used": 11, "resets": now + 60}}}]
            assert "MARKER" not in json.dumps([state, detail])
            assert "Visible reply." not in json.dumps(state)
            read.assert_called_once_with(studio=True, snapshot_time=now, home=home)
            projects.assert_not_called()
        agents.record(places.HISTORY, None, state, now)
        agents.record(places.HISTORY, state, {"rooms": [], "home": []}, now + 10)
        history = places.HISTORY.read_text()
        assert history.splitlines()
        assert "Visible reply." not in history and "MARKER" not in history
        assert "steps" not in json.dumps([state, history])
        assert '"context"' not in history
        public = json.dumps([state, detail]) + history
        for key in ("last_token_usage", "total_token_usage", "total_tokens", "model_context_window", "rate_limits"):
            assert json.dumps(key) not in public, key


def test_codex_refresh_root():
    from test_codex_daily import daily_home, measurement, turn

    native_root = common.codex_folder
    with daily_home() as home:
        old_cwd = Path.cwd()
        os.chdir(home.parent)
        try:
            root = use_root(Path.cwd())
            now = test_codex.BASE + 100
            first, second, linked = root / home.name, root / "other", root / "linked"
            for folder, sid in ((first, "first"), (second, "second")):
                inside, past = folder / f"inside-{sid}", root / f"past-{sid}"
                inside.mkdir(parents=True)
                past.mkdir()
                write_log(folder, sid, turn(sid, "old", str(past), measurement(thread=sid, turn_id="old"))
                          + turn(sid, "live", str(inside), t=11), test_codex.BASE + 20)
            linked.symlink_to(first, target_is_directory=True)
            for selected, other, sid in ((first, second, "first"), (second, first, "second"), (linked, second, "first")):
                missing_command = selected == linked
                with mock.patch.dict(os.environ, {"HOME": str(root), "CODEX_HOME": selected.name}), \
                        mock.patch.object(agents, "HOME", root if missing_command else root / "missing"), \
                        mock.patch.object(agents, "claude", return_value=None), \
                        mock.patch.object(agents, "listing", LISTING), mock.patch.object(agents.time, "time", return_value=now), \
                        mock.patch.object(agents, "codex_installed", wraps=agents.codex_installed) as installed, \
                        mock.patch.object(codex, "_rollouts", wraps=codex._rollouts) as walk, \
                        mock.patch.object(agents, "_codex_project", wraps=agents._codex_project) as live, \
                        mock.patch.object(agents, "_historical_cwd", wraps=agents._historical_cwd) as history:
                    resolve = mock.Mock(side_effect=[native_root(), other, other])
                    with mock.patch.object(common, "codex_folder", resolve), mock.patch.object(agents, "codex_folder", resolve), \
                            mock.patch.object(codex, "codex_folder", resolve):
                        state, _ = agents.build_snapshot()
                desks = [(project, a["id"]) for project, a in agents.people(state)]
                assert desks == [("No project", sid)], (selected.name, desks, resolve.call_count)
                assert state["usage"][0]["tokens"] == {"total": 9, "projects": [{"project": f"past-{sid}", "tokens": 9}]}
                assert resolve.call_count == 1, (selected.name, resolve.call_count)
                if missing_command:
                    installed.assert_called_once_with(selected)
                else:
                    installed.assert_not_called()
                assert walk.call_args.args[0] == selected / "sessions"
                assert live.call_args.args[1] == history.call_args.args[1] == selected
        finally:
            os.chdir(old_cwd)


def test_codex_unavailable_selection():
    from test_codex_daily import daily_home

    with daily_home() as home:
        root = use_root(home.parent)
        now = test_codex.BASE + 100
        path = write_log(home, "warm", running(), test_codex.BASE + 20)
        with mock.patch.object(agents.time, "time", return_value=now):
            codex.read(studio=True)
            assert path in codex._cache
            resolve = mock.Mock(side_effect=[None, home])
            with mock.patch.object(common, "codex_folder", resolve), mock.patch.object(agents, "codex_folder", resolve), \
                    mock.patch.object(codex, "codex_folder", resolve), mock.patch.object(agents, "listing", LISTING), \
                    mock.patch.object(agents, "claude", return_value=None):
                with mock.patch.object(agents, "HOME", root / "missing"):
                    state, _ = agents.build_snapshot()
                desks = [(project, a["id"]) for project, a in agents.people(state)]
                assert not state["rooms"] and not state["home"] and not state["usage"] and not codex._cache, (
                    desks, bool(codex._cache), resolve.call_count)
                resolve.assert_called_once_with()
                resolve.reset_mock()
                resolve.side_effect = [None, home]
                with mock.patch.object(codex, "read", wraps=codex.read) as read:
                    try:
                        agents.build_snapshot()
                    except agents._ClaudeNotFound:
                        pass
                    else:
                        raise AssertionError("the missing Claude command did not stop the refresh")
                resolve.assert_called_once_with()
                read.assert_not_called()


def test_keyed_codex_steps():
    import test_refresh_availability as f

    now = time.time()
    with f.studio() as (root, home, run, get):
        cwd = make_repo(root, "garden")
        private = [
            item("FileChange", 5, changes=[{"path": "MARKER-DIRECTORY/notes.py", "diff": "MARKER-DIFF"}]),
            item("CommandExecution", 6, command=["pytest", "-q", "MARKER-ARGV"],
                 description="MARKER-DESCRIPTION", aggregated_output="MARKER-SNAKE-OUTPUT",
                 aggregatedOutput="MARKER-CAMEL-OUTPUT"),
            item("CommandExecution", 7, command=["/bin/zsh", "-lc", "pytest -q MARKER-WRAPPER",
                                                  "MARKER-POSITIONAL"]),
            item("CommandExecution", 8, command=["MARKER-EXECUTABLE", "MARKER-ARGUMENT"]),
            item("McpToolCall", 9, tool="private__MARKER-TOOL", arguments="MARKER-ARGUMENTS"),
            ri("reasoning", 10, text="MARKER-REASONING"),
            ri("custom_tool_call_output", 11, output="MARKER-RESPONSE-OUTPUT"),
        ]
        path = write_log(home, "root", [*running(*private), ctx(t=12)],
                         mtime=now, meta={"id": "root", "cwd": str(cwd)})
        deadline = time.monotonic() + 5
        assert get("agent/root.json", deadline)[0] == 404
        board.refresh()
        state = f.keyed(get, "state.json", deadline)
        panel = f.keyed(get, "agent/root.json", deadline)
        expected = ["Running a command", "Running checks", "Running checks", "Editing notes.py"]
        assert panel["steps"] == expected, panel["steps"]
        assert panel["pulls"] == []
        assert get("agent/missing.json", deadline)[0] == 404
        assert get("agent/root.json", deadline, "wrong-key")[0] == 404
        assert "steps" not in json.dumps(state)
        public = json.dumps([state, panel])
        assert "MARKER" not in public
        agents.record(places.HISTORY, None, state, state["now"])
        agents.record(places.HISTORY, state, {"rooms": [], "home": []}, state["now"] + 10)
        history = places.HISTORY.read_text()
        assert "notes.py" not in history and "steps" not in history

        older = write_log(home, "duplicate-old", [*running(item(
            "FileChange", 5, changes=[{"path": "old.py"}])), ctx(t=11)],
            mtime=now + 1, meta={"id": "root", "cwd": str(cwd)})
        newer = write_log(home, "duplicate-new", [*running(item(
            "FileChange", 5, changes=[{"path": "new.py"}])), ctx(t=11)],
            mtime=now + 2, meta={"id": "root", "cwd": str(cwd)})
        board.refresh()
        assert f.keyed(get, "agent/root.json", time.monotonic() + 5)["steps"] == ["Editing new.py"]

        replacement = write_log(home, "duplicate-new", [*running(item(
            "FileChange", 5, changes=[{"path": "changed.py"}])), ctx(t=11)],
            mtime=now + 3, meta={"id": "root", "cwd": str(cwd)})
        with mock.patch.object(agents, "recap", side_effect=RuntimeError("fixture refresh failure")):
            board.refresh()
        failed = f.keyed(get, "state.json", time.monotonic() + 5)
        assert failed["error"] == board.UNREADABLE
        assert f.keyed(get, "agent/root.json", time.monotonic() + 5)["steps"] == ["Editing new.py"]
        board.refresh()
        assert f.keyed(get, "agent/root.json", time.monotonic() + 5)["steps"] == ["Editing changed.py"]

        path.unlink()
        replacement.unlink()
        older.unlink()
        with mock.patch.object(codex, "_parts", side_effect=AssertionError("unexpected child reread")), \
                mock.patch.object(codex, "read", side_effect=AssertionError("unexpected child read")):
            assert get("agent/root.json", time.monotonic() + 5)[0] == 200
        board.refresh()
        assert get("agent/root.json", time.monotonic() + 5)[0] == 404

        collision = write_log(home, "collision", [*running(item(
            "FileChange", 5, changes=[{"path": "codex-only.py"}])), ctx(t=11)],
            mtime=now + 4, meta={"id": "root", "cwd": str(cwd)})
        board.refresh()
        assert f.keyed(get, "agent/root.json", time.monotonic() + 5)["steps"] == ["Editing codex-only.py"]
        f.claude_log(root, run, cwd, [text("Claude owns this shared ID")], sid="root")
        board.refresh()
        state = f.keyed(get, "state.json", time.monotonic() + 5)
        claude = f.keyed(get, "agent/root.json", time.monotonic() + 5)
        claude_desk = next(row for _, row in agents.people(state) if row["id"] == "root")
        assert "codex-only.py" not in json.dumps(claude_desk)
        assert claude["action"] == "claude" and "codex-only.py" not in json.dumps(claude)


def test_studio_context_refresh():
    def count(t, used, window, total):
        return ev("token_count", t, info={"last_token_usage": {"total_tokens": used}, "model_context_window": window,
                                         "total_token_usage": {"total_tokens": total}})

    def check(expected):
        (_, desk), = agents.people(agents.snapshot())
        assert desk["id"] == "root"
        actual = desk["context"], agents.detail("root")["context"]
        assert actual == (expected, expected), (expected, actual)

    now = int(time.time())
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home, mock.patch.object(test_codex, "BASE", now - 10):
        use_root(tmp)
        with mock.patch.object(agents, "listing", return_value=None), mock.patch.object(agents.time, "time") as clock:
            clock.return_value = now
            first = count(2, 80, 100, 800)
            write_log(home, "root", running(first), now)
            check(0.8)

            clock.return_value = now + 1
            path = write_log(home, "root", running(first, count(3, 30, 200, 900),
                                                   ev("task_started", 4), count(5, 999, 0, 1000)), now + 1)
            with path.open("a") as log:
                log.write('{"type":"event_msg","payload":{"type":"token_count"\n')
            os.utime(path, (now + 1, now + 1))
            check(0.15)

            clock.return_value = now + 2
            with path.open("a") as log:
                log.write(json.dumps(count(6, 0, 200, 1100)) + "\n")
            os.utime(path, (now + 2, now + 2))
            check(0.0)

            clock.return_value = now + 3
            write_log(home, "root", running(), now + 3)
            check(None)

            clock.return_value = now + 4
            write_log(home, "root", running(count(7, 40, 200, 1200), *test_codex.padding()), now + 4)
            with mock.patch.object(agents, "CAP", 2048):
                check(None)

            clock.return_value = now + 4 + agents.KEEP_SECONDS + 1
            assert not agents.people(agents.snapshot())
            assert agents.detail("root") is None


def test_studio_context_bounds():
    def count(used, window):
        return ev("token_count", 2, info={"last_token_usage": {"total_tokens": used}, "model_context_window": window})

    now = int(time.time())
    maximum = 2 ** 63 - 1
    valid = [(count(maximum, maximum), 1.0), (count(maximum, 1), 1.0), (count(1, 3), 0.33), (count(0, maximum), 0.0)]
    invalid = (-1, True, 1.5, "1", None, float("nan"), float("inf"), maximum + 1, 10 ** 400)
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home, mock.patch.object(test_codex, "BASE", now - 10):
        expected = {}
        for i, (record, fraction) in enumerate(valid):
            sid = f"valid-{i}"
            write_log(home, sid, running(record), now)
            expected[sid] = fraction
        for i, value in enumerate(invalid):
            for sid, record in ((f"used-{i}", count(value, 3)), (f"window-{i}", count(1, value))):
                write_log(home, sid, running(record), now)
                expected[sid] = None
        for sid, records in (
            ("zero-window", [count(1, 0)]),
            ("list-info", [ev("token_count", 2, info=[])]),
            ("missing-halves", [ev("token_count", 2, info={"last_token_usage": {"total_tokens": 1}}),
                                ev("token_count", 3, info={"model_context_window": 3})]),
            ("lifetime-only", [ev("token_count", 2, info={"total_token_usage": {"total_tokens": 1}, "model_context_window": 3})]),
            ("response-item", [ri("token_count", 2, info={"last_token_usage": {"total_tokens": 1}, "model_context_window": 3})]),
        ):
            write_log(home, sid, running(*records), now)
            expected[sid] = None
        write_log(home, "oversized-suffix", running(count(1, 3), count(maximum + 1, 1)), now)
        expected["oversized-suffix"] = 0.33

        rows = codex.read(now, studio=True)
        assert rows.keys() == expected.keys()
        for sid, fraction in expected.items():
            actual = rows[sid][0]["context"], codex.detail(sid, rows)["context"]
            assert actual == (fraction, fraction), (sid, fraction, actual)
        assert all(agent["context"] is None for agent, _ in codex.sessions(now))


def test_no_codex_changes_nothing():
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home:
        root = use_root(tmp)
        transcript(root, "-x-app", "s1", [text("hi")])
        rows = [{"sessionId": "s1", "cwd": "/x/app", "name": "Alpha", "status": "busy"}]

        def without_now():
            places._labels.clear()
            places._known.clear()
            state = agents.snapshot()
            del state["now"]
            return state

        with mock.patch.object(agents, "listing", return_value=rows):
            home.rmdir()
            missing = without_now()
            home.mkdir()
            mode = home.stat().st_mode & 0o777
            home.chmod(0)
            try:
                blocked = without_now()
            finally:
                home.chmod(mode)
            (home / "config.toml").write_text("config")
            (home / "auth.json").write_text("{}")
            (home / "sessions").mkdir()
            empty = without_now()
            with mock.patch.object(codex, "read", return_value=codex._StudioRows(limits=None)):
                claude_only = without_now()
            assert missing == blocked == empty == claude_only

        with mock.patch.object(test_codex, "BASE", int(time.time()) - 100):
            write_log(home, "without-claude", running())
        with mock.patch.object(agents, "listing", return_value=[]):
            agents.snapshot()
            assert agents.detail("without-claude") is not None


def test_published_thread_link():
    now = test_codex.BASE + 60
    sid = "019abcd0-1234-7123-89ab-0123456789ab"
    href = "codex://threads/" + sid
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home, \
            mock.patch.object(time, "time", return_value=now) as clock, \
            mock.patch.object(agents, "listing", return_value=[]) as listing, \
            mock.patch("history._counted", {}), mock.patch.object(board, "source", agents), \
            mock.patch.object(agents, "PLAN", Path(tmp) / "plan.json"), \
            mock.patch.object(board, "shared", {"state": {}, "previous": None}):
        root = use_root(tmp)
        path = write_log(home, "fixture", running(), now, {"id": sid})
        board.refresh()
        (_, desk), = agents.people(board.shared["state"])
        assert desk["id"] == sid and desk["state"] == "Working"
        assert "codex://" not in json.dumps(board.shared["state"]) and desk["action"] == "codex"
        expected = {**desk, "steps": [], "message": None, "link": href, "action": "codex", "title": "Please fix the login page."}
        with mock.patch.object(codex, "read", wraps=codex.read) as read:
            for _ in range(2):
                panel = agents.detail(sid)
                assert panel["link"] == href, panel["link"]
                assert panel == expected
            read.assert_not_called()

        write_log(home, "fixture", running(ev("task_complete", 65, last_agent_message="Finished.")), now + 5, {"id": sid})
        clock.return_value = now + 5 + agents.HOME_SECONDS + 1
        board.refresh()
        good = board.shared["state"]
        (gone_home,) = good["home"]
        assert gone_home["id"] == sid and gone_home["action"] == "codex" and "codex://" not in json.dumps(good)
        panel = agents.detail(sid)
        assert panel == {**{k: v for k, v in gone_home.items() if k != "project"},
                         "steps": [], "message": "Finished.", "link": href, "action": "codex", "title": "Please fix the login page."}
        (worked,) = lines_of(places.HISTORY)
        assert worked["id"] == sid and "link" not in worked and "action" not in worked
        assert "codex://" not in json.dumps(worked)

        transcript(root, "-x-app", sid, [user("Check the indexes"), text("Claude wins.")])
        listing.return_value = [{"sessionId": sid, "cwd": "/x/app", "name": "Alpha", "status": "busy"}]
        board.refresh()
        claude = agents.detail(sid)
        assert claude["message"] == "Claude wins." and claude["link"] is None and claude["action"] == "claude"
        assert (claude["title"], claude["request"]) == ("Alpha", "Check the indexes")
        published = agents._lookup[1]
        assert sid not in published and sid not in published._panels
        assert "codex://" not in json.dumps(board.shared["state"])
        listing.return_value = []
        board.refresh()
        assert agents.detail(sid) == panel
        good = board.shared["state"]

        path.unlink()
        assert agents.detail(sid) == panel
        with mock.patch.object(agents, "recap", side_effect=RuntimeError("recap failed")):
            board.refresh()
        assert board.shared["state"] == {**good, "error": board.UNREADABLE}
        assert agents.detail(sid) == panel
        board.refresh()
        assert agents.detail(sid) is None

        stamp = clock.return_value
        write_log(home, "fixture", running(), stamp, {"id": sid})
        clock.return_value = stamp + agents.KEEP_SECONDS
        board.refresh()
        assert agents.detail(sid)["link"] == href and "codex://" not in json.dumps(board.shared["state"])
        clock.return_value += 1
        board.refresh()
        assert agents.detail(sid) is None


def test_codex_snapshot_reads_only_its_files():
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home, mock.patch.object(test_codex, "BASE", int(time.time()) - 100):
        root = use_root(tmp)
        (home / "config.toml").write_text("MARKER-CONFIG")
        (home / "auth.json").write_text('{"token":"MARKER-AUTH"}')
        (home / "archived_sessions").mkdir()
        arch = write_log(root / "elsewhere", "arch", running())
        arch.rename(home / "archived_sessions" / arch.name)
        workspace = home / "workspace"
        git = workspace / ".git"
        git.mkdir(parents=True)
        (git / "config").write_text('[remote "origin"]\n    url = https://example.invalid/team/project.git\n')
        real_root = root.resolve()
        alias = real_root / "workspace-link"
        alias.symlink_to(workspace, target_is_directory=True)
        write_log(home, "ok", [ev("task_started", 0), ri("reasoning", 2, encrypted_content="MARKER-REASON"),
                               call(3, "c", PLAIN), ri("custom_tool_call_output", 4, call_id="c", output="MARKER-OUTPUT"),
                               item("CommandExecution", 5, aggregated_output="MARKER-OUTPUT"),
                               item("AgentMessage", 6, text="MARKER-AGENT")],
                  meta={"cwd": str(alias), "creator_account_id": "MARKER-ACCOUNT", "creator_user_id": "MARKER-USER"})
        expected = [("No project", "ok")]
        for folder in (home, home.parent):
            (folder / ".git").mkdir()
            (folder / ".git" / "config").write_text("MARKER-GIT")
        (root / "outside" / ".git").mkdir(parents=True)
        (root / "notes" / "sub").mkdir(parents=True)
        (home / "link").symlink_to(root / "notes" / "sub", target_is_directory=True)
        person = real_root / "person"
        (person / ".git").mkdir(parents=True)
        (person / ".git" / "config").write_text("MARKER-PERSON")
        (person / "notes").mkdir()
        (real_root / "person-link").symlink_to(person, target_is_directory=True)
        for sid, cwd, room in (("inside", workspace / "..", "No project"),
                               ("up-two", workspace / "../..", "Home folder"),
                               ("up-one", home / "..", "Home folder"),
                               ("outside", home / "../outside", "outside"),
                               ("linked", home / "link/..", "notes"),
                               ("person", person, "person"),
                               ("person-notes", person / "notes", "person"),
                               ("person-link", real_root / "person-link", "person")):
            write_log(home, sid, [ev("task_started", 0)], meta={"cwd": str(cwd)})
            expected.append((room, sid))
        case_alias = home.resolve().with_name(home.name.swapcase()) / workspace.name
        if os.path.exists(case_alias):
            write_log(home, "case-alias", [ev("task_started", 0)], meta={"cwd": str(case_alias)})
            expected.append(("No project", "case-alias"))
        opened, real = [], io.open

        def spy(file, *args, **kwargs):
            if isinstance(file, (str, os.PathLike)):
                opened.append(os.path.realpath(file))
            return real(file, *args, **kwargs)

        with mock.patch("builtins.open", spy), mock.patch("io.open", spy), mock.patch.object(agents, "listing", return_value=[]):
            with mock.patch.dict(os.environ, {"HOME": str(real_root)}):
                state = agents.snapshot()
                detail = agents.detail("ok")
        assert os.path.realpath(home.parent / ".git" / "config") not in opened, opened
        inside = os.path.realpath(home / "sessions") + os.sep
        index = os.path.realpath(home / "session_index.jsonl")
        home_prefixes = (os.path.realpath(home) + os.sep, os.path.realpath(case_alias.parent) + os.sep)
        codex_paths = [p for p in opened if p.startswith(home_prefixes)]
        assert any(p.startswith(inside) for p in codex_paths), "the spy saw no Codex logs"
        assert all(p.startswith(inside) or p == index for p in codex_paths), codex_paths
        seated = [(project, a["id"]) for project, a in agents.people(state)]
        assert sorted(seated) == sorted(expected), seated
        assert detail is not None and detail["id"] == "ok"
        assert "MARKER" not in json.dumps(state)
        assert "MARKER" not in json.dumps(detail)

        use_root(tmp)  # The separate HOME scenario starts with fresh room names.
        opened.clear()
        with mock.patch("builtins.open", spy), mock.patch("io.open", spy), mock.patch.object(agents, "listing", return_value=[]):
            with mock.patch.dict(os.environ, {"HOME": str(real_root / "person-link")}):
                state = agents.snapshot()
        assert os.path.realpath(person / ".git" / "config") not in opened, opened
        seated = {a["id"]: project for project, a in agents.people(state)}
        assert [seated[sid] for sid in ("person", "person-link", "person-notes")] == ["Home folder", "Home folder", "notes"], seated


def test_codex_work_reaches_the_day_recap():
    agents._counted.clear()
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home, mock.patch.object(test_codex, "BASE", int(time.time()) - 100):
        use_root(tmp)
        write_log(home, "recap", running())
        with mock.patch.object(agents, "listing", return_value=[]):
            (_, working), = agents.people(agents.snapshot())
            a = {**working, "id": "cx", "family": "codex-sol", "since": NOON - 100}
            idle = {**a, "state": "Idle", "since": NOON + 10, "done": True}
            working_rows = codex._StudioRows({"cx": (a, "/x/app", [], [], None)}, limits=None)
            idle_rows = codex._StudioRows({"cx": (idle, "/x/app", [], [], None)}, limits=None)
            with mock.patch.object(codex, "read", return_value=working_rows):
                first = {**agents.snapshot(), "now": NOON}
            agents.record(places.HISTORY, None, first, NOON)
            with mock.patch.object(codex, "read", return_value=idle_rows):
                second = {**agents.snapshot(), "now": NOON + 20}
            agents.record(places.HISTORY, first, second, NOON + 20)
        assert [(x["id"], x["project"], x["family"], x["seconds"]) for x in lines_of(places.HISTORY)] == [
            ("cx", "app", "codex-sol", 110)]
        recap = agents.recap(places.HISTORY, NOON + 20, second["rooms"])
        project = next(p for p in recap["projects"] if p["project"] == "app")
        assert [(x["name"], x["seconds"]) for x in project["agents"]] == [(a["name"], 110)]


def test_codex_refresh_faster_than_claude():
    now = time.time()
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home, within(60), mock.patch.object(test_codex, "BASE", int(now) - 100):
        root = use_root(tmp)
        test_codex.write_codex_workload(home, now)
        rows = []
        for n in range(200):
            claude = []
            for turn in range(2):
                claude.append({"type": "user", "message": {"role": "user", "content": "go"}})
                for k in range(5):
                    claude += [{"type": "assistant", "message": {"model": "claude-opus-5-5", "content": [{"type": "thinking", "thinking": "t" * 1500}]}},
                               {"type": "assistant", "message": {"model": "claude-opus-5-5", "content": [{"type": "tool_use", "id": f"t{turn}{k}", "name": "Bash", "input": {"command": "ls"}}]}},
                               {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": f"t{turn}{k}", "content": "r" * 4000}]}}]
            transcript(root, "-x-app", f"c{n}", claude)
            rows.append({"sessionId": f"c{n}", "cwd": "/x/app", "status": "busy"})

        best = {"codex": float("inf"), "claude": float("inf")}
        with mock.patch.object(agents, "listing", return_value=[]):
            for _ in range(3):
                start = time.process_time()
                state = agents.snapshot()
                best["codex"] = min(best["codex"], time.process_time() - start)
                assert len(agents.people(state)) == 200, "Codex snapshot must show 200 agents"
        with mock.patch.object(agents, "listing", return_value=rows), \
                mock.patch.object(codex, "read", return_value=codex._StudioRows(limits=None)):
            for _ in range(3):
                agents._digests.clear()
                agents._followed.clear()
                agents._names.clear()
                start = time.process_time()
                state = agents.snapshot()
                best["claude"] = min(best["claude"], time.process_time() - start)
                assert len(agents.people(state)) == 200, "Claude snapshot must show 200 agents"
        assert best["codex"] < best["claude"], f"codex {best['codex']:.3f} s, claude {best['claude']:.3f} s"


def test_demo_seats_codex_beside_claude():
    pictures = ast.parse((test_readme.ROOT / "_tools/pictures.py").read_text())
    crowd = next(ast.literal_eval(n.value) for n in pictures.body
                 if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "CROWD")
    for cast in (demo.CAST, demo.CAST + crowd):
        with mock.patch.object(demo, "CAST", cast), mock.patch.object(demo, "clock", return_value=demo.LOOP + 25):
            room = next(r for r in demo.snapshot()["rooms"] if r["project"] == "recipe-box")
            families = [a["family"].startswith("codex") for a in room["agents"]]
            assert any(families) and not all(families), room


def test_readme_names_codex_sessions():
    def names_codex(readme):
        intro = readme.split("# pixel-agent-pals\n", 1)[1].strip().split("\n\n", 1)[0]
        cast = readme.split("## Who's who\n", 1)[1].split("![", 1)[0]
        return all("codex session" in prose.lower() for prose in (intro, cast))

    readme = test_readme.README
    assert names_codex(readme), "Name Codex sessions in the introduction and Who's who"
    assert not names_codex(re.sub("codex session", "codex run", readme, flags=re.I))


def test_codex_installed_never_raises():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        (tmp / "file").write_text("x")
        (tmp / "locked").mkdir()
        (tmp / "locked" / ".codex").mkdir()
        (tmp / "locked").chmod(0)
        try:
            for path, installed in ((tmp, True), (tmp / "missing", False), (tmp / "file", False), (tmp / "locked" / ".codex", False)):
                with mock.patch.dict(os.environ, {"CODEX_HOME": str(path)}):
                    assert agents.codex_installed() is installed, path
        finally:
            (tmp / "locked").chmod(0o700)
        with mock.patch.dict(os.environ, {"HOME": str(tmp)}):
            os.environ.pop("CODEX_HOME", None)
            assert agents.codex_folder() == tmp / ".codex"
            os.environ["CODEX_HOME"] = "~/x"
            assert agents.codex_folder() == tmp / "x"


def test_invalid_codex_home_is_unavailable_to_readers():
    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(test_codex, "BASE", int(time.time()) - 100):
        write_log(Path(tmp) / ".codex", "default", running())
        with mock.patch.dict(os.environ, {"HOME": tmp, "CODEX_HOME": "~_pals_no_such_user_6d85/codex"}):
            assert codex.sessions() == []
            assert codex.read() == {}


def test_invalid_codex_home_is_unavailable_to_studio():
    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(test_codex, "BASE", int(time.time()) - 100):
        root = use_root(tmp)
        write_log(root / ".codex", "default", running())
        good = {"now": 1, "rooms": [{"project": "app", "agents": []}], "home": [], "today": None, "tokens": None, "plan": None}
        with mock.patch.dict(os.environ, {"HOME": tmp, "CODEX_HOME": "~_pals_no_such_user_6d85/codex"}), \
                mock.patch.object(agents, "claude", return_value=None), mock.patch.object(agents, "listing", LISTING):
            with mock.patch.object(agents, "HOME", root / "missing"), mock.patch.object(board, "shared", {"state": good, "previous": None}):
                board.refresh()
                state = board.shared["state"]
                assert "error" not in state and state["rooms"] == [] and state["home"] == [], state
            with mock.patch.object(board, "shared", {"state": good, "previous": None}):
                board.refresh()
                assert board.shared["state"] == {**good, "error": board.NOT_FOUND}, board.shared["state"]


def test_codex_alone_shows_its_sessions():
    now = time.time()
    done = type("Done", (), {"stdout": "[]"})
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home, mock.patch.object(test_codex, "BASE", int(now) - 100), \
            mock.patch.dict(agents._followed, clear=True):
        root = use_root(tmp)
        write_log(home, "solo", running())
        reply = {"type": "assistant", "sessionId": "s1", "cwd": str(root), "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(now)),
                 "message": {"id": "m1", "model": "claude-opus-5-5", "usage": {"input_tokens": 42}, "content": []}}
        transcript(root, "-x-app", "s1", [reply])  # what a Claude Code that is gone leaves behind
        log = root / "projects" / "-x-app" / "s1.jsonl"
        agents.follow(log)
        assert log in agents._followed
        plan = root / "plan.json"
        plan.write_text(json.dumps({"five_hour": {"used_percentage": 5, "resets_at": now + 3600}}))
        projects = mock.Mock()
        projects.exists.side_effect = projects.glob.side_effect = PermissionError("projects")
        agents._usage.clear()
        for claude_home in (root / "missing", root):  # no folder, and a folder without its command
            stale_room = {"stale": ["app", now - agents.KEEP_SECONDS - 1]}
            with mock.patch.object(agents, "HOME", claude_home), mock.patch.object(agents, "PLAN", plan), mock.patch.object(agents, "claude", return_value=None), \
                    mock.patch.object(agents, "listing", LISTING), mock.patch.object(board, "shared", {"state": None, "previous": None}), mock.patch.object(agents.subprocess, "run", return_value=done) as run, \
                    mock.patch.object(agents, "session_info", wraps=agents.session_info) as sessions, \
                    mock.patch.object(agents, "recent_leads", wraps=agents.recent_leads) as leads, mock.patch.object(agents, "plan", wraps=agents.plan) as read_plan, \
                    mock.patch.object(agents, "PROJECTS", projects), mock.patch.dict(agents._rooms, stale_room), \
                    mock.patch.object(agents, "modified", wraps=agents.modified) as modified:
                board.refresh()
                assert mock.call(log) not in modified.call_args_list, "Codex-only refresh checked a cached Claude transcript"
                assert "stale" not in agents._rooms, "Codex-only refresh did not prune a stale room"
                state = board.shared["state"]
                assert "error" not in state, state
                assert [(r["project"], [a["id"] for a in r["agents"]]) for r in state["rooms"]] == [("app", ["solo"])], state["rooms"]
                assert state["tokens"] == {"total": 0, "projects": []} and state["plan"] is None, state
                solo = state["rooms"][0]["agents"][0]
                assert agents.detail("solo") == {**solo, "steps": [], "message": None, "title": "Please fix the login page."}
                for fake in (run, sessions, leads, read_plan, projects.exists, projects.glob):
                    fake.assert_not_called()
        work = Path(tmp) / "codex" / "work"
        work.mkdir()
        write_log(home, "inside", [ev("task_started", 0), rec("turn_context", 1, model="gpt-6.2-sol", cwd=str(work))])
        with mock.patch.dict(os.environ, {"HOME": tmp, "CODEX_HOME": "~/codex"}), mock.patch.object(agents, "HOME", root / "missing"), \
                mock.patch.object(agents, "listing", LISTING):
            rooms = {r["project"]: [a["id"] for a in r["agents"]] for r in agents.snapshot()["rooms"]}
            assert "inside" in rooms.get("No project", []), rooms
        (Path(tmp) / "file").write_text("x")
        locked = Path(tmp) / "locked"
        (locked / ".codex").mkdir(parents=True)
        locked.chmod(0)
        try:
            for folder in (home / "missing", Path(tmp) / "file", locked / ".codex"):  # Codex is not there: Claude Code's missing command is reported
                good = {"now": 1, "rooms": [], "home": [], "today": None, "tokens": None, "plan": None}
                with mock.patch.object(agents, "HOME", root), mock.patch.object(agents, "claude", return_value=None), mock.patch.object(agents, "listing", LISTING), \
                        mock.patch.object(board, "shared", {"state": good, "previous": None}), mock.patch.dict(os.environ, {"CODEX_HOME": str(folder)}):
                    board.refresh()
                    assert board.shared["state"] == {**good, "error": board.NOT_FOUND}, board.shared["state"]
        finally:
            locked.chmod(0o700)


def test_keyed_codex_pulls():
    from test_codex_commands import CREATE, SHELL_CREATE

    _check_keyed_codex_pulls(CREATE + ["--title", "MARKER"], CREATE, CREATE + ["--dry-run"])
    _check_keyed_codex_pulls(["sh", "-c", "gh pr create --title 'MARKER TITLE'"],
                            SHELL_CREATE, ["sh", "-c", "gh pr create --dry-run"])


def _check_keyed_codex_pulls(initial, creation, dry_run):
    import test_refresh_availability as f
    from test_agents import call as claude_call
    from test_codex_commands import PULL_URL, _pull_item

    sid = "019abcd0-1234-7123-89ab-0123456789ab"
    path = f"agent/{sid}.json"
    rejected = PULL_URL[:-2] + "99"
    newer_url = PULL_URL[:-2] + "43"
    claude_url = PULL_URL[:-2] + "76"
    private_receipt = ("MARKER", rejected, "aggregated_output", "aggregatedOutput", '"command"',
                       "gh pr create", "/bin/zsh", '"-lc"', '"-c"', "--title", "--fill", "--dry-run")
    with f.studio() as (root, home, run, get):
        cwd = make_repo(root, "garden")
        now = time.time()
        meta = {"id": sid, "cwd": str(cwd)}
        log = write_log(home, sid, running(
            _pull_item("MARKER " + rejected, command=creation),
            _pull_item(command=initial, t=3),
            item("FileChange", 4, changes=[{"path": "src/notes.py"}]),
            ev("token_count", 5, info={"last_token_usage": {"total_tokens": 25_000}, "model_context_window": 100_000}),
            ri("message", 6, role="assistant", content=[{"type": "output_text", "text": "Invented reply."}]),
        ), now, meta)

        def published(expected, action="codex"):
            deadline = time.monotonic() + 5
            state = f.keyed(get, "state.json", deadline)
            panel = f.keyed(get, path, deadline)
            desk, = (row for _, row in agents.people(state) if row["id"] == sid)
            assert desk["pulls"] == panel["pulls"] == expected, (desk["pulls"], panel["pulls"], expected)
            assert desk["id"] == panel["id"] == sid
            assert desk["action"] == panel["action"] == action
            if action == "codex":
                assert desk["context"] == panel["context"]
                assert desk["link"] is None and panel["link"] == "codex://threads/" + sid
            public = json.dumps([state, panel])
            for private in private_receipt:
                assert private not in public, private
            assert "steps" not in json.dumps(state) and "Invented reply." not in json.dumps(state)
            return state, panel

        deadline = time.monotonic() + 5
        assert get(path, deadline)[0] == 404
        board.refresh()
        state, panel = published([PULL_URL])
        for route in ("state.json", path):
            for key in ("wrong-key", ""):
                assert get(route, deadline, key)[0] == 404, (route, key)
        assert panel["context"] == 0.25
        assert panel["steps"] == ["Editing notes.py", "Running a command", "Running a command"]
        assert panel["message"] == "Invented reply."
        agents.record(places.HISTORY, None, state, state["now"])
        agents.record(places.HISTORY, state, {"rooms": [], "home": []}, state["now"] + 10)
        history = places.HISTORY.read_text()
        assert history.splitlines()
        for private in (*private_receipt, PULL_URL, "steps", "Invented reply."):
            assert private not in history, private

        log.unlink()
        with mock.patch.object(codex, "_parts", side_effect=AssertionError("unexpected log scan")), \
                mock.patch.object(codex, "read", side_effect=AssertionError("unexpected log read")):
            for _ in range(2):
                assert f.keyed(get, path, time.monotonic() + 5) == panel

        write_log(home, "duplicate-old", running(_pull_item(command=creation)), now + 1, meta)
        write_log(home, "duplicate-new", running(_pull_item(newer_url, command=creation)), now + 2, meta)
        board.refresh()
        published([newer_url])
        write_log(home, "duplicate-new", running(_pull_item(rejected, command=dry_run)), now + 3, meta)
        with mock.patch.object(agents, "recap", side_effect=RuntimeError("fixture refresh failure")):
            board.refresh()
        failed, _ = published([newer_url])
        assert failed["error"] == board.UNREADABLE
        board.refresh()
        published([])

        write_log(home, "duplicate-new", running(_pull_item(newer_url, command=creation)), now + 4, meta)
        board.refresh()
        published([newer_url])
        result = {"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "create", "content": claude_url}]}}
        f.claude_log(root, run, cwd, [claude_call("Bash", "create", command="gh pr create --fill"), result], sid=sid)
        board.refresh()
        published([claude_url], action="claude")


def test_pull_ownership():
    from test_codex_commands import PULL_URL, _pull_item
    from test_helpers import CP, HELPER_KEYS, NOW, XC, XP, desks, mixed, sid

    native_url = PULL_URL[:-2] + "85"
    title, request = "Review the recipe index before the cookbook goes live", "Count the imported recipe cards"
    with mixed() as f:
        write_log(f.home, sid(XC), [ev("task_started", 0), ctx(), test_codex.asked(title),
                                    test_codex.asked(request, 2), _pull_item()], NOW, {"cwd": str(f.codex_room)})
        write_log(f.home, "native-codex", running(_pull_item(native_url)), NOW,
                  test_codex.spawned(sid(XP), "Native Codex"))
        assert desks(f.snapshot())[sid(XC)]["pulls"] == agents.detail(sid(XC))["pulls"] == [PULL_URL]
        child_panel = agents.detail(sid(XC))
        assert (child_panel["title"], child_panel["request"]) == (title, request)
        f.save((CP, XC))
        state = f.snapshot()
        attached = desks(state)
        assert sid(XC) not in attached and agents.detail(sid(XC)) is None
        published = agents._lookup[1]
        assert sid(XC) not in published and sid(XC) not in published._panels
        for parent, child in ((CP, sid(XC)), (XP, "native-codex")):
            desk, panel = attached[sid(parent)], agents.detail(sid(parent))
            assert desk["pulls"] == panel["pulls"] == []
            assert panel["subagents"] == desk["subagents"]
            assert set(next(helper for helper in panel["subagents"] if helper["id"] == child)) == HELPER_KEYS
            assert all(set(helper) == HELPER_KEYS for helper in panel["subagents"])
            assert all(value not in json.dumps(panel) for value in (title, request))
        assert PULL_URL not in json.dumps(state) and native_url not in json.dumps(state)
        f.path.unlink()
        restored = desks(f.snapshot())
        assert {key: row["pulls"] for key, row in restored.items() if row["pulls"]} == {sid(XC): [PULL_URL]}
        assert agents.detail(sid(XC))["pulls"] == [PULL_URL]
        child_panel = agents.detail(sid(XC))
        assert (child_panel["title"], child_panel["request"]) == (title, request)


def test_codex_row_boundaries():
    now = time.time()
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home:
        use_root(tmp)
        path = write_log(home, "desk", running(), now)
        agent, _, _, _, _ = codex.read(now, studio=True)["desk"]
        gallery = {"desk": (agent, None, [], ["Editing units.py"], "Gallery reply.")}
        assert codex.detail("desk", gallery) == {
            **agent, "steps": ["Editing units.py"], "message": "Gallery reply.", "link": None}
        rows = codex._StudioRows({"desk": (agent, "/x/app", [], ["Running checks"], "Studio reply.")}, limits=None)
        rows._panels["desk"] = {"title": "Review recipes"}
        path.unlink()
        with mock.patch.object(agents, "listing", return_value=[]), mock.patch.object(codex, "read", return_value=rows):
            assert agents.people(agents.snapshot()) == [("app", agent)]
            assert agents.detail("desk") == {
                **agent, "steps": ["Running checks"], "message": "Studio reply.", "link": None, "title": "Review recipes"}


def test_codex_panel_text():
    now = time.time()
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home:
        index = home / "session_index.jsonl"
        index.write_text('{"id":"desk","thread_name":"Older valid title"}\n{"id":"desk","thread_name":"---"}\n')
        path = write_log(home, "desk", running(), now)
        rows = codex.read(now, studio=True)
        full = codex.read(now)
        assert type(full) is dict and type(rows) is codex._StudioRows
        for mapping in (full, rows):
            assert type(mapping["desk"]) is tuple and len(mapping["desk"]) == 5
        pair, = codex.sessions(now)
        assert type(pair) is tuple and len(pair) == 2
        full_agent, _, _, full_steps, full_message = full["desk"]
        link = codex._thread_link("desk")
        assert codex.detail("desk", full) == {**full_agent, "steps": full_steps, "message": full_message, "link": link}
        agent, _, _, steps, message = rows["desk"]
        legacy = {**agent, "steps": steps, "message": message, "link": link}
        plain = {"desk": rows["desk"]}
        fixture = codex._StudioRows(plain, limits=None)
        empty = codex._StudioRows(plain, limits=None)
        assert codex.detail("desk", fixture) == codex.detail("desk", plain) == legacy
        fields = {"title": "Review the recipe index", "request": "Count the imported recipe cards"}
        fixture._panels.update(desk=fields, wrong=fields)
        assert codex.detail("wrong", fixture) is None
        fixture["wrong"] = rows["desk"]
        assert codex.detail("wrong", fixture) is None
        detail = codex.detail("desk", fixture)
        assert detail == {**legacy, **fields}
        detail["title"] = "Edited response"
        assert codex.detail("desk", fixture) == {**legacy, **fields}
        assert codex.detail("desk", fixture.copy()) == {**legacy, **fields}
        assert codex.detail("desk", empty) == codex.detail("desk", plain) == legacy
        assert not fields.keys() & (agent.keys() | full_agent.keys())
        path.unlink()
        detail = codex.detail("desk", rows)
        assert (detail["name"], detail.get("title")) == ("Fix the login page.", "Please fix the login page.")
        assert "request" not in detail

        same_site = [test_codex.asked("Read https://reports.example/a"), test_codex.asked("Read https://reports.example/b")]
        write_log(home, "desk", same_site, now)
        detail = codex.detail("desk", codex.read(now, studio=True))
        assert detail["title"] == "Read reports.example" and "request" not in detail
        write_log(home, "desk", [ctx()], now)
        detail = codex.detail("desk", codex.read(now, studio=True))
        assert detail["name"] == "Unnamed agent" and not {"title", "request"} & detail.keys()

        wrong = {"type": "UserMessage", "content": [{"type": "image", "text": "Fake image"}]}
        write_log(home, "desk", [
            ri("item_completed", 1, item=wrong), test_codex.asked("Real request"),
            item("UserMessage", 2, content=[{"type": "text", "text": "   "}]),
            ev("other", 3, item={**wrong, "content": [{"type": "text", "text": "Fake event"}]}),
            item("CommandExecution", 4), ev("task_complete", 5, last_agent_message="Finished"), ev("task_started", 6),
        ], now)
        detail = codex.detail("desk", codex.read(now, studio=True))
        assert detail["name"] == "Fake image" and "title" not in detail
        assert detail["request"] == "Real request" and detail["message"] == "Finished"


def test_codex_panel_windows():
    now = time.time()
    asked = test_codex.asked
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home:
        def sample(head, tail):
            return write_log(home, "desk", [
                ev("task_started", 0), ctx(), *head, {"pad": "x" * codex.HEAD}, asked("Middle"),
                {"pad": "x" * agents.CAP}, *tail, ev("task_complete", 6),
            ], now)

        first = asked("Please fix the login page.")
        path = sample([first, asked("Head two")], [])
        head, tail, complete = codex._parts(path, path.stat().st_size, codex.HEAD)
        assert complete and b"Head two" in head and b"Middle" not in head + tail and b"UserMessage" not in tail
        with test_codex.count_reads() as counts:
            rows = codex.read(now, studio=True)
        assert counts[path] <= agents.CAP
        detail = codex.detail("desk", rows)
        assert detail.get("request") == "Head two" and detail["title"] == "Please fix the login page."

        malformed = ri("item_completed", 4, item={"type": "UserMessage", "content": [{"type": "text", "text": "False"}]})
        for tail, expected in (([], "Head two"), ([asked("Tail wins")], "Tail wins"), ([first], None)):
            sample([first, asked("Head two"), malformed], tail)
            assert codex.detail("desk", codex.read(now, studio=True)).get("request") == expected
        sample([], [])
        assert "request" not in codex.detail("desk", codex.read(now, studio=True))
        write_log(home, "desk", [first, asked("Overlapping")], now)
        assert codex.detail("desk", codex.read(now, studio=True))["request"] == "Overlapping"
        with test_codex.count_reads() as counts:
            assert codex.detail("desk", codex.read(now, studio=True))["request"] == "Overlapping"
        assert path not in counts
