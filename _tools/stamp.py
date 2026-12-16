"""What docs/pictures.json records: one hash over the files that shape the pictures, and one per picture.
No Playwright here, so tests/test_readme.py can import it."""
import hashlib, json
from pathlib import Path
from agents import HOME_SECONDS  # decides who went home in the pictures

SOURCES = ("web/*", "agents.py", "codex.py", "codex_discovery.py", "codex_index.py", "common.py",
           "demo.py", "helpers.py", "history.py", "leads.py", "places.py", "qr.py", "server.py", "_tools/pictures.*")
KINDS = (".css", ".js", ".html", ".py", ".json", ".png", ".gif", ".svg", ".woff2")  # any other file is a leftover, such as .DS_Store or an editor's backup
COMMAND = "uv run --no-project --with playwright python _tools/pictures.py"


def ours(f):
    return f.is_file() and f.suffix in KINDS and not f.name.startswith(".")


def sources(root):
    return sorted(f for pattern in SOURCES for f in Path(root).glob(pattern) if ours(f))


def inputs(root):
    """One hash over the source files and the idle time; line endings make no difference."""
    text = lambda f: f.read_bytes().replace(b"\r\n", b"\n")
    lines = [f"{f.relative_to(root).as_posix()} {hashlib.sha256(text(f)).hexdigest()}" for f in sources(root)] + [f"idle {HOME_SECONDS}"]
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()


def pictures(docs):
    return {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in sorted(Path(docs).iterdir()) if ours(f) and f.suffix in (".png", ".gif")}


def write(root, made):
    """made: the folder the script drew in, so a picture added to docs/ by hand is never recorded."""
    (Path(root) / "docs/pictures.json").write_text(json.dumps({"inputs": inputs(root), "pictures": pictures(made)}, indent=1) + "\n")
