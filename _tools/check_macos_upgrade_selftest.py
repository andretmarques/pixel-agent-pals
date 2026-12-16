"""Mocked checks for the mixed macOS upgrade."""
import errno
import hashlib
import io
import json
import os
import shutil
import subprocess
import tarfile
import time
import unittest
from contextlib import contextmanager, redirect_stdout
from unittest.mock import patch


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

    @contextmanager
    def mixed_upgrade(self, scenario):
        runtime, r = self.runtime, self.runtime.r
        home = self.root / scenario.replace(" ", "-")
        home.mkdir()
        with patch.dict(os.environ, {"USER": "host", "PATH": "/usr/bin:/bin"}, clear=True):
            runner, answers = self.start_mixed(home)
            runner.original_path = os.environ["PATH"]
            with patch.object(runtime.fixtures, "rename_exclusive",
                              side_effect=lambda src, dst, name: os.rename(name, name, src_dir_fd=src, dst_dir_fd=dst)):
                runtime.fixtures.publish_claude(runner, runtime.pin)
                runner.sources = runner.inputs(runner.cases[:1])
                runtime.fixtures.publish_codex(runner, runtime.pin)
            runner.sources = runner.inputs()
            job, ps, listener, port = list(answers)
            live = answers.copy()
            vacant = (113, b"", f'Could not find service "pixel-agent-pals" in domain for user gui: {os.getuid()}'.encode())
            domain = ("/bin/launchctl", "print", runner.domain)
            answers[domain] = (0, f"{runner.domain} = {{\n}}\n".encode(), b"")
            gone = (1, b"", b"")
            plist, wrapper = runner.plist.read_bytes(), runner.launcher.read_bytes()
            actions, requested = [], []
            clock = [100]
            git, _ = self.archive_git(runner, "full", requested)
            ps_new = (*ps[:3], "43", *ps[4:])
            lsof_new = (*listener[:4], "43", *listener[5:])

            def retire():
                runner.plist.unlink()
                runner.cli.unlink()
                shutil.rmtree(runner.data)
                answers.update({job: vacant, ps: gone, ps_new: gone})
                answers.pop(port, None)

            def command(*args, env, cwd, timeout):
                self.assertEqual(cwd, runner.root)
                if args == (str(runner.cli), "uninstall"):
                    self.assertEqual(timeout, 15)
                    actions.append(("uninstall",))
                    retire()
                    if scenario == "lingering job":
                        answers[job] = live[job]
                    elif scenario == "lingering replacement":
                        answers[ps_new] = live[ps]
                    elif scenario == "old pid returns":
                        answers[ps] = live[ps]
                    elif scenario == "lost input":
                        (home / ".codex/session_index.jsonl").unlink()
                    return subprocess.CompletedProcess(args, 0, b"", b"")
                self.assertEqual((args[0], timeout), ("/bin/sh", 90))
                number = len(actions) + 1
                self.assertIn(number, (1, 2))
                self.assertEqual(args[1], str(runner.root / f"upgrade-{number}.sh"))
                archive = runner.root / f"upgrade-{number}.tar.gz"
                self.assertEqual(set(env), {"PATH", "HOME", "USER", "LOGNAME", "PIXEL_AGENT_PALS_SOURCE"})
                self.assertEqual(env["PIXEL_AGENT_PALS_SOURCE"], archive.as_uri())
                self.assertEqual(env["PATH"], f"{runner.stub.parent}:/usr/bin:/bin")
                actions.append(args[2:])
                if scenario == "interrupted install":
                    raise KeyboardInterrupt("private installer text")
                if scenario == "timed out install":
                    raise subprocess.TimeoutExpired(args, timeout, output=b"private installer text")
                if scenario != "no listing":
                    with (runner.root / "listing-called").open("ab") as marker:
                        pid = 42 if number == 1 or scenario == "old listing only" else 43
                        marker.write(f"called {pid}\n".encode())
                if number == 1:
                    runner.data.mkdir()
                    runner.launcher.write_bytes(wrapper)
                    runner.launcher.chmod(0o755)
                    runner.cli.symlink_to(runner.launcher)
                    (runner.data / "key").write_bytes(b"C" * 22)
                    (runner.data / "key").chmod(0o600)
                    (runner.data / "settings.json").write_text('{"wifi": false, "port": 7357}')
                    answers.update(live)
                else:
                    if scenario == "rotated key":
                        (runner.data / "key").write_bytes(b"D" * 22)
                    elif scenario == "changed port":
                        (runner.data / "settings.json").write_text('{"wifi": false, "port": 7358}')
                    elif scenario == "changed settings":
                        (runner.data / "settings.json").write_text('{"port": 7357, "wifi": false}')
                    if scenario != "same pid":
                        answers[job] = 0, live[job][1].replace(b"pid = 42", b"pid = 43"), b""
                        answers[ps_new] = live[ps]
                        for address in (lsof_new, port):
                            lines = live[port][1].replace(b"p42", b"p43")
                            if address == port and scenario == "another listener":
                                lines += live[port][1]
                            if scenario == "changed port":
                                address = tuple(flag.replace(":7357", ":7358") for flag in address)
                                lines = lines.replace(b":7357", b":7358")
                            answers[address] = 0, lines, b""
                        if scenario == "changed port":
                            answers[port] = gone
                        if scenario != "live old pid":
                            answers[ps] = gone
                    shutil.rmtree(runner.app)
                for name, (_, body) in runtime.archive_payload(archive).items():
                    if body is not None:
                        path = runner.app / name
                        path.parent.mkdir(parents=True, exist_ok=True)
                        stale = number == 2 and scenario == "old installed bytes" and name == "agents.py"
                        path.write_bytes(AGENTS[0] if stale else body)
                runner.plist.write_bytes(plist)
                current = json.loads((runner.data / "settings.json").read_bytes())["port"]
                key = (runner.data / "key").read_text()
                output = f"It shows your Claude Code agents and Codex sessions.\nThe studio: http://localhost:{current}/{key}/\n"
                return subprocess.CompletedProcess(args, 0, output.encode(), b"")

            environment = runtime.Run.environment
            changes = []
            uninstall_started = False

            def late_change(view, phase):
                nonlocal uninstall_started
                env = environment(view, phase)
                if phase == "uninstall" and view.sha == REVISIONS[1]:
                    uninstall_started = True
                if phase != "install" or view.sha != REVISIONS[1] or len(actions) != 1 or changes:
                    return env
                changes.append(scenario)
                if scenario == "changed job":
                    answers[job] = 0, live[job][1].replace(b"state = running", b"state = waiting"), b""
                elif scenario == "changed process":
                    answers[ps] = 0, live[ps][1].replace(b"08:09:10", b"08:09:11"), b""
                elif scenario == "changed listener":
                    answers[port] = 0, live[port][1].replace(b"127.0.0.1", b"*"), b""
                elif scenario == "foreign staging":
                    (runner.data / "app.new").symlink_to(home / "missing")
                paths = {
                    "changed archive": runner.root / "upgrade-1.tar.gz",
                    "changed script": view.script,
                    "changed clean archive": runner.archive,
                    "changed stub": runner.stub,
                    "changed project root": home / "garden",
                    "changed provider": home / ".codex/session_index.jsonl",
                }
                if scenario in paths:
                    path = paths[scenario]
                    path.rename(home / "displaced")
                    if (home / "displaced").is_dir():
                        path.mkdir()
                    else:
                        shutil.copy2(home / "displaced", path)
                return env

            real_probe = runtime.probe
            uninstall_paths = {
                "clean archive during uninstall probe": runner.archive,
                "CLI during uninstall probe": runner.cli,
                "settings during uninstall probe": runner.data / "settings.json",
            }
            replacement_paths = {
                "CLI during replacement probe": runner.cli,
                "settings during replacement probe": runner.data / "settings.json",
                "archive during replacement probe": runner.root / "upgrade-2.tar.gz",
                "earlier archive during replacement probe": runner.root / "upgrade-1.tar.gz",
                "provider during replacement probe": home / ".codex/session_index.jsonl",
            }

            def probe(*args, **kwargs):
                result = real_probe(*args, **kwargs)
                if len(actions) == 2 and (scenario, args) in (
                        ("slow replacement identity", port), ("slow old retirement", ps)):
                    clock[0] = 126
                if args == port and uninstall_started:
                    path = uninstall_paths.get(scenario)
                elif args == port and changes == [scenario] and len(actions) == 1:
                    if scenario == "staging during replacement probe":
                        (runner.data / "app.new").symlink_to(home / "missing")
                    path = replacement_paths.get(scenario)
                else:
                    path = None
                if path is not None:
                    path.rename(home / "displaced")
                    shutil.copy2(home / "displaced", path, follow_symlinks=False)
                return result

            retire()
            with patch.object(time, "monotonic", side_effect=lambda: clock[0]), \
                 patch.object(runtime, "probe", side_effect=probe), patch.object(runtime, "git", side_effect=git), \
                 patch.object(runtime, "invoke", side_effect=command) as invoked, \
                 patch.object(runtime.Run, "environment", late_change), \
                 patch.dict(runtime.fixtures.archive_checks["MANIFESTS"], MANIFESTS), \
                 patch.object(runtime.fixtures, "UPGRADE_REVISIONS", tuple(zip(REVISIONS, map(digest, AGENTS)))), \
                 patch.object(runtime.fixtures, "UPGRADE_INSTALLER", digest(INSTALLER)), \
                 patch.object(r, "free_port", return_value=7357), patch("pathlib.Path.home", return_value=home), \
                 patch.object(r, "pause", side_effect=TimeoutError), \
                 patch.object(r, "connect_result", return_value=0 if scenario == "open socket" else errno.ECONNREFUSED):
                yield runner, actions, requested
                self.assertEqual(len(invoked.call_args_list), len(actions))

    def test_upgrade_ownership(self):
        for scenario in ("changed job", "changed process", "changed listener", "changed archive", "changed script",
                         "changed clean archive", "changed project root", "changed stub", "changed provider", "foreign staging",
                         "CLI during replacement probe", "settings during replacement probe",
                         "archive during replacement probe", "earlier archive during replacement probe",
                         "provider during replacement probe", "staging during replacement probe"):
            with self.subTest(scenario=scenario), self.mixed_upgrade(scenario) as (runner, actions, _), \
                 patch.object(self.runtime.fixtures, "health"):
                with self.assertRaises(RuntimeError):
                    self.runtime.fixtures.upgrade(runner, self.runtime)
                self.assertEqual(actions, [("--local", "--port", "7357")])
                if scenario == "staging during replacement probe":
                    self.assertTrue((runner.data / "app.new").is_symlink())
                elif scenario.endswith("during replacement probe"):
                    self.assertTrue((runner.home / "displaced").is_file())

    def test_upgrade_transition(self):
        faults = ("old installed bytes", "same pid", "live old pid", "another listener",
                  "rotated key", "changed port", "changed settings")
        for scenario in ("successful transition", *faults):
            with self.subTest(scenario=scenario), self.mixed_upgrade(scenario) as (runner, actions, requested), \
                 patch.object(self.runtime.fixtures, "health"):
                if scenario in faults:
                    with self.assertRaises((RuntimeError, TimeoutError)):
                        self.runtime.fixtures.upgrade(runner, self.runtime)
                    expected = [("--local", "--port", "7357"), ()]
                else:
                    self.runtime.fixtures.upgrade(runner, self.runtime)
                    expected = [("--local", "--port", "7357"), (), ("uninstall",)]
                self.assertEqual(actions, expected)
                self.assertEqual(requested, list(REVISIONS))

    @contextmanager
    def publication(self, runner, scenario, actions):
        r = self.runtime.r
        states, details, denials = [], [], []
        frame = {"now": 100, "home": [], "rooms": [{"agents": [
            {"id": case.sid, "name": case.name, "family": case.family} for case in runner.cases
        ]}]}

        def fetch(port, key, path, deadline, *, status=200):
            self.assertEqual(port, 7357)
            r.remaining(deadline, 2)
            if status == 404:
                self.assertEqual(key, "A" + "C" * 21)
                self.assertLessEqual(deadline - time.monotonic(), 10)
                denials.append(path)
                r.require(scenario != "wrong key")
                if scenario == "changed owner" and len(actions) == 2:
                    runner.plist.write_bytes(b"foreign launch definition")
                return "text/plain", b""
            self.assertEqual(key, "C" * 22)
            self.assertLessEqual(deadline - time.monotonic(), 25)
            if path == "state.json":
                states.append(path)
                if scenario in ("timeout", "unpublished") and len(states) == 1:
                    value = {"now": None, "home": [], "rooms": []}
                elif len(states) == 1:
                    value = {
                        "missing desk": {**frame, "rooms": []},
                        "pending": {**frame, "claudePending": True},
                        "error": {**frame, "error": "failed"},
                        "state leak": {**frame, "message": r.CODEX_EARLIER_REPLY},
                        "unpublished desk": {**frame, "now": None},
                    }.get(scenario, frame)
                else:
                    value = frame
            else:
                case, = [case for case in runner.cases if path == f"agent/{case.sid}.json"]
                details.append(case.sid)
                value = {"message": case.reply, "id": case.sid, "family": case.family}
                if len(details) == 1 and scenario == "bad first detail":
                    value["message"] = "stale"
                elif len(details) == 1 and scenario == "crossed reply":
                    value["foreign"] = r.CASES["codex"].reply
                elif scenario == "earlier reply" and case is r.CASES["codex"]:
                    value["foreign"] = r.CODEX_EARLIER_REPLY
            return "application/json", json.dumps(value).encode()

        def pause(deadline):
            if scenario not in ("unpublished", "bad first detail", "missing desk") or len(states) != 1:
                raise TimeoutError

        with patch.object(r, "fetch", side_effect=fetch), patch.object(r, "pause", side_effect=pause):
            yield states, details, denials

    def test_upgrade_health(self):
        failures = ("bad first detail", "crossed reply", "earlier reply", "missing desk",
                    "no listing", "pending", "error", "state leak", "timeout", "unpublished desk", "wrong key")
        replacement_failures = ("old listing only", "slow replacement identity")
        paths = ["", "scan", "state.json", "agent/claude-desk.json", "agent/tide.json"]
        for scenario in ("first publication", "unpublished", "slow old retirement", *failures, *replacement_failures):
            with self.subTest(scenario=scenario), self.mixed_upgrade(scenario) as (runner, actions, _), \
                 self.publication(runner, scenario, actions) as (states, details, denials):
                if scenario in failures:
                    with self.assertRaises((RuntimeError, ValueError, TimeoutError)):
                        self.runtime.fixtures.upgrade(runner, self.runtime)
                    self.assertEqual(actions, [("--local", "--port", "7357")])
                    self.assertEqual(states, ["state.json"])
                elif scenario in replacement_failures:
                    with self.assertRaises((RuntimeError, TimeoutError)):
                        self.runtime.fixtures.upgrade(runner, self.runtime)
                    self.assertEqual(actions, [("--local", "--port", "7357"), ()])
                    observed = 2 if scenario == "old listing only" else 1
                    self.assertEqual(states, ["state.json"] * observed)
                    self.assertEqual(details, ["claude-desk", "tide"] * observed)
                    self.assertEqual(denials, paths)
                else:
                    self.runtime.fixtures.upgrade(runner, self.runtime)
                    self.assertEqual(details, ["claude-desk", "tide"] * 2)
                    self.assertEqual(denials, paths * 2)
                    self.assertEqual(actions[-1], ("uninstall",))
                    self.assertEqual(len(states), 3 if scenario == "unpublished" else 2)

    def test_upgrade_cleanup(self):
        runtime = self.runtime
        early = ("failed clean cleanup", "interrupted install", "timed out install", "changed owner",
                 "clean archive during uninstall probe", "CLI during uninstall probe", "settings during uninstall probe")
        late = ("lingering job", "lingering replacement", "old pid returns", "open socket", "lost input")
        for scenario in ("retired", *early, *late):
            with self.subTest(scenario=scenario), self.mixed_upgrade(scenario) as (runner, actions, _), \
                 self.publication(runner, scenario, actions), redirect_stdout(io.StringIO()) as output:
                order = []
                real_call = runtime.Run.call

                def cli(view, *args, **kwargs):
                    if view is runner:
                        self.assertEqual(args, ("uninstall",))
                        self.assertEqual(actions, [])
                        order.append("clean uninstall")
                        return b""
                    return real_call(view, *args, **kwargs)

                def cleaned(view):
                    if view is runner:
                        self.assertEqual(order, ["clean uninstall"])
                        self.assertEqual(actions, [])
                        order.append("clean cleanup")
                        if scenario == "failed clean cleanup":
                            raise RuntimeError
                    else:
                        cleanup(view)

                cleanup = runtime.Run.cleanup
                with patch.dict(os.environ, {"INSTALL_MODE": "both"}), \
                     patch.object(runtime.Run, "install"), patch.object(runtime.Run, "observe"), \
                     patch.object(runtime.Run, "reopen"), patch.object(runtime.Run, "call", cli), \
                     patch.object(runtime.Run, "cleanup", cleaned), \
                     patch.object(runtime, "preflight", return_value=runner.home), \
                     patch.object(runtime, "event", return_value=runner.sha), \
                     patch.object(runtime, "Run", return_value=runner):
                    exit_code = runtime.native()
                self.assertEqual(order, ["clean uninstall", "clean cleanup"])
                lines = output.getvalue().splitlines()
                self.assertNotIn("private installer text", output.getvalue())
                self.assertNotIn("C" * 22, output.getvalue())
                self.assertNotIn("http://", output.getvalue())
                if scenario == "retired":
                    self.assertEqual(exit_code, 0)
                    self.assertEqual(actions[-1], ("uninstall",))
                    cleanup_end = next(i for i, line in enumerate(lines) if line.startswith("pass upgrade cleanup "))
                    upgrade_end = next(i for i, line in enumerate(lines)
                                       if line.split()[:2] == ["pass", "upgrade"] and len(line.split()) == 3)
                    observed = [line for line in lines if line.startswith("upgrade revision ")]
                    self.assertEqual(observed, [f"upgrade revision {sha} installed agents.py sha256 {digest(body)}"
                                                for sha, body in zip(REVISIONS, AGENTS)])
                    self.assertLess(cleanup_end, upgrade_end)
                    self.assertLess(upgrade_end, lines.index("pass cleanup"))
                    self.assertIn("pass native", lines)
                else:
                    self.assertEqual(actions.count(("uninstall",)), int(scenario in late))
                    self.assertEqual(exit_code, 1)
                    if scenario == "failed clean cleanup":
                        self.assertEqual(actions, [])
                    elif scenario.endswith("during uninstall probe"):
                        self.assertEqual(actions, [("--local", "--port", "7357"), ()])
                        self.assertTrue((runner.home / "displaced").is_file())
                    self.assertIn("fail native", lines)
                    self.assertNotIn("pass native", lines)
                    self.assertNotIn("pass cleanup", lines)
                    self.assertFalse(any(line.split()[:2] == ["pass", "upgrade"] and len(line.split()) == 3
                                         for line in lines))


def upgrade_tests(checks):
    for name in ("runtime", "setUp", "installed", "codex_installed", "check_parents", "move_into_home", "start_mixed"):
        setattr(UpgradeChecks, name, getattr(checks, name))
    return unittest.defaultTestLoader.loadTestsFromTestCase(UpgradeChecks)
