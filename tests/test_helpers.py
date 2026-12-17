"""Cross-tool attachment through the command, store, snapshot and studio."""
import errno, http.client, json, os, stat, subprocess, sys, tempfile, threading
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

import agents, demo, pals, places

CP = "claude:00000000-0000-0000-0000-000000000001"
XC = "codex:00000000-0000-0000-0000-000000000002"
XP = "codex:00000000-0000-0000-0000-000000000003"
CC = "claude:00000000-0000-0000-0000-000000000004"


def attach(home, *args):
    user = home.parent / "user"
    env = {**os.environ, "PIXEL_AGENT_PALS_HOME": str(home), "CLAUDE_CONFIG_DIR": str(home / "claude"),
           "CODEX_HOME": str(home / "codex"), "HOME": str(user), "PIXEL_AGENT_PALS_BIN": str(user / ".local/bin")}
    return subprocess.run([sys.executable, pals.__file__, *args], env=env, capture_output=True, timeout=10)


def test_attach_command():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp) / "pals"
        user = Path(tmp) / "user"
        user.mkdir()
        owned = (user / "Library/LaunchAgents/pixel-agent-pals.plist",
                 user / ".config/systemd/user/pixel-agent-pals.service", user / ".local/bin/pixel-agent-pals")
        for args in (("attach",), ("attach", CP), ("attach", CP, XC, "secret-marker"),
                     ("attach", CP, CC), ("attach", CP, "codex:" + CP[7:]),
                     ("attach", CP, XC + "\n"), ("attach", CP, XC.upper()), ("attach", CP, "codex:../secret-marker"),
                     ("attach", CP, XC.replace("codex", "other")), ("attach", "--local", CP, XC),
                     ("--local", "attach", CP, "secret-marker"), ("--local", "attach"), ("attach", CP, XC, "--wifi")):
            result = attach(home, *args)
            assert result.returncode == 2 and result.stdout == b"" and result.stderr == b"Usage: pixel-agent-pals attach PARENT CHILD\n", result
            assert list(Path(tmp).iterdir()) == [user], list(Path(tmp).iterdir())
            assert not any(os.path.lexists(path) for path in owned), owned
        for parent, child in ((CP, XC), (XP, CC)):
            result = attach(home, "attach", parent, child)
            assert result.returncode == 0 and result.stdout == result.stderr == b"", result
        data = (home / "helpers.txt").read_text()
        assert [line.split()[1:] for line in data.splitlines()] == [[CP, XC], [XP, CC]]
        (home / "helpers.txt").write_text("bad")
        result = attach(home, "attach", CP, XC)
        assert result.returncode == 1 and result.stdout == b"" and result.stderr == b"Could not save helper report.\n", result


