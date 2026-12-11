"""Reads Claude Code's agents, what each is doing, its task list, its timing and the daily history.

Claude Code's files under ~/.claude are undocumented, so every read tolerates missing or half-written data.
"""
import calendar, collections, html, itertools, json, mmap, os, re, shutil, subprocess, sys, threading, time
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
PIECE = 4 << 20  # bytes of a log read at once when it is followed from its start
LINE_LIMIT = 32 << 20  # longest line read whole; a log's line can hold a whole reply of this size
USAGE_LIMIT = 64 << 20  # bytes of logs the token count reads in one refresh; after a start it catches up over the next ones
TURNS = 60  # records of conversation kept for the activity and the details panel
HOME_SECONDS = 1800  # an idle agent with no helper goes home after this long
CALLS = 20  # the newest tool calls that name a project decide the room
LOOK_BACK = 400  # tool calls looked at to find them
MOVE = 5  # calls in another project before an agent leaves the room it started in
NAME = 60  # longest made-up name
WAIT_SECONDS = 12 * 3600  # a background command older than this no longer counts: its notice that it finished may have been lost
LEAD = "Project coordinator"
LEAD_SECONDS = 2 * 3600  # a thread that names no project takes the room of its coordinator's newest thread that changed within this time
UNPLACED = ("No project", "Home folder")  # a Claude project's coordinator runs in the cloud: only the threads it started run here
ACTIVE_SECONDS = 120  # shortcut: a subagent counts as running if it wrote in the last 2 minutes, because many never record that they finished
PLAN = DATA / "plan.json"  # written by `pixel-agent-pals statusline`, which Claude Code runs only if the person set it up
WINDOWS = {"five_hour": "hours", "seven_day": "week"}  # Claude Code's names for the plan's limits -> the page's
# shortcut: Claude Code doesn't write the size of a model's context window. A conversation past the usual size must have the large one.
CONTEXT, LARGE_CONTEXT = 200_000, 1_000_000
CHECKS = re.compile(r"(?<![\w-])(?:test|tests|pytest|jest|vitest|mocha|rspec|tox|nox|tsc|lint|eslint|ruff|mypy|build|make|cargo|gradle|mvn|xcodebuild|ctest)(?![\w-])")
PULL = re.compile(r"https://github\.com/[\w.-]+/[\w.-]+/pull/\d+")
PULL_MADE = re.compile(r"\bgh\s+pr\s+create\b|\bgh\s+api\b(?=.*\brepos/[^/\s]+/[^/\s]+/pulls(?![/\w]))(?=.*\s(?:-f|-F|--field|--raw-field|-X\s*POST|--method\s+POST)\b)")
PULLS = 5  # newest pull requests kept per agent


def parse(text):
    """The value in a file or a line of a log. Text nested too deeply to read counts as damaged, like any other: a ValueError."""
    try:
        return json.loads(text)
    except RecursionError:
        raise ValueError("nested too deeply") from None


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
    if os.path.ismount(cwd):  # a session a Claude project started at the top of a disk
        return "No project"
    found = repository(cwd)
    if found:
        return found
    cwd = re.split(r"/\.claude/worktrees/|/task-workspaces/", cwd)[0]
    worktree = re.search(r"/([^/]+)-wt(/|$)", cwd)
    return label(cwd[:worktree.end(1)] if worktree else cwd)


def _identity(folder):
    try:
        st = os.stat(folder)
        return st.st_dev, st.st_ino
    except (OSError, ValueError):
        return None


_labels = {}  # room name -> folder path. A name is never given to another folder while the server runs.
_known = {}  # folder path, or (device, inode), -> room name
_loaded = [False]
_lock = threading.RLock()  # request threads and the refresh thread both look names up


def _load():
    """Names from the history, newest line first wins. At a start a name is free again when its folder is gone and the folder above
    is still there: a disk that is not connected frees nothing."""
    _loaded[0] = True
    latest = {}
    for line in _history_lines(HISTORY):
        try:
            e = parse(line)
            where, name = e.get("folder"), e.get("project")
        except (ValueError, AttributeError):
            continue
        if where and name and isinstance(where, str) and isinstance(name, str):
            latest.pop(where, None)
            latest[where] = name
    for where, name in latest.items():
        if name not in _labels and (os.path.exists(where) or not os.path.exists(os.path.dirname(where))):
            _labels[name], _known[where] = where, name
            if _identity(where):
                _known[_identity(where)] = name
            remote = origin(Path(where) / ".git")
            if remote:  # a clone looked up first after a restart still shares this room
                _known.setdefault(("remote", remote), name)


