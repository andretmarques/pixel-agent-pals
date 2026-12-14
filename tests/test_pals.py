"""Checks for the command, the status line and the login service. Run with the others: python3 tests/test_agents.py"""
import contextlib, errno, io, json, os, plistlib, select, socket, socketserver, struct, subprocess, sys, tempfile, threading, time
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from textwrap import indent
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


def run_statusline(home, stdin, *args):
    """The real command, in its own process, with its files in a temporary folder."""
    env = {**os.environ, "PIXEL_AGENT_PALS_HOME": str(home)}
    return subprocess.run([sys.executable, str(Path(pals.__file__)), "statusline", *args], input=stdin, capture_output=True, env=env, timeout=60)


def limits(five, week=140):
    return json.dumps({"rate_limits": {"five_hour": {"used_percentage": five, "resets_at": 500}, "seven_day": {"used_percentage": week, "resets_at": 50}}}).encode()


def test_statusline_loads_neither_the_server_nor_the_qr_code():
    with tempfile.TemporaryDirectory() as tmp:
        code = "import sys, pals; sys.argv = ['pals', 'statusline']; pals.main(); print(sorted({'server', 'qr'} & set(sys.modules)))"
        env = {**os.environ, "PIXEL_AGENT_PALS_HOME": tmp}
        r = subprocess.run([sys.executable, "-c", code], input=b"{}", capture_output=True, env=env, cwd=Path(pals.__file__).parent, timeout=60)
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


def run_demo_child(root, code, *options):
    env = {**os.environ, "HOME": str(root), "PIXEL_AGENT_PALS_HOME": str(root),
           "CLAUDE_CONFIG_DIR": str(Path(root) / "claude"), "CODEX_HOME": str(Path(root) / "codex")}
    return subprocess.run([sys.executable, "-B", "-c", "import os, socket, sys, pals, server\n"
                           "from unittest import mock\nfrom contextlib import ExitStack\n" + code,
                           "demo", *options], cwd=Path(pals.__file__).parent, env=env,
                          capture_output=True, text=True, timeout=10)


def test_startup_bind():
    cases = [("0.0.0.0", False, True, True), ("127.0.0.1", True, True, True)]
    if sys.platform.startswith("linux"):
        cases.extend([("127.0.0.2", True, False, False), ("127.0.0.2", True, True, True)])
    for host, listening, wifi, conflict in cases:
        with socket.socket() as other, tempfile.TemporaryDirectory() as tmp, \
                bare_command(wifi, tmp) as (settings, _, stop, install):
            try:
                other.bind((host, 0))
            except OSError as error:
                if host == "127.0.0.2" and error.errno == errno.EADDRNOTAVAIL:
                    print("Skipped Linux alternate loopback fixture: EADDRNOTAVAIL", file=sys.stderr)
                    continue
                raise
            if listening:
                other.listen()
            busy = other.getsockname()[1]
            address = "0.0.0.0" if wifi else "127.0.0.1"
            if not listening:
                assert not pals.answers(busy)
            if host != "127.0.0.1":
                try:
                    with server.Server((address, busy), None):
                        assert not conflict
                except OSError as error:
                    assert conflict and error.errno == errno.EADDRINUSE, error
            pals.SERVICE.unlink()

            def bind_installed(_payload):
                chosen = pals.settings()
                assert chosen["wifi"] is wifi
                assert (chosen["port"] != busy) is conflict, chosen
                installed.enter_context(running(server.make_server(address, chosen["port"])))

            install.side_effect = bind_installed
            for override in (False, True):
                saved = {"wifi": not wifi if override else wifi, "port": busy - 1 if override else busy}
                settings.write_text(json.dumps(saved))
                options = ("--wifi" if wifi else "--local", "--port", str(busy)) if override else ()
                child = run_demo_child(tmp, """
def selected(host, port):
    print(host, port, flush=True)
    os._exit(0)

with mock.patch.object(server, "make_server", selected):
    pals.main()
""", *options)
                assert (child.returncode, child.stderr) == (0, ""), child
                demo_host, demo_port = child.stdout.split()
                assert demo_host == address and (int(demo_port) != busy) is conflict, child
                with contextlib.ExitStack() as installed, mock.patch.object(pals, "service_file", return_value=b"fixture"):
                    pals.start(wifi if override else None, busy if override else None)
                assert settings.exists()
            assert stop.call_count == install.call_count == 2