def test_attach_store():
    import helpers

    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp) / "pals"
        path = home / "helpers.txt"
        with ThreadPoolExecutor(2) as pool:
            writes = [pool.submit(helpers.report, home, p, c, 100, 120) for p, c in ((CP, XC), (XP, CC))]
            for write in writes:
                write.result(timeout=10)
        helpers.report(home, CP, XC, 101, 120)
        assert helpers.reports(home, 101, 120) == {(CP, XC): 101, (XP, CC): 100}
        assert set(path.read_bytes().splitlines(keepends=True)) == {f"101 {CP} {XC}\n".encode(), f"100 {XP} {CC}\n".encode()}
        assert stat.S_IMODE(path.stat().st_mode) == 0o600 and stat.S_IMODE(home.stat().st_mode) == 0o700
        assert helpers.reports(home, 221, 120) == {(CP, XC): 101}
        before = path.read_bytes()
        with mock.patch.object(os, "replace", side_effect=OSError(errno.EIO, "disk")):
            assert_write_fails(helpers, home)
        assert path.read_bytes() == before and list(home.iterdir()) == [path]

        line = f"100 {CP} {XC}\n".encode()
        count, padding = divmod(65536, len(line))
        assert padding <= count
        full = (b"0" + line) * padding + line * (count - padding)
        assert len(full) == 65536
        path.write_bytes(full)
        assert helpers.reports(home, 100, 120) == {(CP, XC): 100}
        path.write_bytes(b"0" + full)
        assert helpers.reports(home, 100, 120) == {}
        path.write_bytes(b"")
        assert helpers.reports(home, 100, 120) == {}
        helpers.report(home, CP, XC, 100, 120)
        good = path.read_bytes()
        for bad in (good[:-1], b"\xff", b"x" * 65536, b"x" * 65537, b"9" * 13 + good[3:],
                    good + f"102 {XP} {CC}\n".encode()):
            path.write_bytes(bad)
            assert helpers.reports(home, 101, 120) == {}
            assert_write_fails(helpers, home)
            assert path.read_bytes() == bad

        for open_file in (lambda: path.symlink_to(target), lambda: os.mkfifo(path)):
            target = Path(tmp) / "outside"
            target.write_bytes(good)
            path.unlink()
            open_file()
            assert helpers.reports(home, 101, 120) == {}
            assert_write_fails(helpers, home)
            assert target.read_bytes() == good

        path.unlink()
        path.write_bytes(good)
        open_path = os.open

        def denied(name, *args, **kwargs):
            if name == path:
                raise PermissionError(errno.EACCES, "denied")
            return open_path(name, *args, **kwargs)

        with mock.patch.object(os, "open", side_effect=denied):
            assert helpers.reports(home, 101, 120) == {}
            assert_write_fails(helpers, home)
        assert path.read_bytes() == good

        # A writer can wait across a clock tick while a newer report goes in first.
        import fcntl
        clock = [100]
        flock = fcntl.flock

        def lock_then_tick(fd, mode):
            flock(fd, mode)
            clock[0] = 101

        path.write_text(f"101 {XP} {CC}\n")
        with mock.patch.object(fcntl, "flock", side_effect=lock_then_tick), mock.patch.object(helpers.time, "time", side_effect=lambda: clock[0]):
            helpers.report(home, CP, XC, None, 120)
        assert helpers.reports(home, 101, 120) == {(XP, CC): 101, (CP, XC): 101}

        # The reader validates the inode it opened against a clock sampled after that open.
        clock[0] = 100

        def open_then_tick(*args, **kwargs):
            fd = open_path(*args, **kwargs)
            clock[0] = 101
            return fd

        with mock.patch.object(os, "open", side_effect=open_then_tick), mock.patch.object(helpers.time, "time", side_effect=lambda: clock[0]):
            assert helpers.reports(home, None, 120) == {(XP, CC): 101, (CP, XC): 101}


def assert_write_fails(helpers, home):
    try:
        helpers.report(home, CP, XC, 101, 120)
    except (OSError, ValueError):
        return
    assert False, "invalid or interrupted write was accepted"


def test_attach_cleanup():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        for name in ("helpers.txt", "helpers-killed.new", "unrelated.new", "helpers-old.txt"):
            (home / name).touch()
        (home / "helpers-directory.new").mkdir()
        os.mkfifo(home / "helpers-bad.new")
        (home / "app").mkdir()
        (home / "app/pals.py").touch()
        with mock.patch.object(pals, "DATA", home), mock.patch.object(pals, "COMMAND", home / "no-command"), \
                mock.patch.object(pals, "stop") as stop, mock.patch("builtins.print"):
            pals.uninstall()
        stop.assert_called_once_with()
        assert {p.name for p in home.iterdir()} == {"unrelated.new", "helpers-old.txt", "helpers-directory.new"}


def test_attach_overlaps_uninstall():
    overlap_uninstall(delayed=False)


def test_attach_waiting_during_uninstall():
    overlap_uninstall(delayed=True)


