"""Check clean Claude Code, Codex and combined installs on a dedicated hosted Ubuntu account."""
import errno
import functools
import hashlib
import http.client
import importlib.util
import json
import math
import os
import pwd
import re
import runpy
import secrets
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tarfile
import time
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

SYSTEM_PATH = "/usr/bin:/bin"
CLAUDE_FIXTURE_BIN = ".fixture-bin"
SYSTEMCTL = "/usr/bin/systemctl"
LOGINCTL = "/usr/bin/loginctl"
PYTHON = "/usr/bin/python3"
UNIT = "pixel-agent-pals.service"
PREFIX = "pixel-agent-pals/"
# shortcut: a comment between import and the path, as in import /* x */ './a.js', is not followed, and a path built at
# run time, as in import(`./${name}.js`), reaches the walk as `${name}.js` and fails with KeyError; handle both if web/ writes either
IMPORT = r"""\b(?:from|import)\s*\(?\s*["'`]\./([^"'`]+)["'`]"""  # a relative module in a static or dynamic import
SCAN_MARK = rb"\{\{\w+\}\}"  # a {{name}} the server fills in
FIXTURE_STAGES = ("install", "service", "assets", "empty", "desk", "reply", "denials", "reopen", "uninstall")
FIXTURE_SWITCHES = {"codex": "--fixture", "claude": "--claude", "both": "--both"}
SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
retirement_deadline = None
command_env = {"PATH": SYSTEM_PATH}
interrupt_pending = False
interrupt_deferred = False


@dataclass(frozen=True)
class Case:
    banner: bytes
    sid: str
    name: str
    family: str
    reply: str


CODEX_EARLIER_REPLY = "The tide is low."

CASES = {
    "codex": Case(b"It shows your Codex sessions.", "tide", "Tide", "codex-sol", "The tide is rising."),
    "claude": Case(b"It shows your Claude Code agents.", "claude-desk", "Garden", "opus", "Garden reply"),
}


@dataclass(frozen=True)
class Account:
    name: str
    uid: int
    home: Path

    @property
    def runtime(self):
        return Path("/run/user") / str(self.uid)

    @property
    def linger(self):
        return Path("/var/lib/systemd/linger") / self.name

    @property
    def manager(self):
        return f"user@{self.uid}.service"


def require(condition):
    if not condition:
        raise RuntimeError


def remaining(deadline, limit):
    left = limit if deadline is None else min(limit, deadline - time.monotonic())
    if left <= 0:
        raise TimeoutError
    return left


def pause(deadline):
    time.sleep(remaining(deadline, 0.5))


def run(*argv, data=None, env=None, cwd="/", timeout=10, deadline=None, check=True):
    return subprocess.run(
        argv, input=data, stdin=subprocess.DEVNULL if data is None else None,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=check, cwd=cwd,
        env=command_env if env is None else env,
        timeout=remaining(retirement_deadline, remaining(deadline, timeout)),
    )


def report(line):
    """Print a line about a failure and return whether it was written; a broken output must not replace the error."""
    with suppress(Exception):
        if sys.stdout is None:  # print() does nothing when the shell closed the output
            return False
        wrote = sys.stdout.write(f"{line}\n") == len(line) + 1  # print() ignores a short write
        sys.stdout.flush()
        return wrote
    return False


@contextmanager
def stage(label):
    start = time.monotonic()
    try:
        yield
    except BaseException:
        report(f"fail {label}")
        raise
    print(f"pass {label} {time.monotonic() - start:.3f}s", flush=True)


def preflight() -> bytes:
    env = os.environ
    require(sys.platform == "linux" and os.getuid() != 0 and os.geteuid() == os.getuid()
            and env.get("GITHUB_ACTIONS") == "true" and env.get("RUNNER_ENVIRONMENT") == "github-hosted")
    require(re.search(r'^ID=(?:"ubuntu"|ubuntu)$', Path("/etc/os-release").read_text(), re.M))
    require(Path("/proc/1/comm").read_text().strip() == "systemd")
    run(SYSTEMCTL, "is-active", "--quiet", "systemd-logind.service")
    expected = env.get("EXPECTED_SHA", "")
    require(re.fullmatch(r"[a-f0-9]{40}", expected))
    event = env.get("GITHUB_EVENT_NAME")
    ref = env.get("GITHUB_REF", "")
    if event == "pull_request":
        require(re.fullmatch(r"refs/pull/[1-9][0-9]*/merge", ref))
    else:
        require(event == "push" and ref == "refs/heads/main")
    require(env.get("GITHUB_SHA") == expected)
    cwd = Path(__file__).resolve().parents[1]
    require(run("git", "rev-parse", "HEAD", cwd=cwd).stdout == expected.encode() + b"\n")
    require(not run("git", "status", "--porcelain", "--untracked-files=no", cwd=cwd).stdout)
    archive = run("git", "archive", "--format=tar.gz", f"--prefix={PREFIX}", "HEAD", cwd=cwd).stdout
    print(f"HEAD {expected}", flush=True)
    return archive


