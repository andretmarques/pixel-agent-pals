"""Claude project coordinators stand in the strip with a name tag; their threads keep their rooms and use desks."""
import html, re

from common import _items, modified, parse, plural
from clean import INVISIBLE, _shorten


LEAD = "Project coordinator"
RELAY = re.compile(r'<relay\b(?=[^>]*\bfrom="coordinator")[^>]*\bsession="(session_[A-Za-z0-9]{1,64})"')
# A thread's system prompt names its Claude project: Project: "Name" (id: `chan_...`). The id is shared by every thread of the project,
# while the session that sent the note can be the coordinator, a coordinator that replaced it, or a cloud thread working on this computer.
PROJECT = re.compile(r'Project: "(.{1,400}?)" \(id: `(chan_[A-Za-z0-9]{1,64})`\)')
_leads = {}  # path -> (size when read, coordinator id, final)
lead_names = {}  # Claude project id -> its name


def _project_of(rec):
    """(name, id) of the Claude project an attachment record's system prompt names, or None."""
    prompt = rec.get("attachment", {}).get("systemPrompt") if isinstance(rec.get("attachment"), dict) else None
    for part in prompt if isinstance(prompt, list) else [prompt]:
        text = part.get("text") if isinstance(part, dict) else part
        found = PROJECT.search(text) if isinstance(text, str) else None
        if found:
            return " ".join(_shorten(INVISIBLE.sub("", html.unescape(found[1]))).split()), found[2]
    return None


def coordinator(path):
    """The project coordinator shown by the name tag. Use the project's id when its system prompt names one. Otherwise, use the
    cloud session that sent the note. If neither source identifies a coordinator, return None. Claude Code marks that note as its
    own text, so a person typing one is never taken for a coordinator. Every thread of a project shares one coordinator identity,
    however many sessions sent their notes."""
    try:
        size = path.stat().st_size
        kept = _leads.get(path)
        if kept and (kept[2] or kept[0] == size):
            return kept[1]
        with open(path, "rb") as f:
            lines = f.read(1_000_000).split(b"\n")
    except (OSError, AttributeError):
        return None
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
    if found and project:
        lead_names[project[1]] = project[0]
    # A thread's project can be named after its note, so a log still growing is read again until it is, or until it is too long.
    final = (decided and (not sender or project is not None)) or size >= 1_000_000
    _leads[path] = (size, found, final)
    return found


def replaced(logs):
    """Same-name project ids hidden by a newer project. The latest listed log modification for one id must strictly precede the
    earliest for the other; ties and overlapping ranges do not qualify. A quiet log can hide a busy thread, so this shortcut can
    miss overlapping work. Revisit this rule if people need to run same-name projects together. On the first snapshot without the
    thread, history can close a known Working stretch; earlier entries stay, and continued absence adds nothing. If no snapshot saw
    it Working, there is no stretch to close."""
    spans = {}
    for log in logs:
        lead = coordinator(log)  # fills lead_names
        if lead and lead_names.get(lead):  # not a cloud session, and not a name that cleans to nothing
            first, last = spans.get(lead, (float("inf"), 0))
            spans[lead] = (min(first, modified(log)), max(last, modified(log)))
    return {old for old, (_, last) in spans.items() for new, (first, _) in spans.items() if lead_names[old] == lead_names[new] and last < first}


def with_leads(rooms):
    """Adds each coordinator to the room with the most of its threads, breaking ties by room name, and groups it with the threads
    already there. Threads in other rooms stay there. The coordinator stands in the strip at the right end of the first row with
    its project name tag. Threads keep their desks. `rooms` maps a project to its agents, each with a `lead`. The function changes
    `rooms` in place."""
    teams = {}
    for where, people in sorted(rooms.items(), key=lambda r: r[0].lower()):
        for a in people:
            if a.get("lead"):
                teams.setdefault(a["lead"], {}).setdefault(where, []).append(a)
    for lead, by_room in teams.items():
        where = max(by_room, key=lambda r: len(by_room[r]))  # the first by name of those with the most
        team = sorted((a for people in by_room.values() for a in people), key=lambda a: a["name"].lower())
        busy = [a for a in team if a["state"] != "Idle"]  # it waits while any of its threads works or asks
        rooms.setdefault(where, []).append({"id": lead, "name": LEAD, "family": "unknown", "model": lead_names.get(lead) or "In the cloud", "effort": None,
                             "state": "Waiting" if busy else "Idle", "activity": f"Waiting on {plural(len(busy), 'thread')}" if busy else "",
                             "done": False, "context": None, "trouble": False, "pulls": [],
                             "progress": None, "since": None, "link": f"https://claude.ai/code/project/{lead}" if lead.startswith("chan_") else f"https://claude.ai/code/{lead}", "subagents": [],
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
