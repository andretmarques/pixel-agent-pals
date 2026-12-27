"""Mocked tests for the hosted Linux install fixture."""
import errno
import json
import os
import re
import subprocess
import sys
import tarfile
import time
from contextlib import contextmanager, redirect_stdout
from functools import partial
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

def test_desks(runtime):
    c, x = runtime.CASES["claude"], runtime.CASES["codex"]
    garden_desk = dict(id="claude-desk", name="Garden", family="opus")
    tide_desk = dict(id="tide", name="Tide", family="codex-sol")

    def frame(*desks):
        return dict(rooms=[dict(agents=[desk]) for desk in desks], home=[])

    garden, tide, pair = frame(garden_desk), frame(tide_desk), frame(garden_desk, tide_desk)
    matches = runtime.desk_matches
    assert matches(garden, c) and matches(tide, x)
    assert not matches(pair, c) and not matches(pair, x)
    assert matches(pair, c, x) and matches(frame(tide_desk, garden_desk), c, x)
    for bad in (garden, tide, frame(garden_desk, garden_desk), frame(garden_desk, tide_desk, tide_desk),
                frame(dict(garden_desk, family="codex-sol"), tide_desk),
                frame(dict(garden_desk, name="Tide"), dict(tide_desk, name="Garden")),
                dict(pair, home=[tide_desk])):
        assert not matches(bad, c, x)


BOTH_BANNER = b"It shows your Claude Code agents and Codex sessions."
PORT, KEY, PID = 23456, "InventedKey", 43210
LINK = f"The studio: http://localhost:{PORT}/{KEY}/\n".encode()
LIVE_CREATOR = b"10 1 S python3\n11 10 S sudo\n12 11 S timeout\n13 12 S useradd\n"


def fails(action, errors=(RuntimeError,)):
    try:
        action()
    except errors:
        return
    raise AssertionError("invalid fixture passed")


def answered(answer):
    """What two equal answers share. A used-up mock raises StopIteration, which only ever equals itself."""
    repeatable = isinstance(answer, Exception) and not isinstance(answer, StopIteration)
    return (type(answer), answer.args) if repeatable else answer


@contextmanager
def steady_records(runtime):
    """Ask the records mock 10 times at every lookup in exercise(), and once more at the end, so a mock that allows a
    fixed number of calls fails."""
    exercise = runtime.exercise

    def checked(*args):
        records, steady, last = runtime.records, [], []

        def answer(account):
            try:
                return records(account)
            except Exception as error:
                return error

        def repeated(account):
            first, *rest = [answer(account) for _ in range(10)]
            steady.append(all(answered(other) == answered(first) for other in rest))
            last[:] = [(account, first, sys.exc_info()[0] is not None)]
            if isinstance(first, Exception):
                raise first
            return first

        def once_more():  # a list that the lookups used up exactly has nothing left for this one
            for account, expected, _ in last:
                steady.append(answered(answer(account)) == answered(expected))

        failure = None
        try:
            with patch.object(runtime, "records", repeated):
                exercise(*args)
        except BaseException as error:  # exercise() keeps its first error, so a failure inside repeated() could be lost
            failure = error
            if last and last[0][2]:  # asked as the last lookup was: the retirement mock reads the error in flight
                once_more()
        if last and not last[0][2]:
            once_more()
        assert all(steady), "a records mock allows only a fixed number of lookups"
        if failure:
            raise failure

    with patch.object(runtime, "exercise", checked):
        yield


@contextmanager
def mock_claude_lookup(runtime, stub):
    exists = Path.exists
    system_paths = (Path("/opt/homebrew/bin/claude"), Path("/usr/local/bin/claude"))
    with patch.object(Path, "exists", lambda path: path not in system_paths and exists(path)), \
            patch.object(runtime.shutil, "which", side_effect=[None, str(stub)]):
        yield


