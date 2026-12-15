"""Prove archive installs on a disposable hosted Mac."""
import errno
import hashlib
import importlib.util
import json
import os
import plistlib
import pwd
import re
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import unicodedata
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("macos_install_helpers", Path(__file__).with_name("check_linux_install.py"))
r = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = r
spec.loader.exec_module(r)
spec = importlib.util.spec_from_file_location("macos_fixtures", Path(__file__).with_name("check_macos_fixtures.py"))
fixtures = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = fixtures
spec.loader.exec_module(fixtures)

REPO = "andretmarques/pixel-agent-pals"
SYSTEM = {"PATH": r.SYSTEM_PATH}
require = r.require


def sha_value(value):
    require(isinstance(value, str) and re.fullmatch(r"[a-f0-9]{40}", value))
    return value


def event():
    env = os.environ
    try:
        with r.stage("event payload"):
            payload = json.loads(Path(env["GITHUB_EVENT_PATH"]).read_bytes())
            sha = sha_value(env["EXPECTED_SHA"])
            require(sha == env["GITHUB_SHA"])
            repo, ref = env["GITHUB_REPOSITORY"], env["GITHUB_REF"]
            actor, initiator = env["GITHUB_ACTOR"], env["GITHUB_TRIGGERING_ACTOR"]
            run_id, attempt = env["GITHUB_RUN_ID"], env["GITHUB_RUN_ATTEMPT"]
            require(repo == payload["repository"]["full_name"] == REPO)
            require(actor.strip() and actor == payload["sender"]["login"] and initiator.strip())
            require(all(re.fullmatch(r"[1-9][0-9]*", value) for value in (run_id, attempt)))
            kind = env["GITHUB_EVENT_NAME"]
            evidence = dict(event=kind, repository=repo, ref=ref, sha=sha,
                            actor=actor, triggering_actor=initiator, run_id=int(run_id), attempt=int(attempt))
            if kind == "pull_request":
                pr, number = payload["pull_request"], payload["number"]
                base, head = pr["base"], pr["head"]
                require(type(number) is int and number > 0 and type(pr["number"]) is int and pr["number"] == number)
                require(ref == f"refs/pull/{number}/merge")
                require(base["repo"]["full_name"] == REPO and base["ref"] == env["GITHUB_BASE_REF"] == "main")
                require(head["repo"]["full_name"] and head["repo"]["full_name"] == env["EXPECTED_HEAD_REPO"])
                require(head["ref"] and head["ref"] == env["GITHUB_HEAD_REF"])
                base_sha, head_sha = sha_value(base["sha"]), sha_value(head["sha"])
                evidence.update(number=number, base=base_sha, head=head_sha, head_repository=head["repo"]["full_name"])
            else:
                require(kind == "push" and ref == payload["ref"] == "refs/heads/main")
                require(payload["deleted"] is False and payload["after"] == sha)
        with r.stage("event git head"):
            require(sha == env["GITHUB_SHA"] == git("rev-parse", "HEAD").decode().strip())
        with r.stage("event git status"):
            require(not git("status", "--porcelain", "--untracked-files=all"))
        if kind == "pull_request":
            with r.stage("event git parents"):
                merge, first_parent, second_parent = git("rev-list", "--parents", "-n", "1", "HEAD").decode().split()
                require(merge == sha and second_parent == head_sha)
                sha_value(first_parent)
                require(git("rev-parse", "--is-shallow-repository").strip() == b"false")
                main_tip = sha_value(git("show-ref", "--verify", "--hash", "refs/remotes/origin/main").decode().strip())
                git("merge-base", "--is-ancestor", base_sha, first_parent)
                git("merge-base", "--is-ancestor", first_parent, main_tip)
                evidence.update(first_parent=first_parent, main_tip=main_tip)
    except (KeyError, TypeError, ValueError):
        raise RuntimeError from None
    print("event " + json.dumps(evidence), flush=True)
    return sha


LABEL = "pixel-agent-pals"
PYTHON = "/usr/bin/python3"
TOOLS = {name: "/usr/bin/" + name for name in ("python3", "curl", "tar", "xcode-select", "uname", "sed")}
TOOLS.update({name: "/bin/" + name for name in ("sh", "launchctl", "mkdir", "rm", "mv", "chmod", "ln", "cat")})
CLAUDE_FALLBACKS = (Path("/opt/homebrew/bin/claude"), Path("/usr/local/bin/claude"))
READINESS = ("import sys; sys.path.insert(0, sys.argv[1]); import pals; "
             "sys.exit(0 if pals.studio_answers(int(sys.argv[2])) else 1)")
VERSION = "import sys; print('%d.%d' % sys.version_info[:2])"


def probe(*args, env, cwd, timeout=6):
    return invoke(*args, env=env, cwd=cwd, timeout=timeout)


def child_env(home):
    user = os.environ["USER"]
    return dict(SYSTEM, HOME=str(home), USER=user, LOGNAME=user)


def info(path):
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def owned(meta, kind):
    require(meta is not None and meta.st_uid == os.getuid() and kind(meta.st_mode))


