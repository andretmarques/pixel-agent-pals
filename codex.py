"""Lists recent Codex sessions as agents in the shape agents.describe returns.

Codex's files under $CODEX_HOME are undocumented, so every read tolerates missing or half-written data. Only the logs under
sessions/ and session_index.jsonl are opened, and only a few fields of them reach the result.
"""
import html, os, re, shlex, stat, time
from collections import namedtuple
from contextlib import suppress
from itertools import dropwhile, islice
from pathlib import Path

import agents  # looked up at call time: agents.py will import this module
from clean import INVISIBLE, PREFIX, _asked, _condense, _headline, _shorten, _title
from common import _number, parse
from shell import QUOTES
from turns import describe_tool

HEAD = 1_000_000  # bytes read from a log's start, as agents.first_request reads
TIERS = re.compile(r"(?<![a-z])(astra|sol|terra|luna)(?![a-z])")
WANT = re.compile(rb'"(?:task_started|task_complete|turn_aborted|turn_context|item_completed|token_count|custom_tool_call)')
CONTEXT_RECORD = re.compile(rb'"turn_context"')
INDEX_NAME = re.compile(rb'"thread_name"')
ENDS = {"task_complete", "turn_aborted"}
DOING = {"CommandExecution": "Running a command", "FileChange": "Editing files", "McpToolCall": "Using a tool"}
TRIVIA = r"\s|//[^\n]*(?=\n|$)|/\*(?:[^*]|\*(?!/))*\*/"
GAP = rf"(?:{TRIVIA})*"
OBJECT = re.compile(
    rf"{GAP}(?:text{GAP}\({GAP})?(?:await\b{GAP})?"
    rf"(?:[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*{GAP}\({GAP})?\{{", re.S
)
TOKEN = re.compile(
    rf"(?P<skip>{TRIVIA})|"
    r"""(?P<string>"[^"\\]*(?:\\.[^"\\]*)*"|'[^'\\]*(?:\\.[^'\\]*)*')"""
    r"""|(?P<word>[\w$]+)|(?P<symbol>\+\+|--|[^\w\s"'$])""",
    re.S
)
MEMBER_COLON = re.compile(rf"{GAP}:", re.S)
REGEX_LITERAL = re.compile(r"/(?:\\[^\n]|\[(?:\\[^\n]|[^\]\\\n])*\]|[^/\\\[\n])+/[a-z]*")
TEMPLATE_END = re.compile(r"\\.|`|\$\{", re.S)
WAITING = "Waiting for your answer"
SHELL_BOUNDARY = re.compile(QUOTES.pattern + r"|[<>]&|&>|(?P<boundary><<|[;&|\n])", re.S)
PULL_ENDPOINT = re.compile(r"/?repos/[^/\s]+/[^/\s]+/pulls")
ASSIGNMENT = re.compile(r"[A-Za-z_]\w*=")
API_FIELDS = {"-f", "-F", "--field", "--raw-field"}
API_VALUES = API_FIELDS | {"-X", "--method", "-H", "--header", "-q", "--jq", "-t", "--template", "--hostname", "--cache", "--input"}
RootFacts = namedtuple("RootFacts", "sid ctx cwd asked life doing ask steps message context pulls calls")
HelperFacts = namedtuple("HelperFacts", "sid ctx parent nickname")


def family(model):
    found = TIERS.search(model.lower()) if isinstance(model, str) else None
    return f"codex-{found[1]}" if found else "codex"


def model_name(model):
    tier = family(model).partition("-")[2]
    version = re.search(r"gpt-(\d+(?:\.\d+)?)", model, re.I) if tier else None
    return " ".join(filter(None, ("Codex", tier.title(), version[1] if version else None)))


