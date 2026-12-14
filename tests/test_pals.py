"""Checks for the command, the status line and the login service. Run with the others: python3 tests/test_agents.py"""
import contextlib, errno, io, json, os, plistlib, select, socket, socketserver, struct, subprocess, sys, tempfile, threading, time
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from unittest import mock

import agents, pals, server


def test_plan_comes_from_the_status_line():
    with tempfile.TemporaryDirectory() as tmp:
        agents.PLAN, kept = Path(tmp) / "plan.json", agents.PLAN
        try:
            assert agents.plan(100) is None
            stdin = mock.Mock(buffer=mock.Mock(read=lambda n: json.dumps({"rate_limits": {"five_hour": {"used_percentage": 23.5, "resets_at": 500},
                                                                                         "seven_day": {"used_percentage": 140, "resets_at": 50}}}).encode()))
            with mock.patch.object(sys, "stdin", stdin), mock.patch("builtins.print") as said:
                pals.statusline([])
            assert said.call_args[0][0] == "5-hour 24% · week 140%"
            assert agents.plan(100) == {"hours": {"used": 24, "resets": 500}}, "a limit that has reset is left out"
            agents.PLAN.write_text("broken")
            assert agents.plan(100) is None
        finally:
            agents.PLAN = kept


def run_statusline(home, stdin, *args, snippet=None):
    """The real command, in its own process, with its files in a temporary folder."""
    env = {**os.environ, "PIXEL_AGENT_PALS_HOME": str(home)}
    cmd = [sys.executable, str(Path(pals.__file__)), "statusline", *args] if snippet is None else [sys.executable, "-c", snippet]
    cwd = None if snippet is None else Path(pals.__file__).parent
    return subprocess.run(cmd, input=stdin, capture_output=True, env=env, cwd=cwd, timeout=60)


def limits(five, week=140):
    return json.dumps({"rate_limits": {"five_hour": {"used_percentage": five, "resets_at": 500}, "seven_day": {"used_percentage": week, "resets_at": 50}}}).encode()


def test_statusline_loads_neither_the_server_nor_the_qr_code():
    with tempfile.TemporaryDirectory() as tmp:
        code = "import sys, pals; sys.argv = ['pals', 'statusline']; pals.main(); print(sorted({'server', 'qr'} & set(sys.modules)))"
        r = run_statusline(tmp, b"{}", snippet=code)
        assert r.returncode == 0 and r.stdout.decode().splitlines()[-1] == "[]", r


def test_statusline_skips_a_limit_that_is_not_a_number():
    with tempfile.TemporaryDirectory() as tmp:
        for bad in (float("nan"), float("inf"), "x"):
            r = run_statusline(tmp, limits(bad))
            assert r.returncode == 0 and r.stdout == b"week 140%\n", (bad, r.returncode, r.stdout, r.stderr)


def test_statusline_skips_a_number_too_large_for_a_float():
    with tempfile.TemporaryDirectory() as tmp:
        huge = b"1" + b"0" * 400
        body = b'{"rate_limits": {"five_hour": {"used_percentage": ' + huge + b', "resets_at": 500}, "seven_day": {"used_percentage": 140, "resets_at": 50}}}'
        r = run_statusline(tmp, body)
        assert r.returncode == 0 and r.stdout == b"week 140%\n", (r.returncode, r.stdout[:80], r.stderr[-300:])


def test_a_reading_with_no_usable_limit_keeps_the_last_good_plan():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        assert run_statusline(tmp, limits(23.5)).returncode == 0
        r = run_statusline(tmp, limits(float("nan"), week=float("nan")))
        assert r.returncode == 0 and json.loads((home / "plan.json").read_text())["five_hour"]["used_percentage"] == 23.5, r.stderr


def test_a_reading_with_no_usable_reset_time_is_printed_and_keeps_the_last_good_plan():
    with tempfile.TemporaryDirectory() as tmp:
        assert run_statusline(tmp, limits(23.5)).returncode == 0
        good = (Path(tmp) / "plan.json").read_bytes()
        for bad in (None, float("nan")):
            r = run_statusline(tmp, json.dumps({"rate_limits": {"five_hour": {"used_percentage": 30, "resets_at": bad}}}).encode())
            assert r.returncode == 0 and r.stdout == b"5-hour 30%\n", (bad, r.returncode, r.stdout, r.stderr)
            assert (Path(tmp) / "plan.json").read_bytes() == good, bad
        mixed = {"five_hour": {"used_percentage": 30, "resets_at": float("nan")}, "seven_day": {"used_percentage": 50, "resets_at": 900}}
        r = run_statusline(tmp, json.dumps({"rate_limits": mixed}).encode())
        saved = json.loads((Path(tmp) / "plan.json").read_text())
        assert r.stdout == b"5-hour 30% \xc2\xb7 week 50%\n" and "five_hour" not in saved and saved["seven_day"] == mixed["seven_day"], (r.stdout, saved)


def test_statusline_prints_the_limits_when_its_own_command_cannot_start():
    with tempfile.TemporaryDirectory() as tmp:
        plain = Path(tmp) / "plain"
        plain.write_text("#!/bin/sh\necho hi\n")  # not executable
        for command in ("missing-command-x", str(plain)):
            r = run_statusline(tmp, limits(23.5), command, "arg")
            assert r.returncode == 0 and r.stdout == b"5-hour 24% \xc2\xb7 week 140%\n", (command, r.returncode, r.stdout, r.stderr)
        for command in ("missing-command-x", str(plain)):  # one string: the shell reports it with exit 127 or 126
            r = run_statusline(tmp, limits(23.5), command)
            assert r.returncode == 0 and r.stdout == b"5-hour 24% \xc2\xb7 week 140%\n", (command, r.returncode, r.stdout, r.stderr)
        r = run_statusline(tmp, limits(23.5), "bash", str(Path(tmp) / "missing.sh"))  # separate words: bash starts, and reports its script with exit 127
        assert r.returncode == 0 and r.stdout == b"5-hour 24% \xc2\xb7 week 140%\n", (r.returncode, r.stdout, r.stderr)