def passwd(get, key):
    try:
        return get(key)
    except KeyError:
        return None


def records(account):
    return passwd(pwd.getpwnam, account.name), passwd(pwd.getpwuid, account.uid)


def present(path):
    try:
        path.lstat()
        return True
    except FileNotFoundError:
        return False


def home_present(account):
    try:
        info = account.home.lstat()
    except FileNotFoundError:
        return False
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == account.uid)
    return True


def lookup(account: Account, *, home_required=True) -> Account:
    by_name, by_uid = records(account)
    require(by_name is not None and by_name == by_uid)
    found = Account(by_name.pw_name, by_name.pw_uid, Path(by_name.pw_dir))
    require(found == account)
    require(home_present(account) or not home_required)
    return found


def admin(*argv, **options):
    return run("/usr/bin/sudo", "-n", "--", *argv, **options)


def manager_state(account, deadline=None):
    return run(SYSTEMCTL, "show", "-p", "ActiveState", "--value", account.manager, deadline=deadline).stdout


def reserve() -> Account:
    for _ in range(10):
        name = "pals" + secrets.token_hex(6)
        account = Account(name, 20000 + secrets.randbelow(10000), Path("/home") / name)
        if records(account) == (None, None):
            return account
    raise RuntimeError


def provision(account: Account) -> None:  # exercise() and check_linux_upgrade_selftest.py reach it here
    creator_checks().provision(sys.modules[__name__], account)


def fixture_env(account, mode=None):
    path = f"{account.home}/.local/bin:{SYSTEM_PATH}"
    if mode in ("claude", "both", "upgrade"):
        path = f"{account.home / CLAUDE_FIXTURE_BIN}:{path}"
    return {
        "HOME": str(account.home), "USER": account.name, "LOGNAME": account.name,
        "PATH": path,
        **({"LC_ALL": "C.UTF-8"} if mode == "upgrade" else {}),
        "XDG_RUNTIME_DIR": str(account.runtime),
        "DBUS_SESSION_BUS_ADDRESS": f"unix:path={account.runtime}/bus",
    }


def as_fixture(account, *argv, mode=None, **options):
    require(lookup(account) == account)
    return run("/usr/bin/sudo", "-n", "-u", f"#{account.uid}", "--", "/usr/bin/env", "-i",
               *(f"{name}={value}" for name, value in fixture_env(account, mode).items()), *argv, **options)


def start_manager(account: Account) -> None:
    deadline = time.monotonic() + 30
    require(not present(account.runtime) and not present(account.linger))
    as_fixture(account, "/usr/bin/chmod", "0700", str(account.home), deadline=deadline)
    require(as_fixture(account, "/usr/bin/stat", "-c", "%a", str(account.home), deadline=deadline).stdout == b"700\n")
    require(lookup(account) == account)
    require(manager_state(account, deadline) == b"inactive\n"
            and not present(account.runtime) and not present(account.linger))
    admin(LOGINCTL, "enable-linger", account.name, deadline=deadline)
    require(lookup(account) == account)
    check_linger(account)
    runtime_present(account, private=True)
    admin(SYSTEMCTL, "start", account.manager, deadline=deadline)
    while True:
        if manager_state(account, deadline) == b"active\n":
            info = as_fixture(account, "/usr/bin/stat", "-c", "%u:%F:%a", str(account.runtime),
                              str(account.runtime / "bus"), deadline=deadline, check=False)
            if info.returncode == 0:
                formats = f"{account.uid}:directory:700\n{account.uid}:socket:[0-7]{{3,4}}\n".encode()
                require(re.fullmatch(formats, info.stdout))
                bus = as_fixture(account, SYSTEMCTL, "--user", "show-environment", deadline=deadline, check=False)
                if bus.returncode == 0:
                    return
        pause(deadline)


