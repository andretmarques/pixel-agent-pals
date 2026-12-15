"""Claude project coordinators stand in the strip with a name tag. Their threads keep their rooms and use desks."""
import html, os, re, stat, threading

from common import _items, cache_hit, parse, plural
from clean import INVISIBLE, _shorten


LEAD = "Project coordinator"
RELAY = re.compile(r'<relay\b(?=[^>]*\bfrom="coordinator")[^>]*\bsession="(session_[A-Za-z0-9]{1,64})"')
# A thread's system prompt names its Claude project: Project: "Name" (id: `chan_...`). The id is shared by every thread of the project,
# while the session that sent the note can be the coordinator, a coordinator that replaced it, or a cloud thread working on this computer.
PROJECT = re.compile(r'Project: "(.{1,400}?)" \(id: `(chan_[A-Za-z0-9]{1,64})`\)')
_leads = {}  # path -> (size when read, coordinator id, final, project observation)
lead_names = {}  # Claude project id -> its name
_lead_lock = threading.Lock()


def _project_of(rec):
    """Return (cleaned name, project ID, source name) from an attachment's system prompt, or None."""
    prompt = rec.get("attachment", {}).get("systemPrompt") if isinstance(rec.get("attachment"), dict) else None
    for part in prompt if isinstance(prompt, list) else [prompt]:
        text = part.get("text") if isinstance(part, dict) else part
        found = PROJECT.search(text) if isinstance(text, str) else None
        if found:
            return " ".join(_shorten(INVISIBLE.sub("", html.unescape(found[1]))).split()), found[2], found[1]
    return None


def coordinator(path, *, remember=True):
    """Return None unless the thread opens with a recognized Claude Code coordinator relay. A note typed by a person is ignored.
    With a recognized relay, return the valid project ID from the system prompt even if the cleaned project name is empty.
    If the prompt has no valid project ID, return the sending session ID. Threads in the same project share a coordinator ID
    even when different sessions sent their relays."""
    return _observation(path, remember=remember)[0]


def _observation(path, *, remember=True):
    try:
        info = path.stat()
        size = info.st_size
        kept = _leads.get(path)
        if cache_hit(kept, size):
            return kept[1], kept[3], info
        with open(path, "rb") as f:
            lines = f.read(1_000_000).split(b"\n")
    except (OSError, AttributeError):
        return None, None, None
    sender, project, decided, seen = None, None, False, 0
    for line in lines:
        if b'"type":"attachment"' in line and b"chan_" in line:
            try:
                rec = parse(line)
            except ValueError:
                continue
            project = project or (_project_of(rec) if isinstance(rec, dict) and not rec.get("isSidechain") else None)
        elif not decided and b'"type":"user"' in line:
            try:
                rec = parse(line)
            except ValueError:
                continue
            if not isinstance(rec, dict) or rec.get("type") != "user" or rec.get("isSidechain"):
                continue
            said = "\n".join(i["text"] for i in _items(rec) if i.get("type") == "text" and isinstance(i.get("text"), str)).lstrip()
            relay = RELAY.match(said) if (rec.get("isMeta") or rec.get("projectsSession") is True) else None
            seen += 1
            if relay or not rec.get("isMeta") or seen == 20:  # the first request decides
                sender, decided = relay and relay[1], True
                if not sender:
                    break
        if decided and project:
            break
    found = sender and (project[1] if project else sender)
    # A thread's project can be named after its note, so a log still growing is read again until it is, or until it is too long.
    final = (decided and (not sender or project is not None)) or size >= 1_000_000
    project = project if sender else None
    if remember:
        with _lead_lock:
            if project is not None:
                lead_names[project[1]] = project[0]
            _leads[path] = (size, found, final, project)
    return found, project, info


def prune_leads(keep):
    with _lead_lock:
        for path in _leads.keys() - keep:
            del _leads[path]
        projects = {project[1] for _, _, _, project in _leads.values() if project is not None}
        for project in lead_names.keys() - projects:
            del lead_names[project]