def test_port_order():
    class Probe(server.Server):
        def server_bind(self):
            probes.append(self)
            super().server_bind()

        def server_activate(self):
            options.append(self.socket.getsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR))
            super().server_activate()

    bind = socket.socket.bind
    requested = []

    def bind_or_collide(peer, address):
        host, port = address
        requested.append(port)
        if port in occupied:
            raise OSError(errno.EADDRINUSE, "fixture collision")
        return bind(peer, (host, 0))

    for occupied in ({65534, 65535}, {65533, 65534, 65535}):
        probes, options = [], []
        requested.clear()
        with mock.patch.object(pals, "PORTS", range(65533, 65536)), \
                mock.patch.object(server, "Server", Probe), mock.patch.object(socket.socket, "bind", bind_or_collide), \
                mock.patch.object(server, "key") as key, mock.patch.object(pals, "answers", side_effect=AssertionError("connect probe")):
            try:
                selected = pals.free_port(65534, False)
            except SystemExit as error:
                assert len(occupied) == 3 and error.code == "No studio port is available. Free a port and try again."
            else:
                assert len(occupied) == 2 and selected == 65533
            assert requested == [65534, 65535, 65533]
            assert all(probe.socket.fileno() == -1 for probe in probes)
            key.assert_not_called()
        if len(occupied) == 2:
            with server.Server(probes[-1].server_address, None) as rebound:
                assert options == [rebound.socket.getsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR)]

    occupied = {65535}
    requested.clear()
    with mock.patch.object(socket.socket, "bind", bind_or_collide):
        assert pals.free_port(65535, False) == 1024
    assert requested == [65535, 1024]


def state_status(port):
    with contextlib.closing(HTTPConnection("127.0.0.1", port, timeout=1)) as peer:
        peer.request("GET", f"/{TEST_KEY}/state.json")
        response = peer.getresponse()
        response.read()
        return response.status


def test_selection_failure():
    host = "127.0.0.1"
    denied = PermissionError(errno.EACCES, "fixture denied")
    for command in ("start", "demo"):
        for retained in (False, True):
            for failure in ("first", "late", "exhausted"):
                for prefer_saved in ((False, True) if retained and failure != "first" else (False,)):
                    with tempfile.TemporaryDirectory() as tmp, bare_command(False, tmp) as (settings, output, stop, install), \
                            contextlib.ExitStack() as live, contextlib.ExitStack() as patches:
                        studio = server.make_server(host, 0)
                        saved = live.enter_context(running(studio))
                        offset = 3 if failure == "late" else 1
                        preferred = saved if prefer_saved else saved - offset
                        ports = range(saved - offset, saved + (3 if prefer_saved and failure == "late" else 1))
                        # The selector sees consecutive numbers while the fixture owns the actual sockets.
                        occupied = {saved: saved}
                        if failure == "exhausted" or (failure == "late" and not prefer_saved):
                            owner = live.enter_context(server.Server((host, 0), None))
                            occupied[ports.start] = owner.server_port
                        if retained:
                            pals.SERVICE.write_bytes(b"fixture service")
                            settings.write_text(json.dumps({"wifi": False, "port": saved}))
                            assert state_status(saved) == 200
                        else:
                            pals.SERVICE.unlink()
                            server.KEY_FILE.unlink()
                        files = [pals.SERVICE, settings, server.KEY_FILE]
                        before = [path.read_bytes() if path.exists() else None for path in files]

                        def stop_existing():
                            live.close()
                            pals.SERVICE.unlink(missing_ok=True)

                        stop.side_effect = stop_existing
                        actual = server.Server
                        attempts, collisions = [], []

                        def open_probe(address, handler):
                            bind_host, port = address
                            attempts.append(port)
                            if failure == "first" or (failure == "late" and port == preferred + 1):
                                raise denied
                            try:
                                return actual((bind_host, occupied.get(port, 0)), handler)
                            except OSError as error:
                                collisions.append(error.errno)
                                raise

                        if failure == "late":
                            with open_probe((host, preferred + 2), None):
                                pass
                            attempts.clear()

                        for obj, name, value in ((pals, "PORTS", ports), (pals, "service_file", lambda: b"prepared"),
                                                 (server, "Server", open_probe)):
                            patches.enter_context(mock.patch.object(obj, name, value))
                        patches.enter_context(mock.patch.object(sys, "argv", ["pals", command, "--local", "--port", str(preferred)]))
                        key = patches.enter_context(mock.patch.object(server, "key", return_value=TEST_KEY))
                        show = patches.enter_context(mock.patch.object(pals, "show"))
                        write = patches.enter_context(mock.patch.object(Path, "write_text"))
                        try:
                            pals.main()
                        except (SystemExit, PermissionError) as error:
                            if failure == "exhausted":
                                assert error.code == "No studio port is available. Free a port and try again."
                            else:
                                assert error is denied, error
                        else:
                            raise AssertionError("selection succeeded")
                        stop.assert_not_called()
                        install.assert_not_called()
                        key.assert_not_called()
                        show.assert_not_called()
                        write.assert_not_called()
                        assert not output.getvalue()
                        assert [path.read_bytes() if path.exists() else None for path in files] == before
                        if retained:
                            assert studio.socket.fileno() != -1 and state_status(saved) == 200
                        expected = {"first": [preferred], "late": [preferred, preferred + 1],
                                    "exhausted": [preferred, saved if preferred != saved else saved - 1]}
                        assert attempts == expected[failure], attempts
                        assert collisions == [errno.EADDRINUSE] * {"first": 0, "late": 1, "exhausted": 2}[failure]