def label(folder, remote=None):
    """A project folder's name, with as many parents as it takes to differ from the name of another project. A folder is told apart
    by device and inode, so a link, a worktree or different capitals make no second room, and clones of one repository (`remote`, its
    normalized origin) share one. A missing folder keeps the name stored for its path; one never seen gets the first free name, which is not kept."""
    path = str(Path(folder))
    with _lock:
        if not _loaded[0]:
            _load()
        name = _known.get(path)
        if name:
            if remote:
                _known.setdefault(("remote", remote), name)
            return name
        key = _identity(path)
        name = _known.get(key) if key else None
        if name and _identity(_labels[name]) == key:  # an inode can be given to a new folder after the old one is deleted
            _known[path] = name
            return name
        name = _known.get(("remote", remote)) if remote else None
        if name:  # another clone, such as a temporary one, of a repository that already has a room
            _known[path] = name
            return name
        parts = Path(path).parts[1:] or (Path(path).name,)
        name = next((n for n in map("/".join, (parts[-d:] for d in range(1, len(parts) + 1))) if n not in _labels), "/".join(parts))
        if key:
            _labels[name], _known[path], _known[key] = path, name, name
            if remote:
                _known[("remote", remote)] = name
        return name


def origin(git_dir):
    """The origin remote of a repository, without scheme, user, port separator or .git, so ssh and https clones agree; else None."""
    try:
        found = re.search(r'^\[remote "origin"\][^\[]*?^\s*url\s*=\s*(\S+)', (Path(git_dir) / "config").read_text(errors="replace")[:65536], re.M | re.S)
    except (OSError, ValueError):
        return None
    if not found:
        return None
    url = re.sub(r"^[\w+.-]+://", "", found[1]).rsplit("@", 1)[-1] if "://" in found[1] or "@" in found[1] else found[1]
    url = re.sub(r"^([^/:]+):(?!\d+/)", r"\1/", url)  # git@host:owner/repo
    url = re.sub(r":\d+/", "/", url)
    return re.sub(r"(?:\.git)?/*$", "", url).lower() or None


