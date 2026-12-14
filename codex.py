"""Lists recent Codex sessions as agents in the shape agents.describe returns.

Codex's files under $CODEX_HOME are undocumented, so every read tolerates missing or half-written data. Only the logs under
sessions/ and session_index.jsonl are opened, and only a few fields of them reach the result.
"""
import html, os, re, stat, time
from bisect import bisect_left
from collections import namedtuple
from contextlib import suppress
from datetime import datetime
from decimal import Decimal
from itertools import chain, islice
from pathlib import Path

import agents  # looked up at call time: agents.py will import this module
import helpers
import shell
from clean import INVISIBLE, PREFIX, _asked, _condense, _headline, _shorten, _title
from common import codex_folder, parse
from turns import describe_tool

HEAD = 1_000_000  # bytes read from a log's start, as agents.first_request reads
REPORT_LIMIT = 8  # A cutoff before the oldest retained report can omit this rollout.
TIERS = re.compile(r"(?<![a-z])(astra|sol|terra|luna)(?![a-z])")
BLANK_FENCE = re.compile(r"^[ \t]*((`|~)\2{2,})[^`\n]*\n[ \t\n]*\1\2*[ \t]*$", re.M)
PANEL_MARKS = re.compile(r"\*\*|`|^#+(?: |$)", re.M)
WANT = re.compile(rb'"(?:task_started|task_complete|turn_aborted|turn_context|item_completed|token_count|custom_tool_call|output_text)')
CONTEXT_RECORD = re.compile(rb'"turn_context"')
INDEX_NAME = re.compile(rb'"thread_name"')
REPORT_TIME = re.compile(
    r"([0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}:[0-9]{2})(?:\.([0-9]+))?"
    r"(Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9](?::[0-5][0-9])?)"
)
ENDS = {"task_complete", "turn_aborted"}
DOING = {"CommandExecution": "Running a command", "FileChange": "Editing files", "McpToolCall": "Using a tool"}
JS_GAP = r"(?:[\s\ufeff]|//[^\r\n\u2028\u2029]*(?=[\r\n\u2028\u2029]|\Z)|/\*(?:[^*]|\*(?!/))*\*/)*"
JS_TRIVIA = re.compile(JS_GAP)
JS_UNICODE = r"u(?:[0-9a-fA-F]{4}|\{0*([0-9a-fA-F]{1,6})\})"
JS_ESCAPE = re.compile(r"\\(?:" + JS_UNICODE + r"|x[0-9a-fA-F]{2}|\r\n|[\s\S])")
JS_WORD = re.compile(r"(?:\\" + JS_UNICODE + r"""|[^\s\ufeff"'`\\/()[\]{},;:.+*%~!<>=&|^?-])+""")
JS_QUOTES = {q: rf"[^{q}\\]*" + rf"(?:\\[\s\S][^{q}\\]*)*" for q in "'\""}
JS_QUOTES["`"] = r"[^`\\$]*(?:(?:\\[\s\S]|\$(?!\{))[^`\\$]*)*"
JS_QUOTE = {q: re.compile(body + (r"(`|\$\{)" if q == "`" else q)) for q, body in JS_QUOTES.items()}
JS_STRINGS = "|".join(q + body + q for q, body in JS_QUOTES.items())
JS_PREFIX = re.compile(rf"{JS_GAP}([.({{=]|{JS_WORD.pattern})")
JS_SUFFIX = re.compile(rf"((?:{JS_GAP}(?:,{JS_GAP})?\))*){JS_GAP}(?:;{JS_GAP})?")
JS_KEY = re.compile(rf"{JS_GAP}({JS_STRINGS}|{JS_WORD.pattern})")
JS_VALUE = re.compile(rf"{JS_GAP}:({JS_GAP}(?:\({JS_GAP})*)({JS_STRINGS})({JS_GAP}(?:\){JS_GAP})*)")
JS_REGEX = re.compile(r"/(?![/*])(?:[^/\\[\r\n\u2028\u2029]|\\[^\r\n\u2028\u2029]|\[(?:[^\]\\\r\n\u2028\u2029]|\\[^\r\n\u2028\u2029])*\])*/\w*")
JS_CLOSE = {"(": ")", "[": "]", "{": "}"}
WAITING = "Waiting for your answer"
RootFacts = namedtuple("RootFacts", "sid ctx cwd asked life doing ask steps message context pulls calls reports trouble")
HelperFacts = namedtuple("HelperFacts", "sid ctx parent nickname")


