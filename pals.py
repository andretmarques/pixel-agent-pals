"""pixel-agent-pals: your Claude Code agents as a pixel studio, on any screen on your network."""
import argparse, json, os, plistlib, shutil, socket, subprocess, sys, threading, time, webbrowser
from pathlib import Path

import agents, qr, server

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


def free_port(port):
    return next(p for p in (*range(port, PORTS[-1] + 1), *PORTS) if not answers(p))


def quiet(*command):
    return subprocess.run(command, capture_output=True, text=True)


def service_file():
    """What the computer runs at login. PATH is kept so `claude` is found there too."""
    command = [str(LAUNCHER), "serve"] if LAUNCHER.exists() else [sys.executable, str(Path(__file__).resolve()), "serve"]
    env = {k: os.environ[k] for k in ("PATH", "CLAUDE_CONFIG_DIR", "PIXEL_AGENT_PALS_HOME") if os.environ.get(k)}
    if MAC:
        return plistlib.dumps({"Label": LABEL, "ProgramArguments": command, "EnvironmentVariables": env, "RunAtLoad": True, "KeepAlive": True,
                               "StandardOutPath": str(LOG), "StandardErrorPath": str(LOG)})
    quote = lambda s: '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%") + '"'
    lines = ["[Unit]", "Description=pixel-agent-pals", "[Service]", "ExecStart=" + " ".join(map(quote, command)).replace("$", "$$"),
             *(f"Environment={quote(f'{k}={v}')}" for k, v in env.items()), "Restart=always", "RestartSec=5", "[Install]", "WantedBy=default.target"]
    return ("\n".join(lines) + "\n").encode()


def stop():
    """Stops the studio and takes it out of login."""
    if MAC:
        quiet("launchctl", "bootout", f"{DOMAIN}/{LABEL}")
    elif SERVICE.exists():
        quiet("systemctl", "--user", "disable", "--now", LABEL)
    SERVICE.unlink(missing_ok=True)


def install_service():
    SERVICE.parent.mkdir(parents=True, exist_ok=True)
    SERVICE.write_bytes(service_file())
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
    chosen.update({k: v for k, v in (("wifi", wifi), ("port", port)) if v is not None})
    running = SERVICE.exists()
    stop()
    for _ in range(50 if running else 0):
        if not answers(chosen["port"]):
            break
        time.sleep(0.1)
    chosen["port"] = free_port(chosen["port"])
    server.key()
    SETTINGS.write_text(json.dumps(chosen))
    done = install_service()
    for _ in range(50):
        if answers(chosen["port"]):
            return show(chosen)
        time.sleep(0.2)
    stop()
    sys.exit(f"The studio didn't start. {done.stderr.strip()}\nTo see why, run: pixel-agent-pals serve")


def show(chosen, demo=False):
    """Prints the link and its code, and opens the scan page when a person is watching."""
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
        if not agents.claude():
            print("Claude Code wasn't found on this computer. The studio stays empty until it's installed.")
    sys.stdout.flush()
    screen = MAC or os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
    if sys.stdout.isatty() and screen and not os.environ.get("SSH_CONNECTION"):
        webbrowser.open(f"http://localhost:{port}/{server.key()}/scan")


def serve(chosen):
    server.serve("0.0.0.0" if chosen["wifi"] else "127.0.0.1", chosen["port"])


def uninstall():
    """Removes the service, the command and everything this app saved. Nothing else is touched."""
    if not (DATA / "app/pals.py").exists():  # never delete from a folder the installer didn't fill
        sys.exit(f"pixel-agent-pals isn't installed in {DATA}")
    stop()
    if COMMAND.is_symlink() and COMMAND.resolve() == LAUNCHER.resolve():
        COMMAND.unlink()
    for name in ("run", "key", "history.jsonl", "settings.json", "log.txt"):
        (DATA / name).unlink(missing_ok=True)
    shutil.rmtree(DATA / "app")
    try:
        DATA.rmdir()
    except OSError:
        pass
    print("pixel-agent-pals is gone. Claude Code was never changed.")


def main():
    parser = argparse.ArgumentParser(prog="pixel-agent-pals", description=__doc__)
    parser.add_argument("command", nargs="?", choices=["start", "demo", "stop", "uninstall", "serve"],
                        help="start: run now and at login. demo: a made-up studio. stop: stop it. uninstall: remove it. Without a command: show the link, and start the studio if it is stopped")
    parser.add_argument("--local", dest="wifi", action="store_false", default=None, help="only this computer can open it")
    parser.add_argument("--wifi", dest="wifi", action="store_true", help="devices on the same network can open it (the default)")
    parser.add_argument("--port", type=port_number, help="7257 unless you choose another")
    given = parser.parse_args()
    chosen = settings()
    if given.command == "stop":
        stop()
        print("Stopped. Start it again with: pixel-agent-pals start")
    elif given.command == "uninstall":
        uninstall()
    elif given.command == "serve":
        serve(chosen)
    elif given.command == "demo":
        import demo
        server.source = demo
        chosen = {"wifi": chosen["wifi"] if given.wifi is None else given.wifi, "port": free_port(given.port or chosen["port"])}
        threading.Thread(target=serve, args=[chosen], daemon=True).start()
        while not answers(chosen["port"]):
            time.sleep(0.1)
        show(chosen, demo=True)
        print("This is the demo. Press Ctrl+C to close it.", flush=True)
        threading.Event().wait()
    elif given.command is None and given.wifi is None and given.port is None and SERVICE.exists() and answers(chosen["port"]):
        show(chosen)
    else:
        start(given.wifi, given.port)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print()
