"""pixel-agent-pals: your Claude Code agents as a pixel studio, on any screen on your network."""
import argparse, errno, fcntl, json, math, os, plistlib, re, shutil, socket, stat, subprocess, sys, threading, time, webbrowser
from pathlib import Path

import agents
import common
import helpers
import places

DATA = agents.DATA
LAUNCHER = DATA / "run"           # written by install.sh
COMMAND = Path(os.environ.get("PIXEL_AGENT_PALS_BIN") or Path.home() / ".local/bin") / "pixel-agent-pals"
SETTINGS = DATA / "settings.json"
LOG = DATA / "log.txt"
LABEL = "pixel-agent-pals"
PORTS = range(1024, 65536)
MAC = sys.platform == "darwin"
SERVICE = Path.home() / (f"Library/LaunchAgents/{LABEL}.plist" if MAC else f".config/systemd/user/{LABEL}.service")
DOMAIN = f"gui/{os.getuid()}"


def settings():
    try:
        saved = json.loads(SETTINGS.read_text())
    except (OSError, ValueError):
        saved = {}
    port = saved.get("port")
    return {"wifi": saved.get("wifi") is not False, "port": port if isinstance(port, int) and port in PORTS else 7257}  # PALS on a phone keypad


def port_number(text):
    if not text.isdigit() or int(text) not in PORTS:
        raise argparse.ArgumentTypeError(f"choose a number from {PORTS[0]} to {PORTS[-1]}")
    return int(text)


def answers(port):
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _icon_headers(headers: bytes, icon_size: int) -> bool:
    status, *fields = headers.split(b"\r\n")
    if not re.fullmatch(rb"HTTP/1\.[01] 200 [\t\x20-\x7e\x80-\xff]*", status):
        return False
    lengths = []
    for field in fields:
        header = re.fullmatch(rb"([!#$%&'*+.^_`|~0-9A-Za-z-]+):([\t\x20-\x7e\x80-\xff]*)", field)
        if header is None:
            return False
        name, value = header.groups()
        name = name.lower()
        if name == b"transfer-encoding":
            return False
        if name == b"content-length":
            lengths.append(value.strip())
    length = lengths[0] if len(lengths) == 1 else b""
    return length.isdigit() and length.lstrip(b"0") == str(icon_size).encode()


def studio_answers(port: int) -> bool:
    """Checks the public icon before showing the studio link."""
    import server

    try:
        status, _, icon = server.icon_response()
        if status != 200:
            return False
        deadline = time.monotonic() + 1
        with socket.socket() as peer:
            def set_remaining_timeout():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                peer.settimeout(remaining)

            set_remaining_timeout()
            peer.connect(("127.0.0.1", port))
            set_remaining_timeout()
            peer.sendall(f"GET {server.ICON_ROUTE} HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n".encode("ascii"))

            response = bytearray()
            header_limit = 64 * 1024
            while b"\r\n\r\n" not in response:
                if len(response) == header_limit:
                    return False
                set_remaining_timeout()
                chunk = peer.recv(min(4096, header_limit - len(response)))
                if not chunk:
                    return False
                response.extend(chunk)

            headers, _, body = response.partition(b"\r\n\r\n")
            if not _icon_headers(headers, len(icon)):
                return False

            while len(body) < len(icon):
                set_remaining_timeout()
                chunk = peer.recv(len(icon) - len(body))
                if not chunk:
                    return False
                body.extend(chunk)
            set_remaining_timeout()
            return body == icon and peer.recv(1) == b"" and time.monotonic() < deadline
    except OSError:
        return False


def bind_host(wifi: bool) -> str:
    return "0.0.0.0" if wifi else "127.0.0.1"


def check_port(port: int, wifi: bool) -> None:
    import server

    with server.Server((bind_host(wifi), port), None):
        pass
    if wifi:  # login also needs the loopback address
        with server.Server((bind_host(False), port), None):
            pass