def test_install_both(runtime):
    with TemporaryDirectory() as root:
        home = Path(root)
        archive = home / "source.tar.gz"
        archive.write_bytes(b"fake archive")
        data, _, unit, _ = runtime.service_paths(home)
        data.mkdir(parents=True)
        (data / "settings.json").write_text(json.dumps(dict(port=PORT, wifi=False)))
        (data / "key").write_text(KEY)
        with patch.object(Path, "home", return_value=home), patch.object(runtime, "free_port", return_value=PORT), \
                patch.object(runtime, "archive_member", return_value=b"invented script") as extract, \
                patch.object(runtime, "run") as run:
            for banner in (BOTH_BANNER, b"It shows your Codex sessions.", b"It shows your Claude Code agents.",
                           b"", BOTH_BANNER + b"\n" + BOTH_BANNER):
                (home / "install.sh").unlink(missing_ok=True)
                run.return_value = subprocess.CompletedProcess((), 0, banner + b"\n" + LINK)
                if banner == BOTH_BANNER:
                    assert runtime.install(archive, banner) == (PORT, KEY)
                    extract.assert_called_once_with(archive, "install.sh")
                    assert run.call_args.args == ("/bin/sh", str(home / "install.sh"), "--local", "--port", str(PORT))
                    assert run.call_args.kwargs["env"]["PIXEL_AGENT_PALS_SOURCE"] == archive.as_uri()
                else:
                    fails(lambda: runtime.install(archive, BOTH_BANNER))

    for fault in ("", "unit-path", "unit-root", "proc-path", "proc-root", "proc-home"):
        with TemporaryDirectory() as root:
            home = Path(root)
            _, _, unit, _ = runtime.service_paths(home)
            stub = home / ".fixture-bin/claude"
            env = dict(PATH=f"{stub.parent}:{home}/.local/bin:/usr/bin:/bin", HOME=str(home))
            path_line = f"PATH={env['PATH']}".encode()
            proc = path_line + b"\0" + f"HOME={home}".encode() + b"\0"
            if fault == "proc-path":
                proc = proc.replace(path_line, b"PATH=/usr/bin")
            if fault == "proc-root":
                proc += b"CODEX_HOME=/invented\0"
            if fault == "proc-home":
                proc = proc.replace(os.fsencode(home) + b"\0", b"/invented\0")
            read_bytes = Path.read_bytes

            def read(path):
                return proc if path == Path(f"/proc/{PID}/environ") else read_bytes(path)

            def install(archive, banner):
                assert (archive, banner) == (home / "source.tar.gz", BOTH_BANNER)
                assert stub.is_file() and os.access(stub, os.X_OK)
                assert (home / ".claude/listing.json").read_bytes() == b"[]"
                assert not list((home / ".claude/projects").iterdir()) and not list((home / ".codex").iterdir())
                assert (home / ".codex").stat().st_mode & 0o777 == 0o700
                unit.parent.mkdir(parents=True)
                body = b'Environment="' + path_line + b'"\n'
                if fault == "unit-path":
                    body = b'Environment="PATH=/usr/bin"\n'
                if fault == "unit-root":
                    body += b'Environment="CLAUDE_CONFIG_DIR=/invented"\n'
                unit.write_bytes(body)
                return PORT, KEY

            with patch.object(Path, "home", return_value=home), patch.object(Path, "read_bytes", read), \
                    patch.dict(os.environ, env, clear=True), patch.object(runtime, "command_env", env), \
                    mock_claude_lookup(runtime, stub), \
                    patch.object(runtime, "unit_properties", return_value=dict(LoadState="not-found", ActiveState="inactive")), \
                    patch.object(runtime, "install", side_effect=install), \
                    patch.object(runtime, "service", return_value=PID) as service, \
                    patch.object(runtime, "main_pid", return_value=PID), patch.object(runtime, "observe", return_value={}), \
                    patch.object(runtime, "reopen"), patch.object(runtime, "uninstall"), redirect_stdout(StringIO()) as output:
                if fault:
                    fails(lambda: runtime.fixture("both"))
                    assert output.getvalue().endswith("fail service\n"), fault
                else:
                    runtime.fixture("both")
                    service.assert_called_once_with(PORT)
                    assert "pass service " in output.getvalue()


def snapshot(now, *desks, **fields):
    rows = {
        "garden": dict(id="claude-desk", name="Garden", family="opus"),
        "tide": dict(id="tide", name="Tide", family="codex-sol"),
        "crossed": dict(id="tide", name="Garden", family="opus"),
    }
    return dict(now=now, rooms=[dict(agents=[rows[desk]]) for desk in desks], home=[], **fields)


GARDEN = dict(id="claude-desk", family="opus", message="Garden reply")
TIDE = dict(id="tide", family="codex-sol", message="The tide is rising.")
GARDEN_PATH, TIDE_PATH = "agent/claude-desk.json", "agent/tide.json"


ASSETS = {"studio.css": "text/css", "studio.js": "text/javascript", "art.js": "text/javascript"}


def asset(name):
    return b"import * as art from './art.js';" if name == "studio.js" else name.encode()


HOME_PAGE, SCAN_PAGE = b"<html>home", b"<html>{{qr}} {{link}}"
SCAN_SERVED = b"<html><svg/> http://localhost:1/key/"  # the server's fills for SCAN_PAGE
# the pages stay out of ASSETS: test_publication fetches ASSETS in order
ARCHIVE = {**{f"web/{path}": asset(path) for path in ASSETS}, "web/studio.html": HOME_PAGE, "web/scan.html": SCAN_PAGE}


