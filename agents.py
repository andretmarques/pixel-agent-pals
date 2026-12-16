"""Lists Claude Code's agents and reads their logs: what each is doing, its task list, its timing and the daily history.

The other parts live in common, clean, shell, turns, places, history and leads. Server, CLI and tests use qualified `agents.X` lookups. Demo, the picture stamp and README tests also import names directly. Fixture replacements follow the reader. Places owns the history path and room registry.

Claude Code's files under ~/.claude are undocumented, so every read tolerates missing or half-written data.
"""
import calendar, collections, itertools, json, mmap, os, re, shutil, subprocess, threading, time
from contextlib import suppress
from contextvars import ContextVar
from pathlib import Path

from common import DATA, SYNTHETIC, Pending, Reads, _items, _message, _number, _synthetic, _uses, cache_hit, codex_folder, codex_installed, modified, parse, plural
from clean import LOCATIONS, PATH, QUOTED, _asked, _condense, _headline, _location, _shorten, _title, panel_text, title_pair, title_text
from shell import _runs_check
from turns import PLAN_TOOLS, activity, claude_request, context, describe_tool, finished, panel_fields, progress, question
from places import UNPLACED, Registered, _rooms, bounded, label, observe, origin, project, provisional, repository, room, usage_labels
from history import KEEP_SECONDS, _counted, people, recap, record
from leads import LEAD, _leads, coordinator, lead_names, prune_leads, replaced, with_leads
import codex, helpers

HOME = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
PROJECTS = HOME / "projects"
SESSIONS = HOME / "sessions"
FAMILIES = ("fable", "opus", "sonnet", "haiku")
STATES = {"waiting": "Needs you", "blocked": "Needs you", "busy": "Working", "working": "Working"}
CAP = 8 << 20  # bytes read from the end of a transcript; a page never waits on more
PIECE = 4 << 20  # bytes of a log read at once when it is followed from its start
LINE_LIMIT = 32 << 20  # longest line read whole; a log's line can hold a whole reply of this size
USAGE_LIMIT = 64 << 20  # bytes of logs the token count reads in one refresh; after a start it catches up over the next ones
TURNS = 60  # records of conversation kept for the activity and the details panel
HOME_SECONDS = 1800  # an idle agent with no helper goes home after this long
CALLS = 20  # the newest tool calls that name a project decide the room
LOOK_BACK = 400  # tool calls looked at to find them
WAIT_SECONDS = 12 * 3600  # a background command older than this no longer counts: its notice that it finished may have been lost
LEAD_SECONDS = 2 * 3600  # a thread that names no project takes the room of its coordinator's newest thread that changed within this time
ACTIVE_SECONDS = 120  # shortcut: a subagent counts as running if it wrote in the last 2 minutes, because many never record that they finished
PLAN = DATA / "plan.json"  # written by `pixel-agent-pals statusline`, which Claude Code runs only if the person set it up
WINDOWS = {"five_hour": "hours", "seven_day": "week"}  # Claude Code's names for the plan's limits -> the page's
PULL = re.compile(r"https://github\.com/[\w.-]+/[\w.-]+/pull/\d+")
PULL_MADE = re.compile(r"\bgh\s+pr\s+create\b|\bgh\s+api\b(?=.*\brepos/[^/\s]+/[^/\s]+/pulls(?![/\w]))(?=.*\s(?:-f|-F|--field|--raw-field|-X\s*POST|--method\s+POST)\b)")
PULLS = 5  # newest pull requests kept per agent


def family(model):
    found = re.search("|".join(FAMILIES), model or "")
    return found[0] if found else "unknown"


def model_name(model):
    name = family(model)
    if name == "unknown":
        return "Unknown model"
    version = re.search(name + r"-(\d+)(?:-(\d{1,2}))?(?!\d)", model)
    return name.capitalize() + (" " + ".".join(filter(None, version.groups())) if version else "")