def service_paths(home):
    data = home / ".local/share/pixel-agent-pals"
    user_units = home / ".config/systemd/user"
    return data, home / ".local/bin/pixel-agent-pals", user_units / UNIT, user_units / "default.target.wants" / UNIT


def runtime_present(account, *, private=False):
    try:
        info = account.runtime.lstat()
    except FileNotFoundError:
        return False
    require(info.st_uid == account.uid and stat.S_ISDIR(info.st_mode)
            and (not private or stat.S_IMODE(info.st_mode) == 0o700))
    return True


def check_linger(account: Account) -> None:
    info = account.linger.lstat()
    require(info.st_uid == 0 and stat.S_ISREG(info.st_mode))


def unit_properties(*names, deadline=None):
    options = [f"--property={name}" for name in names]
    output = run(SYSTEMCTL, "--user", "show", "--all", *options, UNIT, deadline=deadline).stdout.decode()
    properties = dict(line.split("=", 1) for line in output.splitlines())
    require(set(names) <= properties.keys())
    return properties


def stop_manager(account: Account) -> None:
    first = None
    require(lookup(account, home_required=False) == account)
    runtime_present(account)
    if present(account.linger):
        check_linger(account)
        try:
            admin(LOGINCTL, "disable-linger", account.name)
        except Exception as error:
            first = error
    require(lookup(account, home_required=False) == account)
    runtime = runtime_present(account)
    if manager_state(account) != b"inactive\n" or runtime:
        require(lookup(account, home_required=False) == account)
        # Linger removal can race with termination. Verify the end state below.
        admin(LOGINCTL, "terminate-user", str(account.uid), check=False)
    while manager_state(account) != b"inactive\n" or runtime_present(account) or present(account.linger):
        require(lookup(account, home_required=False) == account)
        pause(retirement_deadline)
    if first is not None:
        raise first


def remove_account(account: Account) -> None:
    require(lookup(account, home_required=False) == account)
    require(manager_state(account) == b"inactive\n" and not present(account.runtime) and not present(account.linger))
    require(lookup(account, home_required=False) == account)
    options = ("--remove",) if home_present(account) else ()
    admin("/usr/sbin/userdel", *options, "--", account.name)
    require(records(account) == (None, None) and not present(account.home)
            and manager_state(account) == b"inactive\n"
            and not present(account.runtime) and not present(account.linger))


def retire(account: Account) -> None:
    global retirement_deadline
    require(lookup(account, home_required=False) == account)
    retirement_deadline = time.monotonic() + 60
    first = None
    try:
        for action in (stop_manager, remove_account):
            try:
                require(lookup(account, home_required=False) == account)
                action(account)
            except Exception as error:
                if first is None:
                    first = error
        if first is not None:
            raise first
    finally:
        retirement_deadline = None


def interrupt(*_):
    global interrupt_pending
    interrupt_pending = True
    if not interrupt_deferred and sys.exc_info()[0] is None:
        raise KeyboardInterrupt


def check_interruption():
    if interrupt_pending:
        raise KeyboardInterrupt


def exercise(account: Account, archive: bytes, mode: str) -> None:
    global interrupt_deferred
    archive_digest = hashlib.sha256(archive).hexdigest()
    interrupt_deferred = True
    fresh, first = False, None
    try:
        fresh = records(account) == (None, None)  # an account that was there before provision is not ours to retire
        with stage("provision"):
            provision(account)
        try:
            interrupt_deferred = False
            check_interruption()
            with stage("manager"):
                require(lookup(account) == account)
                start_manager(account)
            with stage("fixture"):
                run_fixture(account, archive, mode)
            if mode == "codex":
                run_mixed(account, archive_digest)
        finally:
            interrupt_deferred = True
    except BaseException as error:
        first = error
        raise
    finally:
        try:
            # shortcut: retirement can race a useradd that outlived its timeout; wait for it if the check runs on a persistent host
            try:
                if fresh:
                    try:
                        remains = records(account) != (None, None)  # useradd may write the account before provision fails or times out
                    except BaseException:
                        report("fail retirement lookup")  # the account may still be there
                        raise
                    if remains:
                        with stage("retirement"):
                            retire(account)
            except BaseException:  # nothing here may replace the first error
                if first is None:
                    raise
            if first is None:
                check_interruption()
        finally:
            interrupt_deferred = False


def write_fixture(account, name, content, **options):
    write = ('import os,sys,pathlib; os.umask(0o077); '
             'f=(pathlib.Path.home()/sys.argv[1]).open("xb"); f.write(sys.stdin.buffer.read()); f.close()')
    as_fixture(account, PYTHON, "-IB", "-c", write, name, data=content, **options)


