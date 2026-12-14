"""Private, short-lived reports of direct launches between Claude Code and Codex."""
import errno
import fcntl
import os
import re
import stat
import tempfile
import time
from contextlib import contextmanager, suppress

FILE = "helpers.txt"
LIMIT = 65536
UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
ENDPOINT = rf"(claude|codex):({UUID})"
LINE = re.compile(rf"([0-9]{{1,12}}) ({ENDPOINT}) ({ENDPOINT})\n")


def _parse(line):
    match = LINE.fullmatch(line)
    if match:
        stamp, parent, p_tool, p_id, child, c_tool, c_id = match.groups()
        if p_tool != c_tool and p_id != c_id:
            return int(stamp), (parent, child)
    raise ValueError("invalid helper report")


def _read(path, now, lifetime):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    except FileNotFoundError:
        return {}
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(errno.EINVAL, "helper store is not a regular file")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            raw = stream.read(LIMIT + 1)
    finally:
        os.close(fd)
    if len(raw) > LIMIT:
        raise ValueError("helper store is too large")
    now = int(time.time() if now is None else now)
    live = {}
    for line in raw.decode("ascii").splitlines(keepends=True):
        stamp, pair = _parse(line)
        if stamp > now:
            raise ValueError("helper report is in the future")
        if now - stamp <= lifetime:
            live[pair] = max(stamp, live.get(pair, stamp))
    return live


def reports(data, now, lifetime):
    try:
        return _read(data / FILE, now, lifetime)
    except (OSError, ValueError):
        return {}


@contextmanager
def lock(data):
    fd = os.open(data, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        if not os.path.samestat(os.fstat(fd), data.stat()):
            raise FileNotFoundError(data)
        yield
    finally:
        os.close(fd)


def report(data, parent, child, now, lifetime, installed_entry=None):
    _, pair = _parse(f"0 {parent} {child}\n")
    if installed_entry is None:
        data.mkdir(mode=0o700, parents=True, exist_ok=True)
    with lock(data):
        if installed_entry is not None and not installed_entry.is_file():
            raise FileNotFoundError(installed_entry)
        stamp = int(time.time() if now is None else now)
        path = data / FILE
        try:
            live = _read(path, stamp, lifetime)
        except ValueError as error:
            raise OSError(errno.EINVAL, "invalid helper store") from error
        live[pair] = stamp
        body = "".join(f"{when} {p} {c}\n" for (p, c), when in live.items()).encode("ascii")
        if len(body) > LIMIT:
            raise OSError(errno.ENOSPC, "helper store is full")
        temp = None
        try:
            with tempfile.NamedTemporaryFile(dir=data, prefix="helpers-", suffix=".new", delete=False) as stream:
                temp = stream.name
                stream.write(body)
            os.replace(temp, path)
            temp = None
        finally:
            if temp is not None:
                with suppress(FileNotFoundError):
                    os.unlink(temp)


def cleanup(data):
    for path in (data / FILE, *data.glob("helpers-*.new")):
        if path.is_symlink() or not path.is_dir():
            path.unlink(missing_ok=True)


def resolve(reported, roots):
    parents = {}
    for parent, child in reported:
        parents.setdefault(child, set()).add(parent)
    roots_that_reported = {parent for parent, _ in reported}
    children = {}
    for child, options in parents.items():
        if len(options) != 1:
            continue
        parent, = options
        if parent in parents or child in roots_that_reported:
            continue
        a, b = roots.get(parent), roots.get(child)
        if a is None or b is None or b["state"] != "Working" or b["subagents"]:
            continue
        if any(h["id"] == b["id"] for h in a["subagents"]):
            continue
        children[child] = parent
    return children