def replaced(logs):
    """Replacement requires two distinct project IDs with the same source name. Each ID's known listed logs must be readable
    regular files and supply exactly one source spelling for its selected nonempty display label. The older ID's last
    modification must strictly precede the newer ID's first. A quiet log can hide a busy thread, so this shortcut can miss overlapping work.
    Revisit this rule if people need to run same-name projects together. On the first snapshot without the thread, history can
    close a known Working stretch. Earlier entries stay, and continued absence adds nothing. If no snapshot saw it Working,
    there is no stretch to close."""
    spans, spellings = {}, {}
    incomplete = set()
    for log in logs:
        lead, project, info = _observation(log)
        # A cached ID can flag an incomplete span, but its spelling cannot prove replacement.
        if info is None:
            kept = _leads.get(log)
            if kept:
                incomplete.add(kept[1])
            continue
        if project is None:
            continue
        if not stat.S_ISREG(info.st_mode) or not os.access(log, os.R_OK):
            incomplete.add(lead)
            continue
        mtime = info.st_mtime
        label, _, source = project
        first, last = spans.get(lead, (mtime, mtime))
        spans[lead] = min(first, mtime), max(last, mtime)
        if label:
            spellings.setdefault((lead, label), set()).add(source)
    eligible = {}
    for lead in spans:
        choices = spellings.get((lead, lead_names.get(lead)), ())
        if lead not in incomplete and len(choices) == 1:
            eligible[lead] = next(iter(choices))
    return {old for old, source in eligible.items() for new, other in eligible.items()
            if source == other and spans[old][1] < spans[new][0]}


def with_leads(rooms, labels=None):
    """Adds each coordinator to the room with the most of its threads. Ties go to the first room by name, ignoring case.
    The function groups the coordinator with its threads already in that room. Threads in other rooms stay there.
    The coordinator stands in the strip at the right end of the first row. Its name tag shows the cleaned project name
    or "In the cloud" if the name is missing or empty. Threads keep their desks.
    `rooms` maps a project to its agents, each with a `lead`. The function changes `rooms` in place.
    Use the supplied label sample, or the live names when no sample was supplied."""
    labels = lead_names if labels is None else labels
    teams = {}
    for where, people in sorted(rooms.items(), key=lambda r: r[0].lower()):
        for a in people:
            if a.get("lead"):
                teams.setdefault(a["lead"], {}).setdefault(where, []).append(a)
    for lead, by_room in teams.items():
        where = max(by_room, key=lambda r: len(by_room[r]))  # the first by name of those with the most
        team = sorted((a for people in by_room.values() for a in people), key=lambda a: a["name"].lower())
        busy = [a for a in team if a["state"] != "Idle"]  # it waits while any of its threads works or asks
        rooms.setdefault(where, []).append({"id": lead, "name": LEAD, "family": "unknown", "model": labels.get(lead) or "In the cloud", "effort": None,
                             "state": "Waiting" if busy else "Idle", "activity": f"Waiting on {plural(len(busy), 'thread')}" if busy else "",
                             "done": False, "context": None, "trouble": False, "pulls": [],
                             "progress": None, "since": None, "link": f"https://claude.ai/code/project/{lead}" if lead.startswith("chan_") else f"https://claude.ai/code/{lead}", "action": "claude", "subagents": [],
                             "lead": None, "team": [a["id"] for a in team]})
    for where, people in rooms.items():
        here = {a["id"] for a in people if a["team"]}
        first = {}
        for a in sorted(people, key=lambda a: a["name"].lower()):
            if a["lead"] in here:
                first.setdefault(a["lead"], a["name"].lower())

        def seat(a):
            if a["team"] and a["id"] in first:
                return first[a["id"]], 0, ""
            if a["lead"] in first:
                return first[a["lead"]], 1, a["name"].lower()
            return a["name"].lower(), 2, ""
        people.sort(key=seat)
    return rooms
