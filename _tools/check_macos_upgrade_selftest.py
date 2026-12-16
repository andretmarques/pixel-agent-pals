"""Mocked checks for the mixed macOS upgrade."""
import errno
import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import tarfile
import time
import unittest
from contextlib import contextmanager, redirect_stdout
from unittest.mock import Mock, patch


REVISIONS = (
    "b98b20bf037607774d95cd2af4aa31d48f885b33",
    "f2fc1eb226836f0b0a8a01c7266418c9823e2182",
)
DIGESTS = (
    "dc310b7561ee1090afbbdd3f552f7f229c19532021a32133022c383be5781cfd",
    "00fca2a91bfdfe242ec5e1b53272259ac8a70342c5ad1b76656fad59b5bb2155",
)
INSTALLER_DIGEST = "33f7b1de391744d4b4a90349b931d71f42b0a873af58d800fa11f00dace8a812"
INSTALLER = b"fixture installer"
AGENTS = (b"old agents", b"new agents")


def digest(body):
    return hashlib.sha256(body).hexdigest()


MANIFESTS = {
    digest(AGENTS[0]): "014bb77d3dffd5a0e5e0551e35173436e0ce2628faaa83bcf49520f82b53ff61",
    digest(AGENTS[1]): "72d5f162cf522c5a971b23030c08c8ebe098f8f051d4abbcc21c19725012d7e4",
}


def release(agents, *, prefix="pixel-agent-pals/", installer=INSTALLER, js=b"fixture js"):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w:gz") as archive:
        root = tarfile.TarInfo(prefix)
        root.type = tarfile.DIRTYPE
        archive.addfile(root)
        web = tarfile.TarInfo(prefix + "web/")
        web.type = tarfile.DIRTYPE
        archive.addfile(web)
        for name, body in (("install.sh", installer), ("agents.py", agents),
                           ("pals.py", b"fixture"), ("web/studio.js", js)):
            entry = tarfile.TarInfo(prefix + name)
            entry.size = len(body)
            archive.addfile(entry, io.BytesIO(body))
    return output.getvalue()