def member(expected, archive, name):
    assert archive == expected, archive
    return ARCHIVE[name]  # KeyError on any other name, like getmember


def test_single_publication_clock_rollback(runtime):
    for mode, desk, detail in (("codex", "tide", TIDE), ("claude", "garden", GARDEN)):
        for stamp in (11, 10):
            with TemporaryDirectory() as root:
                home = Path(root)
                if mode == "claude":
                    claude = home / ".claude"
                    (claude / "projects").mkdir(parents=True)
                    (claude / "listing.json").write_bytes(b"[]")
                    (claude / "listing-called").write_bytes(b"called 40000\n")
                states = iter((snapshot(10), snapshot(12), snapshot(stamp, desk)))

                def fetch(port, key, path, deadline, status=200):
                    if status == 404:
                        return "application/json", b"{}"
                    if path in ("", "scan"):
                        return "text/html", HOME_PAGE if path == "" else SCAN_SERVED
                    if path in ASSETS:
                        return ASSETS[path], asset(path)
                    value = next(states) if path == "state.json" else detail
                    return "application/json", json.dumps(value).encode()

                with patch.object(Path, "home", return_value=home), patch.object(runtime, "fetch", side_effect=fetch), \
                        patch.object(runtime, "archive_member", side_effect=partial(member, home / "source.tar.gz")), \
                        patch.object(runtime, "pause"), redirect_stdout(StringIO()) as output:
                    def observe():
                        return runtime.observe(PORT, KEY, home / "source.tar.gz", (runtime.CASES[mode],))

                    if stamp == 11:
                        assert len(observe()) == 2
                    else:
                        fails(observe)
                        assert output.getvalue().endswith("fail desk\n")
                    assert next(states, None) is None


def test_publication(runtime):
    cases = (runtime.CASES["claude"], runtime.CASES["codex"])
    seed_garden, seed_tide = runtime.seed_claude, runtime.seed
    wrong = "A" + KEY[1:]
    for fault in ("", "pending", "error", "nonfinite", "malformed", "listing", "projects", "codex", "uncalled",
                  "same time", "clock rollback", "missing Garden", "state leak", "panel leak", "crossed ID",
                  "Garden draft", "earlier Tide", "wrong key", "stalled", "unserved module"):
        with TemporaryDirectory() as root:
            home = Path(root)
            claude, codex = home / ".claude", home / ".codex"
            (claude / "projects").mkdir(parents=True)
            codex.mkdir()
            (claude / "listing.json").write_bytes(b"[]" if fault != "listing" else b"[1]")
            if fault != "uncalled":
                (claude / "listing-called").write_bytes(b"called 40000\n")
            if fault == "projects":
                (claude / "projects/stray").touch()
            if fault == "codex":
                (codex / "stray").touch()

            requests = [(KEY, "", 200, "text/html", HOME_PAGE), (KEY, "scan", 200, "text/html", SCAN_SERVED)]
            requests += [(KEY, path, 200, media, asset(path)) for path, media in ASSETS.items()]

            def add(path, body, *, key=KEY, status=200):
                requests.append((key, path, status, "application/json", json.dumps(body).encode()))

            add("state.json", snapshot(None))
            first = {"pending": snapshot(1, claudePending=True), "error": snapshot(1, error="reader error"),
                     "nonfinite": snapshot(float("inf")), "malformed": dict(snapshot(1), rooms={})}
            add("state.json", first.get(fault, snapshot(1)))
            add(GARDEN_PATH, {}, status=404)
            add(TIDE_PATH, {}, status=404)
            requests.append("garden")
            add("state.json", snapshot(3 if fault == "clock rollback" else 1))
            add("state.json", snapshot(1 if fault == "same time" else 2, "garden"))
            add(GARDEN_PATH, dict(GARDEN, message="Garden draft") if fault == "Garden draft" else GARDEN)
            requests.append("tide")
            add("state.json", snapshot(2) if fault == "missing Garden" else snapshot(2, "garden"))
            pair = snapshot(3, "crossed" if fault == "crossed ID" else "garden", "tide")
            if fault == "state leak":
                pair["leak"] = "The tide is rising."
            add("state.json", pair)
            add(GARDEN_PATH, dict(GARDEN, leak="The tide is rising.") if fault == "panel leak" else GARDEN)
            add(TIDE_PATH, dict(TIDE, message="The tide is low.") if fault == "earlier Tide" else TIDE)
            for path in ("", "scan", "state.json", GARDEN_PATH, TIDE_PATH):
                add(path, {}, key=wrong, status=404)

            pending = iter(requests)

            def fetch(port, key, path, deadline, status=200):
                expected_key, expected_path, expected_status, media, body = next(pending)
                assert (port, key, path, status) == (PORT, expected_key, expected_path, expected_status)
                peer = connection.return_value
                sent = expected_status
                if (fault, path) == ("unserved module", "art.js"):
                    sent = 404
                elif fault == "wrong key" and key == wrong:
                    sent = 200
                peer.getresponse.return_value.status = sent
                peer.getresponse.return_value.headers.get_content_type.return_value = media
                peer.getresponse.return_value.read.return_value = body
                result = real_fetch(port, key, path, deadline, status)
                peer.request.assert_called_with("GET", f"/{key}/{path}")
                peer.close.assert_called()
                return result

            def seed(name, write, directory):
                assert next(pending) == name and directory == home
                return write(directory)

            real_fetch = runtime.fetch
            with patch.object(Path, "home", return_value=home), patch.object(runtime, "fetch", side_effect=fetch), \
                    patch.object(runtime.http.client, "HTTPConnection") as connection, patch.object(runtime.signal, "setitimer"), \
                    patch.object(runtime, "archive_member", side_effect=partial(member, home / "source.tar.gz")), \
                    patch.object(runtime, "seed_claude", side_effect=lambda home: seed("garden", seed_garden, home)), \
                    patch.object(runtime, "seed", side_effect=lambda home: seed("tide", seed_tide, home)), \
                    patch.object(runtime, "pause", side_effect=TimeoutError if fault == "stalled" else None), \
                    redirect_stdout(StringIO()) as output:
                def observe():
                    return runtime.observe(PORT, KEY, home / "source.tar.gz", cases)

                if fault:
                    fails(observe, (RuntimeError, ValueError, TimeoutError))
                    last = output.getvalue().splitlines()[-1]
                    assert last.startswith("fail assets" if fault == "unserved module" else "fail ")
                else:
                    inputs = observe()
                    assert len(inputs) == 4 and all(path.read_bytes() == body for path, body in inputs.items())
                    assert next(pending, None) is None
                    assert [line.split()[1] for line in output.getvalue().splitlines()] == [
                        "assets", "empty", "desk", "reply", "denials"]


