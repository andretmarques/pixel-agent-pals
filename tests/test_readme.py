"""Checks that README.md and docs/ keep up with the code. Run with the others: python3 tests/test_agents.py
Every check is a function of the texts it is given, so a test can hand it a changed copy."""
import ast, json, re, sys, tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "_tools")]
import demo, pals, stamp
from agents import HOME_SECONDS

COMMANDS_ONLY_FOR_THE_LOGIN_SERVICE = {"serve"}
WORDS = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen".split())}
# Each key the page receives: README words of which one must appear, or a reason (a sentence) readers needn't know it.
COVERED = {
    "now": "the clock every time on the page is counted from",
    "id": "tells agents apart; never shown",
    "rooms": ("each project is a room",), "project": ("each project is a room",), "agents": ("each agent",),
    "name": ("shows the agent's name", "name you gave"), "family": ("the hat tells you the model",), "model": ("model",),
    "effort": ("effort",), "state": ("needs you", "status"), "activity": ("speech bubble",), "progress": ("task list",),
    "since": ("time on the task",), "link": ("open in claude",), "subagents": ("helpers",), "steps": ("recent steps",), "message": ("last message",),
    "home": ("gone home", "went home"), "today": ("worked today",), "seconds": ("how long your agents worked",), "projects": ("on which projects",),
}


# ---------- the pictures ----------

def images(readme):
    """(file, alt text) of every picture the README shows, Markdown or HTML."""
    found = [(src, alt) for alt, src in re.findall(r"!\[([^\]]*)\]\(([^)\s]+)\)", readme)]
    for tag in re.findall(r"<img\b[^>]*>", readme):
        attr = lambda name: (re.search(name + r'="([^"]*)"', tag) or [None, ""])[1]
        found.append((attr("src"), attr("alt")))
    return found


def check_sources(root):
    root = Path(root)
    if not stamp.sources(root):
        return [f"{root}: none of {', '.join(stamp.SOURCES)} exist, so the pictures can't be checked. Fix SOURCES in _tools/stamp.py."]
    record = root / "docs/pictures.json"
    if not record.exists():
        return [f"docs/pictures.json is missing. Run: {stamp.COMMAND}"]
    if json.loads(record.read_text())["inputs"] != stamp.inputs(root):
        return [f"The pictures are older than the files that shape them ({', '.join(stamp.SOURCES)}). Run: {stamp.COMMAND}, then commit docs/."]
    return []


def check_pictures(readme, root):
    docs, shown, problems = Path(root) / "docs", images(readme), []
    if not shown:
        return ["README.md shows no pictures. Add one with ![alt text](docs/name.png)."]
    if not (docs / "pictures.json").exists():
        return [f"docs/pictures.json is missing. Run: {stamp.COMMAND}"]
    made, have = json.loads((docs / "pictures.json").read_text())["pictures"], stamp.pictures(docs)
    for name in sorted(made.keys() | have.keys()):
        if name not in have:
            problems.append(f"docs/{name} is missing. Run: {stamp.COMMAND}")
        elif name not in made:
            problems.append(f"docs/{name} was not made by _tools/pictures.py. Add it there and run: {stamp.COMMAND}, or delete it.")
        elif made[name] != have[name]:
            problems.append(f"docs/{name} differs from the one the script made. Run: {stamp.COMMAND}, or restore it with git checkout.")
    used = {src for src, _ in shown}
    for src, alt in shown:
        if not alt.strip():
            problems.append(f"README.md: the picture {src} has no alt text. Write what it shows between the brackets.")
        if not (Path(root) / src).exists():
            problems.append(f"README.md shows {src}, which is not there. Make it in _tools/pictures.py or fix the path.")
    problems += [f"docs/{name} is not used in README.md. Show it, or delete it (only social.png may stay unused)." for name in sorted(have)
                 if name != "social.png" and f"docs/{name}" not in used]
    return problems


