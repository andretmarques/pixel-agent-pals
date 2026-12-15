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
from contextlib import contextmanager, redirect_stdout, redirect_stderr
from io import StringIO
from pathlib import Path
from unittest.mock import MagicMock, Mock, call, patch


class Checks(unittest.TestCase):
    def setUp(self):
        runtime = self.runtime
        for target in ("subprocess.Popen", "socket.socket", "pathlib.Path.home",
                       "pwd.getpwuid", "pwd.getpwnam", "os.kill", "os.killpg", "os.waitpid",
                       "signal.signal", "signal.getsignal", "os.getpgrp", "subprocess.run"):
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
        clean = b"\tinherited environment = {\n\t\tPATH => /usr/bin:/bin\n\t}\n"
        for name in (b"inherited environment", b"default environment"):
            header = b"\t" + name + b" = "
            block = header + b"{\n\t}\n"
            scalar = header + b"value\n"
            prefix = clean if name == b"default environment" else b""
            for rows in (b"PYTHONPATH => private", b"CODEX_HOME => private", b"HOME => /wrong",
                         b"PATH => /bin\n\t\tPATH => /bin", b"malformed row"):
                invalid = block.replace(b"\t}\n", b"\t\t" + rows + b"\n\t}\n")
                yield f"{name!r} {rows!r}", loaded[:-2] + invalid + loaded[-2:], "environment"
                if prefix:
                    yield f"clean first, then {name!r} {rows!r}", loaded[:-2] + prefix + invalid + loaded[-2:], "environment"
            for form, invalid in (("repeated", block * 2), ("scalar", scalar), ("mixed", scalar + block)):
                yield f"{name!r} {form}", loaded[:-2] + prefix + invalid + loaded[-2:], "environment"
        hidden = b"\tinherited environment = {\n\t\tA => benign\r\tpath = private\n\t}\n"
        yield "hidden structural separator", loaded[:-2] + hidden + loaded[-2:], "job"
        for separator in (b"\r", b"\r\n", "\u2028".encode()):
            yield repr(separator), loaded.replace(b"\n\t\tserve", separator + b"\t\tserve"), "job"

    def admitted_jobs(self, loaded, home):
        for rows in (b"", (f"\t\tHOME => {home}\n".encode() + b"\t\tPATH => /usr/bin:/bin\n"
                           b"\t\tEMPTY => \n\t\tTRAILING => value \n\t\tA => literal = {\n")):
            inherited, default = (b"\t" + name + b" = {\n" + rows + b"\t}\n"
                                  for name in (b"inherited environment", b"default environment"))
            for blocks in (b"", inherited, default, inherited + default, default + inherited):
                yield loaded[:-2] + blocks + loaded[-2:]

    @contextmanager
    def rejected_identity(self, stage, *, after_readiness=False):
        with redirect_stdout(StringIO()) as stdout, redirect_stderr(StringIO()) as stderr:
            with self.assertRaises(RuntimeError):
                yield
        passed = ("job", "environment", "process", "listener") if after_readiness else ()
        if stage == "environment":
            passed += ("job",)
        prefix = "".join(rf"pass identity {name} [0-9]+\.[0-9]{{3}}s\n" for name in passed)
        self.assertRegex(stdout.getvalue(), rf"\A{prefix}fail identity {stage}\n\Z")
        self.assertEqual(stderr.getvalue(), "")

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
                with self.subTest(case=case), patch.dict(answers, {job: status}), self.rejected_identity(stage):
                    runner.identity()
            for output in self.admitted_jobs(loaded, runner.home):
                with patch.dict(answers, {job: (0, output, b"")}):
                    self.assertEqual(runner.identity(), original)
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
        runtime.discovery(good, [runtime.r.CASES["claude"].banner])
        for bad in (b"It shows your Codex sessions.\n", good + good, b""):
            with self.assertRaises(RuntimeError):
                runtime.discovery(bad, [runtime.r.CASES["claude"].banner])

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
            runtime.r.read_detail(runner.port, runner.key, deadline, runtime.r.CASES["claude"])
            runner.denials(deadline)
            self.assertEqual([call.args[2] for call in wire.call_args_list[-4:]], ["", "scan", "state.json", route])
            for frame in (dict(good, claudePending=True), dict(good, now=198), dict(good, now=None),
                          dict(good, rooms=[{"agents": [desk, desk]}]), dict(good, reply="Garden reply"),
                          dict(good, error="refresh stopped"), dict(good, home=[desk])):
                with self.assertRaises(RuntimeError):
                    runner.sample(deadline, 199.0, populated=True)
            panel = dict(detail, message="Garden draft")
            with self.assertRaises(ValueError):
                runtime.r.read_detail(runner.port, runner.key, deadline, runtime.r.CASES["claude"])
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
            invoke_cli.side_effect = AssertionError("CLI invoked after ownership changed")
            for args in ((), ("uninstall",)):
                for case, output, stage in self.malformed_jobs(loaded):
                    with self.subTest(case=case, args=args), patch.dict(answers, {job: (0, output, b"")}):
                        with self.rejected_identity(stage):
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

            for case, changed, stage in self.malformed_jobs(loaded):
                def after_readiness(*args, **kwargs):
                    result = probe(*args, **kwargs)
                    if args == ready:
                        self.assertEqual(kwargs, {"env": runner.environment("reopen"), "cwd": runner.root})
                        answers[job] = 0, changed, b""
                    return result

                with self.subTest(after_readiness=case), patch.dict(answers), \
                     patch.object(runtime, "probe", side_effect=after_readiness):
                    with self.rejected_identity(stage, after_readiness=True):
                        runner.call()
                    self.assertEqual(answers[job][1], changed)
                    invoke_cli.assert_not_called()
            invoke_cli.side_effect = None
            invoke_cli.return_value = subprocess.CompletedProcess((), 0, b"saved link", b"")
            for output in self.admitted_jobs(loaded, runner.home):
                invoke_cli.reset_mock()
                with patch.dict(answers, {job: (0, output, b"")}):
                    self.assertEqual(runner.call(), b"saved link")
                    self.assertEqual(runner.call("uninstall"), b"saved link")
                self.assertEqual(invoke_cli.call_count, 2)
                for recorded, phase, args in zip(invoke_cli.call_args_list, ("reopen", "uninstall"), ((), ("uninstall",))):
                    env = runner.environment(phase)
                    self.assertNotIn("PIXEL_AGENT_PALS_SOURCE", env)
                    self.assertEqual(env["CLAUDE_CONFIG_DIR"], str(runner.root / f"{phase}-claude"))
                    self.assertEqual(recorded.args, (str(runner.cli), *args))
                    self.assertEqual(recorded.kwargs, {"env": env, "cwd": runner.root, "timeout": 15})

    def test_invoke(self):
        runtime = self.runtime
        runner = runtime.Run(self.root, "a" * 40)
        install = ("/bin/sh", str(runner.script), "--local", "--port", "7357")
        gone = ProcessLookupError("private fixture")
        denied = PermissionError("private fixture")
        raw = KeyboardInterrupt("private fixture")
        lost = ChildProcessError("private fixture")
        missing = FileNotFoundError("private fixture")
        probe_args = ("/bin/launchctl", "print", runner.domain)
        signals = (*runtime.r.SIGNALS, signal.SIGALRM)
        cli, uninstall = (str(runner.cli),), (str(runner.cli), "uninstall")
        stdout, stderr = b"fixture stdout\xff", b"fixture stderr\xfe"
        ps = ("/bin/ps", "-A", "-o", "pgid=")
        def listing(output, status=0, error=b""):
            return subprocess.CompletedProcess(ps, status, output, error)
        absent = listing(b" 900\n\t73\n")
        present = listing(absent.stdout + b"4242\n")
        clears = dict(snapshots=(present, absent), expect_clear=True)
        def is_absent(reply):
            return (isinstance(reply, subprocess.CompletedProcess) and reply.returncode == 0
                    and not reply.stderr and reply.stdout == absent.stdout)
        def finish(complete, _):
            return complete()
        def slice_timeout(_, expire):
            expire()
        deadline = dict(reads=(lambda _, expire: expire(near_deadline=True), slice_timeout),
                        expected_slices=(0.25, 0.125))

        def check(case, outcome, steps, *, reads=(finish,), snapshots=(absent,), command=install, budget=90,
                  pid=4242, sigchld=signal.SIG_DFL, spawn_effect=None, leader="running", group_error=None,
                  wait_error=None, handler=None, signal_at=None, action=runtime.invoke, native=False,
                  native_stage=None, observation=False, expect_clear=False, expect_spawn=True, expect_pipes=True,
                  expected_slices=None, ps_deadlines=None, pause_by=0.5, reap_first=False):
            with self.subTest(case=case):
                previous = {sig: Mock() for sig in signals}
                handlers = {**previous, signal.SIGCHLD: sigchld}
                group_gone = isinstance(group_error, ProcessLookupError)
                helper = group_gone or len(snapshots) != 1 or not is_absent(snapshots[0])
                clock, delivered = 0.0, False
                slices, calls = [], []
                reads, replies = iter(reads), iter(snapshots)
                events = steps.split()
                child = MagicMock(pid=pid, returncode=None)
                child.__enter__.return_value = child
                env = {"HOME": str(self.root)}

                def complete():
                    nonlocal leader
                    leader, child.returncode = "reaped", 7
                    return stdout, stderr
                def deliver(at):
                    nonlocal delivered
                    if handler and (at == signal_at or delivered and at in ("group", "wait", "ps")):
                        delivered = True
                        handlers[handler](handler, None)
                def communicate(*, timeout):
                    calls.append("read")
                    slices.append(timeout)
                    if len(slices) > 2:
                        self.fail("command deadline restarted")
                    def expire(*, near_deadline=False):
                        nonlocal clock
                        clock = budget - 0.125 if near_deadline else clock + timeout
                        raise subprocess.TimeoutExpired(command, timeout, output=stdout, stderr=stderr)
                    try:
                        deliver("read")
                    except KeyboardInterrupt:
                        # CPython may reap while unwinding communicate().
                        complete()
                        raise
                    if reap_first:
                        complete()
                    return next(reads)(complete, expire)
                def kill_group(pid, sig):
                    nonlocal leader, helper
                    self.assertEqual((pid, sig), (4242, signal.SIGKILL))
                    self.assertIn(leader, ("running", "exited"))
                    self.assertNotIn("group", calls)
                    calls.append("group")
                    deliver("group")
                    if group_error is not None:
                        if group_gone:
                            leader, helper = "exited", False
                        raise group_error
                    leader = "exited"
                def kill_child():
                    nonlocal leader
                    self.assertIn(leader, ("running", "exited"))
                    calls.append("child")
                    leader = "exited"
                def wait(*, timeout=None):
                    nonlocal leader, clock
                    self.assertEqual(leader, "exited")
                    self.assertEqual(timeout, 5)
                    calls.append("wait")
                    deliver("wait")
                    if wait_error:
                        raise wait_error
                    clock += 1
                    leader, child.returncode = "reaped", -signal.SIGKILL
                    return child.returncode
                windows = iter(ps_deadlines or ((4, 3.5) if "wait" in events else (5, 4.5)))
                def snapshot(args, **kwargs):
                    nonlocal helper
                    self.assertEqual(leader, "reaped")
                    calls.append("ps")
                    deliver("ps")
                    self.assertEqual(args, ps)
                    self.assertEqual(kwargs, {"stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE,
                                              "stderr": subprocess.PIPE, "env": runtime.SYSTEM,
                                              "cwd": "/", "timeout": next(windows)})
                    reply = next(replies)
                    if isinstance(reply, BaseException):
                        raise reply
                    if not group_gone and is_absent(reply):
                        helper = False
                    return reply
                def sleep(duration):
                    nonlocal clock
                    calls.append("pause")
                    self.assertEqual(duration, 0.5)
                    clock += pause_by
                def spawn_child(*_, **__):
                    if isinstance(spawn_effect, BaseException):
                        raise spawn_effect
                    if spawn_effect:
                        spawn_effect(*command, env=env, cwd=self.root, timeout=budget)
                    deliver("spawn")
                    return child
                def get_handler(sig):
                    deliver(sig)
                    return handlers[sig]
                child.communicate.side_effect = communicate
                child.wait.side_effect = wait
                child.kill.side_effect = kill_child
                if signal_at == "stdout_close":
                    def close_stdout():
                        calls.append("stdout_close")
                        deliver("stdout_close")
                    child.stdout.close.side_effect = close_stdout
                    child.stderr.close.side_effect = lambda: calls.append("stderr_close")
                kwargs = {"env": env, "cwd": self.root}
                if action is not runtime.probe:
                    kwargs["timeout"] = budget
                with patch("subprocess.Popen", side_effect=spawn_child) as spawn, \
                     patch("subprocess.run", side_effect=snapshot), patch("os.getpgrp", return_value=900), \
                     patch("os.killpg", side_effect=kill_group), patch("signal.getsignal", side_effect=get_handler), \
                     patch("signal.signal", side_effect=handlers.__setitem__) as register, \
                     patch("time.monotonic", side_effect=lambda: clock), patch("time.sleep", side_effect=sleep):
                    if handler or native:
                        original = action
                        def action(*args, **kwargs):
                            with patch.object(runtime, "native", side_effect=lambda: original(*args, **kwargs)):
                                return runtime.native_main()
                    if native_stage:
                        native_run = Mock()
                        if native_stage == "install":
                            native_run.install.side_effect = lambda: action(*command, **kwargs)
                        else:
                            native_run.call.side_effect = lambda *_: action(*command, **kwargs)
                        with patch.object(runtime, "preflight", return_value=self.root), \
                             patch.object(runtime, "event", return_value="a" * 40), patch.dict(os.environ, {"INSTALL_MODE": "claude"}), \
                             patch.object(runtime, "Run", return_value=native_run), \
                             redirect_stdout(StringIO()) as output, redirect_stderr(StringIO()) as error:
                            self.assertEqual(runtime.native_main(), outcome)
                        if native_stage == "install":
                            native_run.observe.assert_not_called()
                            native_run.call.assert_not_called()
                            markers = ["fail native", "skipped cleanup"]
                        else:
                            native_run.call.assert_called_once_with("uninstall")
                            markers = ["fail uninstall", "fail native", "fail cleanup"]
                        native_run.cleanup.assert_not_called()
                        self.assertEqual(output.getvalue().splitlines()[-len(markers):], markers)
                        self.assertNotIn("pass native", output.getvalue())
                        self.assertNotIn("pass cleanup", output.getvalue())
                        self.assertNotIn("private fixture", output.getvalue())
                        self.assertEqual(error.getvalue(), "")
                    elif outcome is None:
                        result = action(*command, **kwargs)
                        self.assertEqual((result.args, result.returncode, result.stdout, result.stderr),
                                         (command, 7, stdout, stderr))
                    else:
                        expected = outcome if isinstance(outcome, type) else type(outcome)
                        error = runtime.GroupObservationError if observation else expected
                        with redirect_stdout(StringIO()) as output, redirect_stderr(StringIO()) as stderr_log, self.assertRaises(error) as caught:
                            action(*command, **kwargs)
                        if observation:
                            self.assertIs(type(caught.exception.__cause__), expected)
                            self.assertEqual((output.getvalue(), stderr_log.getvalue()), ("", ""))
                        elif isinstance(outcome, BaseException):
                            self.assertIs(caught.exception, outcome)
                        elif outcome is subprocess.TimeoutExpired:
                            self.assertEqual((caught.exception.cmd, caught.exception.timeout), (command, budget))
                            self.assertEqual((caught.exception.stdout, caught.exception.stderr), (stdout, stderr))
                    if handler or native or native_stage:
                        self.assertEqual(register.call_args_list, [call(sig, runtime.interrupt) for sig in signals]
                                         + [call(sig, previous[sig]) for sig in reversed(signals)])
                        self.assertEqual({sig: handlers[sig] for sig in signals}, previous)
                    else:
                        register.assert_not_called()
                self.assertEqual(calls, events)
                if expect_spawn:
                    spawn.assert_called_once_with(command, env=env, cwd=self.root, stdin=subprocess.DEVNULL,
                                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
                else:
                    spawn.assert_not_called()
                if expect_pipes:
                    child.stdout.close.assert_called_once_with()
                    child.stderr.close.assert_called_once_with()
                child.poll.assert_not_called()
                child.__exit__.assert_not_called()
                self.assertEqual(slices, list(expected_slices or (0.25,) * events.count("read")))
                if expect_clear:
                    self.assertFalse(helper)

        # Startup
        no_spawn = dict(expect_spawn=False, expect_pipes=False)
        check("before spawn", KeyboardInterrupt, "", handler=signal.SIGINT, signal_at=signal.SIGCHLD, **no_spawn)
        check("auto reap", RuntimeError, "", sigchld=signal.SIG_IGN, **no_spawn)
        check("bad PID", RuntimeError, "", pid=1)
        check("nested", RuntimeError, "", spawn_effect=runtime.invoke, expect_pipes=False)
        check("spawn failed", missing, "", spawn_effect=missing, expect_pipes=False)

        # Completion
        check("lost status", lost, "read", reads=(Mock(side_effect=lost),))
        check("raw interrupt", raw, "read", reads=(Mock(side_effect=raw),), reap_first=True)
        check("already reaped", RuntimeError, "read", reads=(slice_timeout,), reap_first=True)
        check("unknown completion", RuntimeError, "read", reads=(lambda *_: (stdout, stderr),))
        check("completed helper", None, "read ps pause ps", **clears)
        check("retry success", None, "read read ps", reads=(slice_timeout, finish), command=cli, budget=15)
        check("native success", None, "read ps", command=cli, budget=15, native=True)
        check("uninstall", None, "read ps", command=uninstall, budget=15)
        check("probe", None, "read ps", command=probe_args, budget=6, action=runtime.probe)

        # Cancellation
        cancelled = "read group wait ps pause ps"
        after_read = dict(reads=(slice_timeout,), signal_at="read", **clears)
        check("int", KeyboardInterrupt, cancelled, handler=signal.SIGINT, **after_read)
        check("exited term", KeyboardInterrupt, cancelled, handler=signal.SIGTERM, leader="exited", **after_read)
        check("spawn hup", KeyboardInterrupt, "group wait ps pause ps", handler=signal.SIGHUP, signal_at="spawn", **clears)
        check("completed int", KeyboardInterrupt, "read ps pause ps", handler=signal.SIGINT, signal_at="read", **clears)
        check("close int", KeyboardInterrupt, "read stdout_close stderr_close ps pause ps",
              handler=signal.SIGINT, signal_at="stdout_close", **clears)
        check("observe int", KeyboardInterrupt, "read ps pause ps", handler=signal.SIGINT, signal_at="ps", **clears)
        check("alarm", TimeoutError, cancelled, handler=signal.SIGALRM, **after_read)

        # Timeout
        stopped = "read read group wait ps"
        observed = stopped + " pause ps"
        fallback = "read read group child wait"
        check("deadline", subprocess.TimeoutExpired, observed, **clears, **deadline)
        check("deadline repeated term", subprocess.TimeoutExpired, observed, handler=signal.SIGTERM,
              signal_at="group", **clears, **deadline)
        check("group gone", subprocess.TimeoutExpired, stopped, group_error=gone, expect_clear=True, **deadline)
        check("group denied", denied, fallback, group_error=denied, **deadline)
        check("failed wait", lost, "read read group wait", wait_error=lost, **deadline)
        observation = dict(observation=True, **deadline)
        check("bad snapshot", RuntimeError, stopped, snapshots=(listing(present.stdout + b"+4242\n"),), **observation)
        check("incomplete snapshot", RuntimeError, stopped, snapshots=(listing(b"73\n"),), **observation)
        check("observer failed", RuntimeError, stopped, snapshots=(listing(present.stdout, status=1),), **observation)
        check("observer stderr", RuntimeError, stopped,
              snapshots=(listing(present.stdout, error=b"private fixture"),), **observation)
        check("observer timed out", subprocess.TimeoutExpired, stopped,
              snapshots=(subprocess.TimeoutExpired(ps, 4),), **observation)
        check("helper persists", TimeoutError, observed + " pause",
              snapshots=(present, present), ps_deadlines=(4, 1), pause_by=3, **observation)
        denied_group = dict(group_error=denied, **deadline)
        check("native install failure", 1, fallback, native_stage="install", **denied_group)
        check("native uninstall failure", 1, fallback, command=uninstall, budget=15, native_stage="uninstall", **denied_group)

        previous = {sig: Mock() for sig in signals}
        handlers = previous.copy()
        def partial_setup(sig, handler):
            handlers[sig] = handler
            if sig == signal.SIGALRM and handler is runtime.interrupt:
                raise denied

        with patch("signal.getsignal", side_effect=handlers.__getitem__), patch("signal.signal", side_effect=partial_setup) as register, \
             patch.object(runtime, "native") as native:
            with self.assertRaises(PermissionError) as caught:
                runtime.native_main()
            self.assertIs(caught.exception, denied)
            native.assert_not_called()
            self.assertEqual(handlers, previous)
            self.assertEqual([entry.args[0] for entry in register.call_args_list], [*signals, *reversed(signals)])
            register.side_effect = handlers.__setitem__
            peer = Mock(getresponse=Mock(side_effect=lambda: handlers[signal.SIGALRM](signal.SIGALRM, None)))
            with patch("http.client.HTTPConnection", return_value=peer) as connect, patch("signal.setitimer") as timer, \
                 patch("time.monotonic", return_value=0), self.assertRaises(TimeoutError):
                native.side_effect = lambda: runtime.r.fetch(7357, "fixture", "state.json", 1)
                runtime.native_main()
            connect.assert_called_once_with("127.0.0.1", 7357, timeout=1)
            self.assertEqual(timer.call_args_list, [call(signal.ITIMER_REAL, 1), call(signal.ITIMER_REAL, 0)])
            peer.close.assert_called_once_with()
        with self.assertRaises(KeyboardInterrupt):
            runtime.interrupt(signal.SIGINT, None)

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
                     patch.object(runtime.r, "pause", side_effect=TimeoutError), patch.dict(os.environ, {"USER": "host", "INSTALL_MODE": "claude"}, clear=True), \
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
        sha, base, head, first, tip = (digit * 40 for digit in "abcde")
        home_repo, fork = {"full_name": self.runtime.REPO}, "contributor/fork"
        event_payload = {"repository": home_repo, "sender": {"login": "actor"}}
        base_branch = dict(repo=home_repo, ref="main", sha=base)
        pr = dict(event_payload, number=256, pull_request=dict(
            number=256, base=base_branch, head=dict(repo={"full_name": fork}, ref="proof", sha=head)))
        push = dict(event_payload, ref="refs/heads/main", after=sha, deleted=False)
        env = dict(GITHUB_REPOSITORY=self.runtime.REPO, GITHUB_EVENT_PATH=str(self.root / "event.json"), GITHUB_SHA=sha, EXPECTED_SHA=sha,
                   GITHUB_ACTOR="actor", GITHUB_TRIGGERING_ACTOR="rerunner", GITHUB_RUN_ID="10", GITHUB_RUN_ATTEMPT="2")
        pr_env = dict(env, GITHUB_EVENT_NAME="pull_request", GITHUB_REF="refs/pull/256/merge",
                      GITHUB_BASE_REF="main", GITHUB_HEAD_REF="proof", EXPECTED_HEAD_REPO=fork)
        push_env = dict(env, GITHUB_EVENT_NAME="push", GITHUB_REF="refs/heads/main")
        parents = "event git parents"

        def history(parent, main):
            return (
                ("event git head", ("rev-parse", "HEAD"), sha.encode()),
                ("event git status", ("status", "--porcelain", "--untracked-files=all"), b""),
                (parents, ("rev-list", "--parents", "-n", "1", "HEAD"), f"{sha} {parent} {head}".encode()),
                (parents, ("rev-parse", "--is-shallow-repository"), b"false\n"),
                (parents, ("show-ref", "--verify", "--hash", "refs/remotes/origin/main"), f"{main}\n".encode()),
                (parents, ("merge-base", "--is-ancestor", base, parent), b""),
                (parents, ("merge-base", "--is-ancestor", parent, main), b""),
            )

        def check(case, rows, payload=pr, variables=pr_env, *, expected=None, status=0, observation=False):
            Path(env["GITHUB_EVENT_PATH"]).write_text(json.dumps(payload))
            answers = iter(enumerate(rows, 1))
            def spawn(*_, **_kwargs):
                step, (_, _, output) = next(answers)
                def communicate(*, timeout):
                    child.returncode = status if step == len(rows) else 0
                    return (b"private output", b"private error") if child.returncode else (output, b"")
                child = Mock(pid=456, returncode=None, communicate=communicate)
                return child
            snapshots = [subprocess.CompletedProcess("/bin/ps", 0, b"123\n", b"")] * len(rows)
            if observation:
                snapshots[-1] = subprocess.CompletedProcess("/bin/ps", 1, b"private output", b"private error")
            with self.subTest(case=case), patch.dict(os.environ, variables, clear=True), \
                 patch("subprocess.Popen", side_effect=spawn) as popen, patch("os.getpgrp", return_value=123), \
                 patch("signal.getsignal", return_value=signal.SIG_DFL), patch("subprocess.run", side_effect=snapshots) as ps, \
                 patch.object(self.runtime, "preflight", return_value=self.root), patch.object(self.runtime, "Run") as setup, \
                 redirect_stdout(StringIO()) as stdout, redirect_stderr(StringIO()) as stderr:
                if expected is None:
                    self.assertEqual(self.runtime.native(), 1)
                    setup.assert_not_called()
                    labels = ("preflight", "event payload", *(stage for stage, _, _ in rows))
                    *passed, stage = dict.fromkeys(labels)
                    prefix = "".join(rf"pass {name} [0-9]+\.[0-9]{{3}}s\n" for name in passed)
                    observer = "fail process group observation\n" if observation else ""
                    self.assertRegex(stdout.getvalue(), rf"\A{prefix}{observer}fail {stage}\nfail event\nfail native\nskipped cleanup\n\Z")
                else:
                    self.assertEqual(self.runtime.event(), sha)
                    self.assertEqual(stdout.getvalue().count(f"pass {parents} "), int(bool(expected)))
                    evidence = json.loads(stdout.getvalue().splitlines()[-1].removeprefix("event "))
                    self.assertEqual((evidence["actor"], evidence["triggering_actor"], evidence["attempt"]), ("actor", "rerunner", 2))
                    keys = ("base", "first_parent", "head", "main_tip", "number", "head_repository")
                    self.assertEqual({key: evidence[key] for key in keys if key in evidence}, dict(zip(keys, expected)))
                self.assertEqual([entry.args[0] for entry in popen.call_args_list],
                                 [("/usr/bin/git", *args) for _, args, _ in rows])
                self.assertEqual((ps.call_count, stderr.getvalue()), (len(rows), ""))
        rows = history(first, tip)
        for parent, main in ((first, tip), (base, base)):
            check((parent, main), history(parent, main), expected=(base, parent, head, main, 256, fork))
        check("push", rows[:2], push, push_env, expected=())
        for payload, variables in (
            ({}, pr_env), (dict(pr, repository={"full_name": "other/repo"}), pr_env), (dict(pr, number=257), pr_env),
            (pr, dict(pr_env, GITHUB_REF="refs/pull/257/merge")), (pr, dict(pr_env, EXPECTED_HEAD_REPO="other/repo")),
            (pr, dict(pr_env, GITHUB_HEAD_REF="other")), (pr, dict(pr_env, GITHUB_BASE_REF="other")),
            (dict(pr, pull_request=dict(pr["pull_request"], base=dict(base_branch, repo={"full_name": "other/repo"}))), pr_env),
            (dict(push, after=head), push_env), (dict(push, deleted=True), push_env), (dict(push, ref="refs/heads/other"), push_env),
            (pr, dict(pr_env, EXPECTED_SHA=head)), (pr, dict(pr_env, GITHUB_ACTOR="")),
        ):
            check((payload, variables), (), payload, variables)
        for step, output in (
            (0, head.encode()), (1, b"?? private path"), (2, f"{sha} {base}".encode()),
            (2, f"{sha} {head} {base}".encode()), (2, f"{base} {first} {head}".encode()),
            (2, f"{sha} {first} {base}".encode()), (2, f"{sha} {first} {head} {base}".encode()),
            (2, f"{sha} bad {head}".encode()), (3, b"true\n"), (4, b"bad\n"),
        ):
            check((step, output), (*rows[:step], (*rows[step][:2], output)))
        for step, (_, args, _) in enumerate(rows, 1):
            check(args, rows[:step], status=1)
            if args[0] in ("status", "merge-base"):
                check(("observation", args), rows[:step], observation=True)
            if args[0] == "merge-base":
                check(("missing commit", args), rows[:step], status=128)
        check("missing main with equal base", history(base, base)[:5], status=1)
        check("first parent precedes base on main", history("f" * 40, tip)[:6], status=1)


def run(runtime):
    Checks.runtime = runtime
    result = unittest.TextTestRunner().run(unittest.defaultTestLoader.loadTestsFromTestCase(Checks))
    if not result.wasSuccessful():
        sys.exit(1)
    print("pass self-test")
