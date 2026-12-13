"""Lists recent Codex sessions as agents in the shape agents.describe returns.

Codex's files under $CODEX_HOME are undocumented, so every read tolerates missing or half-written data. Only the logs under
sessions/ and session_index.jsonl are opened, and only a few fields of them reach the result.
"""
import html, os, re, stat, time, unicodedata
from collections import namedtuple
from contextlib import suppress
from itertools import islice
from pathlib import Path

import agents  # looked up at call time: agents.py will import this module
from clean import INVISIBLE, PREFIX, _asked, _condense, _headline, _shorten, _title
from common import _number, parse
from turns import describe_tool

HEAD = 1_000_000  # bytes read from a log's start, as agents.first_request reads
TIERS = re.compile(r"(?<![a-z])(astra|sol|terra|luna)(?![a-z])")
WANT = re.compile(rb'"(?:task_started|task_complete|turn_aborted|turn_context|item_completed|token_count|custom_tool_call)')
CONTEXT_RECORD = re.compile(rb'"turn_context"')
INDEX_NAME = re.compile(rb'"thread_name"')
ENDS = {"task_complete", "turn_aborted"}
DOING = {"CommandExecution": "Running a command", "FileChange": "Editing files", "McpToolCall": "Using a tool"}
JS_LINES = "\r\n\u2028\u2029"
JS_SPACE = re.compile(r"[\t\v\f \r\n\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff]+")
JS_LINE_END = re.compile(r"[\r\n\u2028\u2029]")
JS_START = "$_\u1885\u1886\u2118\u212e\u309b\u309c"
JS_CONTINUE = "\u00b7\u0387\u1369\u136a\u136b\u19da\u200c\u200d\u30fb\uff65"
JS_IDENTIFIERS = {"id", "escaped-id"}
JS_PROPERTY = JS_IDENTIFIERS | {"string", "number"}
JS_RESERVED = set("""break case catch class const continue debugger default do else enum export extends finally for function if
    import in instanceof let new return super switch throw try var while with yield implements interface package private protected public static""".split())
JS_DIGITS = {base: re.compile(rf"[{digits}]+") for base, digits in (
    ("x", "0-9a-fA-F"), ("o", "0-7"), ("b", "01"), ("d", "0-9")
)}
JS_HEX = {size: re.compile(rf"[0-9a-fA-F]{{{size}}}") for size in (2, 4)}
JS_CODEPOINT = re.compile(r"\{0*([0-9a-fA-F]{1,6})\}")
JS_CHUNK = {
    "'": re.compile(r"['\\\r\n]"),
    '"': re.compile(r'["\\\r\n]'),
    "`": re.compile(r"[`\\\r]|\$\{"),
}
JS_OPERATOR = re.compile(r"\.\.\.|===|!==|>>>|==|!=|<=|>=|&&|\|\||\?\?|<<|>>|\*\*|\+\+|--|[+*/%~!<>=&|^?:.,;(){}\[\]-]")
JS_PREFIX = {"+", "-", "!", "~", "typeof", "void", "delete", "await"}
JS_BINARY = set("+ - * / % ** < <= > >= == != === !== & | ^ << >> >>> && || ?? in instanceof".split())
WAITING = "Waiting for your answer"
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


def _js_identifier(char, first=False):
    category = unicodedata.category(char)
    if char in JS_START or (char != "\u2e2f" and (category.startswith("L") or category == "Nl")):
        return True
    return not first and (category in ("Mn", "Mc", "Nd", "Pc") or char in JS_CONTINUE)