def check_sections(readme):
    """Every ### section under 'What it's for' has a picture."""
    part = re.search(r"^## What it's for\n(.*?)(?=^## )", readme, re.M | re.S)
    if not part:
        return ["README.md has no '## What it's for' section. Write it, or change check_sections in tests/test_readme.py."]
    sections = re.split(r"^### ", part[1], flags=re.M)[1:]
    if not sections:
        return ["README.md: 'What it's for' has no ### sections. Add one per thing the product is for."]
    return [f"README.md: the section '{s.splitlines()[0]}' has no picture. Add one to _tools/pictures.py and show it there." for s in sections if not images(s)]


# ---------- the commands ----------

def options_of(source):
    """(commands, flags) that pals.py accepts, read from its add_argument calls."""
    commands, flags = set(), set()
    for call in ast.walk(ast.parse(source)):
        if isinstance(call, ast.Call) and getattr(call.func, "attr", "") == "add_argument":
            flags |= {a.value for a in call.args if isinstance(a, ast.Constant) and a.value.startswith("--")}
            for k in call.keywords:
                if k.arg == "choices":
                    commands |= {c.value for c in k.value.elts}
    return commands, flags


def check_commands(readme, source):
    commands, flags = options_of(source)
    rows = re.findall(r"^\| `pixel-agent-pals([^`]*)` \|", readme, re.M)
    if not commands or not flags or not rows:
        return ["Found no commands in pals.py or in the README table. Keep the table rows as | `pixel-agent-pals command --flag` | what it does |."]
    shown = {row.split()[0] for row in rows if row.split() and not row.split()[0].startswith("--")}
    flagged = {w for row in rows for w in row.split() if w.startswith("--")}
    wanted = commands - COMMANDS_ONLY_FOR_THE_LOGIN_SERVICE
    return ([f"README.md: the Commands table has no row for `pixel-agent-pals {c}`, which pals.py accepts. Add one, or name it in COMMANDS_ONLY_FOR_THE_LOGIN_SERVICE." for c in sorted(wanted - shown)]
            + [f"README.md: the Commands table lists `{c}`, which pals.py doesn't accept. Remove the row." for c in sorted(shown - commands)]
            + [f"README.md: the Commands table has no row with {f}, which pals.py accepts. Add one." for f in sorted(flags - flagged)]
            + [f"README.md: the Commands table lists {f}, which pals.py doesn't accept. Remove it." for f in sorted(flagged - flags)])


# ---------- the numbers ----------

def check_numbers(readme, want, optional=()):
    """want: name -> (pattern with one group for the README's number, what the code decides)."""
    problems = []
    for name, (pattern, value) in want.items():
        found = re.findall(pattern, readme)
        if not found and name not in optional:
            problems.append(f"README.md doesn't state the {name} (looked for /{pattern}/). Write it as {value}, or fix the pattern in tests/test_readme.py.")
        problems += [f"README.md says the {name} is {n}, the code says {value}. Change the README to {value}." for n in found if str(WORDS.get(n.lower(), n)) != str(value)]
    return problems


def crowd_size():
    """Rooms and agents on one screen in crowd.png: the demo plus the extra agents of _tools/pictures.py, at second 25."""
    crowd = next(ast.literal_eval(n.value) for n in ast.parse((ROOT / "_tools/pictures.py").read_text()).body if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "CROWD")
    with mock.patch.object(demo, "CAST", demo.CAST + crowd), mock.patch.object(demo, "clock", lambda: demo.LOOP * 1000 + 25):
        rooms = demo.snapshot()["rooms"]
    return len(rooms), sum(len(r["agents"]) for r in rooms)


