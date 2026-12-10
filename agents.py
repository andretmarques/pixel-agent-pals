"""Reads Claude Code's agents, what each is doing, its task list, its timing and the daily history.

Claude Code's files under ~/.claude are undocumented, so every read tolerates missing or half-written data.
"""
import json, mmap, os, re, shutil, subprocess, time
from collections import Counter
from pathlib import Path

HOME = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
DATA = Path(os.environ.get("PIXEL_AGENT_PALS_HOME") or Path.home() / ".local/share/pixel-agent-pals")  # key, history and settings
PROJECTS = HOME / "projects"
SESSIONS = HOME / "sessions"
HISTORY = DATA / "history.jsonl"
FAMILIES = ("fable", "opus", "sonnet", "haiku")
STATES = {"waiting": "Needs you", "blocked": "Needs you", "busy": "Working", "working": "Working"}
SYNTHETIC = "<synthetic>"
PLAN_TOOLS = {"mcp__ccd_turn__update_plan", "TodoWrite"}
VERBS = {"Edit": "Editing", "MultiEdit": "Editing", "Write": "Writing", "Read": "Reading"}
FIXED = {"AskUserQuestion": "Asking you a question"}
CAP = 8 << 20  # bytes read from the end of a transcript; a page never waits on more
TURNS = 60  # records of conversation kept for the activity and the details panel
ACTIVE_SECONDS = 120  # shortcut: a subagent counts as running if it wrote in the last 2 minutes, because many never record that they finished


def family(model):
    found = re.search("|".join(FAMILIES), model or "")
    return found[0] if found else "unknown"


def model_name(model):
    name = family(model)
    if name == "unknown":
        return "Unknown model"
    version = re.search(name + r"-(\d+)(?:-(\d{1,2}))?(?!\d)", model)
    return name.capitalize() + (" " + ".".join(filter(None, version.groups())) if version else "")


def project(cwd):
    """Folder name of the project, seen through worktrees and generated task folders."""
    if "/scratch-workspaces/" in cwd:
        return "No project"
    if cwd == str(Path.home()):
        return "Home folder"
    cwd = re.split(r"/\.claude/worktrees/|/task-workspaces/", cwd)[0]
    worktree = re.search(r"/([^/]+)-wt(/|$)", cwd)
    return worktree[1] if worktree else Path(cwd).name


def _message(rec):
    m = rec.get("message")
    return m if isinstance(m, dict) else {}


def _items(rec):
    """Content items of a record; a typed user message is a plain string, shown as one text item."""
    content = _message(rec).get("content")
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return [i for i in content if isinstance(i, dict)] if isinstance(content, list) else []


def _uses(rec):
    return [i for i in _items(rec) if i.get("type") == "tool_use"]


def _synthetic(rec):
    return rec.get("type") == "assistant" and _message(rec).get("model") == SYNTHETIC


