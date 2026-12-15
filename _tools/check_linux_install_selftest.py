"""Mocked tests for the hosted Linux install fixture."""
import errno
import json
import os
import re
import subprocess
import sys
import time
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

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


def test_modes(runtime):
    modes = {"codex": "--fixture", "claude": "--claude", "both": "--both"}
    assert runtime.FIXTURE_SWITCHES == modes
    account = runtime.Account("pals0123456789ab", 28765, Path("/home/pals0123456789ab"))
    record = SimpleNamespace(pw_name=account.name, pw_dir=str(account.home))
    with patch.object(runtime.signal, "signal"), patch.object(runtime, "reserve", return_value=account) as reserve, \
            patch.object(runtime, "preflight", return_value=b"archive") as preflight, \
            patch.object(runtime, "exercise") as exercise, redirect_stdout(StringIO()):
        for env in ({}, {"INSTALL_MODE": ""}, {"INSTALL_MODE": "mixed"}, {"INSTALL_MODE": "unknown"}):
            with patch.dict(os.environ, env, clear=True), patch.object(sys, "argv", ["check.py"]):
                assert runtime.main() == 1
        reserve.assert_not_called()
        preflight.assert_not_called()
        exercise.assert_not_called()
        with patch.dict(os.environ, {"INSTALL_MODE": "both"}, clear=True), patch.object(sys, "argv", ["check.py"]):
            assert runtime.main() == 0
        exercise.assert_called_once_with(account, b"archive", "both")

    for mode, switch in (*modes.items(), ("both", "--unknown")):
        env = runtime.fixture_env(account, mode)
        expected = f"{account.home}/.local/bin:/usr/bin:/bin"
        if mode != "codex":
            expected = f"{account.home}/.fixture-bin:{expected}"
        assert env["PATH"] == expected
        with patch.object(sys, "argv", ["check.py", switch, str(account.uid)]), \
                patch.object(sys, "platform", "linux"), patch.dict(os.environ, env, clear=True), \
                patch.object(os, "getuid", return_value=account.uid), patch.object(os, "geteuid", return_value=account.uid), \
                patch.object(runtime.pwd, "getpwuid", return_value=record), patch.object(os, "chdir"), \
                patch.object(runtime.signal, "signal"), patch.object(runtime, "command_env", {}), \
                patch.object(runtime, "fixture") as fixture, redirect_stdout(StringIO()):
            assert runtime.main() == int(switch == "--unknown")
        if switch == "--unknown":
            fixture.assert_not_called()
            continue
        fixture.assert_called_once_with(mode)
        stages = b"".join(f"pass {stage} 0.001s\n".encode() for stage in runtime.FIXTURE_STAGES)
        with patch.object(runtime, "write_fixture") as write, patch.object(runtime, "lookup", return_value=account), \
                patch.object(runtime, "run", return_value=subprocess.CompletedProcess((), 0, stages)) as run, \
                redirect_stdout(StringIO()) as output:
            runtime.run_fixture(account, b"archive", mode)
        assert [call.args[1] for call in write.call_args_list] == ["check.py", "source.tar.gz"]
        assert run.call_args.args[-5:] == (runtime.PYTHON, "-IB", str(account.home / "check.py"), switch, str(account.uid))
        assert f"PATH={expected}" in run.call_args.args
        assert output.getvalue().encode() == stages

        with patch.object(runtime, "provision"), patch.object(runtime, "start_manager"), \
                patch.object(runtime, "lookup", return_value=account), patch.object(runtime, "retire"), \
                patch.object(runtime, "run_fixture") as run_fixture, patch.object(runtime, "run_mixed") as mixed, \
                redirect_stdout(StringIO()):
            runtime.exercise(account, b"archive", mode)
        run_fixture.assert_called_once_with(account, b"archive", mode)
        assert mixed.call_count == int(mode == "codex")


BOTH_BANNER = b"It shows your Claude Code agents and Codex sessions."
PORT, KEY, PID = 23456, "InventedKey", 43210
LINK = f"The studio: http://localhost:{PORT}/{KEY}/\n".encode()


def fails(action, errors=(RuntimeError,)):
    try:
        action()
    except errors:
        return
    raise AssertionError("invalid fixture passed")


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


