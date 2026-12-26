"""Checks for the server, the key, the QR code and the poller. Run with the others: python3 tests/test_agents.py"""
import contextlib, http.client, io, json, os, sys, tempfile, threading, time
from pathlib import Path
from unittest import mock

import agents, places, qr
import server as board
from test_agents import LISTING, NOON, call, row, text, transcript, use_root


def test_the_poller_survives_a_damaged_history():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        board.make_server("127.0.0.1", 0).server_close()
        transcript(root, "-x-app", "s1", [text("hi")])
        agents.listing = lambda: [{"sessionId": "s1", "cwd": "/x/app", "name": "Alpha", "status": "idle"}]
        places.HISTORY.write_bytes(b'\xff\n{"at": 1, "project": [], "family": 7, "seconds": 1}\n')
        board.shared["previous"] = None
        board.refresh()
        assert "error" not in board.shared["state"] and board.shared["state"]["today"]["seconds"] == 0
        real, agents.recap = agents.recap, lambda *a: 1 / 0
        try:
            board.refresh()
            assert board.shared["state"]["error"] == board.UNREADABLE and board.shared["state"]["rooms"], "the page keeps its rooms and shows the message"
        finally:
            agents.recap = real
        board.refresh()
        assert "error" not in board.shared["state"]


def test_server_routes_and_key():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        for name, body in (("studio.html", b"<p>studio</p>"), ("studio.css", b"a{}"), ("studio.js", b"1"), ("art.js", b"2"), ("icon.png", b"png"), ("scan.html", b"{{reach}} {{link}} {{qr}}")):
            (root / name).write_bytes(body)
        transcript(root, "-x-app", "s1", [call("Bash", "b", command="x", description="Run tests")])
        agents.listing = lambda: [{"sessionId": "s1", "cwd": "/x/app", "name": "Alpha", "status": "busy"}]
        server = board.make_server("127.0.0.1", 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        port = server.server_address[1]
        try:
            key = (root / "key").read_text().strip()
            board.refresh()

            def get(path, header="Location"):
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
                c.request("GET", path)
                r = c.getresponse()
                body = r.read()
                c.close()
                return r.status, r.getheader("Cache-Control"), r.getheader(header), body

            assert get("/icon.png")[0] == 200
            assert get("/state.json")[0] == 404, "state needs the key"
            assert get("/wrong-key/state.json")[0] == 404
            assert get(f"/{key}")[2] == f"/{key}/"
            status, cache, _, body = get(f"/{key}/")
            assert (status, cache, body) == (200, "no-store", b"<p>studio</p>")
            status, _, _, body = get(f"/{key}/state.json")
            state = json.loads(body)
            assert status == 200 and state["rooms"][0]["agents"][0]["activity"] == "Run tests"
            assert get(f"/{key}/agent/s1.json")[0] == 200
            assert get(f"/{key}/agent/nope.json")[0] == 404
            assert get(f"/{key}/agent/../../x.json")[0] == 404
            assert get(f"/{key}/key")[0] == 404
            assert get(f"/{key}/../key")[0] == 404
            assert get(f"/{key}/studio.css")[0] == 200 and get(f"/{key}/art.js")[0] == 200
            web = Path(board.__file__).parent / "web"
            with mock.patch.object(board, "WEB", web):
                for name in ("panel-action.js", "bubbles.js", "spotlight.js", "today.js"):
                    assert get(f"/{name}")[0] == 404
                    assert get(f"/wrong-key/{name}")[0] == 404
                    status, cache, media, body = get(f"/{key}/{name}", "Content-Type")
                    assert status == 200, f"the studio imports {name} from a keyed route"
                    assert cache == "no-store" and media == "text/javascript; charset=utf-8"
                    assert body == (web / name).read_bytes()
            assert get("/nothing")[0] == 404 and get("/scan")[0] == 404
            assert get(f"/{key}/scan")[3].startswith(f"local http://localhost:0/{key}/ <svg".encode())
        finally:
            server.shutdown()
            server.server_close()


def test_detail_reads_the_last_snapshots_list():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        transcript(root, "-x-app", "s1", [call("Bash", "b", command="x", description="Run tests")])
        runs = []

        def listed():
            runs.append(1)
            return [{"sessionId": "s1", "cwd": "/x/app", "name": "Alpha", "status": "busy"}]

        agents.listing = listed
        assert agents.detail("s1")["name"] == "Alpha" and len(runs) == 1, "no snapshot yet: the command runs, as before"
        agents.snapshot()
        agents.detail("s1")
        assert agents.detail("nope") is None and len(runs) == 2, "after a snapshot a detail request starts no command"


def test_poller_keeps_last_good_rooms_on_error():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        board.make_server("127.0.0.1", 0).server_close()  # creates the key in the temporary folder
        transcript(root, "-x-app", "s1", [call("Bash", "b", command="x", description="Run tests")])
        good = lambda: [{"sessionId": "s1", "cwd": "/x/app", "name": "Alpha", "status": "busy"}]

        def broken():
            raise OSError("claude not found")

        agents.listing = good
        board.refresh()
        agents.listing = broken
        board.refresh()
        state = board.shared["state"]
        assert state["error"] == board.UNREADABLE and state["rooms"][0]["agents"][0]["name"] == "Alpha"
        agents.listing = good
        board.refresh()
        assert "error" not in board.shared["state"]


def test_history_failure_keeps_the_page():
    real, kept = (agents.build_snapshot, agents.record), dict(board.shared)
    def full(*a):
        raise OSError("disk full")
    agents.build_snapshot, agents.record = (lambda: ({"now": 1, "rooms": [], "today": None}, ([], {}))), full
    try:
        board.refresh()
        assert "error" not in board.shared["state"] and board.shared["previous"]["now"] == 1
    finally:
        agents.build_snapshot, agents.record = real
        board.shared.clear(); board.shared.update(kept)


def test_codex_refresh_publication():
    from test_agents import named, spawned as claude_spawned
    from test_codex import asked, codex_home, ev, running, spawned, write_log

    now = int(time.time())
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home, \
            mock.patch.object(board, "shared", {"state": {}, "previous": None}):
        root = use_root(tmp)
        alpha = {"sessionId": "claude", "cwd": "/x/app", "name": "Alpha", "status": "busy"}
        transcript(root, "-x-app", "claude", [text("Claude A.")])
        listing = mock.Mock(return_value=[alpha])
        agents.listing = listing
        index = home / "session_index.jsonl"
        index.write_text('{"id":"root","thread_name":"Review the first recipe draft"}\n')
        path = write_log(home, "root", running(asked("Count the first batch", 2),
                                               ev("task_complete", 5, last_agent_message="First reply.")), now)
        helper = write_log(home, "helper", running(), now, spawned("root", "First helper"))
        board.refresh()
        good, old = board.shared["state"], agents.detail("root")
        assert old["message"] == "First reply." and old["subagents"][0]["name"] == "First helper"

        assert (old.get("title"), old.get("request")) == ("Review the first recipe draft", "Count the first batch")
        index.write_text('{"id":"root","thread_name":"Review the second recipe draft"}\n')
        write_log(home, "root", running(asked("Count the second batch", 2),
                                        ev("task_complete", 5, last_agent_message="Second reply.")), now + 1)
        write_log(home, "helper", running(), now + 1, spawned("root", "Second helper"))
        new = write_log(home, "new", running(), now)
        listing.return_value = []
        arrived, release = threading.Event(), threading.Event()

        def fail_recap(*args):
            arrived.set()
            assert release.wait(5)
            raise RuntimeError("recap failed")

        with mock.patch.object(agents, "recap", side_effect=fail_recap), \
                mock.patch.object(agents, "record", wraps=agents.record) as record:
            worker = threading.Thread(target=board.refresh)
            worker.start()
            try:
                assert arrived.wait(5), "refresh did not reach recap"
                assert board.shared["state"] == good
                assert agents.detail("root") == old and agents.detail("new") is None
                assert agents.detail("claude")["name"] == "Alpha"
            finally:
                release.set()
                worker.join(5)
                assert not worker.is_alive()
            assert board.shared["state"] == {**good, "error": board.UNREADABLE}
            assert agents.detail("root") == old and agents.detail("new") is None
            record.assert_called_once()
            candidate = record.call_args.args[2]
            assert board.shared["previous"] is candidate

        with mock.patch.object(agents, "with_leads", side_effect=RuntimeError("snapshot failed")):
            try:
                agents.snapshot()
            except RuntimeError as error:
                assert str(error) == "snapshot failed"
            else:
                assert False, "snapshot succeeded after a late failure"
            assert agents.detail("root") == old and agents.detail("new") is None

        with mock.patch.object(agents, "record", wraps=agents.record) as record:
            board.refresh()
            assert record.call_args.args[1] is candidate
        assert "error" not in board.shared["state"]
        fresh = agents.detail("root")
        assert fresh["message"] == "Second reply." and fresh["subagents"][0]["name"] == "Second helper"
        assert (fresh["title"], fresh["request"]) == ("Review the second recipe draft", "Count the second batch")
        assert agents.detail("new") is not None and agents.detail("claude") is None

        new.unlink()
        listing.return_value = [{**alpha, "sessionId": "root"}]
        old_project = [claude_spawned("session_01Old"), named("Renovation", "chan_01Old")]
        transcript(root, "-x-app", "root", [*old_project, text("Claude wins.")])
        os.utime(agents.transcript("root"), (now - 120,) * 2)
        board.refresh()
        assert agents.detail("new") is None
        assert agents.detail("root")["message"] == "Claude wins."
        assert sorted(a["id"] for _, a in agents.people(board.shared["state"])) == ["chan_01Old", "root"]

        transcript(root, "-x-app", "retired", [*old_project, text("Retired Claude thread.")])
        os.utime(agents.transcript("retired"), (now - 120,) * 2)
        transcript(root, "-x-app", "replacement", [
            claude_spawned("session_01New"), named("Renovation", "chan_01New"), text("Replacement Claude thread."),
        ])
        listing.return_value += [{**alpha, "sessionId": sid} for sid in ("retired", "replacement")]
        board.refresh()
        desks = {a["id"]: a for _, a in agents.people(board.shared["state"])}
        assert set(desks) == {"root", "replacement", "chan_01New"}
        assert desks["root"]["family"] == fresh["family"]
        panel = agents.detail("root")
        assert panel == fresh, panel["message"]
        assert agents.detail("retired") is None
        assert agents.detail("replacement")["message"] == "Replacement Claude thread."

        path.unlink()
        helper.unlink()
        listing.return_value = []
        board.refresh()
        assert not board.shared["state"]["rooms"] and not board.shared["state"]["home"]
        assert agents.detail("root") is None


def test_key_file_is_private_and_stable():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        board.make_server("127.0.0.1", 0).server_close()
        first = (root / "key").read_text()
        assert len(first.strip()) >= 16 and (root / "key").stat().st_mode & 0o777 == 0o600
        board.make_server("127.0.0.1", 0).server_close()
        assert (root / "key").read_text() == first, "an existing key is kept"


def test_http_content_types_and_missing_files():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        (root / "studio.html").write_bytes(b"<p>studio</p>")
        (root / "icon.png").write_bytes(b"png")
        agents.listing = lambda: []
        server = board.make_server("127.0.0.1", 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        port = server.server_address[1]
        key = (root / "key").read_text().strip()

        def get(path):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
            c.request("GET", path)
            r = c.getresponse()
            body = r.read()
            c.close()
            return r.status, r.getheader("Content-Type"), body

        try:
            board.refresh()
            assert get("/icon.png") == (200, "image/png", b"png")
            assert get(f"/{key}/")[1].startswith("text/html")
            assert get(f"/{key}/state.json")[1] == "application/json"
            assert get(f"/{key}/studio.css")[0] == 404, "a missing static file is a 404, not a crash"
            assert get(f"/{key}/agent/none.json")[0] == 404
            assert get(f"/{key}/?x=1")[0] == 200, "a query string does not change the route"
        finally:
            server.shutdown()
            server.server_close()


def test_missing_claude_says_so():
    real, kept = agents.build_snapshot, dict(board.shared)
    def missing():
        raise FileNotFoundError("claude")
    agents.build_snapshot = missing
    try:
        board.refresh()
        assert board.shared["state"]["error"] == board.NOT_FOUND
    finally:
        agents.build_snapshot = real
        board.shared.clear(); board.shared.update(kept)


def test_qr_code():
    """The squares for a known link. The picture was read back by a real scanner when this was recorded."""
    import hashlib
    grid = qr.matrix("http://my-mac.local:7257/abcdefghijklmnopqrstuv/")
    assert len(grid) == 37 and all(len(row) == 37 and None not in row for row in grid)
    assert hashlib.sha256(str(grid).encode()).hexdigest()[:16] == "a56ffca57fdb430b"
    try:
        qr.matrix("x" * 107)
        assert False, "a link that doesn't fit must not give a broken code"
    except ValueError:
        pass


def test_start_does_not_wait_for_a_name_lookup():
    with tempfile.TemporaryDirectory() as tmp:
        use_root(tmp)
        real = board.socket.getfqdn
        def slow(*a):
            raise AssertionError("looked up the computer's name")
        board.socket.getfqdn = slow
        try:
            board.make_server("127.0.0.1", 0).server_close()
        finally:
            board.socket.getfqdn = real


def test_key_is_never_empty():
    with tempfile.TemporaryDirectory() as tmp:
        use_root(tmp)
        board.KEY_FILE.touch()
        first = board.key()
        assert len(first) >= 16 and board.key() == first and board.KEY_FILE.stat().st_mode & 0o777 == 0o600


def test_key_replaces_configured_path():
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "link.txt"
        with mock.patch.object(board, "KEY_FILE", target), \
                mock.patch.object(Path, "replace", autospec=True, side_effect=Path.replace) as replace:
            assert board.key() == target.read_text()
            replace.assert_called_once_with(Path(tmp) / "link.new", target)


def test_blocked_folder_says_so():
    with tempfile.TemporaryDirectory() as tmp:
        use_root(tmp)
        with mock.patch.dict(board.shared, previous=None), mock.patch.object(agents, "listing", LISTING), \
                mock.patch.object(agents.os, "listdir", side_effect=PermissionError(1, "Operation not permitted")), \
                mock.patch.object(agents.subprocess, "run") as run, mock.patch.object(agents, "present", wraps=agents.present) as probe:
            board.refresh()
            assert board.shared["state"]["error"] == board.BLOCKED
            run.assert_not_called()
            probe.assert_called_once_with()


def test_claude_outage_diagnostics():
    cases = (
        (None, board.NOT_FOUND, "FileNotFoundError", "claude"),
        ("/x/claude", board.BLOCKED, "PermissionError", "Claude projects are blocked"),
    )
    for command, message, name, reason in cases:
        with tempfile.TemporaryDirectory() as tmp:
            root = use_root(tmp)
            prior = {"rooms": [{"project": "kept", "agents": []}]}
            with mock.patch.object(board, "shared", {"state": prior, "previous": None}), \
                    mock.patch.dict(os.environ, CODEX_HOME=str(root / "absent-codex")), \
                    mock.patch.object(agents, "listing", LISTING), mock.patch.object(agents, "claude", return_value=command), \
                    mock.patch.object(agents.os, "listdir", side_effect=PermissionError("projects")) as listdir, \
                    mock.patch.object(agents.subprocess, "run") as run, contextlib.redirect_stderr(io.StringIO()) as log:
                for count in (1, 2):
                    board.refresh()
                    assert board.shared["state"] == {**prior, "error": message}
                    assert log.getvalue() == f"{name}: {reason} (running {sys.executable})\n", log.getvalue()
                    assert listdir.call_count == (count if command else 0)
                    run.assert_not_called()


def test_a_studio_without_claude_code_is_empty_not_broken():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        reply = text("hi")
        reply["timestamp"], reply["sessionId"] = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(NOON)), "s1"
        reply["message"].update({"id": "m1", "usage": {"input_tokens": 42}})
        transcript(root, "-x-app", "s1", [reply])
        rows = [{"sessionId": "s1", "cwd": "/x/app", "name": "Alpha", "status": "busy", "pid": 7}]
        done = type("Done", (), {"stdout": json.dumps(rows)})
        with mock.patch.object(board, "shared", {"state": {}, "previous": None}), \
                mock.patch.dict(agents._counted, clear=True), \
                mock.patch.object(agents, "PLAN", root / "plan.json"), mock.patch.object(agents.time, "time", return_value=NOON):
            with mock.patch.object(agents, "listing", lambda: []):
                board.refresh()
            empty = {k: v for k, v in board.shared["state"].items() if k != "now"}  # what main shows with no agents
            with mock.patch.object(agents, "listing", LISTING), mock.patch.object(agents.subprocess, "run", return_value=done):
                board.refresh()
            good = dict(board.shared["state"])
            assert [a["name"] for r in good["rooms"] for a in r["agents"]] == ["Alpha"] and good["tokens"]["total"] == 42
            with mock.patch.object(agents, "listing", LISTING), mock.patch.object(agents, "claude", return_value=None), \
                    mock.patch.object(agents.os, "listdir", side_effect=PermissionError("projects")) as listdir, \
                    mock.patch.object(agents.subprocess, "run") as run, mock.patch.object(agents, "present", wraps=agents.present) as probe:
                board.refresh()
                assert board.shared["state"] == {**good, "error": board.NOT_FOUND}
                probe.assert_called_once_with()
                run.assert_not_called()
                listdir.assert_not_called()
                probe.reset_mock()
                with mock.patch.object(agents, "HOME", root / "missing"):
                    board.refresh()
                probe.assert_called_once_with()
                run.assert_not_called()
                listdir.assert_not_called()
            assert "error" not in board.shared["state"]
            got = {k: v for k, v in board.shared["state"].items() if k != "now"}
            assert empty["usage"] == [{"provider": "claude", "limits": None}]
            assert got == {**empty, "tokens": {"total": 0, "projects": []}, "usage": []}, (got, empty)  # the studio of no agents, and the left transcript is not counted


def test_one_decision_per_refresh():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        plan = root / "plan.json"
        plan.write_text(json.dumps({"five_hour": {"used_percentage": 5, "resets_at": NOON + 3600}}))
        reply = text("hi")
        reply["timestamp"], reply["sessionId"] = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(NOON)), "s1"
        reply["message"].update({"id": "m1", "usage": {"input_tokens": 42}})
        transcript(root, "-x-app", "s1", [reply])
        rows = [{"sessionId": "s1", "cwd": "/x/app", "name": "Alpha", "status": "busy", "pid": 7}]
        done = type("Done", (), {"stdout": json.dumps(rows)})
        expected_plan = {"hours": {"used": 5, "resets": NOON + 3600, "seen": None}}
        with mock.patch.dict(board.shared, previous=None), mock.patch.object(agents, "PLAN", plan), \
                mock.patch.object(agents, "listing", LISTING), mock.patch.object(agents.time, "time", return_value=NOON), \
                mock.patch.object(agents, "claude", return_value="/x/claude") as discover, \
                mock.patch.object(agents, "present", wraps=agents.present) as probe, \
                mock.patch.object(agents.subprocess, "run", return_value=done) as run:
            def command_disappears(*args, **kwargs):
                discover.return_value = None
                return done

            run.side_effect = command_disappears
            board.refresh()
            state = board.shared["state"]
            assert state["rooms"][0]["agents"][0]["name"] == "Alpha"
            assert state["plan"] == expected_plan and state["tokens"]["total"] == 42 and "error" not in state
            assert probe.call_count == run.call_count == 1

            discover.return_value = "/x/claude"
            run.side_effect = None
            probe.reset_mock()
            with mock.patch.object(agents, "tokens", side_effect=OSError("tokens")) as count:
                board.refresh()
                count.assert_called_once()
            state = board.shared["state"]
            assert state["tokens"] is None and state["rooms"] and state["plan"] == expected_plan and "error" not in state
            probe.assert_called_once_with()

            probe.reset_mock()
            board.refresh()
            state = board.shared["state"]
            assert state["tokens"]["total"] == 42 and "error" not in state
            probe.assert_called_once_with()

            probe.reset_mock()
            run.return_value = type("Done", (), {"stdout": "[]"})
            with mock.patch.object(agents, "tokens", wraps=agents.tokens) as count:
                board.refresh()
                count.assert_called_once()
            state = board.shared["state"]
            assert state["rooms"] == [] and state["home"] == []
            assert state["plan"] == expected_plan and state["tokens"]["total"] == 42 and "error" not in state
            probe.assert_called_once_with()


