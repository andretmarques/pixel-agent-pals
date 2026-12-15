import json
import os
import stat
import tempfile
from contextlib import ExitStack
from pathlib import Path

import macos_install_helpers as r

require = r.require


def fingerprint(meta, value):
    return meta.st_dev, meta.st_ino, meta.st_uid, meta.st_mode, value


def pinned_dir(stack, pin, path, expected, *, parent=None):
    fd = os.open(path if parent is None else path.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    stack.callback(os.close, fd)
    require(fingerprint(os.fstat(fd), None) == expected == pin(path, stat.S_ISDIR))
    return fd


def prepare_mixed_claude(run, pin):
    source = run.claude_root
    projects = source / "projects"
    source.mkdir(mode=0o700)
    top = pin(source, stat.S_ISDIR)
    with ExitStack() as stack:
        fd = pinned_dir(stack, pin, source, top)
        require(stat.S_IMODE(top[3]) == 0o700 and not os.listdir(fd))
        os.mkdir("projects", mode=0o700, dir_fd=fd)
        nested = pin(projects, stat.S_ISDIR)
        project_fd = pinned_dir(stack, pin, projects, nested, parent=fd)
        require(stat.S_IMODE(nested[3]) == 0o700 and os.listdir(fd) == ["projects"] and not os.listdir(project_fd))
        run.empty_codex()
        require(pin(source, stat.S_ISDIR) == top and pin(projects, stat.S_ISDIR) == nested)
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW
        listing = os.open("listing.json", flags, 0o600, dir_fd=fd)
        stack.callback(os.close, listing)
        require(os.write(listing, b"[]") == 2)
        run.claude_empty = {".": top, "projects": nested, "listing.json": fingerprint(os.fstat(listing), b"[]")}
        run.empty_claude()


def publish_codex(run, pin):
    source = run.home / ".codex"
    expected = run.empty["."]
    require(pin(run.root, stat.S_ISDIR) == run.scratch)
    files = {path.relative_to(source): body for path, body in r.codex_inputs(run.home).items()}
    with ExitStack() as stack:
        fd = pinned_dir(stack, pin, source, expected)
        require(not os.listdir(fd))
        stage = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=run.root)))
        for path in files:
            (stage / path).parent.mkdir(parents=True, exist_ok=True)
        r.write_inputs({stage / path: body for path, body in files.items()})
        (run.home / "harbor").mkdir()
        require(not os.listdir(fd))
        # Publish the index first, then the whole sessions tree in one rename.
        for name in dict.fromkeys(path.parts[0] for path in files):
            require(pin(source, stat.S_ISDIR) == expected and name not in os.listdir(fd))
            os.rename(stage / name, name, dst_dir_fd=fd)
    return files


def publish_claude(run, pin):
    source = run.claude_root
    projects = source / "projects"
    with ExitStack() as stack:
        fd = pinned_dir(stack, pin, source, run.claude_empty["."])
        project_fd = pinned_dir(stack, pin, projects, run.claude_empty["projects"], parent=fd)
        run.empty_claude()
        run.empty_codex()
        stage = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=run.root)))
        staged = stage / ".claude"
        (staged / "projects").mkdir(parents=True)
        files = r.seed_claude(stage)
        listing = staged / "listing.json"
        row, = json.loads(files[listing])
        row["cwd"] = str(run.home / "garden")
        files[listing] = json.dumps([row]).encode()
        r.write_inputs({listing: files[listing]})
        (run.home / "garden").mkdir()
        run.empty_claude()
        require(not os.listdir(project_fd))
        run.empty_codex()
        os.rename(staged / "projects/invented", "invented", dst_dir_fd=project_fd)
        require(pin(source, stat.S_ISDIR) == run.claude_empty["."]
                and pin(projects, stat.S_ISDIR) == run.claude_empty["projects"]
                and pin(source / "listing.json", stat.S_ISREG) == run.claude_empty["listing.json"])
        os.rename(listing, "listing.json", dst_dir_fd=fd)
    return {path.relative_to(staged): body for path, body in files.items()}
