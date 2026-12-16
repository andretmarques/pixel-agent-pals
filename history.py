"""The history file: record writes stretches of work, recap reads the day back."""
import json, os, time

import common, helpers, places
from common import _history_lines, _number, parse


SLEEP_SECONDS = 120  # two snapshots further apart than this mean the computer slept, or nothing could be read
KEEP_SECONDS = 86400
# agent id -> nothing before this moment counts again: that time is saved already, or the agent was not working.
# shortcut: a restart forgets it, so a question answered just before one counts as work.
_counted = {}


def began(a):
    """When the current stretch of work started: the later of the status change and the last time already counted."""
    return max(filter(None, (a.get("since"), _counted.get(a["id"]))), default=None)


def people(s):
    """(project, agent) for everyone in a snapshot, at home or not."""
    return [(r["project"], a) for r in s["rooms"] for a in r["agents"]] + [(a["project"], a) for a in s["home"]]


def _key(a):
    return ("codex:" if a["family"].startswith("codex") else "claude:") + a["id"]


def record(history, before, after, now, folders=None):
    """Appends one line per main agent whose stretch of work ended since the previous snapshot."""
    def index(s):
        return {a["id"]: (a, where) for where, a in people(s)}
    folders = places._labels if folders is None else folders
    new, lines = index(after), []
    private = "observed" in after
    prior = before or {}
    registered, current_registered = prior.get("registered"), after.get("registered")
    interrupted = private and after["status"] in ("pending", "blocked")
    prior_claude = {key for key in prior.get("observed", ()) if key.startswith("claude:")}
    gap = interrupted and (bool(prior_claude) or prior.get("gap", False))
    deferred = {key: at for key, at in prior.get("deferred", {}).items() if at >= now - KEEP_SECONDS}
    if gap and prior_claude and prior["now"] >= now - KEEP_SECONDS:
        deferred.update(dict.fromkeys(prior_claude | prior["attached"], prior["now"]))
    if private:
        attached = after["attached"] if gap or prior.get("gap") else after["attached"] & deferred.keys()
        deferred.update(dict.fromkeys(attached, now))
    returning = private and not interrupted and prior.get("gap")
    floor = set()
    for sid, (a, where) in (index(before).items() if before else ()):
        cur, there = new.get(sid, (None, None))
        if private and cur and _key(cur) != _key(a):
            floor.add(sid)
            cur = None
        start = began(a)
        if a["state"] != "Working" or not start:
            continue
        slept = now - before["now"] > SLEEP_SECONDS or gap and _key(a) in prior_claude
        moved = cur and (cur["since"] or 0) > (a["since"] or 0)
        changed_registration = (registered is not None and current_registered is not None
                                and (_key(a) in registered) != (_key(a) in current_registered))
        if not slept and cur and cur["state"] == "Working" and not moved and there == where and not changed_registration:
            continue
        end = before["now"] if slept else min(max(cur["since"], before["now"]), now) if moved and cur["since"] > start else now
        if end - start >= 1:
            has_folder = where in folders and (registered is None or _key(a) in registered)
            lines.append({"at": end, "id": sid, "name": a["name"], "project": where, "family": a["family"], "seconds": int(end - start),
                          **({"folder": folders[where]} if has_folder else {})})  # so a restart finds the names again
        _counted[sid] = now if slept else end
    for sid, (a, _) in new.items():
        if private:
            key = _key(a)
            if deferred.pop(key, None) is not None or returning and key.startswith("claude:"):
                floor.add(sid)
        if sid in floor or a["state"] != "Working" or not (a["since"] or sid in _counted):
            _counted[sid] = now
    for sid in [k for k, v in _counted.items() if k not in new and v < now - KEEP_SECONDS]:
        del _counted[sid]
    if private:
        after.update(gap=gap, deferred=deferred)
    if lines:
        _append(history, lines)


_bootstrap_reads = common.Reads(1)