def test_token_count_scheduling_uses_private_fresh_status():
    events = []
    observed = {"status": "fresh", "rooms": []}
    accepted = type("Accepted", (), {"observed": observed, "seats": []})()
    incoming = {"now": 17, "rooms": [], "home": [], "today": None, "tokens": {"total": 8}, "plan": None}
    with mock.patch.object(board, "shared", {"state": {"now": None}, "previous": None}), \
            mock.patch.object(agents, "_lookup", None), \
            mock.patch.object(agents, "build_snapshot", return_value=(incoming, (accepted, {}))), \
            mock.patch.object(agents, "record"), \
            mock.patch.object(agents, "recap", side_effect=lambda *a: events.append("recap") or 1), \
            mock.patch.object(agents, "tokens", side_effect=lambda *a, **k: events.append("tokens") or {"total": 42}) as count:
        board.refresh()
        count.assert_called_once_with(17, here=True)
        assert events == ["recap", "tokens"], events
        assert board.shared["state"]["tokens"] == {"total": 42}

        incoming["tokens"] = {"total": 8}
        events.clear()
        count.reset_mock()
        count.side_effect = OSError("token read")
        board.refresh()
        count.assert_called_once_with(17, here=True)
        assert events == ["recap"], events
        assert board.shared["state"]["tokens"] is None