def absent(home, path):
    parent = home
    parts = path.relative_to(home).parts
    require(parts)
    for name in parts[:-1]:
        parent /= name
        meta = info(parent)
        if meta is None:
            return
        owned(meta, stat.S_ISDIR)
    require(info(path) is None)


def clean_env(env, home):
    require(env.get("HOME", str(home)) == str(home))
    require(not any(name.startswith(("PIXEL_AGENT_PALS_", "PYTHON")) or name in {
        "CLAUDE_CONFIG_DIR", "CODEX_HOME", "__PYVENV_LAUNCHER__", "CURL_HOME"
    } for name in env))


def tools(path):
    for name, expected in TOOLS.items():
        require(shutil.which(name, path=path) == expected)


def providers(home, path, stub=None):
    if stub is not None:
        owned(info(stub.parent), stat.S_ISDIR)
        owned(info(stub), stat.S_ISREG)
        require(set(stub.parent.iterdir()) == {stub} and stat.S_IMODE(stub.lstat().st_mode) == 0o700 and stub.read_bytes() == STUB
                and shutil.which("claude", path=path) == str(stub))
    for entry in path.split(os.pathsep):
        require(Path(entry).is_absolute())
        for name in ("claude", "codex", LABEL):
            candidate = Path(entry) / name
            if candidate != stub:
                try:
                    require(info(candidate) is None)
                except NotADirectoryError:
                    require(not Path(entry).is_dir())
    for candidate in (home / ".local/bin/claude", home / ".claude/local/claude"):
        absent(home, candidate)
    for candidate in CLAUDE_FALLBACKS:
        require(info(candidate) is None)


DOMAIN_ENVIRONMENTS = ("environment", "inherited environment", "default environment")
NON_LF_SEPARATOR = r"\r\v\f\x1c-\x1e\x85\u2028\u2029"


def launch_record(output: str, target: str):
    rows = output.removesuffix("\n").split("\n")
    require(len(rows) >= 2 and rows[0] == f"{target} = {{" and rows[-1] == "}")
    fields, blocks = {}, []
    for index in range(1, len(rows) - 1):
        line = rows[index]
        if not line.strip(" \t"):
            continue
        body = line.lstrip("\t")
        indent = len(line) - len(body)
        if body == "}":
            require(blocks and indent == blocks[-1][0])
            _, name, start = blocks.pop()
            if not blocks:
                fields.setdefault(name, []).append(("block", "".join(row + "\n" for row in rows[start:index])))
            continue
        if blocks:
            require(indent > blocks[-1][0])
            # Keep environment rows intact so their own validator can report the failure.
            if blocks[0][1] == "environment" and " => " in body:
                continue
        else:
            require(indent == 1)
        require(not re.search(f"[{NON_LF_SEPARATOR}]", body) and body.strip(" \t") != "}")
        name, delimiter, value = body.partition(" = ")
        if not blocks:
            require(delimiter and name and name == name.strip() and "=" not in name)
        if delimiter and value == "{" and "=" not in name:
            blocks.append((indent, name, index + 1))
        elif not blocks:
            fields.setdefault(name, []).append(("scalar", value))
    require(not blocks)
    return fields


def environment_block(body):
    fields = {}
    rows = body.split("\n")
    require(rows.pop() == "")
    for line in rows:
        match = re.fullmatch(rf"\t\t([^\s=]+) => ([^{NON_LF_SEPARATOR}]*)", line)
        require(match and match[1] not in fields)
        fields[match[1]] = match[2]
    return fields


def launch(home, target, deadline=None):
    return probe("/bin/launchctl", "print", target, env=child_env(home), cwd=home,
                 timeout=r.remaining(deadline, 6))


def domain_status(home, deadline=None):
    domain = f"gui/{os.getuid()}"
    result = launch(home, domain, deadline)
    require(result.returncode == 0 and not result.stderr)
    fields = launch_record(result.stdout.decode(), domain)
    check_environments(fields, home, DOMAIN_ENVIRONMENTS)
    return domain


def label_absent(home, domain, deadline=None):
    result = launch(home, f"{domain}/{LABEL}", deadline)
    if result.returncode == 0:
        return False
    missing = f'Could not find service "{LABEL}" in domain for user gui: {os.getuid()}'.encode()
    require(result.returncode == 113 and not result.stdout
            and result.stderr.removesuffix(b"\n") in (missing, b"Bad request.\n" + missing))
    return True

def destinations(home, *, prepared=False):
    data, cli, _, _ = r.service_paths(home)
    paths = (data, cli, home / f"Library/LaunchAgents/{LABEL}.plist",
             home / ".claude.json", home / ".curlrc", home / ".config/curlrc")
    for path in paths if prepared else (*paths, home / ".claude", home / ".codex"):
        absent(home, path)