def _scan(path, want, turns=None):
    """Parsed records, newest first, from the last CAP bytes. Only lines holding one of `want` are parsed."""
    try:
        with open(path, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
            end, floor = len(m), max(0, len(m) - CAP)
            while end > floor:
                lower = max(0, floor - 1) if turns is not None and len(turns) == TURNS else 0
                start = m.rfind(b"\n", lower, end) + 1
                if lower and not start:
                    break
                line = m[start:end]
                end = start - 1
                if any(w in line for w in want):
                    try:
                        rec = parse(line)
                    except ValueError:
                        continue  # a half-written last line, or text quoted inside another record
                    if isinstance(rec, dict):
                        yield rec
    except (OSError, ValueError):
        return


def _pieces(path, state, limit=float("inf")):
    """Whole lines of a log from state.offset on, in pieces of at most PIECE bytes or of one longer line, each ending at a newline.
    state.offset moves past a piece before it is yielded. A half-written last line waits for its end. At most `limit` bytes are read,
    but a line that is begun is finished. File I/O errors propagate as OSError."""
    done = 0
    with open(path, "rb") as f:
        while done < limit:
            f.seek(state.offset)
            want = min(PIECE, limit - done)
            chunk = f.read(want)
            cut = chunk.rfind(b"\n") + 1
            if not cut and len(chunk) == want:
                chunk += f.readline(LINE_LIMIT - want)
                # shortcut: a line longer than LINE_LIMIT is not read, its rest is read as a broken line
                cut = len(chunk) if chunk.endswith(b"\n") or len(chunk) == LINE_LIMIT else 0
            if not cut:
                return  # the end of the log, or a line still being written
            done += len(chunk)
            state.offset += cut
            if chunk.endswith(b"\n", 0, cut):
                yield chunk[:cut]


PATHS, LOOKUPS, LONGEST = 20, 256, 512  # paths read per call, folders searched per transcript, longest path searched: a transcript can hold any number


def _strings(v):
    """Every text inside a value, in order. A loop, because a function that calls itself stops at about 1,000 levels."""
    left = [v]
    while left:
        v = left.pop()
        if isinstance(v, str):
            yield v
        elif isinstance(v, (dict, list)):
            left.extend(reversed(list(v.values()) if isinstance(v, dict) else v))


def _paths(inp):
    """Absolute paths in a tool call's input, lazily: a whole string value, quoted text, then unquoted text."""
    for s in _strings(inp):
        if s.startswith(("/", "~/")):
            yield s
        yield from QUOTED.findall(s)
        yield from PATH.findall(s)


def recent_projects(path):
    """Projects named by the newest tool calls that name one, newest first: a list of projects per call, CALLS calls at most."""
    found, seen, memo, starts = [], 0, {}, {}
    for rec in _scan(path, [b'"tool_use"']):
        if rec.get("type") != "assistant" or rec.get("isSidechain"):
            continue
        start = rec.get("cwd") if isinstance(rec.get("cwd"), str) else ""
        for use in reversed(_uses(rec)):
            seen += 1
            names = {}
            for p in itertools.islice(_paths(use.get("input")), PATHS):
                p = os.path.expanduser(p)
                if p not in memo and len(p) < LONGEST and len(memo) < LOOKUPS:
                    inside = start and (p + "/").startswith(start.rstrip("/") + "/")  # in the start folder, no repository
                    own = (starts[start] if start in starts else starts.setdefault(start, project(start))) if inside else None
                    memo[p] = repository(p) or (own if own not in ("No project", "Home folder") else None)
                names[memo.get(p)] = None
            names.pop(None, None)
            found += [list(names)] if names else []
            if len(found) == CALLS or seen == LOOK_BACK:
                return found
    return found


EMPTY = {"turns": [], "plan": [], "model": None, "effort": None, "projects": [], "tasks": [], "pulls": [], "trouble": False, "title": None}
STOPS = {"TaskStop", "KillShell", "KillBash"}
TASK_ID = re.compile(r"<task-id>\s*([\w-]{1,80})\s*</task-id>")


def _when(rec):
    """A record's time in seconds, or None."""
    try:
        return calendar.timegm(time.strptime(rec["timestamp"][:19], "%Y-%m-%dT%H:%M:%S"))
    except (KeyError, TypeError, ValueError):
        return None


class _Followed:
    """What `follow` keeps of one log between reads. `lock` is held during a read, so only another read of the same log waits."""
    def __init__(self):
        self.lock = threading.Lock()
        self.whole = False  # last published completion at or above READ
        self.reset()

    def reset(self):
        self.offset = self.calls = 0  # bytes read, and calls of a check
        self.launched, self.finished = {}, set()  # task id -> launch time, and task ids
        self.waiting, self.newest = {}, (0, False)  # check id -> number of its call, and (number, failed) of the newest check that has a result
        self.titles = {}  # kind of title record -> its newest readable title


_checkpoints = threading.Lock()
_followed = collections.OrderedDict()  # log -> _Followed, oldest listed first
_names = {}  # path -> (size when read, name, final)
_naming = threading.Lock()  # held while a first request is read and kept, so `follow` cannot drop the old one in between
_places = {}  # log -> (change time, room or None): an ended thread keeps its room until its log changes
FOLLOWED_LIMIT = 128
TITLES = {"custom-title": "customTitle", "ai-title": "aiTitle"}  # kind of record -> its key; the custom title is shown first
FOLLOW = re.compile(b"|".join(re.escape(n) for n in (b"backgroundTaskId", b"<task-id>", b'"Bash"', *(f'"{n}"'.encode() for n in (*TITLES.values(), *STOPS)))))
RESULT_ID = re.compile(rb'"tool_use_id"\s*:\s*"([^"\\]*)"')
READ = 64 << 20  # bytes of one log read at a time, so a refresh does not wait for a whole large log
WAITING = 50  # checks without a result kept per log, the newest ones: some never get one


def _note(state, rec):
    """Adds what one record says about background commands and checks."""
    result = rec.get("toolUseResult")
    if isinstance(result, dict) and isinstance(result.get("backgroundTaskId"), str):
        state.launched.setdefault(result["backgroundTaskId"], _when(rec))
    kind, notices = rec.get("type"), []
    if isinstance(kind, str) and kind in TITLES and isinstance(rec.get(TITLES[kind]), str):
        title, full = title_pair(rec[TITLES[kind]], kind == "ai-title")
        if title:  # nothing to read in it: the earlier title stays
            state.titles[kind] = title if title == full else (title, full)
    if kind == "user":  # a notice the agent quotes in its own reply does not finish a command
        for i in _items(rec):
            tool = i.get("tool_use_id")
            if i.get("type") == "text":
                notices.append(i.get("text"))
            elif i.get("type") == "tool_result" and isinstance(tool, str) and tool in state.waiting:
                failed = i.get("is_error", False)
                if isinstance(failed, bool):
                    state.newest = max(state.newest, (state.waiting.pop(tool), failed))
    elif kind == "queue-operation":
        notices = [rec.get("content")]
    elif kind == "attachment" and isinstance(rec.get("attachment"), dict) and rec["attachment"].get("type") == "queued_command":
        notices = [rec["attachment"].get("prompt")]
    for said in notices:
        if isinstance(said, str) and "<task-notification>" in said:
            state.finished.update(TASK_ID.findall(said))
    for use in _uses(rec):
        inp = use["input"] if isinstance(use.get("input"), dict) else {}
        if use.get("name") in STOPS:
            state.finished.update(v for k, v in inp.items() if k in ("task_id", "shell_id", "bash_id") and isinstance(v, str))
        if use.get("name") == "Bash" and isinstance(use.get("id"), str) and isinstance(inp.get("command"), str) and _runs_check(inp["command"]):
            state.calls += 1
            state.waiting[use["id"]] = state.calls
            if len(state.waiting) > WAITING:
                del state.waiting[min(state.waiting, key=state.waiting.get)]


def follow(path):
    """Return running command launch times (oldest first), whether the newest check with a result failed, and the title.
    Use the newest custom title, else the newest AI title, else None. On I/O interruption or at the read limit (even on the
    last byte), return (None, False, title). A complete log with no running commands returns [] for commands.
    A missing log returns ([], False, None). Resume at the saved offset unless the log was rewritten shorter.
    A refresh forgets deleted logs and checkpoints below READ after KEEP_SECONDS without a change, keeping positive
    checkpoints for listed logs whose current read is incomplete. It caps completed large checkpoints by listing recency."""
    try:
        while True:
            path.stat()  # a log that is gone gets no state
            with _checkpoints:
                state = _followed.get(path)
                if state is None:
                    state = _followed[path] = _Followed()
            with state.lock:
                with _checkpoints:
                    if _followed.get(path) is not state:
                        continue
                if path.stat().st_size < state.offset:  # rewritten shorter. Asked under the lock: another thread may have just read on
                    state.reset()
                if not state.offset:
                    with _naming:
                        _names.pop(path, None)  # read from its start: its first request may be another one now
                start, whole = state.offset, True  # whole: this read reached the end of the log
                pieces = _pieces(path, state)
                while True:
                    try:
                        piece = next(pieces, None)
                    except OSError:
                        whole = False
                        break
                    if piece is None:
                        break
                    for line in piece.split(b"\n"):
                        if not (FOLLOW.search(line) or state.waiting and any(i.decode(errors="replace") in state.waiting for i in RESULT_ID.findall(line))):
                            continue
                        try:
                            rec = parse(line)
                        except ValueError:
                            continue  # a line cut by a piece, or text quoted inside another record
                        if isinstance(rec, dict) and not rec.get("isSidechain"):
                            _note(state, rec)
                    if state.offset - start >= READ:
                        whole = False
                        break
                title = next((state.titles[k] for k in TITLES if k in state.titles), None)
                with _checkpoints:
                    state.whole = whole and state.offset >= READ
                if not whole:
                    return None, False, title  # None: the log was not read to its end, so nothing is known about its commands
                return sorted(t for k, t in state.launched.items() if k not in state.finished and t), state.newest[1], title
    except OSError:
        return [], False, None


def digest(path, helper=False, *, panel=False):
    """What the page reads from one transcript."""
    turns, request = [], None
    for rec in _scan(path, [b'"type":"user"', b'"type":"assistant"'], turns):
        if rec.get("type") in ("user", "assistant") and not _synthetic(rec):
            if len(turns) < TURNS:
                turns.append(rec)
            if not helper and not request and rec.get("type") == "user":
                request = claude_request(rec, naming=False)[1]
            if len(turns) == TURNS and (helper or request):
                break
    plan = [r for r in _scan(path, [b"update_plan", b"TodoWrite"]) if any(u.get("name") in PLAN_TOOLS for u in _uses(r))]
    model, effort = next(((_message(r)["model"], r.get("effort")) for r in _scan(path, [b'"type":"assistant"'])
                          if r.get("type") == "assistant" and _message(r).get("model") not in (None, SYNTHETIC)), (None, None))
    launches, failed, title = ([], False, None) if helper else follow(path)
    title, full = _title_values(title)
    whole = launches is not None  # from the read itself: another thread may read the same log on before the caller looks
    try:
        projects = [] if helper else None if panel else recent_projects(path)
    except Pending:
        projects = None
    return {"turns": turns[::-1], "plan": plan[::-1], "model": model, "effort": effort, "projects": projects,
            "tasks": launches or [], "pulls": [] if helper else pull_requests(path), "trouble": failed, "title": title, "full_title": full, "request": request, "whole": whole}


def pull_requests(path):
    """Links to the pull requests this session opened, newest first: a link in the result of a call that opens one."""
    results, found = {}, []
    for rec in _scan(path, [b"/pull/", b"pr create", b"pull_request", b"/pulls"]):
        for item in _items(rec):
            if item.get("type") == "tool_result":
                try:
                    links = PULL.findall(json.dumps(item.get("content"))[:20_000])
                except RecursionError:  # newer Pythons read deeper nesting than they write
                    continue
                if links and isinstance(item.get("tool_use_id"), str):
                    results[item["tool_use_id"]] = links[0]
            elif item.get("type") == "tool_use" and isinstance(item.get("id"), str) and item["id"] in results:
                inp = item.get("input") if isinstance(item.get("input"), dict) else {}
                command = inp.get("command") if isinstance(inp.get("command"), str) else ""
                if "create_pull_request" in (item.get("name") or "") or PULL_MADE.search(command):
                    link = results[item["id"]]
                    if link not in found:
                        found.append(link)
                    if len(found) == PULLS:
                        return found
    return found


_digests, KEPT = {}, 64  # path -> (mtime, digest): only the newest version of a file, since each can hold megabytes


def _cached(path, helper=False, *, panel=False):
    if path is None:
        return EMPTY
    mtime = modified(path)
    with _checkpoints:
        kept = _digests.get(path)
    if kept and kept[0] == mtime:
        return kept[1]
    if panel:
        return digest(path, helper, panel=True)
    seen = digest(path, helper)
    if seen["projects"] is None or provisional() and not helper:
        return seen
    _digests.pop(path, None)
    if seen["whole"]:  # else the next refresh reads on, also when the log does not change
        _digests[path] = (mtime, seen)
    for old in list(_digests)[:-KEPT]:
        _digests.pop(old, None)
    return seen


def transcript(session):
    logs = list(PROJECTS.glob(f"*/{session}.jsonl"))
    return max(logs, key=modified, default=None)


def subagents(session, now):
    found = []
    for log in PROJECTS.glob(f"*/{session}/subagents/**/agent-*.jsonl"):
        mtime = modified(log)
        if now - mtime > ACTIVE_SECONDS:
            continue
        try:
            meta = parse(log.with_suffix(".meta.json").read_text())
        except (OSError, ValueError):
            meta = {}
        meta = meta if isinstance(meta, dict) else {}
        if meta.get("finished"):
            continue
        seen = _cached(log, helper=True)
        model = seen["model"] or meta.get("model")
        found.append({"id": log.stem, "name": meta.get("description") or meta.get("agentType") or "Subagent", "family": family(model),
                      "model": model_name(model), "effort": seen["effort"] or meta.get("effort"), "state": "Working"})
    return sorted(found, key=lambda s: s["name"])


def _title_values(value):
    return value if isinstance(value, tuple) else (value, value)


def first_request(path, *, full=False, remember=True):
    """Find the first request in 1,000,000 bytes. Retry growing misses until that many bytes have been read. Forget on restart or unlisting."""
    with _naming:
        try:
            size, kept = path.stat().st_size, _names.get(path)
            if not cache_hit(kept, size):
                with open(path, "rb") as f:
                    name = _first_request(f.read(1_000_000).split(b"\n"))
                kept = (size, name, name is not None or size >= 1_000_000)
                if remember:
                    _names[path] = kept
        except OSError:
            return (None, None) if full else None
        desk, title = _title_values(kept[1])
        return (desk, title) if full else desk


def _first_request(lines):
    for line in lines:
        if b'"type":"user"' not in line:
            continue
        try:
            rec = parse(line)
        except ValueError:
            continue
        desk, full = claude_request(rec)
        if desk:
            return desk if desk == full else (desk, full)
    return None


def thread_room(path):
    """The room a thread had, running or ended: the one it was given, else the project most of its newest calls named; else None."""
    sid = path.stem
    if sid in _rooms:
        return _rooms[sid][0]
    changed = modified(path)
    if path in _places and _places[path][0] == changed:
        return _places[path][1]
    count = collections.Counter(p for names in recent_projects(path) for p in names)
    where = count.most_common(1)[0][0] if count else None
    if not provisional():
        _places[path] = (changed, where)
    return where


def recent_leads(now, recent=None):
    """Coordinators of threads whose logs changed in the last LEAD_SECONDS, running or ended: id -> {"room": the room of its newest
    thread that worked in a project}, for placing a thread that names no project. Pass an empty set to collect scanned paths."""
    found, recent = {}, set() if recent is None else recent
    try:
        logs = sorted((modified(p), p) for p in PROJECTS.glob("*/*.jsonl"))
    except OSError:
        return found
    for mtime, path in logs:
        if now - mtime > LEAD_SECONDS:
            continue
        recent.add(path)
        lead = coordinator(path)
        if not lead:
            continue
        seen = found.setdefault(lead, {"room": None})
        try:
            where = thread_room(path)
        except Pending:
            where = Pending  # A newer unresolved thread can still change its lead's room.
        if where and where not in UNPLACED:
            seen["room"] = where  # newest last
    for path in [p for p in _places if p not in recent]:
        del _places[path]
    return found


def _background(agent, now, seen):
    running = [t for t in seen["tasks"] if now - t < WAIT_SECONDS] if agent.get("pid") else []
    return len(running), min(running, default=None)


def _wait_for(row, commands, earliest):
    if row["state"] not in ("Idle", "Waiting"):
        return
    count = len(row["subagents"])
    if commands or count:  # its turn is over, but something it started is still going
        parts = [commands and plural(commands, "background command"), count and plural(count, "helper")]
        row.update(state="Waiting", since=earliest if commands else row["since"],
                   activity="Waiting on " + " and ".join(filter(None, parts)), done=False)


def _selected_title(name, derived, log, seen, *, remember):
    if not derived:
        return name, title_text(name) if isinstance(name, str) else None
    if seen["title"]:
        return seen["title"], seen.get("full_title")
    return first_request(log, full=True, remember=remember) if log else (None, None)


def describe(agent, now, sessions, log, seen, published_helpers=None, *, remember=True):
    sid = agent["sessionId"]
    info = sessions.get(sid, {})
    state = STATES.get(agent.get("status") or agent.get("state") or "", "Idle")
    asked = question(seen["turns"])
    if asked and agent.get("pid"):  # a session that was closed mid-question waits for nobody
        state = "Needs you"
    doing = "" if state == "Idle" else asked or "Waiting for you" if state == "Needs you" else activity(seen["turns"])
    stamp = info.get("statusUpdatedAt")
    since = stamp / 1000 if _number(stamp) and stamp else None
    helpers = subagents(sid, now) if published_helpers is None else published_helpers
    bridge = info.get("bridgeSessionId")
    points = progress(seen["plan"])
    name, title = _selected_title(agent.get("name"), info.get("nameSource") == "derived", log, seen, remember=remember)
    row = {"id": sid, "name": name or "Unnamed agent", "family": family(seen["model"]),
            "model": model_name(seen["model"]), "effort": seen["effort"], "state": state,
            "activity": doing, "done": state == "Idle" and finished(seen["turns"]), "context": context(seen["turns"]),
            "trouble": state != "Needs you" and seen["trouble"], "pulls": seen["pulls"],
            "progress": list(points) if points else None,
            "since": since,
            "link": f"https://claude.ai/code/{bridge}" if isinstance(bridge, str) and bridge.startswith("session_") else None,
            "action": "claude", "subagents": helpers, "lead": coordinator(log, remember=remember), "team": None}
    if "panel" in seen:
        seen["panel"].update(panel_text(title, seen.get("request"), row["name"]))
    _wait_for(row, *_background(agent, now, seen))
    return row


def claude():
    """Where Claude Code is installed, also when a login service starts with a short PATH. None when it can't be found."""
    usual = [Path.home() / ".local/bin/claude", Path.home() / ".claude/local/claude", Path("/opt/homebrew/bin/claude"), Path("/usr/local/bin/claude")]
    return shutil.which("claude") or next((str(p) for p in usual if p.exists()), None)


class _ClaudeNotFound(FileNotFoundError):
    pass


class _ProjectsBlocked(PermissionError):
    pass


_discovery_home = ContextVar("discovery_home")


def present():
    """Return the command, or None without a config folder. Raise if the folder exists but the command is missing."""
    if not _discovery_home.get(HOME).exists():
        return None
    command = claude()
    if not command:
        raise _ClaudeNotFound("claude")
    return command


_discovery_reads = Reads(1)


def _discovery(home, projects):
    token = _discovery_home.set(home)
    try:
        command = present()
    finally:
        _discovery_home.reset(token)
    if command is None:
        return None
    try:
        if projects.exists():
            os.listdir(projects)  # a search would only find nothing in a blocked folder
    except PermissionError:
        raise _ProjectsBlocked("Claude projects are blocked") from None
    return command


class _Listing(list):
    def __init__(self):
        super().__init__()
        self.logs = {}


class _Accepted(list):
    """The published Claude entries and their private pre-join sample."""


_ClaudeSeat = collections.namedtuple("_ClaudeSeat", "listing row where sign has_log fields background")


def listing():
    home, projects = HOME, PROJECTS
    command = _discovery_reads.observe("claude", lambda: _discovery(home, projects), 1)
    if command is None:
        return None
    done = subprocess.run([command, "agents", "--json"], capture_output=True, text=True, timeout=20, check=True)
    rows = _Listing()
    for agent in json.loads(done.stdout):
        sid = agent["sessionId"]
        if sid not in rows.logs:
            rows.logs[sid] = transcript(sid)
        if rows.logs[sid] is not None:
            rows.append(agent)
    return rows


def _listed_log(rows, sid):
    return rows.logs[sid] if isinstance(rows, _Listing) else transcript(sid)


def session_info():
    info = {}
    for f in SESSIONS.glob("*.json"):
        try:
            data = parse(f.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and isinstance(data.get("sessionId"), str):
            info[data["sessionId"]] = data
    return info


def last_sign(sid, since, log):
    """When the session last showed life: its status time, else its transcript's change time, or a helper's if later.
    Change times only, no reads. A helper counts finished or not, since many never record that they finished."""
    times = [since or (log and modified(log))] + [modified(h) for h in PROJECTS.glob(f"*/{sid}/subagents/**/agent-*.jsonl")]
    return max(filter(None, times), default=None)


class _Usage:
    """What the token count keeps of one log between reads."""
    def __init__(self):
        self.offset, self.replies = 0, {}  # bytes read, and message id -> (day, session, cwd, tokens)


_usage = {}  # log -> _Usage
USAGE_KEYS = ("input_tokens", "output_tokens", "cache_creation_input_tokens")  # not what was reread from the cache: that counts the same text again and again


def _read_usage(path, state, limit, day):
    """Adds the token counts of the replies of `day` written since the last read, at most `limit` bytes. Returns the bytes read."""
    start = state.offset
    pieces = _pieces(path, state, limit)
    while True:
        try:
            piece = next(pieces, None)
        except OSError:
            break
        if piece is None:
            break
        for line in piece.split(b"\n"):
            if b'"usage"' not in line or b'"assistant"' not in line:
                continue
            try:
                rec = parse(line)
            except ValueError:
                continue
            if not isinstance(rec, dict):
                continue
            m = _message(rec)
            usage, at = m.get("usage"), _when(rec)
            if rec.get("type") != "assistant" or not isinstance(usage, dict) or at is None or m.get("model") == SYNTHETIC:
                continue
            if time.localtime(at)[:3] != day:
                continue
            tokens = sum(v for k, v in usage.items() if k in USAGE_KEYS and _number(v))
            key = m.get("id") or rec.get("uuid")  # one reply is written as a record per part, each with the same counts
            if tokens and isinstance(key, str):
                sid = rec.get("sessionId")
                state.replies[key] = (day, sid if isinstance(sid, str) else None, rec.get("cwd") if isinstance(rec.get("cwd"), str) else "", int(tokens))
    return state.offset - start


@bounded(.5)
def tokens(now, here=None):
    """Tokens Claude Code sent and received since midnight, helpers included: the total and by project, most first.
    A session counts in the room it sits in, else the project of its folder. Each refresh reads at most USAGE_LIMIT bytes of logs,
    but it finishes a line that is begun, so it can pass the limit by one line."""
    if here is None:
        try:
            here = present() is not None
        except FileNotFoundError:
            here = False
    if not here:
        return {"total": 0, "projects": []}  # transcripts left behind by a Claude Code that is gone are not counted
    midnight, day = time.mktime(time.localtime(now)[:3] + (0, 0, 0, 0, 0, -1)), time.localtime(now)[:3]
    logs = [*PROJECTS.glob("*/*.jsonl"), *PROJECTS.glob("*/*/subagents/**/agent-*.jsonl")]
    names, left = set(logs), USAGE_LIMIT
    for log in sorted(logs, key=modified, reverse=True):  # the newest change first, so a short budget reads what is most recent
        if modified(log) >= midnight and left > 0:
            state = _usage.setdefault(log, _Usage())
            try:
                if state.offset > log.stat().st_size:  # rewritten
                    state = _usage[log] = _Usage()
            except OSError:
                continue  # removed since the search
            left -= _read_usage(log, state, left, day)
    for log in [p for p in _usage if p not in names]:
        del _usage[log]
    by, places = {}, {}
    for state in _usage.values():
        for key in [k for k, v in state.replies.items() if v[0] != day]:
            del state.replies[key]  # yesterday's
        for _, sid, cwd, n in state.replies.values():
            if sid in _rooms:
                where = _rooms[sid][0]
            else:
                if cwd not in places:
                    try:
                        places[cwd] = project(cwd) if cwd else UNPLACED[0]
                    except Pending:
                        places[cwd] = UNPLACED[0]
                where = places[cwd]
            by[where] = by.get(where, 0) + n
    return {"total": sum(by.values()), "projects": [{"project": p, "tokens": n} for p, n in sorted(by.items(), key=lambda r: -r[1])]}


def plan(now):
    """How much of the Claude plan's limits is used, as the status line last saw it: each limit's percentage and when it resets.
    None when the status line isn't set up, or every limit it saw has reset since."""
    try:
        saved = parse(PLAN.read_text())
    except (OSError, ValueError):
        return None
    out = {}
    for name, key in WINDOWS.items():
        w = saved.get(name) if isinstance(saved, dict) else None
        if isinstance(w, dict) and _number(w.get("used_percentage")) and _number(w.get("resets_at")) and w["resets_at"] > now:
            out[key] = {"used": round(max(0, min(100, w["used_percentage"]))), "resets": w["resets_at"]}
    return out or None


_lookup = None  # Accepted Claude and Codex rows from the last published snapshot.


def _walk_unsafe(real, codex_home):
    """True when the resolved folder is in the selected Codex data root."""
    path = Path(real)
    for ancestor in (path, *path.parents):
        try:
            if os.path.samefile(ancestor, codex_home):
                return True
        except (OSError, ValueError):
            continue
    return False


def _safe_cwd(cwd, codex_home):
    try:
        if cwd and os.path.isabs(cwd):
            cwd.encode("utf-8")  # Filesystem calls can accept surrogate-escaped bytes.
            with suppress(FileNotFoundError):
                os.stat(cwd)  # Surface invalid paths while preserving labels for missing folders.
            real = os.path.realpath(cwd)
            if codex_home is not None and not _walk_unsafe(real, codex_home):
                return real
    except (OSError, ValueError):
        pass
    return None


def _codex_project(cwd, codex_home):
    try:
        real = observe(_safe_cwd, cwd, codex_home)
        if real is not None:
            return project(real)
    except (OSError, ValueError):
        pass
    return UNPLACED[0]


def _historical_cwd(cwd, codex_home):
    real = _safe_cwd(cwd, codex_home)
    if real is not None:
        # Resolving "." requires both a directory and permission to traverse it.
        os.stat(os.path.join(cwd, "."))
    return real


def _codex_tokens(totals, names, codex_home):
    folders = sorted((cwd for cwd in totals if cwd is not None and names.get(cwd) != UNPLACED[0]),
                     key=lambda cwd: (cwd not in names, cwd))
    resolved = {}
    if folders:
        try:
            with usage_labels() as end:
                for cwd in folders[:LOOKUPS]:
                    if time.monotonic() >= end:
                        break
                    try:
                        real = observe(_historical_cwd, cwd, codex_home)
                        if real is not None:
                            resolved[cwd] = names[cwd] if cwd in names else project(real)
                    except (OSError, ValueError):
                        pass
        except Pending:
            pass  # Keep the total even when the remaining folders cannot be named.
    projects = collections.Counter()
    for cwd, amount in totals.items():
        projects[resolved.get(cwd, UNPLACED[0])] += amount
    return {"total": sum(projects.values()), "projects": [
        {"project": name, "tokens": amount}
        for name, amount in sorted(projects.items(), key=lambda pair: (-pair[1], pair[0]))
    ]}


def _collect_claude(now, previous, accepted):
    codex_home, interrupted = ..., None
    try:
        rows = listing()
        status = "absent" if rows is None else "fresh"
    except _ClaudeNotFound:
        codex_home = codex_folder()
        if not codex_installed(codex_home):
            raise
        rows, status = None, "absent"  # Claude Code's folder without its command: show Codex alone
    except (Pending, _ProjectsBlocked) as error:
        if isinstance(error, _ProjectsBlocked) and not getattr(previous, "seats", ()):
            raise
        status = "pending" if isinstance(error, Pending) else "blocked"
        interrupted, rows = error, None
    recent, retry = set(), set()
    sessions = session_info() if status == "fresh" else {}
    leads = recent_leads(now, recent) if status == "fresh" else {}  # an empty listing still calls it: it prunes _places
    listed = [(agent, _listed_log(rows, agent["sessionId"])) for agent in rows or ()]
    gone = replaced([log for _, log in listed])
    accepted.seats = list(getattr(previous, "seats", ())) if interrupted else []
    for agent, log in listed:
        if coordinator(log) in gone:  # its project was deleted and made again: the threads leave with their coordinator
            continue
        seen = _cached(log)
        if log and not seen["whole"]:
            retry.add(log)
        fields = {}
        a = describe(agent, now, sessions, log, {**seen, "panel": fields})
        if log is not None:
            try:
                log.stat()
            except (FileNotFoundError, NotADirectoryError):
                continue
            except OSError:
                pass  # The stat failed without establishing that the transcript is gone.
        sid = a["id"]
        where = _rooms.get(sid, UNPLACED)[0]
        if seen["projects"] is not None:
            try:
                where = room(sid, agent["cwd"], seen["projects"], a["lead"],
                             lead_room=leads.get(a["lead"], {}).get("room"))
            except Pending:
                pass
        word = agent.get("status") or agent.get("state")
        sign = last_sign(sid, a["since"], log) if a["state"] == "Idle" and not a["subagents"] and (word == "idle" or not agent.get("pid")) else None
        # An unknown word with a live process may be work, so it stays.
        steps, message = panel_fields(seen["turns"])
        fields.update(steps=[step[:600] for step in steps], message=message)
        accepted.seats.append(_ClaudeSeat(agent.copy(), a, where, sign if sign and now - sign > HOME_SECONDS else None,
                                          log is not None, fields, _background(agent, now, seen)))
    accepted.leads = getattr(previous, "leads", {}) if interrupted else {
        seat.row["lead"]: lead_names.get(seat.row["lead"]) for seat in accepted.seats if seat.row["lead"]}

    def finish(rooms):
        if status == "fresh":
            keep = {log for _, log in listed if log is not None}
            with _naming:
                for log in _names.keys() - keep:
                    del _names[log]
            prune_leads(keep | recent)
            with _checkpoints:
                paths = list(_followed)
            for log in paths:
                changed = modified(log)
                if now - changed > KEEP_SECONDS:
                    # Forget deleted logs immediately and keep short ones that this refresh can resume.
                    with _checkpoints:
                        f = _followed.get(log)
                        if f is not None and (not changed or (not f.lock.locked() and f.offset < READ and (not f.offset or log not in retry))):
                            _followed.pop(log)
            with _checkpoints:
                for _, log in listed:
                    with suppress(KeyError):
                        _followed.move_to_end(log)
                completed = [(log, f) for log, f in _followed.items() if f.whole]
                excess = max(0, len(completed) - FOLLOWED_LIMIT)
                # A reader that takes a lock now must check membership before reading.
                idle = (log for log, f in completed if not f.lock.locked())
                for log in itertools.islice(idle, excess):
                    _followed.pop(log)
                    _digests.pop(log, None)
        with_leads(rooms, accepted.leads)
        limits = plan(now) if status == "fresh" else None
        return (None, limits, [{"provider": "claude", "limits": limits}]) if status == "fresh" else (
            tokens(now, here=False), limits, [])
    return status, interrupted, codex_home, finish


@bounded(2)
def build_snapshot():
    now = time.time()
    accepted, published = _Accepted(), _lookup
    previous = published[0] if published else None
    status, interrupted, codex_home, finish = _collect_claude(now, previous, accepted)
    seats, claude_roots, shown = [], {}, set()
    for seat in accepted.seats:
        a = {**seat.row, "subagents": seat.row["subagents"].copy()}
        key = "claude:" + a["id"]
        claude_roots[key] = (a, seat.background) if seat.has_log and key not in claude_roots else None
        shown.add(a["id"])
        seats.append((key, a, seat.where, seat.sign))
    found, codex_names = {}, {}
    codex_home = codex_folder() if codex_home is ... else codex_home
    codex_rows = codex.read(studio=True, snapshot_time=now, home=codex_home)
    codex_limits, codex_totals = codex_rows.limits, codex_rows.tokens
    if interrupted and not codex_rows:
        raise interrupted
    for sid, row in codex_rows.named_items():
        if sid in shown:
            continue  # Claude takes precedence when both readers report the same id.
        a = {**row.agent, "subagents": row.agent["subagents"].copy()}
        try:
            where = _codex_project(row.cwd, codex_home)
        except Pending:
            where = UNPLACED[0]
        if codex_totals is not None and row.cwd in codex_totals:
            codex_names[row.cwd] = where
        sign = a["since"] if a["state"] == "Idle" and not a["subagents"] and now - a["since"] > HOME_SECONDS else None
        seats.append(("codex:" + sid, a, where, sign))
        found[sid] = row._replace(agent=a)
    roots = {"codex:" + sid: row.agent for sid, row in found.items()}
    for key, entry in claude_roots.items():
        if entry is not None and entry[0]["id"] not in codex_rows:
            roots[key] = entry[0]
    reports = helpers.reports(DATA, None, ACTIVE_SECONDS)
    transfers = helpers.resolve(reports, roots)
    if interrupted:
        prior = getattr(previous, "stamps", {})
        transfers = {child: parent for child, parent in transfers.items()
                     if (parent, child) in prior and 0 <= reports[parent, child] - prior[parent, child] <= ACTIVE_SECONDS}
    accepted.stamps = {(parent, child): reports[parent, child] for child, parent in transfers.items()}
    for child, parent in transfers.items():
        a = roots[parent]
        a["subagents"].append({key: roots[child][key] for key in ("id", "name", "family", "model", "effort", "state")})
    for parent in set(transfers.values()):
        a = roots[parent]
        a["subagents"].sort(key=lambda h: (h["name"], h["id"]))
        if parent in claude_roots:
            _wait_for(a, *claude_roots[parent][1])
    observed_rows, registered = set(), set()
    observed_keys = {key for key, *_ in seats if status == "fresh" or key.startswith("codex:")}
    rooms, home, accepted.panels = {}, [], {}
    for seat, (key, a, _, _) in zip(accepted.seats, seats):
        if key not in transfers:
            accepted.append((seat.listing, a["subagents"]))
            if interrupted:
                accepted.panels.setdefault(a["id"], {**a, **seat.fields})
    for key, a, where, sign in seats:
        if key in transfers:
            continue
        if sign is not None and not a["subagents"]:
            a = {**a, "project": where, "since": sign}
            home.append(a)
        else:
            rooms.setdefault(where, []).append(a)
        if key in observed_keys:
            observed_rows.add(id(a))
            if isinstance(where, Registered):
                registered.add(key)
    found = codex_rows.for_detail((sid, row) for sid, row in found.items() if "codex:" + sid not in transfers)
    for sid in [k for k, v in _rooms.items() if v[1] < now - KEEP_SECONDS]:  # not on one missed listing: the agent may be back
        del _rooms[sid]
    counts, limits, providers = finish(rooms)
    state = {"now": now, "today": None, "tokens": counts, "plan": limits, "home": sorted(home, key=lambda a: a["name"].lower()),
             "rooms": [{"project": name, "agents": people} for name, people in sorted(rooms.items(), key=lambda r: r[0].lower())],
             "usage": providers}
    if codex_limits or codex_totals is not None:
        usage = {"provider": "codex", "limits": codex_limits}
        if codex_totals is not None:
            usage["tokens"] = _codex_tokens(codex_totals, codex_names, codex_home)
        state["usage"].append(usage)
    observed_rooms = [{"project": room["project"], "agents": [a for a in room["agents"] if id(a) in observed_rows]}
                      for room in state["rooms"]]
    accepted.observed = {"now": now, "status": status, "observed": observed_keys, "attached": observed_keys & transfers.keys(),
                         "registered": registered,
                         "rooms": [room for room in observed_rooms if room["agents"]],
                         "home": [a for a in state["home"] if id(a) in observed_rows]}
    if interrupted:
        state["claudePending"] = True
    return state, (accepted, found)


def publish(lookup):
    global _lookup
    _lookup = lookup


def snapshot():
    state, lookup = build_snapshot()
    publish(lookup)
    return state


def detail(session_id):
    """The panel for one listed agent. The id is only matched, never turned into a path."""
    now, lookup = time.time(), _lookup
    if lookup is None:
        try:
            listed = listing()
            rows = ((agent, None) for agent in listed or [])
        except (_ClaudeNotFound, _ProjectsBlocked, Pending):
            return None
        found = {}
    else:
        rows, found = lookup
    entry = next(((agent, helpers) for agent, helpers in rows if agent.get("sessionId") == session_id), None)
    if entry is None:
        return codex.detail(session_id, found)
    if lookup is not None and session_id in getattr(rows, "panels", ()):
        return rows.panels[session_id]
    agent, published_helpers = entry
    log = _listed_log(listed, session_id) if lookup is None else transcript(session_id)
    seen = _cached(log, panel=True)  # once: each read of a long log moves on in it
    steps, message = panel_fields(seen["turns"])
    fields = {"steps": steps, "message": message}
    agent = describe(agent, now, session_info(), log, {**seen, "panel": fields}, published_helpers, remember=False)
    return {**agent, **fields}
