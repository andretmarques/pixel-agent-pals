"""Prove a Claude-only archive install on a disposable hosted Mac."""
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
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("macos_install_helpers", Path(__file__).with_name("check_linux_install.py"))
r = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = r
spec.loader.exec_module(r)

REPO = "andretmarques/pixel-agent-pals"
SYSTEM = {"PATH": r.SYSTEM_PATH}
require = r.require


def sha_value(value):
    require(isinstance(value, str) and re.fullmatch(r"[a-f0-9]{40}", value))
    return value


def event():
    env = os.environ
    try:
        payload = json.loads(Path(env["GITHUB_EVENT_PATH"]).read_bytes())
        sha = sha_value(env["EXPECTED_SHA"])
        require(sha == env["GITHUB_SHA"] == git("rev-parse", "HEAD").decode().strip())
        require(not git("status", "--porcelain", "--untracked-files=all"))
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
            require(git("rev-list", "--parents", "-n", "1", "HEAD").decode().split() == [sha, base_sha, head_sha])
            evidence.update(number=number, base=base_sha, head=head_sha, head_repository=head["repo"]["full_name"])
        else:
            require(kind == "push" and ref == payload["ref"] == "refs/heads/main")
            require(payload["deleted"] is False and payload["after"] == sha)
    except (KeyError, TypeError, ValueError):
        raise RuntimeError from None
    print("event " + json.dumps(evidence), flush=True)
    return sha


LABEL = "pixel-agent-pals"
PYTHON = "/usr/bin/python3"
CASE = r.CASES["claude"]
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


def definition_blocks(output, name):
    return re.findall(r"^\t" + re.escape(name) + r" = \{\n(.*?)^\t\}$", output, re.M | re.S)


def environment_block(body):
    fields = {}
    for line in body.splitlines():
        match = re.fullmatch(r"\t\t([^\s=]+) => (.*)", line)
        require(match and match[1] not in fields)
        fields[match[1]] = match[2]
    return fields


def launch(home, target, deadline=None):
    return probe("/bin/launchctl", "print", target, env=child_env(home), cwd=home,
                 timeout=r.remaining(deadline, 6))


def domain_status(home, deadline=None):
    domain = f"gui/{os.getuid()}"
    result = launch(home, domain, deadline)
    output = result.stdout.decode()
    require(result.returncode == 0 and output.startswith(f"{domain} = {{\n") and output.rstrip().endswith("}"))
    for name in ("environment", "inherited environment", "default environment"):
        blocks = definition_blocks(output, name)
        require(len(blocks) == len(re.findall(r"^\t" + name + r" = ", output, re.M)) <= 1)
        for block in blocks:
            clean_env(environment_block(block), home)
    return domain


def label_absent(home, domain, deadline=None):
    result = launch(home, f"{domain}/{LABEL}", deadline)
    if result.returncode == 0:
        return False
    missing = f'Could not find service "{LABEL}" in domain for user gui: {os.getuid()}'.encode()
    require(result.returncode == 113 and not result.stdout
            and result.stderr.splitlines() in ([missing], [b"Bad request.", missing]))
    return True

def destinations(home):
    data, cli, _, _ = r.service_paths(home)
    for path in (data, cli, home / f"Library/LaunchAgents/{LABEL}.plist", home / ".claude",
                 home / ".claude.json", home / ".codex", home / ".curlrc", home / ".config/curlrc"):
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
cd "${CLAUDE_CONFIG_DIR:?}" || exit 1
if [ "$#" != 2 ] || [ "$1" != agents ] || [ "$2" != --json ]; then
    printf "refused\\n" >> ../listing-bad
    exit 64
