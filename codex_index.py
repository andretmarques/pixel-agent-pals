"""Look up fitted Codex titles for the roots already selected from logs."""
import os
import stat

from clean import title_pair
from common import Pending, Reads, parse

BLOCK = 65536
LINE_LIMIT = 8 * 1024 * 1024
_reads = Reads(1)
_completed = None  # Only the Studio worker reads or replaces this slot.


def _remember(line, ids, found):
    try:
        row = parse(line)
        if isinstance(row, dict):
            sid, title = row.get("id"), row.get("thread_name")
            if isinstance(sid, str) and sid in ids and isinstance(title, str):
                found[sid] = title_pair(title, True)
    except ValueError:
        return


def _scan(stream, size, ids):
    found, line, offset = {}, bytearray(), 0
    while offset < size:
        wanted = min(BLOCK, size - offset)
        block = stream.read(wanted)
        if not block:
            raise OSError("incomplete Codex index read")
        offset += len(block)
        if len(block) < wanted:
            stream.seek(offset)
        parts = block.split(b"\n")
        for position, part in enumerate(parts):
            if line is not None:
                if len(line) + len(part) <= LINE_LIMIT:
                    line.extend(part)
                else:
                    line = None
            if position < len(parts) - 1:
                if line:
                    _remember(line, ids, found)
                line = bytearray()
    if line:
        _remember(line, ids, found)
    return found


def _version(info):
    if stat.S_ISREG(info.st_mode):
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns
    return None


def _open(path, flags):
    return os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK)


def _lookup(path, ids, studio):
    global _completed
    try:
        info = path.lstat()
        version = _version(info)
        if version is None:
            return {}
        key = path, version, ids
        if studio and _completed is not None and _completed[0] == key:
            return _completed[1]
        with open(path, "rb", buffering=0, opener=_open) as stream:
            def current():
                return _version(os.fstat(stream.fileno())) == _version(path.lstat()) == version

            if not current():
                return {}
            found = _scan(stream, info.st_size, ids)
            if not current():
                return {}
    except OSError:
        return {}
    if studio:
        _completed = key, found
    return found


def names(home, ids, *, studio):
    path = home / "session_index.jsonl"
    if not studio:
        return _lookup(path, ids, False)
    try:
        return _reads.observe("index", lambda: _lookup(path, ids, True), .4)
    except Pending:
        return {}