def test_statusline_keeps_the_output_of_a_script_that_ends_with_127():
    with tempfile.TemporaryDirectory() as tmp:
        script = Path(tmp) / "script"
        script.write_text("#!/bin/sh\necho kept\nexit 127\n")
        script.chmod(0o755)
        r = run_statusline(tmp, limits(23.5), str(script))
        assert r.returncode == 0 and r.stdout == b"kept\n", (r.returncode, r.stdout, r.stderr)
        quiet = Path(tmp) / "quiet"
        quiet.write_text("#!/bin/sh\nexit 127\n")
        quiet.chmod(0o755)
        r = run_statusline(tmp, limits(23.5), str(quiet))
        assert r.returncode == 0 and r.stdout == b"5-hour 24% \xc2\xb7 week 140%\n", (r.returncode, r.stdout, r.stderr)


def test_statusline_runs_its_own_command_with_the_same_input():
    with tempfile.TemporaryDirectory() as tmp:
        body = limits(23.5)
        for args in (("cat",), ("cat", "-")):
            r = run_statusline(tmp, body, *args)
            assert r.returncode == 0 and r.stdout == body, (args, r.returncode, r.stdout, r.stderr)


def test_statusline_leaves_no_temporary_file_behind():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        assert run_statusline(tmp, limits(23.5)).returncode == 0
        assert sorted(p.name for p in home.iterdir()) == ["plan.json"]
        (home / "plan.json").unlink()
        (home / "plan.json" / "kept").mkdir(parents=True)  # the replace fails: plan.json is a folder
        r = run_statusline(tmp, limits(23.5))
        assert r.returncode == 0 and sorted(p.name for p in home.iterdir()) == ["plan.json"], (r.stderr, sorted(p.name for p in home.iterdir()))


def test_statusline_writes_past_a_leftover_plan_new_folder():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        (home / "plan.new").mkdir()
        r = run_statusline(tmp, limits(23.5))
        assert r.returncode == 0 and json.loads((home / "plan.json").read_text())["five_hour"]["used_percentage"] == 23.5, r.stderr


def test_two_sessions_at_once_each_finish_cleanly():
    with tempfile.TemporaryDirectory() as tmp:
        results = []
        workers = [threading.Thread(target=lambda i=i: results.append(run_statusline(tmp, limits(23.5 if i % 2 else 30)))) for i in range(4)]
        for w in workers:
            w.start()
        for w in workers:
            w.join()
        assert [r.returncode for r in results] == [0] * 4, [r.stderr for r in results]
        assert sorted(p.name for p in Path(tmp).iterdir()) == ["plan.json"]
        assert json.loads((Path(tmp) / "plan.json").read_text())["five_hour"]["used_percentage"] in (23.5, 30)


def test_two_sessions_never_share_a_temporary_file():
    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(agents, "PLAN", Path(tmp) / "plan.json"), mock.patch("builtins.print"), \
            mock.patch.object(sys, "stdin", mock.Mock(buffer=mock.Mock(read=lambda n: limits(23.5)))), mock.patch.object(Path, "replace"):  # both stop just before the replace
        for session in (1111, 2222):
            with mock.patch.object(os, "getpid", return_value=session):
                pals.statusline([])
        assert len(list(Path(tmp).iterdir())) == 2, list(Path(tmp).iterdir())


def test_uninstall_removes_a_status_line_file_a_killed_run_left():
    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(pals, "DATA", Path(tmp)), mock.patch.object(pals, "COMMAND", Path(tmp) / "no-command"), \
            mock.patch.object(pals, "stop") as stop, mock.patch("builtins.print"):
        (Path(tmp) / "app").mkdir()
        (Path(tmp) / "app/pals.py").touch()
        (Path(tmp) / "plan.json").write_text("{}")
        (Path(tmp) / "plan.4242.new").write_text("{}")
        (Path(tmp) / "plan.new").write_text("{}")  # the name the version before this one wrote
        pals.uninstall()
        stop.assert_called_once_with()
        assert not Path(tmp).exists(), list(Path(tmp).iterdir())


def test_uninstall_removes_a_temporary_file_the_server_left():
    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(pals, "DATA", Path(tmp)), mock.patch.object(pals, "COMMAND", Path(tmp) / "no-command"), \
            mock.patch.object(pals, "stop"), mock.patch("builtins.print"):
        (Path(tmp) / "app").mkdir()
        (Path(tmp) / "app/pals.py").touch()
        (Path(tmp) / "key").write_text("x")
        (Path(tmp) / server.KEY_FILE.with_suffix(".new").name).write_text("x")  # the server stopped before its replace
        pals.uninstall()
        assert not Path(tmp).exists(), list(Path(tmp).iterdir())


def test_uninstall_finishes_past_a_folder_named_like_a_status_line_file():
    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(pals, "DATA", Path(tmp)), mock.patch.object(pals, "COMMAND", Path(tmp) / "no-command"), \
            mock.patch.object(pals, "stop"), mock.patch("builtins.print"):
        (Path(tmp) / "app").mkdir()
        (Path(tmp) / "app/pals.py").touch()
        for name in ("plan.new", "plan.4242.new", "key.new"):
            (Path(tmp) / name).mkdir()
        pals.uninstall()
        assert not (Path(tmp) / "app").exists()


def test_settings_survive_bad_files():
    with tempfile.TemporaryDirectory() as tmp:
        pals.SETTINGS = Path(tmp) / "settings.json"
        assert pals.settings() == {"wifi": True, "port": 7257}
        for body, expected in (('{"wifi": false, "port": 9000}', (False, 9000)), ("broken", (True, 7257)), ('{"port": 0}', (True, 7257)), ('{"port": 99999}', (True, 7257)), ('{"port": "9"}', (True, 7257))):
            pals.SETTINGS.write_text(body)
            assert tuple(pals.settings().values()) == expected


