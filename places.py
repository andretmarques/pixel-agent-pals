"""Which project a folder is, its room name kept across restarts, and which room an agent sits in."""
import collections, os, re, threading, time
from pathlib import Path

from common import DATA, _history_lines, parse


HISTORY = DATA / "history.jsonl"
MOVE = 5  # calls in another project before an agent leaves the room it started in
UNPLACED = ("No project", "Home folder")  # a Claude project's coordinator runs in the cloud: only the threads it started run here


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
    is still there: a disk that is not connected frees nothing. It reads the disk before it takes the lock, and the first load to finish
    is the one that counts."""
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
    found, taken = [], set()
    for where, name in latest.items():
        if name not in taken and (os.path.exists(where) or not os.path.exists(os.path.dirname(where))):
            taken.add(name)
            found.append((where, name, _identity(where), origin(Path(where) / ".git")))
    with _lock:
        if _loaded[0]:  # another lookup loaded first, and rooms may already be named from it
            return
        for where, name, key, remote in found:
            _labels[name], _known[where] = where, name
            if key:
                _known[key] = name
            if remote:  # a clone looked up first after a restart still shares this room
                _known.setdefault(("remote", remote), name)
        _loaded[0] = True


def label(folder, remote=None):
    """A project folder's name, with as many parents as it takes to differ from the name of another project. A folder is told apart
    by device and inode, so a link, a worktree or different capitals make no second room, and clones of one repository (`remote`, its
    normalized origin) share one. A missing folder keeps the name stored for its path; one never seen gets the first free name, which is not kept."""
    path = str(Path(folder))
    if not _loaded[0]:
        _load()
    with _lock:
        name = _known.get(path)
        if name:
            if remote:
                _known.setdefault(("remote", remote), name)
            return name
    key = _identity(path)  # the disk is read between holds of the lock, so a slow disk holds up only this lookup
    with _lock:
        seen = _known.get(key) if key else None
        old = _labels.get(seen)
    alive = old is not None and _identity(old) == key  # an inode can be given to a new folder after the old one is deleted
    with _lock:
        name = _known.get(path)
        if name:  # another lookup named this path since the first hold
            return name
        name = _known.get(key) if key else None
        if name and (alive or name != seen):  # a name given since the look above came from another lookup of this folder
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
