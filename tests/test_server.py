"""Checks for the server, the key, the QR code and the poller. Run with the others: python3 tests/test_agents.py"""
import contextlib, http.client, io, json, os, sys, tempfile, threading, time
from pathlib import Path
from unittest import mock

import agents, qr
import server as board
from test_agents import LISTING, NOON, call, row, text, transcript, use_root


def test_the_poller_survives_a_damaged_history():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        board.make_server("127.0.0.1", 0).server_close()
        transcript(root, "-x-app", "s1", [text("hi")])
        agents.listing = lambda: [{"sessionId": "s1", "cwd": "/x/app", "name": "Alpha", "status": "idle"}]
        agents.HISTORY.write_bytes(b'\xff\n{"at": 1, "project": [], "family": 7, "seconds": 1}\n')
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
                assert get("/panel-action.js")[0] == 404
                assert get("/wrong-key/panel-action.js")[0] == 404
                status, cache, media, body = get(f"/{key}/panel-action.js", "Content-Type")
                assert status == 200, "the studio imports its action module from a keyed route"
                assert cache == "no-store" and media == "text/javascript; charset=utf-8"
                assert body == (web / "panel-action.js").read_bytes()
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
    from test_codex import codex_home, ev, running, spawned, write_log

    now = int(time.time())
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home, \
            mock.patch.object(board, "shared", {"state": {}, "previous": None}):
        root = use_root(tmp)
        alpha = {"sessionId": "claude", "cwd": "/x/app", "name": "Alpha", "status": "busy"}
        transcript(root, "-x-app", "claude", [text("Claude A.")])
        listing = mock.Mock(return_value=[alpha])
        agents.listing = listing
        path = write_log(home, "root", running(ev("task_complete", 5, last_agent_message="First reply.")), now)
        helper = write_log(home, "helper", running(), now, spawned("root", "First helper"))
        board.refresh()
        good, old = board.shared["state"], agents.detail("root")
        assert old["message"] == "First reply." and old["subagents"][0]["name"] == "First helper"

        write_log(home, "root", running(ev("task_complete", 5, last_agent_message="Second reply.")), now + 1)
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
        expected_plan = {"hours": {"used": 5, "resets": NOON + 3600}}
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

    events = []
    incoming = {"now": 18, "rooms": [], "home": [], "today": None, "tokens": None, "plan": None}
    accepted.observed = {"status": "fresh", "rooms": []}  # a fresh empty listing remains countable
    with mock.patch.object(board, "shared", {"state": {"now": None}, "previous": None}), \
            mock.patch.object(agents, "_lookup", None), \
            mock.patch.object(agents, "build_snapshot", return_value=(incoming, (accepted, {}))), \
            mock.patch.object(agents, "record"), \
            mock.patch.object(agents, "recap", side_effect=lambda *a: events.append("recap") or 1), \
            mock.patch.object(agents, "tokens", side_effect=lambda *a, **k: events.append("tokens") or {"total": 0}) as count:
        board.refresh()
        count.assert_called_once_with(18, here=True)
        assert events == ["recap", "tokens"], events

    incoming["tokens"] = {"total": 99}
    with mock.patch.object(board, "shared", {"state": {"now": None}, "previous": None}), \
            mock.patch.object(agents, "_lookup", None), \
            mock.patch.object(agents, "build_snapshot", return_value=(incoming, (accepted, {}))), \
            mock.patch.object(agents, "record"), mock.patch.object(agents, "recap", return_value=1), \
            mock.patch.object(agents, "tokens", side_effect=OSError("token read")) as count:
        board.refresh()
        count.assert_called_once_with(18, here=True)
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