def workers():
    return runpy.run_path(str(Path(__file__).with_name("check_linux_workers.py")))


@functools.cache
def creator_checks():
    """Load the account creator's checks once, on the host: the test account gets no copy."""
    spec = importlib.util.spec_from_file_location("linux_creator", Path(__file__).with_name("check_linux_creator.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run_fixture(account, archive, mode):
    workers()["run_fixture"](sys.modules[__name__], account, archive, mode)


def run_mixed(account, archive_digest):
    workers()["run_mixed"](sys.modules[__name__], account, archive_digest)


def input_digest(inputs):
    home = Path.home()
    pairs = sorted((str(path.relative_to(home)), hashlib.sha256(body).hexdigest()) for path, body in inputs.items())
    return hashlib.sha256(json.dumps(pairs, separators=(",", ":")).encode()).hexdigest()


def archive_member(archive, name):
    with tarfile.open(archive, "r:gz") as source:
        member = source.getmember(PREFIX + name)
        require(member.isreg() and member.size > 0)
        return source.extractfile(member).read()


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def saved_link(output):
    data, _, _, _ = service_paths(Path.home())
    saved = json.loads((data / "settings.json").read_bytes())
    port, key = saved["port"], (data / "key").read_text().strip()
    require(saved["wifi"] is False and type(port) is int and 1024 <= port <= 65535
            and re.fullmatch(r"[a-zA-Z0-9_-]+", key))
    links = [line for line in output.splitlines() if line.startswith(b"The studio:")]
    require(links == [f"The studio: http://localhost:{port}/{key}/".encode()])
    return port, key


def install(archive: Path, banner: bytes) -> tuple[int, str]:
    script = Path.home() / "install.sh"
    with script.open("xb") as file:
        file.write(archive_member(archive, "install.sh"))
    result = run("/bin/sh", str(script), "--local", "--port", str(free_port()),
                 env={**command_env, "PIXEL_AGENT_PALS_SOURCE": archive.as_uri()}, timeout=90)
    discovery = [line for line in result.stdout.splitlines()
                 if line.startswith((b"It shows your ", b"Neither Claude Code nor Codex"))]
    require(discovery == [banner])
    return saved_link(result.stdout)


def main_pid(deadline):
    pid = int(unit_properties("MainPID", deadline=deadline)["MainPID"])
    require(pid > 0)
    return pid


def listening(pid, port):
    descriptors = Path(f"/proc/{pid}/fd")
    nodes = set()
    for fd in descriptors.iterdir():
        try:
            nodes.add(os.readlink(fd))
        except FileNotFoundError:
            continue
    local = f"0100007F:{port:04X}"
    for line in Path("/proc/net/tcp").read_text().splitlines()[1:]:
        fields = line.split()
        if fields[1] == local and fields[3] == "0A" and f"socket:[{fields[9]}]" in nodes:
            return True
    return False


def service(port: int, *, deadline=None) -> int:
    cap = time.monotonic() + 15
    deadline = cap if deadline is None else min(deadline, cap)
    home, uid = Path.home(), os.getuid()
    data, cli, fragment, wants = service_paths(home)
    while True:
        enabled = run(SYSTEMCTL, "--user", "is-enabled", UNIT, deadline=deadline, check=False)
        active = run(SYSTEMCTL, "--user", "is-active", UNIT, deadline=deadline, check=False)
        if (enabled.returncode, enabled.stdout, active.returncode, active.stdout) == (0, b"enabled\n", 0, b"active\n"):
            unit = unit_properties("FragmentPath", "MainPID", deadline=deadline)
            require(unit["FragmentPath"] == str(fragment))
            info = fragment.lstat()
            require(info.st_uid == uid and stat.S_ISREG(info.st_mode))
            for link, target in ((cli, data / "run"), (wants, fragment)):
                info = link.lstat()
                require(info.st_uid == uid and stat.S_ISLNK(info.st_mode) and link.resolve(strict=True) == target)
            pid = int(unit["MainPID"])
            if pid > 0:
                proc = Path(f"/proc/{pid}")
                try:
                    require(proc.stat().st_uid == uid)
                    require((proc / "cmdline").read_bytes().split(b"\0") ==
                            [PYTHON.encode(), os.fsencode(data / "app/pals.py"), b"serve", b""])
                    if listening(pid, port):
                        return pid
                except FileNotFoundError:
                    pass
        pause(deadline)


def service_environment(home, pid, *, check_home):
    unit_env = [line for line in service_paths(home)[2].read_bytes().splitlines()
                if line.startswith(b"Environment=")]
    expected_path = b"PATH=" + os.fsencode(command_env["PATH"])
    require(unit_env == [b'Environment="' + expected_path + b'"'])
    proc_env = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
    require([entry for entry in proc_env if entry.startswith(b"PATH=")] == [expected_path]
            and not any(entry.startswith((b"CODEX_HOME=", b"CLAUDE_CONFIG_DIR=")) for entry in proc_env))
    if check_home:
        require([entry for entry in proc_env if entry.startswith(b"HOME=")] == [b"HOME=" + os.fsencode(home)])
    return proc_env


def fetch(port, key, path, deadline, status=200):
    timeout = remaining(deadline, 2)
    peer = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    signal.setitimer(signal.ITIMER_REAL, timeout)
    try:
        peer.request("GET", f"/{key}/{path}")
        response = peer.getresponse()
        require(response.status == status)
        limit = 4 * 1024 * 1024
        body = response.read(limit + 1)
        require(len(body) <= limit)
        return response.headers.get_content_type(), body
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        peer.close()


def state(port, key, deadline, case):
    _, body = fetch(port, key, "state.json", deadline)
    row = json.loads(body)
    require(isinstance(row, dict) and "error" not in row and isinstance(row["rooms"], list)
            and isinstance(row["home"], list))
    if case is CASES["claude"]:
        require(row.get("claudePending", False) is False)
    now = row["now"]
    require(now is None or (type(now) in (int, float) and math.isfinite(now) and now > 0))
    return row


def prepare_claude(home):
    claude = home / ".claude"
    (claude / "projects").mkdir(parents=True)
    (claude / "listing.json").write_bytes(b"[]")
    # Keep the stub outside Claude discovery's fallback paths.
    stub = home / CLAUDE_FIXTURE_BIN / "claude"
    stub.parent.mkdir(parents=True, exist_ok=True)
    body = (b'#!/bin/sh\n'
            b'[ "$#" = 2 ] && [ "$1" = agents ] && [ "$2" = --json ] || exit 64\n'
            b'cd "$HOME/.claude" || exit 1\n'
            b'/bin/cat listing.json || exit 1\n'
            b'printf "called %s\\n" "$PPID" >> listing-called\n')
    stub.write_bytes(body)
    stub.chmod(0o700)
    require(shutil.which("claude") == str(stub))
    return {stub: body}


def codex_inputs(home):
    codex = home / ".codex"
    cwd = str(home / "harbor")
    end = datetime.now(timezone.utc)
    records = [
        ("session_meta", dict(id="tide", source="cli", cwd=cwd)),
        ("event_msg", dict(type="task_started")),
        ("turn_context", dict(model="gpt-6.2-sol", cwd=cwd)),
        ("event_msg", dict(type="task_complete", last_agent_message=CODEX_EARLIER_REPLY)),
        ("event_msg", dict(type="task_started")),
        ("turn_context", dict(model="gpt-6.2-sol", cwd=cwd)),
        ("response_item", dict(type="message", role="assistant", content=[dict(type="output_text", text=CASES["codex"].reply)])),
        ("event_msg", dict(type="task_complete")),
    ]
    log = codex / end.strftime("sessions/%Y/%m/%d/rollout-%Y-%m-%dT%H-%M-%S-tide.jsonl")
    index = codex / "session_index.jsonl"
    lines = [dict(timestamp=(end - timedelta(seconds=len(records) - i - 1)).isoformat(), type=kind, payload=payload)
             for i, (kind, payload) in enumerate(records)]
    return {
        index: (json.dumps(dict(id="tide", thread_name="Tide", updated_at=end.isoformat())) + "\n").encode(),
        log: "".join(json.dumps(line) + "\n" for line in lines).encode(),
    }


def seed(home):
    (home / "harbor").mkdir()
    inputs = codex_inputs(home)
    _, log = inputs
    log.parent.mkdir(parents=True)
    write_inputs(inputs)
    return inputs


def claude_inputs(home: Path, listing_path: Path) -> dict[Path, bytes]:
    case = CASES["claude"]
    transcript = listing_path.parent / "projects/invented" / f"{case.sid}.jsonl"
    end = datetime.now(timezone.utc)
    turns = (("user", "Draft a garden plan"), ("assistant", "Garden draft"),
             ("user", "Finish the garden plan"), ("assistant", case.reply))
    lines = []
    for i, (role, text) in enumerate(turns):
        message = {"role": role, "content": [{"type": "text", "text": text}]}
        if role == "assistant":
            message["model"] = "claude-opus-5-5"
        lines.append(dict(type=role, timestamp=(end - timedelta(seconds=3 - i)).isoformat(), message=message))
    listing = [dict(sessionId=case.sid, name=case.name, cwd=str(home / "garden"), status="idle", pid=1)]
    return {transcript: "".join(json.dumps(line, separators=(",", ":")) + "\n" for line in lines).encode(),
            listing_path: json.dumps(listing).encode()}


def seed_claude(home):
    (home / "garden").mkdir()
    inputs = claude_inputs(home, home / ".claude/listing.json")
    next(iter(inputs)).parent.mkdir()
    write_inputs(inputs)
    return inputs


def write_inputs(inputs):
    for path, body in inputs.items():
        new = path.with_suffix(".new")
        with new.open("xb") as file:
            file.write(body)
        new.replace(path)


def desk_matches(row, case, *others):
    desks = sorted((desk["id"], desk["name"], desk["family"])
                   for room in row["rooms"] for desk in room["agents"])
    return not row["home"] and desks == sorted((item.sid, item.name, item.family) for item in (case, *others))


def check_detail(detail: dict, case: Case) -> None:
    if (not isinstance(detail, dict)
            or (detail.get("id"), detail.get("family"), detail.get("message")) != (case.sid, case.family, case.reply)):
        raise ValueError


def read_detail(port, key, deadline, case):
    _, body = fetch(port, key, f"agent/{case.sid}.json", deadline)
    detail = json.loads(body)
    check_detail(detail, case)
    return detail


def read_replies(port, key, deadline, cases):
    for case in cases:
        detail = read_detail(port, key, deadline, case)
        require(all(other.reply not in json.dumps(detail) for other in cases if other is not case))


def check_scan(page, body):
    """Require body to be page with text in place of every {{name}}.

    find keeps this fast when a body repeats page text: the time grows with the body, and on Python 3.9 at worst with
    the body times the longest part.
    """
    first, *rest = re.split(SCAN_MARK, page)
    if not rest:
        return require(body == page)
    *middle, last = rest
    require(body.startswith(first) and body.endswith(last) and not re.search(SCAN_MARK, body))
    end = len(first)
    for part in middle:
        start = body.find(part, end + 1)  # a fill holds at least one byte
        require(start > end)
        end = start + len(part)
    require(len(body) - len(last) > end)


def assets(port, key, archive, deadline):
    home = archive_member(archive, "web/studio.html")
    scan = archive_member(archive, "web/scan.html")  # the scan page's inline module imports too
    require(fetch(port, key, "", deadline) == ("text/html", home))
    media, body = fetch(port, key, "scan", deadline)
    require(media == "text/html")
    check_scan(scan, body)
    pages = list(dict.fromkeys(["studio.css", "studio.js", *re.findall(IMPORT, scan.decode())]))
    for path in pages:  # grows while it runs, so the modules an imported module imports are fetched too
        body = archive_member(archive, "web/" + path)
        require(fetch(port, key, path, deadline) == ("text/css" if path.endswith(".css") else "text/javascript", body))
        pages += [found for found in dict.fromkeys(re.findall(IMPORT, body.decode())) if found not in pages]


def observe(port: int, key: str, archive: Path, cases: tuple[Case, ...]) -> dict[Path, bytes]:
    home = Path.home()
    case = cases[0]
    both = len(cases) == 2
    detail_paths = tuple(f"agent/{item.sid}.json" for item in cases)
    with stage("assets"):
        assets(port, key, archive, time.monotonic() + 12)
    with stage("empty"):
        deadline = time.monotonic() + 25
        while True:
            empty = state(port, key, deadline, case)
            require(empty["rooms"] == empty["home"] == [])
            if both:
                require(all(item.reply not in json.dumps(empty) for item in cases))
            if empty["now"] is not None:
                break
            pause(deadline)
        if case is CASES["claude"]:
            claude = home / ".claude"
            marker = claude / "listing-called"
            require(present(marker) and re.fullmatch(rb"(called [1-9][0-9]*\n)+", marker.read_bytes()))
            require((claude / "listing.json").read_bytes() == b"[]" and not any((claude / "projects").iterdir()))
            require(not any((home / ".codex").iterdir()) if both else not present(home / ".codex"))
            for path in detail_paths:
                fetch(port, key, path, deadline, status=404)
    with stage("desk"):
        inputs = {}
        previous = empty["now"]
        for index, item in enumerate(cases):
            inputs.update(seed_claude(home) if item is CASES["claude"] else seed(home))
            deadline = time.monotonic() + 25
            while True:
                row = state(port, key, deadline, case)
                now = row["now"]
                require(now is not None and now >= previous and not row["home"])
                if both:
                    require(all(item.reply not in json.dumps(row) for item in cases))
                if desk_matches(row, *cases[:index + 1]):
                    require(now > previous)
                    previous = now
                    break
                require(desk_matches(row, *cases[:index]) if index else not row["rooms"])
                if both:
                    previous = now
                pause(deadline)
            if index + 1 < len(cases):
                detail = read_detail(port, key, deadline, item)
                require(cases[index + 1].reply not in json.dumps(detail))
    with stage("reply"):
        read_replies(port, key, deadline, cases)
    with stage("denials"):
        denials(port, key, cases)
    return inputs


def denials(port, key, cases, *, deadline=None):
    wrong = ("B" if key[0] == "A" else "A") + key[1:]
    if deadline is None:
        deadline = time.monotonic() + 10
    for path in ("", "scan", "state.json", *(f"agent/{item.sid}.json" for item in cases)):
        fetch(port, wrong, path, deadline, status=404)


def reopen(port: int, key: str, pid: int, cases: tuple[Case, ...]) -> None:
    home = Path.home()
    both = len(cases) == 2
    _, cli, _, _ = service_paths(home)
    missing = (home / "absent-codex", home / "absent-claude")
    absent = (*missing, home / ".codex") if cases == (CASES["claude"],) else missing
    require(not any(present(path) for path in absent))
    proc_env = Path(f"/proc/{pid}/environ")
    before = proc_env.read_bytes()
    require(before and not any(entry.startswith((b"CODEX_HOME=", b"CLAUDE_CONFIG_DIR="))
                               for entry in before.split(b"\0")))
    result = run(str(cli), env={**command_env, "CODEX_HOME": str(missing[0]), "CLAUDE_CONFIG_DIR": str(missing[1])})
    require(saved_link(result.stdout) == (port, key))
    deadline = time.monotonic() + 25
    previous = None
    while True:
        require(main_pid(deadline) == pid)
        row = state(port, key, deadline, cases[0])
        require(row["now"] is not None and desk_matches(row, *cases))
        if both:
            require(all(case.reply not in json.dumps(row) for case in cases))
        read_replies(port, key, deadline, cases)
        if previous is None:
            previous = row["now"]
        elif row["now"] > previous:
            require(main_pid(deadline) == pid and proc_env.read_bytes() == before
                    and not any(present(path) for path in absent))
            require(saved_link(result.stdout) == (port, key))
            if both:
                require(listening(pid, port))
            return
        else:
            require(row["now"] == previous)
        pause(deadline)


def connect_result(port, deadline):
    with socket.socket() as sock:
        sock.settimeout(remaining(deadline, 2))
        return sock.connect_ex(("127.0.0.1", port))


def uninstall(port: int, pid: int, inputs: dict[Path, bytes], *, preflight=None) -> None:
    home = Path.home()
    data, cli, fragment, wants = service_paths(home)
    argv = (str(cli), "uninstall")
    if preflight is not None:
        preflight()
    run(*argv)
    deadline = time.monotonic() + 15
    paths = (cli, fragment, wants, data / "run", data / "app", data / "key",
             data / "settings.json", Path(f"/proc/{pid}"))
    while True:
        unit = unit_properties("ActiveState", deadline=deadline)
        if (unit["ActiveState"] == "inactive" and not any(present(path) for path in paths)
                and connect_result(port, deadline) == errno.ECONNREFUSED):
            record = pwd.getpwuid(os.getuid())
            info = home.lstat()
            require(Path(record.pw_dir) == home and stat.S_ISDIR(info.st_mode) and info.st_uid == record.pw_uid)
            require(all(path.read_bytes() == body for path, body in inputs.items()))
            return
        pause(deadline)


def fixture(mode):
    home = Path.home()
    archive = home / "source.tar.gz"
    cases = (CASES["claude"], CASES["codex"]) if mode == "both" else (CASES[mode],)
    banner = b"It shows your Claude Code agents and Codex sessions." if mode == "both" else cases[0].banner
    inputs = {}
    with stage("install"):
        require(not any(present(path) for path in (*service_paths(home), home / ".codex", home / ".claude", home / ".claude.json")))
        require(not shutil.which("claude") and not any(path.exists() for path in (
            home / ".local/bin/claude", home / ".claude/local/claude",
            Path("/opt/homebrew/bin/claude"), Path("/usr/local/bin/claude"))))
        unit = unit_properties("LoadState", "ActiveState")
        require(unit == {"LoadState": "not-found", "ActiveState": "inactive"})
        if CASES["claude"] in cases:
            require(all(name not in os.environ for name in ("CLAUDE_CONFIG_DIR", "CODEX_HOME")))
            inputs = prepare_claude(home)
        if CASES["codex"] in cases:
            (home / ".codex").mkdir(mode=0o700)
        port, key = install(archive, banner)
    with stage("service"):
        pid = service(port)
        if CASES["claude"] in cases:
            service_environment(home, pid, check_home=mode == "both")
        require(main_pid(None) == pid)
    inputs.update(observe(port, key, archive, cases))
    with stage("reopen"):
        require(main_pid(None) == pid)
        reopen(port, key, pid, cases)
    with stage("uninstall"):
        uninstall(port, pid, inputs)
        if mode == "claude":
            require(not present(home / ".codex"))
    return inputs


def request_timeout(*_):
    raise TimeoutError


def main():
    try:
        if sys.argv[1:] == ["--creator-diagnostic"]:
            print(creator_checks().observe_creator(sys.modules[__name__]), flush=True)
            return 0
        for sig in SIGNALS:
            signal.signal(sig, interrupt)
        if len(sys.argv) == 1:
            with stage("preflight"):
                mode = os.environ.get("INSTALL_MODE")
                require(mode in FIXTURE_SWITCHES)
                archive = preflight()
            exercise(reserve(), archive, mode)
        else:
            require(sys.platform == "linux" and len(sys.argv) == 3)
            switch = sys.argv[1]
            require(switch in (*FIXTURE_SWITCHES.values(), "--mixed", "--upgrade"))
            uid = int(sys.argv[2])
            require(20000 <= uid <= 29999 and os.getuid() == os.geteuid() == uid)
            record = pwd.getpwuid(uid)
            require(re.fullmatch(r"pals[a-f0-9]{12}", record.pw_name)
                    and Path.home() == Path(record.pw_dir) == Path("/home") / record.pw_name)
            account = Account(record.pw_name, uid, Path(record.pw_dir))
            mode = {"--mixed": "codex", "--upgrade": "upgrade", **{flag: mode for mode, flag in FIXTURE_SWITCHES.items()}}[switch]
            env = fixture_env(account, mode)
            require(all(os.environ.get(name) == value for name, value in env.items()))
            command_env.update(env)
            signal.signal(signal.SIGALRM, request_timeout)
            os.chdir(record.pw_dir)
            if switch == "--mixed":
                run(SYSTEMCTL, "--user", "show-environment")
                script = Path.home() / "mixed.py"
                sha, archive_digest = sys.stdin.read(106).split(" ")
                runpy.run_path(str(script))["mixed"](sys.modules["__main__"], sha, archive_digest)
            elif switch == "--upgrade":
                require(dict(os.environ) == env and lookup(account) == account)
                run(SYSTEMCTL, "--user", "show-environment")
                receipts = sys.stdin.buffer.read(195)
                require(re.fullmatch(rb"[a-f0-9]{64}( [a-f0-9]{64}){2}", receipts))
                script = Path.home() / "check_linux_upgrade.py"
                runpy.run_path(str(script))["upgrade"](sys.modules[__name__], account, receipts.split(b" "))
            else:
                inputs = fixture(mode)
                if mode == "both":
                    print(f"inputs {input_digest(inputs)}", flush=True)
        check_interruption()
    except BaseException:
        if not report("fail check"):  # the traceback is then all that names the error
            raise
        return 1
    return 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--self-test"]:
        tests = {name: runpy.run_path(str(Path(__file__).with_name(f"check_linux_{name}_selftest.py")))
                 for name in ("upgrade", "install", "creator")}
        with tests["install"]["steady_records"](sys.modules[__name__]):
            for test in tests.values():
                test["run"](sys.modules[__name__])
    else:
        sys.exit(main())
