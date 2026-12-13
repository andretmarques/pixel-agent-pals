"""Checks for the command, the status line and the login service. Run with the others: python3 tests/test_agents.py"""
import contextlib, errno, http.client, io, json, os, plistlib, select, socket, socketserver, subprocess, sys, tempfile, threading, time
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
        stack.enter_context(mock.patch.object(server, "address", return_value="studio.local" if wifi else None))
        stack.enter_context(mock.patch.object(server, "ip_address", return_value="192.0.2.1" if wifi else None))
        stack.enter_context(contextlib.redirect_stdout(output))
        yield settings, output, stop, install


def assert_studio_link(output, wifi, port):
    host = "studio.local" if wifi else "localhost"
    links = [line for line in output.getvalue().splitlines() if line.startswith("The studio:")]
    assert links == [f"The studio: http://{host}:{port}/{TEST_KEY}/"], links


def test_main_recovers_busy_port():
    icon = (PACKAGED_WEB / "icon.png").read_bytes()
    different_icon = icon[:-1] + bytes([icon[-1] ^ 1])

    class OtherService(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(different_icon)))
            self.end_headers()
            self.wfile.write(different_icon)

        def log_message(self, *_):
            pass

    for wifi in (True, False):
        with tempfile.TemporaryDirectory() as tmp, bare_command(wifi, tmp) as (settings, output, stop, install), \
                running(server.Server(("127.0.0.1", 0), OtherService)) as busy, contextlib.ExitStack() as stack:
            settings.write_text(json.dumps({"wifi": wifi, "port": busy}))

            def install_on_free_port():
                port = pals.settings()["port"]
                assert port != busy
                stack.enter_context(running(server.make_server("127.0.0.1", port)))

            install.side_effect = install_on_free_port
            pals.main()

            install.assert_called_once_with()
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

            pals.main()

            stop.assert_not_called()
            install.assert_not_called()
            assert settings.read_bytes() == saved
            assert_studio_link(output, wifi, port)
            assert pals.answers(port)


