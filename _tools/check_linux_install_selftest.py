"""Mocked tests for the hosted Linux install fixture."""
import dis
import errno
import json
import os
import re
import stat
import subprocess
import sys
import threading
import time
from contextlib import ExitStack, contextmanager, redirect_stderr, redirect_stdout
from io import StringIO
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp
from types import SimpleNamespace
from unittest.mock import call, patch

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


def test_creator_sample(runtime):
    account = runtime.Account("synthetic", 28765, Path("/synthetic-home"))
    root = b"10 1 S python3\n"
    wrappers = b"11 10 S sudo\n12 11 S timeout\n"
    creator = b"13 12 S useradd\n"
    tree = root + wrappers + creator
    foreign = b"90 1 S sudo\n91 90 S timeout\n92 91 S useradd\n93 92 S private-foreign-child\n"
    child = b"14 13 S private-child\n"
    states = ((b"R", "running"), (b"S", "sleeping"), (b"D", "uninterruptible"))
    for label, rows in (
        *((f"{prefix} {label} phase absent", tree.replace(b"S useradd", state + b" useradd") + extra)
          for state, label in states for prefix, extra in (("live", b""), ("child", child))),
        ("exited phase complete", tree.replace(b"S useradd", b"Z useradd") + foreign),
        ("exited phase complete", tree.replace(b"S useradd", b"Z useradd <defunct>") + b"14 13 S private-child\n"),
        ("child sleeping phase absent", tree + b"14 13 S private-child\n15 14 S private-grandchild\n" + foreign),
        ("child uninterruptible phase absent", tree.replace(b"S useradd", b"D useradd") + b"14 13 S private-child\n"),
        ("live sleeping phase absent", tree + foreign + b"14 12 S private-timeout-child\n15 14 S private-grandchild\n"),
        ("live running phase absent", tree.replace(b"S useradd", b"R useradd")),
        ("live sleeping phase absent", root + b"11 10 S sudo-rs\n14 11 S sudo-rs\n12 14 S coreutils\n" + creator),
        ("unavailable", b""),
        ("unavailable", root + foreign),
        ("unavailable", wrappers + creator),
        ("unavailable", root + wrappers),
        ("unavailable", tree.replace(b"12 11", b"12 20")),
        ("unavailable", tree.replace(b"11 10", b"11 12")),
        ("unavailable", tree.replace(b"10 1 S python3", b"10 13 S python3")),
        ("unavailable", root + b"11 10 S sudo\n14 11 S sudo\n15 14 S sudo\n12 15 S timeout\n" + creator),
        ("unavailable", tree.replace(b"12 11 S timeout", b"12 11 S other")),
        ("unavailable", tree.replace(b"S useradd", b"T useradd")),
        ("unavailable", tree.replace(b"S useradd", b"S useradd <defunct>")),
        ("unavailable", tree + b"14 12 S useradd\n"),
        ("unavailable", tree + b"13 91 S private-duplicate\n"),
        ("unavailable", tree + b"private-malformed\n"),
        ("unavailable", tree + b"14 -1 S private-parent\n"),
        ("unavailable", tree + b"14 1 SS private-state\n"),
    ):
        output, stderr = StringIO(), StringIO()
        phase = "complete" if label.startswith("exited") else "absent"
        with patch.object(os, "getpid", return_value=10), patch.object(time, "monotonic", return_value=100), \
                patch.object(runtime, "run", return_value=subprocess.CompletedProcess(
                    (), 0, rows, b"private-ps-stderr")) as ps, \
                patch.object(runtime, "creator_diagnostic", return_value=phase) as diagnostic, \
                redirect_stdout(output), redirect_stderr(stderr):
            actual = runtime.creator_sample(account, deadline=101)
            assert actual == label, (actual, label)
        ps.assert_called_once_with("/usr/bin/ps", "-e", "-o", "pid=,ppid=,s=,comm=", timeout=1, deadline=101)
        if label == "unavailable":
            diagnostic.assert_not_called()
        else:
            diagnostic.assert_called_once_with(account, deadline=101)
        assert output.getvalue() == stderr.getvalue() == ""

    for error in (OSError("private-error"), subprocess.CalledProcessError(1, "private-ps"),
                  subprocess.TimeoutExpired("private-ps", 1, output=b"private-partial")):
        output, stderr = StringIO(), StringIO()
        with patch.object(runtime, "run", side_effect=error), \
                patch.object(runtime, "creator_diagnostic") as diagnostic, \
                redirect_stdout(output), redirect_stderr(stderr):
            assert runtime.creator_sample(account, deadline=101) == "unavailable"
        diagnostic.assert_not_called()
        assert output.getvalue() == stderr.getvalue() == ""