class _Exec:
    def __init__(self, text):
        self.text = text
        self.pos = 0

    def _hex(self, size):
        match = JS_HEX[size].match(self.text, self.pos)
        if not match:
            raise ValueError
        self.pos = match.end()
        return chr(int(match[0], 16))

    def _unicode(self):
        if self.text.startswith("{", self.pos):
            match = JS_CODEPOINT.match(self.text, self.pos)
            if not match:
                raise ValueError
            self.pos = match.end()
            return chr(int(match[1], 16))
        return self._hex(4)

    def _escape(self):
        if self.pos == len(self.text):
            raise ValueError
        char = self.text[self.pos]
        self.pos += 1
        if char in JS_LINES:
            if char == "\r" and self.text.startswith("\n", self.pos):
                self.pos += 1
            return ""
        if char == "x":
            return self._hex(2)
        if char == "u":
            return self._unicode()
        if char == "0" and not JS_DIGITS["d"].match(self.text, self.pos):
            return "\0"
        if char in "0123456789":
            raise ValueError
        return {"b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v"}.get(char, char)

    def quoted(self, quote):
        parts = []
        while match := JS_CHUNK[quote].search(self.text, self.pos):
            parts.append(self.text[self.pos:match.start()])
            self.pos = match.end()
            if match[0] == quote:
                value = "".join(parts)
                if len(parts) > 1:
                    value = value.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "surrogatepass")
                return "string", value
            if match[0] == "${":
                return "template", None
            if match[0] == "\\":
                parts.append(self._escape())
            elif quote == "`":
                if self.text.startswith("\n", self.pos):
                    self.pos += 1
                parts.append("\n")
            else:
                raise ValueError
        raise ValueError

    def _identifier(self):
        parts = []
        escaped = False
        while self.pos < len(self.text):
            char = self.text[self.pos]
            if char == "\\":
                if not self.text.startswith("\\u", self.pos):
                    raise ValueError
                self.pos += 2
                char = self._unicode()
                if not _js_identifier(char, not parts):
                    raise ValueError
                escaped = True
            elif _js_identifier(char, not parts):
                self.pos += 1
            else:
                break
            parts.append(char)
        return ("escaped-id" if escaped else "id"), "".join(parts)

    def _digits(self, base):
        while match := JS_DIGITS[base].match(self.text, self.pos):
            self.pos = match.end()
            if not self.text.startswith("_", self.pos):
                return
            self.pos += 1
        raise ValueError

    def _number(self):
        text = self.text
        lead = text[self.pos]
        base = text[self.pos + 1:self.pos + 2].lower() if lead == "0" else ""
        integer = True
        if base in ("x", "o", "b"):
            self.pos += 2
            self._digits(base)
        else:
            if lead == "0":
                self.pos += 1
            elif lead != ".":
                self._digits("d")
            if text.startswith(".", self.pos):
                integer = False
                self.pos += 1
                if lead == "." or JS_DIGITS["d"].match(text, self.pos):
                    self._digits("d")
            if text.startswith(("e", "E"), self.pos):
                integer = False
                self.pos += 1
                if text.startswith(("+", "-"), self.pos):
                    self.pos += 1
                self._digits("d")
        if integer and text.startswith("n", self.pos):
            self.pos += 1
        if self.pos < len(text) and (text[self.pos] == "\\" or _js_identifier(text[self.pos])):
            raise ValueError
        return "number", None

    def _regex(self):
        in_class = escaped = False
        while self.pos < len(self.text):
            char = self.text[self.pos]
            self.pos += 1
            if char in JS_LINES:
                break
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == "[":
                in_class = True
            elif char == "]":
                in_class = False
            elif char == "/" and not in_class:
                flags = set()
                while self.pos < len(self.text) and _js_identifier(self.text[self.pos]):
                    flag = self.text[self.pos]
                    if flag not in "dgimsuvy" or flag in flags:
                        raise ValueError
                    flags.add(flag)
                    self.pos += 1
                if {"u", "v"} <= flags:
                    raise ValueError
                return "regex", None
        raise ValueError

    def next(self, operand=False):
        text = self.text
        while self.pos < len(text):
            char = text[self.pos]
            gap = JS_SPACE.match(text, self.pos)
            if gap:
                self.pos = gap.end()
            elif text.startswith("//", self.pos):
                end = JS_LINE_END.search(text, self.pos + 2)
                self.pos = end.start() if end else len(text)
            elif text.startswith("/*", self.pos):
                end = text.find("*/", self.pos + 2)
                if end < 0:
                    raise ValueError
                self.pos = end + 2
            elif char in "'\"`":
                self.pos += 1
                return self.quoted(char)
            elif char == "\\" or _js_identifier(char, True):
                return self._identifier()
            elif char in "0123456789" or char == "." and JS_DIGITS["d"].match(text, self.pos + 1):
                return self._number()
            elif char == "/" and operand:
                self.pos += 1
                return self._regex()
            elif token := JS_OPERATOR.match(text, self.pos):
                self.pos = token.end()
                return token[0], None
            else:
                raise ValueError
        return "eof", None


class _ExecFrame:
    __slots__ = ("kind", "close", "phase", "key", "literal", "static", "conditional")

    def __init__(self, kind, close, phase):
        self.kind, self.close, self.phase = kind, close, phase
        self.key = self.literal = None
        self.static = True
        self.conditional = 0

    def dynamic(self, phase):
        self.phase, self.static, self.literal = phase, False, None