def test_assets_follow_imports(runtime):
    web = Path(runtime.__file__).resolve().parents[1] / "web"
    pages = {"studio.html", "scan.html"}
    real = {name: (web / name).read_bytes() for name in ["studio.css", *pages, *(path.name for path in web.glob("*.js"))]}
    forms = {"studio.css": b"b {}", **{name: b"// x" for name in ("b.js", "c.js", "d.js", "e.js", "f.js", "g.js", "s.js")}}
    forms["studio.html"] = b"<html>home"
    forms["a.js"] = b"import './studio.js';\nimport { f } from './f.js';\n"
    forms["studio.js"] = (b"import * as a from './a.js';\nimport {\n  b,\n} from \"./b.js\";\nimport './c.js';\n"
                          b"export { d } from './d.js';\nconst e = await import('./e.js');\nimport('./a.js');\n"
                          b"const g = await import(`./g.js`);\nimport x from 'https://x/y.js';\n")
    forms["scan.html"] = b"<script type=\"module\">\n  import { s } from './s.js';\n</script>\n<p>{{link}}</p>\n"

    def media(name):
        return "text/css" if name.endswith(".css") else "text/javascript"

    def check(files, unserved=None, left_out=None, served=None):
        fetched = []

        def fetch(port, key, path, deadline, status=200):
            fetched.append(path)
            runtime.require(path != unserved)
            if served and path in served:
                return served[path]
            if path == "scan":
                return "text/html", re.sub(rb"\{\{\w+\}\}", b"<svg>\n</svg>", files["scan.html"])
            if path == "":
                return "text/html", files["studio.html"]
            return media(path), files[path]

        with TemporaryDirectory() as root:
            folder, archive = Path(root) / "web", Path(root) / "source.tar.gz"
            folder.mkdir()
            for name, body in files.items():
                if name != left_out:
                    (folder / name).write_bytes(body)
            with tarfile.open(archive, "w:gz") as target:
                target.add(folder, arcname=runtime.PREFIX + "web")
            run = lambda: runtime.assets(PORT, KEY, archive, time.monotonic() + 12)
            with patch.object(runtime, "fetch", side_effect=fetch):
                if unserved is not None or left_out or served:
                    fails(run, (KeyError,) if left_out else (RuntimeError,))
                    assert left_out not in fetched
                else:
                    run()
                    assert fetched[:2] == ["", "scan"] and len(fetched) == len(set(fetched))
                    assert set(fetched[2:]) == set(files) - pages, fetched

    for files in (real, forms):
        check(files)
        modules = sorted(set(files) - pages)
        filled = re.sub(rb"\{\{\w+\}\}", b"x", files["scan.html"])
        right = {**files, "": files["studio.html"], "scan": filled}
        for name in ("", "scan", *modules):
            check(files, unserved=name)
            check(files, served={name: ("text/plain", right[name])})  # the right bytes as the wrong media type
        for name in modules:
            check(files, served={name: (media(name), files[name] + b"\n")})  # bytes that differ from the archive
        check(files, served={"": ("text/html", files["studio.html"][:-1])})  # a truncated home page
        for body in (filled[:-3], b"<html>wrong page", b"\xff"):
            check(files, served={"scan": ("text/html", body)})  # a truncated or wrong scan page
    for name in ("f.js", "s.js"):
        check(forms, left_out=name)


