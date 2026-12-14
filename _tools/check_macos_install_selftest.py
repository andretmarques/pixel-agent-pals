"""Mocked checks for the hosted macOS install fixture."""
import errno
import hashlib
import json
import os
import plistlib
import signal
import subprocess
import sys
import tarfile
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch


class Checks(unittest.TestCase):
    def setUp(self):
        runtime = self.runtime
        for target in ("subprocess.Popen", "socket.socket", "pathlib.Path.home",
                       "pwd.getpwuid", "pwd.getpwnam", "os.kill", "os.killpg", "os.waitpid"):
            guard = patch(target, side_effect=AssertionError("unexpected system access"))
            blocked = guard.start()
            self.addCleanup(guard.stop)
            self.addCleanup(blocked.assert_not_called)
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        read = runtime.info
        absent_providers = set(runtime.CLAUDE_FALLBACKS)
        absent_providers.update(
            Path(directory) / name for directory in runtime.SYSTEM["PATH"].split(os.pathsep)
            for name in ("claude", "codex", runtime.LABEL)
        )
        outside_tree = Mock(side_effect=AssertionError("unexpected filesystem access"))
        self.addCleanup(outside_tree.assert_not_called)

        def fixture_info(path):
            if path in absent_providers:
                return None
            if not path.is_relative_to(self.root) or ".." in path.parts:
                return outside_tree(path)
            return read(path)

        metadata = patch.object(runtime, "info", side_effect=fixture_info)
        metadata.start()
        self.addCleanup(metadata.stop)
        lookup = patch("shutil.which", side_effect=lambda name, *, path: runtime.TOOLS.get(name) or
                       (str(Path(path.split(":")[0]) / name) if name == "claude" and path.startswith(str(self.root)) else None))
        lookup.start()
        self.addCleanup(lookup.stop)


    def installed(self):
        runtime = self.runtime
        runner = runtime.Run(self.root, "a" * 40)
        runner.port, runner.key = 7357, "A" * 22
        runner.app.mkdir(parents=True)
        runner.cli.parent.mkdir()
        runner.plist.parent.mkdir(parents=True)
        runner.stub.parent.mkdir()
        runner.stub.write_bytes(runtime.STUB)
        runner.stub.chmod(0o700)
        runner.app.joinpath("pals.py").write_bytes(b"fixture")
        runner.archive_data = b""
        with tarfile.open(runner.archive, "w:gz") as archive:
            import io
            entry = tarfile.TarInfo("pixel-agent-pals/pals.py")
            entry.mode, entry.size = 0o644, 7
            archive.addfile(entry, io.BytesIO(b"fixture"))
        runner.digest = hashlib.sha256(runner.archive.read_bytes()).hexdigest()
        runner.script.write_bytes(b"fixture installer")
        runner.launcher.write_text(f'#!/bin/sh\nexec \'/usr/bin/python3\' \'{runner.app}/pals.py\' "$@"\n')
        runner.launcher.chmod(0o755)
        runner.cli.symlink_to(runner.launcher)
        runner.data.joinpath("key").write_text(runner.key)
        runner.data.joinpath("key").chmod(0o600)
        runner.data.joinpath("settings.json").write_text('{"port": 7357, "wifi": false}')
        install_env = {"PATH": f"{runner.stub.parent}:/usr/bin:/bin", "CLAUDE_CONFIG_DIR": str(runner.root / ".claude"),
                       "CODEX_HOME": str(runner.root / ".codex")}
        plist = dict(Label="pixel-agent-pals", ProgramArguments=[str(runner.launcher), "serve"],
                     EnvironmentVariables=install_env, RunAtLoad=True, KeepAlive={"SuccessfulExit": False},
                     StandardOutPath=str(runner.data / "log.txt"), StandardErrorPath=str(runner.data / "log.txt"))
        runner.plist.write_bytes(plistlib.dumps(plist))
        loaded = (f"{runner.domain}/pixel-agent-pals = {{\n\tpath = {runner.plist}\n\tstate = running\n\tpid = 42\n"
                  f"\targuments = {{\n\t\t{runner.launcher}\n\t\tserve\n\t}}\n\tenvironment = {{\n"
                  + "".join(f"\t\t{k} => {v}\n" for k, v in install_env.items()) + "\t}\n}\n")
        ps = f"Mon Dec 14 08:09:10 2026 {os.getuid()} /usr/bin/python3 {runner.app}/pals.py serve\n"
        answers = {
            ("/bin/launchctl", "print", runner.domain + "/pixel-agent-pals"): (0, loaded.encode(), b""),
            ("/bin/ps", "-ww", "-p", "42", "-o", "lstart=", "-o", "uid=", "-o", "command="): (0, ps.encode(), b""),
            ("/usr/sbin/lsof", "-nP", "-a", "-p", "42", "-iTCP", "-sTCP:LISTEN", "-Fn"):
                (0, b"p42\nn127.0.0.1:7357\n", b""),
            ("/usr/sbin/lsof", "-nP", "-iTCP:7357", "-sTCP:LISTEN", "-Fn"):
                (0, b"p42\nn127.0.0.1:7357\n", b""),
        }
        def command(*args, **_):
            return subprocess.CompletedProcess(args, *answers[args])
        guard = patch.object(runtime, "probe", side_effect=command)
        guard.start()
        self.addCleanup(guard.stop)
        # Keep expected mock failures out of the hosted stage log.
        output = patch("sys.stdout", StringIO())
        output.start()
        self.addCleanup(output.stop)
        return runner, answers

    def malformed_jobs(self, loaded):
        state = b"\tstate = running\n"
        arguments, _, environment = loaded[loaded.index(b"\targuments = {"):-2].partition(b"\tenvironment = {")
        environment = b"\tenvironment = {" + environment
        yield "truncated record", loaded[:-2], "job"
        yield "second job", loaded + loaded, "job"
        yield "truncated arguments", loaded.replace(arguments, arguments[:-3]), "job"
        yield "nested state", loaded.replace(state, b"\tmetadata = {\n\t" + state + b"\t}\n"), "job"
        yield "empty duplicate path", loaded.replace(state, b"\tpath = \n" + state), "job"
        yield "duplicate arguments", loaded.replace(arguments, arguments * 2), "job"
        yield "duplicate environment", loaded.replace(environment, environment * 2), "environment"
        hidden = b"\tinherited environment = {\n\t\tA => benign\r\tpath = private\n\t}\n"
        yield "hidden structural separator", loaded[:-2] + hidden + loaded[-2:], "job"
        for separator in (b"\r", b"\r\n", "\u2028".encode()):
            yield repr(separator), loaded.replace(b"\n\t\tserve", separator + b"\t\tserve"), "job"

    def test_identity(self):
        runtime = self.runtime
        runner, answers = self.installed()
        with patch.dict(os.environ, {"USER": "host"}, clear=True):
            original = runner.identity()
            job, ps, by_pid, by_port = answers
            loaded = answers[job][1]
            state = b"\tstate = running\n"
            metadata = (b"\n\tmetadata = {\n\t\tstate = ignored\n\t\tmore = {\n"
                        b"\t\t\tvalue = literal { and } \n\t\t}\n\t}\n"
                        b"\tcomment = text with { and } \n")
            for output in (loaded[:-1], loaded.replace(state, metadata + state), loaded.replace(
                    state, f"\tprogram = {runner.launcher}\n".encode() + state)):
                with patch.dict(answers, {job: (0, output, b"")}):
                    self.assertEqual(runner.identity(), original)
            for case, output, stage in (*self.malformed_jobs(loaded), ("conflicting stderr", loaded, "job")):
                status = (0, output, b"fixture stderr" if case == "conflicting stderr" else b"")
                with self.subTest(case=case), patch.dict(answers, {job: status}), \
                     redirect_stdout(StringIO()) as stdout, redirect_stderr(StringIO()) as stderr:
                    with self.assertRaises(RuntimeError):
                        runner.identity()
                    prefix = r"pass identity job [0-9]+\.[0-9]{3}s\n" if stage == "environment" else ""
                    self.assertRegex(stdout.getvalue(), rf"\A{prefix}fail identity {stage}\n\Z")
                    self.assertEqual(stderr.getvalue(), "")
            header = b"\tenvironment = {\n"
            xpc = b"\t\tXPC_SERVICE_NAME => pixel-agent-pals\n"
            rate = b"\t\tOSLogRateLimit => 64\n"
            for rows in (xpc + rate, xpc, rate, rate.replace(b"64", b"1"), rate.replace(b"64", b"999")):
                with patch.dict(answers, {job: (0, loaded.replace(header, header + rows), b"")}):
                    self.assertEqual(runner.identity(), original)
            plist = plistlib.loads(runner.plist.read_bytes())
            path_row = f"\t\tPATH => {plist['EnvironmentVariables']['PATH']}\n".encode()
            valid = loaded.replace(header, header + rate, 1)
            for name, row in (("OSLogRateLimit", rate), ("PATH", path_row)):
                end = valid.index(row) + len(row) - 1
                for separator in (b"\n", b"\r\n", b"\r", "\u2028".encode()):
                    changed = valid[:end] + separator + valid[end + 1:]
                    with self.subTest(name=name, separator=separator), patch.dict(answers, {job: (0, changed, b"")}):
                        if separator == b"\n":
                            self.assertEqual(runner.identity(), original)
                        else:
                            with redirect_stdout(StringIO()) as stdout, self.assertRaises(RuntimeError):
                                runner.identity()
                            self.assertTrue(stdout.getvalue().endswith("fail identity environment\n"))
            invalid = [rate + rate, xpc + xpc, xpc + rate + b"\t\tUNKNOWN => value\n",
                       xpc.replace(b"pixel-agent-pals", b"wrong") + rate]
            for value in ("", "0", "01", "1000", "9" * 400, "+1", "-1", " 1", "1 ", "1.5", "６４", "text"):
                invalid.append(rate.replace(b"64", value.encode()))
            for rows in invalid:
                with patch.dict(answers, {job: (0, loaded.replace(header, header + rows), b"")}):
                    with self.assertRaises(RuntimeError):
                        runner.identity()
            for name, value in plist["EnvironmentVariables"].items():
                row = f"\t\t{name} => {value}\n".encode()
                for replacement in (b"", f"\t\t{name} => wrong\n".encode()):
                    with patch.dict(answers, {job: (0, loaded.replace(row, replacement), b"")}):
                        with self.assertRaises(RuntimeError):
                            runner.identity()
            with patch.dict(answers, {ps: (0, answers[ps][1].replace(b"/usr/bin/python3", b"/opt/Python"), b"")}):
                self.assertEqual(runner.identity()[:3], original[:3])
            for target in (by_pid, by_port):
                listing = answers[target][1].replace(b"p42\n", b"p42\nf12\n")
                with patch.dict(answers, {target: (0, listing, b"")}):
                    self.assertEqual(runner.identity(), original)
            passed = ""
            for stage, target, before, after in (
                ("job", job, b"path = ", b"path = private-"),
                ("environment", job, header, header + b"\t\tOSLogRateLimit => private\n"),
                ("process", ps, b"python3", b"private"),
                ("listener", by_port, b"127.0.0.1", b"private"),
            ):
                stdout, stderr = StringIO(), StringIO()
                bad = answers[target][1].replace(before, after)
                with patch.dict(answers, {target: (0, bad, b"")}), redirect_stdout(stdout), redirect_stderr(stderr):
                    with self.assertRaises(RuntimeError):
                        runner.identity()
                self.assertRegex(stdout.getvalue(), rf"\A{passed}fail identity {stage}\n\Z")
                self.assertEqual(stderr.getvalue(), "")
                passed += rf"pass identity {stage} [0-9]+\.[0-9]{{3}}s\n"
            plist["EnvironmentVariables"]["OSLogRateLimit"] = "64"
            for path, replacement in ((runner.plist, plistlib.dumps(plist)),
                                      (runner.archive, b"wrong"), (runner.app / "pals.py", b"changed"),
                                      (runner.plist, plistlib.dumps({"EnvironmentVariables": {"PATH": "/other"}}))):
                saved = path.read_bytes()
                path.write_bytes(replacement)
                with self.assertRaises(RuntimeError):
                    runner.identity()
                path.write_bytes(saved)
            entry = runner.app / "pals.py"
            entry.chmod(0o755)
            with self.assertRaises(RuntimeError):
                runner.identity()
            entry.chmod(0o644)
            extra = entry.with_name("extra")
            extra.touch()
            with self.assertRaises(RuntimeError):
                runner.identity()
            extra.unlink()
            for index, before, after in (
                (0, b"pid = 42", b"pid = 42\n\tpid = 42"),
                (2, b"127.0.0.1", b"*"),
                (3, b"7357\n", b"7357\np43\nn127.0.0.1:7357\n"),
            ):
                target = list(answers)[index]
                code, payload, stderr = answers[target]
                answers[target] = code, payload.replace(before, after), stderr
                with self.assertRaises(RuntimeError):
                    runner.identity()
                answers[target] = code, payload, stderr
            code, payload, stderr = answers[ps]
            answers[ps] = code, payload.replace(b"08:09:10", b"08:09:11"), stderr
            self.assertNotEqual(runner.identity(), original)
        good = b"It shows your Claude Code agents.\n"
        runtime.discovery(good, [runtime.CASE.banner])
        for bad in (b"It shows your Codex sessions.\n", good + good, b""):
            with self.assertRaises(RuntimeError):
                runtime.discovery(bad, [runtime.CASE.banner])

    def test_listing_markers(self):
        runner = self.runtime.Run(self.root, "a" * 40)
        marker = runner.root / "listing-called"
        self.assertEqual(runner.listings(), 0)
        for body, count in ((b"called\n", 1), (b"called\ncalled\n", 2)):
            with self.subTest(body=body):
                marker.write_bytes(body)
                self.assertEqual(runner.listings(), count)
        for body in (b"called\\n", b"called", b"called\r\n", b"called\nother\n"):
            with self.subTest(body=body):
                marker.write_bytes(body)
                with self.assertRaises(RuntimeError):
                    runner.listings()

    def test_frames(self):
        runtime = self.runtime
        runner = runtime.Run(self.root, "a" * 40)
        runner.port, runner.key = 7357, "A" * 22
        desk = {"id": "claude-desk", "name": "Garden", "family": "opus"}
        good = {"now": 200.0, "rooms": [{"agents": [desk]}], "home": []}
        detail = {"id": "claude-desk", "family": "opus", "message": "Garden reply"}
        route = "agent/claude-desk.json"
        deadline = float("inf")

        def fetch(port, key, path, limit, status=200):
            self.assertEqual(port, 7357)
            if key != runner.key:
                self.assertEqual(key, "B" + "A" * 21)
                runtime.require(status == 404 and path != allowed)
                return "text/plain", b"Not found"
            return "application/json", json.dumps(frame if path == "state.json" else panel).encode()

        frame, panel, allowed = good, detail, None
        with patch.object(runtime.r, "fetch", side_effect=fetch) as wire:
            self.assertEqual(runner.sample(deadline, 199.0, populated=True)["now"], 200.0)
            runtime.r.read_detail(runner.port, runner.key, deadline, runtime.CASE)
            runner.denials(deadline)
            self.assertEqual([call.args[2] for call in wire.call_args_list[-4:]], ["", "scan", "state.json", route])
            for frame in (dict(good, claudePending=True), dict(good, now=198), dict(good, now=None),
                          dict(good, rooms=[{"agents": [desk, desk]}]), dict(good, reply="Garden reply"),
                          dict(good, error="refresh stopped"), dict(good, home=[desk])):
                with self.assertRaises(RuntimeError):
                    runner.sample(deadline, 199.0, populated=True)
            panel = dict(detail, message="Garden draft")
            with self.assertRaises(ValueError):
                runtime.r.read_detail(runner.port, runner.key, deadline, runtime.CASE)
            allowed = route
            with self.assertRaises(RuntimeError):
                runner.denials(deadline)

    def sample_inputs(self, runner):
        source = runner.root / ".claude"
        (source / "projects").mkdir(parents=True)
        (source / "listing.json").write_bytes(b"[]")
        self.runtime.r.seed_claude(runner.root)
        (runner.root / "listing-refusal").write_bytes(b"refused\\n")
        runner.sources = runner.inputs()

    def test_calls(self):
        runtime = self.runtime
        runner, answers = self.installed()
        self.sample_inputs(runner)
        ready = ("/usr/bin/python3", "-IB", "-c", runtime.READINESS, str(runner.app), "7357")
        answers[ready] = 0, b"", b""
        with patch.dict(os.environ, {"USER": "host"}, clear=True), patch.object(runtime, "invoke") as invoke_cli:
            runner.original = runner.identity()
            job = next(iter(answers))
            bad = answers[job][1].replace(b"\t\tPATH =>", b"\t\tOSLogRateLimit => 0\n\t\tPATH =>")
            loaded = answers[job][1]
            for args in ((), ("uninstall",)):
                for case, output, _ in self.malformed_jobs(loaded):
                    with self.subTest(case=case, args=args), patch.dict(answers, {job: (0, output, b"")}):
                        with self.assertRaises(RuntimeError):
                            runner.call(*args)
                        invoke_cli.assert_not_called()
                with patch.dict(answers, {job: (0, bad, b"")}):
                    with self.assertRaises(RuntimeError):
                        runner.call(*args)
                    invoke_cli.assert_not_called()
                for path in (runner.plist, runner.launcher, runner.cli, runner.app, runner.app / "pals.py"):
                    swapped = path.with_name(path.name + ".saved")
                    path.rename(swapped)
                    try:
                        path.symlink_to(swapped)
                        with self.assertRaises(RuntimeError):
                            runner.call(*args)
                    finally:
                        path.unlink()
                        swapped.rename(path)
                for target in list(answers)[:4]:
                    baseline = answers[target]
                    answers[target] = 1, b"", b"secret"
                    with self.assertRaises(RuntimeError):
                        runner.call(*args)
                    answers[target] = baseline
            answers[ready] = 1, b"", b"secret"
            with self.assertRaises(RuntimeError):
                runner.call()
            invoke_cli.assert_not_called()
            answers[ready] = 0, b"", b""
            probe = runtime.probe

            def after_readiness(*args, **kwargs):
                result = probe(*args, **kwargs)
                if args == ready:
                    answers[job] = 0, loaded[:-2], b""
                return result

            with patch.dict(answers), patch.object(runtime, "probe", side_effect=after_readiness):
                with self.assertRaises(RuntimeError):
                    runner.call()
                self.assertEqual(answers[job][1], loaded[:-2])
                invoke_cli.assert_not_called()
            invoke_cli.return_value = subprocess.CompletedProcess((), 0, b"saved link", b"")
            self.assertEqual(runner.call(), b"saved link")
            self.assertEqual(runner.call("uninstall"), b"saved link")
            for recorded, phase in zip(invoke_cli.call_args_list, ("reopen", "uninstall")):
                self.assertEqual(recorded.args[0], str(runner.cli))
                env = recorded.kwargs["env"]
                self.assertNotIn("PIXEL_AGENT_PALS_SOURCE", env)
                self.assertEqual(env["CLAUDE_CONFIG_DIR"], str(runner.root / f"{phase}-claude"))

    def test_invoke(self):
        invoke = self.runtime.invoke
        timeout = subprocess.TimeoutExpired("fixture", 90)
        interrupted = KeyboardInterrupt("fixture")
        gone = ProcessLookupError("fixture")
        denied = PermissionError("fixture")
        unavailable = FileNotFoundError("fixture")
        for failure, reaped, signal_error, spawn_error, expected, steps in (
            (timeout, False, None, None, timeout, ["communicate", "kill group", "wait"]),
            (interrupted, False, None, None, interrupted, ["communicate", "check child", "kill group", "wait"]),
            (interrupted, True, None, None, interrupted, ["communicate", "wait"]),
            (interrupted, "unconfirmed", None, None, interrupted, ["communicate", "check child", "wait"]),
            (interrupted, "exited", None, None, interrupted, ["communicate", "check child", "wait"]),
            (timeout, False, gone, None, timeout, ["communicate", "kill group", "wait"]),
            (timeout, False, denied, None, denied, ["communicate", "kill group", "kill child", "wait"]),
            (None, False, None, unavailable, unavailable, []),
            (None, False, None, None, None, ["communicate"]),
        ):
            with self.subTest(failure=failure, reaped=reaped, signal_error=signal_error, spawn_error=spawn_error):
                child = MagicMock(pid=4242, returncode=None)
                child.__enter__.return_value = child
                running = {"leader", "helper"}
                calls = []

                def communicate(*, timeout):
                    self.assertEqual(timeout, 90)
                    calls.append("communicate")
                    if failure:
                        if reaped:
                            running.remove("leader")
                        if reaped is True:
                            child.returncode = 0
                        raise failure
                    child.returncode = 7
                    return b"fixture stdout\xff", b"fixture stderr\xfe"

                def check_child(pid, flags):
                    self.assertEqual((pid, flags), (4242, os.WNOHANG))
                    calls.append("check child")
                    if reaped == "unconfirmed":
                        raise ChildProcessError
                    if reaped == "exited":
                        return pid, 0
                    return 0, 0

                def kill_group(pid, sig):
                    self.assertEqual((pid, sig), (4242, signal.SIGKILL))
                    self.assertIn("leader", running)
                    calls.append("kill group")
                    if signal_error is not denied:
                        running.clear()
                    if signal_error:
                        raise signal_error

                def kill_child():
                    calls.append("kill child")
                    running.remove("leader")

                def wait():
                    self.assertNotIn("leader", running)
                    calls.append("wait")

                child.communicate.side_effect = communicate
                child.kill.side_effect = kill_child
                child.wait.side_effect = wait
                with patch("subprocess.Popen", return_value=child, side_effect=spawn_error) as spawn, \
                     patch("os.killpg", side_effect=kill_group), patch("os.waitpid", side_effect=check_child):
                    if expected is None:
                        result = invoke("fixture", env={}, cwd=self.root, timeout=90)
                        self.assertEqual((result.args, result.returncode, result.stdout, result.stderr),
                                         (("fixture",), 7, b"fixture stdout\xff", b"fixture stderr\xfe"))
                    else:
                        with self.assertRaises(type(expected)) as caught:
                            invoke("fixture", env={}, cwd=self.root, timeout=90)
                        self.assertIs(caught.exception, expected)
                self.assertEqual(calls, steps)
                spawn.assert_called_once_with(("fixture",), env={}, cwd=self.root, stdin=subprocess.DEVNULL,
                                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
                if spawn_error is None:
                    child.__enter__.assert_called_once()
                    child.__exit__.assert_called_once()
                if failure and not reaped and signal_error is not denied:
                    self.assertEqual(running, set())

    def test_cleanup(self):
        runtime = self.runtime
        runner, answers = self.installed()
        self.sample_inputs(runner)
        secret = "private-key-that-must-stay-out"
        sentinel = self.root / "preserve"
        sentinel.write_bytes(b"keep")
        uid = os.getuid()
        target, ps = list(answers)[:2]
        domain = ("/bin/launchctl", "print", runner.domain)
        answers[domain] = 0, f"{runner.domain} = {{\n}}\n".encode(), b""
        with patch.dict(os.environ, {"USER": "host"}, clear=True):
            runner.original = runner.identity()
        answers[target] = 113, b"", f'Could not find service "pixel-agent-pals" in domain for user gui: {uid}\n'.encode()
        answers[ps] = 1, b"", b""
        retired = runner.root / "retired-data"
        runner.data.rename(retired)
        runner.plist.unlink()
        runner.cli.unlink()
        for outcome in ("pass", "timeout", "interrupt", "partial", "uninstall", "domain", "pid", "socket", "path", "source"):
            with self.subTest(outcome=outcome):
                stdout, stderr = StringIO(), StringIO()
                if outcome == "path":
                    runner.cli.symlink_to(retired)
                extra = runner.root / ".claude" / "unknown"
                if outcome == "source":
                    extra.write_bytes(b"added")
                record = "\tenvironment = {\n\t}\n" if outcome == "domain" else "}\n"
                answers[domain] = 0, f"{runner.domain} = {{\n{record}".encode(), b""
                answers[ps] = (0, b"still running", b"") if outcome == "pid" else (1, b"", b"")
                early = {"timeout": subprocess.TimeoutExpired(secret, 1), "interrupt": KeyboardInterrupt(secret),
                         "partial": RuntimeError(secret)}.get(outcome)
                with patch.object(runtime, "preflight", return_value=self.root), patch.object(runtime, "event", return_value="a" * 40), \
                     patch.object(runtime, "Run", return_value=runner), patch.object(runner, "install", side_effect=early), \
                     patch.object(runner, "observe", return_value=200), patch.object(runner, "reopen"), \
                     patch.object(runner, "call", side_effect=RuntimeError(secret) if outcome == "uninstall" else None) as call, \
                     patch.object(runtime.r, "connect_result", return_value=0 if outcome == "socket" else errno.ECONNREFUSED), \
                     patch.object(runtime.r, "pause", side_effect=TimeoutError), patch.dict(os.environ, {"USER": "host"}, clear=True), \
                     redirect_stdout(stdout), redirect_stderr(stderr):
                    self.assertEqual(runtime.native(), 0 if outcome == "pass" else 1)
                if early is not None:
                    call.assert_not_called()
                else:
                    call.assert_called_once_with("uninstall")
                markers = {line for line in stdout.getvalue().splitlines() if line.endswith(" cleanup")}
                self.assertEqual(markers, {"pass cleanup" if outcome == "pass" else
                                           "skipped cleanup" if early is not None else "fail cleanup"})
                self.assertNotIn(secret, stdout.getvalue() + stderr.getvalue())
                self.assertEqual(sentinel.read_bytes(), b"keep")
                if outcome == "path":
                    runner.cli.unlink()
                if outcome == "source":
                    extra.unlink()

    def test_preflight(self):
        runtime = self.runtime
        home = self.root
        uid = home.stat().st_uid
        account = type("Account", (), dict(pw_name="host", pw_uid=uid, pw_dir=str(home)))()
        env = dict(GITHUB_ACTIONS="true", RUNNER_OS="macOS", HOST_ENVIRONMENT="github-hosted",
                   HOME=str(home), USER="host", LOGNAME="host", PATH="/usr/bin:/bin")
        domain = f"gui/{uid}"
        missing = f'Bad request.\nCould not find service "pixel-agent-pals" in domain for user gui: {uid}\n'.encode()
        responses = {
            ("/usr/bin/id", "-un"): (0, b"host\n", b""),
            ("/usr/bin/xcode-select", "-p"): (0, b"/Applications/Xcode.app/Contents/Developer\n", b""),
            ("/usr/bin/python3", "-IS", "-c", "import sys; print('%d.%d' % sys.version_info[:2])"): (0, b"3.9\n", b""),
            ("/bin/launchctl", "print", domain): (0, f"{domain} = {{\n}}\n".encode(), b""),
            ("/bin/launchctl", "print", domain + "/pixel-agent-pals"): (113, b"", missing),
        }

        def check(variables=env, changes=None, effective=uid, shadow=None, accept=False, late=False, failure=None):
            replies = responses.copy()
            if changes and not late:
                replies.update(changes)

            def command(*args, **_):
                return subprocess.CompletedProcess(args, *replies[args])

            def lookup(name, *, path):
                if name in ("claude", "codex", "pixel-agent-pals"):
                    return None
                return shadow if name == "tar" and shadow else "/bin/" + name if name in {
                    "sh", "launchctl", "mkdir", "rm", "mv", "chmod", "ln", "cat"} else "/usr/bin/" + name

            with patch.dict(os.environ, variables, clear=True), patch.object(sys, "platform", "darwin"), \
                 patch("os.getuid", return_value=uid), patch("os.geteuid", return_value=effective), \
                 patch("pwd.getpwuid", return_value=account), patch("pwd.getpwnam", return_value=account), \
                 patch.object(runtime, "probe", side_effect=command), patch("shutil.which", side_effect=lookup), \
                 patch.object(runtime.Run, "install") as install, patch("builtins.print") as output:
                if accept:
                    self.assertEqual(runtime.preflight(), home)
                elif late:
                    runner = runtime.Run(runtime.preflight(), "a" * 40)
                    if changes:
                        replies.update(changes)
                        self.assertFalse(runner.cli.exists())
                    else:
                        sentinel = runner.cli
                        sentinel.parent.mkdir(parents=True, exist_ok=True)
                        sentinel.write_bytes(b"keep")
                    with self.assertRaises(RuntimeError):
                        runner.before_install()
                    if not changes:
                        self.assertEqual(sentinel.read_bytes(), b"keep")
                else:
                    with self.assertRaises(RuntimeError):
                        runtime.preflight()
                    if failure:
                        self.assertEqual(output.call_args.args, (f"fail {failure}",))
                install.assert_not_called()

        check(accept=True)
        rows = "\t\tA => \n\t\tB => x \n"
        self.assertEqual(runtime.environment_block(""), {})
        self.assertEqual(runtime.environment_block(rows), {"A": "", "B": "x "})
        for body in ("\n", rows + "\n", rows[:-1]):
            with self.subTest(body=body), self.assertRaises(RuntimeError):
                runtime.environment_block(body)
        for body in ("", rows):
            output = f"{domain} = {{\n\tenvironment = {{\n{body}\t}}\n}}\n".encode()
            check(changes={("/bin/launchctl", "print", domain): (0, output, b"")}, accept=True)
        for separator in "\r\v\f\x1c\x1d\x1e\x85\u2028\u2029":
            with self.subTest(separator=separator):
                body = f"\t\tA => x{separator}\t\tCODEX_HOME => /other\n"
                output = f"{domain} = {{\n\tenvironment = {{\n{body}\t}}\n}}\n".encode()
                check(changes={("/bin/launchctl", "print", domain): (0, output, b"")})
        gui = ("/bin/launchctl", "print", domain)
        opener = f"{domain} = {{\n"
        environment = f"\tenvironment = {{\n{rows}\t}}\n"
        metadata = "\tservices = {\n\t\t  42  0  fixture\n\t\tfixture = {\n\t\t\tstate = enabled {value} \n\t\t}\n\t}\n\n"
        full = opener + metadata + environment + "}\n"
        for output in (full, full[:-1]):
            check(changes={gui: (0, output.encode(), b"")}, accept=True)
        for name in ("inherited environment", "default environment"):
            variant = f"\t{name} = {{\n\t\tA => literal = {{\n\t}}\n"
            check(changes={gui: (0, (full[:-2] + variant + "}\n").encode(), b"")}, accept=True)
        malformed = {
            "truncated": full[:-2],
            "extra close": full + "}\n",
            "mismatched close": full.replace("\t}\n}\n", "\t\t}\n}\n"),
            "second record": full + full,
            "duplicate block": opener + environment * 2 + "}\n",
            "displaced header": opener + "\t" + environment + "}\n",
            "malformed header": opener + environment.replace("environment =", "environment=") + "}\n",
        }
        for name in ("environment", "inherited environment", "default environment"):
            for separator in ("\r", "\u2028"):
                malformed[name + repr(separator)] = (opener + f"\tname = fixture{separator}\t{name} = {{\n"
                                                     "\t\tCODEX_HOME => /fixture\n\t}\n}\n")
        for case, output in malformed.items():
            with self.subTest(case=case):
                check(changes={gui: (0, output.encode(), b"")}, failure="gui domain")
        check(changes={gui: (0, full.encode(), b"conflicting evidence")}, failure="gui domain")
        self.assertEqual(list(home.iterdir()), [])
        check(changes={gui: (0, full[:-2].encode(), b"")}, late=True)
        check(dict(env, HOST_ENVIRONMENT="self-hosted"))
        check(effective=uid + 1)
        check(dict(env, HOME=str(home / "other")))
        check(dict(env, PIXEL_AGENT_PALS_HOME="/unverified"))
        check(dict(env, PYTHONPATH="/unverified"))
        check(changes={("/bin/launchctl", "print", domain): (1, b"", b"permission denied")})
        check(changes={("/bin/launchctl", "print", domain): (0,
            f"{domain} = {{\n\tenvironment = {{\n\t\tHOME => /unverified\n\t}}\n}}\n".encode(), b"")})
        target = ("/bin/launchctl", "print", domain + "/pixel-agent-pals")
        check(changes={target: (113, b"", b"permission denied")})
        check(changes={target: (0, b"", b"")})
        for message in (missing, missing[:-1], missing.removeprefix(b"Bad request.\n"),
                        missing.removeprefix(b"Bad request.\n")[:-1]):
            check(changes={target: (113, b"", message)}, accept=True)
        for message in (missing.replace(b"\n", b"\r\n"), missing[:-1] + b"\r", missing + b"\n",
                        missing + b"unexpected\n", missing.replace(b"Bad request.\n", b"\n")):
            with self.subTest(vacancy=message):
                check(changes={target: (113, b"", message)}, failure="label vacancy")
        check(changes={target: (113, b"unexpected", missing)}, failure="label vacancy")
        check(changes={("/usr/bin/xcode-select", "-p"): (1, b"", b"")})
        check(shadow="/usr/local/bin/tar")
        for collision in ("Library/LaunchAgents/pixel-agent-pals.plist", ".local/share/pixel-agent-pals",
                          ".claude.json", ".codex", ".local/bin/claude", ".curlrc"):
            leaf = home / collision
            leaf.parent.mkdir(parents=True, exist_ok=True)
            leaf.write_bytes(b"keep")
            check()
            self.assertEqual(leaf.read_bytes(), b"keep")
            leaf.unlink()
        (home / ".claude").symlink_to(home / "missing")
        check()
        (home / ".claude").unlink()
        check(late=True)
        runner = runtime.Run(home, "a" * 40)
        runner.stub.parent.mkdir()
        runner.stub.write_bytes(b"not the fixture")
        runner.stub.chmod(0o700)
        with patch.dict(os.environ, env, clear=True), self.assertRaises(RuntimeError):
            runner.environment("install")

    def test_event(self):
        runtime = self.runtime
        sha, base, head = "a" * 40, "b" * 40, "c" * 40
        path = self.root / "event.json"
        home_repo = {"full_name": runtime.REPO}
        event_payload = {"repository": home_repo, "sender": {"login": "actor"}}
        pr = dict(event_payload, number=256, pull_request={
            "number": 256, "base": {"repo": home_repo, "ref": "main", "sha": base},
            "head": {"repo": {"full_name": "contributor/fork"}, "ref": "proof", "sha": head},
        })
        push = dict(event_payload, ref="refs/heads/main", after=sha, deleted=False)
        env = dict(GITHUB_REPOSITORY=runtime.REPO, GITHUB_EVENT_PATH=str(path), GITHUB_SHA=sha, EXPECTED_SHA=sha,
                   GITHUB_ACTOR="actor", GITHUB_TRIGGERING_ACTOR="rerunner", GITHUB_RUN_ID="10", GITHUB_RUN_ATTEMPT="2")
        pr_env = dict(env, GITHUB_EVENT_NAME="pull_request", GITHUB_REF="refs/pull/256/merge",
                      GITHUB_BASE_REF="main", GITHUB_HEAD_REF="proof", EXPECTED_HEAD_REPO="contributor/fork")
        push_env = dict(env, GITHUB_EVENT_NAME="push", GITHUB_REF="refs/heads/main")
        parents = f"{sha} {base} {head}"

        def check(payload, variables, ancestry=parents, dirty=b"", accepted=False):
            path.write_text(json.dumps(payload))
            answers = {("rev-parse", "HEAD"): sha.encode(), ("status", "--porcelain", "--untracked-files=all"): dirty,
                       ("rev-list", "--parents", "-n", "1", "HEAD"): ancestry.encode()}
            with patch.dict(os.environ, variables, clear=True), patch.object(runtime, "git",
                    side_effect=lambda *args: answers[args]), patch("builtins.print") as output:
                if accepted:
                    self.assertEqual(runtime.event(), sha)
                    evidence = json.loads(output.call_args.args[0].removeprefix("event "))
                    self.assertEqual((evidence["actor"], evidence["triggering_actor"], evidence["attempt"]),
                                     ("actor", "rerunner", 2))
                else:
                    with self.assertRaises(RuntimeError):
                        runtime.event()
                    output.assert_not_called()
                    with patch.object(runtime, "preflight", return_value=self.root), patch.object(runtime, "Run") as install:
                        self.assertEqual(runtime.native(), 1)
                        install.assert_not_called()

        check(pr, pr_env, accepted=True)
        check(push, push_env, accepted=True)
        for payload, variables, ancestry, dirty in (
            ({}, pr_env, parents, b""),
            (dict(pr, repository={"full_name": "other/repo"}), pr_env, parents, b""),
            (dict(pr, number=257), pr_env, parents, b""),
            (pr, dict(pr_env, GITHUB_REF="refs/pull/257/merge"), parents, b""),
            (pr, dict(pr_env, EXPECTED_HEAD_REPO="other/repo"), parents, b""),
            (pr, pr_env, parents, b"?? untracked"),
            (dict(push, after=head), push_env, parents, b""),
            (pr, pr_env, f"{sha} {base}", b""),
            (pr, pr_env, f"{sha} {head} {base}", b""),
            (pr, pr_env, f"{sha} {'d' * 40} {head}", b""),
            (pr, dict(pr_env, EXPECTED_SHA=head), parents, b""),
            (pr, dict(pr_env, GITHUB_ACTOR=""), parents, b""),
        ):
            with self.subTest(payload=payload, variables=variables, ancestry=ancestry, dirty=dirty):
                check(payload, variables, ancestry, dirty)


def run(runtime):
    Checks.runtime = runtime
    result = unittest.TextTestRunner().run(unittest.defaultTestLoader.loadTestsFromTestCase(Checks))
    if not result.wasSuccessful():
        sys.exit(1)
    print("pass self-test")
