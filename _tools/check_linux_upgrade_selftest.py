"""Mocked checks for the hosted mixed Linux upgrade."""
import gzip
import hashlib
import io
import json
import os
import runpy
import shutil
import subprocess
import sys
import tarfile
import time
from contextlib import ExitStack, contextmanager, redirect_stderr, redirect_stdout
from io import StringIO
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from pathlib import Path


def digest(body):
    return hashlib.sha256(body).hexdigest()


MANIFESTS = {
    digest(b"old"): "2a0d73891341819830a8ee26f37a5d2c9994c9a850715dce52a28366eb1978d2",
    digest(b"new"): "4b94727400c265534a140cbe82e327e4b71e530601c08adcb936e703d39ef99f",
}


def release(agents, extra=(), *, fault=None):
    output = io.BytesIO()
    entries = [("", None), ("web", None), ("agents.py", agents), ("install.sh", b"installer"),
               ("pals.py", b"app"), ("web/studio.js", b"studio"), ("web/studio.css", b"css")]
    if fault == "missing":
        entries.pop()
    elif fault == "path":
        entries[-1] = ("web/other.css", b"css")
    elif fault == "kind":
        entries[-1] = ("web/studio.css", None)
    elif fault == "bytes":
        entries[-1] = ("web/studio.css", b"csS")
    elif fault == "repacked":
        entries.reverse()
    with tarfile.open(fileobj=output, mode="w") as archive:
        for name, body in (*entries, *extra):
            entry = tarfile.TarInfo("pixel-agent-pals/" + name)
            if fault == "repacked":
                entry.uid = entry.gid = entry.mtime = 123
            if name == "web/studio.css":
                entry.mode = {"permission": 0o600, "execute": 0o744}.get(fault, entry.mode)
            if name == "web" and fault == "directory mode":
                entry.mode = 0o755
            if body is None:
                entry.type = tarfile.DIRTYPE if (name, body) in entries else tarfile.SYMTYPE
                if entry.issym():
                    entry.linkname = "pals.py"
                archive.addfile(entry)
            else:
                entry.size = len(body)
                archive.addfile(entry, io.BytesIO(body))
    return gzip.compress(output.getvalue(), mtime=123 if fault == "repacked" else 0)


def rejects(action, errors=(RuntimeError, ValueError, TimeoutError)):
    try:
        action()
    except errors:
        return
    raise AssertionError("invalid upgrade passed")


def test_linux_archives(r):
    # The archive validator is the last boundary before either installer is staged.
    path = Path(r.__file__).with_name("check_install_archives.py")
    checks = runpy.run_path(str(path), init_globals={"r": r})
    checks["MANIFESTS"].update(MANIFESTS)
    validate = checks["validated_payload"]
    for members in ((("missing/child", b"x"),), (("WEB/child", b"x"),), (("web/STUDIO.js", b"x"),),
                    (("caf\u00e9", b"x"), ("cafe\u0301", b"x")),
                    (("parent", b"x"), ("parent/child", b"x")), (("parent/child", b"x"), ("parent", b"x"))):
        rejects(lambda: checks["archive_payload"](io.BytesIO(release(b"old", members))))
    assert validate(io.BytesIO(release(b"old")), digest(b"old"), digest(b"installer"))["agents.py"][1] == b"old"
    for agents in (b"old", b"new"):
        validate(io.BytesIO(release(agents, fault="repacked")), digest(agents), digest(b"installer"))
        for fault in ("path", "kind", "permission", "execute", "directory mode", "bytes", "missing"):
            rejects(lambda: validate(io.BytesIO(release(agents, fault=fault)), digest(agents), digest(b"installer")))
    with patch.dict(checks["MANIFESTS"], dict(zip(MANIFESTS, reversed(MANIFESTS.values())))):
        rejects(lambda: validate(io.BytesIO(release(b"old")), digest(b"old"), digest(b"installer")))
    for body, expected, installer in (
        (release(b"old", (("extra", b"x"),)), digest(b"old"), digest(b"installer")),
        (release(b"new"), digest(b"old"), digest(b"installer")),
        (release(b""), digest(b""), digest(b"installer")),
        (release(b"old"), digest(b"old"), digest(b"other")),
        (release(b"old", (("agents.py", b"x"),)), digest(b"old"), digest(b"installer")),
        (release(b"old", (("../escape", b"x"),)), digest(b"old"), digest(b"installer")),
        (release(b"old", (("link", None),)), digest(b"old"), digest(b"installer")),
    ):
        rejects(lambda: validate(io.BytesIO(body), expected, installer))


