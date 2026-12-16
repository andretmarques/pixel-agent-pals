"""Lists recent Codex sessions as agents in the shape agents.describe returns.

Codex's files under $CODEX_HOME are undocumented, so every read tolerates missing or half-written data. Only the logs under
sessions/ and session_index.jsonl are opened, and only a few fields of them reach the result.
"""
import os, re, stat, time
from bisect import bisect_left
from collections import namedtuple
from contextlib import suppress
from datetime import datetime
from decimal import Decimal
from fnmatch import fnmatchcase
from itertools import chain, islice
from pathlib import Path
from time import monotonic

import agents  # looked up at call time: agents.py will import this module
import codex_index
import helpers
import shell
from clean import PREFIX, _title, panel_text, shorten_log_text
from common import codex_folder, parse
from turns import EDIT_FILES, RUN_COMMAND, STEP_LIMIT, codex_head, codex_request, describe_tool, safe_step

HEAD = 1_000_000  # bytes read from a log's start, as agents.first_request reads
OBSERVATIONS, CACHE_OBSERVATIONS = 2048, 16384
RETRY, OVERFLOW = -1, -2
REPORT_LIMIT = 8  # A cutoff before the oldest retained report can omit this rollout.
TIERS = re.compile(r"(?<![a-z])(astra|sol|terra|luna)(?![a-z])")
BLANK_FENCE = re.compile(r"^[ \t]*((`|~)\2{2,})[^`\n]*\n[ \t\n]*\1\2*[ \t]*$", re.M)
PANEL_MARKS = re.compile(r"\*\*|`|^#+(?: |$)", re.M)
WANT = re.compile(rb'"(?:task_started|task_complete|turn_aborted|turn_context|item_completed|token_count|custom_tool_call|output_text)')
CONTEXT_RECORD = re.compile(rb'"turn_context"')
DAILY_RECORD = re.compile(rb'"(?:token_usage_record|turn_context|task_started|task_complete|turn_aborted)"')
REPORT_TIME = re.compile(
    r"([0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}:[0-9]{2})(?:\.([0-9]+))?"
    r"(Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9](?::[0-5][0-9])?)"
)
PULL_OUTPUT = 20_000
STUDIO_PULL = re.compile(
    r"(https://github\.com/[A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){0,38}/"
    r"(?!\.{1,2}/)[A-Za-z0-9._-]{1,100}/pull/[1-9][0-9]{0,18})(?:\r?\n)?"
)
ENDS = {"task_complete", "turn_aborted"}
DOING = {"CommandExecution": RUN_COMMAND, "FileChange": EDIT_FILES, "McpToolCall": "Using a tool"}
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
RootFacts = namedtuple("RootFacts", "sid ctx cwd asked life doing ask steps studio_steps message context pulls studio_pulls calls reports trouble measurements first_title latest_request")
_Session = namedtuple("_Session", "agent cwd projects steps message", defaults=(None, None, None))
HelperFacts = namedtuple("HelperFacts", "sid ctx parent nickname measurements")


