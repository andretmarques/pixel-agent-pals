"""Which project a folder is, its room name kept across restarts, and which room an agent sits in."""
import collections, os, re, threading, time
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from pathlib import Path

from common import DATA, Pending, Reads, _history_lines, parse


HISTORY = DATA / "history.jsonl"
MOVE = 5  # calls in another project before an agent leaves the room it started in
UNPLACED = ("No project", "Home folder")  # a Claude project's coordinator runs in the cloud: only the threads it started run here


class Registered(str):
    """A room name backed by a saved folder identity."""
    __slots__ = ()


class _Scope:
    def __init__(self, seconds):
        self.seconds, self.end = seconds, None
        self.facts, self.names, self.rooms = {}, None, {}
        self.reads = _reads


_scope = ContextVar("metadata_scope", default=None)
_reads = Reads(3)
_usage_reads = Reads(1)


def bounded(seconds):
    def decorate(fn):
        @wraps(fn)
        def run(*args, **kwargs):
            token = _scope.set(_Scope(seconds))
            try:
                return fn(*args, **kwargs)
            finally:
                _scope.reset(token)
        return run
    return decorate


def observe(read, *args):
    scope = _scope.get()
    if scope is None:
        return read(*args)
    key = read, args
    if key not in scope.facts:
        now = time.monotonic()
        if scope.end is None:
            scope.end = now + scope.seconds
        try:
            if now >= scope.end:
                raise Pending
            scope.facts[key] = scope.reads.observe(key, lambda: read(*args), min(.4, scope.end - now))
        except Pending:
            scope.facts[key] = Pending
    value = scope.facts[key]
    if value is Pending:
        raise Pending
    return value


def provisional():
    scope = _scope.get()
    return scope is not None and scope.names is not None


def project(cwd):
    """Folder name of the project, seen through worktrees and generated task folders."""
    if "/scratch-workspaces/" in cwd:
        return "No project"
    home = Path.home()
    if cwd == str(home):
        return "Home folder"
    placement = observe(_placement, cwd, home)
    if placement is not None:
        return placement
    found = repository(cwd)
    if found:
        return found
    cwd = re.split(r"/\.claude/worktrees/|/task-workspaces/", cwd)[0]
    worktree = re.search(r"/([^/]+)-wt(/|$)", cwd)
    return label(cwd[:worktree.end(1)] if worktree else cwd)


def _placement(cwd, home):
    if _home_match(cwd, _identity(home)):
        return "Home folder"
    if os.path.ismount(cwd):  # a session a Claude project started at the top of a disk
        return "No project"
    return None


def _home_match(path, home_key):
    key = _identity(path) if home_key is not None else None
    return None if key is None else key == home_key


def _identity(folder):
    try:
        st = os.stat(folder)
        return st.st_dev, st.st_ino
    except (OSError, ValueError):
        return None


_labels = {}  # room name -> folder path. A name is never given to another folder while the server runs.
_known = {}  # folder path, or (device, inode), -> room name
_loaded = [False]
_lock = threading.RLock()  # guards publication and name assignments across requests and refreshes


def _latest(history):
    latest = {}
    for line in _history_lines(history, True):
        try:
            e = parse(line)
            where, name = e.get("folder"), e.get("project")
        except (ValueError, AttributeError):
            continue
        if where and name and isinstance(where, str) and isinstance(name, str):
            latest.pop(where, None)
            latest[where] = name
    return tuple(latest.items())


def _history_names(latest):
    """Load names whose folders still exist or whose disks may be disconnected."""
    found, taken = [], set()
    for where, name in latest:
        if name not in taken and (os.path.exists(where) or not os.path.exists(os.path.dirname(where))):
            taken.add(name)
            found.append((where, name, _identity(where), origin(Path(where) / ".git")))
    return found


def _load(*, local=False):
    # Disk reads run between lock holds. Cold callers may read twice so a slow load cannot hold up its peers.
    scope = _scope.get()
    latest = ()
    try:
        try:
            latest = observe(_latest, HISTORY)
        except OSError:
            with _lock:
                if _loaded[0]:
                    return
                if scope is None:
                    return {}, {}
                # Defer names for this bounded scope so it cannot save a guessed seat.
                scope.names = Pending
                return scope.names
        found = observe(_history_names, latest)
    except Pending:
        if local:
            raise
        scope.names = ({name: None for _, name in latest}, {})
        return scope.names
    with _lock:
        if _loaded[0]:  # another lookup loaded first, and rooms may already be named from it
            return
        labels, known = ({}, {}) if local else (_labels, _known)
        for where, name, key, remote in found:
            name = Registered(name)
            labels[name], known[where] = where, name
            if key:
                known[key] = name
            if remote:  # a clone looked up first after a restart still shares this room
                known.setdefault(("remote", remote), name)
        if local:
            return labels, known
        _loaded[0] = True