def test_upgrade_route(r):
    account = r.Account("pals0123456789ab", 28765, Path("/home/pals0123456789ab"))
    stages = b"".join(f"pass {stage} 0.001s\n".encode() for stage in r.FIXTURE_STAGES)
    receipt = b"inputs " + b"a" * 64 + b"\n"
    worker_path = Path(r.__file__).with_name("check_linux_workers.py")
    workers = runpy.run_path(str(worker_path))
    namespace = workers["run_fixture"].__globals__
    for result, success in (
        (CompletedProcess((), 0, stages + receipt), True),
        (CompletedProcess((), 0, stages), False),
        (CompletedProcess((), 0, stages + receipt[:-1]), False),
        (CompletedProcess((), 0, stages + receipt + b"private-marker\n"), False),
        (CompletedProcess((), 0, stages + receipt + receipt), False),
        (CompletedProcess((), 1, stages + receipt, b"private-marker"), False),
        (CompletedProcess((), 1, stages.replace(b"pass install 0.001s", b"fail install")), False),
    ):
        calls = []
        output = io.StringIO()

        def dispatch(*args, **options):
            calls.append("clean")
            assert options == {"mode": "both", "timeout": 240, "check": False}
            return result

        with patch.object(r, "provision") as provision, patch.object(r, "start_manager"), \
                patch.object(r, "records", side_effect=lambda _: (account, account) if provision.called else (None, None)), \
                patch.object(r, "lookup", return_value=account), patch.object(r, "write_fixture"), \
                patch.object(r, "retire", side_effect=lambda _: calls.append("retire")), \
                patch.object(r, "as_fixture", side_effect=dispatch), \
                patch.dict(namespace, upgrade=lambda *args: calls.append("upgrade")), \
                patch.object(r, "workers", return_value=workers), redirect_stdout(output), redirect_stderr(output):
            action = lambda: r.exercise(account, b"archive", "both")
            if success:
                action()
            else:
                rejects(action)
        assert calls == (["clean", "upgrade", "retire"] if success else ["clean", "retire"])
        assert "private-marker" not in output.getvalue() and receipt.decode() not in output.getvalue()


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

    workers = runtime.workers()
    for mode, switch in (*modes.items(), ("both", "--unknown")):
        env = runtime.fixture_env(account, mode)
        expected = f"{account.home}/.local/bin:/usr/bin:/bin"
        if mode != "codex":
            expected = f"{account.home}/.fixture-bin:{expected}"
        assert env["PATH"] == expected
        assert set(env) == {"HOME", "USER", "LOGNAME", "PATH", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS"}
        with patch.object(sys, "argv", ["check.py", switch, str(account.uid)]), \
                patch.object(sys, "platform", "linux"), patch.dict(os.environ, env, clear=True), \
                patch.object(os, "getuid", return_value=account.uid), patch.object(os, "geteuid", return_value=account.uid), \
                patch.object(runtime.pwd, "getpwuid", return_value=record), patch.object(os, "chdir"), \
                patch.object(runtime.signal, "signal"), patch.object(runtime, "command_env", {}), \
                patch.object(runtime, "fixture", return_value={}) as fixture, redirect_stdout(StringIO()):
            assert runtime.main() == int(switch == "--unknown")
        if switch == "--unknown":
            fixture.assert_not_called()
            continue
        fixture.assert_called_once_with(mode)
        stages = b"".join(f"pass {stage} 0.001s\n".encode() for stage in runtime.FIXTURE_STAGES)
        receipt = b"inputs " + b"a" * 64 + b"\n" if mode == "both" else b""
        with patch.object(runtime, "write_fixture") as write, patch.object(runtime, "lookup", return_value=account), \
                patch.object(runtime, "run", return_value=subprocess.CompletedProcess((), 0, stages + receipt)) as run, \
                patch.object(runtime, "workers", return_value=workers), \
                patch.dict(workers["run_fixture"].__globals__, upgrade=lambda *args: None), \
                redirect_stdout(StringIO()) as output:
            runtime.run_fixture(account, b"archive", mode)
        assert [call.args[1] for call in write.call_args_list] == ["check.py", "source.tar.gz"]
        assert run.call_args.args[-5:] == (runtime.PYTHON, "-IB", str(account.home / "check.py"), switch, str(account.uid))
        assert f"PATH={expected}" in run.call_args.args
        assert output.getvalue().encode() == stages

        with patch.object(runtime, "provision") as provision, patch.object(runtime, "start_manager"), \
                patch.object(runtime, "records", side_effect=lambda _: (account, account) if provision.called else (None, None)), \
                patch.object(runtime, "lookup", return_value=account), patch.object(runtime, "retire"), \
                patch.object(runtime, "run_fixture") as run_fixture, patch.object(runtime, "run_mixed") as mixed, \
                redirect_stdout(StringIO()):
            runtime.exercise(account, b"archive", mode)
        run_fixture.assert_called_once_with(account, b"archive", mode)
        assert mixed.call_count == int(mode == "codex")


def test_linux_publication(r):
    worker = runpy.run_path(str(Path(r.__file__).with_name("check_linux_upgrade.py")))
    good = {"now": 1, "home": [], "rooms": [{"agents": [
        {"id": "claude-desk", "name": "Garden", "family": "opus"},
        {"id": "tide", "name": "Tide", "family": "codex-sol"},
    ]}]}
    paths = ("", "scan", "state.json", "agent/claude-desk.json", "agent/tide.json")
    cases = tuple(r.CASES.values())
    for fault in ("empty first", None, "pending", "partial", "malformed", "reply leak", "missing marker",
                  "swapped detail", "cross-panel reply", "late reply", "late denial", *paths):
        unpublished = fault == "empty first"
        published_reads, denied = 0, []
        with TemporaryDirectory() as root:
            home = Path(root)
            (home / ".claude").mkdir()
            marker = home / ".claude/listing-called"
            marker.write_bytes(b"called 40000\n")
            deadline = time.monotonic() + 25

            def fetch(port, key, path, limit, status=200):
                nonlocal published_reads, unpublished
                if status == 404:
                    assert key == "B" + "A" * 21
                    denied.append(path)
                    r.require(fault != path)
                    if fault == "late denial" and path == paths[-1]:
                        clock.return_value = limit
                    return "", b""
                assert key == "A" * 22 and deadline == limit
                if path == "state.json":
                    if unpublished:
                        unpublished = False
                        return "application/json", b'{"now":null,"home":[],"rooms":[]}'
                    published_reads += 1
                    frame = good
                    if published_reads == 1:
                        frame = {
                            "pending": dict(good, claudePending=True),
                            "partial": dict(good, rooms=[]),
                            "malformed": [],
                            "reply leak": dict(good, leak="Garden reply"),
                        }.get(fault, good)
                    return "application/json", json.dumps(frame).encode()
                case = next(case for case in cases if path == f"agent/{case.sid}.json")
                if fault == "swapped detail":
                    case = next(other for other in cases if other is not case)
                if fault == "late reply" and case.sid == "tide":
                    clock.return_value = deadline
                detail = dict(id=case.sid, family=case.family, message=case.reply)
                if fault == "cross-panel reply":
                    detail["leak"] = next(other.reply for other in cases if other is not case)
                return "application/json", json.dumps(detail).encode()

            with patch.object(Path, "home", return_value=home), patch.object(r, "fetch", side_effect=fetch), \
                    patch.object(time, "monotonic", return_value=deadline - 25) as clock, patch.object(r, "pause") as pause:
                baseline = worker["listing"](r)
                if fault != "missing marker":
                    with marker.open("ab") as output:
                        output.write(b"called 40000\n")
                action = lambda: worker["health"](r, 23456, "A" * 22, deadline, baseline, 40000)
                if fault in (None, "empty first"):
                    action()
                    assert denied == list(paths)
                    assert pause.call_count == int(fault == "empty first")
                else:
                    rejects(action)
                    if fault in paths:
                        assert denied == list(paths[:paths.index(fault) + 1])
                assert published_reads == 1


@contextmanager
def upgrade_scenario(r, phase=None, probe=None, fault=None, *, old_pid_exit=None):
    sibling = Path(r.__file__).with_name
    worker = runpy.run_path(str(sibling("check_linux_upgrade.py")))
    upgrade = worker["upgrade"]
    namespace = upgrade.__globals__
    checks = runpy.run_path(str(sibling("check_install_archives.py")), init_globals={"r": r})
    checks["MANIFESTS"].update(MANIFESTS)
    checks.update(UPGRADE_REVISIONS=tuple((str(i) * 40, digest(body))
                                         for i, body in enumerate((b"old", b"new"), 1)),
                  UPGRADE_INSTALLER=digest(b"installer"))
    with TemporaryDirectory() as root, ExitStack() as stack:
        home = Path(root).resolve() / "home"
        home.mkdir(mode=0o700)
        account = r.Account("fixture", os.getuid(), home)
        runtime = Path(root).resolve() / "runtime"
        runtime.mkdir(mode=0o700)
        bus = stack.enter_context(r.socket.socket(r.socket.AF_UNIX))
        bus.bind(str(runtime / "bus"))
        stack.enter_context(patch.object(r.Account, "runtime", runtime))
        env = r.fixture_env(account, "upgrade")
        for obj, name, value in ((Path, "home", lambda: home), (r, "command_env", env)):
            stack.enter_context(patch.object(obj, name, value))
        stack.enter_context(patch.dict(os.environ, env, clear=True))
        stack.enter_context(patch.object(r.pwd, "getpwuid", return_value=SimpleNamespace(pw_dir=str(home), pw_uid=account.uid)))
        inputs = r.prepare_claude(home)
        inputs.update(r.seed_claude(home))
        inputs.update(r.seed(home))
        marker = home / ".claude/listing-called"
        marker.write_bytes(b"called 40000\n")
        data, cli, fragment, wants = r.service_paths(home)
        data.parent.mkdir(parents=True)
        key = data / "key"
        settings = data / "settings.json"
        port = 23456
        payloads = (release(b"old"), release(b"new"))
        for index, body in enumerate(payloads, 1):
            (home / f"upgrade-{index}.tar.gz").write_bytes(body)
        receipts = [r.input_digest(inputs).encode(), *(digest(body).encode() for body in payloads)]
        if probe == "archive preparation":
            target = home / "upgrade-2.tar.gz"
            if fault in ("stripped first", "stripped second"):
                index = 1 if fault == "stripped first" else 2
                body = release(b"old" if index == 1 else b"new", fault="missing")
                (home / f"upgrade-{index}.tar.gz").write_bytes(body)
                receipts[index] = digest(body).encode()
            elif fault == "short digest":
                receipts[2] = receipts[2][:-1]
            elif fault == "extra digest":
                receipts.append(b"a" * 64)
            elif fault == "wrong input digest":
                receipts[0] = b"a" * 64
            elif fault == "wrong archive digest":
                receipts[2] = b"a" * 64
            elif fault == "archive link":
                target.unlink()
                target.symlink_to(home / "upgrade-1.tar.gz")
            elif fault == "archive hardlink":
                os.link(target, home / "extra")
            elif fault in ("file parent first", "file parent last"):
                members = (("parent", b"file"), ("PARENT/child", b"child"))
                body = release(b"new", members if fault == "file parent first" else members[::-1])
                target.write_bytes(body)
                receipts[2] = digest(body).encode()
            else:
                body = payloads[0] if fault == "repeated archive" else release(b"new", (("link", None),))
                target.write_bytes(body)
                receipts[2] = digest(body).encode()
            if fault == "swapped archives":
                for index, body in enumerate(reversed(payloads), 1):
                    (home / f"upgrade-{index}.tar.gz").write_bytes(body)
                    receipts[index] = digest(body).encode()
        calls, fired = [], []
        in_guard = unit_checked = False
        processes = set()
        clock = [0]
        replacement_exit = None
        pid = 0

        def inject(at):
            if probe != at or len(calls) != phase or fired:
                return
            fired.append((phase, probe))
            files = [*inputs]
            if isinstance(fault, int):
                files[fault].write_bytes(b"drift")
            elif fault == "inode":
                new = files[0].with_suffix(".new")
                new.write_bytes(files[0].read_bytes())
                new.replace(files[0])
            elif fault == "symlink":
                files[0].unlink()
                files[0].symlink_to(files[1])
            elif fault == "extra rollout":
                files[-1].with_name("rollout-extra-tide.jsonl").write_bytes(files[-1].read_bytes())
            elif fault == "extra command":
                (home / ".fixture-bin/curl").touch()
            elif fault == "marker":
                marker.write_bytes(b"called 40000\nX")
            elif fault == "hardlink":
                os.link(files[1], home / "extra-link")
            elif fault == "app.new":
                (data / "app.new").mkdir(parents=True)
            elif fault == "script":
                (home / "upgrade-2.sh").write_bytes(b"drift")
            elif fault == "installation ancestor":
                data.parent.rename(data.parent.with_name("old-share"))
                data.parent.mkdir()
            elif fault == "installation target":
                data.mkdir()
            elif fault == "app":
                (data / "app/pals.py").write_bytes(b"wrong")
            elif fault == "mode":
                (data / "app/pals.py").chmod(0o755)
            elif fault == "key":
                key.write_bytes(b"B" * 22)
            elif fault == "settings":
                settings.write_bytes(b'{"port": 23456,"wifi": false}')
            elif fault == "port":
                settings.write_bytes(b'{"port": 7257, "wifi": false}')
            elif fault == "retained data":
                data.mkdir()
            elif fault == "retained pid":
                processes.add(pid)
            elif fault == "runtime":
                runtime.chmod(0o750)
            elif fault == "expired":
                clock[0] += 15
            elif fault == "late identity":
                clock[0] += 25

        def track(name, func):
            def wrapped(*args, **kwargs):
                nonlocal in_guard, unit_checked
                inject(name)
                if name == "guard" and len(calls) == 1 and fault == "old listing":
                    with marker.open("ab") as output:
                        output.write(f"called {pid}\n".encode())
                if name == "guard":
                    unit_checked = False
                before = in_guard
                in_guard = in_guard or name == "guard"
                try:
                    return func(*args, **kwargs)
                finally:
                    in_guard = before
            return wrapped

        def command(*args, **kwargs):
            nonlocal pid, unit_checked, replacement_exit
            if args[0] == "/bin/sh":
                index = len(calls) + 1
                calls.append(index)
                assert args[1] == str(home / f"upgrade-{index}.sh")
                assert args[2:] == (("--local", "--port", str(port)) if index == 1 else ())
                assert kwargs["env"] == {**env, "PIXEL_AGENT_PALS_SOURCE": (home / f"upgrade-{index}.tar.gz").as_uri()}
                assert kwargs["timeout"] == 90
                if index == 2:
                    shutil.rmtree(data / "app")
                app = data / "app"
                (app / "web").mkdir(parents=True)
                for name, (_, body) in checks["archive_payload"](io.BytesIO(payloads[index - 1])).items():
                    if body is not None:
                        (app / name).write_bytes(body)
                if index == 1:
                    key.write_bytes(b"A" * 22)
                    key.chmod(0o600)
                    settings.write_bytes(b'{"port": 23456, "wifi": false}')
                    cli.parent.mkdir(parents=True)
                    wants.parent.mkdir(parents=True)
                launcher = data / "run"
                launcher.write_text(f"""#!/bin/sh\nexec '{r.PYTHON}' '{app / 'pals.py'}' "$@"\n""")
                launcher.chmod(0o755)
                fragment.write_text(f'Environment="PATH={env["PATH"]}"\n')
                if index == 1:
                    cli.symlink_to(launcher)
                    wants.symlink_to(fragment)
                if fault != "old pid" and (index == 1 or old_pid_exit is None):
                    processes.clear()
                if fault != "same pid" or index == 1:
                    pid = 40000 + index
                processes.add(pid)
                inject("installer exit")
                if index == 2 and old_pid_exit is not None:
                    clock[0] += 90
                    replacement_exit = clock[0]
                banner = b"wrong banner" if fired and fault == "banner" else b"It shows your Claude Code agents and Codex sessions."
                return CompletedProcess(args, 0, banner + b"\nThe studio: http://localhost:23456/" + b"A" * 22 + b"/\n")
            if args == (str(cli), "uninstall"):
                calls.append("uninstall")
                shutil.rmtree(data)
                cli.unlink()
                wants.unlink()
                fragment.unlink()
                processes.clear()
                inject("uninstall exit")
                return CompletedProcess(args, 0)
            assert args[:2] == (r.SYSTEMCTL, "--user"), args
            if args[2] == "show-environment":
                return CompletedProcess(args, 0, b"")
            if args[2] in ("is-active", "is-enabled"):
                status = b"active\n" if args[2] == "is-active" else b"enabled\n"
                return CompletedProcess(args, 0, status)
            assert args[2] == "show", args
            if in_guard and ("--property=LoadState" in args or args[-2] == "--property=MainPID"):
                unit_checked = True
                inject("guard unit")
            main_pid = pid if processes else 0
            if fired and fault == "unit":
                main_pid += 1
            loaded = fragment.with_name("other.service") if fired and fault == "fragment" else fragment
            active = main_pid and not (fired and fault == "inactive unit")
            return CompletedProcess(args, 0, "".join(f"{name}={value}\n" for name, value in {
                "LoadState": "loaded" if main_pid else "not-found", "ActiveState": "active" if active else "inactive",
                "FragmentPath": str(loaded), "MainPID": main_pid,
            }.items() if f"--property={name}" in args).encode())

        real_present, real_stat, real_bytes = r.present, Path.stat, Path.read_bytes

        def present(path):
            if path.parent == Path("/proc") and path.name.isdigit():
                if replacement_exit is not None and clock[0] >= replacement_exit + old_pid_exit:
                    processes.discard(40001)
                return int(path.name) in processes
            result = real_present(path)
            if in_guard and not calls and path == wants:
                inject("after destination")
            return result

        def proc_stat(path, *args, **kwargs):
            if path.parent == Path("/proc") and path.name.isdigit():
                assert int(path.name) in processes
                return SimpleNamespace(st_uid=account.uid)
            return real_stat(path, *args, **kwargs)

        def proc_bytes(path):
            if path.parent.parent == Path("/proc"):
                if path.name == "cmdline":
                    return b"\0".join((os.fsencode(r.PYTHON), os.fsencode(data / "app/pals.py"), b"serve", b""))
                if path.name == "environ":
                    inject("guard environment" if in_guard else "environment")
                    value = "elsewhere" if fired and fault == "HOME" else str(home)
                    return f'PATH={env["PATH"]}\0HOME={value}\0'.encode()
                if path.name == "stat":
                    started = pid + 1 if fired and fault == "start time" else pid
                    return f"{pid} (python3) S ".encode() + b"0 " * 18 + str(started).encode()
            return real_bytes(path)

        def listening(*_):
            inject("guard listener" if in_guard else "listener")
            return not (fired and fault == "listener")

        def fetch(port, key, path, deadline, status=200):
            if status == 404:
                return "", b""
            if path == "state.json":
                if replacement_exit is not None:
                    assert deadline == replacement_exit + 25
                    clock[0] = max(clock[0], replacement_exit + 24)
                if fault != "old listing" or pid == 40001:
                    with marker.open("ab") as output:
                        output.write(f"called {pid}\n".encode())
                body = dict(now=1, home=[], rooms=[dict(agents=[dict(id=case.sid, family=case.family, name=case.name)
                             for case in r.CASES.values()])])
            else:
                case = next(case for case in r.CASES.values() if path == f"agent/{case.sid}.json")
                body = dict(id=case.sid, family=case.family, message=case.reply)
            return "", json.dumps(body).encode()

        def manager(*_):
            return b"inactive\n" if fired and fault == "manager" else b"active\n"

        def lookup(*args, **kwargs):
            if in_guard and unit_checked:
                inject("last lookup")
            return None if fired and fault == "lookup" else account

        for obj, name, callback in (
                (r, "run", command), (r, "manager_state", manager), (r, "lookup", lookup),
                (r, "present", present), (Path, "stat", proc_stat), (Path, "read_bytes", proc_bytes),
                (r, "listening", listening), (r, "fetch", fetch),
                (r, "connect_result", lambda *_: 0 if fired and fault == "port still open" else r.errno.ECONNREFUSED),
                (r, "free_port", lambda: port), (time, "monotonic", lambda: clock[0])):
            stack.enter_context(patch.object(obj, name, side_effect=callback) if obj is not Path
                                else patch.object(obj, name, callback))
        if old_pid_exit is None:
            stack.enter_context(patch.object(r, "pause", side_effect=TimeoutError))
        else:
            def sleep(seconds):
                clock[0] += seconds

            stack.enter_context(patch.object(time, "sleep", side_effect=sleep))
        stack.enter_context(patch.dict(namespace, load_checks=lambda _: checks))
        for name in ("guard", "identity"):
            stack.enter_context(patch.dict(namespace, {name: track(name, namespace[name])}))
        real_inputs = namespace["inputs_unchanged"]

        def scan(*args):
            real_inputs(*args)
            if in_guard and unit_checked:
                inject("final source scan")

        def check_live(*args):
            worker["live_unchanged"](*args)
            if in_guard:
                inject("after destination")

        stack.enter_context(patch.dict(namespace, inputs_unchanged=scan, live_unchanged=check_live))
        stack.enter_context(redirect_stdout(StringIO()))
        yield lambda: upgrade(r, account, receipts), calls, fired


def test_upgrade_handoffs(r):
    for phase in range(3):
        for fault in (*range(5), "inode", "symlink", "hardlink", "app.new", "script", "manager", "extra rollout", "extra command", "marker"):
            with upgrade_scenario(r, phase, "guard", fault) as (action, calls, fired):
                rejects(action, (RuntimeError, ValueError, TimeoutError, OSError))
                assert calls == [1, 2][:phase] and fired == [(phase, "guard")], (fault, calls, fired)
    with upgrade_scenario(r) as (action, calls, fired):
        action()
        assert calls == [1, 2, "uninstall"] and not fired


def check_late_handoff(r, phase, probe, fault):
    with upgrade_scenario(r, phase, probe, fault) as (action, calls, fired):
        try:
            action()
        except (RuntimeError, ValueError, TimeoutError, OSError):
            pass
        else:
            raise AssertionError(f"{fault} passed at handoff {phase} with {calls}")
        assert fired == [(phase, probe)]
        assert calls == [1, 2][:phase], f"{fault} reached a destructive command at handoff {phase}"


def test_late_installation_paths(r):
    for fault in ("installation ancestor", "installation target"):
        check_late_handoff(r, 0, "guard unit", fault)
    check_late_handoff(r, 0, "final source scan", "installation target")


def test_late_manager(r):
    for phase in range(3):
        check_late_handoff(r, phase, "guard unit", "manager")
        for probe in ("final source scan", "after destination"):
            if phase:
                check_late_handoff(r, phase, probe, "fragment")
            for fault in ("manager", "lookup"):
                check_late_handoff(r, phase, probe, fault)
        for fault in ("unit", "runtime"):
            check_late_handoff(r, phase, "after destination", fault)
        if phase:
            check_late_handoff(r, phase, "after destination", "inactive unit")
            check_late_handoff(r, phase, "after destination", "start time")
        check_late_handoff(r, phase, "last lookup", "expired")


def test_late_payload(r):
    for phase in (1, 2):
        check_late_handoff(r, phase, "final source scan", "app")


def check_departure_deadline(r, seconds, *, allowed):
    with upgrade_scenario(r, old_pid_exit=seconds) as (action, calls, _):
        if allowed:
            action()
            assert calls == [1, 2, "uninstall"]
        else:
            try:
                action()
            except TimeoutError:
                assert calls == [1, 2]
            else:
                raise AssertionError(f"accepted old PID departure at {seconds} s after installer exit: {calls}")


def test_linux_transition(r):
    for seconds in (21, 15.5):
        check_departure_deadline(r, seconds, allowed=False)
    check_departure_deadline(r, 15, allowed=True)
    for phase, probe, faults in (
        (1, "installer exit", ("app", "mode", "port", "banner")),
        (2, "installer exit", ("app", "mode", "key", "settings", "port", "banner", "same pid", "old pid")),
        (1, "identity", ("late identity",)),
        (1, "environment", ("HOME",)),
        (1, "listener", ("listener",)),
        (1, "guard", ("app", "mode", "key", "settings", "port")),
        (2, "guard", ("app", "mode", "key", "settings", "port")),
        (0, "guard unit", ("app.new",)),
        (1, "guard environment", ("HOME",)),
        (2, "guard environment", ("HOME",)),
        (1, "guard listener", ("listener", "app", "key", "settings")),
        (2, "guard listener", ("listener", "app", "key", "settings")),
    ):
        for fault in faults:
            with upgrade_scenario(r, phase, probe, fault) as (action, calls, fired):
                rejects(action, (RuntimeError, ValueError, TimeoutError, OSError))
                assert calls == [1, 2][:phase] and fired == [(phase, probe)], (fault, calls, fired)


def test_replacement_listing(r):
    with upgrade_scenario(r, fault="old listing") as (action, calls, _):
        rejects(action)
        assert calls == [1, 2]


def test_archive_file_parent(r):
    for fault in ("file parent first", "file parent last"):
        with upgrade_scenario(r, probe="archive preparation", fault=fault) as (action, calls, _):
            try:
                action()
            except (RuntimeError, KeyError):
                pass
            assert not calls, f"{fault} reached an installer"


def test_archive_worker(r):
    for fault in ("stripped first", "stripped second", "short digest", "extra digest", "wrong input digest",
                  "wrong archive digest", "repeated archive", "swapped archives", "archive link", "archive hardlink", "unsafe archive"):
        with upgrade_scenario(r, probe="archive preparation", fault=fault) as (action, calls, _):
            rejects(action)
            assert calls == [], (fault, calls)


def test_archive_dispatch(r, *, retirement=False):
    worker = r.workers()
    upgrade = worker["upgrade"]
    sha, revisions = "a" * 40, ("b" * 40, "c" * 40)
    bodies = release(b"old"), release(b"new")
    checks = runpy.run_path(str(Path(r.__file__).with_name("check_install_archives.py")), init_globals={"r": r})
    checks["MANIFESTS"].update(MANIFESTS)
    checks.update(UPGRADE_REVISIONS=tuple(zip(revisions, (digest(b"old"), digest(b"new")))),
                  UPGRADE_INSTALLER=digest(b"installer"))
    account = r.Account("fixture", 28000, Path("/home/fixture"))
    inputs = b"d" * 64
    primary_cases = ("full", "shallow", "wrong HEAD", "wrong commit", "bad archive", "stripped", "swapped archives",
                     "repeated archive", "failed fetch", "large fetch", "inactive manager", "bad receipt", "child failure",
                     "unknown failure", "out of order failure", "zero exit failure", "nonzero complete")
    retirement_cases = (
        (case, retire_error) for case in ("full", "child timeout", "interrupt", "child failure", "nonzero complete")
        for retire_error in (None, RuntimeError("retire"))
    )
    for case, retire_error in retirement_cases if retirement else ((case, None) for case in primary_cases):
        requested, fetched, attempted = [], [], []
        shallow = case in ("shallow", "failed fetch", "large fetch")
        valid = case in ("full", "shallow")
        dispatches = case in ("full", "shallow", "bad receipt", "child failure", "unknown failure",
                              "out of order failure", "zero exit failure", "nonzero complete", "child timeout", "interrupt")
        child_error = {
            "child timeout": subprocess.TimeoutExpired(("private-marker",), 110, output=b"private-marker"),
            "interrupt": KeyboardInterrupt(),
        }.get(case)
        clean = b"".join(f"pass {stage} 0.001s\n".encode() for stage in r.FIXTURE_STAGES)
        clean += b"inputs " + inputs + b"\n"

        def git(command, *args, **options):
            assert command == "/usr/bin/git" and options["deadline"] == deadline
            if args[:2] == ("rev-parse", "HEAD"):
                return CompletedProcess(args, 0, (sha if case != "wrong HEAD" else revisions[0]).encode() + b"\n")
            if args[0] == "show":
                assert args[1].startswith(sha + ":_tools/")
                name = args[1].split("/")[-1]
                return CompletedProcess(args, 0, Path(r.__file__).with_name(name).read_bytes())
            if shallow and args[0] in ("init", "fetch", "-C"):
                env = options["env"]
                assert env == {"PATH": r.SYSTEM_PATH, "HOME": str(options["cwd"]), "GIT_CONFIG_NOSYSTEM": "1",
                               "GIT_TERMINAL_PROMPT": "0", "GIT_NO_REPLACE_OBJECTS": "1"}
                if args[0] == "init":
                    assert args == ("init", "--bare")
                    return CompletedProcess(args, 0, b"")
                if args[0] == "fetch":
                    assert options["timeout"] == 60 and args[-2:] == revisions
                    assert args[-3] == "https://github.com/andretmarques/pixel-agent-pals.git"
                    fetched.append(args)
                    return CompletedProcess(args, int(case == "failed fetch"), b"x" * (8193 if case == "large fetch" else 0), b"")
                args = args[2:]
            assert options["timeout"] == 15
            if args == ("rev-parse", "--is-shallow-repository"):
                return CompletedProcess(args, 0, b"true\n" if shallow else b"false\n")
            if args[0] == "rev-parse":
                rev = args[1].removesuffix("^{commit}")
                assert rev in revisions
                return CompletedProcess(args, 0, (revisions[0] if case == "wrong commit" and rev == revisions[1] else rev).encode())
            assert args[:3] == ("archive", "--format=tar.gz", f"--prefix={r.PREFIX}")
            requested.append(args[3])
            index = revisions.index(args[3])
            body = bodies[index]
            if index:
                if case == "bad archive":
                    body = release(b"new", (("../escape", b"bad"),))
                elif case == "stripped":
                    body = release(b"new", fault="missing")
                elif case in ("swapped archives", "repeated archive"):
                    body = bodies[0]
            elif case == "swapped archives":
                body = bodies[1]
            return CompletedProcess(args, 0, body)

        result = b"".join(f"pass {stage} 0.001s\n".encode() for stage in worker["UPGRADE_STAGES"])
        if case == "bad receipt":
            result += b"private-marker\n"
        failed = {
            "child failure": b"fail upgrade replacement\nfail upgrade teardown\nprivate-marker\n",
            "unknown failure": b"fail private-marker\nfail upgrade replacement\n",
            "out of order failure": b"fail upgrade teardown\nfail upgrade replacement\n",
            "zero exit failure": b"fail upgrade replacement\n",
        }
        if case in failed:
            result = b"pass upgrade first 0.001s\n" + failed[case]
        failure = b"fail upgrade replacement\n" if case == "child failure" else b""
        nonzero = case == "nonzero complete" or (case in failed and case != "zero exit failure")
        child = CompletedProcess((), int(nonzero), result, b"private-marker")
        output = StringIO()

        def dispatch(*args, **options):
            if args[-2] == "--both":
                attempted.append("clean")
                return CompletedProcess(args, 0, clean)
            attempted.append("upgrade")
            if case in ("child timeout", "interrupt"):
                raise child_error
            return child

        with patch.dict(os.environ, {"EXPECTED_SHA": sha}, clear=True), \
                patch.object(time, "monotonic", return_value=0), patch.object(r, "run", side_effect=git), \
                patch.object(r, "write_fixture") as write, patch.object(r, "lookup", return_value=account), \
                patch.object(r, "runtime_present", return_value=True), patch.object(r, "check_linger"), \
                patch.object(r, "manager_state", return_value=b"inactive\n" if case == "inactive manager" else b"active\n"), \
                patch.object(r, "as_fixture", side_effect=dispatch) as child_call, \
                patch.object(r, "provision") as provision, patch.object(r, "start_manager"), patch.object(r, "workers", return_value=worker), \
                patch.object(r, "records", side_effect=lambda _: (account, account) if provision.called else (None, None)), \
                patch.object(r, "retire", side_effect=retire_error) as retire, \
                patch.object(runpy, "run_path", return_value=checks), redirect_stdout(output), redirect_stderr(output):
            deadline = 90
            if retirement:
                expected = child_error if child_error is not None else retire_error
                try:
                    r.exercise(account, b"archive", "both")
                except BaseException as error:
                    if nonzero:
                        assert type(error) is RuntimeError and error is not retire_error, error
                    else:
                        assert error is expected, error
                else:
                    assert expected is None and valid
            elif valid:
                upgrade(r, account, inputs)
            else:
                rejects(lambda: upgrade(r, account, inputs))
        assert len(fetched) == int(shallow)
        if dispatches:
            assert child_call.call_count == (2 if retirement else 1)
            assert child_call.call_args.args == (account, r.PYTHON, "-IB", str(account.home / "check.py"),
                                                "--upgrade", str(account.uid))
            assert child_call.call_args.kwargs == dict(
                mode="upgrade", timeout=110, data=b" ".join((inputs, *(digest(body).encode() for body in bodies))),
                check=False,
            )
            assert requested == list(revisions)
            assert all(call.kwargs == {"deadline": 90} for call in write.call_args_list[2 if retirement else 0:])
        else:
            child_call.assert_not_called()
        if retirement:
            retire.assert_called_once_with(account)
            assert attempted == ["clean", "upgrade"]
            rendered = output.getvalue()
            assert ("pass fixture" in rendered) == valid
            assert ("pass retirement" in rendered) == (retire_error is None)
            assert "private-marker" not in rendered and inputs.decode() not in rendered
            assert [line for line in rendered.splitlines() if line.startswith("fail upgrade")] == failure.decode().splitlines()
        else:
            assert output.getvalue().encode() == (result if valid else failure), case


def test_upgrade_startup(r):
    account = r.Account("pals0123456789ab", 28765, Path("/home/pals0123456789ab"))
    probe = """
import importlib.util
import os
import sys
from types import SimpleNamespace
from unittest.mock import patch

# macOS adds this before Python starts. Leave Python's locale changes visible.
if sys.platform == "darwin":
    os.environ.pop("__CF_USER_TEXT_ENCODING", None)
path, switch, uid = sys.argv[1:]
spec = importlib.util.spec_from_file_location("fixture_check", path)
r = sys.modules[spec.name] = importlib.util.module_from_spec(spec)
spec.loader.exec_module(r)
account = r.Account(os.environ["USER"], int(uid), r.Path(os.environ["HOME"]))
record = SimpleNamespace(pw_name=account.name, pw_dir=str(account.home))
with patch.object(sys, "argv", [path, switch, uid]), patch.object(sys, "platform", "linux"), \
        patch.object(os, "getuid", return_value=account.uid), patch.object(os, "geteuid", return_value=account.uid), \
        patch.object(r.pwd, "getpwuid", return_value=record), patch.object(os, "chdir"), \
        patch.object(r, "lookup", return_value=account), patch.object(r, "run") as bus, \
        patch.object(r.runpy, "run_path", return_value={"upgrade": lambda *_: print("loaded")}):
    result = r.main()
    if result == 0:
        bus.assert_called_once_with(r.SYSTEMCTL, "--user", "show-environment")
    sys.exit(result)
"""

    def start(*args, **options):
        boundary = args.index("-i") + 1
        child = args.index(r.PYTHON, boundary)
        assert args[child:] == (r.PYTHON, "-IB", str(account.home / "check.py"), "--upgrade", str(account.uid))
        env = dict(item.split("=", 1) for item in args[boundary:child])
        return subprocess.run((sys.executable, "-IB", "-c", probe, r.__file__, *args[-2:]),
                              env=env, input=options["data"], capture_output=True, timeout=60)

    data = b" ".join(part * 64 for part in (b"a", b"b", b"c"))
    with patch.object(r, "lookup", return_value=account), patch.object(r, "run", side_effect=start):
        result = r.as_fixture(account, r.PYTHON, "-IB", str(account.home / "check.py"), "--upgrade", str(account.uid),
                              mode="upgrade", data=data)
    assert result.returncode == 0 and result.stdout == b"loaded\n", result.stdout


def test_upgrade_entry(r):
    account = r.Account("pals0123456789ab", 28765, Path("/home/pals0123456789ab"))
    record = SimpleNamespace(pw_name=account.name, pw_dir=str(account.home))
    env = r.fixture_env(account, "upgrade")
    correct = b" ".join(value * 64 for value in (b"a", b"b", b"c"))
    for fault in (None, "mode", "uid", "home", "PATH", "extra env", "bus", "short digest", "extra digest"):
        args = ["check.py", "--upgrade", str(account.uid)]
        actual = dict(env)
        receipts = correct
        if fault == "mode":
            actual = r.fixture_env(account, "codex")
        elif fault == "uid":
            args[-1] = str(account.uid + 1)
        elif fault in ("home", "PATH", "extra env"):
            actual[{"home": "HOME", "PATH": "PATH", "extra env": "CODEX_HOME"}[fault]] = "private-marker"
        elif fault == "short digest":
            receipts = correct[:-1]
        elif fault == "extra digest":
            receipts = correct + b" " + b"a" * 64
        output = StringIO()
        with patch.object(sys, "argv", args), patch.object(sys, "platform", "linux"), \
                patch.object(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(receipts))), \
                patch.object(os, "getuid", return_value=account.uid), patch.object(os, "geteuid", return_value=account.uid), \
                patch.object(r.pwd, "getpwuid", return_value=record), patch.object(os, "chdir"), \
                patch.object(r.signal, "signal"), patch.dict(os.environ, actual, clear=True), \
                patch.object(r, "command_env", {}), patch.object(r, "lookup", return_value=account), \
                patch.object(r, "run", side_effect=RuntimeError if fault == "bus" else None) as bus, \
                patch.object(runpy, "run_path") as load, redirect_stdout(output), redirect_stderr(output):
            assert r.main() == int(fault is not None)
        if fault is None:
            load.assert_called_once_with(str(account.home / "check_linux_upgrade.py"))
            load.return_value.__getitem__.return_value.assert_called_once_with(r, account, correct.split(b" "))
            bus.assert_called_once_with(r.SYSTEMCTL, "--user", "show-environment")
        else:
            load.assert_not_called()
        assert "private-marker" not in output.getvalue()


def test_upgrade_retirement(r):
    test_archive_dispatch(r, retirement=True)
    for fault in (0, "inode", "retained data", "retained pid", "port still open"):
        with upgrade_scenario(r, 3, "uninstall exit", fault) as (action, calls, fired):
            rejects(action, (RuntimeError, ValueError, TimeoutError, OSError))
            assert calls == [1, 2, "uninstall"] and fired == [(3, "uninstall exit")]


def run(r):
    test_linux_archives(r)
    test_upgrade_route(r)
    test_modes(r)
    test_linux_publication(r)
    test_replacement_listing(r)
    test_upgrade_handoffs(r)
    test_late_installation_paths(r)
    test_late_manager(r)
    test_late_payload(r)
    test_linux_transition(r)
    test_archive_dispatch(r)
    test_archive_worker(r)
    test_archive_file_parent(r)
    test_upgrade_entry(r)
    test_upgrade_startup(r)
    test_upgrade_retirement(r)