def free_port(port: int, wifi: bool) -> int:
    for candidates in (range(port, PORTS.stop), range(PORTS.start, port)):
        for candidate in candidates:
            try:
                check_port(candidate, wifi)
            except OSError as error:
                if error.errno != errno.EADDRINUSE:
                    raise
            else:
                return candidate
    sys.exit("No studio port is available. Free a port and try again.")


def quiet(*command):
    return subprocess.run(command, capture_output=True, text=True)


def service_file():
    """What the computer runs at login. PATH is kept so `claude` is found there too, and CODEX_HOME so the service reads the same Codex folder."""
    command = [str(LAUNCHER), "serve"] if LAUNCHER.exists() else [sys.executable, str(Path(__file__).resolve()), "serve"]
    env = {k: os.environ[k] for k in ("PATH", "CLAUDE_CONFIG_DIR", "CODEX_HOME", "PIXEL_AGENT_PALS_HOME") if os.environ.get(k)}
    if "CODEX_HOME" in env:
        folder = agents.codex_folder()
        if folder is not None:
            env["CODEX_HOME"] = str(folder)
    if MAC:
        return plistlib.dumps({"Label": LABEL, "ProgramArguments": command, "EnvironmentVariables": env, "RunAtLoad": True, "KeepAlive": {"SuccessfulExit": False},
                               "StandardOutPath": str(LOG), "StandardErrorPath": str(LOG)})
    for name, value in env.items():
        if re.search(r"[\x00-\x1f\x7f\ud800-\udfff]", value):
            sys.exit(f"Cannot start the studio. Use a value for {name} without control characters or invalid UTF-8 on Linux.")
    quote = lambda s: '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%") + '"'
    lines = ["[Unit]", "Description=pixel-agent-pals", "[Service]", "ExecStart=" + " ".join(map(quote, command)).replace("$", "$$"),
             *(f"Environment={quote(f'{k}={v}')}" for k, v in env.items()), "Restart=on-failure", "RestartSec=5", "[Install]", "WantedBy=default.target"]
    return ("\n".join(lines) + "\n").encode()


def stop():
    """Stops the studio and takes it out of login."""
    if MAC:
        quiet("launchctl", "bootout", f"{DOMAIN}/{LABEL}")
    elif SERVICE.exists():
        quiet("systemctl", "--user", "disable", "--now", LABEL)
    SERVICE.unlink(missing_ok=True)


def install_service(payload):
    SERVICE.parent.mkdir(parents=True, exist_ok=True)
    SERVICE.write_bytes(payload)
    if not MAC:
        quiet("systemctl", "--user", "daemon-reload")
        return quiet("systemctl", "--user", "enable", "--now", LABEL)
    for _ in range(20):  # the old copy can take a moment to leave
        done = quiet("launchctl", "bootstrap", DOMAIN, str(SERVICE))
        if done.returncode == 0:
            break
        time.sleep(0.5)
    return done


def start(wifi=None, port=None):
    """Runs the studio now and at every login. Choices are remembered for updates."""
    chosen = settings()
    saved_port = chosen["port"]
    chosen.update({k: v for k, v in (("wifi", wifi), ("port", port)) if v is not None})
    payload = service_file()
    preferred = chosen["port"]
    candidate = free_port(preferred, chosen["wifi"])
    restart = SERVICE.exists() and preferred == saved_port
    stop()
    reclaimed = False
    if restart:
        for _ in range(50):
            if not answers(preferred):
                break
            time.sleep(0.1)
        if candidate != preferred:
            try:
                check_port(preferred, chosen["wifi"])
            except OSError as error:
                if error.errno != errno.EADDRINUSE:
                    print(f"Could not reuse port {preferred}: {error}", file=sys.stderr)
            else:
                reclaimed = True
    if not reclaimed:
        try:
            check_port(candidate, chosen["wifi"])
        except OSError as error:
            sys.exit(f"Cannot start the studio on port {candidate}: {error}. "
                     "Rerun the same command with a different --port number.")
    chosen["port"] = preferred if reclaimed else candidate
    import server
    server.key()
    SETTINGS.write_text(json.dumps(chosen))
    done = install_service(payload)
    for _ in range(50):
        if studio_answers(chosen["port"]):
            return show(chosen)
        time.sleep(0.2)
    stop()
    sys.exit(f"The studio didn't start. {done.stderr.strip()}\nTo see why, run: pixel-agent-pals serve")


