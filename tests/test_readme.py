"""Checks that README.md and docs/ keep up with the code. Run with the others: python3 tests/test_agents.py
Every check is a function of the texts it is given, so a test can hand it a changed copy."""
import ast, json, re, sys, tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "_tools")]
import demo, pals, stamp
from test_refresh_availability import partial_state
from agents import HOME_SECONDS, PIECE, READ, WAIT_SECONDS
from server import POLL_SECONDS

COMMANDS_ONLY_FOR_THE_LOGIN_SERVICE = {"serve"}
WORDS = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen".split())}
# Each key the page receives: README words of which one must appear, or a reason (a sentence) readers needn't know it.
COVERED = {
    "claudePending": ("claude code’s projects folder",),
    "crossHost": ("both mascots look alike",),
    "now": "the clock every time on the page is counted from",
    "id": "tells agents apart and identifies the published root in a Codex link",
    "rooms": ("each project is a room",), "project": ("each project is a room",), "agents": ("each agent",),
    "name": ("shows the agent's name", "name you gave"), "family": ("the hat tells you the model",), "model": ("name, model, effort, status",),
    "effort": ("name, model, effort, status",), "state": ("name, model, effort, status",), "activity": ("speech bubble",), "progress": ("task list",),
    "action": ("open in codex",), "title": ("full title",), "request": ("working on",),
    "since": ("time on the task gives way before the step count",), "link": ("open in claude",), "subagents": ("helpers",), "steps": ("recent steps",), "message": ("last message",),
    "lead": ("coordinator",), "team": ("its threads",),
    "done": ("finished its turn",), "context": ("context window",), "trouble": ("test or build",), "pulls": ("pull request",),
    "spans": ("timeline",), "tokens": ("reported codex tokens",), "total": ("token counts",), "plan": ("your claude plan",), "hours": ("5-hour",),
    "usage": ("recent rate-limit reports", "recent local logs"), "provider": ("each provider",), "limits": ("five-hour and weekly percentages", "plan limits"),
    "week": ("weekly",), "used": ("how much of your claude plan",), "resets": ("when each limit resets",), "seen": ("when the status line read each figure",),
    "home": ("gone home", "went home"), "today": ("worked today",), "seconds": ("how long your agents worked",), "projects": ("on which projects",),
}


# ---------- the pictures ----------

TAG_END = r"""(?=[\s/>])(?:[^<>"']|"[^"]*"|'[^']*')*>"""


def quoted_attr(tag, name):
    attributes = re.findall(r"""\s([^\s"'<>/=]+)\s*=\s*("[^"]*"|'[^']*')""", tag)
    return next((value[1:-1] for key, value in attributes if key.lower() == name), "")


def images(readme):
    """(file, alt text) of every picture the README shows, Markdown or HTML."""
    found = [(src, alt) for alt, src in re.findall(r"!\[([^\]]*)\]\(([^)\s]+)\)", readme)]
    for tag in re.findall(rf"<img{TAG_END}", readme, re.I):
        found.append((quoted_attr(tag, "src"), quoted_attr(tag, "alt")))
    return found


