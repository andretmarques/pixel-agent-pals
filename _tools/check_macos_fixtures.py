import ctypes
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
