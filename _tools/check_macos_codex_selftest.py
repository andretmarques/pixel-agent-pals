"""Mocked checks for the native Codex-only install."""
import errno
import io
import json
import os
import plistlib
import stat
import subprocess
import sys
import tarfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


class CodexChecks(unittest.TestCase):
    def test_mode(self):
        runtime = self.runtime
        for mode in (None, "", "mixed", " codex", "codex ", "CLAUDE", "claude", "codex"):
            env = {} if mode is None else {"INSTALL_MODE": mode}
            with self.subTest(mode=mode), patch.dict(os.environ, env, clear=True), \
                 patch.object(runtime, "preflight", return_value=self.root), \
                 patch.object(runtime, "event", return_value="a" * 40), \
                 patch.object(runtime, "Run") as setup, redirect_stdout(StringIO()) as output:
                if mode in ("claude", "codex"):
                    self.assertEqual(runtime.native(), 0)
                    setup.assert_called_once_with(self.root, "a" * 40, runtime.r.CASES[mode])
                    self.assertIn(f"mode {mode}", output.getvalue().splitlines())
                else:
                    self.assertEqual(runtime.native(), 1)
                    setup.assert_not_called()
                    self.assertIn("skipped cleanup", output.getvalue().splitlines())

    def test_default(self):
        runtime = self.runtime
        installer = b"fixture installer"
        archive = io.BytesIO()
        with tarfile.open(fileobj=archive, mode="w:gz") as payload:
            entry = tarfile.TarInfo("pixel-agent-pals/install.sh")
            entry.size = len(installer)
            payload.addfile(entry, io.BytesIO(installer))
        for scenario in ("clean", "label", "harbor", "existing", "link", "foreign", "extra", "replaced",
                         "settings", "command", "fallback", "override"):
            home = self.root / scenario
            home.mkdir()
            source = home / ".codex"
            runner = runtime.Run(home, "a" * 40, runtime.r.CASES["codex"])
            sentinel = home / "preserve"
            sentinel.write_bytes(b"keep")
            bin_dir = home / "bin"
            bin_dir.mkdir()
            target = home / ".local/bin/claude"
            if scenario == "fallback":
                target.parent.mkdir(parents=True)
            real_pin, real_info = runtime.pin, runtime.info

            def free_port():
                if scenario in ("existing", "foreign"):
                    source.mkdir()
                if scenario == "link":
                    source.symlink_to(sentinel)
                if scenario == "harbor":
                    (home / "harbor").write_bytes(b"occupied")
                if scenario == "settings":
                    (home / ".claude.json").write_bytes(b"{}")
                if scenario == "command":
                    (bin_dir / "claude").write_bytes(b"occupied")
                if scenario == "fallback":
                    target.symlink_to(sentinel)
                if scenario == "override":
                    os.environ["CODEX_HOME"] = str(sentinel)
                return 7357

            def pin(path, kind):
                value = real_pin(path, kind)
                if path == source and not (source / "added").exists() and not (home / "old").exists():
                    if scenario == "extra":
                        (source / "added").write_bytes(b"occupied")
                    if scenario == "replaced":
                        source.rename(home / "old")
                        source.mkdir()
                return value

            def info(path):
                meta = real_info(path)
                if scenario == "foreign" and path == source and meta is not None:
                    return SimpleNamespace(st_uid=os.getuid() + 1, st_mode=meta.st_mode)
                return meta

            def install(*args, **kwargs):
                self.assertEqual(args, ("/bin/sh", str(runner.script), "--local", "--port", "7357"))
                self.assertEqual(kwargs, {
                    "env": {"HOME": str(home), "USER": "host", "LOGNAME": "host", "PATH": "/usr/bin:/bin",
                            "PIXEL_AGENT_PALS_SOURCE": runner.archive.as_uri()}, "cwd": runner.root, "timeout": 90})
                self.assertEqual(runner.script.read_bytes(), installer)
                self.assertEqual(list(source.iterdir()), [])
                self.assertEqual(stat.S_IMODE(source.stat().st_mode), 0o700)
                for path in (runner.stub.parent, runner.root / ".claude", runner.root / ".codex", home / "harbor"):
                    self.assertFalse(path.exists())
                runner.data.mkdir(parents=True)
                (runner.data / "settings.json").write_bytes(b'{"port": 7357, "wifi": false}')
                key = runner.data / "key"
                key.write_bytes(b"A" * 22)
                key.chmod(0o600)
                return subprocess.CompletedProcess(args, 0, b"It shows your Codex sessions.\n" +
                    f"The studio: http://localhost:7357/{'A' * 22}/\n".encode(), b"")

            with self.subTest(scenario=scenario), redirect_stdout(StringIO()), \
                 patch.dict(os.environ, {"USER": "host", "PATH": str(bin_dir)}, clear=True), \
                 patch.object(runtime, "git", return_value=archive.getvalue()) as git, \
                 patch.object(runtime.r, "free_port", side_effect=free_port), \
                 patch.object(runtime, "domain_status", return_value=runner.domain), \
                 patch.object(runtime, "label_absent", return_value=scenario != "label"), \
                 patch.object(runtime, "pin", side_effect=pin), patch.object(runtime, "info", side_effect=info), \
                 patch("pathlib.Path.home", return_value=home), patch.object(runner, "identity"), \
                 patch.object(runtime, "invoke", side_effect=install) as invoke:
                if scenario == "clean":
                    runner.install()
                    git.assert_called_once_with("archive", "--format=tar.gz", "--prefix=pixel-agent-pals/", "a" * 40)
                    invoke.assert_called_once()
                else:
                    with self.assertRaises(RuntimeError):
                        runner.install()
                    invoke.assert_not_called()
            self.assertEqual(sentinel.read_bytes(), b"keep")

    def codex_installed(self):
        runtime = self.runtime
        runner, answers = self.installed()
        runner.case = runtime.r.CASES["codex"]
        runner.stub.unlink()
        runner.stub.parent.rmdir()
        job = next(iter(answers))
        loaded = answers[job][1].decode()
        start = loaded.index("\t\tPATH => ")
        end = loaded.index("\t}\n", start)
        answers[job] = 0, (loaded[:start] + "\t\tPATH => /usr/bin:/bin\n" + loaded[end:]).encode(), b""
        plist = plistlib.loads(runner.plist.read_bytes())
        plist["EnvironmentVariables"] = {"PATH": "/usr/bin:/bin"}
        runner.plist.write_bytes(plistlib.dumps(plist))
        return runner, answers

    def test_job(self):
        runner, answers = self.codex_installed()
        job = next(iter(answers))
        loaded = answers[job][1]
        plist = plistlib.loads(runner.plist.read_bytes())
        with patch.dict(os.environ, {"USER": "host"}, clear=True):
            self.assertEqual(runner.identity()[2], "42")
            for override in ("CLAUDE_CONFIG_DIR", "CODEX_HOME"):
                with self.subTest(override=override):
                    plist["EnvironmentVariables"][override] = str(self.root / "bad")
                    runner.plist.write_bytes(plistlib.dumps(plist))
                    with self.assertRaises(RuntimeError):
                        runner.identity()
                    del plist["EnvironmentVariables"][override]
                    runner.plist.write_bytes(plistlib.dumps(plist))
                    row = f"\t\t{override} => /bad\n".encode()
                    for bad in (loaded.replace(b"\t\tPATH", row + b"\t\tPATH"),
                                loaded[:-2] + b"\tinherited environment = {\n" + row + b"\t}\n}\n"):
                        with patch.dict(answers, {job: (0, bad, b"")}), self.assertRaises(RuntimeError):
                            runner.identity()

    def start_codex(self, runner):
        runtime = self.runtime
        root = runner.home / ".codex"
        root.mkdir(mode=0o700)
        runner.empty = {".": runtime.pin(root, stat.S_ISDIR)}
        runner.installer_pins = tuple(runtime.pin(path, stat.S_ISREG) for path in (runner.archive, runner.script))
        return root

    def test_publication(self):
        runtime = self.runtime
        desk = {"id": "tide", "name": "Tide", "family": "codex-sol"}
        good = {"now": 200, "rooms": [{"agents": [desk]}], "home": []}
        panel = {"id": "tide", "family": "codex-sol", "message": "The tide is rising."}
        earlier_reply = "The tide is low."
        route = "agent/tide.json"
        for scenario in ("pass", "stale", "duplicate", "home", "pending", "error", "state leak",
                         "history leak", "old state leak", "old history leak", "old reply", "wrong key",
                         "frozen", "changed job", "occupied harbor", "replaced root", "late source link"):
            with self.subTest(scenario=scenario), patch.dict(os.environ, {"USER": "host"}, clear=True):
                home = self.root / scenario
                home.mkdir()
                with patch.object(self, "root", home):
                    runner, answers = self.codex_installed()
                source = self.start_codex(runner)
                if scenario == "occupied harbor":
                    (home / "harbor").write_bytes(b"occupied")
                if scenario == "replaced root":
                    source.rename(home / "old")
                    source.mkdir(mode=0o700)
                foreign = home / "foreign"
                if scenario == "late source link":
                    foreign.mkdir()
                    (foreign / "sentinel").write_bytes(b"keep")
                runner.original = runner.identity()
                frames = iter([dict(good, now=None, rooms=[]), dict(good, now=199, rooms=[]),
                               {"stale": dict(good, now=199), "duplicate": dict(good, rooms=[{"agents": [desk, desk]}]),
                                "home": dict(good, home=[desk]), "pending": dict(good, claudePending=True),
                                "error": dict(good, error="refresh stopped"),
                                "state leak": dict(good, reply=panel["message"]),
                                "old state leak": dict(good, reply=earlier_reply)}
                               .get(scenario, good), dict(good, now=201),
                               dict(good, now=201 if scenario == "frozen" else 202)])
                denied, published, details = [], [], []
                empty_detail = False
                rename, mkdir = os.rename, Path.mkdir
                pid = list(answers)[1]
                ready = ("/usr/bin/python3", "-IB", "-c", runtime.READINESS, str(runner.app), "7357")
                answers[ready] = 0, b"", b""
                link = f"The studio: http://localhost:7357/{runner.key}/\n".encode()

                def make_directory(path, *args, **kwargs):
                    if scenario == "late source link" and path == home / "harbor":
                        rename(source, home / "old")
                        source.symlink_to(foreign, target_is_directory=True)
                    return mkdir(path, *args, **kwargs)

                def publish(path, name, *, dst_dir_fd):
                    self.assertTrue(empty_detail)
                    self.assertEqual(os.fstat(dst_dir_fd).st_ino, source.stat().st_ino)
                    self.assertEqual(path.name, name)
                    destination = source / name
                    self.assertFalse(destination.exists())
                    if name == "sessions":
                        self.assertEqual(published, [source / "session_index.jsonl"])
                        rollout, = path.rglob("*.jsonl")
                        self.assertIn(panel["message"], rollout.read_text())
                    rename(path, name, dst_dir_fd=dst_dir_fd)
                    published.append(destination)

                def fetch(port, key, path, deadline, status=200):
                    nonlocal empty_detail
                    self.assertEqual(port, 7357)
                    if key != runner.key:
                        self.assertEqual((key, status), ("B" + "A" * 21, 404))
                        denied.append(path)
                        runtime.require(scenario != "wrong key" or path != route)
                    elif path == "state.json":
                        frame = next(frames)
                        if frame["rooms"]:
                            self.assertEqual(len(published), 2)
                            self.assertEqual(published[0], source / "session_index.jsonl")
                            self.assertEqual(published[1], source / "sessions")
                            rollout, = published[1].rglob("*.jsonl")
                            self.assertTrue(rollout.name.endswith("-tide.jsonl"))
                            if scenario in ("history leak", "old history leak"):
                                reply = earlier_reply if scenario == "old history leak" else panel["message"]
                                (runner.data / "history.jsonl").write_text(reply)
                            if scenario == "changed job" and frame["now"] == 202:
                                answers[pid] = 0, answers[pid][1].replace(b"08:09:10", b"08:09:11"), b""
                        return "application/json", json.dumps(frame).encode()
                    elif path == route:
                        if not published:
                            self.assertEqual(status, 404)
                            empty_detail = True
                        else:
                            self.assertEqual(status, 200)
                            detail = dict(panel, message=earlier_reply) if scenario == "old reply" else panel
                            details.append(detail)
                            return "application/json", json.dumps(detail).encode()
                    elif path in ("", "scan"):
                        return "text/html", b"<html>"
                    else:
                        return ("text/css" if path.endswith(".css") else "text/javascript", b"asset")
                    return "text/plain", b"Not found"

                with patch.object(runtime.r, "fetch", side_effect=fetch), \
                     patch.object(runtime.r, "archive_member", return_value=b"asset"), \
                     patch.object(Path, "mkdir", autospec=True, side_effect=make_directory), \
                     patch.object(os, "rename", side_effect=publish), \
                     patch.object(runtime.r, "pause", side_effect=[None, None, TimeoutError]), \
                     patch.object(runtime, "invoke", return_value=subprocess.CompletedProcess((), 0, link, b"")) as cli, \
                     patch("pathlib.Path.home", return_value=home), redirect_stdout(StringIO()) as stages:
                    if scenario == "pass":
                        runner.reopen(runner.observe())
                        self.assertEqual(denied, ["", "scan", "state.json", route])
                        self.assertEqual(details, [panel, panel, panel])
                        cli.assert_called_once_with(str(runner.cli), env=runtime.child_env(home),
                                                    cwd=runner.root, timeout=15)
                    else:
                        expected = {"old reply": ValueError, "frozen": TimeoutError}.get(scenario, RuntimeError)
                        with self.assertRaises(expected):
                            runner.reopen(runner.observe())
                        stage = {"old reply": "reply", "wrong key": "denials", "frozen": "reopen",
                                 "changed job": "reopen"}.get(scenario, "desk")
                        self.assertIn(f"fail {stage}", stages.getvalue().splitlines())
                        if scenario == "late source link":
                            self.assertTrue(source.is_symlink())
                            self.assertEqual(list((home / "old").iterdir()), [])
                            self.assertEqual(sorted(path.name for path in foreign.iterdir()), ["sentinel"])
                            self.assertEqual((foreign / "sentinel").read_bytes(), b"keep")
                        if scenario in ("replaced root", "occupied harbor", "late source link"):
                            self.assertEqual(published, [])
                            cli.assert_not_called()

    def test_sources(self):
        runtime = self.runtime
        for change in ("bytes", "inode", "uid", "link", "extra", "harbor", "archive", "installer"):
            with self.subTest(change=change), patch.dict(os.environ, {"USER": "host"}, clear=True):
                home = self.root / change
                home.mkdir()
                with patch.object(self, "root", home):
                    runner, _ = self.codex_installed()
                root = self.start_codex(runner)
                runtime.r.seed(home)
                runner.sources = runner.inputs()
                runner.original = runner.identity()
                self.assertEqual(runner.inputs(), runner.sources)
                index = root / "session_index.jsonl"
                real_info = runtime.info

                def info(path):
                    meta = real_info(path)
                    if path == index and change == "uid":
                        return SimpleNamespace(**{key: getattr(meta, key) for key in
                                              ("st_mode", "st_dev", "st_ino", "st_nlink")}, st_uid=os.getuid() + 1)
                    return meta

                if change == "bytes":
                    index.write_bytes(b"edited")
                if change in ("inode", "link"):
                    copy = runner.root / "prior-index"
                    index.rename(copy)
                    if change == "link":
                        index.symlink_to(copy)
                    else:
                        index.write_bytes(copy.read_bytes())
                if change in ("extra", "harbor"):
                    (root if change == "extra" else home / "harbor").joinpath("added").touch()
                if change in ("archive", "installer"):
                    (runner.archive if change == "archive" else runner.script).write_bytes(b"edited")
                with patch.object(runtime, "info", side_effect=info), patch.object(runtime, "invoke") as cli:
                    for args in ((), ("uninstall",)):
                        with self.assertRaises(RuntimeError):
                            runner.call(*args)
                    cli.assert_not_called()
                    runner.data.rename(runner.root / "retired")
                    runner.cli.unlink()
                    runner.plist.unlink()
                    with self.assertRaises(RuntimeError):
                        runner.cleanup()

    def test_reopen(self):
        runtime = self.runtime
        runner, answers = self.codex_installed()
        self.start_codex(runner)
        runtime.r.seed(runner.home)
        ready = ("/usr/bin/python3", "-IB", "-c", runtime.READINESS, str(runner.app), "7357")
        answers[ready] = 0, b"", b""
        with patch.dict(os.environ, {"USER": "host"}, clear=True), patch.object(runtime, "invoke") as cli:
            runner.sources = runner.inputs()
            runner.original = runner.identity()
            for phase in ("reopen", "uninstall"):
                for provider in ("claude", "codex"):
                    alt = runner.root / f"{phase}-{provider}"
                    args = () if phase == "reopen" else ("uninstall",)
                    alt.mkdir()
                    with self.assertRaises(RuntimeError):
                        runner.call(*args)
                    cli.assert_not_called()
                    alt.rmdir()
                    def create_alternate(*args, **kwargs):
                        alt.mkdir()
                        return subprocess.CompletedProcess(args, 0, b"", b"")

                    cli.side_effect = create_alternate
                    with self.assertRaises(RuntimeError):
                        runner.call(*args)
                    alt.rmdir()
                    cli.reset_mock(side_effect=True)
            job, ps, listener, port = list(answers)[:4]
            replacement = {
                job: (0, answers[job][1].replace(b"pid = 42\n", b"pid = 43\n"), b""),
                (*ps[:3], "43", *ps[4:]): answers[ps],
                (*listener[:4], "43", *listener[5:]): (0, answers[listener][1].replace(b"p42\n", b"p43\n"), b""),
                port: (0, answers[port][1].replace(b"p42\n", b"p43\n"), b""),
            }
            with patch.dict(answers, replacement), \
                 self.assertRaises(RuntimeError):
                runner.call()
            with patch.dict(answers, {ready: (1, b"", b"")}), self.assertRaises(RuntimeError):
                runner.call()
            for file in ("settings.json", "key"):
                path = runner.data / file
                saved = path.read_bytes()
                replacement = b"B" * 22 if file == "key" else b'{"port": 7358, "wifi": false}'
                path.write_bytes(replacement)
                with self.assertRaises(RuntimeError):
                    runner.call()
                path.write_bytes(saved)
            cli.assert_not_called()
            cli.return_value = subprocess.CompletedProcess((), 0, b"saved link", b"")
            self.assertEqual(runner.call(), b"saved link")
            cli.assert_called_once_with(str(runner.cli), env=runtime.child_env(runner.home), cwd=runner.root, timeout=15)

            def uninstall(*args, **kwargs):
                runner.data.rename(runner.root / "retired")
                runner.cli.unlink()
                runner.plist.unlink()
                return subprocess.CompletedProcess(args, 0, b"", b"")

            cli.reset_mock()
            cli.side_effect = uninstall
            runner.call("uninstall")
            cli.assert_called_once_with(str(runner.cli), "uninstall", env=runtime.child_env(runner.home),
                                        cwd=runner.root, timeout=15)
            self.assertEqual(runner.inputs(), runner.sources)
            with patch.object(runtime, "domain_status", return_value=runner.domain), \
                 patch.object(runtime, "label_absent", return_value=True), \
                 patch.object(runner, "process", return_value=subprocess.CompletedProcess((), 1, b"", b"")), \
                 patch.object(runtime.r, "connect_result", return_value=errno.ECONNREFUSED):
                runner.cleanup()


def run(runtime, checks):
    CodexChecks.runtime = runtime
    CodexChecks.setUp = checks.setUp
    CodexChecks.installed = checks.installed
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(CodexChecks)
    result = unittest.TextTestRunner().run(suite)
    if not result.testsRun or not result.wasSuccessful():
        sys.exit(1)
