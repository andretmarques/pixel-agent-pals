"""Lists recent Codex sessions as agents in the shape agents.describe returns. Nothing calls it yet.

Codex's files under $CODEX_HOME are undocumented, so every read tolerates missing or half-written data. Only the logs under
sessions/ and session_index.jsonl are opened, and only a few fields of them reach the result.
"""
import os, re, time
from pathlib import Path

import agents  # looked up at call time: agents.py will import this module
from clean import _asked, _condense, _headline, _title
from common import parse

HEAD = 1_000_000  # bytes read from a log's start, as agents.first_request reads
TIERS = re.compile(r"(?<![a-z])(astra|sol|terra|luna)(?![a-z])")
WANT = [b'"task_started"', b'"task_complete"', b'"turn_aborted"', b'"turn_context"', b'"item_completed"', b'"custom_tool_call']
ENDS = {"task_complete", "turn_aborted"}
DOING = {"CommandExecution": "Running a command", "FileChange": "Editing files", "McpToolCall": "Using a tool"}
ESCALATED = re.compile(r"""(?<![\w$])["']?sandbox_permissions["']?\s*:\s*["']require_escalated["']""")
WHY = re.compile(r"""(?<![\w$])["']?justification["']?\s*:\s*(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)')""")
WAITING = "Waiting for your answer"


def family(model):
    found = TIERS.search(model.lower()) if isinstance(model, str) else None
    return f"codex-{found[1]}" if found else "codex"


def _names(home):
    """Thread id -> the name Codex gave it, the newest line first."""
    names, index = {}, home / "session_index.jsonl"
    if index.is_symlink():  # a link may lead out of $CODEX_HOME
        return names
    # shortcut: only the last agents.CAP bytes of the index are read, so a name written before them is not found; upgrade if an index grows that big
    for rec in agents._scan(index, [b'"thread_name"']):
        if isinstance(rec.get("id"), str) and isinstance(rec.get("thread_name"), str):
            names.setdefault(rec["id"], rec["thread_name"])
    return names


def _payload(rec):
    p = rec.get("payload")
    return p if isinstance(p, dict) else {}


def _head(path):
    """The session_meta payload, the first request and the first turn_context payload, from a log's start."""
    with open(path, "rb") as f:
        lines = f.read(HEAD).split(b"\n")
    meta, asked, first = {}, None, {}
    try:
        rec = parse(lines[0])
        meta = _payload(rec) if isinstance(rec, dict) and rec.get("type") == "session_meta" else {}
    except ValueError:
        pass
    for line in lines[1:]:
        if asked is not None and first:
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


def _question(text):
    """The justification of an escalated call, as the page shows it."""
    m = WHY.search(text)
    if not m:
        return WAITING
    body = m[1] if m[1] is not None else re.sub(r'(?<!\\)"', '\\"', m[2].replace("\\'", "'"))
    try:
        body = parse('"' + body + '"')
    except ValueError:
        pass
    return _title(body) or WAITING  # shortcut: a template literal (backticks) is not read, it shows "Waiting for your answer"


def _slim(p):
    """The fields of a turn_context that _read uses, so the cache holds no large payload."""
    return {k: p[k] for k in ("model", "effort", "cwd") if isinstance(p.get(k), str)}