def code_numbers():
    pages = (ROOT / "web/studio.js").read_text()
    lamp = lambda name: (re.search(name + r" = \(\) => hour\(\) >= (\d+)", pages) or [None, "?"])[1]
    python = re.search(r"version_info < \((\d+), (\d+)\)", (ROOT / "install.sh").read_text())
    with mock.patch.object(pals, "SETTINGS", Path("/nonexistent")):
        port = pals.settings()["port"]
    rooms, agents = crowd_size()
    return {"minutes before an idle agent goes home": (r"idle for (\d+) minutes", HOME_SECONDS // 60),
            "hour the lamps come on": (r"lamps come on at (\d+):00", lamp("isEvening")),
            "hour the rooms dim further": (r"dim further at (\d+):00", lamp("isNight")),
            "rooms on one screen": (r"(\w+) projects with \w+ agents", rooms),
            "agents on one screen": (r"\w+ projects with (\w+) agents", agents),
            "oldest Python": (r"Python (\d+\.\d+) or newer", f"{python[1]}.{python[2]}" if python else "?"),
            "port": (r"\b(\d{4,5})\b", port)}


# ---------- what the page receives ----------

def keys_of(value):
    if isinstance(value, dict):
        return set(value).union(*map(keys_of, value.values()))
    return set().union(*map(keys_of, value)) if isinstance(value, list) else set()


def state_keys():
    keys = set()
    for second in range(0, demo.LOOP, 5):
        with mock.patch.object(demo, "clock", lambda: demo.LOOP * 1000 + second):
            keys |= keys_of(demo.snapshot()) | keys_of(demo.detail("demo-1"))
    return keys


def check_keys(readme, keys, covered):
    text, problems = readme.lower(), []
    for key in sorted(keys - covered.keys()):
        problems.append(f"The page receives '{key}', which tests/test_readme.py doesn't list. Add it to COVERED with README words that cover it, or a reason readers needn't know.")
    for key, how in sorted(covered.items()):
        if key not in keys:
            problems.append(f"COVERED in tests/test_readme.py lists '{key}', which the page no longer receives. Remove it.")
        elif not isinstance(how, str) and not any(w in text for w in how):
            problems.append(f"README.md no longer says anything about '{key}' (looked for: {', '.join(how)}). Write it back, or change the words in COVERED.")
    return problems


def check_everything(root=ROOT):
    readme = (root / "README.md").read_text()
    return [*check_sources(root), *check_pictures(readme, root), *check_sections(readme), *check_commands(readme, (root / "pals.py").read_text()),
            *check_numbers(readme, code_numbers(), optional=("port",)), *check_keys(readme, state_keys(), COVERED)]


# ---------- tests of the checks ----------

README = (ROOT / "README.md").read_text()
PALS = (ROOT / "pals.py").read_text()


def fake_root(tmp):
    """A small repo with its pictures made: stamp.write records what they were made from."""
    root = Path(tmp)
    for name in ("web/studio.css", "demo.py", "qr.py", "server.py", "_tools/pictures.py", "docs/a.png", "docs/social.png"):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(f"{name}\n".encode())
    stamp.write(root)
    return root


def fails(problems, *words):
    assert problems and all(w in "\n".join(problems) for w in words), problems


def test_the_readme_keeps_up_with_the_code():
    found = check_everything()
    assert not found, "\n" + "\n".join(found)


def test_a_changed_source_fails_until_the_pictures_are_remade():
    with tempfile.TemporaryDirectory() as tmp:
        root = fake_root(tmp)
        assert check_sources(root) == []
        (root / "web/studio.css").write_text("--wood: #000;\n")
        fails(check_sources(root), "older than", stamp.COMMAND)
        (root / "docs/pictures.json").unlink()
        fails(check_sources(root), "pictures.json is missing", stamp.COMMAND)
        for name in ("web/studio.css", "demo.py", "qr.py", "server.py", "_tools/pictures.py"):
            (root / name).unlink()
        fails(check_sources(root), "none of")


def test_line_endings_make_no_difference():
    with tempfile.TemporaryDirectory() as tmp:
        root = fake_root(tmp)
        (root / "demo.py").write_bytes(b"demo.py\r\n")
        assert check_sources(root) == []


def test_every_picture_is_made_by_the_script_shown_and_described():
    with tempfile.TemporaryDirectory() as tmp:
        root = fake_root(tmp)
        page = "![A made-up studio](docs/a.png)"
        assert check_pictures(page, root) == []
        fails(check_pictures("No pictures here.", root), "shows no pictures")
        fails(check_pictures("![](docs/a.png)", root), "no alt text")
        fails(check_pictures('<img src="docs/a.png" alt=" ">', root), "no alt text")
        assert check_pictures('<img src="docs/a.png" alt="A studio" width="640">', root) == []
        fails(check_pictures(page + "\n![A gap](docs/b.png)", root), "docs/b.png", "not there")
        (root / "docs/a.png").write_bytes(b"edited by hand")
        fails(check_pictures(page, root), "docs/a.png differs", stamp.COMMAND)
        (root / "docs/a.png").unlink()
        fails(check_pictures("![A made-up studio](docs/b.png)", root), "docs/a.png is missing")
        (root / "docs/a.png").write_bytes(b"docs/a.png\n")
        (root / "docs/new.png").write_bytes(b"new")
        fails(check_pictures(page, root), "new.png was not made by", "new.png is not used")
        (root / "docs/new.png").unlink()
        (root / "docs/social.png").unlink()
        fails(check_pictures(page, root), "social.png is missing")


def test_a_section_without_a_picture_fails():
    page = "## What it's for\n\n### One\n\n![a](docs/a.png)\n\n### Two\n\nText only.\n\n## Next\n"
    fails(check_sections(page), "'Two' has no picture")
    assert check_sections(page.replace("Text only.", "![b](docs/b.png)")) == []
    fails(check_sections("## Next\n"), "no '## What it's for'")
    fails(check_sections("## What it's for\n\nText.\n\n## Next\n"), "no ### sections")


def test_the_command_table_and_pals_py_match_both_ways():
    assert options_of(PALS) == ({"start", "demo", "stop", "uninstall", "serve"}, {"--local", "--wifi", "--port"})
    table = "| Command | What it does |\n|---|---|\n" + "\n".join(f"| `pixel-agent-pals{c}` | x |" for c in ("", " demo", " start --local", " start --wifi", " start --port", " stop", " uninstall"))
    assert check_commands(table, PALS) == []
    fails(check_commands(table.replace("| `pixel-agent-pals stop` | x |\n", ""), PALS), "no row for `pixel-agent-pals stop`")
    fails(check_commands(table + "\n| `pixel-agent-pals restart` | x |", PALS), "lists `restart`")
    fails(check_commands(table.replace("--port", ""), PALS), "no row with --port")
    fails(check_commands(table + "\n| `pixel-agent-pals start --fast` | x |", PALS), "lists --fast")
    fails(check_commands(table, PALS.replace('"--port"', '"--port", "--quiet"')), "no row with --quiet")
    fails(check_commands(table, PALS.replace('"stop", ', '"stop", "restart", ')), "no row for `pixel-agent-pals restart`")
    fails(check_commands("| Command |\n|---|", PALS), "Found no commands")
    fails(check_commands(table, "x = 1"), "Found no commands")


def test_numbers_in_the_readme_are_the_codes():
    want = {"minutes": (r"idle for (\d+) minutes", 30), "rooms": (r"(\w+) projects", 6), "port": (r"\b(\d{4,5})\b", 7257)}
    assert check_numbers("idle for 30 minutes. Six projects.", want, optional=("port",)) == []
    fails(check_numbers("idle for 20 minutes. Six projects.", want, optional=("port",)), "minutes is 20", "30")
    fails(check_numbers("idle for 30 minutes. Seven projects.", want, optional=("port",)), "rooms is Seven")
    fails(check_numbers("idle for 30 minutes. Six projects. Port 8000.", want), "port is 8000")
    fails(check_numbers("Nothing about it.", want, optional=("port",)), "doesn't state the minutes", "doesn't state the rooms")
    assert check_numbers("idle for 30 minutes. Six projects.", want) and not check_numbers("idle for 30 minutes. Six projects.", want, optional=("port",))
    assert code_numbers()["oldest Python"][1] == "3.9" and code_numbers()["rooms on one screen"][1] == 6 and code_numbers()["agents on one screen"][1] == 12


def test_a_new_key_of_the_page_fails_until_it_is_listed():
    keys = state_keys()
    assert {"rooms", "home", "today", "steps", "message", "subagents", "seconds"} <= keys
    assert check_keys(README, keys, COVERED) == []
    fails(check_keys(README, keys | {"mood"}, COVERED), "receives 'mood'", "COVERED")
    fails(check_keys(README, keys, {**COVERED, "ghost": "gone"}), "no longer receives")
    fails(check_keys(README, keys, {**COVERED, "message": ("an unwritten phrase",)}), "says anything about 'message'")
    fails(check_keys(README.replace("last message", "last note"), keys, COVERED), "'message'")
    fails(check_keys(README, {"now"}, {"now": "x", "id": "y"}), "lists 'id'")