class _StudioRows(dict):
    def __init__(self, rows=(), *, limits):
        super().__init__(rows)
        self.limits = limits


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


def _decode(raw):
    def escape(match):
        code = match[0][1:]
        if code[0] in "\r\n\u2028\u2029":
            return ""
        if match[1] or len(code) > 1:
            return chr(int(match[1] or code[1:], 16))
        if code in "xu123456789" or code == "0" and "0" <= raw[match.end():match.end() + 1] <= "9":
            raise ValueError
        return dict(zip("0bfnrtv", "\0\b\f\n\r\t\v")).get(code, code)

    return JS_ESCAPE.sub(escape, raw).encode("utf-16-le", "surrogatepass").decode("utf-16-le", "surrogatepass")


def _approval_member(text, start, end, fields):
    key = JS_KEY.match(text, start, end)
    if not key:
        return
    with suppress(ValueError):
        quoted = key[1][0] in JS_QUOTE
        name = _decode(key[1][1:-1] if quoted else key[1])
        if name not in fields or not (quoted or name.translate(str.maketrans("$\u200c\u200d", "___")).isidentifier()):
            return
        fields[name] = None
        value = JS_VALUE.fullmatch(text, key.end(), end)
        if value and JS_TRIVIA.sub("", value[1]).count("(") == JS_TRIVIA.sub("", value[3]).count(")"):
            raw = value[2][1:-1]
            if value[2][0] == "`":
                raw = raw.replace("\r\n", "\n").replace("\r", "\n")
            fields[name] = _decode(raw)


def _question(text):
    pos = wrappers = 0
    while (prefix := JS_PREFIX.match(text, pos)) and prefix[1] != "{":
        wrappers += prefix[1] == "("
        pos = prefix.end()
    if not prefix:
        return None

    fields = dict.fromkeys(("sandbox_permissions", "justification"))
    stack = ["}"]
    member = pos = prefix.end()
    operand = True
    after_dot = False
    while (pos := JS_TRIVIA.match(text, pos).end()) < len(text):
        property_name, after_dot = after_dot, False
        char = text[pos]
        if char == "}" and stack[-1] == "`":
            char = stack.pop()
        if char in JS_QUOTE:
            match = JS_QUOTE[char].match(text, pos + 1)
            if not match:
                return None
            operand = char == "`" and match[1] == "${"
            if operand:
                stack.append("`")
            pos = match.end()
            continue
        if len(stack) == 1 and char in ",}":
            _approval_member(text, member, pos, fields)
            member = pos + 1
            if char == "}":
                break
        elif char in JS_CLOSE:
            stack.append(JS_CLOSE[char])
        elif char in ")]}":
            if char != stack.pop():
                return None
        # shortcut: infer regex from punctuation and keywords, revisit if more context is needed.
        elif char == "/" and (operand or text.startswith("/*", pos)):
            if not (match := JS_REGEX.match(text, pos)):
                return None
            pos, operand = match.end(), False
            continue
        elif text.startswith("...", pos):
            pos, operand = pos + 3, True
            continue
        elif text.startswith(("++", "--"), pos):
            pos += 2
            continue
        elif word := JS_WORD.match(text, pos):
            pos = word.end()
            operand = not property_name and word[0] in {
                "typeof", "void", "delete", "await", "yield", "in", "instanceof",
                "new", "return", "case", "throw", "of",
            }
            continue
        operand = char in "([{,:?=+-*/%&|^!~<>"
        after_dot = char == "."
        pos += 1
    else:
        return None

    suffix = JS_SUFFIX.fullmatch(text, pos + 1)
    if suffix and JS_TRIVIA.sub("", suffix[1]).count(")") == wrappers and fields["sandbox_permissions"] == "require_escalated":
        return _title(fields["justification"] or "") or WAITING
    return None