class _StudioRows(dict):
    def __init__(self, rows=(), *, limits):
        super().__init__(rows)
        self.limits = limits
        self.tokens = None
        self._panels = {}

    @property
    def rows(self):
        return self

    def copy(self):
        copied = _StudioRows(self, limits=self.limits)
        copied.tokens = self.tokens
        copied._panels = self._panels.copy()
        return copied

    def named_items(self):
        for sid, value in self.rows.items():
            yield sid, _Session._make(value)

    def for_detail(self, rows):
        accepted = _StudioRows(((sid, tuple(row)) for sid, row in rows), limits=None)
        accepted._panels = {sid: self._panels[sid] for sid in accepted if sid in self._panels}
        return accepted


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
            head, complete = tail[:head_limit], len(tail) == size
        else:
            wanted = min(head_limit, cap // 2)
            head = f.read(wanted)
            allowance = cap - len(head)
            f.seek(size - allowance)
            raw = f.read(allowance)
            complete = len(head) == wanted and len(raw) == allowance
            tail = raw.partition(b"\n")[2]  # the first byte is lookbehind
    if len(head) < size:
        head = head.rpartition(b"\n")[0]
    return head, tail, complete


def _scan(tail, ordinary, daily=None):
    """Yield each decoded row with its eligibility flags. None marks a finished reader."""
    for line in reversed(tail.split(b"\n")):
        wanted = ordinary(line) if ordinary is not None else None
        admitted = daily.admit_line(line, wanted is not None) if daily is not None else None
        if wanted is None and admitted is None:
            break
        if wanted or admitted:
            try:
                rec = parse(line)
            except ValueError:
                continue
            if isinstance(rec, dict):
                yield rec, bool(wanted), bool(admitted)


def _dict(value):
    return value if isinstance(value, dict) else {}


def _payload(rec):
    return _dict(rec.get("payload"))


def _head(head, split=False):
    """The session metadata and the naming and context evidence from the head."""
    lines = head.split(b"\n")
    meta = {}
    try:
        rec = parse(lines[0])
        meta = _payload(rec) if isinstance(rec, dict) and rec.get("type") == "session_meta" else {}
    except ValueError:
        pass
    return (meta, *codex_head(lines[1:], split, b'"UserMessage"' not in head))


def _metadata_id(head):
    """Read only the first session metadata row when rechecking a cached version."""
    line = head.split(b"\n", 1)[0]
    try:
        rec = parse(line)
    except ValueError:
        return None
    if not isinstance(rec, dict) or rec.get("type") != "session_meta":
        return None
    sid = _payload(rec).get("id")
    return sid if isinstance(sid, str) else None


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
    return shell._argv_command(command, exact=False)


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


def _usage_id(value):
    return value if isinstance(value, str) and len(value) <= 256 and value.strip() else None


def _usage_time(rec):
    raw = rec.get("timestamp")
    return _record_time(rec) if isinstance(raw, str) and len(raw) <= 64 else None


def _measurement(rec):
    p = _payload(rec)
    thread, response = (_usage_id(p.get(key)) for key in ("thread_id", "response_id"))
    stamp = _usage_time(rec)
    usage = _dict(p.get("usage"))
    counts = tuple(usage.get(key) for key in ("input_tokens", "cached_input_tokens", "output_tokens"))
    if (rec.get("type") == "token_usage_record" and thread and response and stamp is not None
            and all(type(n) is int and 0 <= n < 2**63 for n in counts) and counts[1] <= counts[0]):
        return stamp, thread, response, counts, None


class _Measurements:
    def __init__(self, daily, sid):
        self.daily, self.sid = daily, sid
        self.rows = []
        # Each context closes the rows after it in the reverse scan. Boundaries flush the segment.
        self.start = self.pending = self.lines = self.bytes = self.walked = 0
        self.contexts, self.boundary, self.ambiguous = {}, None, False
        self.status = RETRY if sid in daily.seen else None
        if self.status is None and not daily.on_time():
            self.status = RETRY

    def stop(self, status):
        self.status = status
        self.rows.clear()
        self.contexts.clear()

    def admit_line(self, line, ordinary_pending):
        if self.status is not None:
            return None
        self.walked += 1
        if not ordinary_pending and self.walked % 64 == 0 and not self.daily.on_time():
            self.stop(RETRY)
        elif DAILY_RECORD.search(line):
            size = len(line)
            if self.lines == 8192 or self.bytes + size > agents.CAP:
                self.stop(OVERFLOW)
            elif not self.daily.admit(size):
                self.stop(RETRY)
            else:
                self.lines += 1
                self.bytes += size
                return True
        return None if self.status is not None else False

    def add(self, rec, top, p):
        try:
            self.event(rec, top, p)
        except (OSError, ValueError, OverflowError):
            self.stop(RETRY)

    def event(self, rec, top, p):
        if top == "token_usage_record":
            if (row := _measurement(rec)) is not None:
                if len(self.rows) == OBSERVATIONS:
                    self.stop(OVERFLOW)
                    return
                turn = _usage_id(p.get("turn_id")) if row[1] == self.sid else None
                self.rows.append((*row, turn))
        elif top == "turn_context":
            turn = _usage_id(p.get("turn_id"))
            cwd = p.get("cwd")
            cwd = cwd if (isinstance(cwd, str) and len(cwd) < agents.LONGEST
                          and os.path.isabs(cwd) and "\0" not in cwd) else None
            if turn and not self.ambiguous:
                if turn not in self.contexts and len(self.contexts) == OBSERVATIONS:
                    self.ambiguous = True
                    self.contexts.clear()
                else:
                    if p.get("thread_id", self.sid) != self.sid:
                        cwd = None
                    if self.contexts.setdefault(turn, cwd) != cwd:
                        self.contexts[turn] = None
                    stamp = _usage_time(rec) if cwd is not None else None
                    if stamp is not None:
                        for i in range(self.pending, len(self.rows)):
                            seen, thread, response, counts, _, wanted = self.rows[i]
                            if wanted == turn and stamp <= seen:
                                self.rows[i] = seen, thread, response, counts, cwd, wanted
            self.pending = len(self.rows)
        elif top == "event_msg" and p.get("type") in ("task_started", "task_complete", "turn_aborted"):
            boundary = _usage_id(p.get("turn_id")) if p.get("thread_id", self.sid) == self.sid else False
            self.flush(boundary)
            self.boundary = boundary

    def flush(self, boundary=None):
        for i in range(self.start, len(self.rows)):
            stamp, thread, response, counts, cwd, turn = self.rows[i]
            if (self.ambiguous or self.contexts.get(turn) != cwd
                    or boundary not in (None, turn) or self.boundary not in (None, turn)):
                cwd = None
            self.rows[i] = stamp, thread, response, counts, cwd
        self.start = self.pending = len(self.rows)
        self.contexts.clear()
        self.ambiguous = False

    def finish(self):
        if self.status is not None:
            return self.status
        self.flush()
        return tuple(self.rows)


class _Daily:
    def __init__(self, studio):
        self.studio = studio
        self.seen, self.groups = set(), []
        self.available = True
        self.end = None
        self.stopped = self.recovered = False
        self.free = CACHE_OBSERVATIONS - sum(_stored(f) for _, f in _cache.values())
        self.lines = self.bytes = 0

    def on_time(self):
        if self.stopped:
            return False
        now = monotonic()
        if self.end is None:
            self.end = now + .25
        self.stopped = now >= self.end
        return not self.stopped

    def admit(self, size):
        if self.lines == 32768 or self.bytes + size > 16 * 1024**2:
            self.stopped = True
        if not self.on_time():
            return False
        self.lines += 1
        self.bytes += size
        return True

    def reported(self, seated_at):
        if not self.available or not self.groups or not self.on_time():
            return None
        responses, totals = {}, {}
        try:
            cutoff = divmod(seated_at, 1)
            day = time.localtime(cutoff[0])[:3]
            for sid, rows in self.groups:
                if not self.on_time():
                    return None
                for i, (stamp, thread, response, counts, cwd) in enumerate(rows):
                    if i % 64 == 0 and not self.on_time():
                        return None
                    if stamp > cutoff:
                        continue
                    key = thread, response
                    prior, native, folder = responses.get(key, (counts, None, None))
                    if prior != counts:
                        responses[key] = None, None, None
                    elif sid == thread and (native is None or stamp < native):
                        responses[key] = counts, stamp, cwd
                    elif sid == thread and stamp == native and folder != cwd:
                        responses[key] = counts, stamp, None
                    else:
                        responses[key] = prior, native, folder
            aggregate = 0
            for i, (counts, stamp, cwd) in enumerate(responses.values()):
                if i % 64 == 0 and not self.on_time():
                    return None
                if stamp is not None and time.localtime(stamp[0])[:3] == day:
                    inp, cached, out = counts
                    amount = inp - cached + out
                    aggregate += amount
                    if aggregate > 2**53 - 1:
                        return None
                    totals[cwd] = totals.get(cwd, 0) + amount
        except (OSError, ValueError, OverflowError):
            return None
        return (totals or None) if self.on_time() else None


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
    return shell._direct_pull(command)


def _receipt(item):
    codes = [item[key] for key in ("exit_code", "exitCode") if key in item]
    if not codes or any(type(code) is not int or code != 0 for code in codes):
        return None
    outputs = [item[key] for key in ("aggregated_output", "aggregatedOutput") if key in item]
    if not outputs or any(not isinstance(output, str) or len(output) > PULL_OUTPUT for output in outputs):
        return None
    if outputs[0] == outputs[-1] and (link := STUDIO_PULL.fullmatch(outputs[0])):
        if shell._creation_command(item.get("command")):
            return link[1]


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
    said = shorten_log_text(said).strip()[:600]
    # Check what studio.js can display, keeping the original formatting for usable replies.
    visible = re.sub(r"\r\n?|[\u2028\u2029]", "\n", said)
    return said if PANEL_MARKS.sub("", BLANK_FENCE.sub("", visible)).strip() else None


def _parse(path, size, now, daily):
    """Facts from this version of the log, with future limit reports ignored at read time."""
    head, tail, complete = _parts(path, size, HEAD)
    observed = divmod(time.time() if now is None else now, 1)
    meta, asked, first, first_title, head_latest = _head(head) if size <= agents.CAP else _head(head, split=True)
    sid, source = meta.get("id"), meta.get("source")
    if not isinstance(sid, str):
        return None, complete
    if isinstance(source, dict) and "subagent" in source:
        spawn = _dict(_dict(source["subagent"]).get("thread_spawn"))
        parent, name = spawn.get("parent_thread_id"), spawn.get("agent_nickname")
        if not isinstance(parent, str) or not parent:
            return None, complete
        batch = _Measurements(daily, sid)
        ctx = None

        def needs_context(line):
            return bool(CONTEXT_RECORD.search(line)) if ctx is None else None

        for rec, ordinary, admitted in _scan(tail, needs_context, batch):
            top, p = rec.get("type"), _payload(rec)
            if admitted:
                batch.add(rec, top, p)
            if ordinary and top == "turn_context":
                ctx = p
        return HelperFacts(sid, _slim(ctx or {}) or _slim(first), parent, _title(_text(name)), batch.finish()), complete
    life = ctx = doing = ask = None
    outputs, looked, current = set(), False, True
    steps, studio_steps, pulls, studio_pulls, calls, reports = [], [], [], [], [], []
    context = message = trouble = tail_latest = None
    remaining = agents.LOOK_BACK
    batch = _Measurements(daily, sid)
    for rec, ordinary, admitted in _scan(tail, lambda line: bool(WANT.search(line)), batch):
        top, p = rec.get("type"), _payload(rec)
        if admitted:
            batch.add(rec, top, p)
        if not ordinary or top == "token_usage_record":
            continue
        kind = p.get("type") if top in ("event_msg", "response_item") else top
        item = _dict(p.get("item")) if top == "event_msg" and kind == "item_completed" else {}
        tail_latest = tail_latest or codex_request(item)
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
            if len(steps) < STEP_LIMIT:
                steps.append(_step(what, item, command))
            if len(studio_steps) < STEP_LIMIT and what != "McpToolCall":
                value = next(_changes(item), None) if what == "FileChange" else command
                if label := safe_step(what, value, agents.LONGEST):
                    studio_steps.append(label)
            if remaining:
                remaining -= 1
                if what != "McpToolCall":
                    calls.append((what == "FileChange", _call_paths(what, item, command)))
            if what == "CommandExecution" and len(studio_pulls) < agents.PULLS:
                if (receipt := _receipt(item)) and receipt not in studio_pulls:
                    studio_pulls.append(receipt)
            if what == "CommandExecution" and len(pulls) < agents.PULLS:
                output = _text(item.get("aggregated_output")) or _text(item.get("aggregatedOutput"))
                if output and _pull_made(command):
                    link = agents.PULL.search(output[:PULL_OUTPUT])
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
    return RootFacts(sid, _slim(ctx or first), meta.get("cwd"), asked, life, doing, ask, steps, studio_steps, message,
                     context, pulls, studio_pulls, calls, tuple(reports), bool(trouble), batch.finish(), first_title, tail_latest or head_latest), complete


# One snapshot thread caches facts or None by path and version. I/O failures are retried.
_cache = {}


def _stored(facts):
    return len(facts.measurements) if facts and isinstance(facts.measurements, tuple) else 0


def _version(st, now):
    # Fixed and live reads can admit different reports from the same file version.
    return st.st_size, st.st_mtime_ns, agents.CAP, now is None


def _recover(path, size, facts, daily):
    daily.recovered = True
    try:
        head, tail, complete = _parts(path, size, HEAD)
        batch = _Measurements(daily, facts.sid)
        if complete and batch.status is None and _metadata_id(head) == facts.sid:
            for rec, _, _ in _scan(tail, None, batch):
                batch.add(rec, rec.get("type"), _payload(rec))
            return facts._replace(measurements=batch.finish())
    except (OSError, ValueError, OverflowError):
        pass
    return facts


def _read(path, st, now, daily):
    key = _version(st, now)
    hit = _cache.get(path)
    if hit is None:
        try:
            facts, complete = _parse(path, st.st_size, now, daily)
        except (ValueError, TypeError, AttributeError, KeyError):
            facts, complete = None, True
        if not complete:
            daily.available = False
            return facts
    else:
        facts = hit[1]
        if not facts:
            return facts
        measurements = facts.measurements
        if (daily.studio and facts.sid not in daily.seen and not daily.recovered
                and type(measurements) is int and measurements != OVERFLOW
                and 0 < daily.free and measurements <= daily.free and daily.on_time()):
            facts = _recover(path, st.st_size, facts, daily)
        elif not (_stored(facts) and facts.sid in daily.seen):
            return facts
        daily.free += _stored(hit[1])
    stored = _stored(facts)
    if stored:
        if stored > daily.free or facts.sid in daily.seen:
            facts = facts._replace(measurements=stored)
        else:
            daily.free -= stored
    _cache[path] = key, facts
    return facts


def _root_agent(facts, size, mtime, now):
    sid, ctx, life, ask = facts.sid, facts.ctx, facts.life, facts.ask
    model = ctx.get("model")
    ended = life is not None and life[0] in ENDS
    started = life is None and size > agents.CAP or life is not None and not ended  # a turn older than the tail is still running
    working = started and now - mtime <= agents.HOME_SECONDS  # shortcut: no pid in the logs, so a killed Codex shows Working up to HOME_SECONDS; upgrade if Codex writes its process
    state = ("Needs you" if ask else "Working") if working else "Idle"
    stamps = [ask[0] if state == "Needs you" else None, life[1] if life else None, mtime]
    return {"id": sid, "name": facts.asked or "Unnamed agent", "family": family(model), "model": (_title(model) if model else None) or "Unknown model",
             "effort": ctx.get("effort"), "state": state,
             "activity": "" if state == "Idle" else ask[1] if state == "Needs you" else facts.doing or "Thinking",
             "done": state == "Idle" and ended and life[0] == "task_complete", "context": None, "trouble": state != "Needs you" and facts.trouble, "pulls": [],
             "progress": None, "since": float(next(s for s in stamps if s is not None)), "link": None, "action": "codex", "subagents": [], "lead": None, "team": None}


def _rollouts(folder, inside) -> tuple[list[Path], bool]:
    try:
        mode = folder.lstat().st_mode
    except (FileNotFoundError, NotADirectoryError):
        return [], True
    except OSError:
        return [], False
    if not stat.S_ISDIR(mode):
        return [], True

    paths, complete = [], True

    def visit(directory, depth):
        nonlocal complete
        try:
            with os.scandir(directory) as scan:
                entries = list(scan)
        except OSError:
            complete = False
            return
        for entry in entries:
            path = directory / entry.name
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


def _collect(now, mode, snapshot_time=None, *, home=...):
    clock = time.time if now is None else lambda: now
    seated_at = clock() if snapshot_time is None else snapshot_time
    result = _StudioRows(limits=None) if mode == "studio" else {}
    roots = result.rows if mode == "studio" else result
    if home is ...:
        home = codex_folder()
    if home is None:
        _cache.clear()
        return result
    folder = home / "sessions"
    inside = os.path.realpath(folder) + os.sep
    paths, intake = _rollouts(folder, inside)
    logs = []
    for p in paths:
        if not os.path.realpath(p).startswith(inside):
            continue
        try:
            st = p.stat()
        except OSError:
            intake = False
            continue  # removed after the listing
        if stat.S_ISREG(st.st_mode) and seated_at - st.st_mtime <= agents.KEEP_SECONDS:
            logs.append((p, st))
    # Free stale batches before any new version competes with the warm cache.
    versions = {p: _version(st, now) for p, st in logs}
    for path in list(_cache):
        if versions.get(path) != _cache[path][0]:
            del _cache[path]
    children, report_groups, panels = {}, [], {}
    daily = _Daily(mode == "studio")
    daily.available = intake
    seen = daily.seen
    for p, st in sorted(logs, key=lambda x: (-x[1].st_mtime_ns, str(x[0]))):
        try:
            facts = _read(p, st, now, daily)
        except OSError:
            daily.available = False
            continue  # one unreadable log never empties the list
        if facts is None:
            continue
        sid = facts.sid
        if sid in seen:
            continue
        seen.add(sid)
        if daily.studio and daily.available:
            if type(facts.measurements) is int:
                daily.available = False
            elif facts.measurements:
                daily.groups.append((sid, facts.measurements))
        if isinstance(facts, RootFacts):
            agent = _root_agent(facts, st.st_size, st.st_mtime, seated_at)
            cwd = facts.ctx.get("cwd", facts.cwd)
            cwd = cwd if isinstance(cwd, str) else None
            if mode == "full":
                agent.update(model=model_name(facts.ctx.get("model")), context=facts.context, pulls=list(facts.pulls))
                roots[sid] = _Session(agent=agent, cwd=cwd, projects=_projects(facts.calls, cwd, home),
                                      steps=list(facts.steps), message=facts.message)
            elif mode == "studio":
                agent.update(model=model_name(facts.ctx.get("model")), context=facts.context, pulls=list(facts.studio_pulls))
                roots[sid] = _Session(agent=agent, cwd=cwd, projects=[], steps=list(facts.studio_steps), message=facts.message)
                panels[sid] = facts.first_title, facts.latest_request
                if facts.reports:
                    report_groups.append(facts.reports)
            else:
                roots[sid] = _Session(agent=agent, cwd=cwd)
        elif mode != "sessions":
            model = facts.ctx.get("model")
            helper = {"id": sid, "name": facts.nickname or "Subagent", "family": family(model), "model": model_name(model),
                      "effort": facts.ctx.get("effort"), "state": "Working"}
            children[sid] = (facts.parent, st.st_mtime, helper)
    if children:
        _attach(roots, children, seated_at)
    if mode == "studio":
        result.tokens = daily.reported(seated_at)
    if roots:
        names = codex_index.names(home, frozenset(roots), studio=daily.studio)
        for sid, row in roots.items():
            name, title = names.get(sid, (None, None))
            if name is not None:
                row.agent["name"] = name
            if daily.studio:
                first_title, request = panels[sid]
                result._panels[sid] = panel_text(title if name is not None else first_title, request, row.agent["name"])
    if report_groups:
        usage_now = clock()
        cutoff = divmod(usage_now, 1)
        report = max((r for group in report_groups for r in group if r[0] <= cutoff),
                     key=lambda r: r[0], default=None)
        if report is not None:
            result.limits = {name: {"used": used, "resets": resets} for name, used, resets in report[1]
                             if resets > usage_now} or None
    return result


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
            roots[root].agent["subagents"].append(agent)
    for row in roots.values():
        row.agent["subagents"].sort(key=lambda helper: helper["name"])


def sessions(now=None):
    """(agent, folder) pairs for recent Codex sessions, newest log first."""
    return [(row.agent, row.cwd) for row in _collect(now, "sessions").values()]


def read(now=None, *, studio=False, snapshot_time=None, home=...):
    """Read rows newest first. Studio adds named rows, limits and tokens.

    JSON and dict(result) select only rows. Studio copy() keeps metadata.
    Explicit now pins reader clocks.
    """
    result = _collect(now, "studio" if studio else "full", snapshot_time, home=home)
    rows = result.rows if studio else result
    for sid, row in rows.items():
        rows[sid] = tuple(row)
    return result


def _thread_link(sid):
    if isinstance(sid, str) and re.fullmatch(helpers.UUID, sid) and sid[14] in "12345678" and sid[19] in "89ab":
        return "codex://threads/" + sid
    return None


def detail(session_id, rows):
    row = rows.get(session_id)
    if row is not None:
        row = _Session._make(row)
        if session_id == row.agent["id"]:
            fields = rows._panels.get(session_id, {}) if isinstance(rows, _StudioRows) else {}
            return {**row.agent, "steps": row.steps, "message": row.message, "link": _thread_link(session_id), **fields}
    return None