def _parts(path, size, head_limit):
    cap = agents.CAP
    with open(path, "rb", buffering=0) as f:
        if size <= cap:
            tail = f.read(size)
            head = tail[:head_limit]
        else:
            head = f.read(min(head_limit, cap // 2))
            allowance = cap - len(head)
            f.seek(size - allowance)
            tail = f.read(allowance).partition(b"\n")[2]  # the first byte is lookbehind
    if len(head) < size:
        head = head.rpartition(b"\n")[0]
    return head, tail


def _scan(tail, want):
    for line in reversed(tail.split(b"\n")):
        if want.search(line):
            try:
                rec = parse(line)
            except ValueError:
                continue
            if isinstance(rec, dict):
                yield rec


def _names(home):
    """Thread id -> the name Codex gave it, the newest line first."""
    names, index = {}, home / "session_index.jsonl"
    try:
        st = index.lstat()
        if not stat.S_ISREG(st.st_mode):
            return names
        _, tail = _parts(index, st.st_size, 0)
    except OSError:
        return names
    # shortcut: only the last agents.CAP bytes of the index are read, so a name written before them is not found; upgrade if an index grows that big
    for rec in _scan(tail, INDEX_NAME):
        if isinstance(rec.get("id"), str) and isinstance(rec.get("thread_name"), str):
            names.setdefault(rec["id"], rec["thread_name"])
    return names


def _dict(value):
    return value if isinstance(value, dict) else {}


def _payload(rec):
    return _dict(rec.get("payload"))


def _head(head):
    """The session_meta payload, the first request and the first turn_context payload, from a log's start."""
    lines = head.split(b"\n")
    meta, asked, first = {}, None, {}
    try:
        rec = parse(lines[0])
        meta = _payload(rec) if isinstance(rec, dict) and rec.get("type") == "session_meta" else {}
    except ValueError:
        pass
    no_request = b'"UserMessage"' not in head
    for line in lines[1:]:
        if first and (asked is not None or no_request):
            break
        if b'"UserMessage"' not in line and b'"turn_context"' not in line:
            continue
        try:
            rec = parse(line)
        except ValueError:
            continue
        if not isinstance(rec, dict):
            continue
        p = _payload(rec)
        if rec.get("type") == "turn_context":
            first = first or p
        elif asked is None and isinstance(p.get("item"), dict) and p["item"].get("type") == "UserMessage" and isinstance(p["item"].get("content"), list):
            said = "\n".join(c["text"] for c in p["item"]["content"] if isinstance(c, dict) and isinstance(c.get("text"), str))
            asked = _condense(_headline(_asked(said))) or None
    return meta, asked, first


def _string(token):
    if token.startswith("'"):
        body = re.sub(r'\\.|"', lambda m: {"\\'": "'", '"': '\\"'}.get(m[0], m[0]), token[1:-1])
        token = '"' + body + '"'
    try:
        return parse(token)
    except ValueError:
        return None


def _question(text):
    """Read complete members of the argument object without interpreting their expressions."""
    start = OBJECT.match(text)
    if not start:
        return None
    pos, stack, fields = start.end(), [], {}
    member_start = True
    key = literal = None
    value_seen = ends_value = False
    while pos < len(text):
        if stack and stack[-1] == "`":
            end = TEMPLATE_END.search(text, pos)
            if not end:
                break
            pos = end.end()
            if end[0] == "`":
                stack.pop()
                ends_value = True
            elif end[0] == "${":
                stack.append("}")
                ends_value = False
            continue
        token = TOKEN.match(text, pos)
        if not token:
            break
        pos, kind, value = token.end(), token.lastgroup, token[0]
        if kind == "skip":
            continue
        if not stack and value in (",", "}"):
            if key is not None and value_seen:
                fields[key] = _string(literal) if literal is not None else None
            if value == "}":
                break
            member_start = True
            key = literal = None
            value_seen = ends_value = False
            continue
        if member_start:
            member_start = False
            candidate = _string(value) if kind == "string" else value
            if kind in ("word", "string") and candidate in ("sandbox_permissions", "justification"):
                colon = MEMBER_COLON.match(text, pos)
                if colon:
                    pos, key = colon.end(), candidate
                    continue
        if key is not None and not stack:
            literal = value if not value_seen and kind == "string" else None
            value_seen = True
        if value == "/" and not ends_value:
            regex = REGEX_LITERAL.match(text, token.start())
            if not regex:
                break
            pos, ends_value = regex.end(), True
            continue
        if value in ("{", "[", "(", "`"):
            stack.append({"{": "}", "[": "]", "(": ")", "`": "`"}[value])
        elif value in ("}", "]", ")"):
            if not stack or value != stack.pop():
                break
        if value not in ("++", "--"):
            ends_value = kind in ("word", "string") or value in ("}", "]", ")", "`")
    if fields.get("sandbox_permissions") == "require_escalated":
        return _title(fields.get("justification") or "") or WAITING
    return None


def _slim(p):
    """The fields of a turn_context that _read uses, so the cache holds no large payload."""
    return {k: p[k] for k in ("model", "effort", "cwd") if isinstance(p.get(k), str)}


def _text(value):
    return value if isinstance(value, str) else ""


def _changes(item):
    changes = item.get("changes")
    if isinstance(changes, list):
        return (_dict(entry).get("path") for entry in changes)
    return iter(_dict(changes))


def _step(kind, item):
    if kind == "CommandExecution":
        name, inp = "Bash", {"description": _text(item.get("command"))}
    elif kind == "FileChange":
        path = next((p for p in _changes(item) if isinstance(p, str) and p.strip()), "")
        name, inp = "Edit", {"file_path": path}
    else:
        name, inp = _text(item.get("tool")).strip(), {}
    if name and (not inp or any(v.strip() for v in inp.values())):
        return _title(describe_tool({"name": name, "input": inp})) or DOING[kind]
    return DOING[kind]


def _context(payload):
    info = _dict(payload.get("info"))
    used = _dict(info.get("last_token_usage")).get("total_tokens")
    window = info.get("model_context_window")
    if _number(used) and _number(window) and used >= 0 and window > 0:
        return round(float(min(used, window) / window), 2)
    return None


def _creates_pull(command):
    if "gh" not in command:
        return False
    start = 0
    for boundary in SHELL_BOUNDARY.finditer(command + "\n"):
        separator = boundary["boundary"]
        if not separator:
            continue
        part = command[start:boundary.start()]
        start = boundary.end()
        try:
            words = shlex.split(part, comments=True)
        except ValueError:
            return False
        words = dropwhile(ASSIGNMENT.match, words)
        if next(words, "").rsplit("/", 1)[-1] == "gh":
            subcommand = next(words, "")
            if subcommand == "pr" and next(words, "") == "create":
                return True
            if subcommand == "api" and _posts_pull(words):
                return True
        if separator == "<<":
            break  # shortcut: stop before a here-document body, upgrade if PR calls after it need links
    return False


def _posts_pull(words):
    endpoint = method = None
    fields = False
    for word in words:
        flag, equals, value = word.partition("=")
        if flag in API_VALUES:
            arg = value if equals else next(words, "")
            if flag in ("-X", "--method"):
                method = arg
            elif flag in API_FIELDS:
                fields = True
        elif word.startswith("-X"):
            method = word[2:]
        elif not word.startswith("-"):
            if endpoint is not None:
                return False
            endpoint = word
    return bool(endpoint and PULL_ENDPOINT.fullmatch(endpoint) and (method == "POST" or method is None and fields))


def _call_paths(kind, item):
    if kind == "CommandExecution":
        paths = agents._paths([_text(item.get("cwd")), _text(item.get("command"))])
    else:
        paths = (p for p in _changes(item) if isinstance(p, str) and p.strip())
    return tuple(p for p in islice(paths, agents.PATHS) if len(p) < agents.LONGEST)


def _safe_path(path, home):
    if len(path) >= agents.LONGEST or not os.path.isabs(path):
        return None
    try:
        path.encode("utf-8")
        with suppress(FileNotFoundError):
            os.stat(path)
        real = os.path.realpath(path)
        return None if agents._walk_unsafe(real, home) else real
    except (OSError, ValueError):
        return None


def _projects(calls, cwd, home):
    if not calls:
        return []
    found, memo, own = [], {}, None
    start = _safe_path(cwd or "", home)
    for edits, paths in calls:
        names = {}
        for path in paths:
            try:
                p = os.path.expanduser(path)
            except (OSError, ValueError):
                continue
            if edits and start and not os.path.isabs(p):
                p = os.path.join(start, p)
            if p not in memo and len(memo) < agents.LOOKUPS:
                real = _safe_path(p, home)
                if real is None:
                    continue
                name = agents.repository(real)
                if not name and start and (real + "/").startswith(start.rstrip("/") + "/"):
                    if own is None:
                        own = agents.project(start)
                    name = own
                memo[p] = name
            name = memo.get(p)
            if name and name not in agents.UNPLACED:
                names[name] = None
        if names:
            found.append(list(names))
            if len(found) == agents.CALLS:
                break
    return found


def _parse(path, size):
    """Facts that depend only on this version of the log."""
    head, tail = _parts(path, size, HEAD)
    meta, asked, first = _head(head)
    sid, source = meta.get("id"), meta.get("source")
    if not isinstance(sid, str):
        return None
    if isinstance(source, dict) and "subagent" in source:
        spawn = _dict(_dict(source["subagent"]).get("thread_spawn"))
        parent, name = spawn.get("parent_thread_id"), spawn.get("agent_nickname")
        if not isinstance(parent, str) or not parent:
            return None
        ctx = next((_payload(r) for r in _scan(tail, CONTEXT_RECORD) if r.get("type") == "turn_context"), {})
        return HelperFacts(sid, _slim(ctx) or _slim(first), parent, _title(_text(name)))
    life = ctx = doing = ask = None
    outputs, looked, current = set(), False, True
    steps, pulls, calls, context, message = [], [], [], None, None
    remaining = agents.LOOK_BACK
    for rec in _scan(tail, WANT):
        top, p = rec.get("type"), _payload(rec)
        kind = p.get("type") if top in ("event_msg", "response_item") else top
        item = _dict(p.get("item")) if top == "event_msg" and kind == "item_completed" else {}
        what = item.get("type")
        if isinstance(what, str) and what in DOING:
            if len(steps) < 8:
                steps.append(_step(what, item))
            if remaining:
                remaining -= 1
                if what != "McpToolCall":
                    calls.append((what == "FileChange", _call_paths(what, item)))
            if what == "CommandExecution" and len(pulls) < agents.PULLS:
                output = _text(item.get("aggregated_output")) or _text(item.get("aggregatedOutput"))
                if output and _creates_pull(_text(item.get("command"))):
                    link = agents.PULL.search(output[:20_000])
                    if link and link[0] not in pulls:
                        pulls.append(link[0])
        if top == "event_msg" and kind == "token_count" and context is None:
            context = _context(p)
        if top == "event_msg" and kind == "task_complete" and message is None:
            said = _text(p.get("last_agent_message"))[:PREFIX]
            if said:
                message = _shorten(INVISIBLE.sub("", html.unescape(said))).strip()[:600] or None
        if not current:
            continue
        if top == "event_msg" and isinstance(kind, str) and (kind == "task_started" or kind in ENDS):
            life = life or (kind, agents._when(rec))
            current = kind != "task_started"
        elif top == "turn_context":
            ctx = ctx or p
        elif kind == "item_completed" and doing is None and isinstance(what, str):
            doing = DOING.get(what, "Thinking")
        elif kind == "custom_tool_call_output" and isinstance(p.get("call_id"), str):
            outputs.add(p["call_id"])
        elif kind == "custom_tool_call" and p.get("name") == "exec" and not looked:
            looked = True  # only the newest exec call can be waiting
            args, cid = p.get("input"), p.get("call_id")
            if isinstance(args, str) and isinstance(cid, str) and cid not in outputs:
                why = _question(args)
                if why:
                    ask = (agents._when(rec), why)
    return RootFacts(sid, _slim(ctx or first), meta.get("cwd"), asked, life, doing, ask, steps, message, context, pulls, calls)


_cache = {}  # not locked: one thread reads snapshots. path -> ((size, mtime, agents.CAP), _parse result); a log is read again only when its key changes


def _read(path, size, mtime):
    key = (size, mtime, agents.CAP)
    hit = _cache.get(path)
    if hit is None or hit[0] != key:
        hit = _cache[path] = key, _parse(path, size)
    return hit[1]


def _root_agent(facts, size, mtime, now, names):
    sid, ctx, life, ask = facts.sid, facts.ctx, facts.life, facts.ask
    model = ctx.get("model")
    ended = life is not None and life[0] in ENDS
    started = life is None and size > agents.CAP or life is not None and not ended  # a turn older than the tail is still running
    working = started and now - mtime <= agents.HOME_SECONDS  # shortcut: no pid in the logs, so a killed Codex shows Working up to HOME_SECONDS; upgrade if Codex writes its process
    state = ("Needs you" if ask else "Working") if working else "Idle"
    name = _title(names[sid], True) if isinstance(names.get(sid), str) else None
    stamps = [ask[0] if state == "Needs you" else None, life[1] if life else None, mtime]
    return {"id": sid, "name": name or facts.asked or "Unnamed agent", "family": family(model), "model": (_title(model) if model else None) or "Unknown model",
             "effort": ctx.get("effort"), "state": state,
             "activity": "" if state == "Idle" else ask[1] if state == "Needs you" else facts.doing or "Thinking",
             "done": state == "Idle" and ended and life[0] == "task_complete", "context": None, "trouble": False, "pulls": [],
             "progress": None, "since": float(next(s for s in stamps if s is not None)), "link": None, "subagents": [], "lead": None, "team": None}


def _collect(now, enriched):
    now = time.time() if now is None else now
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser()
    folder = home / "sessions"
    try:
        paths = [] if folder.is_symlink() else list(folder.glob("*/*/*/rollout-*.jsonl"))
    except OSError:
        paths = []
    inside = os.path.realpath(folder) + os.sep
    logs = []
    for p in paths:
        try:
            st = p.stat()
        except OSError:
            continue  # removed after the listing
        if stat.S_ISREG(st.st_mode) and now - st.st_mtime <= agents.KEEP_SECONDS and os.path.realpath(p).startswith(inside):  # a link out of sessions/ is not followed
            logs.append((st.st_mtime, st.st_size, p))
    for gone in set(_cache) - {p for _, _, p in logs}:
        _cache.pop(gone, None)
    names = _names(home) if logs else {}
    roots, children, seen = {}, {}, set()
    for mtime, size, p in sorted(logs, key=lambda x: -x[0]):
        try:
            facts = _read(p, size, mtime)
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            continue  # one damaged log never empties the list
        if facts is None:
            continue
        sid = facts.sid
        if sid in seen:
            continue
        seen.add(sid)
        if isinstance(facts, RootFacts):
            agent = _root_agent(facts, size, mtime, now, names)
            cwd = facts.ctx.get("cwd", facts.cwd)
            cwd = cwd if isinstance(cwd, str) else None
            if enriched:
                agent.update(model=model_name(facts.ctx.get("model")), context=facts.context, pulls=list(facts.pulls))
                roots[sid] = (agent, cwd, _projects(facts.calls, cwd, home), list(facts.steps), facts.message)
            else:
                roots[sid] = (agent, cwd)
        elif enriched:
            model = facts.ctx.get("model")
            helper = {"id": sid, "name": facts.nickname or "Subagent", "family": family(model), "model": model_name(model),
                      "effort": facts.ctx.get("effort"), "state": "Working"}
            children[sid] = (facts.parent, mtime, helper)
    if children:
        _attach(roots, children, now)
    return roots


def _attach(roots, children, now):
    resolved = {sid: sid for sid in roots}
    for sid, (_, mtime, agent) in children.items():
        if now - mtime > agents.ACTIVE_SECONDS:
            continue
        chain, current = set(), sid
        while current in children and current not in resolved and current not in chain:
            chain.add(current)
            current = children[current][0]
        root = resolved.get(current)
        resolved.update(dict.fromkeys(chain, root))
        if root is not None:
            roots[root][0]["subagents"].append(agent)
    for agent, *_ in roots.values():
        agent["subagents"].sort(key=lambda helper: helper["name"])


def sessions(now=None):
    """(agent, folder) pairs for recent Codex sessions, newest log first."""
    return list(_collect(now, False).values())


def read(now=None):
    """Rows for a snapshot, newest root first."""
    return _collect(now, True)


def detail(session_id, rows):
    row = rows.get(session_id)
    if row is not None:
        agent, _, _, steps, message = row
        return {**agent, "steps": steps, "message": message}
    return None