def test_restart_port():
    for wifi in (False, True):
        for mode in ("reclaim", "explicit", "busy", "denied"):
            host = "0.0.0.0" if wifi else "127.0.0.1"
            with tempfile.TemporaryDirectory() as tmp, bare_command(wifi, tmp) as (settings, output, stop, install), \
                    contextlib.ExitStack() as old, contextlib.ExitStack() as new:
                if mode == "busy":
                    # Keep the bind blocked without accepting the release check's connection.
                    owner = old.enter_context(socket.socket())
                    owner.bind((host, 0))
                    saved = owner.getsockname()[1]
                else:
                    saved = old.enter_context(running(server.make_server(host, 0)))
                settings.write_text(json.dumps({"wifi": wifi, "port": saved}))
                fallback = saved + 1 if saved < pals.PORTS[-1] else pals.PORTS[0]
                explicit = fallback + 1 if fallback < pals.PORTS[-1] else pals.PORTS[0]
                preferred = explicit if mode == "explicit" else saved
                expected = fallback if mode in ("busy", "denied") else preferred
                installed_port = None
                denied = PermissionError(errno.EACCES, "fixture recheck denied")
                real_bind, studio_answers = socket.socket.bind, pals.studio_answers

                def recheck(peer, address):
                    bind_host, port = address
                    if port == saved and stop.called and mode == "denied":
                        raise denied
                    return real_bind(peer, (bind_host, 0 if port in (fallback, explicit) else port))

                def studio_on_fixture(port):
                    assert port == expected and installed_port is not None
                    return studio_answers(installed_port)

                def stop_existing():
                    if mode != "busy":
                        old.close()
                    pals.SERVICE.unlink()

                def install_on_chosen(_payload):
                    nonlocal installed_port
                    port = pals.settings()["port"]
                    assert port == expected, (wifi, mode, port, expected)
                    installed_port = new.enter_context(running(server.make_server(host, saved if mode == "reclaim" else 0)))

                stop.side_effect, install.side_effect = stop_existing, install_on_chosen
                stderr = io.StringIO()
                before = settings.read_bytes()
                original_check = pals.check_port
                phases = []

                def check_choice(port, wifi):
                    phases.append(stop.called)
                    assert not key.called and not install.called and settings.read_bytes() == before
                    original_check(port, wifi)

                with contextlib.redirect_stderr(stderr), mock.patch.object(socket.socket, "bind", recheck), \
                        mock.patch.object(pals, "studio_answers", studio_on_fixture), \
                        mock.patch.object(server, "key", wraps=server.key) as key, \
                        mock.patch.object(pals, "check_port", side_effect=check_choice) as check, \
                        mock.patch.object(pals, "service_file", return_value=b"prepared"):
                    pals.start(port=preferred if mode == "explicit" else None)
                order = {"explicit": [explicit, explicit], "reclaim": [saved, fallback, saved],
                         "busy": [saved, fallback, saved, fallback], "denied": [saved, fallback, saved, fallback]}[mode]
                assert check.call_args_list == [mock.call(port, wifi) for port in order], check.call_args_list
                assert phases == ([False, True] if mode == "explicit" else [False, False] + [True] * (len(order) - 2))
                stop.assert_called_once_with()
                install.assert_called_once_with(b"prepared")
                assert pals.settings() == {"wifi": wifi, "port": expected}
                assert_studio_link(output, wifi, expected)
                if mode == "reclaim":
                    assert installed_port == saved
                assert state_status(installed_port) == 200
                assert stderr.getvalue() == (f"Could not reuse port {saved}: {denied}\n" if mode == "denied" else "")