def _scan(path, want):
    """Parsed records, newest first, from the last CAP bytes. Only lines holding one of `want` are parsed."""
    try:
        with open(path, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
            end, floor = len(m), max(0, len(m) - CAP)
            while end > floor:
                start = m.rfind(b"\n", 0, end) + 1
                line = m[start:end]
                end = start - 1
                if any(w in line for w in want):
                    try:
                        rec = json.loads(line)
                    except ValueError:
                        continue  # a half-written last line, or text quoted inside another record
                    if isinstance(rec, dict):
                        yield rec
    except (OSError, ValueError):
        return


def describe_tool(use):
    """One line for a tool call: its description, then verb and file, then its name."""
    inp = use.get("input") if isinstance(use.get("input"), dict) else {}
    name = use.get("name") or ""
    if isinstance(inp.get("description"), str) and inp["description"].strip():
        return inp["description"].strip()
    if name in VERBS and isinstance(inp.get("file_path"), str):
        return f"{VERBS[name]} {Path(inp['file_path']).name}"
    return FIXED.get(name) or "Using " + name.split("__")[-1].replace("_", " ")


def activity(turns):
    """What the newest reply is doing: its last tool call, or Thinking when it is only text."""
    for turn in reversed(turns):
        if turn.get("type") == "assistant":
            uses = _uses(turn)
            return describe_tool(uses[-1]) if uses else "Thinking"
    return "Thinking"


def progress(turns):
    """(done, total) of the newest task list, with the updates that came after it; None without a list."""
    items = None
    for turn in turns:
        for use in _uses(turn):
            inp = use.get("input") if isinstance(use.get("input"), dict) else {}
            if use.get("name") not in PLAN_TOOLS:
                continue
            if "items" in inp or "todos" in inp:
                full = inp.get("items", inp.get("todos"))
                if isinstance(full, list):
                    items = [i.get("status") if isinstance(i, dict) else "pending" for i in full]
            elif items is not None:
                if inp.get("advance"):
                    if "in_progress" in items:
                        items[items.index("in_progress")] = "completed"
                    if "pending" in items:
                        items[items.index("pending")] = "in_progress"
                for n in inp.get("done") or []:
                    if isinstance(n, int) and 1 <= n <= len(items):
                        items[n - 1] = "completed"
                if isinstance(inp.get("start"), int) and 1 <= inp["start"] <= len(items):
                    items[inp["start"] - 1] = "in_progress"
    return None if not items else (items.count("completed"), len(items))


def question(turns):
    """The newest question that has no answer yet, unless the person has typed since. Otherwise None."""
    pending = None
    for turn in turns:
        if turn.get("type") == "assistant":
            pending = next((u for u in _uses(turn) if u.get("name") == "AskUserQuestion"), pending)
        elif turn.get("type") == "user" and pending is not None:
            answered = any(i.get("type") == "tool_result" and i.get("tool_use_id") == pending.get("id") for i in _items(turn))
            typed = any(i.get("type") == "text" for i in _items(turn))
            if answered or typed:
                pending = None
    if pending is None:
        return None
    try:
        return pending["input"]["questions"][0]["question"].strip() or "Waiting for your answer"
    except (KeyError, IndexError, TypeError, AttributeError):
        return "Waiting for your answer"


EMPTY = {"turns": [], "plan": [], "model": None, "effort": None}


def digest(path):
    """What the page reads from one transcript."""
    turns = []
    for rec in _scan(path, [b'"type":"user"', b'"type":"assistant"']):
        if rec.get("type") in ("user", "assistant") and not _synthetic(rec):
            turns.append(rec)
            if len(turns) == TURNS:
                break
    plan = [r for r in _scan(path, [b"update_plan", b"TodoWrite"]) if any(u.get("name") in PLAN_TOOLS for u in _uses(r))]
    model, effort = next(((_message(r)["model"], r.get("effort")) for r in _scan(path, [b'"type":"assistant"'])
                          if r.get("type") == "assistant" and _message(r).get("model") not in (None, SYNTHETIC)), (None, None))
    return {"turns": turns[::-1], "plan": plan[::-1], "model": model, "effort": effort}


_digests, KEPT = {}, 64  # path -> (mtime, digest): only the newest version of a file, since each can hold megabytes


def _cached(path):
    if path is None:
        return EMPTY
    mtime, kept = modified(path), _digests.get(path)
    if kept and kept[0] == mtime:
        return kept[1]
    seen = digest(path)
    _digests.pop(path, None)
    _digests[path] = (mtime, seen)
    for old in list(_digests)[:-KEPT]:
        _digests.pop(old, None)
    return seen


def modified(path):
    try:
        return path.stat().st_mtime
    except OSError:
        return 0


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
            meta = json.loads(log.with_suffix(".meta.json").read_text())
        except (OSError, ValueError):
            meta = {}
        meta = meta if isinstance(meta, dict) else {}
        if meta.get("finished"):
            continue
        seen = _cached(log)
        model = seen["model"] or meta.get("model")
        found.append({"id": log.stem, "name": meta.get("description") or meta.get("agentType") or "Subagent", "family": family(model),
                      "model": model_name(model), "effort": seen["effort"] or meta.get("effort"), "state": "Working"})
    return sorted(found, key=lambda s: s["name"])


def describe(agent, now, sessions):
    sid = agent["sessionId"]
    info = sessions.get(sid, {})
    seen = _cached(transcript(sid))
    state = STATES.get(agent.get("status") or agent.get("state") or "", "Idle")
    asked = question(seen["turns"])
    if asked and agent.get("pid"):  # a session that was closed mid-question waits for nobody
        state = "Needs you"
    doing = "" if state == "Idle" else asked or "Waiting for you" if state == "Needs you" else activity(seen["turns"])
    bridge = info.get("bridgeSessionId")
    points = progress(seen["plan"])
    return {"id": sid, "name": agent.get("name") or "Unnamed agent", "family": family(seen["model"]),
            "model": model_name(seen["model"]), "effort": seen["effort"], "state": state,
            "activity": doing,
            "progress": list(points) if points else None,
            "since": info["statusUpdatedAt"] / 1000 if info.get("statusUpdatedAt") else None,
            "link": f"https://claude.ai/code/{bridge}" if isinstance(bridge, str) and bridge.startswith("session_") else None,
            "subagents": subagents(sid, now)}


def claude():
    """Where Claude Code is installed, also when a login service starts with a short PATH. None when it can't be found."""
    usual = [Path.home() / ".local/bin/claude", Path.home() / ".claude/local/claude", Path("/opt/homebrew/bin/claude"), Path("/usr/local/bin/claude")]
    return shutil.which("claude") or next((str(p) for p in usual if p.exists()), None)


def listing():
    done = subprocess.run([claude() or "claude", "agents", "--json"], capture_output=True, text=True, timeout=20, check=True)
    # A background agent left over from an old run has neither a process nor a transcript: nothing to show or open.
    return [a for a in json.loads(done.stdout) if a.get("pid") or transcript(a["sessionId"])]


def session_info():
    info = {}
    for f in SESSIONS.glob("*.json"):
        try:
            data = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and "sessionId" in data:
            info[data["sessionId"]] = data
    return info


def record(history, before, after, now):
    """Appends one line per main agent that stopped working since the previous snapshot."""
    if before is None:
        return
    def index(s):
        return {a["id"]: (a, room["project"]) for room in s["rooms"] for a in room["agents"]}
    old, new = index(before), index(after)
    lines = []
    for sid, (a, _) in new.items():
        if sid in old and old[sid][0]["state"] == "Working" and a["state"] == "Idle":
            was = old[sid][0]["since"]
            end = a["since"] or now
            lines.append({"at": now, "project": old[sid][1], "family": old[sid][0]["family"],
                          "seconds": max(0, int(end - was)) if was else 0})
    with history.open("a") as f:
        for line in lines:
            f.write(json.dumps(line) + "\n")


def recap(history, now):
    """Today's finished agents by model family, and the project with the most working seconds."""
    day = time.localtime(now)[:3]
    today = []
    try:
        for line in history.read_text().splitlines():
            try:
                entry = json.loads(line)
                if time.localtime(entry["at"])[:3] == day:
                    today.append((entry["project"], entry["family"], entry["seconds"]))
            except (ValueError, KeyError, TypeError):
                continue
    except OSError:
        pass
    seconds = Counter()
    for project_name, _, secs in today:
        seconds[project_name] += secs
    top = seconds.most_common(1)
    return {"finished": len(today), "models": dict(Counter(family_name for _, family_name, _ in today)),
            "busiest": top[0][0] if top and top[0][1] > 0 else None}


def snapshot():
    now = time.time()
    if PROJECTS.exists():
        os.listdir(PROJECTS)  # raises when the system blocks this folder; a search would only find nothing
    sessions = session_info()
    rooms = {}
    for agent in listing():
        rooms.setdefault(project(agent["cwd"]), []).append(describe(agent, now, sessions))
    return {"now": now, "today": recap(HISTORY, now),
            "rooms": [{"project": name, "agents": sorted(rows, key=lambda a: a["name"].lower())}
                      for name, rows in sorted(rooms.items(), key=lambda r: r[0].lower())]}


def detail(session_id):
    """The panel for one listed agent. The id is only matched, never turned into a path."""
    now = time.time()
    agent = next((a for a in listing() if a.get("sessionId") == session_id), None)
    if agent is None:
        return None
    turns = _cached(transcript(session_id))["turns"]
    steps, message = [], None
    for turn in reversed(turns):
        if turn.get("type") != "assistant":
            continue
        for item in reversed(_items(turn)):
            if item.get("type") == "tool_use" and len(steps) < 8:
                steps.append(describe_tool(item))
            elif item.get("type") == "text" and message is None and isinstance(item.get("text"), str):
                message = item["text"][:600]
    return {**describe(agent, now, session_info()), "steps": steps, "message": message}
