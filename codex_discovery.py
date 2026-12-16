"""Discover eligible Codex rollouts without opening their transcripts."""
import os
import stat
from collections import namedtuple
from datetime import datetime, timedelta
from fnmatch import fnmatchcase
from pathlib import Path
from time import monotonic

SWEEP_SECONDS = 30
_WalkState = namedtuple("_WalkState", "key due skipped")
_state = None


def rollouts(folder, inside, skip, visited) -> tuple[list[Path], bool]:
    paths, complete = [], True

    def visit(directory, depth):
        nonlocal complete
        try:
            with os.scandir(directory) as scan:
                entries = list(scan)
        except OSError:
            complete = False
            return
        visited.add(directory)
        for entry in entries:
            path = directory / entry.name
            if path in skip:
                continue
            if depth == 3:
                if fnmatchcase(entry.name, "rollout-*.jsonl"):
                    paths.append(path)
                continue
            try:
                mode = entry.stat(follow_symlinks=False).st_mode
                if stat.S_ISLNK(mode):
                    if not (os.path.realpath(path) + os.sep).startswith(inside):
                        continue
                    mode = entry.stat().st_mode
            except OSError:
                complete = False
                continue
            if stat.S_ISDIR(mode):
                visit(path, depth + 1)

    visit(folder, 0)
    return paths, complete


def _matches_root(path, root):
    current = path.lstat()
    return stat.S_ISDIR(current.st_mode) and os.path.samestat(current, root)


def discover(folder, seated_at, keep_seconds, walk):
    global _state
    start = monotonic()
    try:
        root = folder.lstat() if folder is not None else None
    except (FileNotFoundError, NotADirectoryError):
        root = None
    except OSError:
        _state = None
        return [], False, True
    if root is None or not stat.S_ISDIR(root.st_mode):
        _state = None
        return [], True, True

    # Resolve the configured home without following the sessions entry.
    try:
        boundary = folder.parent.resolve(strict=True) / folder.name
        matches = _matches_root(boundary, root)
    except (OSError, RuntimeError):
        matches = False
    if not matches:
        _state = None
        return [], False, True

    inside = str(boundary) + os.sep
    key = folder, inside, root.st_dev, root.st_ino
    reset = _state is None or _state.key != key
    full = reset or start >= _state.due
    skip, visited, recent_days = set(), set(), set()
    if not full:
        try:
            today = datetime.fromtimestamp(seated_at).date()
            yesterday = today - timedelta(days=1)
        except (ValueError, OverflowError, OSError):
            full = True
        else:
            recent_days = {folder / f"{day.year:04d}/{day.month:02d}/{day.day:02d}" for day in (today, yesterday)}
            recent = {part for day in recent_days for part in (day, day.parent, day.parent.parent)}
            skip = {p for p in _state.skipped if p not in recent and p.parent not in recent_days}

    paths, intake = walk(folder, inside, skip, visited)
    logs, expired = [], set()
    for p in paths:
        if not os.path.realpath(p).startswith(inside):
            continue
        try:
            st = p.stat()
        except OSError:
            intake = False
            continue  # removed after the listing
        if stat.S_ISREG(st.st_mode):
            if seated_at - st.st_mtime <= keep_seconds:
                logs.append((p, st))
            elif p.parent not in recent_days:
                expired.add(p)

    try:
        matches = _matches_root(folder, root) and (folder == boundary or _matches_root(boundary, root))
    except OSError:
        matches = False
    if not matches:
        _state = None
        return [], False, True

    if not intake:
        _state = _WalkState(key, start, set())
    else:
        # Keep eligibility independent of parsing, including failed reads and duplicate losers.
        live = {folder}
        for path, _ in logs:
            day = path.parent
            live.update((path, day, day.parent, day.parent.parent))
        if full:
            skipped = {p for p in visited.union(paths) if p not in live and p.parent in live}
            _state = _WalkState(key, start + SWEEP_SECONDS, skipped)
        else:
            _state = _WalkState(key, _state.due, (_state.skipped - live) | expired)
    return logs, intake, reset