def test_scan_page(runtime):
    page = b"<html>{{qr}}<p>{{link}}</p>\n"
    for body in (b"<html><svg>\n</svg><p>http://a/</p>\n", b"<html>x<p>y</p>\nz</p>\n", b"<html>x<p>y<p></p>\n",
                 b"<html><p>x<p>y</p>\n"):
        runtime.check_scan(page, body)  # a fill may hold a newline or repeat page text
    for body in (b"<html>x<p>y</p>", b"<HTML>x<p>y</p>\n", b"<html>xy</p>\n", b"<html>x</p>\ny<p>", b"<html><p>y</p>\n",
                 b"<html>x<p></p>\n", b"<html>{{qr}}<p>y</p>\n", b"<html>x<p>{{link}}</p>\n", b"<html>x<p>y</p>\nzz",
                 b"<html>xxxxx</p>\n"):
        fails(lambda: runtime.check_scan(page, body))
    two = b"<html>{{a}}<p>{{b}}<q>{{c}}</html>"
    runtime.check_scan(two, b"<html>x<p>y<q>z</html>")
    runtime.check_scan(two, b"<html>x<q>y<p>z<q>w</html>")  # the first fill repeats a later part
    fails(lambda: runtime.check_scan(two, b"<html>x<q>y<p>z</html>"))  # the middle parts in the wrong order
    runtime.check_scan(b"<html></html>", b"<html></html>")  # a page with nothing to fill is served as it is
    fails(lambda: runtime.check_scan(b"<html></html>", b"<html>x</html>"))
    start = time.process_time()
    repeated = b"<html>" + b"x<p>" * 32000  # the start and end are right, so only the search for <q> or the last fill fails
    fails(lambda: runtime.check_scan(two, repeated + b"</html>"))
    fails(lambda: runtime.check_scan(two, repeated + b"<q></html>"))
    assert time.process_time() - start < 1
    start = time.process_time()
    part = b"x" * 1500 + b"<q>" + b"x" * 1500  # every place in the body matches half of it: the slow case for find on 3.9
    fails(lambda: runtime.check_scan(b"<html>{{a}}" + part + b"{{b}}</html>", b"<html>" + b"x" * 128000 + b"</html>"))
    assert time.process_time() - start < 1, "a long part"


