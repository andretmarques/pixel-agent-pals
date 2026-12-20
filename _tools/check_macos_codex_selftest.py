"""Mocked checks for native installs that include Codex."""
import ctypes
import errno
import io
import json
import os
import plistlib
import runpy
import shutil
import stat
import subprocess
import sys
import tarfile
import unittest
from contextlib import ExitStack, contextmanager, nullcontext, redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


PUBLICATION = {"invented": ".claude/projects", "listing-final.json": ".claude",
               "session_index.jsonl": ".codex", "sessions": ".codex"}


class CodexChecks(unittest.TestCase):
    def test_mode(self):
        runtime = self.runtime
        for mode in (None, "", "mixed", " codex", "codex ", "CLAUDE", "claude", "codex", "both"):
            env = {} if mode is None else {"INSTALL_MODE": mode}
            with self.subTest(mode=mode), patch.dict(os.environ, env, clear=True), \
                 patch.object(runtime, "preflight", return_value=self.root), \
                 patch.object(runtime, "event", return_value="a" * 40), \
                 patch.object(runtime, "Run") as setup, patch.object(runtime.fixtures, "upgrade") as upgrade, \
                 redirect_stdout(StringIO()) as output:
                if mode in ("claude", "codex", "both"):
                    self.assertEqual(runtime.native(), 0)
                    cases = ("claude", "codex") if mode == "both" else (mode,)
                    setup.assert_called_once_with(self.root, "a" * 40, *(runtime.r.CASES[name] for name in cases))
                    self.assertIn(f"mode {mode}", output.getvalue().splitlines())
                    self.assertEqual(upgrade.call_count, int(mode == "both"))
                else:
                    self.assertEqual(runtime.native(), 1)
                    setup.assert_not_called()
                    self.assertIn("skipped cleanup", output.getvalue().splitlines())

    def record_default_pin(self, runner, path, value, pins):
        roots = [Path(".codex")]
        if runner.mixed:
            roots.extend((Path(".claude"), Path(".claude/projects")))
        if path in [runner.home / name for name in roots]:
            self.assertEqual(pins.keys(), set(roots), "final pin preceded scratch directory pins")
        elif path in [runner.root / name for name in roots]:
            pins.setdefault(path.relative_to(runner.root), value)

    def check_exclusive(self):
        with ExitStack() as stack:
            parents = [self.root / name for name in ("src", "dst")]
            for parent in parents:
                parent.mkdir()
            src, dst = [os.open(parent, os.O_RDONLY | os.O_DIRECTORY) for parent in parents]
            stack.callback(os.close, src)
            stack.callback(os.close, dst)
            for name, error in ((".codex", 0), (".codex", errno.EEXIST), (".codex", errno.ENOTSUP),
                                *((leaf, errno.EEXIST) for leaf in PUBLICATION)):
                for parent in parents:
                    (parent / name).write_bytes(parent.name.encode())
                before = [self.runtime.tree(parent) for parent in parents]
                with self.subTest(name=name, error=error), patch.object(ctypes, "CDLL") as library, \
                     patch.object(ctypes, "get_errno", return_value=error) as get_errno:
                    rename = library.return_value.renameatx_np
                    rename.return_value = -1 if error else 0
                    wrapper = self.runtime.fixtures.rename_exclusive
                    if error:
                        with self.assertRaises(FileExistsError if error == errno.EEXIST else OSError) as exc:
                            wrapper(src, dst, name)
                        self.assertEqual(exc.exception.errno, error)
                    else:
                        wrapper(src, dst, name)
                    self.assertEqual(get_errno.call_count, int(bool(error)))
                    library.assert_called_once_with(None, use_errno=True)
                    self.assertEqual(rename.argtypes, (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint))
                    self.assertIs(rename.restype, ctypes.c_int)
                    rename.assert_called_once_with(src, os.fsencode(name), dst, os.fsencode(name), 4)
                    self.assertEqual([self.runtime.tree(parent) for parent in parents], before)

    def check_parents(self, src_fd, dst_fd, source, destination):
        fingerprint = self.runtime.fixtures.fingerprint
        self.assertEqual([fingerprint(os.fstat(fd), None) for fd in (src_fd, dst_fd)], [source, destination])

    def move_into_home(self, runner, src_fd, dst_fd, name):
        self.assertIn(name, (".codex", ".claude"))
        self.check_parents(src_fd, dst_fd, runner.scratch, runner.home_pin)
        self.assertFalse(os.path.lexists(runner.home / name))
        os.rename(name, name, src_dir_fd=src_fd, dst_dir_fd=dst_fd)

    @contextmanager
    def default_moves(self, runner, scenario, pins):
        runtime = self.runtime
        fixtures = runtime.fixtures
        roots = [".codex", ".claude"] if runner.mixed else [".codex"]
        completed, attempted, staged, descriptors = [], [], {}, set()
        real_open, pinned_dir, empty_claude = os.open, fixtures.pinned_dir, runner.empty_claude
        final_dirs = set()

        def capture_open(path, flags, *args, **kwargs):
            fd = real_open(path, flags, *args, **kwargs)
            if flags & os.O_DIRECTORY or path == "listing.json":
                descriptors.add(fd)
            return fd

        def move(src_fd, dst_fd, name):
            self.assertEqual(name, roots[len(attempted)])
            self.check_parents(src_fd, dst_fd, runner.scratch, runner.home_pin)
            attempted.append(name)
            if len(attempted) == 1:
                staged.update((leaf, runtime.tree(runner.root / leaf)) for leaf in roots)
                for entries in staged.values():
                    self.assertEqual(entries["."][3], stat.S_IFDIR | 0o700)
                self.assertEqual(staged[".codex"], {".": pins[Path(".codex")]})
                self.assertEqual(staged[".codex"], runner.empty)
                if runner.mixed:
                    claude = staged[".claude"]
                    self.assertEqual(claude["."], pins[Path(".claude")])
                    self.assertEqual(claude["projects"], pins[Path(".claude/projects")])
                    self.assertEqual(claude, runner.claude_empty)
                    self.assertEqual(set(claude), {".", "projects", "listing.json"})
                    self.assertEqual(claude["listing.json"][3:], (stat.S_IFREG | 0o600, b"[]"))
                    self.assertEqual(claude["projects"][3], stat.S_IFDIR | 0o700)
            if scenario == f"{name[1:]} occupied":
                raise FileExistsError(errno.EEXIST, "mock occupied destination")
            if scenario == "unsupported":
                raise OSError(errno.ENOTSUP, "mock unsupported exclusive move")
            self.move_into_home(runner, src_fd, dst_fd, name)
            completed.append(name)

        def verify_dir(stack, pin, path, expected, *, parent=None):
            fd = pinned_dir(stack, pin, path, expected, parent=parent)
            if parent is not None:
                final_dirs.add(path)
            return fd

        def verify_claude():
            self.assertIn(runner.claude_root / "projects", final_dirs, "final projects descriptor was not verified")
            empty_claude()

        with patch.object(os, "open", side_effect=capture_open), \
             patch.object(os, "rename", wraps=os.rename) as rename, \
             patch.object(fixtures, "rename_exclusive", side_effect=move), \
             patch.object(fixtures, "pinned_dir", side_effect=verify_dir), \
             patch.object(runner, "empty_claude", side_effect=verify_claude):
            yield
            self.check_closed(descriptors)
            if scenario == "unsupported" or scenario.endswith((" occupied", " inode")):
                self.assertEqual(rename.call_count, len(completed), "unexpected fallback rename")
        if scenario in ("clean", "banner", "claude occupied", "claude inode", "projects inode") or scenario.startswith("late ") \
                or scenario in ("CLAUDE_CONFIG_DIR", "CODEX_HOME"):
            self.assertEqual(attempted, roots)
        elif scenario in ("codex occupied", "codex inode", "unsupported", "extra", "replaced"):
            self.assertEqual(attempted, [".codex"])
        else:
            self.assertEqual(attempted, [])
        if scenario in ("clean", "unsupported") or scenario.endswith((" occupied", " inode")):
            for name in roots:
                present, vacant = (runner.home, runner.root) if name in completed else (runner.root, runner.home)
                self.assertFalse(os.path.lexists(vacant / name))
                self.assertEqual(runtime.tree(present / name), staged[name])

    def changed_inode(self, value):
        return value[0], value[1] + 1, *value[2:]

    def test_default(self):
        runtime = self.runtime
        installer = b"fixture installer"
        archive = io.BytesIO()
        with tarfile.open(fileobj=archive, mode="w:gz") as payload:
            entry = tarfile.TarInfo("pixel-agent-pals/install.sh")
            entry.size = len(installer)
            payload.addfile(entry, io.BytesIO(installer))
        for scenario in ("clean", "label", "harbor", "existing", "link", "foreign", "extra", "replaced",
                         "settings", "command", "fallback", "override", "codex occupied", "unsupported",
                         "codex inode", "late clean archive"):
            home = self.root / scenario
            home.mkdir()
            source, sentinel = home / ".codex", home / "preserve"
            runner = runtime.Run(home, "a" * 40, runtime.r.CASES["codex"])
            sentinel.write_bytes(b"keep")
            bin_dir = home / "bin"
            bin_dir.mkdir()
            target = home / ".local/bin/claude"
            if scenario == "fallback":
                target.parent.mkdir(parents=True)
            real_pin, real_info = runtime.pin, runtime.info
            pins = {}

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
                self.record_default_pin(runner, path, value, pins)
                if scenario == "codex inode" and path == source:
                    changed.append(path)
                    return self.changed_inode(value)
                if path == source and not (source / "added").exists() and not (home / "old").exists():
                    if scenario == "late clean archive":
                        shutil.copy2(runner.archive.rename(home / "old"), runner.archive)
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

            changed = []
            with self.subTest(scenario=scenario), redirect_stdout(StringIO()), self.default_moves(runner, scenario, pins), \
                 patch.dict(os.environ, {"USER": "host", "PATH": str(bin_dir)}, clear=True), \
                 patch.object(runtime, "git", return_value=archive.getvalue()) as git, \
                 patch.object(runtime.r, "free_port", side_effect=free_port), \
                 patch.object(runtime, "domain_status", return_value=runner.domain), \
                 patch.object(runtime, "label_absent", return_value=scenario != "label"), \
                 patch.object(runtime, "pin", side_effect=pin), patch.object(runtime, "info", side_effect=info), \
                 patch("pathlib.Path.home", return_value=home), patch.object(runner, "identity"), \
                 patch.object(runtime, "invoke", side_effect=install) as invoke, patch.object(runtime, "probe") as probe:
                if scenario == "clean":
                    runner.install()
                    self.assertEqual(runner.empty["."], pins[Path(".codex")])
                    git.assert_called_once_with("archive", "--format=tar.gz", "--prefix=pixel-agent-pals/", "a" * 40)
                    invoke.assert_called_once()
                elif scenario in ("codex occupied", "unsupported"):
                    with self.assertRaises(OSError) as exc:
                        runner.install()
                    self.assertEqual(exc.exception.errno, errno.ENOTSUP if scenario == "unsupported" else errno.EEXIST)
                    invoke.assert_not_called()
                else:
                    with self.assertRaises(RuntimeError):
                        runner.install()
                    invoke.assert_not_called()
                probe.assert_not_called()
                self.assertEqual(changed, [source] if scenario == "codex inode" else [])
            self.assertEqual(sentinel.read_bytes(), b"keep")

        self.mixed_defaults(archive.getvalue())
        self.check_exclusive()

    def mixed_defaults(self, archive):
        runtime = self.runtime
        scenarios = ("clean", "claude link", "codex link", "garden", "harbor", "projects link",
                     "late garden", "late harbor", "late command", "late PATH", "CLAUDE_CONFIG_DIR",
                     "CODEX_HOME", "late settings", "late install", "late label", "late scratch",
                     "late stub", "late script", "late claude", "late codex", "late projects", "late listing", "banner",
                     "codex occupied", "claude occupied", "unsupported", "codex inode", "claude inode", "projects inode")
        for scenario in scenarios:
            with self.subTest(mixed=scenario), redirect_stdout(StringIO()):
                home = self.root / ("mixed-" + scenario.replace(" ", "-"))
                home.mkdir()
                runner = runtime.Run(home, "a" * 40, runtime.r.CASES["claude"], runtime.r.CASES["codex"])
                claude, codex = home / ".claude", home / ".codex"
                projects = claude / "projects"
                pins, changed, real_pin = {}, [], runtime.pin
                staged_projects = runner.root / ".claude/projects"
                first_failure = {"codex inode": codex, "claude inode": claude, "projects inode": projects}.get(scenario)
                def pin(path, kind):
                    value = real_pin(path, kind)
                    self.record_default_pin(runner, path, value, pins)
                    if path == first_failure:
                        changed.append(path)
                        return self.changed_inode(value)
                    return value

                foreign = home / "foreign"
                foreign.mkdir()
                (foreign / "keep").write_bytes(b"keep")
                unchanged = runtime.tree(foreign)
                bin_dir = home / "bin"
                bin_dir.mkdir()
                late = {
                    "late garden": home / "garden", "late harbor": home / "harbor",
                    "late command": bin_dir / "claude", "late settings": home / ".claude.json",
                    "late install": runner.plist, "late scratch": runner.root, "late stub": runner.stub,
                    "late script": runner.script, "late claude": claude, "late codex": codex,
                    "late projects": projects, "late listing": claude / "listing.json",
                }
                def refusal(*args, **kwargs):
                    self.assertEqual(args, (str(runner.stub), "unexpected"))
                    (runner.root / "listing-bad").write_bytes(b"refused\n")
                    if scenario in ("late PATH", "CLAUDE_CONFIG_DIR", "CODEX_HOME"):
                        os.environ[scenario.removeprefix("late ")] = str(foreign)
                    if scenario in late:
                        path = late[scenario]
                        if path.is_dir():
                            path.rename(home / "displaced")
                            shutil.copytree(home / "displaced", path)
                        else:
                            body = path.read_bytes() if path.exists() else b"occupied"
                            if path.exists():
                                path.rename(home / "displaced")
                            path.parent.mkdir(parents=True, exist_ok=True)
                            path.write_bytes(body)
                            if path == runner.stub:
                                path.chmod(0o700)
                    return subprocess.CompletedProcess(args, 64, b"", b"")
                def install(*args, env, cwd, timeout, terminal):
                    self.assertEqual(args, ("/bin/sh", str(runner.script), "--local", "--port", "7357"))
                    self.assertEqual(set(env), {"HOME", "USER", "LOGNAME", "PATH", "PIXEL_AGENT_PALS_SOURCE"})
                    self.assertEqual(env["PATH"], f"{runner.stub.parent}:/usr/bin:/bin")
                    self.assertEqual((cwd, timeout, terminal), (runner.root, 90, True))
                    if scenario in ("clean", "banner"):
                        for path in (claude, codex, projects):
                            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700)
                        self.assertEqual(sorted(p.name for p in claude.iterdir()), ["listing.json", "projects"])
                        self.assertEqual((claude / "listing.json").read_bytes(), b"[]")
                        self.assertFalse(list(projects.iterdir()) or list(codex.iterdir()))
                    runner.data.mkdir(parents=True)
                    (runner.data / "settings.json").write_bytes(b'{"port": 7357, "wifi": false}')
                    (runner.data / "key").write_bytes(b"A" * 22)
                    (runner.data / "key").chmod(0o600)
                    banner = "Codex sessions" if scenario == "banner" else "Claude Code agents and Codex sessions"
                    return subprocess.CompletedProcess(args, 0,
                        f"It shows your {banner}.\nThe studio: http://localhost:7357/{'A' * 22}/\n".encode(), b"")

                for name, path in (("claude", claude), ("codex", codex)):
                    if scenario == f"{name} link":
                        path.symlink_to(foreign, target_is_directory=True)
                if scenario in ("garden", "harbor"):
                    (home / scenario).mkdir()
                open_dir = os.open

                def open_path(path, flags, *args, **kwargs):
                    if path == "projects" and scenario == "projects link":
                        staged_projects.rename(home / "displaced")
                        staged_projects.symlink_to(foreign, target_is_directory=True)
                    return open_dir(path, flags, *args, **kwargs)

                label = [True, scenario != "late label"]
                with patch.object(os, "open", side_effect=open_path), self.default_moves(runner, scenario, pins), \
                     patch.dict(os.environ, {"USER": "host", "PATH": str(bin_dir)}, clear=True), \
                     patch.object(runtime, "git", return_value=archive), patch.object(runtime.r, "free_port", return_value=7357), \
                     patch.object(runtime, "domain_status", return_value=runner.domain), patch.object(runtime, "label_absent", side_effect=label), \
                     patch.object(runtime.fixtures, "opener", return_value=nullcontext()), \
                     patch.object(runtime, "pin", side_effect=pin), \
                     patch.object(runtime, "probe", side_effect=refusal) as probe, patch.object(runner, "identity"), \
                     patch.object(runtime, "invoke", side_effect=install) as invoke, patch("pathlib.Path.home", return_value=home):
                    try:
                        if scenario == "clean":
                            runner.install()
                            self.assertEqual(runner.empty["."], pins[Path(".codex")])
                            self.assertEqual(runner.claude_empty["."], pins[Path(".claude")])
                            self.assertEqual(runner.claude_empty["projects"], pins[Path(".claude/projects")])
                        elif scenario in ("codex occupied", "claude occupied", "unsupported"):
                            with self.assertRaises(OSError) as exc:
                                runner.install()
                            self.assertEqual(exc.exception.errno, errno.ENOTSUP if scenario == "unsupported" else errno.EEXIST)
                        else:
                            with self.assertRaises(RuntimeError if first_failure else (RuntimeError, OSError)):
                                runner.install()
                    finally:
                        self.assertEqual(invoke.call_count, int(scenario in ("clean", "banner")))
                    refused_early = ("claude link", "codex link", "garden", "harbor", "projects link", "unsupported")
                    self.assertEqual(probe.call_count, int(scenario not in refused_early and not scenario.endswith((" occupied", " inode"))))
                    self.assertEqual(changed, [first_failure] if first_failure is not None else [])
                if scenario == "projects link":
                    self.assertTrue(staged_projects.is_symlink())
                    self.assertFalse((staged_projects.parent / "listing.json").exists())
                    self.assertFalse(os.path.lexists(claude) or os.path.lexists(codex))
                self.assertEqual(runtime.tree(foreign), unchanged)

    def codex_installed(self, *, mixed=False):
        runtime = self.runtime
        runner, answers = self.installed()
        runner.cases = (runtime.r.CASES["claude"], runtime.r.CASES["codex"]) if mixed else (runtime.r.CASES["codex"],)
        path = f"{runner.stub.parent}:/usr/bin:/bin" if mixed else "/usr/bin:/bin"
        if not mixed:
            runner.stub.unlink()
            runner.stub.parent.rmdir()
        job = next(iter(answers))
        loaded = answers[job][1].decode()
        start = loaded.index("\t\tPATH => ")
        end = loaded.index("\t}\n", start)
        answers[job] = 0, (loaded[:start] + f"\t\tPATH => {path}\n" + loaded[end:]).encode(), b""
        plist = plistlib.loads(runner.plist.read_bytes())
        plist["EnvironmentVariables"] = {"PATH": path}
        runner.plist.write_bytes(plistlib.dumps(plist))
        return runner, answers

    def test_job(self):
        for mixed in (False, True):
            with self.subTest(mixed=mixed):
                home = self.root / str(mixed)
                home.mkdir()
                with patch.object(self, "root", home):
                    runner, answers = self.codex_installed(mixed=mixed)
                path = f"{runner.stub.parent}:/usr/bin:/bin" if mixed else "/usr/bin:/bin"
                self.assertEqual(plistlib.loads(runner.plist.read_bytes())["EnvironmentVariables"], {"PATH": path})
                self.check_job(runner, answers)

    def check_job(self, runner, answers):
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

    @contextmanager
    def publication(self, runner, before_move, scenario=None):
        runtime, rename, replace, write_inputs = self.runtime, os.rename, os.replace, self.runtime.r.write_inputs
        staged, completed, attempted, occupied = {}, {}, [], {}
        claude = runner.claude_empty if runner.mixed else {}
        original = {".codex": runner.empty["."], ".claude": claude.get("."), ".claude/projects": claude.get("projects")}
        def write(inputs):
            for path in inputs:
                self.assertNotEqual(path.name, "listing.json", "intermediate Claude listing")
                for parent in path.parents:
                    if runner.root in parent.parents:
                        staged.setdefault(runtime.pin(parent, stat.S_ISDIR), parent)
            write_inputs(inputs)
            if isinstance(scenario, tuple) and scenario[0] == "occupied":
                name = scenario[1]
                target = runner.home / PUBLICATION[name] / name
                if any(path.parent.name == "invented" for path in inputs) == (PUBLICATION[name] != ".codex"):
                    target.write_bytes(b"sentinel")
                    occupied[target] = runtime.pin(target, stat.S_ISREG)
        def move(src_fd, dst_fd, name):
            actual = runtime.fixtures.fingerprint(os.fstat(src_fd), None)
            self.assertIn(actual, staged, name)
            destination, parent = runner.home / PUBLICATION[name], staged[actual]
            expected = Path() if destination.name == ".codex" else Path(PUBLICATION[name])
            self.assertEqual(Path(*parent.relative_to(runner.root).parts[1:]), expected)
            self.assertEqual(runtime.fixtures.fingerprint(os.fstat(dst_fd), None), original[PUBLICATION[name]])
            self.assertFalse(os.path.lexists(destination / name))
            path, kind = parent / name, stat.S_ISDIR if name in ("invented", "sessions") else stat.S_ISREG
            if name == "invented":
                self.assertFalse((path.parents[2] / "garden").exists())
                self.assertFalse((path.parents[1] / "listing.json").exists())
            saved = runtime.tree(path) if kind == stat.S_ISDIR else runtime.pin(path, kind)
            attempted.append((name, src_fd, dst_fd))
            before_move(path, name)
            if scenario == ("EEXIST", name):
                raise FileExistsError(errno.EEXIST, name)
            rename(name, name, src_dir_fd=src_fd, dst_dir_fd=dst_fd)
            completed[destination / name] = (kind, saved)
        def scratch_replace(src, dst, **kwargs):
            self.assertTrue(all(runner.root in Path(path).parents for path in (src, dst)), "ordinary replace")
            return replace(src, dst, **kwargs)
        with patch.object(runtime.fixtures, "rename_exclusive", side_effect=move), \
             patch.object(os, "rename", side_effect=AssertionError("ordinary fixture publication rename")), \
             patch.object(os, "replace", side_effect=scratch_replace), patch.object(runtime.r, "write_inputs", side_effect=write):
            try:
                yield attempted
            finally:
                if isinstance(scenario, tuple):
                    mode, name = scenario
                    leaves = list(PUBLICATION) if runner.mixed else list(PUBLICATION)[2:]
                    count = leaves.index(name) if mode == "EEXIST" else 2 * (runner.mixed and PUBLICATION[name] == ".codex")
                    self.assertEqual([leaf for leaf, *_ in attempted], leaves[:count + (mode == "EEXIST")], "attempted publication moves")
                    self.assertEqual([path.name for path in completed], leaves[:count])
                    target = runner.home / PUBLICATION[name] / name
                    if mode == "occupied":
                        self.assertEqual(runtime.pin(target, stat.S_ISREG), occupied[target])
                    else:
                        self.assertFalse(os.path.lexists(target))
        for path, (kind, saved) in completed.items():
            displaced = next((ancestor for ancestor in path.parents if ancestor.is_symlink()), None)
            if displaced:
                path = runner.home / "displaced" / path.relative_to(displaced)
            if scenario == "changed first input" and path.name == "listing-final.json":
                saved = (*saved[:4], b"[]")
            current = runtime.tree(path) if kind == stat.S_ISDIR else runtime.pin(path, kind)
            self.assertEqual(current, saved)
        self.check_closed({fd for _, *fds in attempted for fd in fds})

    def check_closed(self, descriptors):
        for fd in descriptors:
            with self.assertRaises(OSError) as exc:
                os.fstat(fd)
            self.assertEqual(exc.exception.errno, errno.EBADF)

    def test_publication(self):
        runtime = self.runtime
        desk = {"id": "tide", "name": "Tide", "family": "codex-sol"}
        good = {"now": 200, "rooms": [{"agents": [desk]}], "home": []}
        panel = {"id": "tide", "family": "codex-sol", "message": "The tide is rising."}
        earlier_reply = "The tide is low."
        route, leaves = "agent/tide.json", list(PUBLICATION)[2:]
        for scenario in ("pass", "stale", "duplicate", "home", "pending", "error", "state leak",
                         "history leak", "old state leak", "old history leak", "old reply", "wrong key",
                         "frozen", "changed job", "occupied harbor", "replaced root", "late source link",
                         *((kind, leaf) for kind in ("EEXIST", "occupied") for leaf in leaves)):
            with self.subTest(scenario=scenario), patch.dict(os.environ, {"USER": "host"}, clear=True):
                home = self.root / ("-".join(scenario) if isinstance(scenario, tuple) else scenario)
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
                    untouched = runtime.tree(foreign)
                runner.original = runner.identity()
                frames = iter([dict(good, now=None, rooms=[]), dict(good, now=199, rooms=[]),
                               {"stale": dict(good, now=199), "duplicate": dict(good, rooms=[{"agents": [desk, desk]}]),
                                "home": dict(good, home=[desk]), "pending": dict(good, claudePending=True),
                                "error": dict(good, error="refresh stopped"),
                                "state leak": dict(good, reply=panel["message"]),
                                "old state leak": dict(good, reply=earlier_reply)}
                               .get(scenario, good), dict(good, now=201),
                               dict(good, now=201 if scenario == "frozen" else 202)])
                denied, details = [], []
                empty_detail = False
                rename, mkdir = os.rename, os.mkdir
                pid = list(answers)[1]
                def make_directory(path, *args, **kwargs):
                    if scenario == "late source link" and path == "harbor" and kwargs.get("dir_fd") is not None:
                        rename(source, home / "old")
                        source.symlink_to(foreign, target_is_directory=True)
                    return mkdir(path, *args, **kwargs)
                def publish(path, name):
                    self.assertTrue(empty_detail)
                    if name == "sessions":
                        self.assertEqual(os.listdir(source), leaves[:1])
                        rollout, = path.rglob("*.jsonl")
                        self.assertIn(panel["message"], rollout.read_text())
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
                            self.assertEqual(sorted(os.listdir(source)), leaves)
                            rollout, = (source / "sessions").rglob("*.jsonl")
                            self.assertTrue(rollout.name.endswith("-tide.jsonl"))
                            if scenario in ("history leak", "old history leak"):
                                reply = earlier_reply if scenario == "old history leak" else panel["message"]
                                (runner.data / "history.jsonl").write_text(reply)
                            if scenario == "changed job" and frame["now"] == 202:
                                answers[pid] = 0, answers[pid][1].replace(b"08:09:10", b"08:09:11"), b""
                        return "application/json", json.dumps(frame).encode()
                    elif path == route:
                        self.assertEqual(status, 200 if (source / "sessions").exists() else 404)
                        if status == 200:
                            details.append(dict(panel, message=earlier_reply) if scenario == "old reply" else panel)
                            return "application/json", json.dumps(details[-1]).encode()
                        empty_detail = True
                    elif path in ("", "scan"):
                        return "text/html", b"asset"  # what archive_member returns for the pages
                    else:
                        return ("text/css" if path.endswith(".css") else "text/javascript", b"asset")
                    return "text/plain", b"Not found"
                with self.observations(runner, answers, fetch, [None, None, TimeoutError]) as (cli, stages), \
                     patch.object(os, "mkdir", side_effect=make_directory), self.publication(runner, publish, scenario) as attempted:
                    if scenario == "pass":
                        runner.reopen(runner.observe())
                        self.assertEqual(denied, ["", "scan", "state.json", route])
                        self.assertEqual(details, [panel, panel, panel])
                        cli.assert_called_once_with(str(runner.cli), env=runtime.child_env(home),
                                                    cwd=runner.root, timeout=15)
                    else:
                        expected = FileExistsError if scenario[0] == "EEXIST" else {
                            "old reply": ValueError, "frozen": TimeoutError
                        }.get(scenario, RuntimeError)
                        with self.assertRaises(expected):
                            runner.reopen(runner.observe())
                        stage = {"old reply": "reply", "wrong key": "denials", "frozen": "reopen",
                                 "changed job": "reopen"}.get(scenario, "desk")
                        self.assertIn(f"fail {stage}", stages.getvalue().splitlines())
                        if scenario == "late source link":
                            self.assertTrue(source.is_symlink())
                            self.assertEqual(list((home / "old").iterdir()), [])
                            self.assertEqual(runtime.tree(foreign), untouched)
                        if isinstance(scenario, tuple) or scenario in ("replaced root", "occupied harbor", "late source link"):
                            cli.assert_not_called()
                        if scenario in ("replaced root", "occupied harbor", "late source link"):
                            self.assertEqual(attempted, [])

    @contextmanager
    def observations(self, runner, answers, fetch, pause):
        runtime = self.runtime
        answers[("/usr/bin/python3", "-IB", "-c", runtime.READINESS, str(runner.app), "7357")] = 0, b"", b""
        link = f"The studio: http://localhost:7357/{runner.key}/\n".encode()
        with patch.object(runtime.r, "fetch", side_effect=fetch), patch.object(runtime.r, "archive_member", return_value=b"asset"), \
             patch.object(runtime.r, "pause", side_effect=pause), patch("pathlib.Path.home", return_value=runner.home), \
             patch.object(runtime, "invoke", return_value=subprocess.CompletedProcess((), 0, link, b"")) as cli, \
             redirect_stdout(StringIO()) as stages:
            yield cli, stages

    def start_mixed(self, home):
        with patch.object(self, "root", home):
            runner, answers = self.codex_installed(mixed=True)
        runtime = self.runtime
        runner.installer_pins = runner.archive_inputs()
        with patch.object(runtime.fixtures, "rename_exclusive", side_effect=lambda *args: self.move_into_home(runner, *args)):
            runtime.fixtures.prepare_defaults(runner, runtime.pin)
        (runner.root / "listing-refusal").write_bytes(b"refused\n")
        runner.stub_pins = runner.claude_stub()
        runner.original = runner.identity()
        return runner, answers

    def listing_bytes(self, claude, *, reject=False):
        marker = b"/usr/bin/python3 -ISB -c '"
        self.assertIn(marker, self.runtime.STUB)
        reader = self.runtime.STUB.split(marker, 1)[1].split(b"'", 1)[0]
        output, real_open = io.BytesIO(), os.open
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        open_listing = OSError(errno.ELOOP, "listing-final.json") if reject else lambda name, mode: real_open(claude / name, mode)
        with patch.object(os, "open", side_effect=open_listing) as opened, patch.object(sys, "stdout", SimpleNamespace(buffer=output)):
            with self.assertRaises(SystemExit) if reject else nullcontext() as exc:
                exec(reader, {})
        self.assertEqual([call.args for call in opened.call_args_list],
                         [("listing-final.json", flags)] + ([("listing.json", flags)] if not reject and not (claude / "listing-final.json").exists() else []))
        self.assertEqual(exc.exception.code if reject else 0, int(reject))
        return output.getvalue()

    def test_mixed_publication(self):
        scenarios = ("pass", "premature", "duplicate", "departure", "stale", "pending", "error", "state leak",
                     "history leak", "crossed extra", "reverse extra", "swapped message", "earlier message", "denial",
                     "changed start", "changed first input", "frozen", "repeated reopen extra",
                     "garden claude", "garden projects", "garden codex", "rename projects", "rename claude",
                     "occupied garden", "occupied harbor", "mkdir garden", "mkdir harbor", *((kind, leaf) for kind in ("EEXIST", "occupied") for leaf in PUBLICATION), *range(1, 8))
        for scenario in scenarios:
            with self.subTest(scenario=scenario), patch.dict(os.environ, {"USER": "host"}, clear=True):
                home = self.root / ("-".join(scenario) if isinstance(scenario, tuple) else str(scenario))
                home.mkdir()
                self.mixed_publication(home, scenario)

    def mixed_publication(self, home, scenario):
        runtime = self.runtime
        runner, answers = self.start_mixed(home)
        claude, codex = home / ".claude", home / ".codex"
        desks = [{"id": "claude-desk", "name": "Garden", "family": "opus"},
                 {"id": "tide", "name": "Tide", "family": "codex-sol"}]
        panels = {desk["id"]: dict(id=desk["id"], family=desk["family"], message=reply)
                  for desk, reply in zip(desks, ("Garden reply", "The tide is rising."))}
        earlier = "The tide is low."
        first = {"premature": (200, desks), "duplicate": (200, desks[:1] * 2), "stale": (199, desks[:1])}
        repeats = [(201, desks)] * (3 if scenario == "repeated reopen extra" else 2)
        frames = iter([(199, []), first.get(scenario, (200, desks[:1])),
                       (200, [] if scenario == "departure" else desks[:1]), *repeats,
                       (201 if scenario == "frozen" else 202, desks)])
        target = {"claude": claude, "projects": claude / "projects", "codex": codex}.get(str(scenario).split()[-1])
        collision = str(scenario).startswith("mkdir ")
        foreign, displaced = home / (scenario.split()[-1] if collision else "foreign"), home / "displaced"
        (foreign / "projects").mkdir(parents=True)
        (foreign / "keep").write_bytes(b"keep")
        (foreign / "listing.json").write_bytes(b"foreign listing")
        (foreign / "projects/keep").write_bytes(b"foreign transcript")
        unchanged, before_swap = runtime.tree(foreign), None
        empty404, details, denied, events, mkdir_attempts = [], [], [], [], []
        mkdir, rename, absent = os.mkdir, os.rename, runtime.absent
        if scenario in ("occupied garden", "occupied harbor"):
            (home / scenario.split()[-1]).write_bytes(b"sentinel")
        def swap():
            nonlocal before_swap
            before_swap = runtime.tree(target)
            rename(target, displaced)
            target.symlink_to(foreign, target_is_directory=True)
        def make_directory(path, *args, **kwargs):
            if collision and path == foreign.name:
                fd = kwargs["dir_fd"]
                self.assertEqual(runtime.fixtures.fingerprint(os.fstat(fd), None), runner.home_pin)
                mkdir_attempts.append(fd)
                raise FileExistsError(errno.EEXIST, path)
            if kwargs.get("dir_fd") is not None and path == "garden" and str(scenario).startswith("garden "):
                swap()
            if kwargs.get("dir_fd") is not None and path == "harbor" and scenario == "changed first input":
                (claude / "listing-final.json").write_bytes(b"[]")
            return mkdir(path, *args, **kwargs)
        def publish(path, name):
            self.assertEqual(empty404, ["claude-desk", "tide"])
            self.assertEqual(runtime.pin(claude / "listing.json", stat.S_ISREG), runner.claude_empty["listing.json"])
            if name in ("invented", "listing-final.json"):
                self.assertFalse((claude / "listing-final.json").exists())
                self.assertEqual(self.listing_bytes(claude), b"[]")
            if scenario == {"listing-final.json": "rename claude", "invented": "rename projects"}.get(name, ""):
                swap()
            if scenario != ("EEXIST", name):
                events.append(name)
        def fetch(port, key, path, deadline, status=200):
            self.assertEqual(port, 7357)
            if key != runner.key:
                self.assertEqual((key, status), ("B" + "A" * 21, 404))
                denied.append(path)
                runtime.require(scenario != "denial" or path != "agent/tide.json")
                return "text/plain", b"Not found"
            if path == "state.json":
                now, visible = next(frames)
                with (runner.root / "listing-called").open("ab") as marker:
                    marker.write(b"called 42\n")
                row = dict(now=now, rooms=[{"agents": visible}] if visible else [], home=[])
                if visible:
                    row.update({"pending": {"claudePending": True}, "error": {"error": "refresh stopped"},
                                "state leak": {"extra": earlier}}.get(scenario, {}))
                    if scenario == "history leak":
                        (runner.data / "history.jsonl").write_text("The tide is rising.")
                    if scenario == "changed start" and now == 202:
                        ps = list(answers)[1]
                        answers[ps] = 0, answers[ps][1].replace(b"08:09:10", b"08:09:11"), b""
                return "application/json", json.dumps(row).encode()
            if path.startswith("agent/"):
                sid = path.removeprefix("agent/").removesuffix(".json")
                if status == 404:
                    self.assertEqual(self.listing_bytes(claude), b"[]")
                    empty404.append(sid)
                    return "text/plain", b"Not found"
                detail = dict(panels[sid])
                details.append(sid)
                events.append(sid)
                read = len(details)
                if scenario == read or (scenario == "repeated reopen extra" and read == 6):
                    detail["extra"] = earlier if read % 2 else {"nested": f"Earlier: {earlier} End"}
                if scenario == "crossed extra" and read == 1:
                    detail["extra"] = panels["tide"]["message"]
                if scenario == "reverse extra" and sid == "tide":
                    detail["extra"] = panels["claude-desk"]["message"]
                if scenario == "swapped message" or (scenario == "earlier message" and sid == "tide"):
                    detail["message"] = earlier if scenario == "earlier message" else panels["tide"]["message"]
                return "application/json", json.dumps(detail).encode()
            if path in ("", "scan"):
                return "text/html", b"asset"  # what archive_member returns for the pages
            return ("text/css" if path.endswith(".css") else "text/javascript", b"asset")
        with self.observations(runner, answers, fetch, [None, TimeoutError] if scenario == "frozen" else None) as (cli, stages), \
             patch.object(runtime, "absent", side_effect=lambda base, path: None if collision and path == foreign else absent(base, path)), \
             patch.object(os, "mkdir", side_effect=make_directory), self.publication(runner, publish, scenario) as attempted:
            if scenario == "pass":
                runner.reopen(runner.observe())
                self.assertEqual(empty404, ["claude-desk", "tide"])
                self.assertEqual(details, ["claude-desk"] + ["claude-desk", "tide"] * 3)
                self.assertEqual(denied, ["", "scan", "state.json", "agent/claude-desk.json", "agent/tide.json"])
                self.assertEqual(events[:5], ["invented", "listing-final.json", "claude-desk", "session_index.jsonl", "sessions"])
                cli.assert_called_once_with(str(runner.cli), env=runtime.child_env(home), cwd=runner.root, timeout=15)
                final = (claude / "listing-final.json").read_bytes()
                self.assertEqual([self.listing_bytes(claude) for _ in range(2)], [final, final])
                self.assertEqual(self.listing_bytes(claude, reject=True), b"")
                self.assertEqual(json.loads(final), [dict(sessionId="claude-desk", name="Garden", cwd=str(home / "garden"), status="idle", pid=1)])
            else:
                expected = FileExistsError if collision or (isinstance(scenario, tuple) and scenario[0] == "EEXIST") else {
                    "swapped message": ValueError, "earlier message": ValueError, "frozen": TimeoutError
                }.get(scenario, RuntimeError)
                stage = {**dict.fromkeys(("earlier message", "reverse extra", 2, 3), "reply"), "denial": "denials",
                         **dict.fromkeys(("changed start", "frozen", "repeated reopen extra", 4, 5, 6, 7), "reopen")}.get(scenario, "desk")
                with self.assertRaises(expected) as error:
                    runner.reopen(runner.observe())
                self.assertIn(f"fail {stage}", stages.getvalue().splitlines())
                if collision:
                    self.assertEqual((len(mkdir_attempts), error.exception.errno), (1, errno.EEXIST), "project mkdir receipt")
                    self.check_closed(mkdir_attempts)
                    self.assertEqual(runtime.tree(codex), runner.empty)
                if collision or target is not None:
                    self.assertEqual(runtime.tree(foreign), unchanged)
                if isinstance(scenario, int):
                    self.assertEqual(len(details), scenario)
                if scenario in (1, "crossed extra", "mkdir garden"):
                    self.assertEqual(((home / "harbor").exists(), runtime.tree(codex)), (False, runner.empty))
                occupied = scenario in ("occupied garden", "occupied harbor")
                if occupied:
                    self.assertEqual((home / scenario.split()[-1]).read_bytes(), b"sentinel")
                if occupied or collision or scenario == "changed first input":
                    prefix = [] if scenario in ("occupied garden", "mkdir garden") else ["invented", "listing-final.json"]
                    self.assertEqual([name for name, *_ in attempted], prefix, "attempted publication moves")
                if occupied or collision or target is not None or scenario == "changed first input" or isinstance(scenario, tuple):
                    cli.assert_not_called()
                if target is not None:
                    self.assertTrue(target.is_symlink())
                    if str(scenario).startswith("garden "):
                        self.assertEqual(events, [])
                        self.assertEqual(runtime.tree(displaced), before_swap)
                    else:
                        self.assertEqual(events, ["invented"] if scenario == "rename projects" else ["invented", "listing-final.json"])

    def check_source_rejection(self, runner, cli):
        for args in ((), ("uninstall",)):
            with self.assertRaises(RuntimeError):
                runner.call(*args)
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
                    self.check_source_rejection(runner, cli)
                    runner.data.rename(runner.root / "retired")
                    runner.cli.unlink()
                    runner.plist.unlink()
                    with self.assertRaises(RuntimeError):
                        runner.cleanup()
        for change in (None, ".claude/listing.json", ".claude/listing-final.json", ".codex/session_index.jsonl"):
            with self.subTest(mixed=change), patch.dict(os.environ, {"USER": "host"}, clear=True):
                home = self.root / ("mixed-" + str(change).replace("/", "-"))
                home.mkdir()
                runner, answers = self.start_mixed(home)
                with self.publication(runner, lambda *_: None):
                    runtime.fixtures.publish_claude(runner, runtime.pin)
                    runner.sources = runner.inputs(runner.cases[:1])
                    runtime.fixtures.publish_codex(runner, runtime.pin)
                runner.sources = runner.inputs()
                path = home / change if change else None
                def uninstall(*args, **kwargs):
                    runner.data.rename(runner.root / "retired")
                    runner.cli.unlink()
                    runner.plist.unlink()
                    answers[list(answers)[1]] = 1, b"", b""
                    if path:
                        path.write_bytes(b"edited")
                    return subprocess.CompletedProcess(args, 0, b"", b"")
                with patch.object(runtime, "invoke", side_effect=uninstall) as cli, \
                     patch.object(runtime, "domain_status", return_value=runner.domain), \
                     patch.object(runtime, "label_absent", return_value=True), \
                     patch.object(runtime.r, "connect_result", return_value=errno.ECONNREFUSED):
                    if path:
                        body = path.read_bytes()
                        path.write_bytes(b"edited")
                        self.check_source_rejection(runner, cli)
                        path.write_bytes(body)
                    with self.assertRaises(RuntimeError) if path else nullcontext():
                        runner.call("uninstall")
                    cli.assert_called_once_with(str(runner.cli), "uninstall", env=runtime.child_env(home),
                                                cwd=runner.root, timeout=15)
                    with self.assertRaises(RuntimeError) if path else nullcontext():
                        runner.cleanup()
                    if not path:
                        self.assertEqual(runner.inputs(), runner.sources)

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
    CodexChecks.runtime, CodexChecks.setUp, CodexChecks.installed = runtime, checks.setUp, checks.installed
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(CodexChecks)
    upgrade_tests = runpy.run_path(str(Path(__file__).with_name("check_macos_upgrade_selftest.py")))["upgrade_tests"]
    result = unittest.TextTestRunner().run(unittest.TestSuite((suite, upgrade_tests(CodexChecks))))
    if not result.testsRun or not result.wasSuccessful():
        sys.exit(1)