def _slim(p):
    """The fields of a turn_context that _read uses, so the cache holds no large payload."""
    return {k: p[k] for k in ("model", "effort", "cwd") if isinstance(p.get(k), str)}


def _text(value):
    return value if isinstance(value, str) else ""


def _command(item):
    """Keep direct argv as words; only a recognized shell operand is script text."""
    command = item.get("command")
    if not isinstance(command, list):
        return _text(command)
    if not command or any(not isinstance(word, str) or "\0" in word for word in command) or not command[0].strip():
        return ""
    name = command[0].rsplit("/", 1)[-1]
    if name in shell.SHELLS:
        if len(command) >= 3 and command[1] in ("-c", "-lc") and command[2].strip():
            return command[2]
        return ""
    if re.match(r"(?:ba|da|z)?sh\s", name) or (
        len(command) > 1 and name not in shell.LOOKERS and re.fullmatch(r"-[A-Za-z]*c", command[1].strip())
    ):
        return ""
    return command


def _changes(item):
    changes = item.get("changes")
    if isinstance(changes, list):
        return (_dict(entry).get("path") for entry in changes)
    return iter(_dict(changes))


def _step(kind, item, command):
    if kind == "CommandExecution":
        name, inp = "Bash", {"description": " ".join(command) if isinstance(command, list) else command}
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
    maximum = 2 ** 63 - 1
    if type(used) is int and type(window) is int and 0 <= used <= maximum and 0 < window <= maximum:
        return round(min(used, window) / window, 2)
    return None


def _record_time(rec):
    raw = rec.get("timestamp")
    match = REPORT_TIME.fullmatch(raw) if isinstance(raw, str) else None
    if match is not None:
        whole, fraction, zone = match.groups()
        try:
            stamp = datetime.fromisoformat(whole + ("+00:00" if zone == "Z" else zone))
            # Compare fractions separately so neither datetime nor float rounds them.
            return int(stamp.timestamp()), Decimal("0." + (fraction or "0"))
        except (ValueError, OverflowError, OSError):
            pass
    return None


def _windows(reading):
    windows = {}
    for slot in ("primary", "secondary"):
        window = _dict(reading.get(slot))
        minutes, used, resets = (window.get(k) for k in ("window_minutes", "used_percent", "resets_at"))
        if type(minutes) is not int or minutes not in (300, 10080):
            continue
        if agents._number(used) and type(resets) is int and 1 <= resets <= 253402300799:
            name = "hours" if minutes == 300 else "week"
            windows.setdefault(name, (round(max(0, min(100, used))), resets))
    return tuple((name, used, resets) for name, (used, resets) in windows.items())


def _call_paths(kind, item, command):
    if kind == "CommandExecution":
        cwd = _text(item.get("cwd"))
        if isinstance(command, list):
            paths = (word for word in chain((cwd,), command) if word.startswith(("/", "~/")))
        else:
            paths = agents._paths([cwd, command])
    else:
        paths = (p for p in _changes(item) if isinstance(p, str) and p.strip())
    return tuple(p for p in islice(paths, agents.PATHS) if len(p) < agents.LONGEST)


def _pull_made(command):
    if isinstance(command, str):
        return bool(agents.PULL_MADE.search(command))
    if command[0].rsplit("/", 1)[-1] != "gh":
        return False
    if command[1:3] == ["pr", "create"]:
        return bool(agents.PULL_MADE.match("gh pr create"))
    if len(command) < 3 or command[1] != "api":
        return False
    endpoint = command[2]
    if not re.fullmatch(r"/?repos/[A-Za-z0-9._-]+/[A-Za-z0-9._-]+/pulls", endpoint):
        return False
    words = islice(command, 3, None)
    marker = ""
    for option in words:
        if option == "-XPOST":
            marker = option
        elif option in ("-X", "--method") and next(words, None) == "POST":
            marker = "-X POST"
        elif option in ("-f", "-F", "--field", "--raw-field"):
            field = next(words, "")
            if not 0 < field.find("=") < len(field) - 1:
                return False
            marker = "-f"
        else:
            return False
    return bool(marker and agents.PULL_MADE.match(f"gh api {endpoint} {marker}"))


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