def test_studio_answers():
    icon = (PACKAGED_WEB / "icon.png").read_bytes()
    status = b"HTTP/1.0 200 OK\r\n"
    length = f"Content-Length: {len(icon)}\r\n".encode()
    headers = status + length + b"\r\n"
    requests = []
    connections = []
    timers = []
    real_connect = http.client.HTTPConnection
    real_timer = threading.Timer

    def connection(*args, **kwargs):
        client = real_connect(*args, **kwargs)
        client.close = mock.Mock(wraps=client.close)
        connections.append(client)
        return client

    def timer(delay, callback):
        fired = threading.Event()

        def expire():
            callback()
            fired.set()

        worker = real_timer(delay, expire)
        timers.append((worker, fired))
        return worker

    def assert_closed(port):
        connect.assert_called_with("127.0.0.1", port, timeout=1)
        assert connections[-1].sock is None
        connections[-1].close.assert_called()
        assert not timers[-1][0].is_alive()

    reply = b""

    class Peer(socketserver.StreamRequestHandler):
        def handle(self):
            request = self.rfile.readline()
            if not request:
                return
            while (line := self.rfile.readline()) not in (b"\r\n", b""):
                request += line
            requests.append(request)
            try:
                self.wfile.write(reply)
            except OSError:
                pass  # the client may close before reading the body

    proxies = dict.fromkeys(("http_proxy", "HTTP_PROXY", "ALL_PROXY", "all_proxy"), "http://127.0.0.1:1")
    with mock.patch.dict(os.environ, proxies), mock.patch.object(server, "WEB", PACKAGED_WEB), \
            mock.patch.object(http.client, "HTTPConnection", side_effect=connection) as connect, \
            mock.patch.object(threading, "Timer", side_effect=timer):
        with running(socketserver.TCPServer(("127.0.0.1", 0), Peer)) as port:
            for reply, expected in (
                (headers + icon, True),
                (b"HTTP/1.0 302 Found\r\nLocation: /icon.png\r\n" + length + b"\r\n" + icon, False),
                (status + b"Content-Length: 1\r\n\r\n" + icon, False),
                (headers, False),
                (b"", False),
                (b"nonsense\r\n", False),
                (status + length + b"Malformed header\r\n\r\n" + icon, False),
                (status + length + b"Content-Length: 1\r\n\r\n" + icon, False),
                (status + b"Content-Length: +" + str(len(icon)).encode() + b"\r\n\r\n" + icon, False),
                (status + length + b"Transfer-Encoding: bogus\r\n\r\n" + icon, False),
            ):
                assert pals.studio_answers(port) is expected, reply[:100]
                assert_closed(port)
            assert len(requests) == 10
            for request in requests:
                assert request == (f"GET /icon.png HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
                                   "Accept-Encoding: identity\r\n").encode(), request

        for error in (ConnectionResetError, socket.timeout):
            with running(socketserver.TCPServer(("127.0.0.1", 0), Peer)) as port, \
                    mock.patch.object(real_connect, "getresponse", side_effect=error):
                assert not pals.studio_answers(port)
                assert_closed(port)

        for chunks in (
            [status] + [b"X-Test: value\r\n"] * 8 + [length + b"\r\n" + icon],
            [headers] + [icon[i:i + 384] for i in range(0, len(icon), 384)],
        ):
            finished = threading.Event()
            peer_closed = threading.Event()
            stop_sender = threading.Event()
            real_monotonic = time.monotonic
            offset = 0
            open_connection = real_connect.connect

            def slow_connect(client):
                nonlocal offset
                open_connection(client)
                offset = 0.25

            class Trickle(Peer):
                def handle(self):
                    while (line := self.rfile.readline()) not in (b"\r\n", b""):
                        pass
                    try:
                        for index, chunk in enumerate(chunks):
                            self.wfile.write(chunk)
                            if index == len(chunks) - 1:
                                finished.set()
                                return
                            readable, _, _ = select.select([self.connection], [], [], 0.3)
                            if readable and not self.connection.recv(1):
                                peer_closed.set()
                                return
                            if stop_sender.is_set():
                                return
                    except OSError:
                        return

            with running(socketserver.TCPServer(("127.0.0.1", 0), Trickle)) as port, \
                    mock.patch.object(real_connect, "connect", slow_connect), \
                    mock.patch.object(pals.time, "monotonic", side_effect=lambda: real_monotonic() + offset):
                try:
                    assert not pals.studio_answers(port)
                    assert_closed(port)
                    worker, fired = timers[-1]
                    assert 0 < worker.interval <= 0.75, worker.interval
                    assert fired.is_set()
                    assert peer_closed.wait(1) and not finished.is_set()
                finally:
                    stop_sender.set()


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
                    mock.patch.object(http.client.HTTPConnection, "connect", side_effect=ConnectionRefusedError) as connect:
                pals.main()
            connect.assert_called_once_with()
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


def test_service_file():
    kept = pals.MAC
    try:
        pals.MAC = True
        plist = plistlib.loads(pals.service_file())
        assert plist["ProgramArguments"][-1] == "serve" and plist["EnvironmentVariables"]["PATH"] == os.environ["PATH"]
        assert plist["RunAtLoad"] is True
        keepalive = plist["KeepAlive"]
        assert isinstance(keepalive, dict) and list(keepalive) == ["SuccessfulExit"], keepalive
        assert keepalive["SuccessfulExit"] is False, keepalive
        pals.MAC = False
        unit = pals.service_file().decode()
        assert 'serve"\n' in unit and 'Environment="PATH=' in unit and "WantedBy=default.target" in unit
        assert [line for line in unit.splitlines() if line.startswith("Restart=")] == ["Restart=on-failure"], unit
        assert [line for line in unit.splitlines() if line.startswith("RestartSec=")] == ["RestartSec=5"], unit
    finally:
        pals.MAC = kept