def test_reopen_both(runtime):
    cases = (runtime.CASES["claude"], runtime.CASES["codex"])
    for fault in ("listener", "", "desk", "message", "pid", "environment", "port", "key", "regression", "stall", "root"):
        with TemporaryDirectory() as root:
            home = Path(root)
            data, cli, _, _ = runtime.service_paths(home)
            data.mkdir(parents=True)
            saved, key_file = data / "settings.json", data / "key"
            saved.write_text(json.dumps(dict(port=PORT, wifi=False)))
            key_file.write_text(KEY)
            before = b"PATH=/invented\0HOME=/invented\0"
            environments = iter((before, b"PATH=/drift\0" if fault == "environment" else before))
            read_bytes = Path.read_bytes

            def read(path):
                return next(environments) if path == Path(f"/proc/{PID}/environ") else read_bytes(path)

            def open_cli(*argv, env):
                assert argv == (str(cli),)
                for name, leaf in (("CODEX_HOME", "absent-codex"), ("CLAUDE_CONFIG_DIR", "absent-claude")):
                    assert env[name] == str(home / leaf) and not Path(env[name]).exists()
                return subprocess.CompletedProcess((), 0, LINK)

            samples = [
                snapshot(3, "garden", "tide"),
                snapshot(2 if fault == "regression" else 3, "garden", *(("tide",) if fault != "desk" else ())),
                snapshot(3 if fault == "stall" else 4, "garden", "tide"),
            ]
            paths = []
            sample = 0

            def fetch(port, key, path, deadline):
                nonlocal sample
                assert (port, key) == (PORT, KEY)
                paths.append(path)
                if path == "state.json":
                    value = samples[sample]
                    sample += 1
                    if sample == 3:
                        if fault == "port":
                            saved.write_text(json.dumps(dict(port=PORT + 1, wifi=False)))
                        if fault == "key":
                            key_file.write_text("OtherInventedKey")
                        if fault == "root":
                            (home / "absent-codex").mkdir()
                else:
                    value = {GARDEN_PATH: GARDEN, TIDE_PATH: TIDE}[path]
                    if fault == "message" and sample == 2 and path == TIDE_PATH:
                        value = dict(TIDE, message="The tide is low.")
                return "application/json", json.dumps(value).encode()

            with patch.object(Path, "home", return_value=home), patch.object(Path, "read_bytes", read), \
                    patch.object(runtime, "run", side_effect=open_cli), patch.object(runtime, "fetch", side_effect=fetch), \
                    patch.object(runtime, "main_pid", side_effect=[PID, PID + (fault == "pid"), PID, PID]), \
                    patch.object(runtime, "listening", return_value=fault != "listener") as listening, \
                    patch.object(runtime, "pause", side_effect=[None, None, TimeoutError]):
                if fault:
                    fails(lambda: runtime.reopen(PORT, KEY, PID, cases), (RuntimeError, ValueError, TimeoutError))
                else:
                    runtime.reopen(PORT, KEY, PID, cases)
                    assert not (home / "absent-codex").exists() and not (home / "absent-claude").exists()
                if fault in ("", "listener"):
                    assert paths == ["state.json", GARDEN_PATH, TIDE_PATH] * 3
                    listening.assert_called_once_with(PID, PORT)


def test_cleanup_both(runtime):
    response = subprocess.CompletedProcess((), 0, b"")
    for fault in ("", "stub", "listing", "transcript", "index", "rollout", "listener", "active", "path", "process"):
        with TemporaryDirectory() as root:
            home = Path(root)
            data, cli, unit, wants = runtime.service_paths(home)
            env = {"HOME": str(home), "PATH": f"{home}/.fixture-bin:{home}/.local/bin:/usr/bin:/bin"}
            stub = home / ".fixture-bin/claude"
            proc = Path(f"/proc/{PID}")
            wanted = (cli, unit, wants, data / "run", data / "app", data / "key", data / "settings.json")
            def install(*_):
                for path in wanted:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.touch()
                unit.write_text(f'Environment="PATH={env["PATH"]}"\n')
                return PORT, KEY

            read_bytes = Path.read_bytes
            expected = {}

            def read(path):
                if path == proc / "environ":
                    return b"\0".join(f"{key}={value}".encode() for key, value in env.items())
                return read_bytes(path)

            def observe(port, key, archive, cases):
                assert (port, key, archive) == (PORT, KEY, home / "source.tar.gz")
                assert tuple(case.sid for case in cases) == ("claude-desk", "tide")
                expected[stub] = stub.read_bytes()
                sources = {**runtime.seed_claude(home), **runtime.seed(home)}
                expected.update(sources)
                return sources

            def present(path):
                if path == proc:
                    return fault == "process"
                return path.exists()

            def run(*argv, **options):
                assert argv == (str(cli), "uninstall") and not options
                paths = {
                    "stub": stub, "listing": home / ".claude/listing.json",
                    "transcript": next((home / ".claude/projects").rglob("*.jsonl")),
                    "index": home / ".codex/session_index.jsonl",
                    "rollout": next((home / ".codex/sessions").rglob("*.jsonl")),
                }
                assert set(paths.values()) == expected.keys()
                for path in wanted:
                    if path != cli or fault != "path":
                        path.unlink()
                if fault in paths:
                    paths[fault].write_bytes(b"corrupted")
                return response

            record = SimpleNamespace(pw_dir=str(home), pw_uid=os.getuid())
            with patch.object(Path, "home", return_value=home), patch.object(Path, "read_bytes", read), \
                    patch.dict(os.environ, env, clear=True), patch.object(runtime, "command_env", env), \
                    mock_claude_lookup(runtime, stub), \
                    patch.object(runtime, "unit_properties", side_effect=[
                        dict(LoadState="not-found", ActiveState="inactive"),
                        dict(ActiveState="active" if fault == "active" else "inactive")]), \
                    patch.object(runtime, "install", side_effect=install), patch.object(runtime, "service", return_value=PID), \
                    patch.object(runtime, "main_pid", return_value=PID), patch.object(runtime, "observe", side_effect=observe), \
                    patch.object(runtime, "reopen"), patch.object(runtime, "uninstall", wraps=runtime.uninstall) as uninstall, \
                    patch.object(runtime, "present", side_effect=present), patch.object(runtime, "run", side_effect=run), \
                    patch.object(runtime.pwd, "getpwuid", return_value=record), patch.object(runtime, "pause", side_effect=TimeoutError), \
                    patch.object(runtime, "connect_result", return_value=0 if fault == "listener" else errno.ECONNREFUSED), \
                    redirect_stdout(StringIO()) as output:
                if fault:
                    fails(lambda: runtime.fixture("both"), (RuntimeError, TimeoutError))
                    assert output.getvalue().endswith("fail uninstall\n"), fault
                else:
                    runtime.fixture("both")
                    assert "pass uninstall " in output.getvalue()
                uninstall.assert_called_once_with(PORT, PID, expected)

    account = runtime.Account("pals0123456789ab", 28765, Path("/home/pals0123456789ab"))
    for error in (RuntimeError("private-child-marker"), KeyboardInterrupt("private-signal-marker")):
        with patch.object(runtime, "provision") as provision, patch.object(runtime, "lookup", return_value=account), \
                patch.object(runtime, "records", side_effect=lambda _: (account, account) if provision.called else (None, None)), \
                patch.object(runtime, "start_manager"), patch.object(runtime, "run_fixture", side_effect=error), \
                patch.object(runtime, "retire") as retire, redirect_stdout(StringIO()) as output:
            try:
                runtime.exercise(account, b"archive", "both")
            except type(error) as seen:
                assert seen is error
            else:
                raise AssertionError("fixture failure did not propagate")
        retire.assert_called_once_with(account)
        assert runtime.interrupt_deferred is False
        assert re.fullmatch(r"pass provision [\d.]+s\npass manager [\d.]+s\nfail fixture\npass retirement [\d.]+s\n", output.getvalue())
    test_retirement_condition(runtime, account)