def _visible_message(top, payload):
    if top == "event_msg" and payload.get("type") == "task_complete":
        said = _text(payload.get("last_agent_message"))[:PREFIX]
    elif top == "response_item" and payload.get("type") == "message" and payload.get("role") == "assistant":
        content = payload.get("content")
        if payload.get("phase") not in (None, "commentary", "final_answer", "legacy") or not isinstance(content, list):
            return None
        parts, remaining = [], PREFIX
        for block in content:
            block = _dict(block)
            if block.get("type") == "output_text" and isinstance(block.get("text"), str):
                parts.append(block["text"][:remaining])
                remaining -= len(parts[-1]) + 1
                if remaining <= 0:
                    break
        said = "\n".join(parts)
    else:
        return None
    said = _shorten(INVISIBLE.sub("", html.unescape(said))).strip()[:600]
    # Check what studio.js can display, keeping the original formatting for usable replies.
    visible = re.sub(r"\r\n?|[\u2028\u2029]", "\n", said)
    return said if PANEL_MARKS.sub("", BLANK_FENCE.sub("", visible)).strip() else None


def _parse(path, size, now):
    """Facts from this version of the log, with future limit reports ignored at read time."""
    head, tail = _parts(path, size, HEAD)
    observed = divmod(time.time() if now is None else now, 1)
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
    steps, pulls, calls, reports = [], [], [], []
    context = message = trouble = None
    remaining = agents.LOOK_BACK
    for rec in _scan(tail, WANT):
        top, p = rec.get("type"), _payload(rec)
        kind = p.get("type") if top in ("event_msg", "response_item") else top
        item = _dict(p.get("item")) if top == "event_msg" and kind == "item_completed" else {}
        what = item.get("type")
        if isinstance(what, str) and what in DOING:
            command = _command(item) if what == "CommandExecution" else ""
            if what == "CommandExecution" and trouble is None:
                code = item.get("exit_code", item.get("exitCode"))
                if type(code) is int and command:
                    runs_check = (shell._runs_check(command) if isinstance(command, str)
                                  else shell._checks_words(command, direct=True))
                    if runs_check:
                        trouble = code != 0
            if len(steps) < 8:
                steps.append(_step(what, item, command))
            if remaining:
                remaining -= 1
                if what != "McpToolCall":
                    calls.append((what == "FileChange", _call_paths(what, item, command)))
            if what == "CommandExecution" and len(pulls) < agents.PULLS:
                output = _text(item.get("aggregated_output")) or _text(item.get("aggregatedOutput"))
                if output and _pull_made(command):
                    link = agents.PULL.search(output[:20_000])
                    if link and link[0] not in pulls:
                        pulls.append(link[0])
        if top == "event_msg" and kind == "token_count":
            if context is None:
                context = _context(p)
            limits = _dict(p.get("rate_limits"))
            if limits.get("limit_id") == "codex":
                stamp = _record_time(rec)
                if stamp is not None and stamp <= observed:
                    i = bisect_left(reports, (stamp,))
                    # The reverse scan has already kept the last physical row on a tie.
                    duplicate = i < len(reports) and reports[i][0] == stamp
                    if not duplicate and (i > 0 or len(reports) < REPORT_LIMIT):
                        if len(reports) == REPORT_LIMIT:
                            reports.pop(0)
                            i -= 1
                        reports.insert(i, (stamp, _windows(limits)))
        if message is None:
            message = _visible_message(top, p)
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
    return RootFacts(sid, _slim(ctx or first), meta.get("cwd"), asked, life, doing, ask, steps, message,
                     context, pulls, calls, tuple(reports), bool(trouble))


# One snapshot thread caches facts or None by path and version. I/O failures are retried.
_cache = {}