def test_creator_budget(runtime):
    account = runtime.Account("synthetic", 28765, Path("/synthetic-home"))
    rows = b"10 1 S python3\n11 10 S sudo\n12 11 S timeout\n13 12 S useradd\n"
    for ps_done, phase_done, expected_timeouts, expected in (
        (100.75, 100.875, [1, 0.25], "live sleeping phase complete"),
        (101, None, [1], "unavailable"),
        (100.75, 101, [1, 0.25], "unavailable"),
        (100.75, None, [1, 0.25], "live sleeping phase unavailable"),
    ):
        now = 100
        timeouts = []

        def start(argv, **options):
            nonlocal now
            timeouts.append(options["timeout"])
            if argv[0] == "/usr/bin/ps":
                now = ps_done
                return subprocess.CompletedProcess(argv, 0, rows)
            assert argv == (sys.executable, "-IB", runtime.__file__, "--creator-diagnostic")
            if phase_done is None:
                raise OSError("private-child-error")
            now = phase_done
            return subprocess.CompletedProcess(argv, 0, b"complete\n")

        with patch.object(time, "monotonic", side_effect=lambda: now), patch.object(os, "getpid", return_value=10), \
                patch.object(subprocess, "run", side_effect=start):
            actual = runtime.creator_sample(account, deadline=101)
        assert timeouts == expected_timeouts, (timeouts, expected_timeouts)
        assert actual == expected, (actual, expected)


@contextmanager
def mock_skeleton(runtime):
    paths = []
    with TemporaryDirectory() as root:
        def allocate(*, dir):
            assert dir == "/tmp"
            path = Path(mkdtemp(dir=root))
            paths.append(path)
            return str(path)

        with patch.object(runtime, "mkdtemp", side_effect=allocate):
            yield paths
    assert not os.path.lexists(root)