def test_broken_output(runtime):
    """A line that reports a failure cannot replace the error, also when nothing can be printed."""
    cause, failure = LookupError("first cause"), OSError("private-run-marker")

    def fail(*_, **__):
        sys.stdout = broken or sys.stdout  # redirect_stdout puts the real one back
        try:
            raise cause
        except LookupError:
            raise failure

    def staged():
        with runtime.stage("provision"):
            fail()

    def mixed():
        with patch.object(runtime, "run", side_effect=fail), patch.dict(os.environ, {"EXPECTED_SHA": "a" * 40}):
            runtime.run_mixed(None, "digest")

    def child(code=1, stdout=b"pass install 0.100s\nfail service\n", labels=("install", "service")):
        sys.stdout = broken or sys.stdout
        runtime.workers()["timings"](runtime, subprocess.CompletedProcess((), code, stdout, b"private-marker"), labels, progress=True)

    def whole():
        with patch.object(runtime.signal, "signal"), patch.object(runtime, "preflight", return_value=b"archive"), \
                patch.object(runtime, "reserve"), patch.object(runtime, "exercise", side_effect=fail), \
                patch.object(sys, "argv", ["check.py"]), patch.dict(os.environ, {"INSTALL_MODE": "both"}):
            return runtime.main()

    pipe, closed = Mock(**{"write.side_effect": BrokenPipeError("broken output")}), StringIO()
    closed.close()
    unflushed = Mock(**{"flush.side_effect": BrokenPipeError("broken output")})  # takes the write, loses it at flush
    for action, before, last in ((staged, "", "fail provision\n"), (mixed, "", "fail mixed\n"),
                                 (child, "", "pass install 0.100s\nfail service\n"),
                                 (whole, r"pass preflight [\d.]+s\n", "fail check\n")):
        for broken in (pipe, closed, unflushed) if action is whole else (None, pipe, closed, unflushed):  # main() returns when output works
            with redirect_stdout(StringIO()) as output:
                try:
                    action()
                except Exception as seen:
                    if action is child:
                        assert type(seen) is RuntimeError and not seen.args, repr(seen)  # the child's stderr stays out
                    else:
                        assert seen is failure and seen.__context__ is cause, repr(seen)
                else:
                    raise AssertionError("the run's error is lost")
            assert re.fullmatch(before + ("" if broken else last), output.getvalue()), output.getvalue()
    broken = None
    with redirect_stdout(StringIO()) as output:
        assert whole() == 1
    assert re.fullmatch(r"pass preflight [\d.]+s\nfail check\n", output.getvalue()), output.getvalue()
    for broken in (pipe, closed):  # the child passed: a broken output is the first error, so it shows
        with redirect_stdout(StringIO()):
            fails(lambda: child(0, b"pass install 0.100s\n", ("install",)), (BrokenPipeError, ValueError))