def overlap_uninstall(delayed):
    import fcntl
    import helpers

    with tempfile.TemporaryDirectory() as tmp, ThreadPoolExecutor(2) as pool:
        home = Path(tmp)
        entry = home / "app/pals.py"
        entry.parent.mkdir()
        entry.touch()
        report = home / "helpers.txt"
        unrelated = home / "keep.txt"
        unrelated.touch()
        with mock.patch.object(pals, "DATA", home), mock.patch.object(pals, "__file__", str(entry)), \
                mock.patch.object(pals, "COMMAND", home / "no-command"), mock.patch.object(pals, "stop"):
            pals.attach((CP, XC))
            assert report.is_file()
            paused, release, uninstall_ready = threading.Event(), threading.Event(), threading.Event()
            uninstall_locking = threading.Event()
            flock, new_file, cleanup = fcntl.flock, tempfile.NamedTemporaryFile, helpers.cleanup

            def write():
                nonlocal writer
                writer = threading.current_thread()
                try:
                    pals.attach((CP, XC))
                except SystemExit as error:
                    return error.code

            def pause():
                paused.set()
                assert release.wait(5)

            def lock(fd, mode):
                if threading.current_thread() is writer:
                    if delayed:
                        pause()
                else:
                    uninstall_locking.set()
                    uninstall_ready.set()
                flock(fd, mode)

            def create(*args, **kwargs):
                if not delayed:
                    pause()
                return new_file(*args, **kwargs)

            def cleaned(data):
                cleanup(data)
                uninstall_ready.set()

            writer = None
            with mock.patch.object(fcntl, "flock", side_effect=lock), \
                    mock.patch.object(tempfile, "NamedTemporaryFile", side_effect=create), \
                    mock.patch.object(helpers, "cleanup", side_effect=cleaned), mock.patch("builtins.print"):
                pending = pool.submit(write)
                try:
                    assert paused.wait(5), "renewal did not reach its write barrier"
                    uninstall = pool.submit(pals.uninstall)
                    assert uninstall_ready.wait(5), "uninstall did not reach the report directory"
                    if delayed or not uninstall_locking.is_set():
                        uninstall.result(timeout=5)
                finally:
                    release.set()
                result = pending.result(timeout=5)
                uninstall.result(timeout=5)
            assert list(home.iterdir()) == [unrelated], [p.name for p in home.iterdir()]
            assert result == ("Could not save helper report." if delayed else None), result
            entry.parent.mkdir()
            entry.touch()
            pals.attach((CP, XC))
            assert report.is_file()
            unrelated.unlink()
            with mock.patch("builtins.print"):
                pals.uninstall()
            assert not home.exists()


def sid(endpoint):
    return endpoint.split(":")[1]


HELPER_KEYS = {"id", "name", "family", "model", "effort", "state"}
NOW = 1_790_000_060


def assert_helpers(rows, transferred_id):
    marked = [h["id"] for h in rows if "crossHost" in h]
    assert marked == ([] if transferred_id is None else [transferred_id]), (transferred_id, rows)
    for h in rows:
        if h["id"] == transferred_id:
            assert h["crossHost"] is True and set(h) == HELPER_KEYS | {"crossHost"}, h
        else:
            assert set(h) == HELPER_KEYS, h


def desks(state):
    return {a["id"]: a for room in state["rooms"] for a in room["agents"]}


class Mixed:
    def __init__(self, tmp, home):
        from test_agents import text, transcript, use_root
        from test_codex import ctx, running, spawned, write_log

        self.root, self.home = use_root(tmp), home
        self.claude_room, self.codex_room = self.root / "recipes", self.root / "test-kitchen"
        self.claude_room.mkdir()
        self.codex_room.mkdir()
        self.rows = [{"sessionId": sid(endpoint), "cwd": str(self.claude_room), "name": name, "status": "busy", "pid": 1}
                     for endpoint, name in ((CP, "Claude parent"), (CC, "Claude child"))]
        for endpoint in (CP, CC):
            transcript(self.root, "recipes", sid(endpoint), [text("CHILD-MESSAGE" if endpoint == CC else "Parent note", "claude-sonnet-5-5")])
        self.child_log = agents.PROJECTS / "recipes" / (sid(CC) + ".jsonl")
        helper = agents.PROJECTS / "recipes" / sid(CP) / "subagents" / "agent-native.jsonl"
        helper.parent.mkdir(parents=True)
        helper.write_text(json.dumps(text("Native helper")) + "\n")
        helper.with_suffix(".meta.json").write_text('{"description":"Native Claude"}')
        os.utime(helper, (NOW, NOW))
        self.native = helper
        self.codex_child = write_log(home, sid(XC), running(ctx("gpt-6.2-luna", "low", 3)), NOW, {"cwd": str(self.codex_room)})
        self.codex_parent = write_log(home, sid(XP), running(ctx(t=3)), NOW, {"cwd": str(self.claude_room)})
        write_log(home, "native-codex", running(), NOW, spawned(sid(XP), "Native Codex"))
        write_log(home, "control", running(ctx(t=3)), NOW - 60, {"cwd": str(self.claude_room)})
        self.path = self.root / "helpers.txt"

    def snapshot(self):
        return agents.snapshot()

    def save(self, *pairs, age=0):
        self.path.write_text("".join(f"{NOW - age} {parent} {child}\n" for parent, child in pairs))


@contextmanager
def mixed():
    from test_codex import codex_home

    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home:
        fixture = Mixed(tmp, home)
        with mock.patch.object(agents, "listing", side_effect=lambda: fixture.rows), mock.patch.object(agents.time, "time", return_value=NOW):
            yield fixture


