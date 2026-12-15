"""Shared by every reader: parsing, a record's parts, numbers, plurals and the end of the history file."""
import json, os, sys, threading, time
from pathlib import Path


DATA = Path(os.environ.get("PIXEL_AGENT_PALS_HOME") or Path.home() / ".local/share/pixel-agent-pals")  # key, history and settings
KEY_NAME = "key"
SYNTHETIC = "<synthetic>"


def key_temp(path: Path) -> Path:
    return path.with_suffix(".new")


def cache_hit(entry, size):
    return bool(entry) and (entry[2] or entry[0] == size)


class Pending(Exception):
    """The observation could not finish within its budget."""


class Reads:
    """Independent daemon reads with no backlog or shared results."""
    def __init__(self, limit):
        self.limit, self.live, self.lock = limit, set(), threading.Lock()

    def observe(self, key, read, seconds):
        cutoff = time.monotonic() + seconds
        ready, result = threading.Event(), []

        def observe():
            try:
                result.append((read(), None))
            except BaseException as error:
                result.append((None, error))
            finally:
                with self.lock:
                    self.live.remove(key)
                    result.append(time.monotonic())
                    ready.set()

        with self.lock:
            if key in self.live or len(self.live) >= self.limit:
                raise Pending
            self.live.add(key)
            try:
                threading.Thread(target=observe, daemon=True).start()
            except BaseException:
                self.live.remove(key)
                raise
        if not ready.wait(max(0, cutoff - time.monotonic())) or result[1] > cutoff:
            raise Pending
        value, error = result[0]
        if error is not None:
            raise error
        return value


def codex_folder():
    try:
        return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser().absolute()
    except (RuntimeError, OSError):
        return None


def codex_installed(folder=...):
    if folder is ...:
        folder = codex_folder()
    return folder is not None and os.path.isdir(folder)  # not Path.is_dir: on Python 3.9 it raises PermissionError under a folder the user cannot enter


def parse(text):
    """The value in a file or a line of a log. Text nested too deeply to read counts as damaged, like any other: a ValueError."""
    try:
        return json.loads(text)
    except RecursionError:
        raise ValueError("nested too deeply") from None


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


def modified(path):
    try:
        return path.stat().st_mtime
    except OSError:
        return 0


def plural(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


HISTORY_BYTES = 1_000_000  # shortcut: about 6,000 stretches, far more than a day; read by date if that is ever too few


def _number(x):  # a float can hold it: NaN, infinities and ints too large for a float are not numbers here
    return isinstance(x, (int, float)) and not isinstance(x, bool) and abs(x) <= sys.float_info.max


def _history_lines(history, raise_errors=False):
    try:
        try:
            stream = history.open("rb")
        except FileNotFoundError:
            return []
        with stream as f:
            size = f.seek(0, 2)
            start = max(0, size - HISTORY_BYTES - 1)
            f.seek(start)  # one byte more: a cut on a line start then begins with an empty piece, not a whole line
            text = f.read().decode(errors="replace").replace("\r\n", "\n")
    except OSError:
        if raise_errors:
            raise
        return []
    lines = text.removesuffix("\n").split("\n") if text else []
    return lines[1:] if start else lines  # the first piece of a cut read is an empty one or a broken line