def test_single_publication_clock_rollback(runtime):
    assets = {"studio.css": "text/css", "studio.js": "text/javascript", "art.js": "text/javascript"}
    for mode, desk, detail in (("codex", "tide", TIDE), ("claude", "garden", GARDEN)):
        for stamp in (11, 10):
            with TemporaryDirectory() as root:
                home = Path(root)
                if mode == "claude":
                    claude = home / ".claude"
                    (claude / "projects").mkdir(parents=True)
                    (claude / "listing.json").write_bytes(b"[]")
                    (claude / "listing-called").write_bytes(b"called\n")
                states = iter((snapshot(10), snapshot(12), snapshot(stamp, desk)))

                def fetch(port, key, path, deadline, status=200):
                    if status == 404:
                        return "application/json", b"{}"
                    if path in ("", "scan"):
                        return "text/html", b"<html>"
                    if path in assets:
                        return assets[path], path.encode()
                    value = next(states) if path == "state.json" else detail
                    return "application/json", json.dumps(value).encode()

                with patch.object(Path, "home", return_value=home), patch.object(runtime, "fetch", side_effect=fetch), \
                        patch.object(runtime, "archive_member", side_effect=lambda _, name: Path(name).name.encode()), \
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
                  "Garden draft", "earlier Tide", "wrong key", "stalled"):
        with TemporaryDirectory() as root:
            home = Path(root)
            claude, codex = home / ".claude", home / ".codex"
            (claude / "projects").mkdir(parents=True)
            codex.mkdir()
            (claude / "listing.json").write_bytes(b"[]" if fault != "listing" else b"[1]")
            if fault != "uncalled":
                (claude / "listing-called").write_bytes(b"called\n")
            if fault == "projects":
                (claude / "projects/stray").touch()
            if fault == "codex":
                (codex / "stray").touch()

            assets = {"studio.css": "text/css", "studio.js": "text/javascript", "art.js": "text/javascript"}
            requests = [(KEY, path, 200, "text/html", b"<html>") for path in ("", "scan")]
            requests += [(KEY, path, 200, media, path.encode()) for path, media in assets.items()]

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
                peer.getresponse.return_value.status = 200 if fault == "wrong key" and key == wrong else expected_status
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
                    patch.object(runtime, "archive_member", side_effect=lambda _, name: Path(name).name.encode()), \
                    patch.object(runtime, "seed_claude", side_effect=lambda home: seed("garden", seed_garden, home)), \
                    patch.object(runtime, "seed", side_effect=lambda home: seed("tide", seed_tide, home)), \
                    patch.object(runtime, "pause", side_effect=TimeoutError if fault == "stalled" else None), \
                    redirect_stdout(StringIO()) as output:
                def observe():
                    return runtime.observe(PORT, KEY, home / "source.tar.gz", cases)

                if fault:
                    fails(observe, (RuntimeError, ValueError, TimeoutError))
                    assert output.getvalue().splitlines()[-1].startswith("fail ")
                else:
                    inputs = observe()
                    assert len(inputs) == 4 and all(path.read_bytes() == body for path, body in inputs.items())
                    assert next(pending, None) is None
                    assert [line.split()[1] for line in output.getvalue().splitlines()] == [
                        "assets", "empty", "desk", "reply", "denials"]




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
        with patch.object(runtime, "provision"), patch.object(runtime, "lookup", return_value=account), \
                patch.object(runtime, "start_manager"), patch.object(runtime, "run_fixture", side_effect=error), \
                patch.object(runtime, "retire") as retire, redirect_stdout(StringIO()) as output:
            try:
                runtime.exercise(account, b"archive", "both")
            except type(error) as seen:
                assert seen is error
            else:
                raise AssertionError("fixture failure did not propagate")
        retire.assert_called_once_with(account)
        assert re.fullmatch(r"pass provision .*s\npass manager .*s\nfail fixture\npass retirement .*s\n", output.getvalue())