def _read(path, st, now):
    # Fixed and live reads can admit different reports from the same file version.
    key = (st.st_size, st.st_mtime_ns, agents.CAP, now is None)
    hit = _cache.get(path)
    if hit is None or hit[0] != key:
        try:
            facts = _parse(path, st.st_size, now)
        except (ValueError, TypeError, AttributeError, KeyError):
            facts = None
        hit = _cache[path] = key, facts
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
             "done": state == "Idle" and ended and life[0] == "task_complete", "context": None, "trouble": state != "Needs you" and facts.trouble, "pulls": [],
             "progress": None, "since": float(next(s for s in stamps if s is not None)), "link": None, "action": "codex", "subagents": [], "lead": None, "team": None}


def _collect(now, mode, snapshot_time=None):
    clock = time.time if now is None else lambda: now
    seated_at = clock() if snapshot_time is None else snapshot_time
    roots = _StudioRows(limits=None) if mode == "studio" else {}
    home = codex_folder()
    if home is None:
        _cache.clear()
        return roots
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
        if stat.S_ISREG(st.st_mode) and seated_at - st.st_mtime <= agents.KEEP_SECONDS and os.path.realpath(p).startswith(inside):  # a link out of sessions/ is not followed
            logs.append((p, st))
    for gone in set(_cache) - {p for p, _ in logs}:
        _cache.pop(gone, None)
    names = _names(home) if logs else {}
    children, seen, report_groups = {}, set(), []
    for p, st in sorted(logs, key=lambda x: (-x[1].st_mtime_ns, str(x[0]))):
        try:
            facts = _read(p, st, now)
        except OSError:
            continue  # one unreadable log never empties the list
        if facts is None:
            continue
        sid = facts.sid
        if sid in seen:
            continue
        seen.add(sid)
        if isinstance(facts, RootFacts):
            agent = _root_agent(facts, st.st_size, st.st_mtime, seated_at, names)
            cwd = facts.ctx.get("cwd", facts.cwd)
            cwd = cwd if isinstance(cwd, str) else None
            if mode == "full":
                agent.update(model=model_name(facts.ctx.get("model")), context=facts.context, pulls=list(facts.pulls))
                roots[sid] = (agent, cwd, _projects(facts.calls, cwd, home), list(facts.steps), facts.message)
            elif mode == "studio":
                agent.update(model=model_name(facts.ctx.get("model")), context=facts.context)
                roots[sid] = (agent, cwd, [], [], facts.message)
                if facts.reports:
                    report_groups.append(facts.reports)
            else:
                roots[sid] = (agent, cwd)
        elif mode != "sessions":
            model = facts.ctx.get("model")
            helper = {"id": sid, "name": facts.nickname or "Subagent", "family": family(model), "model": model_name(model),
                      "effort": facts.ctx.get("effort"), "state": "Working"}
            children[sid] = (facts.parent, st.st_mtime, helper)
    if children:
        _attach(roots, children, seated_at)
    if report_groups:
        usage_now = clock()
        cutoff = divmod(usage_now, 1)
        report = max((r for group in report_groups for r in group if r[0] <= cutoff),
                     key=lambda r: r[0], default=None)
        if report is not None:
            roots.limits = {name: {"used": used, "resets": resets} for name, used, resets in report[1]
                            if resets > usage_now} or None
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
    return list(_collect(now, "sessions").values())


def read(now=None, *, studio=False, snapshot_time=None):
    """Rows for a snapshot, newest root first. Explicit now pins reader clocks."""
    return _collect(now, "studio" if studio else "full", snapshot_time)


def _thread_link(sid):
    if isinstance(sid, str) and re.fullmatch(helpers.UUID, sid) and sid[14] in "12345678" and sid[19] in "89ab":
        return "codex://threads/" + sid
    return None


def detail(session_id, rows):
    row = rows.get(session_id)
    if row is not None:
        agent, _, _, steps, message = row
        if session_id == agent["id"]:
            return {**agent, "steps": steps, "message": message, "link": _thread_link(session_id)}
    return None