def test_token_count_scheduling_skips_nonfresh_despite_null_public_value():
    for status in ("absent", "pending", "blocked"):
        accepted = type("Accepted", (), {"observed": {"status": status, "rooms": []}, "seats": []})()
        incoming = {"now": 19, "rooms": [], "home": [], "today": None, "tokens": None, "plan": None}
        with mock.patch.object(board, "shared", {"state": {"now": None}, "previous": None}), \
                mock.patch.object(agents, "_lookup", None), \
                mock.patch.object(agents, "build_snapshot", return_value=(incoming, (accepted, {}))), \
                mock.patch.object(agents, "record"), mock.patch.object(agents, "recap", return_value=1), \
                mock.patch.object(agents, "tokens") as count:
            board.refresh()
            count.assert_not_called()
            assert board.shared["state"] is incoming, status
            assert "error" not in board.shared["state"], status


def test_discovery_permission_sources():
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(agents, "listing", LISTING):
        use_root(tmp)
        denied = PermissionError("invented launch denial")
        for probe_error in (PermissionError("invented discovery denial"), None):
            with mock.patch.object(agents, "present", side_effect=probe_error, return_value="/invented/claude"), \
                    mock.patch.object(agents.subprocess, "run", side_effect=denied) as launch:
                for index, read in enumerate((agents.listing, lambda: agents.detail("desk")), 1):
                    try:
                        read()
                    except PermissionError as error:
                        assert error is (probe_error or denied), error
                    else:
                        raise AssertionError("standalone reader swallowed the permission error")
                    assert launch.call_count == (0 if probe_error else index)

        exists = Path.exists

        def check(path):
            if path == agents.PROJECTS:
                raise PermissionError
            return exists(path)

        for patch in (mock.patch.object(Path, "exists", check),
                      mock.patch.object(os, "listdir", side_effect=PermissionError)):
            with patch, mock.patch.object(agents.subprocess, "run") as launch:
                try:
                    agents.listing()
                except agents._ProjectsBlocked as error:
                    assert str(error) == "Claude projects are blocked"
                else:
                    raise AssertionError("listing accepted an unreadable projects folder")
                assert agents.detail("desk") is None
                launch.assert_not_called()