def check_sources(root):
    root = Path(root)
    if not stamp.sources(root):
        return [f"{root}: none of {', '.join(stamp.SOURCES)} exist, so the pictures can't be checked. Fix SOURCES in _tools/stamp.py."]
    record = root / "docs/pictures.json"
    if not record.exists():
        return [f"docs/pictures.json is missing. Run: {stamp.COMMAND}"]
    if json.loads(record.read_text())["inputs"] != stamp.inputs(root):
        return [f"The pictures are older than the files that shape them ({', '.join(stamp.SOURCES)}, the idle time in agents.py). Run: {stamp.COMMAND}, then commit docs/. If people will notice the change, describe it in README.md too."]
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
    used = {src for src, _ in shown if src}
    # shortcut: one source and one img per picture, revisit if the README adds more candidates.
    pictures = re.findall(rf"<picture{TAG_END}(.*?)</picture\s*>", readme, re.I | re.S)
    if len(pictures) != len(re.findall(rf"<picture{TAG_END}", readme, re.I)):
        problems.append("README.md: close each <picture> after its fallback <img>.")
    for picture in pictures:
        children = re.fullmatch(rf"\s*(<source{TAG_END})\s*(<img{TAG_END})\s*", picture, re.I)
        if not children:
            problems.append("README.md: put the reduced-motion <source> before the fallback <img> inside <picture>.")
            continue
        source, fallback = children.groups()
        srcset = quoted_attr(source, "srcset")
        if not re.fullmatch(r"[^,\s]+", srcset) or Path(srcset).is_absolute():
            problems.append('README.md: the picture <source> needs one local path in srcset="...".')
        else:
            used.add(srcset)
        if quoted_attr(source, "media") != "(prefers-reduced-motion: reduce)":
            problems.append('README.md: set the picture source media="(prefers-reduced-motion: reduce)".')
        src = quoted_attr(fallback, "src")
        if Path(src).is_absolute():
            problems.append('README.md: the picture fallback <img> needs a local src="...".')
    for src, alt in shown:
        if not src:
            problems.append('README.md: each standalone or fallback <img> needs a local src="...".')
        if not alt.strip():
            problems.append(f"README.md: the picture {src} has no alt text. Describe what it shows in the Markdown brackets or the img alt attribute.")
    for src in sorted(used):
        if not (Path(root) / src).is_file():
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

def check_numbers(readme, want):
    """want: name -> (pattern with one group for the README's number, what the code decides)."""
    problems = []
    for name, (pattern, value) in want.items():
        found = re.findall(pattern, readme)
        if not found:
            problems.append(f"README.md doesn't state the {name} (looked for /{pattern}/). Write it as {value}, or fix the pattern in tests/test_readme.py.")
        problems += [f"README.md says the {name} is {n}, the code says {value}. Change the README to {value}." for n in found if str(WORDS.get(n.lower(), n)) != str(value)]
    return problems


def check_refresh_reads(readme):
    text = readme.lower()
    required = {
        "refresh checkpoint": r"claude code.{0,40}each transcript.{0,40}follow\(\).{0,60}target.{0,40}checked after each complete piece",
        "usual piece overshoot": r"usual piece.{0,100}(?:overshoot|pass).{0,60}target",
        "oversized line exception": r"oversized line.{0,100}(?:chunks|pieces).{0,80}\d+ mib.{0,80}(?:cross|past|beyond)",
        "cold panel cache miss": r"cold panel cache miss.{0,100}separate read.{0,100}digest\(\).{0,60}follow\(\)",
    }
    return [f"README.md doesn't explain the {name}." for name, pattern in required.items() if not re.search(pattern, text, re.S)]