def test_uninstall_leaves_other_folders_alone():
    with tempfile.TemporaryDirectory() as tmp:
        kept, pals.DATA = pals.DATA, Path(tmp)
        try:
            (Path(tmp) / "app").mkdir()
            (Path(tmp) / "app/precious").touch()
            (Path(tmp) / "key").touch()
            try:
                pals.uninstall()
                assert False, "it must refuse"
            except SystemExit:
                pass
            assert (Path(tmp) / "app/precious").exists() and (Path(tmp) / "key").exists()
        finally:
            pals.DATA = kept


@contextlib.contextmanager
def uninstall_fixture():
    with tempfile.TemporaryDirectory() as tmp:
        data, command = Path(tmp) / "!data", Path(tmp) / "command"
        (data / "app").mkdir(parents=True)
        (data / "app/pals.py").touch()
        with mock.patch.multiple(pals, DATA=data, COMMAND=command, LAUNCHER=data / "run",
                                 SETTINGS=data / "settings.json", SERVICE=Path(tmp) / "service"), \
                mock.patch.object(pals, "stop") as stop, contextlib.redirect_stdout(io.StringIO()) as output:
            yield data, output, stop


def test_uninstall_cli():
    with uninstall_fixture() as (data, _, stop):
        target = data.parent / "profile"
        target.write_bytes(b"[]")
        (data / "settings.json").symlink_to(target)
        (data / "log.txt").touch()
        with mock.patch.object(sys, "argv", ["pals", "uninstall"]), \
                mock.patch.object(pals, "settings", side_effect=AssertionError("uninstall read settings")) as settings:
            pals.main()
        settings.assert_not_called()
        stop.assert_called_once_with()
        assert not data.exists() and target.read_bytes() == b"[]"


UNINSTALL_GUIDANCE = [
    "If you started pixel-agent-pals serve in a terminal, press Ctrl+C in that terminal to stop it.",
    "If you added Pals to Claude Code's statusLine, remove the Pals command or restore your previous command.",
]


def test_uninstall_entries():
    with uninstall_fixture() as (data, output, stop):
        (data / "log.txt").mkdir()
        (data / "log.txt/keep").write_bytes(b"keep")
        (data / "!nøte\nnext").touch()
        (data / "key").symlink_to(data.parent / "missing")
        pals.uninstall()
        stop.assert_called_once_with()
        assert {p.name for p in data.iterdir()} == {"log.txt", "!nøte\nnext"}
        assert (data / "log.txt/keep").read_bytes() == b"keep"
        lines = output.getvalue().splitlines()
        assert lines == ["Removed the installed pixel-agent-pals app.", f"Left in {str(data)!a}",
                         r"  '!n\xf8te\nnext'", "  'log.txt'", *UNINSTALL_GUIDANCE], lines


def test_uninstall_errors():
    with uninstall_fixture() as (data, output, _):
        def denied(path, iterdir=Path.iterdir):
            if path == data:
                raise PermissionError("cannot list data")
            return iterdir(path)

        (data / "keep").touch()
        with mock.patch.object(Path, "iterdir", denied):
            pals.uninstall()
        assert data.is_dir() and not (data / "app").exists()
        lines = output.getvalue().splitlines()
        assert lines == ["Removed the installed pixel-agent-pals app.", f"Could not remove {str(data)!a}.",
                         "Could not list its contents.", *UNINSTALL_GUIDANCE], lines


PACKAGED_WEB = Path(server.__file__).resolve().with_name("web")
TEST_KEY = "test-studio-key"


@contextlib.contextmanager
def running(listener):
    if isinstance(listener, socketserver.ThreadingMixIn):
        listener.daemon_threads = False
    with listener:
        worker = threading.Thread(target=listener.serve_forever, kwargs={"poll_interval": 0.01})
        worker.start()
        try:
            yield listener.server_address[1]
        finally:
            listener.shutdown()
            worker.join()


@contextlib.contextmanager
def bare_command(wifi, root):
    root = Path(root)
    service, settings, key = (root / name for name in ("service", "settings.json", "key"))
    service.touch()
    key.write_text(TEST_KEY)
    output = io.StringIO()
    with contextlib.ExitStack() as stack:
        stack.enter_context(mock.patch.object(pals, "SERVICE", service))
        stack.enter_context(mock.patch.object(pals, "SETTINGS", settings))
        stack.enter_context(mock.patch.object(server, "KEY_FILE", key))
        stack.enter_context(mock.patch.object(server, "WEB", PACKAGED_WEB))
        stack.enter_context(mock.patch.object(sys, "argv", ["pals"]))
        stop = stack.enter_context(mock.patch.object(pals, "stop"))
        install = stack.enter_context(mock.patch.object(pals, "install_service"))
        stack.enter_context(mock.patch.object(pals.time, "sleep"))
        stack.enter_context(mock.patch.object(pals.webbrowser, "open"))
        stack.enter_context(mock.patch.object(agents, "claude", return_value="/x/claude"))
        stack.enter_context(mock.patch.object(agents, "codex_installed", return_value=False))
        stack.enter_context(mock.patch.object(server, "address", return_value="studio.local" if wifi else None))
        stack.enter_context(mock.patch.object(server, "ip_address", return_value="192.0.2.1" if wifi else None))
        stack.enter_context(contextlib.redirect_stdout(output))
        yield settings, output, stop, install


def assert_studio_link(output, wifi, port):
    host = "studio.local" if wifi else "localhost"
    links = [line for line in output.getvalue().splitlines() if line.startswith("The studio:")]
    assert links == [f"The studio: http://{host}:{port}/{TEST_KEY}/"], links


