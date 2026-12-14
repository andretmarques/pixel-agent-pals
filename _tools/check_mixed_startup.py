"""Check mixed startup and recovery in isolated native login jobs."""
import ctypes
import errno
import hashlib
import importlib.util
import io
import json
import os
import plistlib
import re
import secrets
import shutil
import signal
import stat
import sys
import tarfile
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

REPLIES = {"registered": "Registered reply", "fallback": "Fallback reply", "claude-desk": "Garden reply"}
PRIVATE = {"folder", "previous_folders", "registered", "observed", "attached"}
SYSTEM_PATH = "/usr/bin:/bin"
PYTHON = "/usr/bin/python3"
MAC = sys.platform == "darwin"


def require(condition):
    if not condition:
        raise RuntimeError


def native_clock():
    if not MAC:
        return time.monotonic
    # Python 3.9's macOS monotonic clock can have a process-local origin.
    mach = ctypes.CDLL(None)
    ticks = mach.mach_continuous_time
    ticks.restype = ctypes.c_uint64
    scale = (ctypes.c_uint32 * 2)()
    require(mach.mach_timebase_info(ctypes.byref(scale)) == 0 and scale[1])
    return lambda: ticks() * scale[0] / scale[1] / 1e9


clock = native_clock()


def wait_for(check, deadline):
    while clock() < deadline:
        result = check()
        if result is not None and result is not False:
            require(clock() <= deadline)
            return result
        time.sleep(0.02)
    raise TimeoutError


def mark(root, name, value):
    with tempfile.NamedTemporaryFile(dir=root, delete=False) as stream:
        stream.write(json.dumps(value).encode())
        path = Path(stream.name)
    path.replace(root / name)


def marker(root, name):
    try:
        return json.loads((root / name).read_bytes())
    except FileNotFoundError:
        return None