def _append(history, lines):
    batch = "".join(json.dumps(line) + "\n" for line in lines).encode()
    window = common.HISTORY_BYTES
    while True:
        prior = places.history_stat(history)
        if prior is not None and prior.st_size > 2 * window and places.history_stat(places.names_path(history)) is None:
            try:
                _bootstrap_reads.observe(history, lambda: places._latest(history), .4)
            except common.Pending:
                raise OSError("room names are still loading") from None
        with helpers.lock(history.parent):
            places.installed(history)
            prior = places.history_stat(history)
            indexed = places.history_stat(places.names_path(history))
            if prior is None:
                if indexed:
                    raise OSError("room names have no work history")
                os.close(os.open(history, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
            if indexed or prior is None or prior.st_size <= 2 * window:
                _write(history, lines, batch, window)
                return


def _write(history, lines, batch, window):
    try:
        opened = history.open("a+b")
    except PermissionError:
        opened = history.open("ab")
    with opened as stream:
        old = os.fstat(stream.fileno())
        if old.st_mode & 0o077:
            os.fchmod(stream.fileno(), old.st_mode & 0o700)
        size = stream.seek(0, 2)
        if size:
            last = None
            if stream.readable():
                stream.seek(-1, 2)
                last = stream.read(1)
            if last != b"\n":
                batch = b"\n" + batch
        if size + len(batch) <= 2 * window:
            stream.write(batch)
            return
        if not stream.readable():
            raise OSError("cannot trim unreadable work history")

        latest, start = places.read_names(history, stream)
        places.fold_names(stream, latest, start, size)
        for row in lines:
            places._remember(latest, row)
        count = max(0, window + 1 - len(batch))
        stream.seek(size - count)
        tail = stream.read(count) + batch[-(window + 1):]
        if len(tail) != window + 1:
            raise OSError("short work history read")
        # A guard preserves the reader's one-byte lookbehind after the next append.
        retained = b"\n" + tail.partition(b"\n")[2]
        with places.stage(history, retained) as (temp, staged):
            places.save_names(history, latest, [(old.st_ino, size), (staged.st_ino, staged.st_size)])
            os.replace(temp, history)
            places.sync_history_dir(history)


def recap(history, now, rooms=()):
    """Seconds worked since midnight: the total, then by project and by agent, most first. Work still running counts."""
    midnight = time.mktime(time.localtime(now)[:3] + (0, 0, 0, 0, 0, -1))
    rows = {}  # (project, owner and id) -> [name, family, seconds, spans]; old lines without an id group per project

    def add(where, sid, name, kind, start, end):
        owner = (kind.startswith("codex"), sid) if sid and name else None
        name = name if owner else "Earlier work"
        secs = int(end - max(start, midnight))
        if secs > 0:
            row = rows.setdefault((where, owner), [name, kind, 0, []])
            row[:2] = name, kind  # the latest name wins
            row[2] += secs
            row[3].append([int(max(start, midnight)), int(end)])
    for line in _history_lines(history):
        try:
            e = parse(line)
            where, kind, sid, name = e.get("project", "No project"), e.get("family", "unknown"), e.get("id"), e.get("name")
            if not (all(isinstance(x, str) for x in (where, kind)) and all(x is None or isinstance(x, str) for x in (sid, name))
                    and _number(e["at"]) and _number(e["seconds"])):
                continue
            start = e["at"] - e["seconds"]
            if not _number(start):
                continue
            add(where, sid, name, kind, start, e["at"])
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
    for room in rooms:
        for a in room["agents"]:
            if a["state"] == "Working" and began(a):
                add(room["project"], a["id"], a["name"], a["family"], began(a), now)
    projects = {}
    for (where, _), (name, kind, secs, spans) in rows.items():
        projects.setdefault(where, []).append({"name": name, "family": kind, "seconds": secs, "spans": merged(spans)})
    out = [{"project": where, "seconds": sum(r["seconds"] for r in people), "agents": sorted(people, key=lambda r: -r["seconds"])} for where, people in projects.items()]
    out.sort(key=lambda p: -p["seconds"])
    return {"seconds": sum(p["seconds"] for p in out), "projects": out}


def merged(spans, gap=60):
    """Stretches of work in time order, those less than `gap` seconds apart joined, for the day's timeline."""
    out = []
    for start, end in sorted(spans):
        if out and start - out[-1][1] <= gap:
            out[-1][1] = max(out[-1][1], end)
        else:
            out.append([start, end])
    return out