def test_mixed_desks():
    from test_agents import launch, named, spawned, text, transcript
    from test_codex import ctx, running, write_log

    with mixed() as f:
        team = "chan_01Kitchen"
        for endpoint in (CP, CC):
            transcript(f.root, "recipes", sid(endpoint), [spawned("session_01Kitchen"), named("Kitchen", team), text("Prep")])
        ordinary = desks(f.snapshot())
        assert ordinary[team]["team"] == [sid(CC), sid(CP)]
        f.save((CP, XC), (XP, CC), (CP, XC))
        state = f.snapshot()
        attached = desks(state)
        assert set(attached) == {sid(CP), sid(XP), "control", team} and not state["home"], attached
        assert attached[team]["team"] == [sid(CP)]
        assert all(r["agents"] for r in state["rooms"])
        for parent, child in ((CP, XC), (XP, CC)):
            previous = ordinary[sid(parent)]
            expected = {key: ordinary[sid(child)][key] for key in HELPER_KEYS}
            helpers = attached[sid(parent)]["subagents"]
            assert_helpers(helpers, sid(child))
            expected["crossHost"] = True
            assert helpers == sorted([*previous["subagents"], expected], key=lambda h: h["name"])
            assert agents.detail(sid(parent))["subagents"] == helpers
            assert agents.detail(sid(child)) is None
            assert attached[sid(parent)]["team"] == previous["team"]

        f.codex_child.rename(f.codex_child.with_name(f.codex_child.name.replace("T10-", "T09-")))
        write_log(f.home, sid(XC), running(ctx("gpt-6.2-astra", "max", 3)), NOW + 1, {"cwd": str(f.codex_room)})
        assert any(h["model"] == "Codex Astra 6.2" and h["effort"] == "max" for h in desks(f.snapshot())[sid(CP)]["subagents"])

        f.rows[0]["status"] = "idle"
        f.native.unlink()
        parent_log = agents.PROJECTS / "recipes" / (sid(CP) + ".jsonl")
        os.utime(parent_log, (NOW - 1801, NOW - 1801))
        f.path.unlink()
        assert {a["id"] for a in f.snapshot()["home"]} == {sid(CP)}
        f.save((CP, XC))
        parent = desks(f.snapshot())[sid(CP)]
        assert (parent["state"], parent["activity"]) == ("Waiting", "Waiting on 1 helper")
        with parent_log.open("a") as stream:
            stream.write(json.dumps(launch("recent", NOW - 4)) + "\n")
        f.native.write_text("{}\n")
        os.utime(f.native, (NOW, NOW))
        parent = desks(f.snapshot())[sid(CP)]
        assert (parent["state"], parent["activity"], parent["since"]) == ("Waiting", "Waiting on 1 background command and 2 helpers", NOW - 4), parent


def test_mixed_fallback():
    from test_agents import call, text, transcript
    from test_codex import ctx, ev, running, spawned, write_log

    with mixed() as f:
        baseline = desks(f.snapshot())

        def ordinary(*pairs, age=0):
            f.path.unlink(missing_ok=True)
            expected = desks(f.snapshot())
            f.save(*pairs, age=age)
            assert desks(f.snapshot()) == expected

        for age in (-1, 121):
            ordinary((CP, XC), age=age)
        for age in (0, 120):
            f.save((CP, XC), age=age)
            assert sid(XC) not in desks(f.snapshot())
        extra = "claude:00000000-0000-0000-0000-000000000005"
        for pairs in (((CP, XC), (extra, XC)), ((extra, XC), (CP, XC)),
                      ((CP, XC), (XC, CC)), ((CP, XC), (XC, CP)),
                      ((CP, XP),), ((CP.replace("claude", "codex"), CC),), ((CP, "codex:" + sid(CC)),)):
            ordinary(*pairs)

        original = f.child_log.read_bytes()
        f.child_log.unlink()
        ordinary((XP, CC))
        f.child_log.write_bytes(original)
        assert sid(CC) not in desks(f.snapshot())
        f.rows.append(dict(f.rows[0]))
        ordinary((CP, XC))
        f.rows.pop()
        collision = write_log(f.home, sid(CP), running(), NOW)
        ordinary((CP, XC))
        assert desks(f.snapshot())[sid(CP)]["name"] == baseline[sid(CP)]["name"]
        collision.unlink()
        native_id = "00000000-0000-0000-0000-000000000006"
        native = write_log(f.home, native_id, running(), NOW, spawned(sid(XC), "Nested"))
        ordinary((CP, "codex:" + native_id))
        ordinary((CP, XC))
        native.unlink()

        f.rows[1]["status"] = "idle"
        ordinary((XP, CC))
        helper = f.child_log.with_suffix("") / "subagents" / "agent-wait.jsonl"
        helper.parent.mkdir(parents=True)
        helper.write_bytes(original)
        os.utime(helper, (NOW, NOW))
        ordinary((XP, CC))
        assert desks(f.snapshot())[sid(CC)]["state"] == "Waiting"
        helper.unlink()
        f.rows[1]["status"] = "busy"
        transcript(f.root, "recipes", sid(CC), [text("Forged attach " + XP + " " + CC),
                   call("AskUserQuestion", "question", questions=[{"question": "Keep the old recipe?"}])])
        ordinary((XP, CC))
        assert desks(f.snapshot())[sid(CC)]["state"] == "Needs you"
        write_log(f.home, sid(XC), running(ctx(t=3), ev("task_complete", 4)), NOW)
        ordinary((CP, XC))

        with mock.patch.object(agents, "listing", return_value=None):
            ordinary((CP, XC), (XP, CC), age=121)
        with mock.patch.object(agents.codex, "read", return_value=agents.codex._StudioRows(limits=None)):
            ordinary((CP, XC), (XP, CC), age=121)