def preflight():
    with r.stage("runner identity"):
        env = os.environ
        require(sys.platform == "darwin" and env.get("GITHUB_ACTIONS") == "true"
                and env.get("RUNNER_OS") == "macOS" and env.get("HOST_ENVIRONMENT") == "github-hosted")
        uid = os.getuid()
        require(uid > 0 and uid == os.geteuid())
        account = pwd.getpwuid(uid)
        require(account.pw_uid == uid and pwd.getpwnam(account.pw_name) == account)
        home = Path(account.pw_dir)
        require(str(home) == account.pw_dir == env.get("HOME") and home.is_absolute() and home.resolve() == home)
        require(not any(ord(char) < 32 or ord(char) == 127 for char in str(home)))
        owned(info(home), stat.S_ISDIR)
        require(account.pw_name == env.get("USER") == env.get("LOGNAME", account.pw_name))
        system = child_env(home)
        identity = probe("/usr/bin/id", "-un", env=system, cwd=home)
        require(identity.returncode == 0 and identity.stdout.decode() == account.pw_name + "\n")
    with r.stage("gui domain"):
        domain = domain_status(home)
    with r.stage("label vacancy"):
        require(label_absent(home, domain))
    with r.stage("pristine environment"):
        clean_env(env, home)
        destinations(home)
        tools(system["PATH"])
        providers(home, env["PATH"])
        developer = probe("/usr/bin/xcode-select", "-p", env=system, cwd=home)
        require(developer.returncode == 0 and developer.stdout.startswith(b"/"))
        version = probe(PYTHON, "-IS", "-c", VERSION, env=system, cwd=home)
        minor = version.stdout.decode().strip()
        require(version.returncode == 0 and re.fullmatch(r"3\.\d+", minor) and int(minor.split(".")[1]) >= 9)
        for path in (f"Library/Python/{minor}/lib/python/site-packages", f".local/lib/python{minor}/site-packages"):
            absent(home, home / path)
    return home


STUB = b"""#!/bin/sh
cd "${CLAUDE_CONFIG_DIR:-$HOME/.claude}" || exit 1
if [ "$#" != 2 ] || [ "$1" != agents ] || [ "$2" != --json ]; then
    printf "refused\\n" >> "${0%/*}/../listing-bad"
    exit 64
fi
if [ -n "$CLAUDE_CONFIG_DIR" ]; then
    /bin/cat listing.json || exit 1
else
    /usr/bin/python3 -ISB -c '
import os, stat, sys
flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
try:
    try:
        fd = os.open("@FINAL_LISTING@", flags)
    except FileNotFoundError:
        fd = os.open("listing.json", flags)
    with os.fdopen(fd, "rb") as listing:
        if not stat.S_ISREG(os.fstat(listing.fileno()).st_mode):
            sys.exit(1)
        sys.stdout.buffer.write(listing.read())
except OSError:
    sys.exit(1)
' || exit 1
fi
printf "called %s\\n" "$PPID" >> "${0%/*}/../listing-called"
""".replace(b"@FINAL_LISTING@", fixtures.FINAL_LISTING.encode())


def pin(path, kind):
    meta = info(path)
    owned(meta, kind)
    if kind == stat.S_ISDIR:
        value = None
    elif kind == stat.S_ISLNK:
        value = os.readlink(path)
    else:
        require(meta.st_nlink == 1)
        value = path.read_bytes()
    return fixtures.fingerprint(meta, value)


def tree(root):
    entries = {".": pin(root, stat.S_ISDIR)}
    for path in root.iterdir():
        meta = path.lstat()
        if stat.S_ISDIR(meta.st_mode):
            for name, value in tree(path).items():
                entries[str(Path(path.name) / name)] = value
        else:
            entries[path.name] = pin(path, stat.S_ISREG)
    return entries


def archive_payload(path):
    entries, physical = {}, set()
    with tarfile.open(path, "r:gz") as archive:
        for member in archive:
            require(member.name == r.PREFIX[:-1] or member.name.startswith(r.PREFIX))
            name = "." if member.name == r.PREFIX[:-1] else member.name[len(r.PREFIX):]
            physical_name = unicodedata.normalize("NFD", name).casefold()
            require(physical_name not in physical and (member.name == r.PREFIX[:-1] or all(
                part and part not in (".", "..") and not any(ord(char) < 32 or ord(char) == 127 for char in part)
                for part in name.split("/"))))
            require(member.isdir() or (name != "." and member.isreg()))
            physical.add(physical_name)
            entries[name] = (member.mode & 0o111, None if member.isdir() else archive.extractfile(member).read())
    return entries


def discovery(output, expected):
    require([line for line in output.splitlines() if
             line.startswith((b"It shows your ", b"Neither Claude Code nor Codex"))] == expected)


active_command = None


class GroupObservationError(RuntimeError):
    pass


def group_absent(pid, deadline):
    try:
        own_group = os.getpgrp()
        while True:
            snapshot = subprocess.run(
                ("/bin/ps", "-A", "-o", "pgid="), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, env=SYSTEM, cwd="/", timeout=r.remaining(deadline, 5))
            require(snapshot.returncode == 0 and not snapshot.stderr)
            groups = set()
            for row in snapshot.stdout.removesuffix(b"\n").split(b"\n"):
                value = row.strip(b" \t")
                require(value.isdigit())
                groups.add(int(value))
            require(own_group in groups)
            if pid not in groups:
                r.remaining(deadline, 5)
                return
            r.pause(deadline)
    except Exception as failure:
        raise GroupObservationError from failure


