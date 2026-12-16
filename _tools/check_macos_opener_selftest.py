"""Synthetic checks for the mixed Mac graphical opener."""
import os
import signal
import struct
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack, contextmanager, nullcontext, redirect_stderr, redirect_stdout
from io import BytesIO, StringIO
from os import kill as real_kill, waitpid as real_waitpid
from pathlib import Path
from subprocess import Popen as real_popen, run as real_run
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch


KEY = "A" * 22
REQUEST = (b"GET /" + KEY.encode()
           + b"/scan HTTP/1.1\r\nhOsT: localhost:7357\r\nUser-Agent: Mozilla/5.0 (Fixture)\r\n\r\n")


def scan_capture(request, sequence=b"\x00" * 4, *, options=False):
    padding = b"\x01\x01\x01\x00" if options else b""
    words = 6 if options else 5
    tcp = struct.pack("!HH4sIHHHH", 50000, 7357, sequence, 0, words << 12 | 0x18, 4096, 0, 0)
    ip = struct.pack("!BBHHHBBH", 0x40 | words, 0, 40 + 2 * len(padding) + len(request),
                     1, 0x4000, 64, 6, 0) + b"\x7f\x00\x00\x01" * 2
    frame = b"\x02\x00\x00\x00" + ip + padding + tcp + padding + request
    return (struct.pack("<IHHIIII", 0xa1b2c3d4, 2, 4, 0, 0, 4096, 0)
            + struct.pack("<IIII", 1, 0, len(frame), len(frame)) + frame)


PACKET = scan_capture(REQUEST)