def test_keyed_panel_text():
    from test_agents import user
    from test_codex import asked, ev, spawned, write_log
    from test_readme import keys_of
    from test_refresh_availability import claude_log, keyed, studio

    title = "Review recipe import before the community cookbook goes live"
    request = "Compare https://bot:fake@reports.example/path?q=hidden with the old schedule."
    with studio() as (root, home, run, get):
        claude_log(root, run, root, [user("Check the draft"), user(request), text("First reply"),
                                    {"type": "ai-title", "aiTitle": title}], sid="one")
        agents.SESSIONS.mkdir(exist_ok=True)
        (agents.SESSIONS / "one.json").write_text(json.dumps({"sessionId": "one", "nameSource": "derived"}))
        write_log(home, "two", [asked("Check the draft"), asked(request, 2),
                               ev("task_complete", 3, last_agent_message="Second reply")])
        (home / "session_index.jsonl").write_text(json.dumps({"id": "two", "thread_name": title}) + "\n")
        deadline = time.monotonic() + 5
        assert get("agent/one.json", deadline)[0] == 404
        board.refresh()
        state = keyed(get, "state.json", deadline)
        desks = {a["id"]: a["name"] for _, a in agents.people(state)}
        assert not {"title", "request"} & keys_of(state)
        pairs = []
        for sid in ("one", "two"):
            path = f"agent/{sid}.json"
            detail = keyed(get, path, deadline)
            values = [detail.get(k) for k in ("name", "title", "request", "message")]
            pairs.append(values)
            assert desks[sid] == values[0] == "Review recipe import…"
            assert all(x not in json.dumps(detail) for x in ("bot:", "fake", "q=hidden", "/path"))
            for key in ("wrong", ""):
                assert get(path, deadline, key=key)[0] == 404
        assert get("agent/unknown.json", deadline)[0] == 404
        assert pairs == [["Review recipe import…", title, "Compare reports.example with the old schedule.", reply]
                         for reply in ("First reply", "Second reply")]

        # A second publication must preserve ownership when the desk names match.
        other = title.replace("goes live", "is ready")
        claude = agents.transcript("one")
        claude.write_text("".join(json.dumps(record, separators=(",", ":")) + "\n" for record in
                                [user(request.replace("reports.example", "cards.example")), text("New Claude reply"),
                                 {"type": "ai-title", "aiTitle": other}]))
        write_log(home, "helper", [asked("The helper’s hidden recipe request")], meta=spawned("two", "Pip"))
        board.refresh()
        first, second = [keyed(get, f"agent/{sid}.json", deadline) for sid in ("one", "two")]
        assert (first["title"], first["request"], first["message"]) == (
            other, "Compare cards.example with the old schedule.", "New Claude reply")
        assert (second["title"], second["request"], second["message"]) == (
            title, "Compare reports.example with the old schedule.", "Second reply")
        assert second["subagents"][0]["name"] == "Pip" and not {"title", "request"} & keys_of(second["subagents"])
        assert get("agent/helper.json", deadline)[0] == 404
        state = keyed(get, "state.json", deadline)
        assert not {"title", "request"} & keys_of(state)
        for sample in (json.dumps(state), places.HISTORY.read_text() if places.HISTORY.exists() else ""):
            assert all(value not in sample for value in (title, other, first["request"], second["request"]))