def test_creator_timer(runtime, timings=("pending", "late", "start error", "on time", "late store", "missing home",
                                         "certification pending", "before store")):
    account = runtime.Account("pals0123456789ab", 28765, Path("/home/pals0123456789ab"))
    rows = b"10 1 S python3\n11 10 S sudo\n12 11 S timeout\n13 12 S useradd\n"
    observe = runtime.creator_sample
    for timing in timings:
        output, stderr = StringIO(), StringIO()
        sampling, release = threading.Event(), threading.Event()
        early = timing in ("on time", "late store", "certification pending", "before store")
        sampled = False
        worker = None
        now = 55
        timeouts = []

        def start(argv, **options):
            nonlocal now
            timeouts.append(options["timeout"])
            if argv[0] == "/usr/bin/ps":
                now = 100.75
                return subprocess.CompletedProcess(argv, 0, rows, b"private-ps-stderr")
            assert argv == (sys.executable, "-IB", runtime.__file__, "--creator-diagnostic")
            if now == 100.75:
                now = 100.875
                return subprocess.CompletedProcess(argv, 0, b"account-only\n", b"private-early-stderr")
            phase = b"account-only\n" if timing == "missing home" else b"complete\n"
            return subprocess.CompletedProcess(argv, 0, phase, b"private-late-stderr")

        def sample(candidate, **options):
            nonlocal now, sampled
            assert candidate == account
            if early:
                label = observe(candidate, **options)
                assert label == "live sleeping phase account-only"
                if timing == "late store":
                    now = 101.125
                sampled = True
                return label
            sampling.set()
            assert release.wait(5)
            return "child sleeping phase complete"

        def clock():
            reading = now
            if timing == "certification pending" and sampled and threading.current_thread() is worker:
                sampling.set()
                assert release.wait(5)
            return reading

        def capture_before_store():
            capture = timer.call_args.args[1]
            offset = next(op.offset for op in dis.get_instructions(capture) if op.opname == "STORE_DEREF")

            def at_instruction(_, instruction):
                nonlocal now
                if instruction == offset:
                    sampling.set()
                    now = 101.125

            if hasattr(sys, "monitoring"):
                monitoring = sys.monitoring
                tool = monitoring.DEBUGGER_ID
                event = monitoring.events.INSTRUCTION
                monitoring.use_tool_id(tool, "creator timer self-test")
                try:
                    monitoring.register_callback(tool, event, at_instruction)
                    monitoring.set_local_events(tool, capture.__code__, event)
                    capture()
                finally:
                    monitoring.set_local_events(tool, capture.__code__, 0)
                    monitoring.register_callback(tool, event, None)
                    monitoring.free_tool_id(tool)
                return

            def trace(frame, event, _):
                if frame.f_code is not capture.__code__:
                    return None
                if event == "call":
                    frame.f_trace_opcodes = True
                elif event == "opcode":
                    at_instruction(frame.f_code, frame.f_lasti)
                return trace

            previous_trace = sys.gettrace()
            sys.settrace(trace)
            try:
                capture()
            finally:
                sys.settrace(previous_trace)

        def admin(*args, **options):
            nonlocal now, worker
            assert len(paths) == 1, "creator must receive one skeleton"
            timer.return_value.start.assert_called_once_with()
            now = 100
            if timing in ("late", "certification pending"):
                worker = threading.Thread(target=timer.call_args.args[1], daemon=True)
                worker.start()
                assert sampling.wait(5)
                if early:
                    now = 115
            elif timing == "before store":
                capture_before_store()
                assert sampling.is_set()
                now = 115
            elif early:
                timer.call_args.args[1]()
                now = 115
            return subprocess.CompletedProcess(args, 124,
                                               b"private-creator-stdout", b"private-creator-stderr")

        with mock_skeleton(runtime) as paths, patch.object(threading, "Timer") as timer, \
                patch.object(runtime, "admin", side_effect=admin), \
                patch.object(runtime, "creator_sample", side_effect=sample) as snapshot, \
                patch.object(time, "monotonic", side_effect=clock), \
                patch.object(os, "getpid", return_value=10), patch.object(subprocess, "run", side_effect=start), \
                patch.object(runtime, "records", return_value=(None, None)), \
                patch.object(runtime, "present", return_value=False), \
                patch.object(runtime, "manager_state", return_value=b"inactive\n"), \
                patch.object(runtime, "lookup", return_value=account) as lookup, \
                patch.object(runtime, "start_manager") as manager, patch.object(runtime, "run_fixture") as fixture, \
                patch.object(runtime, "retire") as retire, redirect_stdout(output), redirect_stderr(stderr):
            if timing == "start error":
                timer.return_value.start.side_effect = RuntimeError("private-timer-start")
            try:
                fails(lambda: runtime.exercise(account, b"", "claude"), (subprocess.CalledProcessError,))
                if worker is not None:
                    assert worker.is_alive()
            finally:
                release.set()
                if worker is not None:
                    worker.join(5)
                    assert not worker.is_alive()
            path, = paths
            assert path.is_dir() and not any(path.iterdir())
        timer.return_value.cancel.assert_called_once_with()
        timer.return_value.join.assert_not_called()
        assert snapshot.call_count == int(early or timing == "late")
        assert timeouts == ([1, 0.25, 1] if early else [1])
        for operation in (lookup, manager, fixture, retire):
            operation.assert_not_called()
        assert stderr.getvalue() == ""
        label = "live sleeping phase account-only" if timing == "on time" else "unavailable"
        postmortem = "mismatch" if timing == "missing home" else "complete"
        assert output.getvalue() == (f"creator sample {label}\ncreator diagnostic {postmortem}\n"
                                     "fail creator-timeout\nfail provision\n"), (timing, output.getvalue())