def test_retirement_condition(runtime, account):
    """A failed provision, with the account's records in every state before and after it."""
    record = SimpleNamespace(pw_name=account.name, pw_uid=account.uid, pw_dir=str(account.home))
    absent, written, half_name, half_uid = (None, None), (record, record), (record, None), (None, record)
    failed, unread = RuntimeError("private-provision-marker"), OSError("private-records-marker")
    for before, after, expected, removed, lines in (
        (absent, written, failed, True, r"fail provision\npass retirement [\d.]+s\n"),
        (absent, absent, failed, False, "fail provision\n"),
        (written, written, failed, False, "fail provision\n"),  # it was there before: not ours to retire
        (absent, half_name, failed, False, "fail provision\nfail retirement\n"),
        (absent, half_uid, failed, False, "fail provision\nfail retirement\n"),
        (unread, unread, unread, False, ""),
        (unread, written, unread, False, ""),  # nothing is known about before: not ours to retire
        (absent, unread, failed, False, "fail provision\nfail retirement lookup\n"),
    ):
        def records(_):
            state = after if provision.called or sys.exc_info()[0] else before  # in flight: the first lookup raised
            if state is unread:
                raise unread
            return state

        with patch.object(runtime, "provision", side_effect=failed) as provision, patch.object(runtime, "records", side_effect=records), \
                patch.object(runtime, "home_present", return_value=True), patch.object(runtime, "stop_manager"), \
                patch.object(runtime, "remove_account") as remove, redirect_stdout(StringIO()) as output:
            try:
                runtime.exercise(account, b"archive", "both")
            except (RuntimeError, OSError) as seen:
                assert seen is expected, seen
            else:
                raise AssertionError("failure did not propagate")
        assert remove.call_count == removed and runtime.interrupt_deferred is False
        assert re.fullmatch(lines, output.getvalue()), output.getvalue()

    def unreadable_after_fixture(_):
        if fixture.called:
            sys.stdout = broken or sys.stdout  # only the last line meets it; redirect_stdout puts the real one back
            raise unread
        return absent

    pipe, closed = Mock(**{"write.side_effect": BrokenPipeError("broken output")}), StringIO()
    closed.close()
    # everything passed, then the records cannot be read: the account may still be there, so the run must fail with that error
    for broken, last in ((None, "fail retirement lookup\n"), (pipe, ""), (closed, "")):
        with patch.object(runtime, "provision"), patch.object(runtime, "lookup", return_value=account), \
                patch.object(runtime, "start_manager"), patch.object(runtime, "run_fixture") as fixture, \
                patch.object(runtime, "records", side_effect=unreadable_after_fixture), \
                patch.object(runtime, "retire") as retire, redirect_stdout(StringIO()) as output:
            try:
                runtime.exercise(account, b"archive", "both")
            except Exception as seen:
                assert seen is unread, repr(seen)
            else:
                raise AssertionError("an unreadable final lookup passed")
        assert not retire.called and runtime.interrupt_deferred is False
        assert re.fullmatch(r"pass provision [\d.]+s\npass manager [\d.]+s\npass fixture [\d.]+s\n" + last, output.getvalue()), output.getvalue()


def test_closed_output(runtime):
    """A shell's >&- leaves sys.stdout None, where print() does nothing: the run's error must reach standard error."""
    command = 'exec "$0" -IB "$1" >&-'  # with no INSTALL_MODE the check stops before it reads or changes the machine
    result = subprocess.run(["/bin/sh", "-c", command, sys.executable, runtime.__file__], env={}, stderr=subprocess.PIPE, timeout=60)
    assert result.returncode == 1, result
    assert result.stderr.startswith(b"Traceback ") and result.stderr.endswith(b"\nRuntimeError\n"), result


def run(runtime):
    test_desks(runtime)
    test_install_both(runtime)
    test_single_publication_clock_rollback(runtime)
    test_publication(runtime)
    test_assets_follow_imports(runtime)
    test_scan_page(runtime)
    test_reopen_both(runtime)
    test_cleanup_both(runtime)
    test_broken_output(runtime)
    test_closed_output(runtime)
    print("ok")