def test_final_port_failure():
    host = "127.0.0.1"
    preferred, fallback = 6000, 6001
    denied = PermissionError(errno.EACCES, "fixture final denial")
    reclaim_denied = PermissionError(errno.EACCES, "fixture reclaim denial")
    bind = socket.socket.bind
    for mode in ("collision", "denied", "after reclaim"):
        with tempfile.TemporaryDirectory() as tmp, bare_command(False, tmp) as (settings, output, stop, install), \
                socket.socket() as saved, socket.socket() as taken, contextlib.ExitStack() as stack:
            saved.bind((host, 0))
            settings.write_text(json.dumps({"wifi": False, "port": preferred}))
            before = settings.read_bytes(), server.KEY_FILE.read_bytes()
            candidate = preferred if mode == "denied" else fallback
            physical_fallback = 0
            failures, attempts = [], []

            def recheck(peer, address):
                nonlocal physical_fallback
                address_host, port = address
                attempts.append(port)
                try:
                    if port == preferred and mode != "denied":
                        if stop.called and mode == "after reclaim":
                            raise reclaim_denied
                        return bind(peer, (address_host, saved.getsockname()[1]))
                    if stop.called and mode != "collision":
                        raise denied
                    bind(peer, (address_host, physical_fallback))
                    physical_fallback = peer.getsockname()[1]
                except OSError as error:
                    failures.append(error)
                    raise

            def stop_existing():
                pals.SERVICE.unlink(missing_ok=True)
                if mode == "collision" and stop.call_count == 1:
                    bind(taken, (host, physical_fallback))

            stop.side_effect = stop_existing
            stack.enter_context(mock.patch.object(pals, "service_file", return_value=b"prepared"))
            stack.enter_context(mock.patch.object(socket.socket, "bind", recheck))
            stack.enter_context(mock.patch.object(pals, "answers", return_value=False))
            stderr = stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
            key = stack.enter_context(mock.patch.object(server, "key"))
            show = stack.enter_context(mock.patch.object(pals, "show"))
            write = stack.enter_context(mock.patch.object(Path, "write_text"))
            try:
                pals.start()
            except SystemExit as error:
                assert len(failures) == (1 if mode == "denied" else 3), "missing final bind failure"
                final = failures[-1]
                if mode == "collision":
                    assert final.errno == errno.EADDRINUSE
                else:
                    assert final is denied
                assert error.code == (f"Cannot start the studio on port {candidate}: {final}. "
                                      "Rerun the same command with a different --port number.")
            else:
                raise AssertionError("startup succeeded after the final bind failed")
            assert attempts == ([preferred, preferred] if mode == "denied" else [preferred, fallback, preferred, fallback])
            assert stderr.getvalue() == (f"Could not reuse port {preferred}: {reclaim_denied}\n" if mode == "after reclaim" else "")
            assert (settings.read_bytes(), server.KEY_FILE.read_bytes()) == before
            assert not output.getvalue()
            stop.assert_called_once_with()
            for effect in (key, write, install, show):
                effect.assert_not_called()


