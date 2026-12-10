"""Checks for the names of agents and rooms. Run with the others: python3 tests/test_agents.py"""
import json, os, shutil, tempfile, time
from pathlib import Path
from unittest import mock

import agents
from test_agents import NOON, compact, make_repo, row, snap, text, use_root, transcript, user


def first_name(tmp, records, source="derived", sid="n1"):
    root = use_root(tmp)
    if records is not None:
        transcript(root, "-x-app", sid, records)
    (root / "sessions" / f"{sid}.json").write_text(json.dumps({"sessionId": sid, "nameSource": source}))
    agents.listing = lambda: [{"sessionId": sid, "cwd": "/x/app", "name": "app-0b", "status": "busy"}]
    return agents.snapshot()["rooms"][0]["agents"][0]["name"]


def test_a_made_up_name_becomes_the_first_request():
    relay = "<relay from=\"coordinator\" session=\"session_x\">\n  The note below was written by the coordinator.\n  <note>\n      Fix the login page. Then rest.\n  </note>\n</relay>"
    long = "Please tidy every single one of the long and winding configuration files in the repository, then stop."
    tool_only = {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t", "content": "ok"}]}}
    with tempfile.TemporaryDirectory() as tmp:
        assert first_name(tmp, [user("Add a dark mode. It should follow the system."), user("later")], sid="n1") == "Add a dark mode."
        assert first_name(tmp, [tool_only, {**user("hello?"), "isSidechain": True}, user(relay)], sid="n2") == "Fix the login page."
        cut = first_name(tmp, [user(long)], sid="n3")
        assert cut == "Please tidy every single one of the long and winding…" and len(cut) <= 60, cut
        for i, (want, raw) in enumerate([("/init", "<command-message>init is analyzing</command-message>\n<command-name>/init</command-name>\n<command-args></command-args>"),
                                         ("/review the login page", "<command-message>review</command-message><command-name>/review</command-name><command-args>the login page</command-args>"),
                                         ("Fix the page.", "<ide_opened_file>a file</ide_opened_file>\nFix the page. Now.")]):
            assert first_name(tmp, [user(raw)], sid=f"t{i}") == want, raw
        for i, raw in enumerate(("<bash-input>echo hunter2</bash-input>", "<local-command-caveat>Caveat: ignore.</local-command-caveat>",
                                 "<local-command-stdout>output</local-command-stdout>", "<system-reminder>\nremember\n</system-reminder>")):
            assert first_name(tmp, [user(raw), user("Real words.")], sid=f"s{i}") == "Real words.", "Claude Code's own text and shell lines are skipped"
        assert first_name(tmp, [user("<bash-input>echo hunter2</bash-input>")], sid="b1") == "Unnamed agent", "a shell line is never a name"
        assert first_name(tmp, [text("only the assistant")], sid="n4") == "Unnamed agent"
        assert first_name(tmp, None, sid="n5") == "Unnamed agent", "no transcript"
        assert first_name(tmp, [user("Keep my name")], source="user", sid="n6") == agents.detail("n6")["name"] == "app-0b"
        first_name(tmp, [user("Same in the details")], sid="n7")
        assert agents.detail("n7")["name"] == "Same in the details"
        for bomb in ("<note>" + "x" * 1_000_000, "<command-name>" + "x" * 1_000_000, "<a>x</a>" * 80_000, "<a>" * 300_000):
            t = time.time()
            assert agents._asked(bomb) == "" and time.time() - t < 0.5, (bomb[:20], time.time() - t)


HEADLINES = [
    ("1. Fix the login page", "Fix the login page"),
    ("Dr. Silva's site needs a map. Then rest.", "Dr. Silva's site needs a map."),
    ("修复登录页面的布局。然后停止", "修复登录页面的布局。"),
    ("Fix it. Now go", "Fix it. Now go"),
    ("Fix it now. Go on", "Fix it now."),
    ("Wait... what", "Wait... what"),
    ("v1.2 is out, 3.5 times faster", "v1.2 is out, 3.5 times faster"),
    ("> **Fix** the thing\nlater", "Fix the thing"),
    ("## Heading\nBody", "Heading"),
    ("- [Image #1] [Pasted text #2 +20 lines]\n\n* The real ask", "The real ask"),
    ("---\n***\n2.", ""),
    ("[Image #1]", ""),
    ("Work in /x/projects/beta. Read the docs.", "Work in beta."),
    ("Copy ~/x/a.py to /y/b/", "Copy a.py to b"),
    ("Open '/x/My Projects/beta' now", "Open 'beta' now"),
    ('Open "~/My Projects/beta/" now', 'Open "beta" now'),
    ("/init", "/init"),
    ("'/init'", "'/init'"),
    ('"/review the page"', '"/review the page"'),
    ("Say and/or 24/7 on https://a.example/b/c", "Say and/or 24/7 on https://a.example/b/c"),
    ("See https://a.example/b?next=/c/d and /x/y/z", "See https://a.example/b?next=/c/d and z"),
    ("a" * 5 + " " + "b" * 100, "a" * 5 + " " + "b" * 53 + "…"),
    ("word " * 30, ("word " * 11).rstrip() + "…"),
    ("字" * 100, "字" * 59 + "…"),
    ("A  \t B\u00a0C", "A B C"),
]


def test_a_request_becomes_a_short_headline():
    for said, want in HEADLINES:
        got = agents._headline(said)
        assert got == want and len(got) <= 60, (said, got)


def test_a_title_in_the_log_names_a_derived_agent():
    def title(kind, text, sid="n1"):
        return {"type": kind, ("aiTitle" if kind == "ai-title" else "customTitle"): text, "sessionId": sid}
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        ask = user("Please add a dark mode to the page.")
        for i, (records, want) in enumerate([
                ([ask, title("ai-title", "Dark mode")], "Dark mode"),
                ([ask, title("ai-title", "First"), title("ai-title", "Second")], "Second"),
                ([ask, title("custom-title", "Mine"), title("ai-title", "Theirs")], "Mine"),
                ([ask, title("ai-title", "Theirs"), title("custom-title", "Mine")], "Mine"),
                ([ask, title("ai-title", "  A   spaced\n title ")], "A spaced title"),
                ([ask, title("ai-title", "x " * 50)], ("x " * 29).rstrip() + "…"),
                ([ask, title("ai-title", 5), title("ai-title", "   ")], "Please add a dark mode to the page."),
                ([user(json.dumps(title("ai-title", "Fake"))), user("Real words.")], '{"type": "ai-title", "aiTitle": "Fake", "sessionId": "n1"}'),
                ([{"type": "assistant", "aiTitle": "Not a title", "message": {"content": []}}, ask], "Please add a dark mode to the page."),
                ([{**user("Meta words."), "isMeta": True}, {**user("Summary words."), "isCompactSummary": True},
                  {**user("Display words."), "isVisibleInTranscriptOnly": True}, user("Person words.")], "Person words."),
                ([{**user('<relay from="coordinator">\n<note>\nFix the login page. Then rest.\n</note>\n</relay>'), "isMeta": True}, user("Later words.")], "Fix the login page."),
                ([{**user("<relay>no note</relay> Meta words."), "isMeta": True}, user("Person words.")], "Person words.")]):
            assert first_name(tmp, records, sid=f"a{i}") == want, (i, records)
        assert first_name(tmp, [ask, title("ai-title", "Theirs")], source="user", sid="g1") == "app-0b", "a given name stays"
        log = root / "projects" / "-x-app" / "a0.jsonl"
        assert first_name(tmp, [ask], sid="late") == "Please add a dark mode to the page."
        late = root / "projects" / "-x-app" / "late.jsonl"
        with late.open("a") as f:
            f.write(json.dumps(title("ai-title", "Now titled")) + "\n")
        assert agents.snapshot()["rooms"][0]["agents"][0]["name"] == "Now titled", "a title that arrives later replaces the request"
        with late.open("a") as f:
            f.write(json.dumps(title("custom-title", "Renamed")) + "\n")
        assert agents.snapshot()["rooms"][0]["agents"][0]["name"] == "Renamed"
        beyond = [ask, {"type": "progress", "pad": "x" * 1_100_000}, title("ai-title", "Too late")]
        assert first_name(tmp, beyond, sid="far") == "Please add a dark mode to the page.", "only the first 1,000,000 bytes are read"


def test_a_log_is_read_once_unless_a_title_may_still_come():
    reads = []

    def spy(path, *a, **k):
        reads.append(path)
        return open(path, *a, **k)
    ask = compact(user("Please add a dark mode to the page.")) + "\n"
    with tempfile.TemporaryDirectory() as tmp:
        log = Path(tmp) / "a.jsonl"
        with mock.patch.object(agents, "open", spy, create=True):
            log.write_text(ask)
            assert [agents.made_up_name(log) for _ in range(3)] == ["Please add a dark mode to the page."] * 3 and len(reads) == 1, "unchanged: one read"
            log.write_text(ask + json.dumps({"type": "ai-title", "aiTitle": "Titled"}) + "\n")
            assert agents.made_up_name(log) == "Titled" and len(reads) == 2, "a bigger file is read again"
            log.write_text(ask + json.dumps({"type": "custom-title", "customTitle": "Mine"}) + "\n")
            assert [agents.made_up_name(log) for _ in range(2)] == ["Mine", "Mine"] and len(reads) == 3
            with log.open("a") as f:
                f.write("x" * 5000)
            assert agents.made_up_name(log) == "Mine" and len(reads) == 3, "a custom title is final"
            big = Path(tmp) / "big.jsonl"
            big.write_text(ask + "x" * 1_100_000 + "\n")
            reads.clear()
            assert [agents.made_up_name(big) for _ in range(3)] == ["Please add a dark mode to the page."] * 3 and len(reads) == 1, "past 1,000,000 bytes: never again"
            with big.open("a") as f:
                f.write(json.dumps({"type": "ai-title", "aiTitle": "Late"}) + "\n")
            assert agents.made_up_name(big) == "Please add a dark mode to the page." and len(reads) == 1
            assert agents.made_up_name(Path(tmp) / "missing.jsonl") is None


def test_hostile_text_names_an_agent_quickly():
    pieces = ("/", "/a", "~/a ", "/a/ ", '"/a ', "'/", "[Image #", "[Image #1", "[Pasted text #1 +", ".", ". ", "!? ", "字", "x:/", "http://a/", "**", "- ", "1. ", "> ", "# ", "\n- ", "&a", "&amp;")
    with tempfile.TemporaryDirectory() as tmp:
        for i, piece in enumerate(pieces):
            bomb = piece * (900_000 // len(piece))
            wall, cpu = time.time(), time.process_time()
            name = first_name(tmp, [user(bomb)], sid=f"p{i}")
            wall, cpu = time.time() - wall, time.process_time() - cpu
            assert len(name) <= 60 and name and wall < 1 and cpu < 1, (piece, name[:20], wall, cpu)
        for i, bomb in enumerate(("<note>" + "x" * 1_000_000, "<command-name>" + "x" * 1_000_000, "<a>x</a>" * 80_000, "<a>" * 300_000)):
            t = time.time()
            assert agents._asked(bomb) == "" and time.time() - t < 0.5, (bomb[:20], time.time() - t)
        lines = "".join(json.dumps({"type": "custom-title" if i % 2 else "ai-title", "customTitle": "x", "aiTitle": "y" * 40}) + "\n" for i in range(12_000))
        (Path(tmp) / "t.jsonl").write_text(lines)
        wall = time.time()
        assert agents.made_up_name(Path(tmp) / "t.jsonl") and time.time() - wall < 1


def test_today_lists_a_renamed_agent_once_under_its_newest_name():
    agents._counted.clear()
    with tempfile.TemporaryDirectory() as tmp:
        h = Path(tmp) / "history.jsonl"
        h.write_text("".join(json.dumps({"at": NOON - 100 * i, "id": "a", "name": name, "project": "app", "family": "opus", "seconds": 60})
                             + "\n" for i, name in ((3, "App 1a"), (2, "Fix the page"), (1, "Fix the login page"))))
        today = agents.recap(h, NOON)
        assert today["projects"][0]["agents"] == [{"name": "Fix the login page", "family": "opus", "seconds": 180}], today
        live = snap(row("app", "a", "Working", since=NOON - 30))["rooms"]
        live[0]["agents"][0]["name"] = "Fix the login page for good"
        assert agents.recap(h, NOON, live)["projects"][0]["agents"] == [{"name": "Fix the login page for good", "family": "opus", "seconds": 210}]


def test_two_projects_with_one_folder_name_get_two_rooms():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        a, b, c = (make_repo(tmp / p, "web") for p in ("client-a", "client-b/shared", "client-c/shared"))
        for d in (a, b, c):
            (d / "src").mkdir()
        assert [agents.project(str(d / "src")) for d in (a, b, c)] == ["web", "shared/web", "client-c/shared/web"], "the first keeps the plain name"
        assert [agents.repository(d / "src") for d in (a, a, b)] == ["web", "web", "shared/web"], "the same folder keeps its name"
        (tmp / "link").symlink_to(a)
        other = make_repo(tmp / "elsewhere", "tree", worktree_of=b)
        assert agents.project(str(tmp / "link" / "src")) == agents.project(str(a)) == "web", "a link is the same project"
        assert agents.project(str(other)) == "shared/web", "a worktree is its main repository's project"
        swapped = Path(str(a).swapcase())
        assert not swapped.exists() or agents.project(str(swapped)) == "web", "capitals make no second room"
        shutil.rmtree(a)
        d = make_repo(tmp / "client-d", "web")
        assert agents.project(str(d)) == "web", "a name is free when its folder is gone"
        assert agents.project(str(b)) == "shared/web", "and nobody else is renamed"
        gone = tmp / "gone" / "web"
        assert agents.project(str(gone)) == "web" and agents.project(str(tmp / "other" / "web-wt" / "x")) == "web", "a folder that is not there keeps its plain name"
        orphan = make_repo(tmp / "o", "tree", worktree_of=tmp / "missing" / "web")
        assert agents.project(str(orphan)) == "web", "a worktree whose repository is gone keeps its plain name"


def test_the_time_of_two_same_named_projects_is_recorded_apart():
    agents._counted.clear()
    agents._rooms.clear()
    with tempfile.TemporaryDirectory() as tmp:
        root, tmp = use_root(tmp), Path(tmp)
        a, b = make_repo(tmp / "client-a", "web"), make_repo(tmp / "client-b", "web")
        start = time.time() - 100
        agents.listing = lambda: [{"sessionId": s, "cwd": str(d), "name": s, "status": "busy"} for s, d in (("s1", a), ("s2", b))]
        for s in ("s1", "s2"):
            (root / "sessions" / f"{s}.json").write_text(json.dumps({"sessionId": s, "statusUpdatedAt": start * 1000}))
        first = agents.snapshot()
        later = {**first, "now": first["now"] + 10, "rooms": [{**r, "agents": [{**x, "state": "Idle"} for x in r["agents"]]} for r in first["rooms"]]}
        agents.record(agents.HISTORY, first, later, later["now"])
        today = agents.recap(agents.HISTORY, later["now"])
        assert sorted(p["project"] for p in today["projects"]) == ["client-b/web", "web"], today