def _exec_fields(cursor, stack):
    fields = dict.fromkeys(("sandbox_permissions", "justification"))
    outer = _ExecFrame("object", "}", "key")
    stack.append(outer)
    # Each frame validates its own delimiters. Only the argument object writes approval fields.
    while True:
        frame = stack[-1]
        phase = frame.phase
        kind, value = cursor.next(phase in ("entry", "operand"))
        token = value if kind == "id" else kind
        if phase == "key" and kind != frame.close:
            if kind not in JS_PROPERTY:
                raise ValueError
            frame.key, frame.phase = value, "colon"
        elif phase == "colon":
            if kind != ":":
                raise ValueError
            frame.phase, frame.static, frame.literal = "operand", True, None
        elif phase == "member":
            if kind not in JS_IDENTIFIERS:
                raise ValueError
            frame.phase = "operator"
        elif kind == frame.close and phase in ("operator", "key", "entry"):
            if frame.conditional:
                raise ValueError
            if frame is outer and phase == "operator" and frame.key in fields:
                fields[frame.key] = frame.literal
            if frame.kind == "template" and cursor.quoted("`")[0] == "template":
                frame.phase = "operand"
                continue
            stack.pop()
            if frame is outer:
                return fields
            parent = stack[-1]
            if frame.kind == "group" and parent.static:
                parent.literal = frame.literal
        elif phase in ("operand", "entry"):
            if kind == "," and frame.kind == "array" and phase == "entry":
                continue  # Array elisions are valid entries.
            if token in JS_PREFIX:
                frame.dynamic("operand")
                continue
            frame.phase = "operator"
            if kind == "{":
                stack.append(_ExecFrame("object", "}", "key"))
            elif kind == "[":
                stack.append(_ExecFrame("array", "]", "entry"))
            elif kind == "(":
                stack.append(_ExecFrame("group", ")", "operand"))
            elif kind == "template":
                stack.append(_ExecFrame("template", "}", "operand"))
            elif kind == "string" and frame.static:
                frame.literal = value
            elif kind not in {"string", "number", "regex"} and (
                kind not in JS_IDENTIFIERS or value in JS_RESERVED or kind == "escaped-id" and value in JS_PREFIX
            ):
                raise ValueError
        elif kind == "," and not frame.conditional:
            if frame is outer and frame.key in fields:
                fields[frame.key] = frame.literal
            if frame.kind == "object":
                frame.phase = "key"
            else:
                frame.dynamic("entry" if frame.kind in ("array", "call") else "operand")
        elif kind == ".":
            frame.dynamic("member")
        elif kind in ("(", "["):
            frame.dynamic("operator")
            opening = _ExecFrame("call", ")", "entry") if kind == "(" else _ExecFrame("index", "]", "operand")
            stack.append(opening)
        elif kind == "?":
            frame.conditional += 1
            frame.dynamic("operand")
        elif kind == ":" and frame.conditional:
            frame.conditional -= 1
            frame.dynamic("operand")
        elif token in JS_BINARY:
            frame.dynamic("operand")
        else:
            raise ValueError


def _question(text):
    cursor, stack = _Exec(text), []

    def identifier(token):
        kind, value = token
        if kind not in JS_IDENTIFIERS or value in JS_RESERVED or value in ("null", "true", "false", "this") or value in JS_PREFIX:
            raise ValueError

    try:
        token = cursor.next()
        if token == ("id", "const"):
            identifier(cursor.next())
            if cursor.next()[0] != "=":
                return None
            token = cursor.next()
        while token[0] != "{":
            if token == ("id", "await"):
                token = cursor.next()
                if token[0] == "{":
                    break
            if token[0] != "(":
                identifier(token)
                while (token := cursor.next())[0] == ".":
                    if cursor.next()[0] not in JS_IDENTIFIERS:
                        return None
                if token[0] != "(":
                    return None
            stack.append(")")
            token = cursor.next()

        fields = _exec_fields(cursor, stack)
        while stack:
            if cursor.next()[0] != stack.pop():
                return None
        end, _ = cursor.next()
        if end == ";":
            end, _ = cursor.next()
        if end == "eof" and fields["sandbox_permissions"] == "require_escalated":
            return _title(fields["justification"] or "") or WAITING
    except ValueError:
        pass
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
                if output and agents.PULL_MADE.search(_text(item.get("command"))):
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
