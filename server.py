"""The web server: key check, the studio page, its JSON, and one snapshot shared by every viewer."""
import html, json, re, secrets, socket, socketserver, subprocess, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import agents
import common
import places
import qr

WEB = Path(__file__).parent / "web"
ICON_ROUTE = "/icon.png"
KEY_FILE = agents.DATA / common.KEY_NAME
STATIC = {
    "studio.css": "text/css; charset=utf-8",
    "studio.js": "text/javascript; charset=utf-8",
    "art.js": "text/javascript; charset=utf-8",
    "bubbles.js": "text/javascript; charset=utf-8",
    "today.js": "text/javascript; charset=utf-8",
    "panel-action.js": "text/javascript; charset=utf-8",
    "spotlight.js": "text/javascript; charset=utf-8",
}
POLL_SECONDS = 10
NOT_FOUND = "Can't find Claude Code on this computer."
BLOCKED = "Your computer is blocking access to Claude Code's files. The README says how to allow it."
SLOW_PROJECTS = "Claude Code’s projects folder is slow to open. Showing the last available Claude Code desks."
UNREADABLE = "Can't read the agents right now. This may be out of date."
shared = {"state": {"now": None, "rooms": [], "home": [], "today": None, "tokens": None, "plan": None}, "previous": None}
_state_lock = threading.Lock()
source = agents  # the demo module takes its place in demo mode


def key():
    """The private part of the link, made once and kept, so a Home Screen icon never stops working."""
    saved = KEY_FILE.read_text().strip() if KEY_FILE.exists() else ""
    if saved:
        return saved
    KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
    fresh, new = secrets.token_urlsafe(16), common.key_temp(KEY_FILE)
    new.touch(mode=0o600)
    new.write_text(fresh)
    new.replace(KEY_FILE)  # in one step, so a crash can't leave half a key
    return fresh


def address(wifi):
    """The name or number other devices reach this computer by. None without a network."""
    if not wifi:
        return "localhost"
    if sys.platform == "darwin":
        name = subprocess.run(["scutil", "--get", "LocalHostName"], capture_output=True, text=True).stdout.strip()
        if name and len(name) <= 40:
            return f"{name.lower()}.local"  # survives a new IP address
    return ip_address()


def ip_address():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))  # picks the network card; nothing is sent
            return s.getsockname()[0]
        except OSError:
            return None


def refresh():
    """Reads the agents once. A failure keeps the last good rooms and adds an error string."""
    try:
        real = source is agents
        if real:
            current, lookup = agents.build_snapshot()
            observed = getattr(lookup[0], "observed", current)
            try:
                agents.record(places.HISTORY, shared["previous"], observed, current["now"], shared.get("previous_folders", {}))
            except OSError as e:  # a full disk costs the recap a line, not the whole page
                print(f"history: {e}", file=sys.stderr)
            folders = {}
            for room in observed["rooms"]:
                name = room["project"]
                if name in places._labels:
                    folders[name] = places._labels[name]
            # Advance both before recap so a failed recap cannot repeat a stretch or lose its folder.
            shared["previous"], shared["previous_folders"] = observed, folders
            # After record, so the total does not dip for one refresh when an agent stops.
            current["today"] = agents.recap(places.HISTORY, current["now"], observed["rooms"])
            if observed.get("status") == "fresh":
                current["tokens"] = None
                try:
                    current["tokens"] = agents.tokens(current["now"], here=True)
                except OSError as e:  # a transcript that can't be read costs the count, not the whole page
                    print(f"tokens: {e}", file=sys.stderr)
            if current.get("claudePending") and getattr(lookup[0], "seats", ()):
                current["error"] = BLOCKED if observed["status"] == "blocked" else SLOW_PROJECTS
                if current["error"] == BLOCKED and shared["state"].get("error") != BLOCKED:
                    print(f"PermissionError: Claude projects are blocked (running {sys.executable})", file=sys.stderr, flush=True)
        else:
            current = source.snapshot()
            shared["previous"], shared["previous_folders"] = current, {}
    except Exception as e:
        message = NOT_FOUND if isinstance(e, FileNotFoundError) else BLOCKED if isinstance(e, PermissionError) else UNREADABLE
        if shared["state"].get("error") != message:  # once per outage, not every 10 seconds
            kind = {agents._ClaudeNotFound: FileNotFoundError, agents._ProjectsBlocked: PermissionError}.get(type(e), type(e))
            print(f"{kind.__name__}: {e} (running {sys.executable})", file=sys.stderr, flush=True)
        with _state_lock:
            shared["state"] = {**shared["state"], "error": message}
        return
    with _state_lock:
        if real:
            agents.publish(lookup)
        shared["state"] = current


def poll():
    while True:
        refresh()
        time.sleep(POLL_SECONDS)


class Server(ThreadingHTTPServer):
    def server_bind(self):
        """Skips the standard server's lookup of this computer's name, which can take half a minute on some networks."""
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


def make_server(host, port):
    secret = key()

    def reply(path):
        """(status, headers, body) for one request path."""
        if path == ICON_ROUTE:  # no key: it shows nothing private
            return icon_response()
        name, slash, rest = path[1:].partition("/")
        if not secrets.compare_digest(name.encode(), secret.encode()):
            return not_found()
        if not slash:
            return 301, {"Location": f"/{name}/"}, b""
        if rest == "":
            return static("studio.html", "text/html; charset=utf-8")
        if rest == "state.json":
            with _state_lock:
                current = shared["state"]
            return as_json(current)
        if rest == "scan":
            return scan_page(secret, host != "127.0.0.1", port)
        found = re.fullmatch(r"agent/([^/]+)\.json", rest)
        if found:
            if source is agents:
                with _state_lock:
                    if shared["state"]["now"] is None:
                        return not_found()
            detail = source.detail(found[1])
            return as_json(detail) if detail else not_found()
        if rest in STATIC:
            return static(rest, STATIC[rest])
        return not_found()

    class Handler(BaseHTTPRequestHandler):
        timeout = 10  # seconds before an idle connection is dropped

        def do_GET(self):
            status, headers, body = reply(urlsplit(self.path).path)
            self.send_response(status)
            for k, v in {**headers, "Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff", "Content-Length": str(len(body))}.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):  # keeps the key out of the log
            pass

    return Server((host, port), Handler)


def scan_page(secret, wifi, port):
    """The page that opens after installing: a QR code and the link for other screens."""
    place = address(wifi)
    link = f"http://{place or 'localhost'}:{port}/{secret}/"
    page = (WEB / "scan.html").read_text()
    for mark, value in (("{{qr}}", qr.svg(link)), ("{{link}}", html.escape(link)), ("{{reach}}", "wifi" if wifi and place else "local")):
        page = page.replace(mark, value)
    return 200, {"Content-Type": "text/html; charset=utf-8"}, page.encode()


def static(name, kind):
    path = WEB / name
    if not path.is_file():
        return not_found()
    return 200, {"Content-Type": kind}, path.read_bytes()


def icon_response():
    return static(ICON_ROUTE[1:], "image/png")


def as_json(data):
    return 200, {"Content-Type": "application/json"}, json.dumps(data).encode()


def not_found():
    return 404, {"Content-Type": "text/plain; charset=utf-8"}, b"Not found"


def serve(host, port):
    httpd = make_server(host, port)  # bind first: a busy port must not leave the poller printing errors
    threading.Thread(target=poll, daemon=True).start()
    httpd.serve_forever()