def test_show_names_what_was_found():
    lines = {(True, True): "It shows your Claude Code agents and Codex sessions.", (True, False): "It shows your Claude Code agents.",
             (False, True): "It shows your Codex sessions.",
             (False, False): "Neither Claude Code nor Codex was found on this computer. The studio stays empty until one of them is installed."}
    # the command alone means Claude Code is found, also when its ~/.claude folder does not exist yet (present() is None then)
    for claude, command in ((True, "/x/claude"), (False, None)):
        for codex in (True, False):
            with tempfile.TemporaryDirectory() as tmp, bare_command(False, tmp) as (settings, output, stop, install), \
                    mock.patch.object(agents, "claude", return_value=command), mock.patch.object(agents, "present", return_value=None), \
                    mock.patch.object(agents, "codex_installed", return_value=codex):
                pals.show({"wifi": False, "port": 7257})
                out = output.getvalue()
                assert [l for l in out.splitlines() if l in lines.values()] == [lines[claude, codex]], out
                assert "wasn't found on this computer" not in out
                output.seek(0)
                output.truncate()
                pals.show({"wifi": False, "port": 7257}, demo=True)
                assert not [l for l in output.getvalue().splitlines() if l in lines.values()]


def test_show_with_invalid_codex_home():
    installed = agents.codex_installed
    with tempfile.TemporaryDirectory() as tmp, bare_command(False, tmp) as (_, output, _, _), \
            mock.patch.dict(os.environ, {"HOME": tmp, "CODEX_HOME": "~_pals_no_such_user_6d85/codex"}), \
            mock.patch.object(agents, "claude", return_value=None), mock.patch.object(agents, "codex_installed", installed):
        (Path(tmp) / ".codex").mkdir()
        pals.show({"wifi": False, "port": 7257})
        assert "Neither Claude Code nor Codex was found on this computer." in output.getvalue()


def test_main_recovers_busy_port():
    class OtherService(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(OTHER_ICON)))
            self.end_headers()
            self.wfile.write(OTHER_ICON)

        def log_message(self, *_):
            pass

    class OtherServer(server.Server):
        request_queue_size = 64  # Startup can make 50 probes with the waits mocked out.

    for wifi in (True, False):
        with tempfile.TemporaryDirectory() as tmp, bare_command(wifi, tmp) as (settings, output, stop, install), \
                running(OtherServer(("127.0.0.1", 0), OtherService)) as busy, contextlib.ExitStack() as stack:
            settings.write_text(json.dumps({"wifi": wifi, "port": busy}))

            def install_on_free_port(payload):
                port = pals.settings()["port"]
                assert port != busy
                stack.enter_context(running(server.make_server("127.0.0.1", port)))

            install.side_effect = install_on_free_port
            with mock.patch.object(pals, "service_file", return_value=b"prepared") as render:
                pals.main()

            render.assert_called_once_with()
            install.assert_called_once_with(b"prepared")
            assert output.getvalue().splitlines().count("It shows your Claude Code agents.") == 1
            stop.assert_called_once_with()
            saved = pals.settings()
            assert saved["port"] != busy and saved["wifi"] is wifi, saved
            assert_studio_link(output, wifi, saved["port"])


def test_main_shows_running_studio():
    for wifi in (True, False):
        with tempfile.TemporaryDirectory() as tmp, bare_command(wifi, tmp) as (settings, output, stop, install), \
                running(server.make_server("127.0.0.1", 0)) as port:
            settings.write_text(json.dumps({"wifi": wifi, "port": port}))
            saved = settings.read_bytes()

            agents.claude.return_value = None
            with mock.patch.dict(os.environ, {"CODEX_HOME": str(Path(tmp) / "missing")}):
                pals.main()

            agents.claude.assert_not_called()
            agents.codex_installed.assert_not_called()
            assert "It starts by itself when you log in." in output.getvalue()
            assert "Claude Code" not in output.getvalue() and "Codex" not in output.getvalue()
            stop.assert_not_called()
            install.assert_not_called()
            assert settings.read_bytes() == saved
            assert_studio_link(output, wifi, port)
            assert pals.answers(port)
            assert pals.studio_answers(port)


@contextlib.contextmanager
def icon_peer(respond, port=0):
    requests = []

    class Peer(socketserver.StreamRequestHandler):
        timeout = 2

        def handle(self):
            request = b""
            try:
                while (line := self.rfile.readline()) not in (b"\r\n", b""):
                    request += line
            except socket.timeout:
                return
            if line == b"\r\n":
                requests.append(request + line)
                respond(self.connection)

    with mock.patch.object(server, "WEB", PACKAGED_WEB), \
            running(socketserver.TCPServer(("127.0.0.1", port), Peer)) as bound:
        yield bound, requests


ICON = (PACKAGED_WEB / "icon.png").read_bytes()
OTHER_ICON = ICON[:-1] + bytes([ICON[-1] ^ 1])
ICON_STATUS = b"HTTP/1.0 200 OK\r\n"
ICON_LENGTH = f"Content-Length: {len(ICON)}\r\n".encode()
ICON_HEADERS = ICON_STATUS + ICON_LENGTH + b"\r\n"
ICON_GET = b"GET /icon.png HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n"