def test_keyed_panel_paths():
    import clean
    from test_agents import user, within
    from test_codex import asked, ev, write_log
    from test_refresh_availability import claude_log, keyed, studio

    title = "Read /api/exports/notes#title-fixture today"
    request = "Open /api/exports/recipes?token=request-fixture today"
    reply = "Reply /api/exports/recipes?token=reply-fixture"
    with studio() as (root, home, run, get):
        claude_log(root, run, root, [user(request), text(reply), {"type": "ai-title", "aiTitle": title}], sid="one")
        (agents.SESSIONS / "one.json").write_text('{"sessionId":"one","nameSource":"derived"}')
        write_log(home, "two", [asked(request), ev("task_complete", 3, last_agent_message=reply)])
        (home / "session_index.jsonl").write_text(json.dumps({"id": "two", "thread_name": title}) + "\n")
        board.refresh()
        deadline = time.monotonic() + 5
        desks = {a["id"]: a["name"] for _, a in agents.people(keyed(get, "state.json", deadline))}
        for sid in ("one", "two"):
            d = keyed(get, f"agent/{sid}.json", deadline)
            assert d["name"] == desks[sid] == "Read notes#title-fixtur…"
            assert d["message"] == (reply if sid == "one" else "Reply recipes?token=reply-fixture")
            assert "title" not in d and "request" not in d, (sid, d)

    link = "Open [/api/recipes?x=a/b](https://reports.example/a) today"
    assert clean.title_text(link) is None
    assert clean.request_text(link) == ""
    assert clean.panel_text(clean.title_text("Read /a/notes#part"), clean.request_text("Read /b/notes?q=1"),
                            "Desk") == {}
    assert clean.panel_text(clean.title_text("Read /a/notes"), clean.request_text("Read /b/notes"),
                            "Desk") == {"title": "Read notes"}

    for value, title, headline in _panel_paths():
        assert clean.title_text(value) == title, value
        assert clean.request_text(value) == (headline or ""), value
    with within(1):
        for value, expected in (("[" * 100000 + "/api/recipes?q=x", None),
                                ("/" * 100000 + "api/recipes?q=x", None),
                                ('"/api/recipes?q=' + r'\"' * 50000, None),
                                ('"/api/recipes?q=' + "'" * 100000, None)):
            assert clean.title_text(value) == expected
            assert clean.request_text(value) == (expected or "")