class OpenerChecks(unittest.TestCase):
    @contextmanager
    def mixed(self):
        runtime = self.runtime
        cases = runtime.r.CASES
        home = Path(tempfile.mkdtemp(dir=self.root))
        run = runtime.Run(home, "a" * 40, cases["claude"], cases["codex"])
        with ExitStack() as stack:
            for owner, name, value in (
                (runtime, "git", b"archive"), (runtime, "archive_payload", None),
                (runtime.r, "archive_member", b"installer"), (runtime.r, "free_port", 7357),
                (run, "archive_inputs", ("pinned",)), (run, "before_install", None),
                (runtime.fixtures, "prepare_defaults", None), (run, "environment", {}),
            ):
                stack.enter_context(patch.object(owner, name, return_value=value))
            stack.enter_context(patch.dict(os.environ, {"USER": "runner", "PATH": "/usr/bin:/bin"}, clear=True))
            yield run

    def test_graphical_preflight(self):
        runtime = self.runtime
        expected_id = "com.example.Browser"
        for scenario in ("valid", "wrong owner", "ssh connection", "ssh client", "ssh tty",
                         "no handler", "failed probe", "nonregular"):
            with self.subTest(scenario=scenario), self.mixed() as run, redirect_stdout(StringIO()):
                uid = 501
                console = SimpleNamespace(st_uid=0 if scenario == "wrong owner" else uid)
                status = 1 if scenario in ("failed probe", "nonregular") else 0
                body = b"" if scenario == "no handler" else (expected_id + "\n").encode()
                if scenario.startswith("ssh"):
                    os.environ[scenario.upper().replace(" ", "_")] = "present"
                with patch("os.getuid", return_value=uid), patch.object(runtime, "info", return_value=console) as info, \
                     patch.object(runtime, "probe", return_value=subprocess.CompletedProcess((), status, body, b"")) as probe:
                    if scenario == "valid":
                        app = runtime.fixtures.graphical_app(run, runtime)
                        self.assertEqual(app, expected_id)
                        info.assert_called_once_with(Path("/dev/console"))
                        self.assertEqual(probe.call_args.args[:3], ("/usr/bin/osascript", "-l", "JavaScript"))
                        self.assertIn("http://localhost/", probe.call_args.args[-1])
                        self.assertEqual(probe.call_args.kwargs, {
                            "env": runtime.child_env(run.home), "cwd": run.root, "timeout": 6})
                    else:
                        with self.assertRaises(RuntimeError):
                            runtime.fixtures.graphical_app(run, runtime, running=scenario == "nonregular")
                        if scenario == "nonregular":
                            script = probe.call_args.args[-1]
                            self.assertIn("activationPolicy", script)
                            if sys.platform == "darwin":
                                self.check_activation_policy(script, run)

    def check_activation_policy(self, script, run):
        end = "if (!regular) throw Error()"
        policy_block = script[script.index("let regular"):script.index(end) + len(end)]
        synthetic = """
[0, "0", 1, "1", 2, "2", undefined, null, false, "", "00", " 0"].map(value => {
    const app = value === undefined ? {} : {activationPolicy: value}
    const apps = {count: 1, objectAtIndex: () => app}
    try {
""" + policy_block + """
        return "T"
    } catch (error) {
        return "F"
    }
}).join("")
"""
        # Allow only the synthetic JXA process and its own timeout cleanup through the guards.
        with patch.object(subprocess, "Popen", real_popen), \
             patch.multiple(os, kill=real_kill, waitpid=real_waitpid):
            result = real_run(("/usr/bin/osascript", "-l", "JavaScript", "-e", synthetic),
                              env=self.runtime.child_env(run.home), cwd=run.root,
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=6)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stderr, b"")
        self.assertEqual(result.stdout, b"TTFFFFFFFFFF\n")

    def test_terminal_install(self):
        runtime = self.runtime
        args = ("/bin/sh", "invented-installer", "--local", "--port", "7357")
        for scenario in ("success", "spawn failed", "timeout", "interrupt", "read failed"):
            with self.subTest(scenario=scenario):
                master, slave = 100, 101
                terminal = MagicMock()
                child = MagicMock(pid=4242, returncode=None, stdout=None)
                now = 0.0

                def communicate(*, timeout):
                    nonlocal now
                    if scenario == "interrupt":
                        runtime.interrupt(signal.SIGTERM, None)
                    if scenario in ("timeout", "interrupt"):
                        now = 90
                        raise subprocess.TimeoutExpired(args, timeout)
                    if scenario == "read failed":
                        raise OSError("private child output")
                    child.returncode = 0
                    return b"tty\r\n", b"diagnostic\n"

                def reap(*, timeout):
                    self.assertEqual(timeout, 5)
                    child.returncode = -signal.SIGKILL
                    return child.returncode

                child.communicate.side_effect = communicate
                child.wait.side_effect = reap
                failure = {"spawn failed": FileNotFoundError, "timeout": subprocess.TimeoutExpired,
                           "interrupt": KeyboardInterrupt, "read failed": OSError}.get(scenario)
                env = {"HOME": str(self.root), "PATH": "/usr/bin:/bin"}
                with patch("os.openpty", return_value=(master, slave)), patch("os.isatty", return_value=True), \
                     patch("os.fdopen", return_value=terminal) as fdopen, patch("os.close") as close, \
                     patch("signal.getsignal", return_value=signal.SIG_DFL), \
                     patch("time.monotonic", side_effect=lambda: now), patch("os.killpg") as retire, \
                     patch.object(runtime, "group_absent") as group_absent, \
                     patch("subprocess.Popen", return_value=child,
                           side_effect=FileNotFoundError if scenario == "spawn failed" else None) as spawn:
                    with self.assertRaises(failure) if failure else nullcontext():
                        result = runtime.invoke(*args, env=env, cwd=self.root, timeout=90, terminal=True)
                        self.assertEqual((result.returncode, result.stdout, result.stderr),
                                         (0, b"tty\r\n", b"diagnostic\n"))
                fdopen.assert_called_once_with(master, "rb")
                close.assert_called_once_with(slave)
                terminal.close.assert_called_once_with()
                spawn.assert_called_once_with(args, env=env, cwd=self.root, stdin=subprocess.DEVNULL,
                                              stdout=slave, stderr=subprocess.PIPE, start_new_session=True)
                if scenario != "spawn failed":
                    self.assertIs(child.stdout, terminal)
                    child.stderr.close.assert_called_once_with()
                    group_absent.assert_called_once()
                if scenario in ("timeout", "interrupt", "read failed"):
                    retire.assert_called_once_with(child.pid, signal.SIGKILL)
                    child.wait.assert_called_once_with(timeout=5)
                else:
                    retire.assert_not_called()
                    child.wait.assert_not_called()
                self.assertIsNone(runtime.active_command)

    def test_scan_request(self):
        check_scan = self.runtime.fixtures.check_scan
        self.assertIsNone(check_scan(PACKET, 7357, KEY))
        for scenario, request in (
            ("truncated headers", REQUEST[:-2]),
            ("port", REQUEST.replace(b":7357", b":7358")),
            ("host", REQUEST.replace(b"localhost", b"127.0.0.1")),
            ("key", REQUEST.replace(KEY.encode(), b"B" * 22)),
            ("query", REQUEST.replace(b"/scan ", b"/scan?x=1 ")),
            ("duplicate host", REQUEST.replace(b"User-Agent:", b"Host: localhost:7357\r\nUser-Agent:")),
            ("duplicate agent", REQUEST.replace(b"User-Agent:", b"User-Agent: agent\r\nUser-Agent:")),
            ("icon", REQUEST.replace(b"/" + KEY.encode() + b"/scan", b"/icon.png")),
            ("fixture client", REQUEST.replace(b"Mozilla/5.0 (Fixture)", b"Python-urllib/3.9")),
            ("broken header", REQUEST.replace(b"hOsT:", b"hOsT :")),
            ("split header", REQUEST.replace(b"localhost", b"local\r\n host")),
        ):
            with self.subTest(scenario=scenario), self.assertRaises(RuntimeError):
                check_scan(scan_capture(request), 7357, KEY)

    def test_scan_request_with_binary_get(self):
        check_scan = self.runtime.fixtures.check_scan
        self.assertIsNone(check_scan(scan_capture(REQUEST, b"GET "), 7357, KEY))
        self.assertIsNone(check_scan(scan_capture(REQUEST, options=True), 7357, KEY))

    def test_scan_capture_framing(self):
        check_scan = self.runtime.fixtures.check_scan
        for scenario, packet in (
            ("empty", b""), ("truncated record", PACKET[:-2]),
            ("second record", PACKET + PACKET[24:]),
            ("incomplete capture", PACKET[:36] + struct.pack("<I", len(PACKET) - 39) + PACKET[40:]),
            ("wrong family", PACKET[:40] + b"\x1e" + PACKET[41:]),
            ("fragment", PACKET[:50] + b"\x20" + PACKET[51:]),
            ("short IPv4 header", PACKET[:44] + b"\x44" + PACKET[45:]),
            ("short TCP header", PACKET[:76] + b"\x40" + PACKET[77:]),
            ("short IPv4 length", PACKET[:46] + struct.pack("!H", len(PACKET) - 45) + PACKET[48:]),
            ("extra byte before GET", scan_capture(b"x" + REQUEST)),
        ):
            with self.subTest(scenario=scenario), self.assertRaises(RuntimeError):
                check_scan(packet, 7357, KEY)

    def native_case(self, scenario):
        runtime = self.runtime
        sentinel = "private child output"
        events = []
        receipt = BytesIO(b"tcpdump: listening on lo0, link-type NULL\n")
        capture = BytesIO()
        child = Mock(pid=4242, stdout=capture, stderr=receipt, returncode=None)
        if scenario == "refusal":
            receipt = child.stderr = BytesIO(sentinel.encode())
            child.returncode = 1
        handlers = {sig: runtime.interrupt for sig in (*runtime.r.SIGNALS, signal.SIGALRM)}
        handlers[signal.SIGCHLD] = signal.SIG_DFL

        def kill_group(pid, sig):
            self.assertEqual((pid, sig), (child.pid, signal.SIGKILL))
            self.assertEqual(events[-1], "TERM wait expired")
            events.append("group killed")

        def confirm_group(pid, deadline):
            self.assertEqual(pid, child.pid)
            self.assertFalse(capture.closed or receipt.closed)
            if scenario == "stubborn TERM":
                self.assertEqual(events[-1], "observer reaped")
                self.assertEqual(deadline, 10.0)

        now = 0.0

        def wait(*, timeout):
            nonlocal now
            self.assertGreater(timeout, 0)
            self.assertLessEqual(timeout, 5)
            if scenario == "stubborn TERM":
                handlers[signal.SIGTERM](signal.SIGTERM, None)
                if events[-1] != "group killed":
                    child.terminate.assert_called_once_with()
                    now += timeout
                    events.append("TERM wait expired")
                    raise subprocess.TimeoutExpired("observer", timeout)
                child.returncode = -signal.SIGKILL
                events.append("observer reaped")
            if scenario == "interrupt":
                handlers[signal.SIGTERM](signal.SIGTERM, None)
            if child.returncode is None:
                child.returncode = -signal.SIGTERM
            return child.returncode

        def collect(*, timeout):
            self.assertEqual(timeout, 15)
            if scenario in ("timeout", "stubborn TERM"):
                raise subprocess.TimeoutExpired("observer", timeout, output=sentinel.encode())
            if scenario == "interrupt":
                handlers[signal.SIGINT](signal.SIGINT, None)
            child.returncode = 0
            return (b"" if scenario == "absent request" else PACKET), b""

        child.poll.side_effect = lambda: child.returncode
        child.wait.side_effect = wait
        child.communicate.side_effect = collect
        real_scan = runtime.fixtures.check_scan

        def scan(*args):
            real_scan(*args)
            events.append("scan")

        def select(readers, writers, errors, timeout):
            self.assertEqual((readers, writers, errors), ([receipt], [], []))
            self.assertGreater(timeout, 0)
            self.assertLessEqual(timeout, 5)
            if scenario == "readiness timeout":
                return [], [], []
            if scenario != "refusal":
                events.append("ready")
            return readers, [], []

        with self.mixed() as run, ExitStack() as stack:
            def probe(*args, **kwargs):
                if args[0] == "/usr/bin/osascript":
                    browser = b"com.example.Browser\n"
                    if scenario == "no handler":
                        browser = b""
                    if scenario == "changed app" and "activationPolicy" in args[-1]:
                        browser = b"com.example.OtherBrowser\n"
                    return subprocess.CompletedProcess(args, 0, browser, b"")
                self.assertEqual(args, (str(run.stub), "unexpected"))
                (run.root / "listing-bad").write_bytes(b"refused\n")
                return subprocess.CompletedProcess(args, 64, b"", b"")

            def install(*args, **kwargs):
                events.append("install")
                self.assertIs(kwargs["terminal"], True)
                if scenario == "installer failure":
                    return subprocess.CompletedProcess(args, 1, PACKET, sentinel.encode())
                run.data.mkdir(parents=True)
                (run.data / "settings.json").write_text('{"port": 7357, "wifi": false}')
                (run.data / "key").write_text(KEY)
                (run.data / "key").chmod(0o600)
                output = ("It shows your Claude Code agents and Codex sessions.\r\n"
                          f"The studio: http://localhost:7357/{KEY}/\r\n")
                return subprocess.CompletedProcess(args, 0, output.encode(), b"")

            def identify():
                events.append("identity")
                if scenario == "bad identity":
                    raise RuntimeError(sentinel)
                return "verified identity"

            def assets():
                events.append("assets")

            for owner, name, effect in ((runtime, "probe", probe), (runtime, "invoke", install),
                                        (run, "identity", identify), (run, "observe", assets),
                                        (runtime.fixtures, "check_scan", scan)):
                stack.enter_context(patch.object(owner, name, side_effect=effect))
            for owner, name, value in ((runtime, "preflight", self.root), (runtime, "event", "a" * 40),
                                       (runtime, "Run", run), (run, "reopen", None), (run, "call", None),
                                       (run, "cleanup", None), (runtime.fixtures, "upgrade", None)):
                stack.enter_context(patch.object(owner, name, return_value=value))
            stack.enter_context(patch.object(runtime.fixtures, "select", side_effect=select))
            os.environ["INSTALL_MODE"] = "both"
            stack.enter_context(patch("pathlib.Path.home", return_value=run.home))
            stack.enter_context(patch("os.getuid", return_value=501))
            info = runtime.info
            stack.enter_context(patch.object(runtime, "info", side_effect=lambda path:
                SimpleNamespace(st_uid=501) if path == Path("/dev/console") else info(path)))
            stack.enter_context(patch("signal.getsignal", side_effect=handlers.__getitem__))
            stack.enter_context(patch("signal.signal", side_effect=handlers.__setitem__))
            spawn = stack.enter_context(patch("subprocess.Popen", return_value=child))
            groups = stack.enter_context(patch.object(runtime, "group_absent", side_effect=confirm_group))
            retire = stack.enter_context(patch("os.killpg", side_effect=kill_group))
            if scenario == "stubborn TERM":
                stack.enter_context(patch("time.monotonic", side_effect=lambda: now))
            output = stack.enter_context(redirect_stdout(StringIO()))
            error = stack.enter_context(redirect_stderr(StringIO()))
            self.assertEqual(runtime.native(), 0 if scenario == "clean" else 1)
            self.assertNotIn(sentinel, output.getvalue() + error.getvalue())
            self.assertNotIn(KEY, output.getvalue() + error.getvalue())
            self.assertNotIn("GET /", output.getvalue() + error.getvalue())
            if scenario == "no handler":
                spawn.assert_not_called()
                run.cleanup.assert_not_called()
                run.observe.assert_not_called()
                self.assertIn("fail graphical console", output.getvalue().splitlines())
                self.assertEqual(events, [])
                return events
            spawn.assert_called_once_with((
                "/usr/bin/sudo", "-n", "/usr/sbin/tcpdump", "-Z", "runner", "-i", "lo0",
                "-p", "-nn", "-s", "4096", "-U", "-c", "1", "-w", "-",
                "ip and tcp and src host 127.0.0.1 and dst host 127.0.0.1 and dst port 7357"
                " and tcp[((tcp[12]&0xf0)>>2):4] = 0x47455420"
                " and tcp[((tcp[12]&0xf0)>>2)+27:4] = 0x2f736361",
            ), env=runtime.SYSTEM, cwd=run.root, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, start_new_session=True, bufsize=0)
            self.assertTrue(capture.closed and receipt.closed)
            if scenario == "stubborn TERM":
                retire.assert_called_once_with(child.pid, signal.SIGKILL)
                self.assertEqual(child.wait.call_count, 2)
                self.assertTrue(all(call.kwargs == {"timeout": 5} for call in child.wait.call_args_list))
                self.assertNotIn("fail scan observer retirement", output.getvalue().splitlines())
            else:
                retire.assert_not_called()
                child.wait.assert_called_once()
            groups.assert_called_once()
            self.assertEqual(groups.call_args.args[0], child.pid)
            if scenario in ("timeout", "stubborn TERM", "interrupt", "readiness timeout",
                            "installer failure", "bad identity"):
                child.terminate.assert_called_once_with()
            else:
                child.terminate.assert_not_called()
            if scenario != "clean":
                run.observe.assert_not_called()
                run.cleanup.assert_not_called()
                stage = {"refusal": "scan observer", "readiness timeout": "scan observer",
                         "bad identity": "bootstrap", "installer failure": "install"}.get(scenario, "browser scan")
                lines = output.getvalue().splitlines()
                self.assertIn("fail " + stage, lines)
                self.assertEqual(lines[-2:], ["fail native", "skipped cleanup"])
        return events

    def test_opener_order(self):
        events = self.native_case("clean")
        self.assertEqual(events, ["ready", "install", "identity", "scan", "assets"])

    def test_opener_retires_stubborn_observer(self):
        self.native_case("stubborn TERM")

    def test_opener_failure(self):
        for scenario in ("no handler", "refusal", "readiness timeout", "timeout", "interrupt",
                         "bad identity", "absent request", "installer failure", "changed app"):
            with self.subTest(scenario=scenario):
                self.native_case(scenario)


def run(runtime, checks):
    OpenerChecks.runtime, OpenerChecks.setUp = runtime, checks.setUp
    result = unittest.TextTestRunner().run(unittest.defaultTestLoader.loadTestsFromTestCase(OpenerChecks))
    if not result.testsRun or not result.wasSuccessful():
        sys.exit(1)