def picture_casts():
    """The extra desks _tools/pictures.py seats beside the demo cast, by name."""
    return {n.targets[0].id: ast.literal_eval(n.value) for n in ast.parse((ROOT / "_tools/pictures.py").read_text()).body
            if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") in ("CROWD", "TEAM")}


def crowd_size():
    """Rooms and agents on one screen in crowd.png: the demo plus the extra agents of _tools/pictures.py, at second 25."""
    crowd = picture_casts()["CROWD"]
    with mock.patch.object(demo, "CAST", demo.CAST + crowd), mock.patch.object(demo, "clock", lambda: demo.LOOP + 25):
        rooms = demo.snapshot()["rooms"]
    return len(rooms), sum(not a["team"] for r in rooms for a in r["agents"])  # a coordinator is not counted as an agent here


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
            "port": (r"port instead of (\d+)", port),
            "hours a background command counts": (r"stops counting after (\d+) hours", WAIT_SECONDS // 3600),
            "mebibytes of a log refresh checkpoint": (r"(\d+) MiB target, checked after each complete piece", READ >> 20),
            "mebibytes of a usual read piece": (r"usual piece is (\d+) MiB", PIECE >> 20),
            "mebibytes a usual read can reach": (r"usual piece is \d+ MiB and can overshoot the target, so a read can reach about (\d+) MiB", (READ + PIECE) >> 20),
            "minutes before a Claude reading dims": (r"reading (\d+) minutes old or more dims", int(re.search(r"OLD_SECONDS = (\d+)", (ROOT / "web/today.js").read_text())[1]) // 60),
            "seconds between refreshes": (r"refreshes every (\d+) seconds", POLL_SECONDS)}


# ---------- what the page receives ----------

def keys_of(value):
    if isinstance(value, dict):
        return set(value).union(*map(keys_of, value.values()))
    return set().union(*map(keys_of, value)) if isinstance(value, list) else set()


def state_keys():
    keys = keys_of(partial_state())
    for second in range(0, demo.LOOP, 5):
        with mock.patch.object(demo, "clock", lambda: demo.LOOP + second):
            keys |= keys_of(demo.snapshot())
            for sid in ("demo-1", "demo-5", "demo-10"):
                keys |= keys_of(demo.detail(sid))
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


README = (ROOT / "README.md").read_text()


def check_everything():
    return [*check_sources(ROOT), *check_pictures(README, ROOT), *check_sections(README), *check_commands(README, (ROOT / "pals.py").read_text()),
            *check_numbers(README, code_numbers()), *check_refresh_reads(README), *check_keys(README, state_keys(), COVERED)]


# ---------- tests of the checks ----------

def fake_root(tmp):
    """A small repo with its pictures made: stamp.write records what they were made from."""
    root = Path(tmp)
    for name in ("web/studio.css", "demo.py", "qr.py", "server.py", "_tools/pictures.py", "docs/a.png", "docs/social.png"):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(f"{name}\n".encode())
    stamp.write(root, root / "docs")
    return root


def fails(problems, *words):
    assert problems and all(w in "\n".join(problems) for w in words), problems


def test_the_readme_keeps_up_with_the_code():
    found = check_everything()
    assert not found, "\n" + "\n".join(found)
    assert "when the status line last read it" in (ROOT / "SECURITY.md").read_text()   # what the page shows of the Claude plan


def test_a_changed_source_fails_until_the_pictures_are_remade():
    with tempfile.TemporaryDirectory() as tmp:
        root = fake_root(tmp)
        assert check_sources(root) == []
        (root / "web/studio.css").write_text("--wood: #000;\n")
        fails(check_sources(root), "older than", stamp.COMMAND)
        stamp.write(root, root / "docs")
        with mock.patch.object(stamp, "HOME_SECONDS", HOME_SECONDS + 60):
            fails(check_sources(root), "older than", "idle time")
        (root / "docs/pictures.json").unlink()
        fails(check_sources(root), "pictures.json is missing", stamp.COMMAND)
        for name in ("web/studio.css", "demo.py", "qr.py", "server.py", "_tools/pictures.py"):
            (root / name).unlink()
        fails(check_sources(root), "none of")

    for name in ("agents.py", "server.py", "history.py", "places.py"):
        with tempfile.TemporaryDirectory() as tmp:
            root = fake_root(tmp)
            source = root / name
            source.write_text("# before\n")
            stamp.write(root, root / "docs")
            source.write_text("# after\n")
            fails(check_sources(root), "older than", stamp.COMMAND)
            stamp.write(root, root / "docs")
            assert check_sources(root) == []


def test_line_endings_and_leftover_files_make_no_difference():
    with tempfile.TemporaryDirectory() as tmp:
        root = fake_root(tmp)
        (root / "demo.py").write_bytes(b"demo.py\r\n")
        for name in ("web/.DS_Store", "web/._studio.css", "web/.studio.css.swp", "web/studio.css~", "web/#studio.css#", "web/4913", "web/studio.css.orig", "web/Thumbs.db", "docs/._a.png"):
            (root / name).write_text("left behind")
        assert check_sources(root) == [] and check_pictures("![A studio](docs/a.png)", root) == []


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


def test_picture_sources():
    with tempfile.TemporaryDirectory() as tmp:
        root = fake_root(tmp)
        (root / "docs/b.png").write_bytes(b"static picture")
        stamp.write(root, root / "docs")
        alt = "A made-up studio"
        page = f'''<picture>
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/b.png">
  <img src="docs/a.png" alt="{alt}">
</picture>'''
        problems = check_pictures(page, root)
        assert not problems, problems
        fails(check_pictures(page.replace("b.png", "missing.png"), root), "docs/missing.png", "not there", "b.png is not used")
        fails(check_pictures(page.replace("docs/b.png", ""), root), "b.png is not used")
        fails(check_pictures(page.replace(alt, " "), root), "no alt text")
        fails(check_pictures(page.replace(f'<img src="docs/a.png" alt="{alt}">', ""), root), "shows no pictures")

        opening, source, img, closing = page.splitlines()
        gallery = "\n\n![Another studio](docs/a.png)"
        assert check_pictures(page + gallery, root) == []
        fails(check_pictures(img.replace("<img", "<img-preview"), root), "shows no pictures")
        missing_src = '<img alt="A studio">'
        for changed in (page.replace(img, missing_src), page + missing_src):
            problems = check_pictures(changed + gallery, root)
            fails(problems, "needs a local src")
            assert "shows ," not in "\n".join(problems), problems

        mixed = page.replace("picture", "Picture").replace("<source", "<SOURCE").replace("<img", "<Img")
        mixed = mixed.replace(" media=", " MEDIA=").replace(" srcset=", " SRCSET=")
        mixed = mixed.replace(" src=", " SRC=").replace(" alt=", " ALT=")
        fails(check_pictures(page + "\n" + page.removesuffix(closing), root), "close each <picture>")
        for styled in (page.replace(closing, "</picture >"), mixed):
            fails(check_pictures(page + styled.replace("b.png", "missing.png"), root), "docs/missing.png", "not there")
            assert check_pictures(styled, root) == []

        mutations = [
            ("picture prefix", page.replace(opening, "<picture-preview>"), "b.png is not used"),
            ("source prefix", page.replace("<source", "<source-preview"), "inside <picture>"),
            ("img prefix", page.replace("<img", "<img-preview"), "inside <picture>"),
            ("source after picture", "\n".join((opening, img, closing, source)), "inside <picture>"),
            ("img after picture", "\n".join((opening, source, closing, img)), "inside <picture>"),
            ("img before source", "\n".join((opening, img, source, closing)), "inside <picture>"),
            ("wrong media", page.replace("motion: reduce", "motion: no-preference"), "prefers-reduced-motion: reduce"),
            ("alt in dotted attribute", page.replace(f' alt="{alt}"', f""" data.note=' alt="{alt}"'"""), "no alt text"),
            ("src in dotted attribute", page.replace(' src="docs/a.png"', """ data.note=' src="docs/a.png"'"""), 'fallback <img> needs a local src'),
            ("data-alt only", page.replace(" alt=", " data-alt="), "no alt text"),
            ("data-src only", page.replace(" src=", " data-src="), 'fallback <img> needs a local src'),
            ("alt in title", page.replace(f' alt="{alt}"', f""" title=' alt="{alt}"'"""), "no alt text"),
            ("src in title", page.replace(' src="docs/a.png"', """ title=' src="docs/a.png"'"""), 'fallback <img> needs a local src'),
        ]
        missed = {}
        for name, changed, expected in mutations:
            problems = check_pictures(changed + gallery, root)
            if expected not in "\n".join(problems):
                missed[name] = problems
        assert not missed, missed


def test_a_section_without_a_picture_fails():
    page = "## What it's for\n\n### One\n\n![a](docs/a.png)\n\n### Two\n\nText only.\n\n## Next\n"
    fails(check_sections(page), "'Two' has no picture")
    assert check_sections(page.replace("Text only.", "![b](docs/b.png)")) == []
    fails(check_sections("## Next\n"), "no '## What it's for'")
    fails(check_sections("## What it's for\n\nText.\n\n## Next\n"), "no ### sections")


def test_the_command_table_and_pals_py_match_both_ways():
    source = 'p.add_argument("command", choices=["start", "stop", "serve"])\np.add_argument("--port", type=int)\n'
    table = "\n".join(f"| `pixel-agent-pals{c}` | x |" for c in ("", " start --port NUMBER", " stop"))
    assert check_commands(table, source) == []
    fails(check_commands(table.replace("pals stop", "pals"), source), "no row for `pixel-agent-pals stop`")
    fails(check_commands(table + "\n| `pixel-agent-pals restart` | x |", source), "lists `restart`")
    fails(check_commands(table.replace("--port", ""), source), "no row with --port")
    fails(check_commands(table + "\n| `pixel-agent-pals start --fast` | x |", source), "lists --fast")
    fails(check_commands("| Command |\n|---|", source), "Found no commands")
    fails(check_commands(table, "x = 1"), "Found no commands")


def test_numbers_in_the_readme_are_the_codes():
    want = {"minutes": (r"idle for (\d+) minutes", 30), "rooms": (r"(\w+) projects", 6),
            "checkpoint": (r"(\d+) MiB target, checked after each complete piece", READ >> 20),
            "piece": (r"usual piece is (\d+) MiB", PIECE >> 20),
            "overshoot": code_numbers()["mebibytes a usual read can reach"]}
    read_values = f"{READ >> 20} MiB target, checked after each complete piece. The usual piece is {PIECE >> 20} MiB and can overshoot the target, so a read can reach about {(READ + PIECE) >> 20} MiB."
    assert check_numbers(f"idle for 30 minutes. Six projects. {read_values}", want) == []
    fails(check_numbers(f"idle for 20 minutes. Six projects. {read_values}", want), "minutes is 20", "30")
    fails(check_numbers("idle for 30 minutes. Seven projects.", want), "rooms is Seven")
    fails(check_numbers("idle for 30 minutes. Six projects. 999 MiB target, checked after each complete piece. The usual piece is 999 MiB.", want), "checkpoint is 999", "piece is 999")
    fails(check_numbers("Nothing about it.", want), "doesn't state the minutes", "doesn't state the rooms", "doesn't state the checkpoint", "doesn't state the piece", "doesn't state the overshoot")


def test_readme_read_limits_follow_changed_constants_in_isolation():
    with mock.patch.multiple(sys.modules[__name__], READ=80 << 20, PIECE=8 << 20):
        numbers = code_numbers()
        want = {name: numbers[name] for name in ("mebibytes of a log refresh checkpoint", "mebibytes of a usual read piece", "mebibytes a usual read can reach")}
        fixture = "For Claude Code, each transcript's follow() pass uses an 80 MiB target, checked after each complete piece. The usual piece is 8 MiB and can overshoot the target, so a read can reach about 88 MiB. An oversized line may continue in chunks up to 32 MiB and cross the checkpoint. A cold panel cache miss makes a separate read through digest() and follow()."
        assert check_numbers(fixture, want) == []
        assert check_refresh_reads(fixture) == []
        fails(check_numbers(fixture.replace("88 MiB", "89 MiB"), want), "mebibytes a usual read can reach is 89", "88")
        loose_overshoot = {"overshoot": (r"usual piece[^.]*?\ba read can reach about (\d+) MiB", 88)}
        for boundary in ("? For a", ". A", ".\n\nA"):
            missing_overshoot = fixture.replace(", so a read can reach about 88 MiB", f"{boundary} cold panel cache miss, a read can reach about 88 MiB")
            fails(check_numbers(missing_overshoot, want), "mebibytes a usual read can reach")
            if boundary.startswith("?"):
                assert check_numbers(missing_overshoot, loose_overshoot) == []
            else:
                fails(check_numbers(missing_overshoot, loose_overshoot), "doesn't state the overshoot")
        wrong_overshoot = fixture.replace("The usual piece is 8 MiB and can overshoot the target, so a read can reach about 88 MiB", "The usual piece is 8 MiB; ordinary read reaches 87 MiB. Panel reads can reach about 88 MiB")
        fails(check_numbers(wrong_overshoot, want), "doesn't state the mebibytes a usual read can reach")
        fails(check_numbers(fixture.replace("80 MiB", "81 MiB", 1), want), "checkpoint is 81")
        fails(check_numbers(fixture.replace("8 MiB", "9 MiB", 1), want), "piece is 9")
        for phrase, missing in (("An oversized line may continue in chunks up to 32 MiB and cross the checkpoint. ", "oversized line exception"),
                                ("A cold panel cache miss makes a separate read through digest() and follow().", "cold panel cache miss")):
            fails(check_refresh_reads(fixture.replace(phrase, "")), missing)


def test_refresh_read_exceptions_are_documented_separately():
    text = f"For Claude Code, each transcript's follow() pass uses a {READ >> 20} MiB target, checked after each complete piece. The usual piece can overshoot that target. An oversized line may continue in chunks up to 32 MiB and cross the checkpoint. A cold panel cache miss makes a separate read through digest() and follow()."
    assert check_refresh_reads(text) == []
    for phrase, missing in ((f"For Claude Code, each transcript's follow() pass uses a {READ >> 20} MiB target, checked after each complete piece. ", "refresh checkpoint"),
                            ("The usual piece can overshoot that target. ", "usual piece overshoot"),
                            ("An oversized line may continue in chunks up to 32 MiB and cross the checkpoint. ", "oversized line exception"),
                            ("A cold panel cache miss makes a separate read through digest() and follow().", "cold panel cache miss")):
        fails(check_refresh_reads(text.replace(phrase, "")), missing)


def test_a_new_key_of_the_page_fails_until_it_is_listed():
    keys = state_keys()
    assert check_keys(README, keys, COVERED) == []
    fails(check_keys(README, keys | {"a new key"}, COVERED), "receives 'a new key'", "COVERED")
    fails(check_keys(README, keys, {**COVERED, "an old key": "gone"}), "no longer receives")
    fails(check_keys(README, keys, {**COVERED, "message": ("an unwritten phrase",)}), "says anything about 'message'")
    fails(check_keys(README.replace("last message", "last note"), keys, COVERED), "'message'")
    for phrase, key in (("open in codex", "action"), ("open in claude", "link"), ("reported codex tokens", "tokens"),
                        ("both mascots look alike", "crossHost"),
                        ("full title", "title"), ("working on", "request")):
        fails(check_keys(README.lower().replace(phrase, ""), keys, COVERED), f"'{key}'")
    fails(check_keys(README, {"now"}, {"now": "x", "id": "y"}), "lists 'id'")


def test_narrow_desk_fit_order_is_required():
    phrase = "time on the task gives way before the step count"
    fails(check_keys(README.replace(phrase, ""), state_keys(), COVERED), "'since'")


def test_demo_current_cast():
    original = demo.CAST.copy()
    cast = original.copy()
    extras = picture_casts()
    luna = ("kite", "Weave", "codex-luna", "low", 1, 2, 7, [(0, "Working", "Tie knots")])

    def desk(state, index):
        return next(a for room in state["rooms"] for a in room["agents"] if a["id"] == f"demo-{index}")

    def worked(state, name):
        return [(p, a) for p in state["today"]["projects"] for a in p["agents"] if a["name"] == name]

    def capability(state, index, expected):
        for view in (desk(state, index), demo.detail(f"demo-{index}")):
            actual = (view["action"], view["link"], view["context"])
            assert actual == expected, (index, actual)

    def check_luna(project, seconds, total):
        state = demo.snapshot()
        capability(state, 11, ("codex", None, None))
        detail = demo.detail("demo-11")
        assert detail["steps"] == [] and detail["message"] is None
        matches = worked(state, "Weave")
        assert len(matches) == 1, matches
        (p, row), = matches
        assert p["project"] == project and row["family"] == "codex-luna"
        assert (row["seconds"], sum(b - a for a, b in row["spans"]), p["seconds"],
                state["today"]["seconds"]) == (seconds, seconds, seconds, total)

    with mock.patch.object(demo, "CAST", cast), mock.patch.object(demo, "clock", return_value=43225):
        cast.append(luna)
        for _ in range(2):
            check_luna("kite", 420, 27000)
        cast[11] = ("loom", *luna[1:6], 8, luna[7])
        check_luna("loom", 480, 27060)
        assert all(p["project"] != "kite" for p in demo.snapshot()["today"]["projects"])
        sol = cast[7]
        cast[7] = (sol[0], "Draw the trail map", *sol[2:])
        state = demo.snapshot()
        assert not worked(state, sol[1]) and worked(state, "Draw the trail map")[0][1]["seconds"] == 360
        cast[1], cast[7] = cast[7], cast[1]
        state = demo.snapshot()
        capability(state, 1, ("codex", None, None))
        capability(state, 7, ("claude", "https://claude.ai/code", 0.25))
        assert desk(state, 1)["name"] == "Draw the trail map" and desk(state, 7)["name"] == cast[7][1]
        assert worked(state, cast[7][1])[0][1]["seconds"] == 3240
        check_luna("loom", 480, 27060)
        cast[:] = original
        state = demo.snapshot()
        assert demo.detail("demo-11") is None and not worked(state, "Weave")
        assert worked(state, sol[1])[0][1]["seconds"] == 360
        assert worked(state, cast[1][1])[0][1]["seconds"] == 3240
        assert state["today"]["seconds"] == 26580
        for extra in extras.values():
            cast.extend(extra)
            state = demo.snapshot()
            assert state["today"]["seconds"] == 26580
            for index in (11, 12):
                capability(state, index, ("claude", "https://claude.ai/code", 0.25))
            assert demo.detail("demo-11")["lead"] == (extra[0][8] if len(extra[0]) == 9 else None)
            del cast[11:]


def test_codex_cast():
    alts = dict(images(README))
    for name, tier in (("mixed-room.gif", "Sol"), ("details.png", "Astra"), ("mixed.png", "Luna")):
        assert tier in alts["docs/" + name] and "Codex " + tier not in alts["docs/" + name]

    families = ["codex", "codex-astra", "codex-luna", "codex-sol", "codex-terra"]

    def robots(rows):
        return [a for a in rows if a["family"].startswith("codex")]

    assert crowd_size() == (6, 12)
    with mock.patch.object(demo, "clock", lambda: 43200 + 25):
        state = demo.snapshot()
        cast = [(r["project"], a) for r in state["rooms"] for a in robots(r["agents"])]
        assert sorted(a["family"] for _, a in cast) == families, "five Codex families at their desks"
        for _, a in cast:
            detail = demo.detail(a["id"])
            assert (detail["name"], detail["family"], detail["model"]) == (a["name"], a["family"], a["model"])
            for view in (a, detail):
                assert view["link"] is None and view["team"] is None and view["action"] == "codex"
            assert (detail["steps"], detail["context"], detail["pulls"]) == (
                (["Running checks", "Editing routes.py"] if a["id"] == "demo-6" else []), None, [])
            if a["id"] == "demo-6":
                assert detail["subagents"] == a["subagents"]
                helper, = detail["subagents"]
                assert (helper["name"], helper["model"], helper["effort"]) == ("Pip", "Codex Luna", "low")
                assert detail["message"] == "The river route avoids the steepest hill."

        assert "Running checks" in alts["docs/details.png"] and "Editing units.py" in alts["docs/details.png"]

        worked = [(p["project"], a) for p in state["today"]["projects"] for a in robots(p["agents"])]
        assert sorted((p, a["name"], a["family"]) for p, a in worked) == sorted(
            (p, a["name"], a["family"]) for p, a in cast), "one Today row per robot under its project"
        for _, a in worked:
            assert sum(end - start for start, end in a["spans"]) == a["seconds"] > 0

    names = {"demo-3": "Rename the presets", "demo-4": "Tidy the sound settings"}
    for second, rename in ((10, "Idle"), (50, None), (70, "Working")):
        with mock.patch.object(demo, "clock", lambda: 43200 + second):
            state = demo.snapshot()
            assert [(a["id"], a["name"]) for a in state["home"]] == [
                (i, names[i]) for i in (["demo-4"] if rename else ["demo-3", "demo-4"])]
            for i, name in names.items():
                assert demo.detail(i)["name"] == name
            assert [(r["project"], a["id"], a["name"], a["state"]) for r in state["rooms"]
                    for a in r["agents"] if a["id"] in names] == (
                        [("pocket-synth", "demo-3", names["demo-3"], rename)] if rename else []), second

    prose = README.split("## Who's who\n", 1)[1].split("![", 1)[0]
    alt = dict(images(README))["docs/cast.png"]
    for text in (prose, alt):
        for phrase in ("Claude Code", "Codex", "plain robot", "grey", "unknown", "violet", "headset"):
            assert phrase.lower() in text.lower(), phrase
        for model, symbol in (("Fable", "wizard hat"), ("Opus", "crown"), ("Sonnet", "beret"), ("Haiku", "sprout"),
                              ("Astra", "star"), ("Sol", "sun"), ("Terra", "mountain"), ("Luna", "crescent moon")):
            assert re.search(rf"\b{model}\b[^,.;]*\b{symbol}\b", text, re.IGNORECASE), (model, symbol)
