"""Checks for startup port selection, restart, and demo readiness."""
import contextlib, errno, io, json, os, socket, subprocess, sys, tempfile, threading
from http.client import HTTPConnection
from pathlib import Path
from textwrap import indent
from unittest import mock

import pals, server
from test_pals import TEST_KEY, assert_studio_link, bare_command, running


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
from test_startup_ports import check_demo_ready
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


def test_show_wifi_links():
    with tempfile.TemporaryDirectory() as tmp, bare_command(True, tmp) as (_, output, _, _):
        pals.show({"wifi": True, "port": 7257})
        assert_studio_link(output, True, 7257)
        links = [line for line in output.getvalue().splitlines() if line.startswith("If that link doesn't open, use:")]
        assert links == [f"If that link doesn't open, use: http://192.0.2.1:7257/{TEST_KEY}/"], links
