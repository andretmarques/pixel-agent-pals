import copy
import ctypes
import hashlib
import json
import os
import re
import stat
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path

import macos_install_helpers as r

require = r.require
FINAL_LISTING = "listing-final.json"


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
        files = r.seed_claude(stage)
        row, = json.loads(files.pop(staged / "listing.json"))
        row["cwd"] = str(run.home / "garden")
        listing = staged / FINAL_LISTING
        files[listing] = json.dumps([row]).encode()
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


UPGRADE_REVISIONS = (
    ("b98b20bf037607774d95cd2af4aa31d48f885b33", "dc310b7561ee1090afbbdd3f552f7f229c19532021a32133022c383be5781cfd"),
    ("f2fc1eb226836f0b0a8a01c7266418c9823e2182", "00fca2a91bfdfe242ec5e1b53272259ac8a70342c5ad1b76656fad59b5bb2155"),
)
UPGRADE_INSTALLER = "33f7b1de391744d4b4a90349b931d71f42b0a873af58d800fa11f00dace8a812"


def archives(run, runtime):
    pin = runtime.pin
    require(pin(run.home, stat.S_ISDIR) == run.home_pin and pin(run.root, stat.S_ISDIR) == run.scratch)
    git = runtime.git
    shallow = git("rev-parse", "--is-shallow-repository").strip()
    require(shallow in (b"true", b"false"))
    if shallow == b"true":
        repo = run.root / "upgrade.git"
        repo.mkdir(mode=0o700)
        env = dict(runtime.SYSTEM, HOME=str(repo), GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0")

        def command(*args, timeout=15):
            result = runtime.invoke("/usr/bin/git", *args, cwd=repo, env=env, timeout=timeout)
            require(result.returncode == 0)
            return result

        command("init", "--bare")
        result = command("fetch", "--no-tags", "--no-recurse-submodules", "--depth=1",
                         f"https://github.com/{runtime.REPO}.git", *(sha for sha, _ in UPGRADE_REVISIONS), timeout=60)
        require(len(result.stdout) + len(result.stderr) <= 8192)

        def git(*args):
            return command("-C", str(repo), *args).stdout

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
        payload = runtime.archive_payload(view.archive)
        require("." in payload and all(payload.get(name, (0, None))[1]
                for name in ("pals.py", "web/studio.js", "agents.py")))
        require(hashlib.sha256(payload["agents.py"][1]).hexdigest() == expected)
        installer = r.archive_member(view.archive, "install.sh")
        require(hashlib.sha256(installer).hexdigest() == UPGRADE_INSTALLER)
        with view.script.open("xb") as file:
            file.write(installer)
        view.installer_pins = view.archive_inputs()
        require(view.installer_pins[0][4] == body and view.installer_pins[1][4] == installer)
        view.sources = {case: parts[:2] + (view.installer_pins,) + parts[3:] for case, parts in run.sources.items()}
        views.append(view)
    return tuple(views)


def health(view, calls):
    deadline = time.monotonic() + 25
    while True:
        frame = view.sample(deadline, None)
        if frame["now"] is not None:
            require(r.desk_matches(frame, *view.cases))
            break
        require(not frame["rooms"])
        r.pause(deadline)
    view.replies(deadline, view.cases)
    require(view.listings() > calls)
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
            require(all(view.inputs() == view.sources for view in (run, first, second)))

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
                runtime.absent(run.home, run.data / "app.new")
                calls = view.listings()
                if view is first:
                    require(runtime.label_absent(run.home, domain))
                    runtime.destinations(run.home, prepared=True)
                check_inputs()
                if view is first:
                    args = ("--local", "--port", str(port))
                else:
                    require(first.identity() == first.original)
                    args = ()
                result = runtime.invoke("/bin/sh", str(view.script), *args, env=env, cwd=run.root, timeout=90)
                require(result.returncode == 0)
                runtime.discovery(result.stdout, [b"It shows your Claude Code agents and Codex sessions."])
                runtime.pin(view.data / "settings.json", stat.S_ISREG)
                key_pin = runtime.pin(view.data / "key", stat.S_ISREG)
                require(stat.S_IMODE(key_pin[3]) == 0o600 and re.fullmatch(rb"[A-Za-z0-9_-]{22}", key_pin[4]))
                saved = r.saved_link(result.stdout)
                require(saved[0] == port and (view is first or saved == (first.port, first.key)))
                view.port, view.key = saved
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
                    deadline = time.monotonic() + 15
                    while not old_gone(first, deadline):
                        r.pause(deadline)
                    require(second.identity() == second.original)
                print(f"upgrade revision {view.sha} installed agents.py sha256 {installed}", flush=True)
                health(view, calls)
                require(view.identity() == view.original)
                check_inputs()
        with r.stage("upgrade cleanup"):
            require(old_gone(first))
            check_inputs()
            second.call("uninstall")
            second.cleanup()
            require(old_gone(first))
            check_inputs()