def _panel_paths():
    paths = [
        ("///api/exports/notes?token=fixture", None),
        ("///api/exports/notes#part", None),
        ("///api/exports/recipes?token=fixture", None),
        ("///api/recipes?token=fixture", None),
        ("////api/recipes#fixture", None),
        ("///api/exports/recipes?token=fixture-query", None),
        ("////api/exports/recipes#fixture-query", None),
        ("/api/http://foo?token=fixture", None),
        ("/api/users:123?token=fixture&to=a@foo.example", None),
        ("/api:exports/recipes?token=x@fixture-query.example", None),
        ('"/api/recipes?next=a\'fixture-tail"', None),
        ("'/api/recipes?next=a\"fixture-tail'", None),
        ("/api/recipes?next=/a](/fixture-tail", None),
        ("/api/recipes", "recipes"),
        ('"./api/recipes?x=a b"', None),
        ('"https://bot:fake@reports.example/path?q=x"', None),
        ('"//bot:fake@reports.example/path?q=x"', None),
        ('"bot:fa/ke?x#z@reports.example/path"', None),
        ('"/api/bot:fake@reports.example/path?q=x"', None),
        ('"/api/recipes?x=a"tail"', None),
        ('("/my notes/recipes?x=a b")', None),
        ("(/api/recipes?next=(a))", None),
        ("/api/users:123?url=https://a@foo.example", None),
        ("/api/recipes?next=/a](/fixture-tail)", None),
        ("/api/recipes?x=a[abc](url)", None),
        ('"/api/recipes?next=a\'fixture-tail', None),
        ("'/api/recipes?next=a\"fixture-tail", None),
        ("[/api/recipes?x=a/b](missing", None),
        ('["/api/recipes?q=a tail"](url)', None),
        ("[nested [label](/api/recipes?q=x)](url)", None),
        ('"/api/recipes?q=a!"', None),
        ("[/api/recipes?q=x](url)tail", None),
        ("/bot:fa/ke?x#z@reports.example/path", None),
        ("https://bot:fake@reports.example/path?q=x", "reports.example"),
        ("//bot:fake@reports.example/path?q=x", None),
        ("//reports.example/path?q=x", "//reports.example"),
        ("/api/bot:fake@reports.example/path?q=x", None),
        ("bot:fa/ke?x#z@reports.example/path", None),
        ("user:p/ss@example.com/KEY", None),
        ("u:p?s#s@a.co/KEY", None),
    ]
    decimal = str.maketrans({c: f"&#{ord(c)};" for c in "/?#:@&'\"]("})
    for path, leaf in paths:
        for form in (path, path.translate(decimal)):
            for before, after in (("", ""), ("Open ", " today"), ("Read ", "")):
                expected = before + leaf + after if leaf else None
                yield before + form + after, expected, expected
    for value in (
        'Read "my notes/recipes?x=a b" today',
        'Read "my notes/recipes#x=a b" today',
        'Read "my notes/recipes?x=a" today',
        'Open path="/api/recipes?x=a fixture" today',
        'Open "/api/recipes?x=a\\" fixture" today',
        'Open "https://reports.example/r?x=a fixture" today',
        'Open "//reports.example/r?x=a fixture" today',
        'Open "https://reports.example/path?q=one fixture-tail" today',
        'Open "/api/recipes?q=one\\" fixture-tail" today',
        'Open ([recipe](/api/recipes?q=fixture)) today',
        'Open "/api/recipes?x=a\\" today',
        'Open "/api/recipes?x=a\\\\" today',
        'Open "//reports.example/r#one fixture" today',
        'Open "//reports.example/r?x=a" today',
        'Open ([recipe](/api/recipes?q=fixture))tail today',
        'Open ([recipe](/api/recipes?q=fixture) today',
        'Open "/api/recipes?q=' + "x" * 4001 + r'\" tail" today',
        'Open "reports.example/r?x=a，fixture" today',
        'Open "reports.example /r?x=a fixture" today',
        'Open " reports.example/r?x=a fixture" today',
        "Open ([recipe notes](/api/recipes?q=x today",
        r"Open \[recipe](/api/recipes?q=x) today",
        "Don't skip /api/recipes?q=x today",
        "Open [see /api/recipes?x=a/b](https://reports.example/a) today",
        "Open [/api/recipes?x=a/b](https://reports.example/a) today",
        "Open /api/recipes?x=a. Next task",
        "Open /api/recipes?x=a! Next task",
        'Open "https://reports.example/path fixture" today',
        'Open " https://reports.example/path " today',
        'Open "bot:fake@reports.example#one fixture-tail" today',
        "Open &ldquo;/api/recipes?q=one fixture-tail&rdquo; today",
        'Open path = "/api/recipes?q=one fixture-tail" today',
        'Open "[recipe](/api/recipes?q=fixture)" today',
        "Open [[recipe](/api/recipes?q=one)] today",
        "Open [recipe](/api/recipes?q=one)… today",
        "Open ([recipe](/api/recipes?q=fixture), today",
        "Review the developers' /api/recipes?q=fixture today",
        "Open “https://reports.example/path” today",
        "Open ‘/api/recipes’ today",
        "Open 'https://reports.example/path' today",
        "Open `/api/recipes` today",
        "Open path= /api/recipes today",
        "Open path =/api/recipes today",
        "Open path=/api/recipes today",
        'Open "[recipe](/api/recipes)" today',
        "Open /api/recipes#part today",
        "Open bot:fake@reports.example#one today",
        "Open reports.example?q=fixture today",
        "Open //reports.example#fixture today",
        "Open " + "x" * 4001 + " /api/recipes#part today",
        "Open https://reports.example/path https://other.example/path today",
        "Open https://bot: fake@reports.example/path today",
        "Open https: //reports.example/path today",
        "Open reports.example /api/recipes today",
        "Open //reports/path today",
        "Open [recipe\tlabel](/api/recipes) today",
        "Open [recipe](bot:fake@reports.example/path) today",
        "Open [reports.example/path](/api/recipes) today",
        "Open [www.reports.example](/api/recipes) today",
        'Open "www.reports.example" today',
        "Open /api/recipes\x0b.com?q=fixture today",
        " " * 20 + "Read " + "x " * 1990 + "[recipe notes](/api/recipes) today",
        "Open <relay><note>Fixture metadata</note></relay> today",
        "Open &lt;relay&gt;&lt;note&gt;Fixture metadata&lt;/note&gt;&lt;/relay&gt; today",
    ):
        yield value, None, None
        yield value.translate(decimal), None, None
    for value, title, headline in (
        ("Open [recipe notes](https://bot:fake@reports.example/path?q=x) today",
         "Open [recipe notes](reports.example) today", "Open recipe notes today"),
        ("Open https://reports.example/path today", "Open reports.example today", "Open reports.example today"),
        ("Open https://reports.example?q=fixture today", "Open reports.example today", "Open reports.example today"),
        ("Open https://reports.example#fixture today", "Open reports.example today", "Open reports.example today"),
        ("Open https://localhost/path today", "Open localhost today", "Open localhost today"),
        ("Open [recipe](https://reports.example?q=fixture), today",
         "Open [recipe](reports.example), today", "Open recipe, today"),
        ("Open https://reports.example/path?", "Open reports.example?", "Open reports.example?"),
        ("Open bot:fake@reports.example today", "Open reports.example today", "Open reports.example today"),
        ("Review the developers' /api/recipes today", "Review the developers' recipes today",
         "Review the developers' recipes today"),
        ("Open [recipe](/api/recipes)… today", "Open [recipe](recipes)… today", "Open recipe… today"),
        ("Open [recipe](/api/recipes), today", "Open [recipe](recipes), today", "Open recipe, today"),
        ("Open [/api/recipes](/api/notes) today", "Open [recipes](notes) today", "Open recipes today"),
    ):
        yield value, title, headline
        yield value.translate(decimal), title, headline
    for value in ("Don't skip this", "Review the developers' recipes today", 'Read "recipe notes" today',
                  "Read <b>recipe</b> today", "Read the notes: try again"):
        yield value, value, value
        yield value.translate(decimal), value, value
    for mark in ("&#35;", "&#x23;", "&#63;", "&amp;#63;", "&#6\u200b3;"):
        yield "Open /api/recipes" + mark + "fixture today", None, None
    for path in (
        "&quot;/api/recipes?x=a' tail&quot;",
        '&#39;/api/recipes?x=a" tail&#39;',
        "/api/recipes?next=/a&#93;&#40;/fixture-tail",
        "/api/users:123?to=a&#64;foo.example",
        "/api/recipes?x=a, then read /api/notes#f",
        "/api/recipes?x=" + "a" * 4001 + "@foo.example",
    ):
        yield "Open " + path + " today", None, None