FOUND = {(True, True): "It shows your Claude Code agents and Codex sessions.", (True, False): "It shows your Claude Code agents.",
         (False, True): "It shows your Codex sessions.",
         (False, False): "Neither Claude Code nor Codex was found on this computer. The studio stays empty until one of them is installed."}


def show(chosen, demo=False, *, reopening=False):
    """Prints the link and its code, and opens the scan page when a person is watching."""
    import qr, server  # not loaded by statusline, which runs after every reply
    place, port = server.address(chosen["wifi"]), chosen["port"]
    link = f"http://{place or 'localhost'}:{port}/{server.key()}/"
    if chosen["wifi"] and place:
        print("\n" + qr.terminal(link, sys.stdout.isatty()))
        print("\nScan this with a tablet or phone on the same network, or open the link below on another computer.\nAnyone with it can read what your agents write.")
        ip = server.ip_address()
        if ip and ip != place:
            print(f"If that link doesn't open, use: {link.replace(place, ip, 1)}")
    print(f"\nThe studio: {link}")
    if not demo:
        print("It starts by itself when you log in. Remove it with: pixel-agent-pals uninstall")
        if not reopening:
            print(FOUND[agents.claude() is not None, agents.codex_installed()])
    sys.stdout.flush()
    screen = MAC or os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
    if sys.stdout.isatty() and screen and not os.environ.get("SSH_CONNECTION"):
        webbrowser.open(f"http://localhost:{port}/{server.key()}/scan")


def serve(chosen):
    import server
    server.serve(bind_host(chosen["wifi"]), chosen["port"])


_REPORT_BYTES = 1_000_000
_PLAN_BYTES = 8 * _REPORT_BYTES + 128  # allow for the old writer escaping and reserializing the input
_PLAN_SECONDS = {"five_hour": 18_000, "seven_day": 604_800}


def _plan_int(token):
    return int(token) if len(token) <= 19 else float("inf")