def test_creator_diagnostic_label(runtime):
    account = runtime.Account("synthetic", 28765, Path("/synthetic-home"))
    raw = subprocess.CompletedProcess((), 0, b"account-only\n", b"private-stderr")
    with patch.object(runtime, "run", return_value=raw):
        for deadline in (None, 101):
            actual = runtime.creator_diagnostic(account, deadline=deadline)
            assert actual == "account-only", (deadline, actual)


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

        def observe(account=fixture, source=passwd_path):
            later = creator_diagnostic(account, source)
            early = creator_diagnostic(account, source, deadline=time.monotonic() + 1)
            return early, later

        passwd_path.write_text(row)
        data = json.dumps((fixture.name, fixture.uid, str(home), str(passwd_path))).encode()
        raw = run(sys.executable, "-IB", runtime.__file__, "--creator-diagnostic", data=data, timeout=1)
        assert raw.stdout == b"account-only\n", raw.stdout
        for case, content in (
            ("empty", ""), ("missing home", row), ("duplicate without home", row * 2),
            ("malformed", "bad:private-passwd\n"),
        ):
            passwd_path.write_text(content)
            observed[case] = observe()
        passwd_path.write_text(row)
        home.touch()
        observed["non-directory home"] = observe()
        home.unlink()
        home.symlink_to(passwd_path.parent, target_is_directory=True)
        observed["symlink home"] = observe()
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
            observed[case] = observe()
        other_owner = Account(fixture.name, fixture.uid + 1, home)
        passwd_path.write_text(row.replace(f":{fixture.uid}:", f":{other_owner.uid}:", 1))
        observed["wrong owner"] = observe(other_owner)
        observed["read error"] = observe(source=home)
        invalid_home = passwd_path / "child"
        passwd_path.write_text(row.replace(str(home), str(invalid_home)))
        observed["lstat error"] = observe(Account(fixture.name, fixture.uid, invalid_home))
        expected = {case: "mismatch" for case in observed}
        expected.update(empty="absent", complete="complete", malformed="unavailable",
                        **{"missing home": "account-only", "invalid gid": "unavailable", "out-of-range gid": "unavailable",
                           "out-of-range uid": "unavailable", "read error": "unavailable",
                           "lstat error": "unavailable"})
        for case, (early, later) in observed.items():
            assert early == later == expected[case], (case, early, later, expected[case])

    test_creator_sample(runtime)
    test_creator_budget(runtime)
    test_creator_timer(runtime)
    test_creator_diagnostic_label(runtime)

    account = Account("pals0123456789ab", 28765, Path("/home/pals0123456789ab"))
    collisions = (
        ("name-only", (object(), None)), ("UID-only", (None, object())),
        ("double", (object(), object())), (None, (None, None)),
    )
    for mode, (collision, records) in product(runtime.FIXTURE_SWITCHES, collisions):
        failure = OSError("private-skeleton-allocation")
        output, stderr = StringIO(), StringIO()
        with ExitStack() as stack:
            stack.enter_context(patch.object(runtime, "records", return_value=records))
            stack.enter_context(patch.object(runtime, "present", return_value=False))
            stack.enter_context(patch.object(runtime, "manager_state", return_value=b"inactive\n"))
            allocate = stack.enter_context(patch.object(runtime, "mkdtemp", side_effect=failure))
            timer = stack.enter_context(patch.object(threading, "Timer"))
            operations = [stack.enter_context(patch.object(runtime, name)) for name in
                          ("admin", "lookup", "start_manager", "run_fixture", "run_mixed",
                           "retire", "stop_manager", "remove_account")]
            stack.enter_context(redirect_stdout(output))
            stack.enter_context(redirect_stderr(stderr))
            try:
                exercise(account, b"", mode)
            except (RuntimeError, OSError) as error:
                assert isinstance(error, RuntimeError) if collision else error is failure, (mode, collision)
            else:
                raise AssertionError((mode, collision, "provision failure did not propagate"))
        assert allocate.call_args_list == ([] if collision else [call(dir="/tmp")]), (mode, collision)
        assert output.getvalue() == "fail provision\n" and stderr.getvalue() == ""
        for operation in (timer, *operations):
            operation.assert_not_called()
    live = b"10 1 S python3\n11 10 S sudo\n12 11 S timeout\n13 12 S useradd\n"
    zombie = live.replace(b"S useradd", b"Z useradd") + b"90 1 S private-process\n"
    child_row = b"  14   13 D synthetic-child\n"
    malformed_child = b"14 13\rD synthetic-child\n"
    malformed = zombie + b"private-malformed\n"
    cases = (
        (123, None, "", None, ""), (123, live + child_row, "", "complete", ""),
        (125, None, "", None, ""),
        (124, zombie, "exited phase complete", "complete", "absent"),
        (124, zombie, "exited phase unavailable", "unavailable", "complete"),
        (124, zombie, "exited phase absent", "absent", "mismatch"),
        (124, malformed, "unavailable", None, "unavailable"),
        (124, live + child_row, "child sleeping phase complete", "complete", "unavailable"),
        (124, live, "live sleeping phase account-only", "account-only", "complete"),
        (124, live.replace(b"S useradd", b"D useradd"), "live uninterruptible phase complete", "complete", "complete"),
        (124, live + malformed_child, "unavailable", None, "complete"),
        (124, live + child_row + b"\n", "unavailable", None, "complete"),
        (124, live + b"14 13 Q synthetic-child\n", "unavailable", None, "complete"),
        (0, None, "", None, ""), (0, live, "", "complete", ""),
        ("lookup", live, "", "complete", ""), ("interrupt", live + child_row, "", "complete", ""),
        (None, None, "", None, ""), (None, zombie, "", "complete", ""),
    )
    for mode, (status, rows, sample_label, phase_label, diagnostic_label) in product(runtime.FIXTURE_SWITCHES, cases):
        output, stderr = StringIO(), StringIO()
        creator = subprocess.CompletedProcess((), 0 if status == "lookup" else status,
                                              b"creator stdout", b"creator stderr")
        outer_timeout = subprocess.TimeoutExpired((), 65) if status is None else None
        interruption = KeyboardInterrupt("private-interruption") if status == "interrupt" else None
        lookup_failure = RuntimeError("private-lookup") if status == "lookup" else None
        skeleton = None

        def admin(*args, **options):
            nonlocal skeleton
            path, = paths
            skeleton = path.lstat()
            assert stat.S_ISDIR(skeleton.st_mode) and stat.S_IMODE(skeleton.st_mode) == 0o700
            assert skeleton.st_uid == os.getuid() and not any(path.iterdir())
            timer.return_value.start.assert_called_once_with()
            if rows is not None and timer.called:
                timer.call_args.args[1]()
            if outer_timeout:
                raise outer_timeout
            if interruption:
                raise interruption
            return creator

        def run_child(*args, **options):
            if args[0] == "/usr/bin/ps":
                return subprocess.CompletedProcess(args, 0, rows, b"private-ps-stderr")
            assert args == (sys.executable, "-IB", runtime.__file__, "--creator-diagnostic")
            assert options["timeout"] == 1 and options["check"] is False
            label = diagnostic_label if options["deadline"] is None else phase_label
            return subprocess.CompletedProcess(args, 0, (label + "\n").encode(), b"private-diagnostic-stderr")

        with ExitStack() as stack:
            paths = stack.enter_context(mock_skeleton(runtime))
            stack.enter_context(redirect_stdout(output))
            stack.enter_context(redirect_stderr(stderr))
            with patch.object(threading, "Timer") as timer, patch.object(os, "getpid", return_value=10), \
                    patch.object(time, "monotonic", return_value=100), patch.object(runtime, "run_mixed") as mixed, \
                    patch(runtime.__name__ + ".admin", side_effect=admin) as sudo, \
                    patch(runtime.__name__ + ".records", return_value=(None, None)), \
                    patch(runtime.__name__ + ".present", return_value=False), \
                    patch(runtime.__name__ + ".manager_state", return_value=b"inactive\n"), \
                    patch(runtime.__name__ + ".lookup", return_value=account, side_effect=lookup_failure) as check_account, \
                    patch(runtime.__name__ + ".start_manager") as manager, patch(runtime.__name__ + ".run_fixture") as fixture, \
                    patch(runtime.__name__ + ".stop_manager") as stop, patch(runtime.__name__ + ".remove_account") as remove, \
                    patch.object(runtime, "retire", wraps=runtime.retire) as retire, \
                    patch(runtime.__name__ + ".run", side_effect=run_child) as child:
                try:
                    exercise(account, b"", mode)
                except subprocess.CalledProcessError as error:
                    assert error.returncode == status
                except (subprocess.TimeoutExpired, KeyboardInterrupt, RuntimeError) as error:
                    assert error is (outer_timeout or interruption or lookup_failure)
                else:
                    assert status == 0, "creator failure did not propagate"
            path, = paths
            after = path.lstat()
            assert (after.st_dev, after.st_ino) == (skeleton.st_dev, skeleton.st_ino)
            assert not any(path.iterdir())
            sudo.assert_called_once_with(
                "/usr/bin/timeout", "--foreground", "--kill-after=1s", "60s", "/usr/sbin/useradd",
                "--no-log-init", "--uid", "28765", "--home-dir", "/home/pals0123456789ab",
                "--create-home", "--skel", str(path), "--gid", "users", "--password", "!", "--", "pals0123456789ab",
                timeout=65, check=False)
            assert timer.call_count == 1 and timer.call_args.args[0] == 45
            assert timer.return_value.daemon is True
            timer.return_value.cancel.assert_called_once_with()
            if status == 0:
                assert check_account.call_args_list[:2] == [call(account), call(account)]
                manager.assert_called_once_with(account)
                fixture.assert_called_once_with(account, b"", mode)
                assert mixed.call_count == int(mode == "codex")
                retire.assert_called_once_with(account)
                stop.assert_called_once_with(account)
                remove.assert_called_once_with(account)
                assert check_account.call_args.kwargs == {"home_required": False}
                assert re.fullmatch(r"pass provision .*s\npass manager .*s\npass fixture .*s\npass retirement .*s\n",
                                    output.getvalue())
            else:
                if status == "lookup":
                    check_account.assert_called_once_with(account)
                else:
                    check_account.assert_not_called()
                manager.assert_not_called()
                fixture.assert_not_called()
                mixed.assert_not_called()
                retire.assert_not_called()
                stop.assert_not_called()
                remove.assert_not_called()
                expected = {123: "", 124: f"creator sample {sample_label}\ncreator diagnostic {diagnostic_label}\nfail creator-timeout\n",
                            125: "fail creator-unconfirmed\n", None: "fail creator-unconfirmed\n",
                            "lookup": "", "interrupt": ""}
                assert output.getvalue() == expected[status] + "fail provision\n", (status, output.getvalue())
            assert stderr.getvalue() == ""
            ps_calls = [call for call in child.call_args_list if call.args[0] == "/usr/bin/ps"]
            diagnostics = [call.kwargs["deadline"] for call in child.call_args_list if call.args[0] != "/usr/bin/ps"]
            assert len(ps_calls) == int(rows is not None)
            assert diagnostics == ([101] if phase_label is not None else []) + ([None] if status == 124 else [])
    with patch(runtime.__name__ + ".run", return_value=subprocess.CompletedProcess((), 0, b"absent\n", b"private-stderr")) as runner:
        for deadline in (None, time.monotonic() + 1):
            assert creator_diagnostic(account, deadline=deadline) == "absent"
            assert runner.call_args.kwargs["timeout"] == 1
            assert runner.call_args.kwargs["deadline"] == deadline
    real_run = run
    for case, code in (
        ("timeout", "import time; time.sleep(3)"),
        ("child error", "print('complete'); raise SystemExit(7)"),
        ("invalid output", "print('complete\\nprivate-child-marker')"),
        ("partial output", "print('complete', end='')"),
    ):
        def controlled_child(*argv, **options):
            return real_run(sys.executable, "-IB", "-c", code, **options)

        for early in (False, True):
            started = time.monotonic()
            with patch(runtime.__name__ + ".run", side_effect=controlled_child):
                assert creator_diagnostic(account, deadline=started + 1 if early else None) == "unavailable", case
            assert time.monotonic() - started < 2.5, case
    test_desks(runtime)
    test_modes(runtime)
    test_install_both(runtime)
    test_single_publication_clock_rollback(runtime)
    test_publication(runtime)
    test_reopen_both(runtime)
    test_cleanup_both(runtime)
    print("ok")