def run_demo_failure(root, host, access, code):
    return run_demo_child(root, f"""
host = {host!r}
with socket.socket() as reserve:
    reserve.bind((host, 0))
    port = reserve.getsockname()[1]
    pals.SETTINGS.with_name("demo-port").write_text(str(port))
    sys.argv.extend(("--port", str(port)))
""" + indent(code, "    "), access)


def test_demo_collision():
    for host, access in (("127.0.0.1", "--local"), ("0.0.0.0", "--wifi")):
        with server.Server((host, 0), None) as owner:
            try:
                with server.Server(owner.server_address, None):
                    raise AssertionError("a second server bound the same address")
            except OSError as error:
                assert error.errno == errno.EADDRINUSE, error

        races = ["bound", "listening", "timeout", "mismatch", "refused"]
        if sys.platform == "darwin" and access == "--wifi":
            races.append("route")
        for race in races:
            with tempfile.TemporaryDirectory() as tmp:
                child = run_demo_failure(tmp, host, access, f"""
import errno, json, qr, socketserver
race = {race!r}
pals.SETTINGS.write_text(json.dumps({{"wifi": {access == "--local"}, "port": port}}))
original = pals.free_port
make_server, accept = server.make_server, socket.socket.accept
with socket.socket() as other, ExitStack() as stack:
    def collide(*args):
        reserve.close()
        chosen = original(*args)
        assert chosen == port
        if race == "route":
            other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            other.bind(("127.0.0.1", chosen))
            other.listen()
        elif race in ("bound", "listening"):
            other.bind((host, chosen))
            if race == "listening":
                other.listen()
        return chosen

    listeners, accepts = [], []
    def bind_demo(address, chosen):
        httpd = make_server(address, chosen)
        listeners.append(httpd.socket)
        assert httpd.socket.getsockname() == (host, port)
        return httpd

    def fail_accept(listener):
        accepts.append(listener)
        if race == "route":
            return accept(listener)
        if race == "timeout":
            raise socket.timeout("fixture timeout")
        peer, address = accept(listener)
        return peer, (address[0], address[1] ^ 1)

    if race in ("timeout", "mismatch", "route"):
        stack.enter_context(mock.patch.object(socket.socket, "accept", fail_accept))
    if race == "refused":
        stack.enter_context(mock.patch.object(socket.socket, "connect",
                           side_effect=ConnectionRefusedError(errno.ECONNREFUSED, "fixture refusal")))
    stack.enter_context(mock.patch.object(server, "make_server", bind_demo))
    key = stack.enter_context(mock.patch.object(server, "key", return_value="fixture"))
    stack.enter_context(mock.patch.object(pals, "free_port", collide))
    for obj, name in ((server, "poll"), (socketserver.BaseServer, "serve_forever"), (pals, "show"),
                      (qr, "terminal"), (pals.webbrowser, "open")):
        stack.enter_context(mock.patch.object(obj, name, side_effect=AssertionError(name + " called")))
    try:
        pals.main()
    except SystemExit:
        key.assert_called_once_with()
        assert not server.KEY_FILE.exists()
        assert len(listeners) == (0 if race in ("bound", "listening") else 1)
        assert all(listener.fileno() == -1 for listener in listeners), "demo listener still open"
        if race == "route":
            assert accepts == listeners
            other.settimeout(1)
            peer, _ = accept(other)
            with peer:
                peer.settimeout(1)
                assert peer.recv(1) == b""
        raise
""")
                assert (child.returncode, child.stdout) == (1, ""), child
                port = int((Path(tmp) / "demo-port").read_text())
                reason = (f"is already in use ({os.strerror(errno.EADDRINUSE)})" if race in ("bound", "listening")
                          else "did not reach the demo locally")
                assert child.stderr == f"Port {port} {reason}. Rerun the same command with a different --port number.\n", child.stderr
                saved = json.dumps({"wifi": access == "--local", "port": port}).encode()
                assert (Path(tmp) / "settings.json").read_bytes() == saved


