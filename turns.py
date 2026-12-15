"""What the newest records say: activity, progress, question, finished, context."""
from pathlib import Path
import re

import clean, shell
from common import _items, _message, _number, _uses


PLAN_TOOLS = {"mcp__ccd_turn__update_plan", "TodoWrite"}
VERBS = {"Edit": "Editing", "MultiEdit": "Editing", "Write": "Writing", "Read": "Reading"}
FIXED = {"AskUserQuestion": "Asking you a question"}
STEP_LIMIT, RUN_COMMAND, EDIT_FILES = 8, "Running a command", "Editing files"
# shortcut: Claude Code doesn't write the size of a model's context window. A conversation past the usual size must have the large one.
CONTEXT, LARGE_CONTEXT = 200_000, 1_000_000


def describe_tool(use):
    """One line for a tool call: its description, then verb and file, then its name."""
    inp = use.get("input") if isinstance(use.get("input"), dict) else {}
    name = use.get("name") or ""
    if isinstance(inp.get("description"), str) and inp["description"].strip():
        return inp["description"].strip()
    if name in VERBS and isinstance(inp.get("file_path"), str):
        return f"{VERBS[name]} {Path(inp['file_path']).name}"
    return FIXED.get(name) or "Using " + name.split("__")[-1].replace("_", " ")


def safe_step(kind, value, path_limit):
    """Format only fixed Codex action labels and a validated file leaf for the keyed panel."""
    if kind == "CommandExecution":
        if isinstance(value, list) and value and all(isinstance(word, str) and "\0" not in word for word in value):
            return RUN_COMMAND if value[0] != "pytest" or not shell._checks_words(value, direct=True) else "Running checks"
        if isinstance(value, str) and value.strip() and "\0" not in value:
            if (len(value) <= shell.COMMAND and re.fullmatch(r"[\w./ \t-]+", value)
                    and value.split()[0] == "pytest" and shell._runs_check(value)):
                return "Running checks"
            return RUN_COMMAND
        return None
    if kind != "FileChange" or not isinstance(value, str) or not value or len(value) >= path_limit:
        return None if kind != "FileChange" else EDIT_FILES
    path = value.replace("\\", "/")
    if path.startswith("/"):
        path = path[1:]
    elif re.match(r"^[A-Za-z]:/", path):
        path = path[3:]
    parts = path.split("/")
    leaf = parts[-1]
    directory = parts[:-1]
    if (not leaf or leaf in (".", "..") or leaf != leaf.strip() or len(leaf) > clean.NAME - len("Editing ")
            or directory and directory[0].lower() == "localhost"
            or any(not part or part not in (".", "..") and
                   (part != part.strip() or not all(c.isalnum() or c in " _-" for c in part))
                   for part in directory)
            or not all(c.isalnum() or c in " ._-" for c in leaf)):
        return EDIT_FILES
    title = clean._title(" ".join(leaf.split()))
    return "Editing " + title if title else EDIT_FILES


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
                for n in inp.get("done") if isinstance(inp.get("done"), list) else []:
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


def finished(turns):
    """True when the newest record is a reply in words with no tool call after it: the agent ended its turn with a result."""
    last = turns[-1] if turns else {}
    return last.get("type") == "assistant" and not _uses(last) and any(i.get("type") == "text" for i in _items(last)) and not last.get("isApiErrorMessage")


def context(turns):
    """How full the context window is, 0 to 1, from the token counts of the newest reply; None before the first."""
    for turn in reversed(turns):
        usage = _message(turn).get("usage")
        if turn.get("type") == "assistant" and isinstance(usage, dict) and not turn.get("isSidechain"):
            used = sum(v for k, v in usage.items() if k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens") and _number(v))
            if used:
                return round(min(1, used / (CONTEXT if used <= CONTEXT else LARGE_CONTEXT)), 2)
    return None