def test_start_readiness():
    import qr

    for ready in (False, True):
        with tempfile.TemporaryDirectory() as tmp, bare_command(True, tmp) as (settings, output, stop, install), \
                socket.socket() as reserve, contextlib.ExitStack() as stack:
            reserve.bind(("127.0.0.1", 0))
            port = reserve.getsockname()[1]
            reserve.close()
            pals.SERVICE.unlink()
            settings.write_text(json.dumps({"wifi": True, "port": port}))
            stack.enter_context(mock.patch.object(pals, "service_file", return_value=b"prepared"))
            stack.enter_context(mock.patch.dict(os.environ, {"DISPLAY": ":0", "SSH_CONNECTION": ""}))
            stack.enter_context(mock.patch.object(output, "isatty", return_value=True))
            show = stack.enter_context(mock.patch.object(pals, "show", wraps=pals.show))
            terminal = stack.enter_context(mock.patch.object(qr, "terminal", return_value="fixture QR"))
            stderr = stack.enter_context(contextlib.redirect_stderr(io.StringIO()))

            def activate(delay):
                assert delay == 0.2
                show.assert_not_called()
                stack.enter_context(running(server.make_server("127.0.0.1", pals.settings()["port"])))

            def install_on_chosen(_payload):
                nonlocal requests
                if ready:
                    pals.time.sleep.side_effect = activate
                else:
                    chosen = pals.settings()["port"]
                    _, requests = stack.enter_context(icon_peer(lambda peer: peer.sendall(ICON_HEADERS + OTHER_ICON), chosen))
                    assert pals.answers(chosen)
                return subprocess.CompletedProcess([], 0, stderr="")

            requests = []
            install.side_effect = install_on_chosen
            if ready:
                pals.main()
                pals.time.sleep.assert_called_once_with(0.2)
                show.assert_called_once_with(pals.settings())
                assert_studio_link(output, True, pals.settings()["port"])
                stop.assert_called_once_with()
            else:
                try:
                    pals.main()
                except SystemExit as error:
                    assert error.code == "The studio didn't start. \nTo see why, run: pixel-agent-pals serve"
                else:
                    raise AssertionError("startup accepted a nonstudio responder")
                assert requests == [ICON_GET] * 50
                assert all(TEST_KEY.encode() not in request for request in requests)
                assert not output.getvalue() and not stderr.getvalue()
                show.assert_not_called()
                terminal.assert_not_called()
                pals.webbrowser.open.assert_not_called()
                assert stop.call_args_list == [mock.call(), mock.call()]
            install.assert_called_once_with(b"prepared")


def test_studio_answers_shared_icon():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "icon.png").write_bytes(b"png")
        with mock.patch.object(server, "WEB", root), mock.patch.object(server, "KEY_FILE", root / "key"), \
                running(server.make_server("127.0.0.1", 0)) as port:
            def get(path):
                with contextlib.closing(HTTPConnection("127.0.0.1", port, timeout=1)) as client:
                    client.request("GET", path)
                    response = client.getresponse()
                    return response.status, response.read()

            assert get("/icon.png") == (200, b"png")
            assert pals.studio_answers(port)
            alternate = root / "alternate.png"
            alternate.write_bytes(b"other png")
            with mock.patch.object(server, "ICON_ROUTE", "/alternate.png"):
                assert get("/icon.png")[0] == 404
                assert get("/alternate.png") == (200, b"other png")
                assert pals.studio_answers(port)
                alternate.unlink()
                assert get("/alternate.png")[0] == 404
                with mock.patch.object(socket.socket, "connect") as connect:
                    assert not pals.studio_answers(port)
                connect.assert_not_called()


def test_studio_answers_layouts():
    def padded_header(size):
        prefix = ICON_HEADERS[:-2] + b"X: "
        return prefix + b"a" * (size - len(prefix) - 4) + b"\r\n\r\n"

    full_reply = ICON_HEADERS + ICON
    almost_full = [full_reply[:-1], ICON[-1:]]
    cases = (
        ("whole", [full_reply], None, True),
        ("split", [ICON_HEADERS[:-1], ICON_HEADERS[-1:] + ICON[:1], ICON[1:]], None, True),
        ("inline surplus", [full_reply + b"x"], None, False),
        ("later surplus", [ICON_HEADERS, ICON, b"x"], None, False),
        ("header at limit", [padded_header(65536) + ICON], None, True),
        ("header past limit", [padded_header(65537) + ICON], None, False),
        ("EOF before deadline", almost_full, 0.95, True),
        ("EOF at deadline", almost_full, 1.00, False),
        ("reset after icon", almost_full, ConnectionResetError, False),
    )
    for name, chunks, final, expected in cases:
        pending = list(chunks)
        reads, eof_timeouts = [], []
        clock = mock.Mock()
        clock.monotonic.return_value = 0
        peer = mock.MagicMock()
        peer.__enter__.return_value = peer

        def recv(size):
            if pending:
                chunk = pending[0][:size]
                pending[0] = pending[0][size:]
                if not pending[0]:
                    pending.pop(0)
                reads.append(chunk)
                if final is not None and not pending:
                    clock.monotonic.return_value = 0.65
                return chunk
            if final is not None:
                assert b"".join(reads) == full_reply
                assert size == 1
                eof_timeouts.append(peer.settimeout.call_args)
                if final is ConnectionResetError:
                    clock.monotonic.return_value = 0.95
                    raise ConnectionResetError
                clock.monotonic.return_value = final
            return b""

        peer.recv.side_effect = recv
        with mock.patch.object(server, "WEB", PACKAGED_WEB), mock.patch.object(pals, "time", clock), \
                mock.patch.object(socket, "socket", return_value=peer):
            assert pals.studio_answers(7257) is expected, name

        if name == "inline surplus":
            assert reads == [full_reply + b"x"], reads
        if name == "later surplus":
            assert peer.recv.call_args == mock.call(1)
            assert reads[-1] == b"x"
        if final is not None:
            assert eof_timeouts == [mock.call(0.35)], (name, eof_timeouts)


def test_studio_answers_sends_only_a_keyless_loopback_get():
    proxies = dict.fromkeys(("http_proxy", "HTTP_PROXY", "ALL_PROXY", "all_proxy"), "http://127.0.0.1:1")
    for version in (b"HTTP/1.0", b"HTTP/1.1"):
        closed = []

        def respond(peer):
            peer.sendall(version + b" 200 OK\r\n" + ICON_LENGTH + b"\r\n" + ICON)
            peer.shutdown(socket.SHUT_WR)
            closed.append(peer.recv(1) == b"")

        with mock.patch.dict(os.environ, proxies), icon_peer(respond) as (port, requests):
            assert pals.studio_answers(port)
        assert requests == [ICON_GET], requests
        assert closed == [True], closed