def _parse(path):
    """What a log says, apart from what depends on the time or the index: None for a sub-thread or a log with no id."""
    meta, asked, first = _head(path)
    sid, source = meta.get("id"), meta.get("source")
    if not isinstance(sid, str) or isinstance(source, dict) and "subagent" in source:
        return None
    life = ctx = doing = ask = None
    outputs, looked = set(), False
    for rec in agents._scan(path, WANT):
        top, p = rec.get("type"), _payload(rec)
        kind = p.get("type") if top in ("event_msg", "response_item") else top
        if not isinstance(kind, str):
            continue
        if top == "event_msg" and (kind == "task_started" or kind in ENDS):
            life = life or rec
            if kind == "task_started":
                break
        elif top == "turn_context":
            ctx = ctx or p
        elif kind == "item_completed" and doing is None:
            what = p.get("item", {}).get("type") if isinstance(p.get("item"), dict) else None
            doing = DOING.get(what, "Thinking") if isinstance(what, str) else None
        elif kind == "custom_tool_call_output" and isinstance(p.get("call_id"), str):
            outputs.add(p["call_id"])
        elif kind == "custom_tool_call" and p.get("name") == "exec" and not looked:
            looked = True  # only the newest exec call can be waiting
            args = p.get("input")
            if isinstance(args, str) and p.get("call_id") not in outputs and ESCALATED.search(args):
                ask = (agents._when(rec), _question(args))
    return sid, meta.get("cwd"), asked, _slim(first), life, _slim(ctx or {}), doing, ask


_cache = {}  # not locked: one thread calls sessions(). path -> ((size, mtime, agents.CAP), _parse result); a log is read again only when its key changes


def _read(path, size, mtime, now, names):
    key = (size, mtime, agents.CAP)
    hit = _cache.get(path)
    if hit is None or hit[0] != key:
        hit = _cache[path] = key, _parse(path)
    if hit[1] is None:
        return None
    sid, meta_cwd, asked, first, life, ctx, doing, ask = hit[1]
    ended = life is not None and life.get("type") == "event_msg" and _payload(life).get("type") in ENDS
    started = life is None and size > agents.CAP or life is not None and not ended  # a turn older than the tail is still running
    working = started and now - mtime <= agents.HOME_SECONDS  # shortcut: no pid in the logs, so a killed Codex shows Working up to HOME_SECONDS; upgrade if Codex writes its process
    state = ("Needs you" if ask else "Working") if working else "Idle"
    ctx = ctx or first
    model = ctx.get("model") if isinstance(ctx.get("model"), str) else None
    name = _title(names[sid], True) if isinstance(names.get(sid), str) else None
    stamps = [ask[0] if state == "Needs you" else None, agents._when(life) if life else None, mtime]
    cwd = ctx.get("cwd") if isinstance(ctx.get("cwd"), str) else meta_cwd
    agent = {"id": sid, "name": name or asked or "Unnamed agent", "family": family(model), "model": (_title(model) if model else None) or "Unknown model",
             "effort": ctx.get("effort") if isinstance(ctx.get("effort"), str) else None, "state": state,
             "activity": "" if state == "Idle" else ask[1] if state == "Needs you" else doing or "Thinking",
             "done": state == "Idle" and ended and _payload(life).get("type") == "task_complete", "context": None, "trouble": False, "pulls": [],
             "progress": None, "since": float(next(s for s in stamps if s is not None)), "link": None, "subagents": [], "lead": None, "team": None}
    return agent, cwd if isinstance(cwd, str) else None


def sessions(now=None):
    """(agent, folder) for each Codex session that changed within KEEP_SECONDS, newest log first. Sub-threads are left out."""
    now = time.time() if now is None else now
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser()
    inside = os.path.realpath(home / "sessions") + os.sep
    try:
        paths = list((home / "sessions").glob("*/*/*/rollout-*.jsonl"))
    except OSError:
        return []
    logs = []
    for p in paths:
        try:
            st = p.stat()
        except OSError:
            continue  # removed after the listing
        if now - st.st_mtime <= agents.KEEP_SECONDS and os.path.realpath(p).startswith(inside):  # a link out of sessions/ is not followed
            logs.append((st.st_mtime, st.st_size, p))
    for gone in set(_cache) - {p for _, _, p in logs}:
        _cache.pop(gone, None)
    names, found, seen = _names(home), [], set()
    for mtime, size, p in sorted(logs, key=lambda x: -x[0]):
        try:
            got = _read(p, size, mtime, now, names)
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            continue  # one damaged log never empties the list
        if got and got[0]["id"] not in seen:  # a resumed thread's older log is left out
            seen.add(got[0]["id"])
            found.append(got)
    return found