class UpgradeChecks(unittest.TestCase):
    def archive_git(self, runner, scenario, requested):
        runtime = self.runtime
        shallow = scenario in ("shallow", "failed fetch", "large fetch")
        fetch = ("fetch", "--no-tags", "--no-recurse-submodules", "--depth=1",
                 "https://github.com/andretmarques/pixel-agent-pals.git", *REVISIONS)

        def git(*args):
            if args == ("rev-parse", "--is-shallow-repository"):
                return b"true\n" if shallow else b"false\n"
            self.assertFalse(shallow)
            return object_data(args)

        def object_data(args):
            sha = args[-1]
            if args[0] == "rev-parse":
                revision = sha.removesuffix("^{commit}")
                self.assertIn(revision, REVISIONS)
                return (REVISIONS[0] if scenario == "wrong object" else revision).encode() + b"\n"
            self.assertEqual(args, ("archive", "--format=tar.gz", "--prefix=pixel-agent-pals/", sha))
            requested.append(sha)
            agents = AGENTS[0] if scenario == "repeated payload" else AGENTS[REVISIONS.index(sha)]
            installer = b"wrong installer" if scenario == "wrong installer" else INSTALLER
            if scenario == "changed JS" and sha == REVISIONS[1]:
                return release(agents, js=b"fixture jS")
            return release(agents, prefix="bad/" if scenario == "bad prefix" else "pixel-agent-pals/", installer=installer)

        def command(*args, env, cwd, timeout):
            repo = runner.root / "upgrade.git"
            self.assertTrue(shallow)
            self.assertEqual((cwd, args[0]), (repo, "/usr/bin/git"))
            self.assertEqual(env, {**runtime.SYSTEM, "HOME": str(repo),
                                   "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0"})
            if args[1:] == ("init", "--bare"):
                self.assertEqual(timeout, 15)
                return subprocess.CompletedProcess(args, 0, b"", b"")
            if args[1:] == fetch:
                self.assertEqual(timeout, 60)
                return subprocess.CompletedProcess(args, int(scenario == "failed fetch"),
                                                   b"", b"x" * 100_000 if scenario == "large fetch" else b"")
            self.assertEqual(args[1:3], ("-C", str(repo)))
            self.assertEqual(timeout, 15)
            return subprocess.CompletedProcess(args, 0, object_data(args[3:]), b"")

        return git, command

    def test_upgrade_archives(self):
        runtime = self.runtime
        fixtures = runtime.fixtures
        self.assertEqual(fixtures.UPGRADE_REVISIONS, tuple(zip(REVISIONS, DIGESTS)))
        self.assertEqual(fixtures.UPGRADE_INSTALLER, INSTALLER_DIGEST)
        for scenario in ("full", "shallow", "missing object", "wrong object", "bad prefix",
                         "changed JS", "wrong installer", "repeated payload", "failed fetch", "large fetch"):
            with self.subTest(scenario=scenario):
                runner = runtime.Run(self.root, "a" * 40, runtime.r.CASES["claude"], runtime.r.CASES["codex"])
                runner.sources = {}
                requested = []
                git, command = self.archive_git(runner, scenario, requested)

                def missing(*args):
                    if args == ("rev-parse", REVISIONS[1] + "^{commit}"):
                        raise RuntimeError
                    return git(*args)

                with redirect_stdout(io.StringIO()), patch.object(runtime, "git", side_effect=missing if scenario == "missing object" else git), \
                     patch.object(runtime, "invoke", side_effect=command) as invoke, \
                     patch.dict(fixtures.archive_checks["MANIFESTS"], MANIFESTS), \
                     patch.object(fixtures, "UPGRADE_REVISIONS", tuple(zip(REVISIONS, map(digest, AGENTS)))), \
                     patch.object(fixtures, "UPGRADE_INSTALLER", digest(INSTALLER)):
                    if scenario in ("full", "shallow"):
                        first, second = fixtures.archives(runner, runtime)
                        self.assertEqual(requested, list(REVISIONS))
                        self.assertNotEqual(first.archive, second.archive)
                        self.assertNotEqual(first.script, second.script)
                        self.assertEqual((first.script.read_bytes(), second.script.read_bytes()), (INSTALLER, INSTALLER))
                    else:
                        with self.assertRaises((RuntimeError, ValueError)):
                            fixtures.upgrade(runner, runtime)
                    installer_calls = [call.args for call in invoke.call_args_list if call.args[0] == "/bin/sh"]
                    self.assertEqual(installer_calls, [])
                    if scenario in ("shallow", "failed fetch", "large fetch"):
                        fetches = [call for call in invoke.call_args_list if call.args[1] == "fetch"]
                        self.assertEqual(len(fetches), 1)

    def published_mixed(self, home):
        runtime = self.runtime
        runner, answers = self.start_mixed(home)
        runner.original_path = os.environ["PATH"]
        with patch.object(runtime.fixtures, "rename_exclusive",
                          side_effect=lambda src, dst, name: os.rename(name, name, src_dir_fd=src, dst_dir_fd=dst)):
            runtime.fixtures.publish_claude(runner, runtime.pin)
            runner.sources = runner.inputs(runner.cases[:1])
            runtime.fixtures.publish_codex(runner, runtime.pin)
        runner.sources = runner.inputs()
        return runner, answers

    @contextmanager
    def mixed_upgrade(self, label, *, at=None, mutate=None):
        runtime, r = self.runtime, self.runtime.r
        home = self.root / label.replace(" ", "-")
        home.mkdir()
        with patch.dict(os.environ, {"USER": "host", "PATH": "/usr/bin:/bin"}, clear=True):
            runner, answers = self.published_mixed(home)
            job, ps, listener, port = list(answers)
            live = answers.copy()
            vacant = (113, b"", f'Could not find service "pixel-agent-pals" in domain for user gui: {os.getuid()}'.encode())
            domain = ("/bin/launchctl", "print", runner.domain)
            answers[domain] = (0, f"{runner.domain} = {{\n}}\n".encode(), b"")
            gone = (1, b"", b"")
            plist, wrapper = runner.plist.read_bytes(), runner.launcher.read_bytes()
            actions, requested, fired = [], [], []
            clock = [100]
            git, _ = self.archive_git(runner, "full", requested)
            ps_new = (*ps[:3], "43", *ps[4:])
            lsof_new = (*listener[:4], "43", *listener[5:])
            scripts = tuple(str(runner.root / f"upgrade-{number}.sh") for number in (1, 2))
            phase = installed = None
            retired = False
            trace = {"replacement": [], "uninstall": []}

            def inject(event, value):
                if event[0] == "fetch":
                    event = (installed, *event)
                if event == at and not fired:
                    fired.append(event)
                    return mutate(value)
                return value

            def retire():
                runner.plist.unlink()
                runner.cli.unlink()
                shutil.rmtree(runner.data)
                answers.update({job: vacant, ps: gone, ps_new: gone})
                answers.pop(port, None)

            def command(*args, env, cwd, timeout):
                nonlocal phase, installed, retired
                self.assertEqual(cwd, runner.root)
                if phase:
                    trace[phase].append(("invoke", args[1:] if phase == "uninstall" else args[2:]))
                phase = None
                if args == (str(runner.cli), "uninstall"):
                    self.assertEqual(timeout, 15)
                    actions.append(("uninstall",))
                    retired = True
                    retire()
                    inject(("uninstall", "return"), (runner, answers, ((job, live[job]), (ps_new, live[ps]), (ps, live[ps]))))
                    return subprocess.CompletedProcess(args, 0, b"", b"")
                self.assertEqual((args[0], timeout), ("/bin/sh", 90))
                number = scripts.index(args[1])
                self.assertEqual(installed, REVISIONS[0] if number else None)
                installed = REVISIONS[number]
                self.assertEqual(args[2:], () if number else ("--local", "--port", "7357"))
                archive = runner.root / f"upgrade-{number + 1}.tar.gz"
                self.assertEqual(set(env), {"PATH", "HOME", "USER", "LOGNAME", "PIXEL_AGENT_PALS_SOURCE"})
                self.assertEqual(env["PIXEL_AGENT_PALS_SOURCE"], archive.as_uri())
                self.assertEqual(env["PATH"], f"{runner.stub.parent}:/usr/bin:/bin")
                actions.append(args[2:])
                inject((installed, "shell entry"), (args, timeout))
                pid = inject((installed, "shell listing"), 43 if number else 42)
                if pid is not None:
                    with (runner.root / "listing-called").open("ab") as marker:
                        marker.write(f"called {pid}\n".encode())
                if number == 0:
                    runner.data.mkdir()
                    runner.launcher.write_bytes(wrapper)
                    runner.launcher.chmod(0o755)
                    runner.cli.symlink_to(runner.launcher)
                    (runner.data / "key").write_bytes(b"C" * 22)
                    (runner.data / "key").chmod(0o600)
                    (runner.data / "settings.json").write_text('{"wifi": false, "port": 7357}')
                    answers.update(live)
                else:
                    inject((installed, "shell settings"), runner.data)
                    if inject((installed, "shell pid"), 43) == 43:
                        answers[job] = 0, live[job][1].replace(b"pid = 42", b"pid = 43"), b""
                        answers[ps_new] = live[ps]
                        for address in (lsof_new, port):
                            lines = live[port][1].replace(b"p42", b"p43")
                            if address == port:
                                lines = inject((installed, "shell listeners"), (lines, live[port][1]))[0]
                            current = json.loads((runner.data / "settings.json").read_bytes())["port"]
                            if current != 7357:
                                address = tuple(flag.replace(":7357", f":{current}") for flag in address)
                                lines = lines.replace(b":7357", f":{current}".encode())
                                answers[port] = gone
                            answers[address] = 0, lines, b""
                        answers[ps] = inject((installed, "shell old pid"), (gone, live[ps]))[0]
                    shutil.rmtree(runner.app)
                for name, (_, body) in runtime.archive_payload(archive).items():
                    if body is not None:
                        path = runner.app / name
                        path.parent.mkdir(parents=True, exist_ok=True)
                        if name == "agents.py":
                            body = inject((installed, "shell agents.py"), body)
                        path.write_bytes(body)
                runner.plist.write_bytes(plist)
                current = json.loads((runner.data / "settings.json").read_bytes())["port"]
                key = (runner.data / "key").read_text()
                output = f"It shows your Claude Code agents and Codex sessions.\nThe studio: http://localhost:{current}/{key}/\n"
                return subprocess.CompletedProcess(args, 0, output.encode(), b"")

            # These probe names follow the argv of the mocked service, independently of the guard.
            active_probes = {
                "replacement": dict(zip((job, ps, listener, port), ("job", "ps", "PID lsof", "port lsof"))),
                "uninstall": dict(zip((job, ps_new, lsof_new, port), ("job", "ps", "PID lsof", "port lsof"))),
            }
            environment, real_probe = runtime.Run.environment, runtime.probe
            identity, pin = runtime.Run.identity, runtime.pin
            inputs, archive_inputs, absent = runtime.Run.inputs, runtime.Run.archive_inputs, runtime.absent
            inside_identity = False
            changed_read = archive_reader = None
            surviving = next(path for path, value in runner.original[0].items()
                             if stat.S_ISDIR(value[3]) and path != runner.data)

            def arm(view, purpose):
                nonlocal phase
                env = environment(view, purpose)
                if view.sha == REVISIONS[1] and phase is None and not retired:
                    if purpose == "uninstall":
                        phase = "uninstall"
                    elif purpose == "install" and installed == REVISIONS[0]:
                        phase = "replacement"
                    if phase:
                        inject((phase, "environment"), runner)
                return env

            def probe(*args, **kwargs):
                result = real_probe(*args, **kwargs)
                name = active_probes.get(phase, {}).get(args)
                if name:
                    trace[phase].append(name)
                    result = inject((phase, name), result)
                    if name == "port lsof":
                        inject((phase, name, "after"), runner)
                elif installed == REVISIONS[1] and not retired and (args == port or args == ps):
                    inject((installed, "identity delay" if args == port else "retirement delay"), clock)
                return result

            def observe_identity(view):
                nonlocal inside_identity, changed_read
                inside_identity = True
                try:
                    value = identity(view)
                finally:
                    inside_identity = False
                if phase:
                    trace[phase].append(("identity", view.sha))
                    changed_read = inject((phase, "after identity"), None)
                    if changed_read == "staging":
                        plant_staging(runner)
                return value

            def observed(name, value, corrupt):
                nonlocal changed_read
                if phase and not inside_identity:
                    trace[phase].append(name)
                    if changed_read == name:
                        changed_read = None
                        return corrupt(value)
                return value

            def observe_pin(path, *args, **kwargs):
                value = pin(path, *args, **kwargs)
                if path == surviving:
                    return observed("surviving parent", value, changed_inode)
                return value

            def observe_inputs(view, *args, **kwargs):
                nonlocal archive_reader
                previous_reader = archive_reader
                archive_reader = "input pins"
                try:
                    value = inputs(view, *args, **kwargs)
                finally:
                    archive_reader = previous_reader
                name = "clean inputs" if view is runner else "active inputs"
                def changed(value):
                    key = next(iter(value))
                    source, *rest = value[key]
                    return {**value, key: ({**source, ".": changed_inode(source["."])}, *rest)}
                return observed(name, value, changed)

            def observe_archive(view):
                value = archive_inputs(view)
                if view is runner:
                    return value
                return observed((archive_reader or "release pins", view.sha), value,
                                lambda pair: (changed_inode(pair[0]), pair[1]))

            install_archive = runtime.Run.install_archive

            def observe_install(view, *args, **kwargs):
                nonlocal archive_reader
                previous_reader = archive_reader
                archive_reader = "install pins"
                try:
                    return install_archive(view, *args, **kwargs)
                finally:
                    archive_reader = previous_reader

            def observe_absent(home, path):
                if phase and path == runner.data / "app.new":
                    trace[phase].append("staging")
                return absent(home, path)

            retire()
            with patch.object(time, "monotonic", side_effect=lambda: clock[0]), \
                 patch.object(runtime, "probe", side_effect=probe), patch.object(runtime, "git", side_effect=git), \
                 patch.object(runtime, "invoke", side_effect=command) as invoked, \
                 patch.object(runtime.Run, "environment", arm), patch.object(runtime.Run, "identity", observe_identity), \
                 patch.object(runtime.Run, "inputs", observe_inputs), patch.object(runtime.Run, "archive_inputs", observe_archive), \
                 patch.object(runtime.Run, "install_archive", observe_install), \
                 patch.object(runtime, "pin", observe_pin), patch.object(runtime, "absent", observe_absent), \
                 patch.dict(runtime.fixtures.archive_checks["MANIFESTS"], MANIFESTS), \
                 patch.object(runtime.fixtures, "UPGRADE_REVISIONS", tuple(zip(REVISIONS, map(digest, AGENTS)))), \
                 patch.object(runtime.fixtures, "UPGRADE_INSTALLER", digest(INSTALLER)), \
                 patch.object(r, "free_port", return_value=7357), patch("pathlib.Path.home", return_value=home), \
                 patch.object(r, "pause", side_effect=TimeoutError), \
                 patch.object(r, "connect_result", side_effect=lambda *_: inject(("cleanup", "connect"), errno.ECONNREFUSED)):
                runner.mock_trace = trace
                yield runner, actions, requested, fired, inject
                self.assertEqual(len(invoked.call_args_list), len(actions))
                self.assertEqual(fired, [] if at is None else [at])

    def handoff_faults(self, phase):
        after_port = (phase, "port lsof", "after")
        for probe, before, after in (
            ("job", b"state = running", b"state = waiting"),
            ("ps", b"08:09:10", b"08:09:11"),
            ("PID lsof", b"p42" if phase == "replacement" else b"p43", b"p99"),
            ("port lsof", b"n127.0.0.1", b"n*"),
        ):
            yield probe, (phase, probe), replace_stdout(before, after), None
        yield "extra port listener", (phase, "port lsof"), replace_stdout(b"p4", b"p99\nn127.0.0.1:7357\np4"), None
        paths = {
            "CLI": lambda run: run.cli, "settings": lambda run: run.data / "settings.json",
            "key": lambda run: run.data / "key", "wrapper": lambda run: run.launcher,
            "plist": lambda run: run.plist, "installed app": lambda run: run.app / "agents.py",
            "clean archive": lambda run: run.archive, "clean script": lambda run: run.script,
            "first archive": lambda run: run.root / "upgrade-1.tar.gz",
            "first script": lambda run: run.root / "upgrade-1.sh",
            "second archive": lambda run: run.root / "upgrade-2.tar.gz",
            "second script": lambda run: run.root / "upgrade-2.sh",
            "stub": lambda run: run.stub, "Garden": lambda run: run.home / "garden",
            "Codex index": lambda run: run.home / ".codex/session_index.jsonl",
        }
        for label, path in paths.items():
            yield label, after_port, lambda run, path=path: replace_path(run, path(run)), path
        yield "staging", after_port, plant_staging, "staging"
        if phase == "replacement":
            for label in ("first archive", "second script", "clean archive", "Garden", "stub", "Codex index"):
                path = paths[label]
                yield label + " at environment", (phase, "environment"), lambda run, path=path: replace_path(run, path(run)), path
            yield "staging at environment", (phase, "environment"), plant_staging, "staging"
        reads = ["surviving parent", "clean inputs", *(("release pins", sha) for sha in REVISIONS), "staging"]
        if phase == "uninstall":
            reads.append("active inputs")
        for name in reads:
            label = f"{REVISIONS.index(name[1]) + 1} release pins" if isinstance(name, tuple) else name
            yield f"late {label}", (phase, "after identity"), lambda _, name=name: name, "staging" if name == "staging" else None

    def assert_handoff_fault(self, runner, actions, fired, at, expected, artifact):
        self.assertEqual(fired, [at])
        self.assertEqual(actions, expected, f"{at}: actual actions {actions!r}")
        if artifact == "staging":
            self.assertTrue((runner.data / "app.new").is_symlink())
        elif artifact:
            displaced = (runner.home / "displaced").lstat()
            current = artifact(runner).lstat()
            self.assertNotEqual(displaced.st_ino, current.st_ino)
            self.assertEqual(displaced.st_mode, current.st_mode)

    def test_upgrade_ownership(self):
        for label, at, mutate, artifact in self.handoff_faults("replacement"):
            with self.subTest(label=label, at=at), self.mixed_upgrade(label, at=at, mutate=mutate) as case, \
                 patch.object(self.runtime.fixtures, "health"):
                runner, actions, _, fired, _ = case
                try:
                    with self.assertRaises(RuntimeError):
                        self.runtime.fixtures.upgrade(runner, self.runtime)
                finally:
                    self.assert_handoff_fault(runner, actions, fired, at, [FIRST_INSTALL], artifact)

    def test_upgrade_transition(self):
        first, second = REVISIONS
        cases = (
            ("successful transition", None, None),
            ("old installed bytes", (second, "shell agents.py"), lambda _: AGENTS[0]),
            ("same pid", (second, "shell pid"), lambda _: 42),
            ("live old pid", (second, "shell old pid"), lambda value: value[::-1]),
            ("another listener", (second, "shell listeners"), lambda value: (b"".join(value), value[1])),
            ("rotated key", (second, "shell settings"), lambda data: (data / "key").write_bytes(b"D" * 22)),
            ("changed port", (second, "shell settings"),
             lambda data: (data / "settings.json").write_text('{"wifi": false, "port": 7358}')),
            ("changed settings", (second, "shell settings"),
             lambda data: (data / "settings.json").write_text('{"port": 7357, "wifi": false}')),
        )
        fixtures = self.runtime.fixtures
        for label, at, mutate in cases:
            with self.subTest(label=label, at=at), self.mixed_upgrade(label, at=at, mutate=mutate) as case, \
                 patch.object(fixtures, "health"):
                runner, actions, requested, _, _ = case
                if at:
                    with self.assertRaises((RuntimeError, TimeoutError)):
                        fixtures.upgrade(runner, self.runtime)
                    expected = [FIRST_INSTALL, ()]
                else:
                    clean_paths = runner.archive, runner.script
                    views = []
                    real_archives = fixtures.archives

                    def capture(*args):
                        views.extend(real_archives(*args))
                        return tuple(views)

                    with patch.object(fixtures, "archives", side_effect=capture):
                        fixtures.upgrade(runner, self.runtime)
                    self.assertIsNot(views[0], views[1])
                    for view in views:
                        self.assertIsNot(view, runner)
                        self.assertEqual(view.archive_inputs(), view.installer_pins)
                    self.assertEqual((runner.archive, runner.script), clean_paths)
                    expected = [FIRST_INSTALL, (), UNINSTALL]
                    probes = ["job", "ps", "PID lsof", "port lsof"]
                    shared = ["surviving parent", "clean inputs", ("release pins", first),
                              ("release pins", second), "staging"]
                    active = [("input pins", second), "active inputs"]
                    self.assertEqual(runner.mock_trace["replacement"],
                                     [*probes, ("identity", first), *shared, ("install pins", second), ("invoke", ())])
                    self.assertEqual(runner.mock_trace["uninstall"],
                                     [*active, *probes, ("identity", second), *active, *shared, ("invoke", UNINSTALL)])
                self.assertEqual(actions, expected)
                self.assertEqual(requested, list(REVISIONS))

    def test_nested_archive_read(self):
        runtime = self.runtime
        install_archive = runtime.Run.install_archive

        def nested_install(view, *args, **kwargs):
            view.inputs()
            return install_archive(view, *args, **kwargs)

        with patch.object(runtime.Run, "install_archive", nested_install), \
             self.mixed_upgrade("nested archive read") as case, \
             patch.object(runtime.fixtures, "health"), redirect_stdout(io.StringIO()):
            runner, _, _, _, _ = case
            runtime.fixtures.upgrade(runner, runtime)
            second = REVISIONS[1]
            self.assertEqual(runner.mock_trace["replacement"][-4:],
                             [("input pins", second), "active inputs",
                              ("install pins", second), ("invoke", ())])

    @contextmanager
    def publication(self, runner, inject, *, allow_pause=False):
        r = self.runtime.r
        states, details, denials = [], [], []
        frame = {"now": 100, "home": [], "rooms": [{"agents": [
            {"id": case.sid, "name": case.name, "family": case.family} for case in runner.cases
        ]}]}

        def fetch(port, key, path, deadline, *, status=200):
            self.assertEqual(port, 7357)
            r.remaining(deadline, 2)
            event = ("fetch", path, status)
            if status == 404:
                self.assertEqual(key, "A" + "C" * 21)
                self.assertLessEqual(deadline - time.monotonic(), 10)
                denials.append(path)
                r.require(inject(event, runner))
                return "text/plain", b""
            self.assertEqual(key, "C" * 22)
            self.assertLessEqual(deadline - time.monotonic(), 25)
            if path == "state.json":
                states.append(path)
                value = frame
            else:
                case, = [case for case in runner.cases if path == f"agent/{case.sid}.json"]
                details.append(case.sid)
                value = {"message": case.reply, "id": case.sid, "family": case.family}
            return "application/json", json.dumps(inject(event, value)).encode()

        def pause(deadline):
            nonlocal allow_pause
            if not allow_pause:
                raise TimeoutError
            allow_pause = False

        with patch.object(r, "fetch", side_effect=fetch), patch.object(r, "pause", side_effect=pause):
            yield states, details, denials

    def test_upgrade_health(self):
        first, second = REVISIONS
        initial = (first, "fetch", "state.json", 200)
        detail = (first, "fetch", "agent/claude-desk.json", 200)
        empty = lambda _: {"now": None, "home": [], "rooms": []}
        delay = lambda clock: clock.__setitem__(0, 126)
        r = self.runtime.r
        failures = (
            ("bad first detail", detail, lambda value: {**value, "message": "stale"}, True),
            ("crossed reply", detail, lambda value: {**value, "foreign": r.CASES["codex"].reply}, False),
            ("earlier reply", (first, "fetch", "agent/tide.json", 200),
             lambda value: {**value, "foreign": r.CODEX_EARLIER_REPLY}, False),
            ("missing desk", initial, lambda value: {**value, "rooms": []}, True),
            ("no listing", (first, "shell listing"), lambda _: None, False),
            ("pending", initial, lambda value: {**value, "claudePending": True}, False),
            ("error", initial, lambda value: {**value, "error": "failed"}, False),
            ("state leak", initial, lambda value: {**value, "message": r.CODEX_EARLIER_REPLY}, False),
            ("timeout", initial, empty, False),
            ("unpublished desk", initial, lambda value: {**value, "now": None}, False),
            ("wrong key", (first, "fetch", "", 404), lambda _: False, False),
        )
        replacement_failures = (
            ("old listing only", (second, "shell listing"), lambda _: 42, False),
            ("slow replacement identity", (second, "identity delay"), delay, False),
        )
        first_failures = {case[0] for case in failures}
        second_failures = {case[0] for case in replacement_failures}
        for label, at, mutate, allow_pause in (
            ("first publication", None, None, False), ("unpublished", initial, empty, True),
            ("slow old retirement", (second, "retirement delay"), delay, False),
            *failures, *replacement_failures,
        ):
            with self.subTest(label=label, at=at), self.mixed_upgrade(label, at=at, mutate=mutate) as case:
                runner, actions, _, _, inject = case
                with self.publication(runner, inject, allow_pause=allow_pause) as (states, details, denials):
                    if label in first_failures:
                        with self.assertRaises((RuntimeError, ValueError, TimeoutError)):
                            self.runtime.fixtures.upgrade(runner, self.runtime)
                        self.assertEqual(actions, [FIRST_INSTALL])
                        self.assertEqual(states, ["state.json"])
                    elif label in second_failures:
                        with self.assertRaises((RuntimeError, TimeoutError)):
                            self.runtime.fixtures.upgrade(runner, self.runtime)
                        self.assertEqual(actions, [FIRST_INSTALL, ()])
                        observed = 2 if label == "old listing only" else 1
                        self.assertEqual(states, ["state.json"] * observed)
                        self.assertEqual(details, ["claude-desk", "tide"] * observed)
                        self.assertEqual(denials, DENIALS)
                    else:
                        self.runtime.fixtures.upgrade(runner, self.runtime)
                        self.assertEqual(details, ["claude-desk", "tide"] * 2)
                        self.assertEqual(denials, DENIALS * 2)
                        self.assertEqual(actions, [FIRST_INSTALL, (), UNINSTALL])
                        self.assertEqual(len(states), 3 if label == "unpublished" else 2)

    def test_upgrade_cleanup(self):
        def changed_owner(run):
            run.plist.write_bytes(b"foreign launch definition")
            return run

        def timeout(command):
            args, seconds = command
            raise subprocess.TimeoutExpired(args, seconds, output=b"private installer text")

        early = (
            ("failed clean cleanup", ("clean", "cleanup"), reject, []),
            ("interrupted install", (REVISIONS[0], "shell entry"), interrupt, [FIRST_INSTALL]),
            ("timed out install", (REVISIONS[0], "shell entry"), timeout, [FIRST_INSTALL]),
            ("changed owner", (REVISIONS[1], "fetch", "", 404), changed_owner, [FIRST_INSTALL, ()]),
        )
        late = (
            ("lingering job", ("uninstall", "return"), lambda value: restore(value, 0)),
            ("lingering replacement", ("uninstall", "return"), lambda value: restore(value, 1)),
            ("old pid returns", ("uninstall", "return"), lambda value: restore(value, 2)),
            ("open socket", ("cleanup", "connect"), lambda _: 0),
            ("lost input", ("uninstall", "return"), lambda value: (value[0].home / ".codex/session_index.jsonl").unlink()),
        )
        success = [FIRST_INSTALL, (), UNINSTALL]
        for label, at, mutate, expected, artifact, refusal in (
            ("retired", None, None, success, None, False),
            *((label, at, mutate, expected, None, False) for label, at, mutate, expected in early),
            *((label, at, mutate, success, None, False) for label, at, mutate in late),
            *((label, at, mutate, [FIRST_INSTALL, ()], artifact, True)
              for label, at, mutate, artifact in self.handoff_faults("uninstall")),
        ):
            with self.subTest(label=label, at=at), self.mixed_upgrade(label, at=at, mutate=mutate) as case:
                runner, actions, _, fired, inject = case
                with self.publication(runner, inject), redirect_stdout(io.StringIO()) as output:
                    exit_code = self.native_cleanup(runner, actions, inject)
                if refusal:
                    self.assert_handoff_fault(runner, actions, fired, at, expected, artifact)
                self.assertEqual(actions, expected)
                self.assertEqual(actions.count(UNINSTALL), expected.count(UNINSTALL))
                lines = output.getvalue().splitlines()
                self.assertNotIn("private installer text", output.getvalue())
                self.assertNotIn("C" * 22, output.getvalue())
                self.assertNotIn("http://", output.getvalue())
                if at is None:
                    self.assertEqual(exit_code, 0)
                    cleanup_end = next(i for i, line in enumerate(lines) if line.startswith("pass upgrade cleanup "))
                    upgrade_end = next(i for i, line in enumerate(lines)
                                       if line.split()[:2] == ["pass", "upgrade"] and len(line.split()) == 3)
                    observed = [line for line in lines if line.startswith("upgrade revision ")]
                    self.assertEqual(observed, [f"upgrade revision {sha} installed agents.py sha256 {digest(body)}"
                                                for sha, body in zip(REVISIONS, AGENTS)])
                    first_end = next(i for i, line in enumerate(lines) if line.startswith("pass upgrade first "))
                    replacement_end = next(i for i, line in enumerate(lines) if line.startswith("pass upgrade replacement "))
                    self.assertLess(lines.index(observed[0]), first_end)
                    self.assertLess(first_end, lines.index(observed[1]))
                    self.assertLess(lines.index(observed[1]), replacement_end)
                    self.assertLess(replacement_end, cleanup_end)
                    self.assertLess(cleanup_end, upgrade_end)
                    self.assertLess(upgrade_end, lines.index("pass cleanup"))
                    self.assertIn("pass native", lines)
                else:
                    self.assertEqual(exit_code, 1)
                    if refusal:
                        self.assertIn("fail upgrade cleanup", lines)
                    self.assertIn("fail native", lines)
                    self.assertNotIn("pass native", lines)
                    self.assertNotIn("pass cleanup", lines)
                    self.assertFalse(any(line.split()[:2] == ["pass", "upgrade"] and len(line.split()) == 3
                                         for line in lines))

    def test_reopen_rejects_preflight(self):
        runtime = self.runtime
        with patch.dict(os.environ, {"USER": "host", "PATH": "/usr/bin:/bin"}, clear=True):
            runner, answers = self.published_mixed(self.root)
            ready = (runtime.PYTHON, "-IB", "-c", runtime.READINESS, str(runner.app), "7357")
            answers[ready] = 0, b"", b""
            spy = Mock()
            with patch.object(runtime, "invoke", return_value=subprocess.CompletedProcess((), 0, b"", b"")) as cli:
                with self.assertRaises(RuntimeError):
                    runner.call(preflight=spy)
                spy.assert_not_called()
                cli.assert_not_called()

    def native_cleanup(self, runner, actions, inject):
        runtime = self.runtime
        order = []
        real_call, cleanup = runtime.Run.call, runtime.Run.cleanup

        def cli(view, *args, **kwargs):
            if view is runner:
                self.assertEqual(args, UNINSTALL)
                self.assertEqual(actions, [])
                order.append("clean uninstall")
                return b""
            return real_call(view, *args, **kwargs)

        def cleaned(view):
            if view is runner:
                self.assertEqual(order, ["clean uninstall"])
                self.assertEqual(actions, [])
                order.append("clean cleanup")
                inject(("clean", "cleanup"), None)
            else:
                cleanup(view)

        with patch.dict(os.environ, {"INSTALL_MODE": "both"}), \
             patch.object(runtime.Run, "install"), patch.object(runtime.Run, "observe"), \
             patch.object(runtime.Run, "reopen"), patch.object(runtime.Run, "call", cli), \
             patch.object(runtime.Run, "cleanup", cleaned), \
             patch.object(runtime, "preflight", return_value=runner.home), \
             patch.object(runtime, "event", return_value=runner.sha), \
             patch.object(runtime, "Run", return_value=runner):
            exit_code = runtime.native()
        self.assertEqual(order, ["clean uninstall", "clean cleanup"])
        return exit_code


