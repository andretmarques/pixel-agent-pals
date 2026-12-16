import copy
import ctypes
import hashlib
import os
import re
import runpy
import signal
import stat
import struct
import subprocess
import tempfile
import time
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path
from select import select

import macos_install_helpers as r

require = r.require
FINAL_LISTING = "listing-final.json"
SCAN_SNAPLEN = 4096


def spawn(args, env, cwd, terminal):
    options = dict(env=env, cwd=cwd, stdin=subprocess.DEVNULL, stderr=subprocess.PIPE, start_new_session=True)
    if not terminal:
        return subprocess.Popen(args, stdout=subprocess.PIPE, **options)
    master, slave = os.openpty()
    try:
        try:
            require(os.isatty(slave))
            output = os.fdopen(master, "rb")
        except BaseException:
            os.close(master)
            raise
        try:
            child = subprocess.Popen(args, stdout=slave, **options)
        except BaseException:
            output.close()
            raise
        child.stdout = output
        return child
    finally:
        os.close(slave)


def graphical_app(run, runtime, *, running=False) -> str:
    with r.stage("graphical console"):
        uid = os.getuid()
        console = runtime.info(Path("/dev/console"))
        require(uid > 0 and console is not None and console.st_uid == uid)
        require(not any(name in os.environ for name in ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY")))
        script = """
ObjC.import('AppKit')
const url = $.NSWorkspace.sharedWorkspace.URLForApplicationToOpenURL($.NSURL.URLWithString('http://localhost/'))
const bundle = $.NSBundle.bundleWithURL(url)
const identifier = ObjC.unwrap(bundle.bundleIdentifier)
if (!identifier || ObjC.unwrap(bundle.objectForInfoDictionaryKey('LSUIElement')) ||
    ObjC.unwrap(bundle.objectForInfoDictionaryKey('LSBackgroundOnly'))) throw Error()
"""
        if running:
            script += """
const apps = $.NSRunningApplication.runningApplicationsWithBundleIdentifier(identifier)
let regular = false
for (let i = 0; i < apps.count; i++) {
    const policy = apps.objectAtIndex(i).activationPolicy
    if (policy === 0 || policy === "0") regular = true
}
if (!regular) throw Error()
"""
        result = runtime.probe("/usr/bin/osascript", "-l", "JavaScript", "-e", script + "\nidentifier",
                               env=runtime.child_env(run.home), cwd=run.root, timeout=6)
        require(result.returncode == 0 and not result.stderr
                and re.fullmatch(rb"[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\n", result.stdout))
        return result.stdout[:-1].decode("ascii")


def check_scan(packet: bytes, port: int, key: str) -> None:
    # Expect one little-endian pcap record from lo0 with DLT_NULL framing.
    # The minimum is 24 bytes for pcap, 16 for the record, 4 for DLT_NULL and 20 each for IPv4 and TCP.
    require(84 <= len(packet) <= 40 + SCAN_SNAPLEN)
    require(packet[:8] == b"\xd4\xc3\xb2\xa1\x02\x00\x04\x00")
    require(struct.unpack_from("<II", packet, 16) == (SCAN_SNAPLEN, 0))
    micros, captured, original = struct.unpack_from("<III", packet, 28)
    require(micros < 1_000_000 and captured == original == len(packet) - 40)
    require(packet[40:44] == b"\x02\x00\x00\x00")
    ip = packet[44:]
    ip_header = (ip[0] & 15) * 4
    ip_length, _, fragments = struct.unpack_from("!HHH", ip, 2)
    require(ip[0] >> 4 == 4 and 20 <= ip_header <= len(ip) - 20 and ip_length == len(ip))
    require(fragments & 0xbfff == 0 and ip[9] == 6 and ip[12:20] == b"\x7f\x00\x00\x01" * 2)
    tcp = ip[ip_header:]
    tcp_header = (tcp[12] >> 4) * 4
    require(20 <= tcp_header <= len(tcp) and struct.unpack_from("!H", tcp, 2)[0] == port)

    head, end, _ = tcp[tcp_header:].partition(b"\r\n\r\n")
    line, *headers = head.split(b"\r\n")
    require(end and line == f"GET /{key}/scan HTTP/1.1".encode("ascii"))
    fields = {}
    for header in headers:
        match = re.fullmatch(rb"([!#$%&'*+.^_`|~0-9A-Za-z-]+):([\t\x20-\x7e\x80-\xff]*)", header)
        require(match)
        fields.setdefault(match[1].lower(), []).append(match[2].strip(b" \t"))
    require(fields.get(b"host") == [f"localhost:{port}".encode("ascii")])
    agents = fields.get(b"user-agent", ())
    require(len(agents) == 1 and agents[0].startswith(b"Mozilla/5.0 "))


@contextmanager
def opener(run, runtime):
    browser = graphical_app(run, runtime)
    child = None
    protected = True
    pending = None

    def interrupt(sig, frame):
        nonlocal pending
        if protected:
            pending = pending or (sig, frame)
        else:
            runtime.interrupt(sig, frame)

    # Record signals while taking or releasing ownership of the observer.
    with ExitStack() as handlers:
        for sig in (*r.SIGNALS, signal.SIGALRM):
            handlers.callback(signal.signal, sig, signal.getsignal(sig))
            signal.signal(sig, interrupt)
        try:
            with r.stage("scan observer"):
                require(type(run.port) is int and 1024 <= run.port <= 65535)
                require(signal.getsignal(signal.SIGCHLD) == signal.SIG_DFL)
                # Byte 27 of the TCP payload follows "GET /" and the 22-byte key.
                filter_expression = (
                    "ip and tcp and src host 127.0.0.1 and dst host 127.0.0.1"
                    f" and dst port {run.port}"
                    " and tcp[((tcp[12]&0xf0)>>2):4] = 0x47455420"
                    " and tcp[((tcp[12]&0xf0)>>2)+27:4] = 0x2f736361"
                )
                args = ("/usr/bin/sudo", "-n", "/usr/sbin/tcpdump", "-Z", os.environ["USER"],
                        "-i", "lo0", "-p", "-nn", "-s", str(SCAN_SNAPLEN), "-U", "-c", "1", "-w", "-",
                        filter_expression)
                deadline = time.monotonic() + 5
                child = subprocess.Popen(args, env=runtime.SYSTEM, cwd=run.root, stdin=subprocess.DEVNULL,
                                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True, bufsize=0)
                protected = False
                if pending:
                    runtime.interrupt(*pending)
                diagnostics = b""
                while not re.search(rb"(?m)^tcpdump: listening on lo0,[^\n]*\n", diagnostics):
                    ready, _, _ = select([child.stderr], [], [], r.remaining(deadline, 5))
                    require(ready)
                    chunk = child.stderr.read(4096)
                    require(chunk and len(diagnostics) + len(chunk) <= 8192)
                    diagnostics += chunk
                r.remaining(deadline, 5)
                require(child.poll() is None)
            yield
            with r.stage("browser scan"):
                packet, _ = child.communicate(timeout=15)
                require(child.returncode == 0)
                check_scan(packet, run.port, run.key)
                require(graphical_app(run, runtime, running=True) == browser)
                print("browser " + browser, flush=True)
        finally:
            protected = True
            if child is not None:
                with r.stage("scan observer retirement"), closing(child.stdout), closing(child.stderr):
                    deadline = time.monotonic() + 5
                    try:
                        if child.poll() is None:
                            child.terminate()
                    finally:
                        try:
                            require(child.wait(timeout=r.remaining(deadline, 5)) == child.returncode
                                    and child.returncode is not None)
                        except (subprocess.TimeoutExpired, TimeoutError):
                            # The unreaped session leader still reserves this group ID.
                            require(child.pid > 1 and child.returncode is None)
                            runtime.stop_command(child)
                        else:
                            runtime.group_absent(child.pid, deadline)
    if pending:
        runtime.interrupt(*pending)


def fingerprint(meta, value):
    return meta.st_dev, meta.st_ino, meta.st_uid, meta.st_mode, value


def pinned_dir(stack, pin, path, expected, *, parent=None):
    fd = os.open(path if parent is None else path.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    stack.callback(os.close, fd)
    require(fingerprint(os.fstat(fd), None) == expected == pin(path, stat.S_ISDIR))
    return fd


def rename_exclusive(src_fd, dst_fd, name):
    rename = ctypes.CDLL(None, use_errno=True).renameatx_np
    rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    rename.restype = ctypes.c_int
    leaf = os.fsencode(name)
    if rename(src_fd, leaf, dst_fd, leaf, 0x00000004):  # RENAME_EXCL
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def prepare_defaults(run, pin):
    codex = run.root / ".codex"
    claude = run.root / ".claude"
    projects = claude / "projects"
    with ExitStack() as stack:
        home_fd = pinned_dir(stack, pin, run.home, run.home_pin)
        scratch_fd = pinned_dir(stack, pin, run.root, run.scratch, parent=home_fd)
        require(run.home_pin[0] == run.scratch[0])

        def create_dir(path, parent):
            os.mkdir(path.name, mode=0o700, dir_fd=parent)
            original = pin(path, stat.S_ISDIR)
            fd = pinned_dir(stack, pin, path, original, parent=parent)
            require(stat.S_IMODE(original[3]) == 0o700 and not os.listdir(fd))
            return original, fd

        def publish(path, original):
            require(pin(run.home, stat.S_ISDIR) == run.home_pin and pin(run.root, stat.S_ISDIR) == run.scratch
                    and pin(path, stat.S_ISDIR) == original)
            rename_exclusive(scratch_fd, home_fd, path.name)
            return pinned_dir(stack, pin, run.home / path.name, original, parent=home_fd)

        codex_pin, codex_fd = create_dir(codex, scratch_fd)
        run.empty = {".": codex_pin}
        if run.mixed:
            claude_pin, claude_fd = create_dir(claude, scratch_fd)
            projects_pin, projects_fd = create_dir(projects, claude_fd)
            require(pin(run.root, stat.S_ISDIR) == run.scratch and pin(codex, stat.S_ISDIR) == codex_pin
                    and pin(claude, stat.S_ISDIR) == claude_pin and pin(projects, stat.S_ISDIR) == projects_pin
                    and os.listdir(claude_fd) == ["projects"] and not os.listdir(projects_fd) and not os.listdir(codex_fd))
            flags = os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW
            listing = os.open("listing.json", flags, 0o600, dir_fd=claude_fd)
            stack.callback(os.close, listing)
            listing_meta = os.fstat(listing)
            require(listing_meta.st_mode == stat.S_IFREG | 0o600 and os.write(listing, b"[]") == 2)
            listing_pin = fingerprint(listing_meta, b"[]")
            run.claude_empty = {".": claude_pin, "projects": projects_pin, "listing.json": listing_pin}

        def check_staged_claude():
            meta = os.stat("listing.json", dir_fd=claude_fd, follow_symlinks=False)
            require(pin(claude, stat.S_ISDIR) == claude_pin and pin(projects, stat.S_ISDIR) == projects_pin
                    and set(os.listdir(claude_fd)) == {"listing.json", "projects"} and not os.listdir(projects_fd)
                    and meta.st_nlink == 1 and fingerprint(meta, os.pread(listing, 3, 0)) == listing_pin)

        if run.mixed:
            check_staged_claude()
        require(not os.listdir(codex_fd))
        final_codex = publish(codex, codex_pin)
        require(not os.listdir(final_codex))
        run.empty_codex()
        if run.mixed:
            check_staged_claude()
            final_claude = publish(claude, claude_pin)
            final_projects = pinned_dir(stack, pin, run.home / ".claude/projects", projects_pin, parent=final_claude)
            require(set(os.listdir(final_claude)) == {"listing.json", "projects"} and not os.listdir(final_projects))
            run.empty_claude()
            run.empty_codex()


def publish_entry(pin, tree, parents, source, destination, kind, expected):
    def check_parents():
        for path, (fd, original) in parents.items():
            require(fingerprint(os.fstat(fd), None) == pin(path, stat.S_ISDIR) == original)

    def check_entry(path, fd):
        value = tree(path) if kind == stat.S_ISDIR else pin(path, kind)
        meta = os.stat(path.name, dir_fd=fd, follow_symlinks=False)
        root = value["."] if kind == stat.S_ISDIR else value
        require(value == expected and fingerprint(meta, root[4]) == root)

    src_fd, dst_fd = parents[source.parent][0], parents[destination.parent][0]
    check_parents()
    check_entry(source, src_fd)
    require(destination.name not in os.listdir(dst_fd))
    rename_exclusive(src_fd, dst_fd, source.name)
    check_parents()
    check_entry(destination, dst_fd)


def publish_codex(run, pin):
    source = run.home / ".codex"
    files = {path.relative_to(source): body for path, body in r.codex_inputs(run.home).items()}
    with ExitStack() as cleanup, ExitStack() as stack:
        home_fd = pinned_dir(stack, pin, run.home, run.home_pin)
        scratch_fd = pinned_dir(stack, pin, run.root, run.scratch, parent=home_fd)
        fd = pinned_dir(stack, pin, source, run.empty["."], parent=home_fd)
        stage = Path(cleanup.enter_context(tempfile.TemporaryDirectory(dir=run.root)))
        stage_pin = pin(stage, stat.S_ISDIR)
        stage_fd = pinned_dir(stack, pin, stage, stage_pin, parent=scratch_fd)
        require(not os.listdir(fd))
        for path in files:
            (stage / path).parent.mkdir(parents=True, exist_ok=True)
        r.write_inputs({stage / path: body for path, body in files.items()})
        index, sessions = stage / "session_index.jsonl", stage / "sessions"
        entries = ((index, stat.S_ISREG, pin(index, stat.S_ISREG)),
                   (sessions, stat.S_ISDIR, run.fixture_tree(sessions)))
        os.mkdir("harbor", dir_fd=home_fd)
        require(not os.listdir(fd))
        if run.mixed:
            require(run.inputs(run.cases[:1]) == run.sources)
        parents = {run.home: (home_fd, run.home_pin), run.root: (scratch_fd, run.scratch),
                   source: (fd, run.empty["."]), stage: (stage_fd, stage_pin)}
        for path, kind, original in entries:
            publish_entry(pin, run.fixture_tree, parents, path, source / path.name, kind, original)
    return files


def publish_claude(run, pin):
    source = run.claude_root
    projects = source / "projects"
    with ExitStack() as cleanup, ExitStack() as stack:
        home_fd = pinned_dir(stack, pin, run.home, run.home_pin)
        scratch_fd = pinned_dir(stack, pin, run.root, run.scratch, parent=home_fd)
        fd = pinned_dir(stack, pin, source, run.claude_empty["."], parent=home_fd)
        project_fd = pinned_dir(stack, pin, projects, run.claude_empty["projects"], parent=fd)
        run.empty_claude()
        run.empty_codex()
        stage = Path(cleanup.enter_context(tempfile.TemporaryDirectory(dir=run.root)))
        stage_pin = pin(stage, stat.S_ISDIR)
        stage_fd = pinned_dir(stack, pin, stage, stage_pin, parent=scratch_fd)
        staged = stage / ".claude"
        staged_projects = staged / "projects"
        staged.mkdir()
        staged_pin = pin(staged, stat.S_ISDIR)
        staged_fd = pinned_dir(stack, pin, staged, staged_pin, parent=stage_fd)
        staged_projects.mkdir()
        staged_projects_pin = pin(staged_projects, stat.S_ISDIR)
        staged_projects_fd = pinned_dir(stack, pin, staged_projects, staged_projects_pin, parent=staged_fd)
        listing = staged / FINAL_LISTING
        files = r.claude_inputs(run.home, listing)
        log, _ = files
        log.parent.mkdir()
        r.write_inputs({log: files[log]})
        with listing.open("xb") as file:
            file.write(files[listing])
        empty = run.claude_empty["listing.json"]
        transcript = staged_projects / "invented"
        transcript_pin, listing_pin = run.fixture_tree(transcript), pin(listing, stat.S_ISREG)
        os.mkdir("garden", dir_fd=home_fd)
        run.empty_claude()
        require(not os.listdir(project_fd))
        run.empty_codex()
        parents = {run.home: (home_fd, run.home_pin), run.root: (scratch_fd, run.scratch),
                   source: (fd, run.claude_empty["."]), projects: (project_fd, run.claude_empty["projects"]),
                   stage: (stage_fd, stage_pin), staged: (staged_fd, staged_pin),
                   staged_projects: (staged_projects_fd, staged_projects_pin)}
        publish_entry(pin, run.fixture_tree, parents, transcript, projects / transcript.name, stat.S_ISDIR, transcript_pin)
        require(pin(source / "listing.json", stat.S_ISREG) == empty)
        publish_entry(pin, run.fixture_tree, parents, listing, source / FINAL_LISTING, stat.S_ISREG, listing_pin)
        require(pin(source / "listing.json", stat.S_ISREG) == empty)
        files[staged / "listing.json"] = empty[4]
    return {path.relative_to(staged): body for path, body in files.items()}


archive_checks = runpy.run_path(str(Path(__file__).with_name("check_install_archives.py")),
                                init_globals={"r": r})
UPGRADE_REVISIONS = archive_checks["UPGRADE_REVISIONS"]
UPGRADE_INSTALLER = archive_checks["UPGRADE_INSTALLER"]


def archives(run, runtime):
    pin = runtime.pin
    require(pin(run.home, stat.S_ISDIR) == run.home_pin and pin(run.root, stat.S_ISDIR) == run.scratch)
    git = archive_checks["archive_git"](run.root, runtime.git, runtime.invoke, runtime.SYSTEM,
                                        runtime.REPO, UPGRADE_REVISIONS)
    views = []
    for index, (sha, expected) in enumerate(UPGRADE_REVISIONS, 1):
        require(git("rev-parse", f"{sha}^{{commit}}").strip() == sha.encode())
        body = git("archive", "--format=tar.gz", f"--prefix={r.PREFIX}", sha)
        require(pin(run.home, stat.S_ISDIR) == run.home_pin and pin(run.root, stat.S_ISDIR) == run.scratch)
        view = copy.copy(run)
        view.sha, view.digest = sha, hashlib.sha256(body).hexdigest()
        view.archive = run.root / f"upgrade-{index}.tar.gz"
        view.script = run.root / f"upgrade-{index}.sh"
        with view.archive.open("xb") as file:
            file.write(body)
        payload = archive_checks["validated_payload"](view.archive, expected, UPGRADE_INSTALLER)
        installer = payload["install.sh"][1]
        with view.script.open("xb") as file:
            file.write(installer)
        view.installer_pins = view.archive_inputs()
        require(view.installer_pins[0][4] == body and view.installer_pins[1][4] == installer)
        views.append(view)
    return tuple(views)


def health(view, calls, deadline):
    while True:
        frame = view.sample(deadline, None)
        if frame["now"] is not None:
            require(r.desk_matches(frame, *view.cases))
            break
        require(not frame["rooms"])
        r.pause(deadline)
    view.replies(deadline, view.cases)
    require(view.listings(view.original[2], since=calls) > 0)
    view.denials(time.monotonic() + 10)


def old_gone(first, deadline=None):
    process = first.process(first.original[2], deadline)
    if process.returncode == 1 and not process.stdout and not process.stderr:
        return True
    require(process.returncode == 0 and not process.stderr and
            process.stdout.decode().strip() == first.original[3])
    return False


def upgrade(run, runtime):
    with r.stage("upgrade"):
        first, second = archives(run, runtime)
        surviving = {path: value for path, value in run.original[0].items()
                     if stat.S_ISDIR(value[3]) and path != run.data}

        def check_inputs():
            require(all(runtime.pin(path, stat.S_ISDIR) == value for path, value in surviving.items()))
            require(run.inputs() == run.sources)
            require(all(view.archive_inputs() == view.installer_pins for view in (first, second)))
            runtime.absent(run.home, run.data / "app.new")

        def handoff(active):
            require(active.identity() == active.original)
            if active is second:
                require(active.inputs() == active.sources)
            check_inputs()

        port = r.free_port()
        require(port != 7257)
        for view, (_, expected), label in zip((first, second), UPGRADE_REVISIONS, ("first", "replacement")):
            with r.stage(f"upgrade {label}"):
                runtime.clean_env(os.environ, run.home)
                require(os.environ["PATH"] == run.original_path)
                env = view.environment("install")
                domain = runtime.domain_status(run.home)
                runtime.absent(run.home, run.home / ".curlrc")
                runtime.absent(run.home, run.home / ".config/curlrc")
                calls = view.listings()
                if view is first:
                    require(runtime.label_absent(run.home, domain))
                    runtime.destinations(run.home, prepared=True)
                view.port = port
                if view is first:
                    check_inputs()
                    health_deadline = view.install_archive(env, "--local", "--port", str(port))
                else:
                    handoff(first)
                    health_deadline = view.install_archive(env, expected_key=first.key)
                check_inputs()
                view.original = view.identity()
                installed = hashlib.sha256(view.original[1]["agents.py"][4]).hexdigest()
                require(installed == expected)
                if view is first:
                    older_digest = installed
                else:
                    before, after = first.original[0], second.original[0]
                    persistent = [path for path, value in before.items() if stat.S_ISDIR(value[3])]
                    persistent.extend((view.data / "key", view.data / "settings.json"))
                    require(all(before[path] == after[path] for path in persistent))
                    require(installed != older_digest and first.original[2] != second.original[2])
                health(view, calls, health_deadline)
                print(f"upgrade revision {view.sha} installed agents.py sha256 {installed}", flush=True)
                require(view.identity() == view.original)
                if view is second:
                    deadline = time.monotonic() + 15
                    while not old_gone(first, deadline):
                        r.pause(deadline)
                    require(second.identity() == second.original)
                check_inputs()
        with r.stage("upgrade cleanup"):
            require(old_gone(first))
            check_inputs()
            second.call("uninstall", preflight=handoff)
            second.cleanup()
            require(old_gone(first))
            check_inputs()