def run(runtime):
    Account = runtime.Account
    creator_diagnostic = runtime.creator_diagnostic
    exercise = runtime.exercise
    run = runtime.run

    with TemporaryDirectory() as root:
        passwd_path = Path(root) / "private-passwd"
        home = Path(root) / "private-home"
        fixture = Account("private-name", os.getuid(), home)
        row = f"{fixture.name}:x:{fixture.uid}:100:private-gecos:{home}:/bin/sh\n"
        observed = {}
        for case, content in (
            ("empty", ""), ("missing home", row), ("malformed", "bad:private-passwd\n"),
        ):
            passwd_path.write_text(content)
            observed[case] = creator_diagnostic(fixture, passwd_path)
        passwd_path.write_text(row)
        home.touch()
        observed["non-directory home"] = creator_diagnostic(fixture, passwd_path)
        home.unlink()
        home.mkdir()
        for case, content in (
            ("complete", row),
            ("wrong name", row.replace(fixture.name, "other-name")),
            ("wrong uid", row.replace(f":{fixture.uid}:", f":{fixture.uid + 1}:", 1)),
            ("invalid gid", row.replace(":100:", ":users:", 1)),
            ("out-of-range gid", row.replace(":100:", ":4294967296:", 1)),
            ("out-of-range uid", row.replace(f":{fixture.uid}:", ":4294967296:", 1)),
            ("wrong home field", row.replace(str(home), str(home / "other"))),
            ("duplicate", row * 2),
            ("conflicting name", row + row.replace(f":{fixture.uid}:", f":{fixture.uid + 1}:", 1)),
            ("conflicting uid", row + row.replace(fixture.name, "other-name")),
            ("orphan home", ""),
        ):
            passwd_path.write_text(content)
            observed[case] = creator_diagnostic(fixture, passwd_path)
        other_owner = Account(fixture.name, fixture.uid + 1, home)
        passwd_path.write_text(row.replace(f":{fixture.uid}:", f":{other_owner.uid}:", 1))
        observed["wrong owner"] = creator_diagnostic(other_owner, passwd_path)
        observed["read error"] = creator_diagnostic(fixture, home)
        expected = {case: "mismatch" for case in observed}
        expected.update(empty="absent", complete="complete", malformed="unavailable",
                        **{"invalid gid": "unavailable", "out-of-range gid": "unavailable",
                           "out-of-range uid": "unavailable"})
        expected["read error"] = "unavailable"
        assert observed == expected, {case: (value, expected[case]) for case, value in observed.items()
                                      if value != expected[case]}

    account = Account("pals0123456789ab", 28765, Path("/home/pals0123456789ab"))
    for status, label in ((123, ""), (125, ""), (124, "absent"), (124, "complete"),
                          (124, "mismatch"), (124, "unavailable"), (0, ""), (None, "")):
        output = StringIO()
        creator = subprocess.CompletedProcess((), status, b"creator stdout", b"creator stderr")
        outer_timeout = subprocess.TimeoutExpired((), 65) if status is None else None
        with patch(runtime.__name__ + ".admin", return_value=creator, side_effect=outer_timeout) as sudo, \
                patch(runtime.__name__ + ".records", return_value=(None, None)), \
                patch(runtime.__name__ + ".present", return_value=False), \
                patch(runtime.__name__ + ".manager_state", return_value=b"inactive\n"), \
                patch(runtime.__name__ + ".lookup", return_value=account) as check_account, \
                patch(runtime.__name__ + ".start_manager"), patch(runtime.__name__ + ".run_fixture"), \
                patch(runtime.__name__ + ".stop_manager") as stop, patch(runtime.__name__ + ".remove_account") as remove, \
                patch(runtime.__name__ + ".run", return_value=subprocess.CompletedProcess((), 0, (label + "\n").encode())) as child, \
                redirect_stdout(output), redirect_stderr(output):
            try:
                exercise(account, b"", "claude")
            except subprocess.CalledProcessError as error:
                assert error.returncode == status
            except subprocess.TimeoutExpired as error:
                assert error is outer_timeout
            else:
                assert status == 0, "creator failure did not propagate"
        assert sudo.call_args.args[:5] == (
            "/usr/bin/timeout", "--foreground", "--kill-after=1s", "60s", "/usr/sbin/useradd")
        assert sudo.call_args.kwargs == {"timeout": 65, "check": False}
        if status == 0:
            stop.assert_called_once_with(account)
            remove.assert_called_once_with(account)
            assert check_account.call_args.kwargs == {"home_required": False}
            assert re.fullmatch(r"pass provision .*s\npass manager .*s\npass fixture .*s\npass retirement .*s\n",
                                output.getvalue())
        else:
            check_account.assert_not_called()
            stop.assert_not_called()
            remove.assert_not_called()
            expected = {123: "", 124: f"creator diagnostic {label}\nfail creator-timeout\n",
                        125: "fail creator-unconfirmed\n", None: "fail creator-unconfirmed\n"}
            assert output.getvalue() == expected[status] + "fail provision\n", (status, output.getvalue())
        assert child.call_count == (status == 124)
    with patch(runtime.__name__ + ".run", return_value=subprocess.CompletedProcess((), 0, b"absent\n", b"")) as runner:
        assert creator_diagnostic(account) == "absent"
    assert runner.call_args.kwargs["timeout"] == 1
    real_run = run
    for case, code in (
        ("timeout", "import time; time.sleep(3)"),
        ("child error", "print('complete'); raise SystemExit(7)"),
        ("invalid output", "print('complete\\nprivate-child-marker')"),
    ):
        def controlled_child(*argv, **options):
            return real_run(sys.executable, "-IB", "-c", code, **options)

        started = time.monotonic()
        with patch(runtime.__name__ + ".run", side_effect=controlled_child):
            assert creator_diagnostic(account) == "unavailable", case
        assert time.monotonic() - started < 2.5, case
    test_desks(runtime)
    test_modes(runtime)
    test_install_both(runtime)
    test_single_publication_clock_rollback(runtime)
    test_publication(runtime)
    test_reopen_both(runtime)
    test_cleanup_both(runtime)
    print("ok")