def stage_source(archive, dest, prefix):
    require(os.getuid() == os.geteuid() != 0)
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as source:
        for member in source:
            if member.name == prefix.rstrip("/"):
                require(member.isdir())
                continue
            require(member.name.startswith(prefix))
            name = member.name[len(prefix):]
            path = PurePosixPath(name)
            require(path.parts and path.as_posix() == name and not path.is_absolute()
                    and ".." not in path.parts and (member.isdir() or member.isreg()))
            if member.isreg() and (path.parts[0] == "web" or len(path.parts) == 1 and path.suffix == ".py"):
                target = dest.joinpath(*path.parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("xb") as file:
                    file.write(source.extractfile(member).read())
    require((dest / "pals.py").is_file() and (dest / "web/studio.html").is_file())


def environment(root):
    return {"HOME": str(root / "home"), "TMPDIR": str(root / "tmp"),
            "PATH": f"{root}/bin:{SYSTEM_PATH}", "TZ": "UTC", "LC_ALL": "C",
            "PIXEL_AGENT_PALS_HOME": str(root / "data"), "CODEX_HOME": str(root / "codex"),
            "CLAUDE_CONFIG_DIR": str(root / "claude"), "PALS_FIXTURE_ROOT": str(root)}


def seed(root, port):
    for folder in ("home", "tmp", "bin", "data", "codex", "claude"):
        (root / folder).mkdir()
    settings, key = root / "data/settings.json", root / "data/key"
    settings.write_text(json.dumps({"wifi": False, "port": port}))
    key.touch(mode=0o600, exist_ok=False)
    key.write_text(secrets.token_urlsafe(16))
    for name in ("No project", "recoverable-project", "garden"):
        (root / name / ".git").mkdir(parents=True)
    pointer = root / "working-copy/.git"
    gitdir = root / "recoverable-project/.git/worktrees/working-copy"
    gitdir.mkdir(parents=True)
    pointer.parent.mkdir()
    pointer.write_text(f"gitdir: {gitdir}\n")
    transcript = root / "claude/projects/invented/claude-desk.jsonl"
    transcript.parent.mkdir(parents=True)
    transcript.write_text(json.dumps({"type": "assistant", "message": {"model": "claude-opus-5-5",
                          "content": [{"type": "text", "text": REPLIES["claude-desk"]}]}},
                          separators=(",", ":")) + "\n")
    listing = root / "listing.json"
    listing.write_text(json.dumps([{"sessionId": "claude-desk", "cwd": str(root / "garden"),
                                    "status": "idle", "pid": 1}]))
    stub = root / "bin/claude"
    stub.write_text('#!/bin/sh\n[ "$#" = 2 ] && [ "$1" = agents ] && [ "$2" = --json ] || exit 64\n'
                    'cd "$PALS_FIXTURE_ROOT" || exit 1\n'
                    'printf "called\\n" >> listing-called\nexec /bin/cat listing.json\n')
    stub.chmod(0o700)

    start = int(time.time()) - 10
    date = datetime.fromtimestamp(start, timezone.utc)
    logs = []
    for sid, cwd in (("registered", root / "No project"), ("fallback", pointer.parent)):
        records = [
            (0, "session_meta", dict(id=sid, source="cli", cwd=str(cwd))),
            (0, "event_msg", dict(type="task_started")),
            (1, "turn_context", dict(model="gpt-6", cwd=str(cwd))),
            (1, "event_msg", dict(type="item_completed", item={"type": "UserMessage",
                                  "content": [{"type": "text", "text": "Check the draft."}]})),
            (2, "response_item", dict(type="message", role="assistant",
                                    content=[dict(type="output_text", text=REPLIES[sid])])),
        ]
        log = root / "codex" / (date.strftime("sessions/%Y/%m/%d/rollout-%Y-%m-%dT%H-%M-%S-") + sid + ".jsonl")
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text("".join(json.dumps(dict(timestamp=datetime.fromtimestamp(start + offset, timezone.utc).isoformat(),
                                               type=kind, payload=payload)) + "\n" for offset, kind, payload in records))
        os.utime(log, (start + 2, start + 2))
        logs.append(log)
    return start, logs, (*logs, pointer, transcript, listing, stub, settings, key)


def worker(root, mode):
    info = root.lstat()
    env = environment(root)
    require(root.is_absolute() and root.resolve() == root == Path.cwd() and mode in ("pointer", "combined")
            and info.st_uid == os.getuid() == os.geteuid() != 0
            and stat.S_ISDIR(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o700
            and all(os.environ.get(name) == value for name, value in env.items()))
    # The macOS Python launcher adds SDK and account-derived variables after env -i.
    os.environ.clear()
    os.environ.update(env)
    sys.path.insert(0, str(root / "app"))
    import agents
    import pals
    import server
    require(agents.PROJECTS == root / "claude/projects" and pals.DATA == root / "data"
            and agents.codex_folder() == root / "codex" and Path.home() == root / "home")
    read, listdir = Path.read_text, os.listdir
    make_server, refresh = server.make_server, server.refresh
    expected_port = json.loads((root / "data/settings.json").read_bytes())["port"]
    released = root / "release"
    count = 0

    def gated(name, read_original):
        poll = count
        held = not released.exists()
        if held:
            mark(root, f"entered-{name}", clock())
            try:
                wait_for(released.exists, clock() + 8)
            except TimeoutError:
                mark(root, "watchdog", True)
                raise
            mark(root, f"released-{name}", clock())
        value = read_original()
        mark(root, f"returned-{name}-{poll}", clock())
        return value

    def read_text(path, *args, **kwargs):
        if path == root / "working-copy/.git":
            return gated("pointer", lambda: read(path, *args, **kwargs))
        return read(path, *args, **kwargs)

    def list_projects(path):
        if path == agents.PROJECTS:
            return gated("directory", lambda: listdir(path))
        return listdir(path)

    def bind(host, port):
        require(host == "127.0.0.1" and port == expected_port)
        listener = make_server(host, port)
        mark(root, "bound", {"pid": os.getpid(), "address": listener.server_address})
        return listener

    def poll():
        nonlocal count
        count += 1
        mark(root, f"start-{count}", clock())
        refresh()
        mark(root, f"finish-{count}", clock())

    Path.read_text = read_text
    if mode == "combined":
        os.listdir = list_projects
    server.make_server, server.refresh = bind, poll
    sys.argv = ["pals", "serve"]
    pals.main()


class Job:
    def __init__(self, runner, root, script, mode):
        self.runner, self.root = runner, root
        label = "local.pals.mixed." + secrets.token_hex(12)
        self.domain = f"gui/{os.getuid()}"
        self.target = f"{self.domain}/{label}" if MAC else label + ".service"
        self.path = root / "job.plist" if MAC else Path.home() / ".config/systemd/user" / self.target
        self.wants = self.path.parent / "default.target.wants" / self.target
        self.file_id = None
        self.attempted = False
        self.pids = set()
        command = ["/usr/bin/env", "-i", *(f"{name}={value}" for name, value in environment(root).items()),
                   PYTHON, "-IB", str(script), "--worker", str(root), mode]
        if MAC:
            self.definition = plistlib.dumps(dict(Label=label, RunAtLoad=True, KeepAlive=False,
                ProgramArguments=command, WorkingDirectory=str(root),
                StandardOutPath="/dev/null", StandardErrorPath="/dev/null"))
        else:
            require(all(re.fullmatch(r"[a-zA-Z0-9/_.:=+-]+", arg) for arg in command))
            self.definition = (f"[Service]\nWorkingDirectory={root}\nExecStart={' '.join(command)}\n"
                               "Restart=no\nTimeoutStopSec=3\nStandardOutput=null\nStandardError=null\n"
                               "[Install]\nWantedBy=default.target\n").encode()

    def control(self, *args, deadline, check=True):
        base = ("/bin/launchctl",) if MAC else (self.runner.SYSTEMCTL, "--user")
        return self.runner.run(*base, *args, timeout=6, deadline=deadline, check=check)

    def status(self, deadline):
        if MAC:
            result = self.control("print", self.target, deadline=deadline, check=False)
            if result.returncode:
                require(b"Could not find service" in result.stderr)
                return None
            fields = {}
            for line in result.stdout.splitlines():
                match = re.fullmatch(rb"\t(path|state|pid) = (.+)", line)
                if match:
                    fields[match[1].decode()] = match[2].decode()
            require(fields.get("path") == str(self.path))
            pid = int(fields.get("pid", "0"))
            active = fields.get("state") == "running"
        else:
            result = self.control("show", "--all", "-p", "LoadState,ActiveState,FragmentPath,MainPID",
                                  self.target, deadline=deadline, check=False)
            fields = dict(line.split("=", 1) for line in result.stdout.decode().splitlines())
            if fields.get("LoadState") == "not-found":
                require(not fields["FragmentPath"] and fields["MainPID"] == "0")
                return None
            result.check_returncode()
            require(fields["FragmentPath"] == str(self.path))
            pid = int(fields["MainPID"])
            active = fields["ActiveState"] == "active"
        self.check_file()
        if pid > 0:
            self.pids.add(pid)
        return active, pid

    def check_file(self):
        info = self.path.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                and (info.st_dev, info.st_ino) == self.file_id
                and (not self.attempted or self.path.read_bytes() == self.definition))

    def start(self, deadline):
        require(self.status(deadline) is None and (MAC or not self.runner.present(self.wants)))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("xb") as file:
            info = os.fstat(file.fileno())
            self.file_id = info.st_dev, info.st_ino
            file.write(self.definition)
        self.attempted = True
        if MAC:
            self.control("bootstrap", self.domain, str(self.path), deadline=deadline)
        else:
            self.control("enable", self.target, deadline=deadline)
            self.control("start", "--no-block", self.target, deadline=deadline)

    def check_wants(self):
        info = self.wants.lstat()
        require(stat.S_ISLNK(info.st_mode) and info.st_uid == os.getuid()
                and self.wants.resolve(strict=True) == self.path)

    def check_running(self, port, bound, deadline):
        pid = bound["pid"]
        require(type(pid) is int and pid > 0 and bound["address"] == ["127.0.0.1", port]
                and self.status(deadline) == (True, pid))
        if MAC:
            listener = self.runner.run("/usr/sbin/lsof", "-nP", "-a", "-p", str(pid), "-iTCP",
                                       "-sTCP:LISTEN", "-Fn", deadline=deadline).stdout.splitlines()
            require(listener[0] == f"p{pid}".encode()
                    and [line for line in listener if line.startswith(b"n")] == [f"n127.0.0.1:{port}".encode()])
        else:
            self.check_wants()
            require(Path(f"/proc/{pid}").stat().st_uid == os.getuid() and self.runner.listening(pid, port))
        return pid

    def stop(self, port):
        self.root.joinpath("release").touch()
        deadline = time.monotonic() + 8
        status = self.status(deadline) if self.attempted else None
        if status is not None:
            if MAC:
                self.control("bootout", self.target, deadline=deadline)
            else:
                if self.runner.present(self.wants):
                    self.check_wants()
                failed = self.control("is-failed", "--quiet", self.target, deadline=deadline, check=False)
                if failed.returncode == 0:
                    self.control("reset-failed", self.target, deadline=deadline)
                self.control("disable", "--now", self.target, deadline=deadline)
        if self.file_id is not None:
            self.check_file()
            if not MAC and self.runner.present(self.wants):
                # enable can create the link before the user manager learns about it.
                require(status is None)
                self.check_wants()
                self.wants.unlink()
            self.path.unlink()
            if not MAC:
                self.control("daemon-reload", deadline=deadline)
        if self.attempted:
            require(self.status(deadline) is None)
        bound = marker(self.root, "bound")
        if bound is not None:
            self.pids.add(bound["pid"])
        while any(process_exists(pid) for pid in self.pids):
            self.runner.pause(deadline)
        require(self.runner.connect_result(port, deadline) == errno.ECONNREFUSED)


def process_exists(pid):
    require(type(pid) is int and pid > 0)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def fingerprint(path):
    return path.stat().st_mtime_ns, hashlib.sha256(path.read_bytes()).digest()


def json_response(body, root, key):
    value = json.loads(body)
    def inspect(node):
        if isinstance(node, dict):
            require(not (node.keys() & PRIVATE))
            for name, child in node.items():
                inspect(name)
                inspect(child)
        elif isinstance(node, list):
            for child in node:
                inspect(child)
        elif isinstance(node, str):
            require(root.name not in node and str(root) not in node and key not in node)
    inspect(value)
    return value


def history_rows(root):
    path = root / "data/history.jsonl"
    return [json.loads(line) for line in path.read_bytes().splitlines()] if path.exists() else []


def row_values(row):
    require(("folder" in row) == isinstance(row.get("folder"), str))
    return row["id"], row["project"], row["at"], row["seconds"], row.get("folder")


def observe(runner, job, combined, start, port, key, inputs, logs, deadline):
    root = job.root
    gates = ("pointer", "directory") if combined else ("pointer",)
    listing = root / "listing-called"
    mixed_rooms = {"registered": "No project", "fallback": "recoverable-project", "claude-desk": "garden"}
    held_rooms = {**mixed_rooms, "fallback": "No project"}
    if combined:
        del held_rooms["claude-desk"]

    def get(path, limit, status=200, token=key):
        left = min(limit, deadline) - clock()
        require(left > 0)
        content, body = runner.fetch(port, token, path, time.monotonic() + left, status=status)
        if status == 200:
            require(content == "application/json")
            return json_response(body, root, key)

    def frame(limit):
        value = get("state.json", limit)
        require("error" not in value)
        return value

    def view(state, rooms, limit, pending=False):
        require(not state["home"] and state.get("claudePending", False) is pending)
        desks = [(room["project"], desk) for room in state["rooms"] for desk in room["agents"]]
        require(len(state["rooms"]) == len(set(rooms.values())) and len(desks) == len(rooms)
                and {desk["id"]: room for room, desk in desks} == rooms)
        details = {}
        for sid, reply in REPLIES.items():
            detail = get(f"agent/{sid}.json", limit, status=200 if sid in rooms else 404)
            if sid in rooms:
                require(detail["id"] == sid and detail["message"] == reply)
                details[sid] = detail
        for _, desk in desks:
            if desk["id"] != "claude-desk":
                require((desk["state"], desk["since"]) == ("Working", start))
        return details

    def published(poll, previous, limit):
        began = wait_for(lambda: marker(root, f"start-{poll}"), limit)
        proof = min(limit, began + 5)
        finished = wait_for(lambda: marker(root, f"finish-{poll}"), proof)
        require(began <= finished and (poll == 1 or began >= marker(root, f"finish-{poll - 1}") + 10))
        state = frame(proof)
        now = state["now"]
        require(type(now) in (float, int) and previous < now < float("inf")
                and marker(root, f"start-{poll + 1}") is None)
        return state, began, proof

    startup = min(deadline, clock() + 12)
    bound = wait_for(lambda: marker(root, "bound"), startup)
    pid = job.check_running(port, bound, time.monotonic() + max(0, startup - clock()))
    first, began, proof = published(1, start, startup)
    first_details = view(first, held_rooms, proof, pending=combined)
    for endpoint in ("state.json", "agent/fallback.json"):
        get(endpoint, proof, status=404, token="wrong-key")
    elapsed = clock() - began
    require(clock() <= proof and not (root / "release").exists() and not (root / "watchdog").exists()
            and all(began <= marker(root, f"entered-{gate}") <= clock()
                    and marker(root, f"returned-{gate}-1") is None for gate in gates)
            and listing.exists() != combined and history_rows(root) == [])
    (root / "release").touch()

    before_two = marker(root, "finish-1") + 10
    for gate in gates:
        returned = wait_for(lambda: marker(root, f"returned-{gate}-1"), min(deadline, before_two))
        require(marker(root, f"released-{gate}") <= returned)
    require(frame(before_two) == first and view(first, held_rooms, before_two, pending=combined) == first_details
            and history_rows(root) == [] and marker(root, "start-2") is None)

    second, second_start, proof = published(2, first["now"], min(deadline, before_two + 5))
    view(second, mixed_rooms, proof)
    require(marker(root, "returned-pointer-2") >= second_start
            and listing.read_bytes() == b"called\n" * (1 if combined else 2)
            and job.check_running(port, bound, time.monotonic() + max(0, proof - clock())) == pid)
    recovered = second["now"]
    first_row, = history_rows(root)
    fallback = ("fallback", "No project", recovered, int(recovered - start), None)
    require(row_values(first_row) == fallback)
    require(all(fingerprint(path) == digest for path, digest in inputs.items()))
    for log in logs:
        log.unlink()
        del inputs[log]
    require(marker(root, "start-3") is None and clock() <= proof)

    third, _, proof = published(3, recovered, min(deadline, marker(root, "finish-2") + 15))
    view(third, {"claude-desk": "garden"}, proof)
    ended = third["now"]
    rows = history_rows(root)
    require(rows[0] == first_row and sorted(map(row_values, rows)) == [
        fallback,
        ("fallback", "recoverable-project", ended, int(ended - recovered), str(root / "recoverable-project")),
        ("registered", "No project", ended, int(ended - start), str(root / "No project")),
    ] and not (root / "watchdog").exists() and not any(path.exists() for path in logs)
        and clock() <= proof)
    return elapsed


def replay(runner, archive, script, combined):
    root = Path(tempfile.mkdtemp(prefix="pals-mixed-", dir=None if MAC else Path.home())).resolve()
    phase = time.monotonic() + 46
    inputs = {}
    job = None
    try:
        port = runner.free_port()
        stage_source(archive, root / "app", runner.PREFIX)
        start, logs, paths = seed(root, port)
        inputs = {path: fingerprint(path) for path in paths}
        worker_path = root / "worker.py"
        worker_path.write_bytes(script)
        inputs[worker_path] = fingerprint(worker_path)
        key = (root / "data/key").read_text()
        mode = "combined" if combined else "pointer"
        job = Job(runner, root, worker_path, mode)
        job.start(phase)
        proof = observe(runner, job, combined, start, port, key, inputs, logs,
                        clock() + runner.remaining(phase, 46))
    finally:
        runner.interrupt_deferred = True
        try:
            # Keep the job's source and definition available if removal could not be proved.
            if job is not None:
                job.stop(port)
            try:
                require(all(fingerprint(path) == digest for path, digest in inputs.items()))
            finally:
                shutil.rmtree(root)
        finally:
            runner.interrupt_deferred = False
    runner.check_interruption()
    return proof


def cases(runner, archive, script, sha):
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as source:
        require(re.fullmatch(r"[a-f0-9]{40}", sha) and source.pax_headers.get("comment") == sha)
    for combined, label in ((False, "pointer"), (True, "combined")):
        try:
            elapsed = replay(runner, archive, script, combined)
        except BaseException:
            print(f"fail {label}", flush=True)
            raise
        print(f"pass {label} {elapsed:.3f}s", flush=True)


def mixed(runner, sha, archive_digest):
    require(sys.platform == "linux" and os.getuid() == os.geteuid() != 0)
    archive = (Path.home() / "source.tar.gz").read_bytes()
    require(hashlib.sha256(archive).hexdigest() == archive_digest)
    cases(runner, archive, Path(__file__).read_bytes(), sha)


def launchd(sha):
    require(MAC and os.getuid() == os.geteuid() != 0 and re.fullmatch(r"[a-f0-9]{40}", sha))
    here = Path(__file__).resolve()
    cwd = here.parents[1]
    helper = importlib.util.spec_from_file_location("login_fixture", here.with_name("check_linux_install.py"))
    runner = importlib.util.module_from_spec(helper)
    sys.modules[helper.name] = runner
    helper.loader.exec_module(runner)
    for sig in runner.SIGNALS:
        signal.signal(sig, runner.interrupt)
    signal.signal(signal.SIGALRM, runner.request_timeout)
    require(runner.run("git", "rev-parse", "HEAD", cwd=cwd).stdout == sha.encode() + b"\n"
            and not runner.run("git", "status", "--porcelain", "--untracked-files=no", cwd=cwd).stdout)
    archive = runner.run("git", "archive", "--format=tar.gz", f"--prefix={runner.PREFIX}", sha, cwd=cwd).stdout
    script = runner.run("git", "show", f"{sha}:_tools/check_mixed_startup.py", cwd=cwd).stdout
    print(f"HEAD {sha}", flush=True)
    cases(runner, archive, script, sha)


if __name__ == "__main__":
    try:
        if len(sys.argv) == 3 and sys.argv[1] == "--launchd":
            launchd(sys.argv[2])
        elif len(sys.argv) == 4 and sys.argv[1] == "--worker":
            worker(Path(sys.argv[2]), sys.argv[3])
        else:
            raise RuntimeError
    except BaseException:
        print("fail mixed startup", flush=True)
        sys.exit(1)