fi
/bin/cat listing.json || exit 1
printf "called\\n" >> ../listing-called
"""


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
    return (meta.st_dev, meta.st_ino, meta.st_uid, meta.st_mode, value)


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


def invoke(*args, env, cwd, timeout):
    child = subprocess.Popen(args, env=env, cwd=cwd, stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    stdout, stderr = child.communicate(timeout=timeout)
    return subprocess.CompletedProcess(args, child.returncode, stdout, stderr)


def launch_field(output, name):
    values = re.findall(r"^\t" + name + r" = (.+)$", output, re.M)
    require(len(values) == 1)
    return values[0]


def job_block(output, name):
    blocks = definition_blocks(output, name)
    require(len(blocks) == len(re.findall(r"^\t" + name + r" = ", output, re.M)) == 1)
    return blocks[0]


class Run:
    def __init__(self, home, sha):
        self.home, self.sha = home, sha
        self.data, self.cli, _, _ = r.service_paths(home)
        self.plist = home / f"Library/LaunchAgents/{LABEL}.plist"
        self.app, self.launcher = self.data / "app", self.data / "run"
        self.domain = f"gui/{os.getuid()}"
        self.root = Path(tempfile.mkdtemp(prefix=".pals-install-", dir=home))
        self.scratch = pin(self.root, stat.S_ISDIR)
        require(stat.S_IMODE(self.scratch[3]) == 0o700)
        self.archive = self.root / "archive.tar.gz"
        self.script = self.root / "install.sh"
        self.stub = self.root / r.CLAUDE_FIXTURE_BIN / "claude"

    def before_install(self):
        domain = domain_status(self.home)
        destinations(self.home)
        require(label_absent(self.home, domain))

    def environment(self, phase):
        require(pin(self.root, stat.S_ISDIR) == self.scratch)
        env = child_env(self.home)
        stub = self.stub if phase == "install" else None
        if stub is not None:
            env.update(PATH=f"{stub.parent}:{env['PATH']}", CLAUDE_CONFIG_DIR=str(self.root / ".claude"),
                       CODEX_HOME=str(self.root / ".codex"), PIXEL_AGENT_PALS_SOURCE=self.archive.as_uri())
        else:
            env.update(CLAUDE_CONFIG_DIR=str(self.root / f"{phase}-claude"), CODEX_HOME=str(self.root / f"{phase}-codex"))
            absent(self.home, Path(env["CLAUDE_CONFIG_DIR"]))
        absent(self.home, Path(env["CODEX_HOME"]))
        tools(env["PATH"])
        providers(self.home, env["PATH"], stub)
        return env

    def install(self):
        with r.stage("archive"):
            self.archive.write_bytes(git("archive", "--format=tar.gz", f"--prefix={r.PREFIX}", self.sha))
            self.digest = hashlib.sha256(self.archive.read_bytes()).hexdigest()
            archive_payload(self.archive)
            installer = r.archive_member(self.archive, "install.sh")
            self.script.write_bytes(installer)
            print("archive sha256 " + self.digest, flush=True)
        with r.stage("claude fixture"):
            source = self.root / ".claude"
            (source / "projects").mkdir(parents=True)
            (source / "listing.json").write_bytes(b"[]")
            self.empty = tree(source)
            self.stub.parent.mkdir()
            self.stub.write_bytes(STUB)
            self.stub.chmod(0o700)
            env = self.environment("install")
            test = probe(str(self.stub), "unexpected", env=env, cwd=self.root)
            refused = self.root / "listing-bad"
            require(test.returncode == 64 and not test.stdout and refused.read_bytes() == b"refused\n")
            refused.rename(self.root / "listing-refusal")
        with r.stage("install"):
            self.port = r.free_port()
            require(hashlib.sha256(self.archive.read_bytes()).hexdigest() == self.digest and self.script.read_bytes() == installer)
            env = self.environment("install")
            require(tree(self.root / ".claude") == self.empty and self.listings() == 0)
            self.before_install()
            result = invoke("/bin/sh", str(self.script), "--local", "--port", str(self.port),
                            env=env, cwd=self.root, timeout=90)
            if result.returncode and any(line.startswith(b"The studio didn't start.") for line in result.stderr.splitlines()):
                with r.stage("bootstrap"):
                    require(False)
            require(result.returncode == 0)
            discovery(result.stdout, [CASE.banner])
            pin(self.data / "settings.json", stat.S_ISREG)
            key = pin(self.data / "key", stat.S_ISREG)
            require(stat.S_IMODE(key[3]) == 0o600 and re.fullmatch(rb"[A-Za-z0-9_-]{22}", key[4]))
            port, self.key = r.saved_link(result.stdout)
            require(port == self.port)
        with r.stage("bootstrap"):
            self.original = self.identity()

    def identity(self):
        # Pin the path to each resource as well as the resource itself.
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

        command = [str(self.launcher), "serve"]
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

        env = self.environment("install")
        explicit = {name: env[name] for name in ("PATH", "CLAUDE_CONFIG_DIR", "CODEX_HOME")}
        log = str(self.data / "log.txt")
        definition = plistlib.loads(fixed[self.plist][4])
        require(definition == dict(
            Label=LABEL, ProgramArguments=command, EnvironmentVariables=explicit, RunAtLoad=True,
            KeepAlive={"SuccessfulExit": False}, StandardOutPath=log, StandardErrorPath=log)
                and definition["RunAtLoad"] is True and definition["KeepAlive"]["SuccessfulExit"] is False)
        target = f"{self.domain}/{LABEL}"
        loaded = launch(self.home, target)
        output = loaded.stdout.decode()
        require(loaded.returncode == 0 and not loaded.stderr and output.startswith(f"{target} = {{\n")
                and output.rstrip().endswith("}"))
        require(launch_field(output, "path") == str(self.plist) and launch_field(output, "state") == "running")
        if re.search(r"^\tprogram =", output, re.M):
            require(launch_field(output, "program") == str(self.launcher))
        require(job_block(output, "arguments").splitlines() == ["\t\t" + arg for arg in command])
        live_env = environment_block(job_block(output, "environment"))
        require(live_env.pop("XPC_SERVICE_NAME", LABEL) == LABEL and live_env == explicit)
        pid = launch_field(output, "pid")
        require(re.fullmatch(r"[1-9][0-9]*", pid))
        process = self.process(pid)
        require(process.returncode == 0 and not process.stderr)
        line = process.stdout.decode().strip()
        match = re.fullmatch(r"([A-Z][a-z]{2} [A-Z][a-z]{2} +\d{1,2} \d\d:\d\d:\d\d \d{4}) +(\d+) +(.+)", line)
        tail = f" {self.app / 'pals.py'} serve"
        require(match and int(match[2]) == os.getuid() and match[3].endswith(tail))
        binary = Path(match[3][:-len(tail)])
        require(binary.is_absolute() and re.fullmatch(r"[Pp]ython(?:3(?:\.\d+)?)?", binary.name))
        for flags in (("-a", "-p", pid, "-iTCP"), (f"-iTCP:{self.port}",)):
            result = probe("/usr/sbin/lsof", "-nP", *flags, "-sTCP:LISTEN", "-Fn", env=child_env(self.home), cwd=self.root)
            lines = result.stdout.splitlines()
            if len(lines) == 3 and re.fullmatch(rb"f[0-9]+", lines[1]):
                lines.pop(1)
            require(result.returncode == 0 and not result.stderr
                    and lines == [f"p{pid}".encode(), f"n127.0.0.1:{self.port}".encode()])
        return fixed, app, pid, line

    def process(self, pid, deadline=None):
        return probe("/bin/ps", "-ww", "-p", pid, "-o", "lstart=", "-o", "uid=", "-o", "command=",
                     env=child_env(self.home), cwd=self.root, timeout=r.remaining(deadline, 6))

    def listings(self):
        absent(self.home, self.root / "listing-bad")
        marker = self.root / "listing-called"
        if info(marker) is None:
            return 0
        body = pin(marker, stat.S_ISREG)[4]
        require(re.fullmatch(rb"(called\\n)*", body))
        return len(body.splitlines())

    def inputs(self):
        require(pin(self.root, stat.S_ISDIR) == self.scratch)
        for path in (self.home / ".claude", self.home / ".claude.json", self.home / ".codex",
                     self.root / ".codex"):
            absent(self.home, path)
        self.listings()
        return (tree(self.root / ".claude"), tree(self.root / "garden"), tree(self.stub.parent),
                *(pin(path, stat.S_ISREG) for path in (self.root / "listing-refusal", self.archive, self.script)))

    def sample(self, deadline, previous, *, populated=False):
        frame = r.state(self.port, self.key, deadline, CASE)
        now = frame["now"]
        require(previous is None or (now is not None and now >= previous))
        require(not frame["home"] and CASE.reply not in json.dumps(frame))
        if populated:
            require(now is not None and r.desk_matches(frame, CASE))
        history = self.data / "history.jsonl"
        if info(history) is not None:
            require(CASE.reply.encode() not in pin(history, stat.S_ISREG)[4])
        return frame

    def denials(self, deadline):
        wrong = ("B" if self.key[0] == "A" else "A") + self.key[1:]
        for path in ("", "scan", "state.json", f"agent/{CASE.sid}.json"):
            r.fetch(self.port, wrong, path, deadline, status=404)

    def observe(self):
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
            empty = frame["now"]
            self.calls = self.listings()
            require(self.calls > 0 and tree(self.root / ".claude") == self.empty)
            absent(self.home, self.root / ".codex")
            r.fetch(self.port, self.key, f"agent/{CASE.sid}.json", deadline, status=404)
        with r.stage("desk"):
            seeds = r.seed_claude(self.root)
            self.sources = self.inputs()
            files = {str(path.relative_to(self.root / ".claude")): body for path, body in seeds.items()}
            expected = {".": None, "projects": None, "projects/invented": None, **files}
            require({name: value[4] for name, value in self.sources[0].items()} == expected)
            require(self.sources[1].keys() == {"."})
            deadline = time.monotonic() + 25
            now = empty
            while True:
                frame = self.sample(deadline, now)
                now = frame["now"]
                if frame["rooms"]:
                    require(now > empty and r.desk_matches(frame, CASE))
                    break
                r.pause(deadline)
        with r.stage("reply"):
            r.read_detail(self.port, self.key, deadline, CASE)
            require(self.listings() > self.calls and self.inputs() == self.sources)
        with r.stage("denials"):
            self.denials(time.monotonic() + 10)
        return now

    def call(self, *args):
        require(args in ((), ("uninstall",)))
        phase = "uninstall" if args else "reopen"
        env = self.environment(phase)
        require(self.inputs() == self.sources)
        require(self.identity() == self.original)
        if not args:
            ready = probe(PYTHON, "-IB", "-c", READINESS, str(self.app), str(self.port), env=env, cwd=self.root)
            require(ready.returncode == 0 and not ready.stdout and not ready.stderr)
            require(self.identity() == self.original)
        result = invoke(str(self.cli), *args, env=env, cwd=self.root, timeout=15)
        require(result.returncode == 0)
        self.environment(phase)
        return result.stdout

    def reopen(self, previous):
        with r.stage("reopen"):
            listing_count = self.listings()
            output = self.call()
            discovery(output, [])
            require(r.saved_link(output) == (self.port, self.key) and self.identity() == self.original)
            deadline = time.monotonic() + 25
            first = None
            while True:
                frame = self.sample(deadline, previous, populated=True)
                previous = frame["now"]
                r.read_detail(self.port, self.key, deadline, CASE)
                if first is None:
                    first = previous
                elif previous > first:
                    break
                r.pause(deadline)
            require(self.listings() > listing_count and self.inputs() == self.sources)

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


def interrupt(*_):
    raise KeyboardInterrupt


def native():
    cleaning = False
    try:
        with r.stage("preflight"):
            home = preflight()
        with r.stage("event"):
            sha = event()
        with r.stage("setup"):
            run = Run(home, sha)
        run.install()
        run.reopen(run.observe())
        cleaning = True
        started = time.monotonic()
        with r.stage("uninstall"):
            run.call("uninstall")
        run.cleanup()
    except (Exception, KeyboardInterrupt):
        print("fail native", flush=True)
        print("fail cleanup" if cleaning else "skipped cleanup", flush=True)
        return 1
    print(f"cleanup duration {time.monotonic() - started:.3f}s", flush=True)
    print("pass cleanup", flush=True)
    print("pass native", flush=True)
    return 0


class Checks(unittest.TestCase):
    def setUp(self):
        for target in ("subprocess.Popen", "socket.socket", "pathlib.Path.home",
                       "pwd.getpwuid", "pwd.getpwnam", "os.kill", "os.killpg"):
            guard = patch(target, side_effect=AssertionError("unexpected system access"))
            blocked = guard.start()
            self.addCleanup(guard.stop)
            self.addCleanup(blocked.assert_not_called)
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        read = info
        fallback = patch(__name__ + ".info", side_effect=lambda path: None if path in CLAUDE_FALLBACKS else read(path))
        fallback.start()
        self.addCleanup(fallback.stop)
        lookup = patch("shutil.which", side_effect=lambda name, *, path: TOOLS.get(name) or
                       (str(Path(path.split(":")[0]) / name) if name == "claude" and path.startswith(str(self.root)) else None))
        lookup.start()
        self.addCleanup(lookup.stop)


    def installed(self):
        runner = Run(self.root, "a" * 40)
        runner.port, runner.key = 7357, "A" * 22
        runner.app.mkdir(parents=True)
        runner.cli.parent.mkdir()
        runner.plist.parent.mkdir(parents=True)
        runner.stub.parent.mkdir()
        runner.stub.write_bytes(STUB)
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
        guard = patch(__name__ + ".probe", side_effect=command)
        guard.start()
        self.addCleanup(guard.stop)
        return runner, answers

    def test_identity(self):
        runner, answers = self.installed()
        with patch.dict(os.environ, {"USER": "host"}, clear=True):
            original = runner.identity()
            for path, replacement in ((runner.archive, b"wrong"), (runner.app / "pals.py", b"changed"),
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
            ps = list(answers)[1]
            code, payload, stderr = answers[ps]
            answers[ps] = code, payload.replace(b"08:09:10", b"08:09:11"), stderr
            self.assertNotEqual(runner.identity(), original)
        good = b"It shows your Claude Code agents.\n"
        discovery(good, [CASE.banner])
        for bad in (b"It shows your Codex sessions.\n", good + good, b""):
            with self.assertRaises(RuntimeError):
                discovery(bad, [CASE.banner])

    def test_frames(self):
        runner = Run(self.root, "a" * 40)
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
                require(status == 404 and path != allowed)
                return "text/plain", b"Not found"
            return "application/json", json.dumps(frame if path == "state.json" else panel).encode()

        frame, panel, allowed = good, detail, None
        with patch.object(r, "fetch", side_effect=fetch) as wire:
            self.assertEqual(runner.sample(deadline, 199.0, populated=True)["now"], 200.0)
            r.read_detail(runner.port, runner.key, deadline, CASE)
            runner.denials(deadline)
            self.assertEqual([call.args[2] for call in wire.call_args_list[-4:]], ["", "scan", "state.json", route])
            for frame in (dict(good, claudePending=True), dict(good, now=198), dict(good, now=None),
                          dict(good, rooms=[{"agents": [desk, desk]}]), dict(good, reply="Garden reply"),
                          dict(good, error="refresh stopped"), dict(good, home=[desk])):
                with self.assertRaises(RuntimeError):
                    runner.sample(deadline, 199.0, populated=True)
            panel = dict(detail, message="Garden draft")
            with self.assertRaises(ValueError):
                r.read_detail(runner.port, runner.key, deadline, CASE)
            allowed = route
            with self.assertRaises(RuntimeError):
                runner.denials(deadline)

    def sample_inputs(self, runner):
        source = runner.root / ".claude"
        (source / "projects").mkdir(parents=True)
        (source / "listing.json").write_bytes(b"[]")
        r.seed_claude(runner.root)
        (runner.root / "listing-refusal").write_bytes(b"refused\\n")
        runner.sources = runner.inputs()

    def test_calls(self):
        runner, answers = self.installed()
        self.sample_inputs(runner)
        ready = ("/usr/bin/python3", "-IB", "-c", READINESS, str(runner.app), "7357")
        answers[ready] = 0, b"", b""
        with patch.dict(os.environ, {"USER": "host"}, clear=True), patch(__name__ + ".invoke") as invoke_cli:
            runner.original = runner.identity()
            for args in ((), ("uninstall",)):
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
            invoke_cli.return_value = subprocess.CompletedProcess((), 0, b"saved link", b"")
            self.assertEqual(runner.call(), b"saved link")
            self.assertEqual(runner.call("uninstall"), b"saved link")
            for recorded, phase in zip(invoke_cli.call_args_list, ("reopen", "uninstall")):
                self.assertEqual(recorded.args[0], str(runner.cli))
                env = recorded.kwargs["env"]
                self.assertNotIn("PIXEL_AGENT_PALS_SOURCE", env)
                self.assertEqual(env["CLAUDE_CONFIG_DIR"], str(runner.root / f"{phase}-claude"))

    def test_cleanup(self):
        runner, answers = self.installed()
        self.sample_inputs(runner)
        from contextlib import redirect_stdout, redirect_stderr
        from io import StringIO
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
        for outcome in ("pass", "timeout", "interrupt", "partial", "uninstall", "pid", "socket", "path", "source"):
            with self.subTest(outcome=outcome):
                stdout, stderr = StringIO(), StringIO()
                if outcome == "path":
                    runner.cli.symlink_to(retired)
                extra = runner.root / ".claude" / "unknown"
                if outcome == "source":
                    extra.write_bytes(b"added")
                answers[ps] = (0, b"still running", b"") if outcome == "pid" else (1, b"", b"")
                early = {"timeout": subprocess.TimeoutExpired(secret, 1), "interrupt": KeyboardInterrupt(secret),
                         "partial": RuntimeError(secret)}.get(outcome)
                with patch(__name__ + ".preflight", return_value=self.root), patch(__name__ + ".event", return_value="a" * 40), \
                     patch(__name__ + ".Run", return_value=runner), patch.object(runner, "install", side_effect=early), \
                     patch.object(runner, "observe", return_value=200), patch.object(runner, "reopen"), \
                     patch.object(runner, "call", side_effect=RuntimeError(secret) if outcome == "uninstall" else None) as call, \
                     patch.object(r, "connect_result", return_value=0 if outcome == "socket" else errno.ECONNREFUSED), \
                     patch.object(r, "pause", side_effect=TimeoutError), patch.dict(os.environ, {"USER": "host"}, clear=True), \
                     redirect_stdout(stdout), redirect_stderr(stderr):
                    self.assertEqual(native(), 0 if outcome == "pass" else 1)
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

        def check(variables=env, changes=None, effective=uid, shadow=None, accept=False, late=False):
            def command(*args, **_):
                return subprocess.CompletedProcess(args, *({**responses, **(changes or {})})[args])

            def lookup(name, *, path):
                if name in ("claude", "codex", "pixel-agent-pals"):
                    return None
                return shadow if name == "tar" and shadow else "/bin/" + name if name in {
                    "sh", "launchctl", "mkdir", "rm", "mv", "chmod", "ln", "cat"} else "/usr/bin/" + name

            with patch.dict(os.environ, variables, clear=True), patch.object(sys, "platform", "darwin"), \
                 patch("os.getuid", return_value=uid), patch("os.geteuid", return_value=effective), \
                 patch("pwd.getpwuid", return_value=account), patch("pwd.getpwnam", return_value=account), \
                 patch(__name__ + ".probe", side_effect=command), patch("shutil.which", side_effect=lookup), \
                 patch.object(Run, "install") as install, patch("builtins.print"):
                if accept:
                    self.assertEqual(preflight(), home)
                elif late:
                    runner = Run(preflight(), "a" * 40)
                    sentinel = runner.cli
                    sentinel.parent.mkdir(parents=True, exist_ok=True)
                    sentinel.write_bytes(b"keep")
                    with self.assertRaises(RuntimeError):
                        runner.before_install()
                    self.assertEqual(sentinel.read_bytes(), b"keep")
                else:
                    with self.assertRaises(RuntimeError):
                        preflight()
                install.assert_not_called()

        check(accept=True)
        self.assertEqual(list(home.iterdir()), [])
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
        runner = Run(home, "a" * 40)
        runner.stub.parent.mkdir()
        runner.stub.write_bytes(b"not the fixture")
        runner.stub.chmod(0o700)
        with patch.dict(os.environ, env, clear=True), self.assertRaises(RuntimeError):
            runner.environment("install")

    def test_event(self):
        sha, base, head = "a" * 40, "b" * 40, "c" * 40
        path = self.root / "event.json"
        home_repo = {"full_name": REPO}
        event_payload = {"repository": home_repo, "sender": {"login": "actor"}}
        pr = dict(event_payload, number=256, pull_request={
            "number": 256, "base": {"repo": home_repo, "ref": "main", "sha": base},
            "head": {"repo": {"full_name": "contributor/fork"}, "ref": "proof", "sha": head},
        })
        push = dict(event_payload, ref="refs/heads/main", after=sha, deleted=False)
        env = dict(GITHUB_REPOSITORY=REPO, GITHUB_EVENT_PATH=str(path), GITHUB_SHA=sha, EXPECTED_SHA=sha,
                   GITHUB_ACTOR="actor", GITHUB_TRIGGERING_ACTOR="rerunner", GITHUB_RUN_ID="10", GITHUB_RUN_ATTEMPT="2")
        pr_env = dict(env, GITHUB_EVENT_NAME="pull_request", GITHUB_REF="refs/pull/256/merge",
                      GITHUB_BASE_REF="main", GITHUB_HEAD_REF="proof", EXPECTED_HEAD_REPO="contributor/fork")
        push_env = dict(env, GITHUB_EVENT_NAME="push", GITHUB_REF="refs/heads/main")
        parents = f"{sha} {base} {head}"

        def check(payload, variables, ancestry=parents, dirty=b"", accepted=False):
            path.write_text(json.dumps(payload))
            answers = {("rev-parse", "HEAD"): sha.encode(), ("status", "--porcelain", "--untracked-files=all"): dirty,
                       ("rev-list", "--parents", "-n", "1", "HEAD"): ancestry.encode()}
            with patch.dict(os.environ, variables, clear=True), patch(__name__ + ".git",
                    side_effect=lambda *args: answers[args]), patch("builtins.print") as output:
                if accepted:
                    self.assertEqual(event(), sha)
                    evidence = json.loads(output.call_args.args[0].removeprefix("event "))
                    self.assertEqual((evidence["actor"], evidence["triggering_actor"], evidence["attempt"]),
                                     ("actor", "rerunner", 2))
                else:
                    with self.assertRaises(RuntimeError):
                        event()
                    output.assert_not_called()
                    with patch(__name__ + ".preflight", return_value=self.root), patch(__name__ + ".Run") as install:
                        self.assertEqual(native(), 1)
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


def git(*args):
    result = probe("/usr/bin/git", *args, cwd=ROOT, env=SYSTEM, timeout=15)
    require(result.returncode == 0)
    return result.stdout


if __name__ == "__main__":
    if not sys.argv[1:]:
        for sig in r.SIGNALS:
            signal.signal(sig, interrupt)
        signal.signal(signal.SIGALRM, r.request_timeout)
        sys.exit(native())
    if sys.argv[1:] != ["--self-test"]:
        sys.exit(2)
    result = unittest.TextTestRunner().run(unittest.defaultTestLoader.loadTestsFromTestCase(Checks))
    if not result.wasSuccessful():
        sys.exit(1)
    print("pass self-test")