def test_icon_headers():
    status = b"HTTP/1.0 200 OK\r\n"
    length = b"Content-Length: 3"
    accepted = (
        status + length,
        b"HTTP/1.1 200 \r\ncOnTeNt-LeNgTh:\t 003 \t",
        b"HTTP/1.1 200 \tOK\x80\xff\r\n!#$%&'*+.^_\x60|~-: \t~\x80\xff\r\n" + length,
    )
    bad_statuses = (
        b"HTTP/1.0 +200 OK", b"HTTP/1.0 0200 OK", b"HTTP/1.xyz 200 OK",
        b"HTTP/1.0 302 Found", b"HTTP/2.0 200 OK", b"HTTP/1.0 200",
        b"HTTP/1.0 200 OK\n", b"HTTP/1.0 200 \x00", b"HTTP/1.0 200 \x7f",
    )
    bad_fields = (
        b": value", b"Bad/Name: value", b"Field : value", b" value", b"Field",
        b"Field: bad\nvalue", b"Field: \x1f", b"Field: \x7f", b"tRaNsFeR-eNcOdInG:",
        length, b"Content-Length: 4",
    )
    bad_lengths = (b"", b"+3", b"-3", b"3,3", b"0 3", b"x", b"\xb3", b"0", b"4", b"9" * 5000)

    rejected = (
        b"", status + b"Field: value",
        *(line + b"\r\n" + length for line in bad_statuses),
        *(status + length + b"\r\n" + field for field in bad_fields),
        *(status + b"Content-Length: " + value for value in bad_lengths),
    )
    for expected, cases in ((True, accepted), (False, rejected)):
        for headers in cases:
            assert pals._icon_headers(headers, 3) is expected, headers


def test_studio_answers_rejects_bad_replies():
    for reply in (
        b"HTTP/1.0 302 Found\r\nLocation: /icon.png\r\n" + ICON_LENGTH + b"\r\n" + ICON,
        ICON_STATUS + b"Content-Length: 1\r\n\r\n" + ICON,
        ICON_HEADERS + ICON + b"extra",
        ICON_HEADERS,
        ICON_HEADERS + ICON[:-1],
        b"",
        b"nonsense\r\n",
        ICON_STATUS + ICON_LENGTH + b"Malformed header\r\n\r\n" + ICON,
        ICON_STATUS + ICON_LENGTH + b"Content-Length: 1\r\n\r\n" + ICON,
        ICON_STATUS + b"Content-Length: +" + str(len(ICON)).encode() + b"\r\n\r\n" + ICON,
        ICON_STATUS + ICON_LENGTH + b"Transfer-Encoding: bogus\r\n\r\n" + ICON,
    ):
        with icon_peer(lambda peer: peer.sendall(reply)) as (port, requests):
            assert not pals.studio_answers(port), reply[:100]
        assert len(requests) == 1, requests


def test_studio_answers_rejects_delayed_extra_byte():
    def respond(peer):
        peer.sendall(ICON_HEADERS + ICON)
        time.sleep(0.05)
        peer.sendall(b"x")

    with icon_peer(respond) as (port, _):
        assert not pals.studio_answers(port)


def test_studio_answers_rejects_a_reset():
    def reset(peer):
        peer.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))

    with icon_peer(reset) as (port, _):
        assert not pals.studio_answers(port)


def test_studio_answers_late_eof():
    expected = ICON_HEADERS + ICON
    received = bytearray()
    eof_attempts = []
    recv = socket.socket.recv

    def respond(peer):
        peer.sendall(ICON_HEADERS)
        time.sleep(0.65)
        peer.sendall(ICON)
        time.sleep(0.80)

    def track_recv(peer, size):
        if peer.getpeername()[1] != port:
            return recv(peer, size)
        if received == expected:
            eof_attempts.append((size, time.monotonic() - started))
        chunk = recv(peer, size)
        received.extend(chunk)
        return chunk

    with icon_peer(respond) as (port, _), mock.patch.object(socket.socket, "recv", track_recv):
        started = time.monotonic()
        result = pals.studio_answers(port)
        elapsed = time.monotonic() - started

    assert received == expected, len(received)
    assert len(eof_attempts) == 1, eof_attempts
    size, entered = eof_attempts[0]
    assert size == 1 and entered < 1.0, eof_attempts
    assert result is False
    assert 0.9 <= elapsed < 1.2, elapsed


def peer_closed(peer) -> bool:
    try:
        return peer.recv(1) == b""
    except ConnectionResetError:
        return True


def test_deadline_peer_closed():
    peer = mock.Mock()
    peer.recv.side_effect = ConnectionResetError
    assert peer_closed(peer) is True
    peer.recv.assert_called_once_with(1)
    peer.recv.side_effect = None
    peer.recv.return_value = b""
    assert peer_closed(peer) is True
    peer.recv.return_value = b"x"
    assert peer_closed(peer) is False
    peer.recv.side_effect = socket.timeout
    try:
        peer_closed(peer)
    except socket.timeout:
        pass
    else:
        raise AssertionError("a timeout must propagate")