def test_demo_other_error():
    for stage, cause in (("key", "PermissionError"), ("endpoint", "PermissionError"),
                         ("connect", "OSError"), ("accept", "OSError")):
        with tempfile.TemporaryDirectory() as tmp:
            child = run_demo_failure(tmp, "127.0.0.1", "--local", f"""
import errno
stage = {stage!r}
listeners = []
with ExitStack() as stack:
    if stage == "key":
        stack.enter_context(mock.patch.object(server, "key", side_effect=PermissionError(errno.EACCES, "fixture key")))
    elif stage == "endpoint":
        stack.enter_context(mock.patch.object(server, "make_server", side_effect=PermissionError(errno.EACCES, "fixture endpoint")))
    else:
        stack.enter_context(mock.patch.object(socket.socket, stage, side_effect=OSError(errno.EIO, "fixture " + stage)))
    make_server = server.make_server

    def bind_demo(host, port):
        httpd = make_server(host, port)
        listeners.append(httpd.socket)
        return httpd

    stack.enter_context(mock.patch.object(server, "make_server", bind_demo))
    reserve.close()
    try:
        pals.main()
    except OSError:
        assert len(listeners) == (1 if stage in ("connect", "accept") else 0)
        assert all(listener.fileno() == -1 for listener in listeners), "demo listener still open"
        raise
""")
            assert (child.returncode, child.stdout) == (1, ""), child
            expected_errno = errno.EACCES if cause == "PermissionError" else errno.EIO
            assert child.stderr.splitlines()[-1] == f"{cause}: [Errno {expected_errno}] fixture {stage}", child.stderr
            assert "Rerun the same command" not in child.stderr
            assert not (Path(tmp) / "settings.json").exists()


def check_demo_ready(wifi, busy, queued=False):
    import demo as demo_module

    host = "0.0.0.0" if wifi else "127.0.0.1"
    events, peers, accepted = [], [], []
    early_address = probe_address = None
    original = server.make_server
    connect, accept = socket.socket.connect, socket.socket.accept

    def make_server(address, port):
        nonlocal httpd, early_address
        httpd = original(address, port)
        if queued:
            early = stack.enter_context(socket.socket())
            early.settimeout(1)
            connect(early, ("127.0.0.1", port))
            early_address = early.getsockname()
        events.append("listening")
        return httpd

    def link(peer, address):
        nonlocal probe_address
        connect(peer, address)
        if events == ["listening"]:
            assert address == ("127.0.0.1", httpd.server_port)
            peers.append(peer)
            probe_address = peer.getsockname()

    def receive(listener):
        peer, address = accept(listener)
        if events == ["listening"]:
            assert listener is httpd.socket
            peers.append(peer)
            accepted.append(address)
            if address == probe_address:
                events.append("matched")
        return peer, address

    def thread(*, target, daemon):
        assert daemon and all(peer.fileno() == -1 for peer in peers)
        events.append("poll" if target is server.poll else target.__name__)
        return threading.Thread(target=target, daemon=daemon)

    def show(chosen, demo=False):
        assert demo and chosen["wifi"] is wifi
        assert threading.current_thread() is threading.main_thread()
        assert (chosen["port"] != preferred) is busy
        assert httpd.socket.getsockname() == (host, chosen["port"])
        try:
            assert httpd.socket.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN)
        except OSError as error:
            assert sys.platform == "darwin" and error.errno == errno.ENOPROTOOPT, error
            assert "matched" in events
        assert httpd.socket.gettimeout() is None
        assert server.source is demo_module
        events.append("show")
        assert state_status(chosen["port"]) == 200

    httpd = None
    with socket.socket() as reserve, contextlib.ExitStack() as stack:
        reserve.bind((host, 0))
        preferred = reserve.getsockname()[1]
        if not busy:
            reserve.close()
        sys.argv.extend(("--wifi" if wifi else "--local", "--port", str(preferred)))
        for obj, name, value in ((pals, "answers", mock.Mock(side_effect=AssertionError("answers called"))),
                                 (server, "key", lambda: TEST_KEY), (server, "poll", lambda: None),
                                 (server, "make_server", make_server), (pals, "show", show),
                                 (socket.socket, "connect", link), (socket.socket, "accept", receive)):
            stack.enter_context(mock.patch.object(obj, name, value))
        stop = mock.Mock(side_effect=KeyboardInterrupt)
        stack.enter_context(mock.patch.object(pals, "threading", mock.Mock(Thread=thread, Event=lambda: mock.Mock(wait=stop))))
        try:
            pals.main()
        except KeyboardInterrupt:
            pass
        stop.assert_called_once_with()
        assert events == ["listening", "matched", "poll", "serve_forever", "show"], events
        assert probe_address is not None
        assert not queued or early_address != probe_address
        assert accepted == ([early_address, probe_address] if queued else [probe_address])
        assert len(peers) == (3 if queued else 2) and all(peer.fileno() == -1 for peer in peers)
        assert httpd.socket.fileno() == -1
        with server.Server((host, httpd.server_port), None):
            pass