def test_keyed_panel_controls():
    import clean

    phrase = "Review recipe import before the community cookbook goes live."
    address = "https://bot:fake@reports.example/path?q=hidden"
    splits = ("\t", "\r", "\n", "&#9;", "&#x09;", "&Tab;", "&NewLine;", "&amp;#9;", "&#x2028;",
              "&amp;#x09;", "&#\u200b9;", "\x0b", "&#11;", "&#27;[31", "&amp;amp;#9;", "&#x;")
    cases = [(phrase + " Check " + address.replace("fake", f"fa{mark}ke"), None) for mark in splits]
    cases += [(phrase + " Check " + address[:i] + "\t" + address[i:], None) for i in (2, 9, address.index("@"))]
    cases += [(phrase + " Check bot:fa\n" + "k" * clean.PREFIX + "@reports.example", None),
              (phrase + " Read user\t" + "x" * clean.PREFIX + "@reports.example", None),
              (phrase + " " + "x" * clean.PREFIX + " " + address.replace("fake", "fa\nke"), None)]
    cases += [("Check " + address.replace("fake", f"fa{mark}ke") + " today", "Check reports.example today")
              for mark in ("\x1b[31m", "\x9b31m", "&#27;[31m", "&#x9b;31m", "\x07", "\u202e")]
    cases += [("Open /api/exports/recipes" + suffix + " today", None)
              for suffix in ("?token=fixture", "#part", "?x=a/b#part", "&#63;x=value", "?x=" + "a" * clean.PREFIX,
                             "?next=https://reports.example/path", "?to=reader@example.org", "#part_")]
    cases += [('Open "/my notes/recipes?x=a/b" today', None),
              ("Open '~/my notes/recipes#part' today", None),
              ("Open (/api/recipes?x=a/b), today", None),
              ("Open `/api/recipes#part` today", None),
              ("Open ./api/recipes?x=1 today", None),
              ("Open api//recipes?x=1 today", None),
              ("Open recipes/list#part today", None),
              ("Open /recipes?x=1 today", None),
              ("Open reports.example/path?q=x today", "Open reports.example today"),
              ("Open //reports.example/path?q=x today", "Open //reports.example today"),
              ("Open ///api/exports/recipes?token=fixture today", None),
              ("Open bot:fa/ke?x#z@reports.example/path today", None),
              ("Open /api/recipes_?", "Open recipes_?"),
              ("Which recipe?", "Which recipe?"), ("Read # Notes today", "Read # Notes today"),
              ("Open /local/notes/recipe.md today", "Open recipe.md today"),
              ("check " * 800, ("check " * 9).strip() + "…"), ("x" * 4001, "x" * 59 + "…")]
    cases += [("x" * n, "x" * n if n <= 60 else "x" * 59 + "…") for n in (59, 60, 61, 4000)]
    matrix = [(value, expected, expected) for value, expected in cases] + list(_panel_paths())
    for start in range(0, len(matrix), 50):
        _check_panel_fields(matrix[start:start + 50], phrase)


def _check_panel_fields(cases, phrase):
    from test_agents import compact, user
    from test_codex import asked, item, write_log
    from test_refresh_availability import claude_log, keyed, studio

    with studio() as (root, home, run, get):
        path = claude_log(root, run, root, [], sid="one")
        (agents.SESSIONS / "one.json").write_text('{"sessionId":"one","nameSource":"derived"}')
        index = home / "session_index.jsonl"
        for field in ("title", "request", "fallback", "previous"):
            previous = field == "previous"
            rows = [("/api/http://foo?token=fixture", None, "Earlier request")] if previous else cases
            for value, heading, headline in rows:
                expected = heading if field == "title" else headline
                broken = "\n" in value and "fake" not in value and "fa\nke" in value and field == "request"
                blocks = ([{"type": "text", "text": part} for part in value.split("\n")] if broken else None)
                claude_user = user(blocks if blocks is not None else value)
                codex_user = item("UserMessage", 1, content=blocks) if blocks is not None else asked(value)
                title = value if field == "title" else phrase
                records = [user("Safe request")] if field == "title" else [claude_user]
                codex_records = [asked("Safe request")] if field == "title" else [codex_user]
                if previous:
                    records.insert(0, user("Earlier request"))
                    codex_records.insert(0, asked("Earlier request"))
                if field != "fallback":
                    records.append({"type": "ai-title", "aiTitle": title})
                    index.write_text(json.dumps({"id": "two", "thread_name": title}) + "\n")
                else:
                    index.write_text('{"id":"two","thread_name":"---"}\n')
                path.write_text("")
                agents.follow(path)
                path.write_text("".join(compact(record) + "\n" for record in records))
                write_log(home, "two", codex_records, time.time())
                board.refresh()
                deadline = time.monotonic() + 10  # per row: load slows the loop, never one reply
                for sid in ("one", "two"):
                    detail = keyed(get, f"agent/{sid}.json", deadline)
                    key = "request" if field in ("request", "previous") else "title"
                    assert (key in detail) == (expected is not None) and detail.get(key) == expected, (
                        sid, field, value[:100], detail.get(key), expected)
                    if field == "title":
                        assert detail["request"] == "Safe request"
                    if field in ("request", "previous"):
                        assert detail["title"] == "Review recipe import before the community cookbook goes…"
                    if field == "fallback":
                        assert "request" not in detail
                    if value.startswith(phrase):
                        assert detail["name"] == "Review recipe import…"
                        assert all(fragment not in json.dumps(detail) for fragment in ("bot:", "fake", "q=hidden", "/path"))