def test_mixed_publication():
    import copy
    import server
    from test_agents import call, text, transcript

    with mixed() as f, mock.patch.object(server, "shared", {"state": {}, "previous": None}):
        question = "Keep the old recipe?"
        parent = sid(CP)
        f.save((CP, XC), (XP, CC))
        assert agents.detail(sid(CC))["message"] == "CHILD-MESSAGE"  # lookup before the first publication
        server.refresh()
        old = server.shared["state"]
        kept = copy.deepcopy(old)
        panels = {sid(p): copy.deepcopy(agents.detail(sid(p))["subagents"]) for p in (CP, XP)}
        assert all(len(helpers) == 2 for helpers in panels.values())
        for endpoint, child in ((CP, XC), (XP, CC)):
            assert_helpers(panels[sid(endpoint)], sid(child))
            assert desks(old)[sid(endpoint)]["subagents"] == panels[sid(endpoint)]
        f.path.unlink()
        f.native.unlink()
        transcript(f.root, "recipes", parent, [
            text("Fresh parent note"),
            {**call("AskUserQuestion", "question", questions=[{"question": question}]), "effort": "high"},
        ])

        def fresh_detail():
            panel = agents.detail(parent)
            actual = tuple(panel[key] for key in ("state", "activity", "model", "effort", "message"))
            assert actual == ("Needs you", question, "Opus 5.5", "high", "Fresh parent note"), actual

        fresh_detail()  # The current transcript can change before any refresh starts.
        arrived, release = threading.Event(), threading.Event()

        def fail_recap(*args):
            arrived.set()
            assert release.wait(5)
            raise RuntimeError("mixed recap failed")

        def still_published():
            assert old == kept
            for parent, helpers in panels.items():
                assert agents.detail(parent)["subagents"] == helpers
            fresh_detail()
            assert all(agents.detail(sid(c)) is None for c in (XC, CC))

        with mock.patch.object(agents, "recap", side_effect=fail_recap):
            worker = threading.Thread(target=server.refresh)
            worker.start()
            try:
                assert arrived.wait(5), "refresh did not reach recap"
                still_published()
            finally:
                release.set()
                worker.join(5)
                assert not worker.is_alive()
        assert server.shared["state"] == {**old, "error": server.UNREADABLE}
        still_published()
        server.refresh()
        assert "error" not in server.shared["state"] and old == kept
        f.native.write_text(json.dumps(text("New native work")) + "\n")
        os.utime(f.native, (NOW, NOW))
        assert agents.detail(parent)["subagents"] == []  # An empty published list is frozen too.
        assert [h["name"] for h in agents.detail(sid(XP))["subagents"]] == ["Native Codex"]
        assert all(agents.detail(sid(c)) for c in (XC, CC))