def test_demo_ready():
    for wifi in (False, True):
        for busy in (False, True):
            for queued in (False, True):
                with tempfile.TemporaryDirectory() as tmp:
                    child = run_demo_child(tmp, f"""
sys.path.insert(0, "tests")
from test_pals import check_demo_ready
check_demo_ready({wifi}, {busy}, {queued})
""")
                    assert (child.returncode, child.stderr) == (0, ""), child
                    assert child.stdout == "This is the demo. Press Ctrl+C to close it.\n", child.stdout
                    assert not (Path(tmp) / "settings.json").exists()


def test_demo_deadline():
    for late_match in (False, True):
        with tempfile.TemporaryDirectory() as tmp:
            child = run_demo_failure(tmp, "127.0.0.1", "--local", f"""
now = 10
timeouts, peers = [], []
make_server, connect, accept = server.make_server, socket.socket.connect, socket.socket.accept
with ExitStack() as stack:
    def bind_demo(host, port):
        global listener
        httpd = make_server(host, port)
        listener = httpd.socket
        for _ in range(2 if {late_match} else 3):
            early = stack.enter_context(socket.socket())
            early.settimeout(1)
            connect(early, (host, port))
        return httpd

    def slow_connect(client, address):
        global now
        assert client.gettimeout() == 1
        peers.append(client)
        connect(client, address)
        now += 0.25

    def slow_accept(sock):
        global now
        assert sock is listener
        timeout = sock.gettimeout()
        assert len(timeouts) < 3, "accepted again after the deadline"
        timeouts.append(timeout)
        peer, address = accept(sock)
        peers.append(peer)
        now += 0.25
        assert (address == peers[0].getsockname()) is ({late_match} and len(timeouts) == 3)
        return peer, address

    for obj, name, value in ((pals, "time", mock.Mock(monotonic=lambda: now)),
                             (server, "key", lambda: "fixture"), (server, "make_server", bind_demo),
                             (socket.socket, "connect", slow_connect), (socket.socket, "accept", slow_accept),
                             (pals, "show", mock.Mock(side_effect=AssertionError("show called"))),
                             (server, "poll", mock.Mock(side_effect=AssertionError("poll called")))):
        stack.enter_context(mock.patch.object(obj, name, value))
    try:
        reserve.close()
        pals.main()
    except SystemExit:
        assert timeouts == [0.75, 0.5, 0.25], "the accepts did not share the connect deadline"
        assert all(peer.fileno() == -1 for peer in peers)
        assert listener.fileno() == -1 and listener.gettimeout() is None
        raise
""")
            assert (child.returncode, child.stdout) == (1, ""), child
            port = int((Path(tmp) / "demo-port").read_text())
            assert child.stderr == (f"Port {port} did not reach the demo locally. "
                                    "Rerun the same command with a different --port number.\n"), child.stderr
            assert not (Path(tmp) / "settings.json").exists()
            with server.Server(("127.0.0.1", port), None):
                pass