def test_panel_relay_budget():
    from test_agents import compact, slowdown, user

    rec = dict(user("<relay>" + "<note>" * 8000 + "</relay>"), isMeta=True)
    samples = []
    with tempfile.TemporaryDirectory() as tmp:
        for i in range(3):
            path = Path(tmp) / f"{i}.jsonl"
            path.write_text(compact(rec) + "\n")
            assert path.stat().st_size == 48084
            start = time.process_time()
            seen = agents.digest(path, panel=True)
            samples.append(time.process_time() - start)
            assert seen["request"] is None and seen["turns"] == [rec]
    budget = 0.050 * max(1, slowdown())
    assert min(samples) < budget, (samples, budget)


def test_claude_panel_sampling():
    import turns
    from test_agents import compact, result, user
    from test_codex import asked, write_log
    from test_refresh_availability import claude_log, keyed, studio

    with studio() as (root, home, run, get):
        relay = '<relay from="Coordinator" session="invented">Header<note>Read the recipe notes</note></relay>'
        valid = dict(user(relay), isMeta=True)
        invalid = [dict(user(value), isMeta=True) for value in (
            "<relay><relay><note>Fixture metadata</note></relay>",
            "<relay><relay><note>Wrong</note></relay></relay>",
            "<relay><note>Wrong</note></relay></relay>",
            "<relay><note>Wrong</note><note>Other</note></relay>",
            "<relay><note>Wrong</note></relay><note>Outside</note>",
            "<relay><note>  </note></relay>",
            "<relay from=wrong><note>Wrong</note></relay>",
            "<relay><note>Wrong<note>Nested</note></note></relay>",
            "<relay><note>Wrong</note><note extra='x'></relay>",
            "<relay></note><note>Wrong</relay>",
            "<relay><note>Wrong</relay></note>",
            "<relay>Header</relay><note>Wrong</note>Outside",
        )]
        assert turns.claude_request(invalid[0]) == ("Fixture metadata", None)
        assert turns.claude_request(invalid[0], naming=False) == (None, None)
        first = agents._first_request([compact(invalid[0]).encode()])
        assert agents._title_values(first) == ("Fixture metadata", None)
        encoded = dict(user("<relay>Header<note>&lt;Check&gt; /api/recipes</note></relay>"), isMeta=True)
        invalid.append(dict(user("<relay>Header<note>&lt;Check&gt; /api/recipes?q=x</note></relay>"), isMeta=True))
        invalid.append(dict(user("<relay><note>&lt;note&gt;Wrong&lt;/note&gt;</note></relay>"), isMeta=True))
        invalid.append(dict(user(relay), isMeta="true"))
        assert agents._title_values(agents._first_request([compact(valid).encode()]))[1] == "Read the recipe notes"
        ordinary = (relay, invalid[0]["message"]["content"],
                    "</note> Stray close", "&lt;relay&gt;&lt;note&gt;Encoded&lt;/note&gt;&lt;/relay&gt;",
                    "<tag>Prelude</tag>" + relay)
        for value in ordinary:
            rec = user(value)
            item = asked(value)["payload"]["item"]
            assert not turns.claude_request(rec)[1] and not turns.claude_request(rec, naming=False)[1], value
            assert not agents._title_values(agents._first_request([compact(rec).encode()]))[1]
            assert not turns.codex_request(item)
            line = compact(asked(value)).encode()
            assert turns.codex_head([line], False, False)[2] in (None, "")
            assert turns.codex_head([compact(asked("Earlier direct request")).encode(), line], True, False)[3] == (
                "Earlier direct request")
        write_log(home, "relay-ordinary", [asked(relay)])
        write_log(home, "relay-previous", [asked("Earlier direct request"), *[asked(v) for v in ordinary]])
        literal = dict(user("<relay><note><b>Read</b> recipes</note></relay>"), isMeta=True)
        for naming in (True, False):
            assert turns.claude_request(encoded, naming=naming)[1] == "<Check> recipes"
            assert turns.claude_request(literal, naming=naming)[1] == "<b>Read</b> recipes"
            assert turns.claude_request(valid, naming=naming)[1] == "Read the recipe notes"
            for rec in invalid:
                assert turns.claude_request(rec, naming=naming)[1] is None, rec
        notes = [
            user("Prepare the cookbook"), user("Earlier direct request"), valid, *invalid, *[user(v) for v in ordinary],
            {**user("<relay><note>Malformed relay</note>"), "isMeta": True},
            {**user("Private metadata"), "isMeta": True},
            {**user("Sidechain"), "isSidechain": True}, {**user("Summary"), "isCompactSummary": True},
            {**user("Transcript only"), "isVisibleInTranscriptOnly": True},
            {"type": "user", "message": {"role": "assistant", "content": "Contradictory role"}},
            result("tool"), user(" "), user("<note>" + "x" * 1_000_000), text("Reply"),
        ]
        claude_log(root, run, root, notes, sid="notes")
        oversized = "A single request " + "x" * agents.CAP
        claude_log(root, run, root, [user("First request headline"), user(oversized),
                                   *[text("Working") for _ in range(60)]], sid="oversized")
        claude_log(root, run, root, [valid, user(relay), text("Reply")], sid="relay-valid")
        claude_log(root, run, root, [user(ordinary[1]), text("Reply")], sid="relay-ordinary-claude")
        for sid in ("notes", "oversized", "relay-valid", "relay-ordinary-claude"):
            (agents.SESSIONS / f"{sid}.json").write_text(json.dumps({"sessionId": sid, "nameSource": "derived"}))
        board.refresh()
        deadline = time.monotonic() + 5
        detail = keyed(get, "agent/notes.json", deadline)
        assert detail["request"] == "Read the recipe notes" and detail["message"] == "Reply"
        detail = keyed(get, "agent/oversized.json", deadline)
        assert detail["title"] == "First request headline"
        assert "request" not in detail and detail["message"] == "Working"
        detail = keyed(get, "agent/relay-valid.json", deadline)
        assert detail["title"] == "Read the recipe notes" and "request" not in detail
        for sid, name in (("relay-ordinary", "Read the recipe notes"), ("relay-ordinary-claude", "Fixture metadata")):
            detail = keyed(get, f"agent/{sid}.json", deadline)
            assert detail["name"] == name and not {"title", "request"} & detail.keys()
        detail = keyed(get, "agent/relay-previous.json", deadline)
        assert detail["title"] == "Earlier direct request" and "request" not in detail