def test_mixed_privacy():
    import server
    from test_agents import call, text, transcript
    from test_codex import ctx, ev, item, running as records, write_log
    from test_pals import running

    with mock.patch.multiple(__name__, XP="codex:019abcd0-1234-4123-89ab-0123456789ab",
                             XC="codex:019abcd0-1234-4123-89ab-0123456789ac"), mixed() as f, \
            mock.patch.object(server, "shared", {"state": {}, "previous": None}), \
            mock.patch.dict(agents._counted, clear=True), running(server.make_server("127.0.0.1", 0)) as port:
        transcript(f.root, "recipes", sid(CC), [text("CHILD-MESSAGE"), call("Bash", "private", command="echo TOOL-MARKER")])
        write_log(f.home, sid(XC), records(ctx(t=3), ev("agent_message", 4, message="CHILD-MESSAGE"),
                  item("FileChange", 5, changes=[{"path": "src/child.py"}])),
                  NOW, {"cwd": "/tmp/PATH-MARKER", "base_instructions": "CREDENTIAL-MARKER"})
        f.save((CP, XC), (XP, CC))
        report = f.path.read_bytes()
        assert report == f"{NOW} {CP} {XC}\n{NOW} {XP} {CC}\n".encode()
        key = server.key()

        def fetch(method, path, body=None):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                conn.request(method, path, body=body)
                reply = conn.getresponse()
                return reply.status, reply.read()
            finally:
                conn.close()

        server.refresh()
        status, public = fetch("GET", f"/{key}/state.json")
        published = desks(json.loads(public))
        assert status == 200 and set(published) == {sid(CP), sid(XP), "control"}
        assert fetch("GET", "/wrong-key/state.json")[0] == 404
        assert b"codex://" not in public
        for parent, child in ((CP, XC), (XP, CC)):
            status, panel = fetch("GET", f"/{key}/agent/{sid(parent)}.json")
            assert status == 200
            detail = json.loads(panel)
            assert detail["link"] == ("codex://threads/" + sid(XP) if parent == XP else None)
            assert detail["action"] == ("codex" if parent == XP else "claude")
            assert_helpers(detail["subagents"], sid(child))
            assert detail["subagents"] == published[sid(parent)]["subagents"]
            assert fetch("GET", f"/{key}/agent/{sid(child)}.json")[0] == 404
            assert fetch("GET", f"/wrong-key/agent/{sid(parent)}.json")[0] == 404
            public += panel
        assert fetch("GET", f"/{key}/attach")[0] == 404
        assert fetch("POST", f"/{key}/attach", body=report)[0] >= 400
        assert f.path.read_bytes() == report
        assert b"child.py" not in public

        # A desk stretch already in progress ends at transfer and remains in history.
        f.path.unlink()
        server.refresh()
        status, child_panel = fetch("GET", f"/{key}/agent/{sid(XC)}.json")
        assert status == 200 and json.loads(child_panel)["link"] == "codex://threads/" + sid(XC)
        assert json.loads(child_panel)["steps"] == ["Editing child.py"]
        f.path.write_bytes(report)
        server.refresh()
        assert fetch("GET", f"/{key}/agent/{sid(XC)}.json")[0] == 404
        rows = places.HISTORY.read_bytes()
        assert any(row["id"] == sid(XC) for row in map(json.loads, rows.splitlines()))
        server.refresh()
        assert places.HISTORY.read_bytes() == rows
        assert b"child.py" not in rows
        for marker in (b"CHILD-MESSAGE", b"TOOL-MARKER", b"PATH-MARKER", b"CREDENTIAL-MARKER", CP.encode(), XC.encode(), XP.encode(), CC.encode()):
            assert marker not in public
        assert b"codex://" not in rows and b"crossHost" not in rows and b"crossHost" not in report
        assert b"CREDENTIAL-MARKER" not in rows and b"TOOL-MARKER" not in rows and b"CHILD-MESSAGE" not in rows


def test_mixed_demo():
    for when in (19, 20, 25, 39, 40):
        with mock.patch.object(demo, "clock", return_value=when):
            seated = desks(demo.snapshot())
            for i, name, model, effort in ((5, "Tess", "Codex Luna", "low"), (10, "Bea", "Sonnet 5.5", "high")):
                helpers = seated[f"demo-{i}"]["subagents"]
                assert [(h["name"], h["model"], h["effort"]) for h in helpers] == ([(name, model, effort)] if 20 <= when < 40 else [])
                assert_helpers(helpers, "h0" if 20 <= when < 40 else None)
                assert demo.detail(f"demo-{i}")["subagents"] == helpers
            for agent in seated.values():
                if agent["id"] in ("demo-5", "demo-10"):
                    continue
                assert_helpers(agent["subagents"], None)
                assert demo.detail(agent["id"])["subagents"] == agent["subagents"]
            assert seated["demo-6"]["subagents"][0]["name"] == "Pip"