def test_studio_answers_deadline():
    for chunks in (
        [ICON_HEADERS + ICON],
        [ICON_HEADERS, ICON],
        [ICON_STATUS] + [b"X-Test: value\r\n"] * 8 + [ICON_LENGTH + b"\r\n" + ICON],
        [ICON_HEADERS] + [ICON[i:i + 384] for i in range(0, len(ICON), 384)],
    ):
        closed = []
        interval = 2 if len(chunks) <= 2 else 0.3

        def trickle(peer):
            for chunk in chunks:
                peer.sendall(chunk)
                readable, _, _ = select.select([peer], [], [], interval)
                if readable:
                    closed.append(peer_closed(peer))
                    return

        with icon_peer(trickle) as (port, _):
            started = time.monotonic()
            assert not pals.studio_answers(port)
            elapsed = time.monotonic() - started
            assert elapsed < 1.2, elapsed
        assert closed == [True], closed


def test_studio_answers_deadline_includes_connect():
    connect = socket.socket.connect
    clock = mock.Mock()
    clock.monotonic.return_value = 100

    def slow_connect(peer, address):
        connect(peer, address)
        clock.monotonic.return_value = 101

    with icon_peer(lambda peer: peer.sendall(ICON_HEADERS + ICON)) as (port, requests), \
            mock.patch.object(pals, "time", clock), mock.patch.object(socket.socket, "connect", slow_connect):
        assert not pals.studio_answers(port)
    assert requests == [], requests


def test_main_start_options():
    with tempfile.TemporaryDirectory() as tmp:
        service = Path(tmp) / "service"
        with mock.patch.object(pals, "SERVICE", service), \
                mock.patch.object(pals, "SETTINGS", Path(tmp) / "settings.json"), \
                mock.patch.object(pals, "start") as start, mock.patch.object(pals, "show") as show:
            with mock.patch.object(pals, "studio_answers", return_value=False) as probe:
                for args, expected in (
                    ([], (None, None)), (["start"], (None, None)), (["--local"], (False, None)),
                    (["--wifi"], (True, None)), (["--port", "9000"], (None, 9000)),
                ):
                    with mock.patch.object(sys, "argv", ["pals", *args]):
                        pals.main()
                    start.assert_called_once_with(*expected)
                    start.reset_mock()
                    probe.assert_not_called()
                    service.touch()
            with mock.patch.object(server, "WEB", PACKAGED_WEB), mock.patch.object(sys, "argv", ["pals"]), \
                    mock.patch.object(socket.socket, "connect", side_effect=ConnectionRefusedError) as connect:
                pals.main()
            connect.assert_called_once_with(("127.0.0.1", pals.settings()["port"]))
            start.assert_called_once_with(None, None)
            show.assert_not_called()


def test_serve_taken_port():
    with socket.socket() as listener, tempfile.TemporaryDirectory() as tmp:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        settings = Path(tmp) / "settings.json"
        settings.write_text(json.dumps({"wifi": False, "port": port}))
        saved = settings.read_bytes()
        locked = Path(tmp) / "locked"  # an unreadable projects folder must not add a second line
        (locked / "projects").mkdir(parents=True)
        (locked / "projects").chmod(0)
        try:
            for config in (Path(tmp) / "missing", locked):
                env = {**os.environ, "PIXEL_AGENT_PALS_HOME": tmp, "CLAUDE_CONFIG_DIR": str(config)}
                r = subprocess.run([sys.executable, pals.__file__, "serve"], capture_output=True, text=True, env=env, timeout=10)
                assert r.returncode == 0, r
                assert r.stdout == "", r.stdout
                assert r.stderr == f"Port {port} is already in use. Run pixel-agent-pals start\n", r.stderr
        finally:
            (locked / "projects").chmod(0o700)
        assert settings.read_bytes() == saved


def test_serve_wifi_loopback_busy():
    code = """
import pals, server
from unittest import mock

with mock.patch.object(server, "serve") as run:
    pals.main()
    run.assert_not_called()
"""
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        check_serve_wifi_busy(listener.getsockname()[1], code)


def test_serve_wifi_bind_conflict():
    port = 7433
    code = f"""
import errno, pals, server
from unittest import mock

with mock.patch.object(pals, "answers", return_value=False), \
     mock.patch.object(server, "serve", side_effect=OSError(errno.EADDRINUSE, "taken")) as run:
    pals.main()
    run.assert_called_once_with("0.0.0.0", {port})
"""
    check_serve_wifi_busy(port, code)


def check_serve_wifi_busy(port, code):
    with tempfile.TemporaryDirectory() as tmp:
        settings = Path(tmp) / "settings.json"
        settings.write_text(json.dumps({"wifi": True, "port": port}))
        saved = settings.read_bytes()
        env = {**os.environ, "PIXEL_AGENT_PALS_HOME": tmp, "CLAUDE_CONFIG_DIR": str(Path(tmp) / "missing")}
        r = subprocess.run([sys.executable, "-B", "-c", code, "serve"], capture_output=True, text=True, env=env,
                           cwd=Path(pals.__file__).parent, timeout=10)
        assert r.returncode == 0, r
        assert r.stdout == "", r.stdout
        assert r.stderr == f"Port {port} is already in use. Run pixel-agent-pals start\n", r.stderr
        assert settings.read_bytes() == saved


def test_serve_released_port():
    with mock.patch.object(server, "key", return_value="test-key"), server.make_server("127.0.0.1", 0) as listener:
        port = listener.server_port
        assert pals.answers(port)

    for wifi, host in ((True, "0.0.0.0"), (False, "127.0.0.1")):
        stderr = io.StringIO()
        with mock.patch.object(sys, "argv", ["pals", "serve"]), \
             mock.patch.object(pals, "settings", return_value={"wifi": wifi, "port": port}), \
             mock.patch.object(server, "serve") as run, contextlib.redirect_stderr(stderr):
            pals.main()
        assert stderr.getvalue() == "", stderr.getvalue()
        run.assert_called_once_with(host, port)


def test_serve_failed_bind_skips_poller():
    started = []
    with mock.patch.object(server, "make_server", side_effect=OSError(errno.EADDRINUSE, "taken")), \
         mock.patch.object(server.threading, "Thread", lambda *a, **k: started.append(k) or mock.Mock()):
        try:
            server.serve("127.0.0.1", 1)
            assert False, "it must raise"
        except OSError:
            pass
    assert started == [], "the poller must not start before the port is bound"