def _plan_json(raw):
    try:
        value = json.loads(raw, parse_int=_plan_int)
    except (ValueError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


def _plan_rows(limits, now):
    printable, saved = {}, {}
    if not isinstance(limits, dict):
        return printable, saved
    for key, reading in limits.items():
        if key not in _PLAN_SECONDS or not isinstance(reading, dict):
            continue
        percent, reset = reading.get("used_percentage"), reading.get("resets_at")
        if not agents._number(percent) or not 0 <= percent <= 100:
            continue
        if agents._number(reset) and now < reset <= now + _PLAN_SECONDS[key] + 60:
            saved[key] = {"used_percentage": percent, "resets_at": reset}
            if agents._number(reading.get("seen")):
                saved[key]["seen"] = reading["seen"]
        elif not (reset is None or isinstance(reset, str) or (isinstance(reset, float) and math.isnan(reset))):
            continue
        printable[key] = reading
    return printable, saved


def _read_plan(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    except FileNotFoundError:
        return {}
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(errno.EINVAL, "plan store is not a regular file")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            raw = stream.read(_PLAN_BYTES + 1)
    finally:
        os.close(fd)
    return _plan_json(raw) if len(raw) <= _PLAN_BYTES else {}


def _save_plan(rows):
    path = agents.PLAN
    try:
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            for attempt in range(51):
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError as error:
                    if error.errno not in (errno.EAGAIN, errno.EACCES) or attempt == 50:
                        return
                    time.sleep(0.01)
            if not os.path.samestat(os.fstat(fd), path.parent.stat()):
                return
            places.installed(path)
            previous = _read_plan(path)
            now = time.time()
            _, incoming = _plan_rows(rows, now)
            if not incoming:
                return
            _, saved = _plan_rows(previous, now)
            stamped = {key: {**row, "seen": now} for key, row in incoming.items()}  # the stamp comes last, so a "seen" on standard input never wins
            new = path.with_suffix(f".{os.getpid()}.new")  # one per session, so two at once never share a file
            created = False
            temp_fd = None
            try:
                temp_fd = os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                created = True
                with os.fdopen(temp_fd, "w") as stream:
                    temp_fd = None  # fdopen owns the descriptor from here
                    stream.write(json.dumps({**saved, **stamped}))
                new.replace(path)  # in one step, so the studio never reads half a file
            except OSError:
                if created:
                    new.unlink(missing_ok=True)
            finally:
                if temp_fd is not None:
                    os.close(temp_fd)
        finally:
            os.close(fd)
    except OSError:  # a failed save must not stop the status line
        pass


def statusline(rest):
    """Claude Code runs this as its status line, if the person sets it up, and passes the plan's limits on standard input.
    It keeps them for the studio and prints a short line, or the output of the person's own status line command given after it."""
    raw = sys.stdin.buffer.read(_REPORT_BYTES + 1)
    now = time.time()
    seen = _plan_json(raw) if len(raw) <= _REPORT_BYTES else {}
    windows, saved = _plan_rows(seen.get("rate_limits"), now)
    if saved:
        _save_plan(saved)
    raw = raw[:_REPORT_BYTES]
    if rest:
        try:
            done = subprocess.run(rest[0] if len(rest) == 1 else rest, shell=len(rest) == 1, input=raw, capture_output=True)
        except OSError:
            done = None  # the person's command can't start: print the limits instead
        # a shell, ours or one the person named, reports a command it cannot run with exit 126 or 127 and no output
        if done is not None and not (done.returncode in (126, 127) and not done.stdout):
            sys.stdout.buffer.write(done.stdout)
            if done.returncode not in (0, 126, 127):
                sys.stderr.buffer.write(done.stderr)
            return
    words = [f"{agents.WINDOWS[k] if k != 'five_hour' else '5-hour'} {round(v['used_percentage'])}%" for k, v in windows.items()]
    print(" · ".join(words))


def uninstall():
    """Removes the installed app and reports entries left in its data folder."""
    if not (DATA / "app/pals.py").exists():  # never delete from a folder the installer didn't fill
        sys.exit(f"pixel-agent-pals isn't installed in {DATA}")
    stop()
    owned_command = COMMAND.is_symlink() and COMMAND.resolve() == LAUNCHER.resolve()
    for name in (common.KEY_NAME, "settings.json", "log.txt"):
        path = DATA / name
        if path.is_symlink() or not path.is_dir():
            path.unlink(missing_ok=True)
    # Interrupted writes can leave these files behind.
    key_temp = common.key_temp(DATA / common.KEY_NAME)
    if key_temp.is_file():
        key_temp.unlink(missing_ok=True)
    report = ["Removed the installed pixel-agent-pals app."]
    with helpers.lock(DATA):
        with os.scandir(DATA) as entries:
            for entry in entries:
                if entry.name in ("plan.json", "plan.new") or re.fullmatch(r"plan\.[1-9][0-9]*\.new", entry.name):
                    if entry.is_symlink() or entry.is_file(follow_symlinks=False):
                        Path(entry.path).unlink(missing_ok=True)
        helpers.cleanup(DATA)
        places.cleanup_history(DATA)
        shutil.rmtree(DATA / "app")
        if owned_command and COMMAND.is_symlink() and COMMAND.resolve() == LAUNCHER.resolve():
            COMMAND.unlink()
        launcher = DATA / "run"
        if launcher.is_symlink() or not launcher.is_dir():
            launcher.unlink(missing_ok=True)
        try:
            DATA.rmdir()
        except OSError:
            try:
                remaining = sorted(path.name for path in DATA.iterdir())
            except OSError:
                report.extend([f"Could not remove {str(DATA)!a}.", "Could not list its contents."])
            else:
                if remaining:
                    report.append(f"Left in {str(DATA)!a}")
                    report.extend(f"  {name!a}" for name in remaining)
                else:
                    report.append(f"Could not remove {str(DATA)!a}.")
    report.extend([
        "If you started pixel-agent-pals serve in a terminal, press Ctrl+C in that terminal to stop it.",
        "If you added Pals to Claude Code's statusLine, remove the Pals command or restore your previous command.",
    ])
    print("\n".join(report))


def attach(args):
    if len(args) == 2:
        entry = DATA / "app/pals.py"
        installed_entry = entry if os.path.realpath(__file__) == os.path.realpath(entry) else None
        try:
            helpers.report(DATA, *args, None, agents.ACTIVE_SECONDS, installed_entry)
            return
        except ValueError:
            pass
        except OSError:
            sys.exit("Could not save helper report.")
    print("Usage: pixel-agent-pals attach PARENT CHILD", file=sys.stderr)
    sys.exit(2)


def main():
    parser = argparse.ArgumentParser(prog="pixel-agent-pals", description=__doc__)
    parser.add_argument("command", nargs="?", choices=["start", "demo", "stop", "uninstall", "serve", "statusline", "attach"],
                        help="start: run now and at login. demo: a made-up studio. stop: stop it. uninstall: remove it. statusline [your own command]: for Claude Code's status line setting, "
                             "so the studio shows how much of your plan is used. attach PARENT CHILD: report a cross-tool launch. Without a command: show the link, and start the studio if it is stopped")
    parser.add_argument("--local", dest="wifi", action="store_false", default=None, help="only this computer can open it")
    parser.add_argument("--wifi", dest="wifi", action="store_true", help="devices on the same network can open it (the default)")
    parser.add_argument("--port", type=port_number, help="7257 unless you choose another")
    if sys.argv[1:2] == ["statusline"]:  # everything after it is the person's own status line command
        return statusline(sys.argv[2:])
    if sys.argv[1:2] == ["attach"]:
        return attach(sys.argv[2:])
    if "attach" in sys.argv[2:]:
        return attach([])
    given = parser.parse_args()
    if given.command == "uninstall":
        return uninstall()
    chosen = settings()
    if given.command == "stop":
        stop()
        print("Stopped. Start it again with: pixel-agent-pals start")
    elif given.command == "serve":
        if not chosen["wifi"] or not answers(chosen["port"]):
            try:
                return serve(chosen)
            except OSError as e:  # the login service only; the demo keeps its own errors
                if e.errno != errno.EADDRINUSE:
                    raise
        print(f"Port {chosen['port']} is already in use. Run pixel-agent-pals start", file=sys.stderr)
    elif given.command == "demo":
        import demo, server
        wifi = chosen["wifi"] if given.wifi is None else given.wifi
        port = free_port(given.port or chosen["port"], wifi)
        retry = "Rerun the same command with a different --port number."
        try:
            httpd = server.make_server(bind_host(wifi), port)
        except OSError as error:
            if error.errno != errno.EADDRINUSE:
                raise
            sys.exit(f"Port {port} is already in use ({error.strerror}). {retry}")

        with httpd:
            timeout = httpd.socket.gettimeout()
            try:
                deadline = time.monotonic() + 1
                with socket.socket() as client:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise socket.timeout
                    client.settimeout(remaining)
                    client.connect((bind_host(False), port))
                    local = client.getsockname()
                    while True:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise socket.timeout
                        httpd.socket.settimeout(remaining)
                        peer, address = httpd.socket.accept()
                        with peer:
                            if address != local:
                                continue
                        if time.monotonic() >= deadline:
                            raise socket.timeout
                        break
            except (socket.timeout, TimeoutError, ConnectionRefusedError):
                sys.exit(f"Port {port} did not reach the demo locally. {retry}")
            finally:
                httpd.socket.settimeout(timeout)

            server.source = demo
            threading.Thread(target=server.poll, daemon=True).start()
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            try:
                show({"wifi": wifi, "port": port}, demo=True)
                print("This is the demo. Press Ctrl+C to close it.", flush=True)
                threading.Event().wait()
            finally:
                httpd.shutdown()
    elif given.command is None and given.wifi is None and given.port is None and SERVICE.exists() and studio_answers(chosen["port"]):
        show(chosen, reopening=True)
    else:
        start(given.wifi, given.port)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print()