def stop_command(child):
    deadline = time.monotonic() + 5
    try:
        # Even an exited leader reserves its group ID until it is reaped.
        os.killpg(child.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except OSError:
        child.kill()
        raise
    finally:
        require(child.wait(timeout=r.remaining(deadline, 5)) == child.returncode
                and child.returncode is not None)
    group_absent(child.pid, deadline)


def command_output(child, command, args, timeout, deadline):
    expired = None
    while True:
        left = deadline - time.monotonic()
        if command.failure or left <= 0:
            failure = command.failure or subprocess.TimeoutExpired(
                args, timeout, output=expired.output if expired else None, stderr=expired.stderr if expired else None)
            stop_command(child)
            raise failure
        try:
            return child.communicate(timeout=min(0.25, left))
        except subprocess.TimeoutExpired as failure:
            require(child.returncode is None)
            expired = failure


def invoke(*args, env, cwd, timeout):
    global active_command
    require(active_command is None)
    command = SimpleNamespace(failure=None)
    active_command = command
    try:
        # No other waiter may consume this child's status.
        require(signal.getsignal(signal.SIGCHLD) == signal.SIG_DFL)
        deadline = time.monotonic() + timeout
        if command.failure:
            raise command.failure
        child = subprocess.Popen(args, env=env, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, start_new_session=True)
        try:
            require(child.pid > 1 and child.returncode is None)
            stdout, stderr = command_output(child, command, args, timeout, deadline)
            require(child.returncode is not None)
        finally:
            try:
                child.stdout.close()
            finally:
                child.stderr.close()
        # A helper may outlive the pipes and the completed leader. Retire our
        # read-only observation before handing cancellation back to the caller.
        group_absent(child.pid, time.monotonic() + 5)
    finally:
        active_command = None
    if command.failure:
        raise command.failure
    return subprocess.CompletedProcess(args, child.returncode, stdout, stderr)


def launch_field(fields, name):
    entries = fields.get(name, ())
    require(len(entries) == 1 and entries[0][0] == "scalar")
    return entries[0][1]


def job_block(fields, name):
    entries = fields.get(name, ())
    require(len(entries) == 1 and entries[0][0] == "block")
    return entries[0][1]


def check_environments(fields, home, names):
    for name in names:
        if name in fields:
            clean_env(environment_block(job_block(fields, name)), home)


class Run:
    fixture_tree = staticmethod(tree)

    def __init__(self, home, sha, *cases):
        self.cases = cases or (r.CASES["claude"],)
        self.home, self.sha = home, sha
        self.data, self.cli, _, _ = r.service_paths(home)
        self.plist = home / f"Library/LaunchAgents/{LABEL}.plist"
        self.app, self.launcher = self.data / "app", self.data / "run"
        self.domain = f"gui/{os.getuid()}"
        self.home_pin = pin(home, stat.S_ISDIR)
        self.root = Path(tempfile.mkdtemp(prefix=".pals-install-", dir=home))
        self.scratch = pin(self.root, stat.S_ISDIR)
        require(stat.S_IMODE(self.scratch[3]) == 0o700)
        self.archive = self.root / "archive.tar.gz"
        self.script = self.root / "install.sh"
        self.stub = self.root / r.CLAUDE_FIXTURE_BIN / "claude"

    @property
    def mixed(self):
        return len(self.cases) == 2

    @property
    def claude_root(self):
        return (self.home if self.mixed else self.root) / ".claude"

    def before_install(self, *, prepared=False):
        domain = domain_status(self.home)
        if self.mixed:
            require(label_absent(self.home, domain))
            clean_env(os.environ, self.home)
            require(os.environ["PATH"] == self.original_path)
            tools(SYSTEM["PATH"])
            providers(self.home, self.original_path)
            for path in (self.home / "garden", self.home / "harbor", self.root / ".claude", self.root / ".codex"):
                absent(self.home, path)
            require(pin(self.root, stat.S_ISDIR) == self.scratch and self.archive_inputs() == self.installer_pins)
            if prepared:
                self.empty_claude()
                self.empty_codex()
                require(self.claude_stub() == self.stub_pins and self.listings() == 0)
        destinations(self.home, prepared=prepared)
        if not self.mixed:
            require(label_absent(self.home, domain))

    def environment(self, phase):
        require(pin(self.root, stat.S_ISDIR) == self.scratch)
        env = child_env(self.home)
        claude = r.CASES["claude"] in self.cases
        stub = self.stub if phase == "install" and claude else None
        if phase == "install":
            env["PIXEL_AGENT_PALS_SOURCE"] = self.archive.as_uri()
            if stub:
                env["PATH"] = f"{stub.parent}:{env['PATH']}"
        else:
            for provider in ("claude", "codex"):
                absent(self.home, self.root / f"{phase}-{provider}")
        if claude and not self.mixed:
            env.update(CLAUDE_CONFIG_DIR=str(self.root / (".claude" if stub else f"{phase}-claude")),
                       CODEX_HOME=str(self.root / (".codex" if stub else f"{phase}-codex")))
            if stub:
                absent(self.home, self.root / ".codex")
        if not claude:
            self.input_absences()
        tools(env["PATH"])
        providers(self.home, env["PATH"], stub)
        return env

    def empty_claude(self):
        require(tree(self.claude_root) == (self.claude_empty if self.mixed else self.empty))

    def empty_codex(self):
        require(tree(self.home / ".codex") == self.empty)

    def claude_stub(self):
        return tree(self.stub.parent), pin(self.root / "listing-refusal", stat.S_ISREG)

    def prepare_claude(self):
        source = self.claude_root
        (source / "projects").mkdir(parents=True)
        (source / "listing.json").write_bytes(b"[]")
        self.empty = tree(source)

    def install(self):
        claude = r.CASES["claude"] in self.cases
        with r.stage("archive"):
            self.archive.write_bytes(git("archive", "--format=tar.gz", f"--prefix={r.PREFIX}", self.sha))
            self.digest = hashlib.sha256(self.archive.read_bytes()).hexdigest()
            archive_payload(self.archive)
            installer = r.archive_member(self.archive, "install.sh")
            self.script.write_bytes(installer)
            self.installer_pins = self.archive_inputs()
            print("archive sha256 " + self.digest, flush=True)
        if claude:
            with r.stage("claude fixture"):
                if self.mixed:
                    self.original_path = os.environ["PATH"]
                    self.port = r.free_port()
                    self.before_install()
                    fixtures.prepare_defaults(self, pin)
                else:
                    self.prepare_claude()
                self.stub.parent.mkdir()
                self.stub.write_bytes(STUB)
                self.stub.chmod(0o700)
                stub = tree(self.stub.parent)
                env = self.environment("install")
                test = probe(str(self.stub), "unexpected", env=env, cwd=self.root)
                refused = self.root / "listing-bad"
                require(pin(self.root, stat.S_ISDIR) == self.scratch)
                refusal = pin(refused, stat.S_ISREG)
                require(test.returncode == 64 and not test.stdout and refusal[4] == b"refused\n")
                refused.rename(self.root / "listing-refusal")
                self.stub_pins = stub, refusal
        with r.stage("install"):
            if not self.mixed:
                self.port = r.free_port()
                require(self.archive_inputs() == self.installer_pins)
                if claude:
                    self.empty_claude()
                    require(self.listings() == 0)
                self.before_install()
            env = self.environment("install")
            if self.mixed:
                self.before_install(prepared=True)
            elif not claude:
                clean_env(os.environ, self.home)
                providers(self.home, os.environ["PATH"])
                absent(self.home, self.home / "harbor")
                require(self.archive_inputs() == self.installer_pins)
                fixtures.prepare_defaults(self, pin)
            self.install_archive(env, "--local", "--port", str(self.port))
        with r.stage("bootstrap"):
            self.original = self.identity()

    def install_archive(self, env, *args, expected_key=None):
        require(self.archive_inputs() == self.installer_pins)
        result = invoke("/bin/sh", str(self.script), *args, env=env, cwd=self.root, timeout=90)
        health_deadline = time.monotonic() + 25
        if result.returncode and any(line.startswith(b"The studio didn't start.") for line in result.stderr.splitlines()):
            with r.stage("bootstrap"):
                require(False)
        require(result.returncode == 0)
        banner = b"It shows your Claude Code agents and Codex sessions." if self.mixed else self.cases[0].banner
        discovery(result.stdout, [banner])
        pin(self.data / "settings.json", stat.S_ISREG)
        key = pin(self.data / "key", stat.S_ISREG)
        require(stat.S_IMODE(key[3]) == 0o600 and re.fullmatch(rb"[A-Za-z0-9_-]{22}", key[4]))
        port, saved_key = r.saved_link(result.stdout)
        require(port == self.port and (expected_key is None or saved_key == expected_key))
        self.key = saved_key
        return health_deadline

    def identity(self):
        command = [str(self.launcher), "serve"]
        env = self.environment("install")
        explicit = {name: env[name] for name in ("PATH", "CLAUDE_CONFIG_DIR", "CODEX_HOME") if name in env}
        with r.stage("identity job"):
            target = f"{self.domain}/{LABEL}"
            loaded = launch(self.home, target)
            require(loaded.returncode == 0 and not loaded.stderr)
            fields = launch_record(loaded.stdout.decode(), target)
            require(launch_field(fields, "path") == str(self.plist) and launch_field(fields, "state") == "running")
            if "program" in fields:
                require(launch_field(fields, "program") == str(self.launcher))
            require(job_block(fields, "arguments") == "".join("\t\t" + arg + "\n" for arg in command))
        with r.stage("identity environment"):
            check_environments(fields, self.home, DOMAIN_ENVIRONMENTS[1:])
            live_env = environment_block(job_block(fields, "environment"))
            rate = live_env.pop("OSLogRateLimit", None)
            require(rate is None or re.fullmatch(r"[1-9][0-9]{0,2}", rate))
            require(live_env.pop("XPC_SERVICE_NAME", LABEL) == LABEL and live_env == explicit)
        with r.stage("identity process"):
            pid = launch_field(fields, "pid")
            require(re.fullmatch(r"[1-9][0-9]*", pid))
            process = self.process(pid)
            require(process.returncode == 0 and not process.stderr)
            line = process.stdout.decode().strip()
            match = re.fullmatch(r"([A-Z][a-z]{2} [A-Z][a-z]{2} +\d{1,2} \d\d:\d\d:\d\d \d{4}) +(\d+) +(.+)", line)
            tail = f" {self.app / 'pals.py'} serve"
            require(match and int(match[2]) == os.getuid() and match[3].endswith(tail))
            binary = Path(match[3][:-len(tail)])
            require(binary.is_absolute() and re.fullmatch(r"[Pp]ython(?:3(?:\.\d+)?)?", binary.name))
        with r.stage("identity listener"):
            for flags in (("-a", "-p", pid, "-iTCP"), (f"-iTCP:{self.port}",)):
                result = probe("/usr/sbin/lsof", "-nP", *flags, "-sTCP:LISTEN", "-Fn", env=child_env(self.home), cwd=self.root)
                lines = result.stdout.splitlines()
                if len(lines) == 3 and re.fullmatch(rb"f[0-9]+", lines[1]):
                    lines.pop(1)
                require(result.returncode == 0 and not result.stderr
                        and lines == [f"p{pid}".encode(), f"n127.0.0.1:{self.port}".encode()])
        # Pin each resource and its path after the last live probe to catch changes during it.
        parents = {self.home, self.root, self.data, self.data.parent, self.cli.parent, self.plist.parent}
        parents.update(path.parent for path in tuple(parents) if path != self.home)
        fixed = {path: pin(path, stat.S_ISDIR) for path in sorted(parents)}
        fixed.update({path: pin(path, stat.S_ISREG) for path in (
            self.archive, self.launcher, self.plist, self.data / "settings.json", self.data / "key")})
        require(hashlib.sha256(fixed[self.archive][4]).hexdigest() == self.digest)
        require(stat.S_IMODE(fixed[self.data / "key"][3]) == 0o600)
        require(fixed[self.data / "key"][4] == self.key.encode())
        settings = json.loads(fixed[self.data / "settings.json"][4])
        require(settings == {"port": self.port, "wifi": False} and settings["wifi"] is False
                and type(settings["port"]) is int)

        quote = lambda value: "'" + value.replace("'", "'\\\\''") + "'"
        wrapper = f'#!/bin/sh\nexec {quote(PYTHON)} {quote(str(self.app / "pals.py"))} "$@"\n'
        require(fixed[self.launcher][4] == wrapper.encode() and fixed[self.launcher][3] & stat.S_IXUSR)
        fixed[self.cli] = pin(self.cli, stat.S_ISLNK)
        require(fixed[self.cli][4] == str(self.launcher))
        payload, app = archive_payload(self.archive), tree(self.app)
        for name, (mode, body) in payload.items():
            value = app[name]
            require(value[4] == body and (body is None or value[3] & 0o111 == mode))
        for name in app.keys() - payload.keys():
            if name == ".":
                continue
            if name == "__pycache__":
                require(app[name][4] is None)
                continue
            cache = re.fullmatch(r"__pycache__/(.+)\.cpython-\d+\.pyc", name)
            require(cache and cache[1] + ".py" in payload and app[name][4] is not None)
        require(not ({path.name for path in self.data.iterdir()} -
                     {"app", "run", "key", "settings.json", "history.jsonl", "log.txt"}))
        for path in (self.data / "log.txt", self.data / "history.jsonl"):
            meta = info(path)
            if meta is not None:
                owned(meta, stat.S_ISREG)
                require(meta.st_nlink == 1)

        log = str(self.data / "log.txt")
        definition = plistlib.loads(fixed[self.plist][4])
        require(definition == dict(
            Label=LABEL, ProgramArguments=command, EnvironmentVariables=explicit, RunAtLoad=True,
            KeepAlive={"SuccessfulExit": False}, StandardOutPath=log, StandardErrorPath=log)
                and definition["RunAtLoad"] is True and definition["KeepAlive"]["SuccessfulExit"] is False)
        return fixed, app, pid, line

    def process(self, pid, deadline=None):
        return probe("/bin/ps", "-ww", "-p", pid, "-o", "lstart=", "-o", "uid=", "-o", "command=",
                     env=child_env(self.home), cwd=self.root, timeout=r.remaining(deadline, 6))

    def listings(self, pid=None, *, since=0):
        absent(self.home, self.root / "listing-bad")
        marker = self.root / "listing-called"
        body = b"" if info(marker) is None else pin(marker, stat.S_ISREG)[4]
        require(re.fullmatch(rb"(called [1-9][0-9]*\n)*", body))
        rows = body.splitlines()[since:]
        return len(rows) if pid is None else rows.count(f"called {pid}".encode())

    def archive_inputs(self):
        return tuple(pin(path, stat.S_ISREG) for path in (self.archive, self.script))

    def input_absences(self):
        paths = [self.home / ".claude.json", self.root / ".codex"]
        if not self.mixed:
            paths.append(self.home / ".claude")
            paths.extend((self.root / ".claude", self.stub.parent) if r.CASES["claude"] not in self.cases
                         else (self.home / ".codex",))
        else:
            paths.append(self.root / ".claude")
        for path in paths:
            absent(self.home, path)

    def inputs(self, cases=None):
        require(pin(self.root, stat.S_ISDIR) == self.scratch)
        self.input_absences()
        claude = r.CASES["claude"]
        require(self.archive_inputs() == self.installer_pins)
        inputs = {}
        for case in self.cases if cases is None else cases:
            if case is claude:
                self.listings()
                source = tree(self.claude_root)
                stub = self.claude_stub()
                if self.mixed:
                    require(stub == self.stub_pins and all(source.get(name) == value for name, value in self.claude_empty.items()))
                inputs[case] = source, tree(self.claude_root.parent / "garden"), stub
            else:
                source, harbor = tree(self.home / ".codex"), tree(self.home / "harbor")
                require(source["."] == self.empty["."] and harbor.keys() == {"."})
                inputs[case] = source, harbor
        return inputs

    def sample(self, deadline, previous, *, populated=False):
        frame = r.state(self.port, self.key, deadline, self.cases[0])
        now = frame["now"]
        require(previous is None or (now is not None and now >= previous))
        replies = tuple(case.reply for case in self.cases)
        if r.CASES["codex"] in self.cases:
            replies += (r.CODEX_EARLIER_REPLY,)
        state = json.dumps(frame)
        require(not frame["home"] and frame.get("claudePending", False) is False
                and all(reply not in state for reply in replies))
        if populated:
            require(now is not None and r.desk_matches(frame, *self.cases))
        history = self.data / "history.jsonl"
        if info(history) is not None:
            body = pin(history, stat.S_ISREG)[4]
            require(all(reply.encode() not in body for reply in replies))
        return frame

    def denials(self, deadline):
        wrong = ("B" if self.key[0] == "A" else "A") + self.key[1:]
        for path in ("", "scan", "state.json", *(f"agent/{case.sid}.json" for case in self.cases)):
            r.fetch(self.port, wrong, path, deadline, status=404)

    def replies(self, deadline, cases):
        for case in cases:
            detail = r.read_detail(self.port, self.key, deadline, case)
            if self.mixed:
                body = json.dumps(detail)
                require(r.CODEX_EARLIER_REPLY not in body
                        and all(other.reply not in body for other in self.cases if other is not case))

    def observe(self):
        claude = r.CASES["claude"] in self.cases
        with r.stage("assets"):
            deadline = time.monotonic() + 12
            for path in ("", "scan"):
                media, body = r.fetch(self.port, self.key, path, deadline)
                require(media == "text/html" and body)
            for path in ("studio.css", "studio.js", "art.js", "panel-action.js"):
                media = "text/css" if path.endswith(".css") else "text/javascript"
                require(r.fetch(self.port, self.key, path, deadline) ==
                        (media, r.archive_member(self.archive, "web/" + path)))
        with r.stage("empty"):
            deadline = time.monotonic() + 25
            while True:
                frame = self.sample(deadline, None)
                require(not frame["rooms"])
                if frame["now"] is not None:
                    break
                r.pause(deadline)
            now = frame["now"]
            if claude:
                self.calls = self.listings()
                require(self.calls > 0)
                self.empty_claude()
                absent(self.home, self.root / ".codex")
            for case in self.cases:
                r.fetch(self.port, self.key, f"agent/{case.sid}.json", deadline, status=404)
        self.sources = {}
        with r.stage("desk"):
            for i, case in enumerate(self.cases):
                prior, current = self.cases[:i], self.cases[:i + 1]
                if self.mixed or not claude:
                    require(self.identity() == self.original and self.archive_inputs() == self.installer_pins)
                    require(self.inputs(prior) == self.sources)
                    if self.mixed:
                        require(self.claude_stub() == self.stub_pins)
                    self.empty_codex()
                if case is r.CASES["codex"]:
                    absent(self.home, self.home / "harbor")
                    files = fixtures.publish_codex(self, pin)
                elif self.mixed:
                    absent(self.home, self.home / "garden")
                    files = fixtures.publish_claude(self, pin)
                else:
                    files = {path.relative_to(self.claude_root): body for path, body in r.seed_claude(self.root).items()}
                expected = {str(parent): None for path in files for parent in path.parents}
                expected.update({str(path): body for path, body in files.items()})
                fingerprints = self.inputs(current)
                source, project = fingerprints[case][:2]
                require(all(fingerprints[item] == self.sources[item] for item in prior)
                        and {name: value[4] for name, value in source.items()} == expected and project.keys() == {"."})
                self.sources[case] = fingerprints[case]
                deadline = time.monotonic() + 25
                while True:
                    frame = self.sample(deadline, now)
                    observed, now = now, frame["now"]
                    if r.desk_matches(frame, *current):
                        require(now > observed)
                        break
                    require(r.desk_matches(frame, *prior) if prior else not frame["rooms"])
                    r.pause(deadline)
                if self.mixed and not prior:
                    self.replies(deadline, current)
                    self.empty_codex()
                    calls = self.listings()
                    require(calls > self.calls and self.inputs(current) == self.sources)
                    self.calls = calls
        with r.stage("reply"):
            self.replies(deadline, self.cases)
            require(not claude or self.listings() > self.calls)
            require(self.inputs() == self.sources)
        with r.stage("denials"):
            self.denials(time.monotonic() + 10)
        return now

    def call(self, *args, preflight=None):
        require(args in ((), ("uninstall",)))
        phase = "uninstall" if args else "reopen"
        env = self.environment(phase)
        require(self.inputs() == self.sources)
        require(self.identity() == self.original)
        if not args:
            ready = probe(PYTHON, "-IB", "-c", READINESS, str(self.app), str(self.port), env=env, cwd=self.root)
            require(ready.returncode == 0 and not ready.stdout and not ready.stderr)
            require(self.identity() == self.original)
        if r.CASES["codex"] in self.cases:
            require(self.inputs() == self.sources)
        if preflight is not None:
            preflight()
        result = invoke(str(self.cli), *args, env=env, cwd=self.root, timeout=15)
        require(result.returncode == 0)
        self.environment(phase)
        if r.CASES["codex"] in self.cases:
            require(self.inputs() == self.sources)
        return result.stdout

    def reopen(self, previous):
        with r.stage("reopen"):
            claude = r.CASES["claude"] in self.cases
            listing_count = self.listings() if claude else 0
            output = self.call()
            discovery(output, [])
            require(r.saved_link(output) == (self.port, self.key) and self.identity() == self.original)
            deadline = time.monotonic() + 25
            first = None
            while True:
                frame = self.sample(deadline, previous, populated=True)
                previous = frame["now"]
                self.replies(deadline, self.cases)
                if first is None:
                    first = previous
                elif previous > first:
                    break
                r.pause(deadline)
            if r.CASES["codex"] in self.cases:
                require(self.identity() == self.original)
            require(not claude or self.listings() > listing_count)
            require(self.inputs() == self.sources)

    def cleanup(self):
        for path in (self.plist, self.cli, self.data):
            absent(self.home, path)
        require(self.inputs() == self.sources)
        deadline = time.monotonic() + 15
        while True:
            domain = domain_status(self.home, deadline)
            removed = label_absent(self.home, domain, deadline)
            process = self.process(self.original[2], deadline)
            gone = process.returncode == 1 and not process.stdout and not process.stderr
            require(gone or (process.returncode == 0 and not process.stderr and
                             process.stdout.decode().strip() == self.original[3]))
            closed = r.connect_result(self.port, deadline)
            require(closed in (0, errno.ECONNREFUSED))
            if removed and gone and closed == errno.ECONNREFUSED:
                break
            r.pause(deadline)
        for path in (self.plist, self.cli, self.data):
            absent(self.home, path)
        self.environment("uninstall")
        require(self.inputs() == self.sources)


def interrupt(sig, frame):
    if active_command is None:
        if sig == signal.SIGALRM:
            r.request_timeout(sig, frame)
        raise KeyboardInterrupt
    active_command.failure = active_command.failure or (TimeoutError if sig == signal.SIGALRM else KeyboardInterrupt)


def native():
    cleaning = False
    try:
        with r.stage("preflight"):
            home = preflight()
        with r.stage("event"):
            sha = event()
        with r.stage("mode"):
            mode = os.environ.get("INSTALL_MODE")
            require(mode in ("claude", "codex", "both"))
            print(f"mode {mode}", flush=True)
        with r.stage("setup"):
            if mode == "codex":
                absent(home, home / "harbor")
            cases = ("claude", "codex") if mode == "both" else (mode,)
            run = Run(home, sha, *(r.CASES[name] for name in cases))
        run.install()
        run.reopen(run.observe())
        cleaning = True
        started = time.monotonic()
        with r.stage("uninstall"):
            run.call("uninstall")
        run.cleanup()
        print(f"cleanup duration {time.monotonic() - started:.3f}s", flush=True)
        if mode == "both":
            fixtures.upgrade(run, sys.modules[__name__])
    except (Exception, KeyboardInterrupt):
        print("fail native", flush=True)
        print("fail cleanup" if cleaning else "skipped cleanup", flush=True)
        return 1
    print("pass cleanup", flush=True)
    print("pass native", flush=True)
    return 0


def git(*args):
    try:
        result = probe("/usr/bin/git", *args, cwd=ROOT, env=SYSTEM, timeout=15)
    except GroupObservationError:
        print("fail process group observation", flush=True)
        raise
    require(result.returncode == 0)
    return result.stdout


def native_main():
    with ExitStack() as handlers:
        for sig in (*r.SIGNALS, signal.SIGALRM):
            handlers.callback(signal.signal, sig, signal.getsignal(sig))
            signal.signal(sig, interrupt)
        return native()


if __name__ == "__main__":
    if not sys.argv[1:]:
        sys.exit(native_main())
    if sys.argv[1:] != ["--self-test"]:
        sys.exit(2)
    for name in ("macos_install_selftest", "macos_codex_selftest"):
        tests_spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(f"check_{name}.py"))
        module = importlib.util.module_from_spec(tests_spec)
        sys.modules[name] = module
        tests_spec.loader.exec_module(module)
    tests = sys.modules["macos_install_selftest"]
    sys.modules["macos_codex_selftest"].run(sys.modules[__name__], tests.Checks)
    tests.run(sys.modules[__name__])