@contextmanager
def usage_labels():
    scope = _scope.get()
    now = time.monotonic()
    if scope.end is None:
        scope.end = now + scope.seconds
    names, reads, end = scope.names, scope.reads, scope.end
    scope.reads, scope.end = _usage_reads, min(end, now + .1)
    try:
        if now >= scope.end or names is Pending:
            raise Pending
        with _lock:
            load = names is None and not _loaded[0]
        base = _load(local=True) if load else names
        if base is Pending:
            raise Pending
        with _lock:
            scope.names = tuple(collections.ChainMap({}, mapping) for mapping in (base or (_labels, _known)))
        yield scope.end
    finally:
        scope.names, scope.reads, scope.end = names, reads, end


def label(folder, remote=None):
    """A project folder's name, with as many parents as it takes to differ from the name of another project. A folder is told apart
    by device and inode, so a link, a worktree or different capitals make no second room, and clones of one repository (`remote`, its
    normalized origin) share one. A missing folder keeps the name stored for its path; one never seen gets the first free name, which is not kept."""
    path = str(Path(folder))
    scope = _scope.get()
    names = scope.names if scope is not None else None
    if names is None and not _loaded[0]:
        names = _load()
    if names is Pending:
        raise Pending
    labels, known = names if names is not None else (_labels, _known)
    with _lock:
        name = known.get(path)
        if name:
            if remote:
                known.setdefault(("remote", remote), name)
            return name
    key = observe(_identity, path)  # the disk is read between holds of the lock, so a slow disk holds up only this lookup
    with _lock:
        seen = known.get(key) if key else None
        old = labels.get(seen)
    alive = old is not None and observe(_identity, old) == key  # an inode can be given to a new folder after the old one is deleted
    with _lock:
        name = known.get(path)
        if name:  # another lookup named this path since the first hold
            return name
        name = known.get(key) if key else None
        if name and (alive or name != seen):  # a name given since the look above came from another lookup of this folder
            known[path] = name
            return name
        name = known.get(("remote", remote)) if remote else None
        if name:  # another clone, such as a temporary one, of a repository that already has a room
            known[path] = name
            return name
        parts = Path(path).parts[1:] or (Path(path).name,)
        name = next((n for n in map("/".join, (parts[-d:] for d in range(1, len(parts) + 1))) if n not in labels), "/".join(parts))
        if key:
            if names is None:
                name = Registered(name)
            labels[name], known[path], known[key] = path, name, name
            if remote:
                known[("remote", remote)] = name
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
    found = observe(_repository, folder)
    return label(*found) if found else None


def _repository(folder):
    try:
        folder, home = Path(folder), Path.home()
        if folder == home:
            return None
        home_key = _identity(home)
        if home_key is None:
            return None
        for d in (folder, *folder.parents):
            if d == home:  # people keep their settings in a repository there
                return None
            match = _home_match(d, home_key)
            if match is None:
                # A missing leaf can still vote for an existing parent.
                try:
                    os.stat(d)
                except (FileNotFoundError, NotADirectoryError):
                    continue
                return None
            if match:
                return None
            git = d / ".git"
            if git.is_dir() or git.is_file():
                tree = git.is_file() and re.search(r"^gitdir: (.*?)(?:/\.git|\.git)/worktrees/", git.read_text(), re.M)
                name = Path(tree[1]).name if tree else d.name
                main = Path(tree[1]) if tree else d
                if not name or name.startswith(".") or main == home:
                    return None
                if tree:
                    match = _home_match(main, home_key)
                    if match is None:
                        try:
                            os.stat(main)
                        except FileNotFoundError:
                            return main, None
                        return None
                    if match:
                        return None
                return main, origin(main / ".git")
    except (OSError, ValueError):
        pass
    return None


_rooms = {}  # session id -> [room, last seen]: the room an agent had stays while no project has most of its calls


def room(sid, cwd, projects, lead=None, *, lead_room=None):
    """The project most of the newest calls touched, calls being lists of the projects each named; else the room it had,
    else where it started. Of several with the top count, the one it is in, else the first by name. It takes MOVE calls to move, but
    a thread with a coordinator that started outside any project moves at the first: many run for a minute or two."""
    count = collections.Counter(p for names in projects for p in names)
    best = max(count.values(), default=0)
    tied = sorted(p for p, n in count.items() if n == best)
    previous = _rooms.get(sid) or (provisional() and _scope.get().rooms.get(sid))
    here = previous[0] if previous else project(cwd)
    if best * 2 > len(projects) and (best >= MOVE or lead and project(cwd) in UNPLACED):
        here = here if here in tied else tied[0]
        if not isinstance(here, Registered):
            # Equal text shares a vote, but the winning call can supply registration.
            here = next((p for names in projects for p in names if p == here and isinstance(p, Registered)), here)
    if here in UNPLACED and lead_room:
        if lead_room is Pending:
            raise Pending
        here = lead_room
    if provisional():
        if sid in _rooms:
            return _rooms[sid][0]
        rooms = _scope.get().rooms
    else:
        rooms = _rooms
    rooms[sid] = [here, time.time()]
    return here