FIRST_INSTALL = ("--local", "--port", "7357")
UNINSTALL = ("uninstall",)
DENIALS = ["", "scan", "state.json", "agent/claude-desk.json", "agent/tide.json"]


def changed_inode(pin):
    return pin[0], pin[1] + 1, *pin[2:]


def replace_stdout(before, after):
    def mutate(result):
        if before not in result.stdout:
            raise AssertionError(f"probe missing {before!r}")
        return subprocess.CompletedProcess(result.args, result.returncode, result.stdout.replace(before, after), result.stderr)
    return mutate


def replace_path(run, path):
    displaced = run.home / "displaced"
    path.rename(displaced)
    if displaced.is_dir():
        path.mkdir(mode=stat.S_IMODE(displaced.stat().st_mode))
    else:
        shutil.copy2(displaced, path, follow_symlinks=False)


def plant_staging(run):
    (run.data / "app.new").symlink_to(run.home / "missing")


def restore(value, index):
    _, answers, rows = value
    args, answer = rows[index]
    answers[args] = answer


def reject(_):
    raise RuntimeError


def interrupt(_):
    raise KeyboardInterrupt("private installer text")


def upgrade_tests(checks):
    for name in ("runtime", "setUp", "installed", "codex_installed", "check_parents", "move_into_home", "start_mixed"):
        setattr(UpgradeChecks, name, getattr(checks, name))
    return unittest.defaultTestLoader.loadTestsFromTestCase(UpgradeChecks)