def test_serve_other_error():
    code = """
import errno, pals, socket
from unittest import mock

with mock.patch.object(pals, "answers", return_value=False), \
     mock.patch.object(socket.socket, "bind", side_effect=OSError(errno.EACCES, "bind denied")):
    pals.main()
"""
    with tempfile.TemporaryDirectory() as tmp:
        env = {**os.environ, "PIXEL_AGENT_PALS_HOME": tmp, "CLAUDE_CONFIG_DIR": str(Path(tmp) / "missing")}
        r = subprocess.run([sys.executable, "-c", code, "serve"], capture_output=True, text=True, env=env,
                           cwd=Path(pals.__file__).parent, timeout=10)
        assert r.returncode != 0, r
        assert "PermissionError" in r.stderr and "bind denied" in r.stderr, r.stderr
        assert "Run pixel-agent-pals start" not in r.stdout + r.stderr, r


def test_invalid_linux_login_value_keeps_service():
    with tempfile.TemporaryDirectory() as tmp, bare_command(False, tmp) as (settings, output, stop, install), \
            mock.patch.dict(os.environ, {"HOME": tmp}, clear=True), mock.patch.object(pals, "MAC", False), \
            mock.patch.object(pals, "answers", return_value=True), mock.patch.object(pals, "free_port", return_value=9000), \
            mock.patch.object(server, "key") as key:
        (Path(tmp) / ".codex").mkdir()
        (Path(tmp) / ".codex/session_index.jsonl").write_text("{}\n")
        pals.SERVICE.write_bytes(b"saved service")
        settings.write_bytes(b'{"port": 7257}')
        garden = Path(tmp) / "quiet\ngarden"
        garden.mkdir()
        cwd = Path.cwd()
        try:
            os.chdir(garden)
            for name, value in (("CODEX_HOME", str(garden)), ("CODEX_HOME", "flowers"), ("CODEX_HOME", "/quiet\rgarden"),
                                ("CLAUDE_CONFIG_DIR", "/quiet\tgarden"), ("PATH", "/quiet\x7fgarden"),
                                ("PIXEL_AGENT_PALS_HOME", os.fsdecode(b"/quiet\xffgarden"))):
                with mock.patch.dict(os.environ, {name: value}):
                    try:
                        pals.start()
                        assert False, f"accepted invalid {name}"
                    except SystemExit as error:
                        assert error.code == f"Cannot start the studio. Use a value for {name} without control characters or invalid UTF-8 on Linux."
                stop.assert_not_called()
                install.assert_not_called()
                key.assert_not_called()
                assert settings.read_bytes() == b'{"port": 7257}'
                assert pals.SERVICE.read_bytes() == b"saved service"
                assert not output.getvalue()
        finally:
            os.chdir(cwd)


def test_service_file():
    kept = pals.MAC
    try:
        pals.MAC = True
        plist = plistlib.loads(pals.service_file())
        assert plist["ProgramArguments"][-1] == "serve" and plist["EnvironmentVariables"]["PATH"] == os.environ["PATH"]
        assert plist["RunAtLoad"] is True
        with mock.patch.dict(os.environ, {"CODEX_HOME": "/quiet\ngarden"}):
            assert plistlib.loads(pals.service_file())["EnvironmentVariables"]["CODEX_HOME"] == "/quiet\ngarden"
        with mock.patch.dict(os.environ, {"CODEX_HOME": "/x/codex home"}):
            assert plistlib.loads(pals.service_file())["EnvironmentVariables"]["CODEX_HOME"] == "/x/codex home"
            pals.MAC = False
            assert 'Environment="CODEX_HOME=/x/codex home"' in pals.service_file().decode()
            pals.MAC = True
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"HOME": tmp}):
            home = Path(tmp)
            (home / "custom").mkdir()
            (home / "codex alias").symlink_to(home / "custom")
            missing = "~_pals_no_such_user_6d85/codex"
            cwd = Path.cwd()
            try:
                os.chdir(home)
                for configured, expected in (("codex alias", str(Path.cwd() / "codex alias")),
                                             ("~/codex alias", str(home / "codex alias")), (missing, missing)):
                    os.environ["CODEX_HOME"] = configured
                    pals.MAC = True
                    assert plistlib.loads(pals.service_file())["EnvironmentVariables"]["CODEX_HOME"] == expected, configured
                    pals.MAC = False
                    assert f'Environment="CODEX_HOME={expected}"' in pals.service_file().decode(), configured
                os.environ.pop("CODEX_HOME", None)
                assert 'Environment="CODEX_HOME=' not in pals.service_file().decode()
                pals.MAC = True
                assert "CODEX_HOME" not in plistlib.loads(pals.service_file())["EnvironmentVariables"]
            finally:
                os.chdir(cwd)
        keepalive = plist["KeepAlive"]
        assert isinstance(keepalive, dict) and list(keepalive) == ["SuccessfulExit"], keepalive
        assert keepalive["SuccessfulExit"] is False, keepalive
        pals.MAC = False
        with mock.patch.dict(os.environ, {"CODEX_HOME": '/jardim café 50% "rosas" $a\\b'}):
            assert r'Environment="CODEX_HOME=/jardim café 50%% \"rosas\" $a\\b"' in pals.service_file().decode()
        unit = pals.service_file().decode()
        assert 'serve"\n' in unit and 'Environment="PATH=' in unit and "WantedBy=default.target" in unit
        assert [line for line in unit.splitlines() if line.startswith("Restart=")] == ["Restart=on-failure"], unit
        assert [line for line in unit.splitlines() if line.startswith("RestartSec=")] == ["RestartSec=5"], unit
    finally:
        pals.MAC = kept