def repository(folder):
    """Folder name of the git repository holding `folder`, seen through worktrees. None outside one or for a dot name."""
    try:
        folder, home = Path(folder), Path.home()
        for d in (folder, *folder.parents):
            if d == home:  # people keep their settings in a repository there
                return None
            git = d / ".git"
            if git.is_dir() or git.is_file():
                tree = git.is_file() and re.search(r"^gitdir: (.*?)(?:/\.git|\.git)/worktrees/", git.read_text(), re.M)
                name = Path(tree[1]).name if tree else d.name
                main = Path(tree[1]) if tree else d
                return None if not name or name.startswith(".") else label(main, origin(main / ".git"))
    except (OSError, ValueError):
        pass
    return None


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
    but a line that is begun is finished."""
    done = 0
    try:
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
    except OSError:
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


SEG = r"/[^/\s\"'`;|&<>()$*?\\,:=]+"
PATH = re.compile(r"(?<![\w.~/-])(?:~(?:%s)+|(?:%s){2,})" % (SEG, SEG))  # unquoted: absolute two folders deep, or under ~
QUOTED = re.compile(r"[\"'](~?/[^\"'\n]+)[\"']")  # quoted, so a folder name may hold spaces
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


EMPTY = {"turns": [], "plan": [], "model": None, "effort": None, "projects": [], "tasks": [], "pulls": [], "trouble": False, "title": None, "whole": True}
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
        self.reset()

    def reset(self):
        self.offset = self.calls = 0  # bytes read, and calls of a check
        self.launched, self.finished = {}, set()  # task id -> launch time, and task ids
        self.waiting, self.newest = {}, (0, False)  # check id -> number of its call, and (number, failed) of the newest check that has a result
        self.titles = {}  # kind of title record -> its newest readable title
        self.whole = True  # whether the last read reached the end of the log


_followed = {}  # log -> _Followed
TITLES = {"custom-title": "customTitle", "ai-title": "aiTitle"}  # kind of record -> its key; the custom title is shown first
FOLLOW = re.compile(b"|".join(re.escape(n) for n in (b"backgroundTaskId", b"<task-id>", b'"Bash"', *(f'"{n}"'.encode() for n in (*TITLES.values(), *STOPS)))))
RESULT_ID = re.compile(rb'"tool_use_id"\s*:\s*"([^"\\]*)"')
READ = 64 << 20  # bytes of one log read at a time, so a refresh does not wait for a whole large log
WAITING = 50  # checks without a result kept per log, the newest ones: some never get one


def _title(value):
    """A title as the page shows it, cleaned as a request is, or None when it has nothing to read in it."""
    title = _fit(_shorten(INVISIBLE.sub("", value[:PREFIX])))
    return title if any(c.isalnum() for c in title) else None


# Programs that only look at files, move them, print, install or steer the shell: a check's name after one of them is only mentioned.
LOOKERS = set("""grep egrep fgrep rg ag ack find fd ls tree cat bat head tail less more sed awk cut sort uniq wc diff cmp stat file du df echo printf cd pushd mkdir rmdir rm cp mv ln touch chmod
    chown tar zip unzip curl wget git gh which type command hash man open code vim nano test [ [[ for case select function export source . alias set unset read return exit kill pkill pgrep ps sleep
    wait date basename dirname realpath pwd pip pip3 brew apt apt-get""".split())
INSTALLS, BUILDERS = {"install", "i", "add", "remove", "uninstall", "pip"}, {"make", "mvn", "gradle", "gradlew"}  # npm install jest runs no check, make install does
BEFORE = re.compile(r"\w+=.*|-.*|\d[\d.]*[smhd]?|[!{]|if|then|else|elif|while|until|do|time|env|sudo|nice|nohup|exec|timeout|caffeinate|xargs|rtk")  # words that may stand before the program
SHELL = re.compile(r"(?:^|[\s;&|(/])(?:ba|da|z)?sh(?!\S)[^;&|\n]*$")
SHELL_C = re.compile(r"\b(?:ba|da|z)?sh(?:\s+[\w+-]+)*\s+-\w*c\s*$")
QUOTES = re.compile(r"""'[^']*'|"[^"\\]*(?:\\.[^"\\]*)*"|\\.|\$\(\([^()]*\)\)|(?<!\S)#[^\n]*""", re.S)
WRITTEN = re.compile(r'"[^"<$]*\$\([^"<)]*(?=<<)|' + QUOTES.pattern + r"|(?<!<)<<(?!<)-?\s*(['\"]?)([A-Za-z_]\w*)\1")  # <<EOF outside quotes or in "$(: the lines up to EOF are text, unless a shell reads them
COMMAND = 200_000  # characters of a command looked at


def _runs_check(command):
    """Whether a shell command runs a test, build or linter, and doesn't only mention one."""
    command = command[:COMMAND]
    if not CHECKS.search(command):
        return False
    lines = command.split("\n")
    last = {line.strip(): i for i, line in enumerate(lines)}  # where each line is seen last: a text needs its closing line
    starts = list(itertools.accumulate((len(line) + 1 for line in lines), initial=0))
    dropped, row, at, m, inside = set(), 0, 0, WRITTEN.search(command), False
    while m:  # over the whole command at once: a quote may span lines
        row, at = row + command.count("\n", at, m.start()), m.start()
        if inside and m[0][0] == '"':  # the " that ends a "$( with a text in it
            inside, m = False, WRITTEN.search(command, at + 1)
        elif m[2] and last.get(m[2], -1) > row and not SHELL.search(command, max(0, at - 100), at):
            end = next(j for j in range(row + 1, len(lines)) if lines[j].strip() == m[2])
            dropped.update(range(row + 1, end + 1))
            row, at = end + 1, starts[end + 1]
            m = WRITTEN.search(command, at)
        else:
            inside, m = inside or (m[0][0] == '"' and m[0][-1] != '"'), WRITTEN.search(command, m.end())
    command = "\n".join(line for i, line in enumerate(lines) if i not in dropped)

    def plain(m):
        """A quoted text as one word, unless it is a command itself."""
        inner = m[0][1:-1]
        if m[0][0] in "\\#$":
            return " " if m[0] == "\\\n" or m[0][0] == "#" else "_"
        if SHELL_C.search(command, max(0, m.start() - 60), m.start()):
            return f"\n{inner}\n"
        if m[0][0] == '"' and "$(" in inner:
            return "_" + inner[inner.index("$("):]
        return "_" if re.search(r"[\s;&|()`]", inner) else inner
    for part in re.split(r"[;&|(\n`]", QUOTES.sub(plain, command)):
        words = list(itertools.dropwhile(BEFORE.fullmatch, re.sub(r"[<>]+\s*\S*", " ", part).replace(")", " ").split()))
        if words[1:2] == ["-m"] and re.fullmatch(r"(?:.*/)?python[\d.]*", words[0]):  # python3 -m pytest
            words = words[2:]
        name = words[0].rsplit("/", 1)[-1] if words else ""
        if name not in LOOKERS and (name in BUILDERS or not INSTALLS.intersection(words[1:2])) and CHECKS.search(" ".join(words)):
            return True
    return False


def _note(state, rec):
    """Adds what one record says about background commands and checks."""
    result = rec.get("toolUseResult")
    if isinstance(result, dict) and isinstance(result.get("backgroundTaskId"), str):
        state.launched.setdefault(result["backgroundTaskId"], _when(rec))
    kind, notices = rec.get("type"), []
    if isinstance(kind, str) and kind in TITLES and isinstance(rec.get(TITLES[kind]), str):
        title = _title(rec[TITLES[kind]])
        if title:  # nothing to read in it: the earlier title stays
            state.titles[kind] = title
    if kind == "user":  # a notice the agent quotes in its own reply does not finish a command
        for i in _items(rec):
            tool = i.get("tool_use_id")
            if i.get("type") == "text":
                notices.append(i.get("text"))
            elif i.get("type") == "tool_result" and isinstance(tool, str) and tool in state.waiting:
                state.newest = max(state.newest, (state.waiting.pop(tool), i.get("is_error") is True))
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
    """What a log says about its background commands, checks and title: the launch times of the commands still running, oldest first,
    whether the newest check that has a result failed, and the title to show: the newest custom title, else the newest AI title,
    None when there is none; and whether the log was read to its end. A long one is read over several calls: until its end, nothing runs
    and nothing failed, since a later line may say so. Only what is new is read. What was read is kept until the log is rewritten, or until
    nobody has changed it for a day and it is gone, or was read to its end and is under READ."""
    try:
        path.stat()  # a log that is gone gets no state
        state = _followed.setdefault(path, _Followed())
        with state.lock:
            if path.stat().st_size < state.offset:  # rewritten shorter. Asked under the lock: another thread may have just read on
                state.reset()
            if not state.offset:
                with _naming:
                    _names.pop(path, None)  # read from its start: its first request may be another one now
            start, whole = state.offset, True
            for piece in _pieces(path, state):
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
            state.whole = whole
            if not whole:
                return [], False, title, False
            return sorted(t for k, t in state.launched.items() if k not in state.finished and t), state.newest[1], title, True
    except OSError:
        return [], False, None, True


def digest(path, helper=False):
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
    launches, failed, title, whole = ([], False, None, True) if helper else follow(path)
    return {"turns": turns[::-1], "plan": plan[::-1], "model": model, "effort": effort, "projects": [] if helper else recent_projects(path),  # only a main agent has a room
            "tasks": launches, "pulls": [] if helper else pull_requests(path), "trouble": failed, "title": title, "whole": whole}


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


def _cached(path, helper=False):
    if path is None:
        return EMPTY
    mtime, kept = modified(path), _digests.get(path)
    if kept and kept[0] == mtime:
        return kept[1]
    seen = digest(path, helper)
    _digests.pop(path, None)
    if seen["whole"]:  # else the next refresh reads on, also when the log does not change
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


_rooms = {}  # session id -> [room, last seen]: the room an agent had stays while no project has most of its calls


def room(sid, cwd, projects, lead=None):
    """The project most of the newest calls touched, calls being lists of the projects each named; else the room it had,
    else where it started. Of several with the top count, the one it is in, else the first by name. It takes MOVE calls to move, but
    a thread with a coordinator that started outside any project moves at the first: many run for a minute or two."""
    count = collections.Counter(p for names in projects for p in names)
    best = max(count.values(), default=0)
    tied = sorted(p for p, n in count.items() if n == best)
    here = _rooms[sid][0] if sid in _rooms else project(cwd)
    if best * 2 > len(projects) and (best >= MOVE or lead and project(cwd) in UNPLACED):
        _rooms[sid] = [here if here in tied else tied[0], 0]
    kept = _rooms.setdefault(sid, [here, 0])
    kept[1] = time.time()
    return kept[0]


def _asked(said):
    """What the person asked, from a user record's text, in one pass over its leading tagged blocks: a command with its
    arguments, a relayed note, else the text after the blocks. Shell lines and Claude Code's own blocks are skipped.
    Empty when nothing is left or a tag never closes."""
    i, name, args = 0, "", ""
    while True:
        while i < len(said) and said[i].isspace():
            i += 1
        tag = TAG.match(said, i)
        if not tag:
            return html.unescape(" ".join(filter(None, (name, args))) if name else said[i:].strip())
        end = said.find(f"</{tag[1]}>", tag.end())
        if end < 0:
            return ""
        inner = said[tag.end():end]
        if tag[1] == "command-name":
            name = inner.strip()
        elif tag[1] == "command-args":
            args = inner.strip()
        elif tag[1] == "relay" and "<note>" in inner and "</note>" in inner:
            return html.unescape(inner.split("<note>", 1)[1].split("</note>", 1)[0].strip())
        i = end + len(tag[1]) + 3


TAG = re.compile(r"<([\w-]+)[^>]*>")
MARKERS = re.compile(r"\[(?:Image #\d+|Pasted text #\d+(?: \+\d+ lines)?)\]|(?<![\w/*])\*\*(?=[^\s*/])|(?<=[^\s*/])\*\*(?![\w/*])")  # what Claude Code puts in for a picture or a paste, and bold (not the stars of a file pattern)
LINKS = re.compile(r"!?\[([^\]]{0,200})\]\([^)\s]*\)")  # a Markdown link shows its text
MARKS = re.compile(r"^(?:\s|>|#+(?=\s)|[-*+•](?=\s)|\d{1,3}[.)](?=\s|$)|\[[ xX]\](?=\s|$)|__)*")  # a quote, heading, bullet, checkbox, number or bold at a line's start
INVISIBLE = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f​﻿‪-‮⁦-⁩]")  # control characters, and marks that hide or reverse text; the joiner stays for emoji and Indic scripts
FILES = "js|jsx|ts|tsx|py|md|json|ya?ml|html|css"  # a name with one of these endings, in any case, is a file and no site
ENDS = "\\s，。！？；：、（）「」『』《》【】—…"  # what ends an address
LOCATIONS = re.compile(  # shortcut: an unquoted folder name with a space is cut at the space, since prose cannot tell where it ends
    r"(?:[a-zA-Z][a-zA-Z0-9+]{0,30}://|(?:(?<![/\\~])|(?<=//))(?=[wW]{3}\.[\w-]+\.\w))(?P<address>[^" + ENDS + "]+)"
    r"|(?<!\w)(?P<q>[\"'])(?P<quoted>~(?:/[^/\"'\n]+)+|(?:/[^/\"'\n]+){2,})/?(?P=q)"  # a quoted folder name may hold spaces
    "|" + PATH.pattern + "/?")
# A web address without https:// or www., read in what LOCATIONS left: it starts a word and has a site with a dot, localhost or an IP address, then /, ? or #.
# A user name and password before the site go with the match, and a port of digits before / is no password. Labels, parts, the user name and the password are capped, so each start does bounded work.
BARE = re.compile(r"(?:(?<![\w/\\~-])(?<![\w-]\.)|(?<=//))(?![(\[{<\"'`])(?:[^" + ENDS + r"/?#:@]{0,200}(?::(?!\d+[/?#])\S{0,200}?)?@)?"
                  r"(?=(?:(?:[\w-]{1,63}\.){1,29}(?!(?i:" + FILES + r")\.?[/?#:])[^\W\d_]{2,24}\.?|(?i:localhost)|\d{1,3}(?:\.\d{1,3}){3}(?!/\d))(?::\d+)?[/?#])(?P<address>[^" + ENDS + "]+)")
SENTENCE = re.compile(r"(?<!\.[^\W\d_])[.!?]+(?=\s|$)|[。！？।॥۔؟]+")  # not the dot of "e.g." or "U.S."
PREFIX, SENTENCE_MIN = 4000, 8  # characters of a request read; shortest sentence
OPENS = {")": "(", "]": "[", "}": "{", ">": "<"}  # a closing bracket and the one that opens it


def _shorten(said):
    """Web addresses cut to their site and folder paths to their last part: those with a scheme, www. or a slash first, then bare ones."""
    return BARE.sub(_location, LOCATIONS.sub(_location, said))


def _location(m):
    if m["address"]:  # only the site: the rest can hold a key
        address = m["address"].rstrip(")]}>\"'`.,;:!?*_")
        parts = re.split(r"[/?#\\]", address, maxsplit=1)
        site = parts[0].rsplit("@", 1)[-1]
        site = re.sub(r"(?i)^www\.", "", re.match(r"\[[\da-fA-F:.]*\]|[\w.-]*", site)[0])
        tail = m["address"][len(address):]
        if len(parts) > 1:  # after a path the key can end in _ or *, or close a bracket it opened
            tail = "".join(c for c in tail if c not in "_*" and OPENS.get(c, "\n") not in address)
        return (site or (m[0][:5].lower() == "file:" and re.split(r"[?#]", address)[0].rstrip("/").rsplit("/", 1)[-1]) or "link") + tail
    if m["quoted"]:
        return m["q"] + m["quoted"].rstrip("/").rsplit("/", 1)[-1] + m["q"]
    body = m[0].rstrip(".!")
    return (body.rstrip("/").rsplit("/", 1)[-1] or m[0]) + m[0][len(body):]  # the sentence's own dot stays


def _fit(said):
    """At most NAME characters: cut at a space only when more than half is kept, and never after a joiner."""
    said = " ".join(said.split())
    if len(said) <= NAME:
        return said
    head = said[:NAME - 1]
    space = head.rfind(" ")
    return (head[:space] if space * 2 > NAME else head).rstrip("‍") + "…"


def _headline(said):
    """The first line of a request with something to read, without marks, paths cut to their last part, up to the end of its first sentence."""
    for line in INVISIBLE.sub("", MARKERS.sub("", LINKS.sub(r"\1", said[:PREFIX]))).splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            continue
        line = MARKS.sub("", line, 1).strip()
        if any(c.isalnum() for c in line):
            line = _shorten(line)
            return _fit(next((line[:m.end()] for m in SENTENCE.finditer(line) if m.end() >= SENTENCE_MIN), line))
    return ""


_names = {}  # path -> (size when read, name, final)
_naming = threading.Lock()  # held while a first request is read and kept, so `follow` cannot drop the old one in between


def first_request(path):
    """The first request of a session, the name for one Claude Code did not give. Only the first 1,000,000 bytes are read. A found
    request stays until `follow` reads the log from its start; without one, the log is looked at again when it grows, unless 1,000,000 bytes were read."""
    with _naming:
        try:
            size = path.stat().st_size
            kept = _names.get(path)
            if kept and (kept[2] or kept[0] == size):
                return kept[1]
            with open(path, "rb") as f:
                lines = f.read(1_000_000).split(b"\n")
        except OSError:
            return None
        name = _first_request(lines)
        _names[path] = (size, name, name is not None or size >= 1_000_000)
        return name


def _first_request(lines):
    for line in lines:
        if b'"type":"user"' not in line:
            continue
        try:
            rec = parse(line)
        except ValueError:
            continue
        if not isinstance(rec, dict) or rec.get("type") != "user" or any(rec.get(k) for k in ("isSidechain", "isCompactSummary", "isVisibleInTranscriptOnly")):
            continue
        said = "\n".join(i["text"] for i in _items(rec) if i.get("type") == "text" and isinstance(i.get("text"), str))
        if rec.get("isMeta") and not (said.lstrip().startswith("<relay") and "<note>" in said):  # a request from another session is flagged like Claude Code's own text
            continue
        said = _headline(_asked(said))
        if said:
            return said
    return None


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
            return " ".join(_shorten(INVISIBLE.sub("", found[1])).split()), found[2]
    return None


def coordinator(path):
    """The Claude project that started this session, from the note it opened with: the project's id when its system prompt names
    one, else the cloud session that sent the note; else None. Claude Code marks that note as its own text, so a person typing one
    is never taken for a coordinator. Every thread of a project shares one desk, however many sessions sent their notes."""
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


_places = {}  # log -> (change time, room or None): an ended thread keeps its room until its log changes


def thread_room(path):
    """The room a thread had, running or ended: the one it was given, else the project most of its newest calls named; else None."""
    sid = path.stem
    if sid in _rooms:
        return _rooms[sid][0]
    changed = modified(path)
    if path in _places and _places[path][0] == changed:
        return _places[path][1]
    count = collections.Counter(p for names in recent_projects(path) for p in names)
    _places[path] = (changed, count.most_common(1)[0][0] if count else None)
    return _places[path][1]


def recent_leads(now):
    """Coordinators of threads whose logs changed in the last LEAD_SECONDS, running or ended: id -> {"room": the room of its newest
    thread that worked in a project}, for placing a thread that names no project."""
    found, recent = {}, set()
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
        where = thread_room(path)
        if where and where not in UNPLACED:
            seen["room"] = where  # newest last
    for path in [p for p in _places if p not in recent]:
        del _places[path]
    return found


def replaced(logs):
    """Claude project ids that a newer project of the same name replaced: every listed log of the old id last changed before any
    of the new one's. A deleted project's logs stop, so two projects in use at once never replace each other."""
    spans = {}
    for log in logs:
        lead = coordinator(log)  # fills lead_names
        if lead and lead_names.get(lead):  # not a cloud session, and not a name that cleans to nothing
            first, last = spans.get(lead, (float("inf"), 0))
            spans[lead] = (min(first, modified(log)), max(last, modified(log)))
    return {old for old, (_, last) in spans.items() for new, (first, _) in spans.items() if lead_names[old] == lead_names[new] and last < first}


def with_leads(rooms):
    """Adds a desk for each Claude project coordinator, in the room where most of the threads it started sit, and seats its
    threads there right after it. `rooms` maps a project to its agents, each with a `lead`. Changes `rooms` in place."""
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


def describe(agent, now, sessions, log=None, seen=None):
    sid = agent["sessionId"]
    info = sessions.get(sid, {})
    log = log or transcript(sid)
    seen = seen or _cached(log)
    state = STATES.get(agent.get("status") or agent.get("state") or "", "Idle")
    asked = question(seen["turns"])
    if asked and agent.get("pid"):  # a session that was closed mid-question waits for nobody
        state = "Needs you"
    doing = "" if state == "Idle" else asked or "Waiting for you" if state == "Needs you" else activity(seen["turns"])
    stamp = info.get("statusUpdatedAt")
    since = stamp / 1000 if _number(stamp) and stamp else None
    helpers = subagents(sid, now)
    running = [t for t in seen["tasks"] if now - t < WAIT_SECONDS] if agent.get("pid") else []  # a closed session runs nothing
    if state == "Idle" and (running or helpers):  # its turn is over, but something it started is still going
        state, since = "Waiting", min(running) if running else since
        doing = "Waiting on " + " and ".join(filter(None, [running and plural(len(running), "background command"), helpers and plural(len(helpers), "helper")]))
    bridge = info.get("bridgeSessionId")
    points = progress(seen["plan"])
    name = agent.get("name")
    if info.get("nameSource") == "derived":
        name = seen["title"] or (log and first_request(log))
    return {"id": sid, "name": name or "Unnamed agent", "family": family(seen["model"]),
            "model": model_name(seen["model"]), "effort": seen["effort"], "state": state,
            "activity": doing, "done": state == "Idle" and finished(seen["turns"]), "context": context(seen["turns"]),
            "trouble": state != "Needs you" and seen["trouble"], "pulls": seen["pulls"],
            "progress": list(points) if points else None,
            "since": since,
            "link": f"https://claude.ai/code/{bridge}" if isinstance(bridge, str) and bridge.startswith("session_") else None,
            "subagents": helpers, "lead": coordinator(log), "team": None}


def plural(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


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
            data = parse(f.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and isinstance(data.get("sessionId"), str):
            info[data["sessionId"]] = data
    return info


SLEEP_SECONDS = 120  # two snapshots further apart than this mean the computer slept, or nothing could be read
KEEP_SECONDS = 86400
HISTORY_BYTES = 1_000_000  # shortcut: about 6,000 stretches, far more than a day; read by date if that is ever too few
# agent id -> nothing before this moment counts again: that time is saved already, or the agent was not working.
# shortcut: a restart forgets it, so a question answered just before one counts as work.
_counted = {}


def began(a):
    """When the current stretch of work started: the later of the status change and the last time already counted."""
    return max(filter(None, (a.get("since"), _counted.get(a["id"]))), default=None)


def last_sign(sid, since):
    """When the session last showed life: its status time, else its transcript's change time, or a helper's if later.
    Change times only, no reads. A helper counts finished or not, since many never record that they finished."""
    log = transcript(sid)
    times = [since or (log and modified(log))] + [modified(h) for h in PROJECTS.glob(f"*/{sid}/subagents/**/agent-*.jsonl")]
    return max(filter(None, times), default=None)


def people(s):
    """(project, agent) for everyone in a snapshot, at home or not."""
    return [(r["project"], a) for r in s["rooms"] for a in r["agents"]] + [(a["project"], a) for a in s["home"]]


def record(history, before, after, now):
    """Appends one line per main agent whose stretch of work ended since the previous snapshot."""
    def index(s):
        return {a["id"]: (a, where) for where, a in people(s)}
    new, lines = index(after), []
    for sid, (a, where) in (index(before).items() if before else ()):
        start = began(a)
        if a["state"] != "Working" or not start:
            continue
        slept, (cur, there) = now - before["now"] > SLEEP_SECONDS, new.get(sid, (None, None))
        moved = cur and (cur["since"] or 0) > (a["since"] or 0)
        if not slept and cur and cur["state"] == "Working" and not moved and there == where:  # another room ends the stretch
            continue
        end = before["now"] if slept else min(max(cur["since"], before["now"]), now) if moved and cur["since"] > start else now
        if end - start >= 1:
            lines.append({"at": end, "id": sid, "name": a["name"], "project": where, "family": a["family"], "seconds": int(end - start),
                          **({"folder": _labels[where]} if where in _labels else {})})  # so a restart finds the names again
        _counted[sid] = now if slept else end
    for sid, (a, _) in new.items():
        if a["state"] != "Working" or not (a["since"] or sid in _counted):
            _counted[sid] = now
    for sid in [k for k, v in _counted.items() if k not in new and v < now - KEEP_SECONDS]:
        del _counted[sid]
    if lines:
        with history.open("a") as f:
            for line in lines:
                f.write(json.dumps(line) + "\n")


def _number(x):  # a float can hold it: NaN, infinities and ints too large for a float are not numbers here
    return isinstance(x, (int, float)) and not isinstance(x, bool) and abs(x) <= sys.float_info.max


def _history_lines(history):
    try:
        with history.open("rb") as f:
            size = f.seek(0, 2)
            f.seek(max(0, size - HISTORY_BYTES))
            lines = f.read().decode(errors="replace").splitlines()
    except OSError:
        return []
    return lines[1:] if size > HISTORY_BYTES else lines  # the first line of a cut read is probably broken


def recap(history, now, rooms=()):
    """Seconds worked since midnight: the total, then by project and by agent, most first. Work still running counts."""
    midnight = time.mktime(time.localtime(now)[:3] + (0, 0, 0, 0, 0, -1))
    rows = {}  # (project, id) -> [name, family, seconds, spans]; old lines without an id group per project

    def add(where, sid, name, kind, start, end):
        secs = int(end - max(start, midnight))
        if secs > 0:
            row = rows.setdefault((where, sid), [name, kind, 0, []])
            row[:2] = name, kind  # the latest name wins
            row[2] += secs
            row[3].append([int(max(start, midnight)), int(end)])
    for line in _history_lines(history):
        try:
            e = parse(line)
            where, kind, sid, name = e.get("project", "No project"), e.get("family", "unknown"), e.get("id"), e.get("name")
            if not (all(isinstance(x, str) for x in (where, kind)) and all(x is None or isinstance(x, str) for x in (sid, name))
                    and _number(e["at"]) and _number(e["seconds"])):
                continue
            add(where, sid if sid and name else None, name if sid and name else "Earlier work", kind, e["at"] - e["seconds"], e["at"])
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
    for room in rooms:
        for a in room["agents"]:
            if a["state"] == "Working" and began(a):
                add(room["project"], a["id"], a["name"], a["family"], began(a), now)
    projects = {}
    for (where, _), (name, kind, secs, spans) in rows.items():
        projects.setdefault(where, []).append({"name": name, "family": kind, "seconds": secs, "spans": merged(spans)})
    out = [{"project": where, "seconds": sum(r["seconds"] for r in people), "agents": sorted(people, key=lambda r: -r["seconds"])} for where, people in projects.items()]
    out.sort(key=lambda p: -p["seconds"])
    return {"seconds": sum(p["seconds"] for p in out), "projects": out}


def merged(spans, gap=60):
    """Stretches of work in time order, those less than `gap` seconds apart joined, for the day's timeline."""
    out = []
    for start, end in sorted(spans):
        if out and start - out[-1][1] <= gap:
            out[-1][1] = max(out[-1][1], end)
        else:
            out.append([start, end])
    return out


class _Usage:
    """What the token count keeps of one log between reads."""
    def __init__(self):
        self.offset, self.replies = 0, {}  # bytes read, and message id -> (day, session, cwd, tokens)


_usage = {}  # log -> _Usage
USAGE_KEYS = ("input_tokens", "output_tokens", "cache_creation_input_tokens")  # not what was reread from the cache: that counts the same text again and again


def _read_usage(path, state, limit, day):
    """Adds the token counts of the replies of `day` written since the last read, at most `limit` bytes. Returns the bytes read."""
    start = state.offset
    for piece in _pieces(path, state, limit):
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


def tokens(now):
    """Tokens Claude Code sent and received since midnight, helpers included: the total and by project, most first.
    A session counts in the room it sits in, else the project of its folder. Each refresh reads at most USAGE_LIMIT bytes of logs,
    but it finishes a line that is begun, so it can pass the limit by one line."""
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
            where = _rooms[sid][0] if sid in _rooms else places.get(cwd) or places.setdefault(cwd, project(cwd) if cwd else "No project")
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


def snapshot():
    now = time.time()
    if PROJECTS.exists():
        os.listdir(PROJECTS)  # raises when the system blocks this folder; a search would only find nothing
    sessions = session_info()
    rooms, home, leads = {}, [], recent_leads(now)
    listed = [(agent, transcript(agent["sessionId"])) for agent in listing()]  # one search of the projects folder serves both
    gone = replaced([log for _, log in listed])
    for agent, log in listed:
        if coordinator(log) in gone:  # its project was deleted and made again: the threads leave with its board
            continue
        seen = _cached(log)
        a = describe(agent, now, sessions, log, seen)
        where = room(a["id"], agent["cwd"], seen["projects"], a["lead"])
        if where in UNPLACED and leads.get(a["lead"], {}).get("room"):  # a thread that names no project works for its coordinator's
            where = _rooms[a["id"]][0] = leads[a["lead"]]["room"]
        word = agent.get("status") or agent.get("state")
        sign = last_sign(a["id"], a["since"]) if a["state"] == "Idle" and not a["subagents"] and (word == "idle" or not agent.get("pid")) else None
        if sign and now - sign > HOME_SECONDS:  # an unknown word with a live process may be work, so it stays
            home.append({**a, "project": where, "since": sign})
        else:
            rooms.setdefault(where, []).append(a)
    for sid in [k for k, v in _rooms.items() if v[1] < now - KEEP_SECONDS]:  # not on one missed listing: the agent may be back
        del _rooms[sid]
    # A log nobody changed for a day is forgotten when it is gone, or was read to its end and is under READ: a longer one would be read
    # from its start again over several refreshes if its agent came back. modified() is 0 for a log that is gone
    for log in [p for p, f in list(_followed.items()) if now - modified(p) > KEEP_SECONDS and (not modified(p) or f.whole and f.offset < READ)]:
        _followed.pop(log, None)
    with_leads(rooms)
    return {"now": now, "today": None, "tokens": None, "plan": plan(now), "home": sorted(home, key=lambda a: a["name"].lower()),
            "rooms": [{"project": name, "agents": rows} for name, rows in sorted(rooms.items(), key=lambda r: r[0].lower())]}


def detail(session_id):
    """The panel for one listed agent. The id is only matched, never turned into a path."""
    now = time.time()
    agent = next((a for a in listing() if a.get("sessionId") == session_id), None)
    if agent is None:
        return None
    log = transcript(session_id)
    seen = _cached(log)  # once: each read of a long log moves on in it
    steps, message = [], None
    for turn in reversed(seen["turns"]):
        if turn.get("type") != "assistant":
            continue
        for item in reversed(_items(turn)):
            if item.get("type") == "tool_use" and len(steps) < 8:
                steps.append(describe_tool(item))
            elif item.get("type") == "text" and message is None and isinstance(item.get("text"), str):
                message = item["text"][:600]
    return {**describe(agent, now, session_info(), log, seen), "steps": steps, "message": message}
