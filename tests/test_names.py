"""Checks for the names of agents and rooms. Run with the others: python3 tests/test_agents.py"""
import html, json, os, random, re, shutil, sys, tempfile, threading, time
from pathlib import Path
from unittest import mock

import agents, leads, places
from test_agents import NOON, call, compact, make_repo, row, snap, text, use_root, transcript, user, within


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
        assert cut == "Tidy every single one…" and len(cut) <= 24, cut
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
        for bomb in ("<note>" + "x" * 1_000_000, "<command-name>" + "x" * 1_000_000, "<a>x</a>" * 200_000, "<a>" * 300_000):
            with within(0.5):
                assert agents._asked(bomb) == "", bomb[:20]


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
    ("Say and/or 24/7 on https://a.example/b/c", "Say and/or 24/7 on a.example"),
    ("See https://a.example/b?next=/c/d and /x/y/z", "See a.example and z"),
    ("Use https://user:KEY@host.example/r?token=x#top now", "Use host.example now"),
    ("Post to https://hooks.example/services/T0/B0/KEY now", "Post to hooks.example now"),
    ("Open (https://u:KEY@h.example/x?k=v) please", "Open (h.example) please"),
    ("See https://h.example/x?k=v. Then more", "See h.example."),
    ("https://www.h.example:8443/KEY", "h.example"),
    ("Try www.h.example/KEY?x=1, then rest", "Try h.example, then rest"),
    ("请看https://h.example/KEY，然后修复登录页面", "请看h.example，然后修复登录页面"),
    ("Read https://h.example/página?token=KEY now", "Read h.example now"),
    ("Use postgres://u:KEY@db.example:5432/app today", "Use db.example today"),
    ("Ask http://[::1]:8080/KEY about it", "Ask [::1] about it"),
    ("Open file:///x/y/notes.txt first", "Open notes.txt first"),
    ("Why does https:// fail here", "Why does https:// fail here"),
    ("Post to ...https://h.example/KEY now", "Post to ...h.example now"),
    ("1.https://h.example/KEY and -https://h.example/KEY", "1.h.example and -h.example"),
    ("Use 1https://h.example/KEY or +www.h.example/KEY", "Use 1h.example or +h.example"),
    ("Call //www.h.example/KEY now", "Call //h.example now"),
    ("Open Palswww.h.example/KEY, 9www.h.example/KEY or _www.h.example/KEY", "Open Palsh.example, 9h.example or _h.example"),
    ("Use https://h.example\\KEY or https://h.example:KEY", "Use h.example or h.example"),
    ("Use https://h.example;KEY or https://h.example,KEY", "Use h.example or h.example"),
    ("Use https://h.example%2fKEY or https://bücher.example/KEY", "Use h.example or bücher.example"),
    ("Open https://h.example/KEY—then rest", "Open h.example—then rest"),
    ("Edit src/www.html, www.js and sites/www.h.example/a.php", "Edit src/www.html, www.js and sites/www.h.example/a.php"),
    ("Is it https://a.example/b? Then go", "Is it a.example?"),
    ("See example.com/some/KEY and docs.h.example:8443/KEY", "See example.com and docs.h.example"),
    ("Open localhost:3000/KEY or 192.168.1.5:8787/?k=KEY", "Open localhost or 192.168.1.5"),
    ("Try example.com?k=KEY or my-site.h.example#KEY now", "Try example.com or my-site.h.example now"),
    ("See (example.com/KEY), then example.com/KEY. Then rest", "See (example.com), then example.com."),
    ("请看example.com/KEY，然后修复登录页面 bücher.de/KEY", "请看example.com，然后修复登录页面 bücher.de"),
    ("Log in at me@example.com/KEY or me:KEY@example.com/KEY now", "Log in at example.com or example.com now"),
    ("Use user:p@ss@h.example.com/KEY or u:a@b@c@example.org/KEY now", "Use h.example.com or example.org now"),
    ("Use user:p(ss@example.com/KEY or u:p,s'\"[<{@example.com/KEY", "Use example.com or example.com"),
    ("See (me@example.com/KEY) or [example.com/KEY] or 'example.com/KEY'", "See (example.com) or [example.com] or 'example.com'"),
    ("Open _example.com/KEY_ or my_site.h.example/KEY", "Open _example.com or my_site.h.example"),
    ("Open //example.com/KEY, h.example:12345/KEY or example.com./KEY", "Open //example.com, h.example or example.com"),
    ("Open a.b.c.d.e.f.g.h.i.j.k.example/KEY now", "Open a.b.c.d.e.f.g.h.i.j.k.example now"),
    ("Open LOCALHOST/?k=KEY, 10.0.0.1/?k=KEY or 10.0.0.1/KEY", "Open LOCALHOST, 10.0.0.1 or 10.0.0.1"),
    ("Open h.example:123456/KEY, localhost:123456/KEY or 1.2.3.4:123456/KEY", "Open h.example, localhost or 1.2.3.4"),
    ("Open café.h.example/KEY, 網站.公司.中国/KEY or url:example.com/KEY", "Open café.h.example, 網站.公司.中国 or url:example.com"),
    ("Open example.com/abc_ or a.co/KEY(end) or (see a.co/KEY) now", "Open example.com or a.co or (see a.co) now"),
    ("Is it and/or, 24/7, 1.2.3.4/24, 10.0.0.0/8 or v1.2/v1.3", "Is it and/or, 24/7, 1.2.3.4/24, 10.0.0.0/8 or v1.2/v1.3"),
    ("Use Node.js/React and Next.JS/Vue in a.py/b.py", "Use Node.js/React and Next.JS/Vue in a.py/b.py"),
    ("Fix main.go/util.go and lib.rs/main.rs", "Fix main.go and lib.rs"),
    ("Edit Cargo.toml/x, console.log/error and os.path.join/split", "Edit Cargo.toml, console.log and os.path.join"),
    ("Use ASP.NET/Core, next.config.js/ts and README.MD/x", "Use ASP.NET, next.config.js/ts and README.MD/x"),
    ("Open docs.rs/KEY, bun.sh/KEY, a.pt/KEY or EXAMPLE.COM/KEY", "Open docs.rs, bun.sh, a.pt or EXAMPLE.COM"),
    ("Open docs.example.sh/KEY or app.example.rs/KEY now", "Open docs.example.sh or app.example.rs now"),
    ("Log in at user:p/ss@example.com/KEY or u:p?s#s@a.co/KEY", "Log in at example.com or a.co"),
    ("Open a.co/login@corp.io/x or (u:a/b@example.com/KEY) now", "Open a.co or (example.com) now"),
    ("Open me:pw@a.co/?n=x@corp.io/y or ab/cd@example.com/KEY", "Open a.co or ab/cd@example.com"),
    ("Open .example.com/KEY, ...a.co/KEY or @example.com/KEY", "Open .example.com, ...a.co or example.com"),
    ("请看（me@example.com/KEY）然后 a.co/KEY，u@c.example/KEY", "请看（example.com）然后 a.co，c.example"),
    ("Edit main.py:42/x, example.md/KEY and [::1]:80/KEY", "Edit main.py:42/x, example.md/KEY and [::1]:80/KEY"),
    ("Read i.e./e.g. first", "Read i.e./e.g. first"),
    ("Open socket.io/KEY or a.vercel.app/KEY", "Open socket.io or a.vercel.app"),
    ("Open Shop.app/x or com.example.app/.Main now", "Open Shop.app or com.example.app now"),
    ("Ask Mr.Smith/Jones and src/.env.example/x now", "Ask Mr.Smith and src/.env.example now"),
    ("Open a.co/x（note）@c.example/KEY now", "Open a.co（note）c.example now"),
    ("Set URL=https://a.co/login@corp.io/x or 请看https://b.co/@john.doe/post now", "Set URL=a.co or 请看b.co now"),
    ("Open url:www.a.co/login@corp.io/x and log:/Users/me/x@corp.io/file now", "Open url:a.co and log:file now"),
    ('Fix foo.bar/"/Users/me/Client one/c" or x:"/Users/me@b.co/a one/c" now', 'Fix foo.bar" or x:"c" now'),
    ("Open localhost:3000/login@corp.io/x or example.com:8443/login@corp.io/x now", "Open localhost or example.com now"),
    ("Test [::1]:8080/send?to=bob@example.com now", "Test [::1]:8080/send?to=bob@example.com now"),
    ("Use [::1]/x?to=bob@example.com", "Use [::1]/x?to=bob@example.com"),
    ("Check [fe80::1]/api?user=bob@example.com now", "Check [fe80::1]/api?user=bob@example.com now"),
    ("Use [::1],bob@example.com or [::1];a@b.co", "Use [::1],bob@example.com or [::1];a@b.co"),
    ("Use [1:2:3:4:5:6:192.0.2.1]/x?to=bob@example.com now", "Use [1:2:3:4:5:6:192.0.2.1]/x?to=bob@example.com now"),
    ("Use [::1]\u2014bob@example.com or [::1]\uff0cbob@example.com", "Use [::1]\u2014bob@example.com or [::1]\uff0cbob@example.com"),
    ("Use [::1]?to=bob@example.com or [::1]#to=bob@example.com now", "Use [::1]?to=bob@example.com or [::1]#to=bob@example.com now"),
    ("Copy sites/example.com/a.php or ./example.com/a.php", "Copy sites/example.com/a.php or ./example.com/a.php"),
    ("Clone git@example.com:team/app.git from example.com", "Clone git@example.com:team/app.git from example.com"),
    ("Open https:///x/KEY now", "Open link now"),
    ("Use e.g. the login page. Then stop", "Use e.g. the login page."),
    ("Ship to the U.S. market now. Then rest", "Ship to the U.S. market now."),
    ("यह पहला वाक्य है। यह दूसरा।", "यह पहला वाक्य है।"),
    ("یہ پہلا جملہ ہے۔ یہ دوسرا۔", "یہ پہلا جملہ ہے۔"),
    ("هذا هو السؤال الأول؟ وهذا الثاني", "هذا هو السؤال الأول؟"),
    ("```python\nprint(1)\n```\nFix the page", "print(1)"),
    ("- [ ] Fix the page\n- [x] Other", "Fix the page"),
    ("See [the login page](https://a.example/p?q=1) now", "See the login page now"),
    ("Rename src/**/*.py files", "Rename src/**/*.py files"),
    ("\x00Fix\x07 the\u200b page\ufeff\u202e!", "Fix the page!"),
    ("\u200b\u2066\u202a", ""),
    ("a" * 58 + "\u200d" + "b" * 20, "a" * 58 + "…"),
    ("a" * 5 + " " + "b" * 100, "a" * 5 + " " + "b" * 53 + "…"),
    ("word " * 30, ("word " * 11).rstrip() + "…"),
    ("字" * 100, "字" * 59 + "…"),
    ("A  \t B\u00a0C", "A B C"),
]


def test_a_request_becomes_a_short_headline():
    for said, want in HEADLINES:
        got = agents._headline(said)
        assert got == want and len(got) <= 60, (said, got)


def test_bare_host_display():
    for i, (said, want) in enumerate([
        ("Open a.co./abc now", "Open a.co now"),
        ("Open example.com.:8443/abc now", "Open example.com now"),
        ("Open a.co.:8443?rose now", "Open a.co now"),
        ("Open a.co.:8443#rose now", "Open a.co now"),
        ("Open a.co./abc again today.", "Open a.co again today."),
    ], 1):
        assert agents._shorten(said) == want, (i, "_shorten")
        assert agents._title(said) == want, (i, "_title")
        assert agents._title(said, True) == want, (i, "_title derived")
        assert agents._headline(said) == want, (i, "_headline")

    for i, (said, want, headline) in enumerate([
        ("Open a.co. now", "Open a.co. now", "Open a.co."),
        ("Open a.co/abc. Then rest.", "Open a.co. Then rest.", "Open a.co."),
        ("Open a.co./abc. Then rest.", "Open a.co. Then rest.", "Open a.co."),
        ("Open a.co.?rose now", "Open a.co. now", "Open a.co."),
        ("Open a.co.#rose now", "Open a.co. now", "Open a.co."),
        ("Open u:p@a.co./abc now", "Open a.co. now", "Open a.co."),
        ("Open me@a.co./abc now", "Open a.co. now", "Open a.co."),
        ("Open https://a.co./abc now", "Open a.co. now", "Open a.co."),
        ("Open a.co./abc [::1]/x", "Open a.co. [::1]/x", "Open a.co."),
        ("Open a.co./abc notes.md/x", "Open a.co. notes.md/x", "Open a.co."),
        ("Open a.co./abc /dir/x", "Open a.co. x", "Open a.co."),
    ], 1):
        assert agents._shorten(said) == want, (i, "_shorten")
        assert agents._title(said) == want, (i, "_title")
        assert agents._headline(said) == headline, (i, "_headline")

    p = "words " * 12
    assert agents._shorten(p + "a.co./rose now") == p + "a.co now", "long _shorten"


def test_bare_host_boundaries():
    short_host = "x." + "a" * 24
    long_host = "x." + "a" * 25
    for said, want in [
        (f"Open {short_host}/page now", f"Open {short_host} now"),
        (f"Open {long_host}/page now", f"Open {long_host}/page now"),
        ("Edit dir/_example.com/path", "Edit dir/_example.com/path"),
    ]:
        for reader in (agents._title, agents._headline):
            got = reader(said)
            assert got == want, (reader.__name__, got)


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
                ([ask, title("ai-title", "x " * 50)], ("x " * 12).rstrip() + "…"),
                ([ask, title("ai-title", "Open /x/projects/beta now")], "Open beta now"),
                ([ask, title("ai-title", "See https://user:KEY@host.example/r?token=x")], "See host.example"),
                ([ask, title("ai-title", "\u200b\u202e\x07"), title("ai-title", "   ")], "Add a dark mode…"),
                ([ask, title("ai-title", 5), title("ai-title", "   ")], "Add a dark mode…"),
                ([user(json.dumps(title("ai-title", "Fake"))), user("Real words.")], '{"type": "ai-title"…'),
                ([{"type": "assistant", "aiTitle": "Not a title", "message": {"content": []}}, ask], "Add a dark mode…"),
                ([{**user("Meta words."), "isMeta": True}, {**user("Summary words."), "isCompactSummary": True},
                  {**user("Display words."), "isVisibleInTranscriptOnly": True}, user("Person words.")], "Person words."),
                ([{**user('<relay from="coordinator">\n<note>\nFix the login page. Then rest.\n</note>\n</relay>'), "isMeta": True}, user("Later words.")], "Fix the login page."),
                ([{**user("<relay>no note</relay> Meta words."), "isMeta": True}, user("Person words.")], "Person words.")]):
            assert first_name(tmp, records, sid=f"a{i}") == want, (i, records)
        assert first_name(tmp, [ask, title("ai-title", "Theirs")], source="user", sid="g1") == "app-0b", "a given name stays"
        log = root / "projects" / "-x-app" / "a0.jsonl"
        assert first_name(tmp, [ask], sid="late") == "Add a dark mode…"
        late = root / "projects" / "-x-app" / "late.jsonl"
        with late.open("a") as f:
            f.write(json.dumps(title("ai-title", "Now titled")) + "\n")
        assert agents.snapshot()["rooms"][0]["agents"][0]["name"] == "Now titled", "a title that arrives later replaces the request"
        with late.open("a") as f:
            f.write(json.dumps(title("custom-title", "Renamed")) + "\n")
        assert agents.snapshot()["rooms"][0]["agents"][0]["name"] == "Renamed"
        with late.open("a") as f:
            f.write(json.dumps(title("custom-title", "Renamed again")) + "\n" + json.dumps(title("ai-title", "Ignored")) + "\n")
        assert agents.snapshot()["rooms"][0]["agents"][0]["name"] == "Renamed again", "every later title counts"
        beyond = [ask, {"type": "progress", "pad": "x" * 1_100_000}, title("ai-title", "Too late")]
        assert first_name(tmp, beyond, sid="far") == "Too late", "a title past 1,000,000 bytes counts"
        with (root / "projects" / "-x-app" / "far.jsonl").open("a") as f:
            f.write(json.dumps(title("custom-title", "Newest")) + "\n")
        assert agents.detail("far")["name"] == "Newest", "the details panel shows the newest title too"


def late(log, *records):
    with log.open("a") as f:
        for record in records:
            f.write(json.dumps(record) + "\n")


def test_a_log_is_read_once_unless_a_title_may_still_come():
    opened, grown = [], []
    real_pieces = agents._pieces

    def spy(path, *a, **k):  # which function opened the log: a name lookup must not
        opened.append((Path(path), sys._getframe(1).f_code.co_name))
        return open(path, *a, **k)

    def counted(path, state, *a):  # the bytes that the title read takes from the log
        for piece in real_pieces(path, state, *a):
            grown.append(piece)
            yield piece
    ask = user("Please add a dark mode to the page.")
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        transcript(root, "-x-app", "grow", [ask])
        (root / "sessions" / "grow.json").write_text(json.dumps({"sessionId": "grow", "nameSource": "derived"}))
        agents.listing = lambda: [{"sessionId": "grow", "cwd": "/x/app", "name": "app-0b", "status": "busy"}]
        log = root / "projects" / "-x-app" / "grow.jsonl"

        def name():
            return agents.snapshot()["rooms"][0]["agents"][0]["name"]
        with mock.patch.object(agents, "open", spy, create=True), mock.patch.object(leads, "open", spy, create=True), mock.patch.object(agents, "_pieces", counted):
            assert name() == "Add a dark mode…"
            opened.clear(), grown.clear()
            assert name() == "Add a dark mode…"
            assert log not in [p for p, _ in opened] and grown == [], "unchanged: the name is not looked for again"
            late(log, {"type": "ai-title", "aiTitle": "Titled"})
            opened.clear()
            assert name() == "Titled"
            assert b"".join(grown) == (json.dumps({"type": "ai-title", "aiTitle": "Titled"}) + "\n").encode(), "grown: only the new line is read"
            looked = [who for p, who in opened if p == log and who == "first_request"]
            assert looked == [], "grown: the title comes from the new line, not from the log's start"
            opened.clear(), grown.clear()
            assert name() == "Titled" and log not in [p for p, _ in opened] and grown == []


def test_a_late_title_keeps_the_rules_of_an_early_one():
    def title(kind, value):
        return {"type": kind, ("aiTitle" if kind == "ai-title" else "customTitle"): value}
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        first_name(tmp, [user("Please add a dark mode to the page.")], sid="late")
        log = root / "projects" / "-x-app" / "late.jsonl"
        steps = [
            (title("ai-title", "Dark mode"), "Dark mode"),  # a later title replaces the request
            (title("ai-title", "Fix login token expiry bug"), "Fix login token expiry…"),
            (title("ai-title", "-" * 24 + " words"), "Fix login token expiry…"),  # nothing to read in the shown part: the earlier title stays
            (title("custom-title", "Mine"), "Mine"),
            (title("ai-title", "Theirs"), "Mine"),  # an AI title does not replace a custom one
            (title("custom-title", "​‮\x07"), "Mine"),  # nothing to read: the earlier one stays
            (title("custom-title", "-" * 70 + " words past the cut"), "Mine"),  # nothing to read in the part that is shown
            (title("custom-title", 5), "Mine"),  # not text: the earlier one stays
            (title("custom-title", "See https://user:KEY@host.example/r?token=x"), "See host.example"),
            (title("custom-title", "Open /x/projects/beta now"), "Open beta now"),
            (title("custom-title", "x " * 50), ("x " * 29).rstrip() + "…"),
            (title("custom-title", "Ctrl\x07 and ​﻿zero-width"), "Ctrl and zero-width"),
        ]
        for record, want in steps:
            late(log, record)
            got = agents.snapshot()["rooms"][0]["agents"][0]["name"]
            assert got == want and len(got) <= 60, (record, got)


def test_a_derived_name_is_condensed():
    CONDENSED = [
        ("Can you fix the login bug where the token expires too early?", "Fix the login bug…"),
        ("Please add a dark mode that follows the system setting.", "Add a dark mode…"),
        ("I want you to refactor the payment service to use the new client", "Refactor the payment…"),
        ("Hey Claude, could you please write the onboarding guide for new contributors", "Write the onboarding…"),
        ("Let's implement search filters for the product list", "Implement search…"),
        ("I'd like you to look at the flaky tests in CI, please", "Look at the flaky tests…"),
        ("can you run npm test", "Run npm test"),
        ("Can you make iOS builds faster?", "Make iOS builds faster"),
        ("Work in /x/projects/beta and read the docs there first", "Work in beta and read…"),
        ("See https://user:KEY@host.example/r?token=x and fix the login page", "See host.example…"),
        ("Internationalization of the authentication flow", "Internationaliz…"),  # a name cut to one word keeps 15 characters, so "…" fits its line
        ("Supercalifragilisticexpialidocious", "Supercalifragil…"),
        ("a" * 14 + "\u200d" + "b" * 10, "a" * 14 + "…"),
        ("修复登录页面的布局，然后检查所有的按钮和链接是否正常工作", "修复登录页面的布局，然后检查所…"),
        ("Hi-res images look blurry on the retina display", "Hi-res images look…"),
        ("Please.", "Please."),
        ("Can you, please!", "Can you, please!"),
        ("Fix the header", "Fix the header"),
        ("Fix the broken icon \U0001F469\u200d and the rest", "Fix the broken icon \U0001F469…"),  # no joiner before "…" at a space either
        ("Would you like me to refactor it?", "Refactor it"),
        ("Would you like to add a dark mode?", "Add a dark mode"),
        ("Hi there, fix the login page", "Fix the login page"),
        ("Can you check, then fix the login page", "Check, then fix…"),  # capitalised with a comma after the first word
        ("Hello there is a crash on login", "There is a crash…"),  # "there" goes only before a comma, "!" or "." and a space
        ("Hi there.py crashes", "there.py crashes"),
        ("Containerization of the services", "Containerizatio…"),
        ("Troubleshooting the flaky deploy pipeline", "Troubleshooting…"),  # 15 letters: the most a one-word name keeps whole
        ("Internationalization", "Internationalization"),  # a whole one-word name is not cut
        ("feature-branch-authentication", "feature-branch…"),
        ("-" * 24 + " words", ""),
    ]
    for said, want in CONDENSED:
        got = agents._condense(agents._headline(said))
        assert got == want and len(got) <= 24 and "KEY" not in got, (said, got)
    assert agents._title("Fix login token expiry bug", True) == "Fix login token expiry…"
    assert agents._title("Dark mode support", True) == "Dark mode support"
    assert agents._title("Internationalization", True) == "Internationalization"
    assert agents._title("-" * 30 + " fix it", True) is None


def test_a_custom_title_is_not_condensed():
    given = "Please keep this custom title exactly as it was typed, 60 ch"
    assert len(given) == 60
    with tempfile.TemporaryDirectory() as tmp:
        assert first_name(tmp, [user("Please add a dark mode to the page."), {"type": "custom-title", "customTitle": given}], sid="c60") == given


def test_requests_that_start_alike_keep_their_difference():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        asks = {"s1": "Can you please fix the login page so tokens refresh", "s2": "Can you please fix the signup form so tokens refresh"}
        for sid, ask in asks.items():
            transcript(root, "-x-app", sid, [user(ask)])
            (root / "sessions" / f"{sid}.json").write_text(json.dumps({"sessionId": sid, "nameSource": "derived"}))
        agents.listing = lambda: [{"sessionId": sid, "cwd": "/x/app", "name": f"app-{sid}", "status": "busy"} for sid in asks]
        assert sorted(a["name"] for a in agents.snapshot()["rooms"][0]["agents"]) == ["Fix the login page…", "Fix the signup form…"]


def test_a_quoted_or_sidechain_title_is_no_title():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        first_name(tmp, [user("Please add a dark mode to the page.")], sid="quoted")
        log = root / "projects" / "-x-app" / "quoted.jsonl"
        late(log, {"type": "ai-title", "aiTitle": "Sidechain", "isSidechain": True},
             user(json.dumps({"type": "ai-title", "aiTitle": "Quoted by a person"})),
             text(json.dumps({"type": "custom-title", "customTitle": "Quoted by the agent"})))
        assert agents.snapshot()["rooms"][0]["agents"][0]["name"] == "Add a dark mode…"


def test_a_title_goes_when_the_log_is_rewritten_shorter():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        assert first_name(tmp, [user("Please add a dark mode to the page."), {"type": "ai-title", "aiTitle": "Old title"}], sid="shrink") == "Old title"
        log = root / "projects" / "-x-app" / "shrink.jsonl"
        log.write_text(compact(user("Other words.")) + "\n")
        assert agents.snapshot()["rooms"][0]["agents"][0]["name"] == "Other words.", "the old title and the old request are gone"
        log.write_text(compact(user("New.")) + "\n")
        assert agents.snapshot()["rooms"][0]["agents"][0]["name"] == "New.", "a request that was found goes too"
        # The request remembered here is from before the title, and shorter than the rewritten log.
        log.write_text(compact(user("Please write the long guide.")) + "\n" + compact({"type": "ai-title", "aiTitle": "Guide"}) + "\n")
        assert agents.snapshot()["rooms"][0]["agents"][0]["name"] == "Guide"
        log.write_text(compact(user("Newest one.")) + "\n")
        assert agents.snapshot()["rooms"][0]["agents"][0]["name"] == "Newest one.", "also when it is longer than the log the old request came from"


def test_a_request_read_before_a_rewrite_is_not_kept_after_it():
    real, other = agents._first_request, []
    with tempfile.TemporaryDirectory() as tmp:
        log = Path(tmp) / "race.jsonl"
        log.write_text(compact(user("The old request, read just in time.")) + "\n")
        agents.follow(log)

        def slow(lines):  # another thread notices a rewrite while the old text is being looked at
            if not other:
                log.write_text(compact(user("Rewritten.")) + "\n")
                other.append(threading.Thread(target=agents.follow, args=(log,)))
                other[0].start()
                other[0].join(0.5)  # without the lock it is done by now
            return real(lines)
        with mock.patch.object(agents, "_first_request", slow):
            agents.first_request(log)
            other[0].join(30)
            assert not other[0].is_alive()
            assert agents.first_request(log) == "Rewritten."


def test_an_idle_session_keeps_its_title_and_is_not_read_again():
    opened = []
    real_open = open

    def spy(path, *a, **k):
        opened.append(Path(path))
        return real_open(path, *a, **k)
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        assert first_name(tmp, [user("Please add a dark mode to the page."), {"type": "ai-title", "aiTitle": "Kept title"}], sid="idle") == "Kept title"
        log = root / "projects" / "-x-app" / "idle.jsonl"
        old = time.time() - agents.KEEP_SECONDS - 60
        os.utime(log, (old, old))
        assert agents.snapshot()["rooms"][0]["agents"][0]["name"] == "Kept title"
        assert log not in agents._followed, "the follow state of a day-old log is dropped"
        with mock.patch.object(agents, "open", spy, create=True), mock.patch.object(leads, "open", spy, create=True):
            assert agents.snapshot()["rooms"][0]["agents"][0]["name"] == "Kept title"
        assert log not in opened, "the title is kept, so the log is not read again"


def test_hostile_text_names_an_agent_quickly():
    pieces = ("/", "/a", "~/a ", "/a/ ", '"/a ', "'/", "[Image #", "[Image #1", "[Pasted text #1 +", ".", ". ", "!? ", "字", "x:/", "http://a/", "**", "- ", "1. ", "> ", "# ", "\n- ", "&a", "&amp;", "[", "[a](", "```\n", "\u200d", "https://a@", "https://a?", "e.g. ", "**/", "a.", "a.bc/", "a.bc:1", "1.1.1.1:1", "a-", "a.b-c", "localhost:", "a.é")
    with tempfile.TemporaryDirectory() as tmp:
        for i, piece in enumerate(pieces):
            bomb = piece * (900_000 // len(piece))
            with within(1):
                name = first_name(tmp, [user(bomb)], sid=f"p{i}")
            assert len(name) <= 60 and name, (piece, name[:20])
        for i, bomb in enumerate(("<note>" + "x" * 1_000_000, "<command-name>" + "x" * 1_000_000, "<a>x</a>" * 200_000, "<a>" * 300_000)):
            with within(0.5):
                assert agents._asked(bomb) == "", bomb[:20]
        lines = "".join(json.dumps({"type": "custom-title" if i % 2 else "ai-title", "customTitle": "x", "aiTitle": "y" * 40}) + "\n" for i in range(12_000))
        (Path(tmp) / "t.jsonl").write_text(lines)
        with mock.patch.object(agents.json, "loads", wraps=json.loads) as parsed:
            assert agents.follow(Path(tmp) / "t.jsonl")[2] == "x", "the newest custom title"
            assert parsed.call_count == 12_000, parsed.call_count  # each title line is parsed once, at the first read
            assert agents.follow(Path(tmp) / "t.jsonl")[2] == "x" and parsed.call_count == 12_000, "a second read parses no line"


def test_addresses_are_cleaned_in_linear_time():
    n = 100_000
    for bomb in (("a.é" * n)[:n], ("a.e\u0301" * n)[:n], "!" * 200 + "@" + "a." * (n // 2), ("!a@" * n)[:n], ("a." * n)[:n] + "/", "a.co:" + "1" * n, ("a:@" * n)[:n]):
        with within(1):
            agents._shorten(bomb)


def test_bare_addresses_show_no_word_the_first_step_hides():
    def words(said):
        return set(re.findall(r"[^\W_]+", said))
    assert agents.LOCATIONS.sub(agents._location, "See example.com/KEY") == "See example.com/KEY", "the first step leaves bare addresses alone"
    shapes = ["Set HOOK=https://a.co/x1@x2.abc/x now", "Link:https://a.co/@john.doe/x", "localhost#/Users/me/（two/Users/me/"]
    pieces = ("a.co", "b.io", "/", "@", ":", "x", '"', "https://", "www.", "80", "/u/v", " ", "localhost")
    rng = random.Random(26)
    shapes += ["".join(rng.choice(pieces) for _ in range(rng.randint(2, 10))) for _ in range(20_000)]
    with within(1):
        for said in [said for said, _ in HEADLINES] + shapes:
            assert words(agents._shorten(said)) <= words(agents.LOCATIONS.sub(agents._location, said)), said


def test_bare_addresses_past_their_bounds_stay_whole():
    clean = agents._shorten
    glued, parts = "请看" + "a" * 54 + "example.com/KEY", "a." * 29 + "example/KEY"
    user, password = "Use " + "p" * 200 + "@example.com/KEY", "Use u:" + "p" * 200 + "@example.com/KEY"
    assert clean(glued) == glued[:-4] and clean(parts) == parts[:-4] and clean(user) == clean(password) == "Use example.com"
    for longer in ("请看a" + glued[2:], "a." + parts):
        assert clean(longer) == longer, longer
    for longer in ("Use p" + user[4:], "Use u:p" + password[6:]):
        assert clean(longer) == longer[:-4], longer


def test_today_lists_a_renamed_agent_once_under_its_newest_name():
    agents._counted.clear()
    with tempfile.TemporaryDirectory() as tmp:
        h = Path(tmp) / "history.jsonl"
        h.write_text("".join(json.dumps({"at": NOON - 100 * i, "id": "a", "name": name, "project": "app", "family": "opus", "seconds": 60})
                             + "\n" for i, name in ((3, "App 1a"), (2, "Fix the page"), (1, "Fix the login page"))))
        today = agents.recap(h, NOON)
        assert today["projects"][0]["agents"] == [{"name": "Fix the login page", "family": "opus", "seconds": 180, "spans": [[int(NOON - 360), int(NOON - 100)]]}], today
        live = snap(row("app", "a", "Working", since=NOON - 30))["rooms"]
        live[0]["agents"][0]["name"] = "Fix the login page for good"
        assert agents.recap(h, NOON, live)["projects"][0]["agents"] == [{"name": "Fix the login page for good", "family": "opus", "seconds": 210, "spans": [[int(NOON - 360), int(NOON - 100)], [int(NOON - 30), int(NOON)]]}]


def forget():
    """What a restart does to the room names."""
    agents._labels.clear()
    agents._known.clear()
    agents._loaded[0] = False


def two_agents(tmp, a, b):
    """A snapshot of two agents that have worked for a while in folders `a` and `b`, and the history lines of their time."""
    root, start = use_root(tmp), time.time() - 100
    agents._counted.clear()
    agents._rooms.clear()
    agents.listing = lambda: [{"sessionId": s, "cwd": str(d), "name": s, "status": "busy"} for s, d in (("s1", a), ("s2", b))]
    for s in ("s1", "s2"):
        (root / "sessions" / f"{s}.json").write_text(json.dumps({"sessionId": s, "statusUpdatedAt": start * 1000}))
    first = agents.snapshot()
    later = {**first, "now": first["now"] + 10, "rooms": [{**r, "agents": [{**x, "state": "Idle"} for x in r["agents"]]} for r in first["rooms"]]}
    agents.record(agents.HISTORY, first, later, later["now"])
    return first, later


def test_two_projects_with_one_folder_name_get_two_rooms():
    forget()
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
        shutil.rmtree(a)
        d = make_repo(tmp / "client-d", "web")
        assert agents.project(str(d)) == "client-d/web", "a name is not given to another folder while the server runs"
        assert agents.project(str(a)) == "web" and agents.project(str(b)) == "shared/web", "a missing folder keeps its name"
        gone = tmp / "gone" / "web"
        assert agents.project(str(gone)) == "gone/web" and agents.project(str(gone)) == "gone/web" and "gone/web" not in agents._labels, "unknown and missing: the first free name, not kept"
        orphan = make_repo(tmp / "o", "tree", worktree_of=tmp / "missing" / "web")
        assert agents.project(str(orphan)) == "missing/web", "a worktree whose repository is gone is named after that path"


def test_capitals_make_no_second_room_where_the_disk_ignores_them():
    forget()
    with tempfile.TemporaryDirectory() as tmp:
        low = make_repo(Path(tmp) / "client-e", "web")
        up = Path(tmp) / "client-e" / "WEB"
        if up.exists():  # the disk does not tell them apart
            assert agents.project(str(low)) == agents.project(str(up)) == "web"
        else:
            up = make_repo(Path(tmp) / "client-e", "WEB")
            assert agents.project(str(low)) == "web" and agents.project(str(up)) == "WEB", "folders that differ only in capitals are two projects"


def test_a_wt_folder_is_named_after_its_main_folder():
    forget()
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        (tmp / "x" / "app").mkdir(parents=True)
        (tmp / "y" / "app").mkdir(parents=True)
        assert agents.project(str(tmp / "x" / "app")) == "app"
        assert agents.project(str(tmp / "y" / "app-wt" / "task")) == agents.project(str(tmp / "y" / "app")) == "y/app"


def test_a_folder_that_moves_away_keeps_its_room():
    forget()
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        a = make_repo(tmp / "a", "web")
        assert agents.project(str(a)) == "web"
        os.rename(a, tmp / "moved")
        b = make_repo(tmp / "b", "web")
        assert agents.project(str(b)) == "b/web" and agents.project(str(a)) == "web"
        assert agents.room("m1", str(a), []) == "web" and agents.room("m2", str(b), []) == "b/web"


def test_a_restart_keeps_names_and_time_apart():
    forget()
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        a, b = make_repo(tmp / "client-a", "web"), make_repo(tmp / "client-b", "web")
        first, later = two_agents(tmp, a, b)
        assert sorted(r["project"] for r in later["rooms"]) == ["client-b/web", "web"]
        assert {x["folder"] for x in (json.loads(l) for l in agents.HISTORY.read_text().splitlines())} == {str(a), str(b)}
        forget()  # the other project asks first
        assert agents.project(str(b)) == "client-b/web" and agents.project(str(a)) == "web", "names come back from the history"
        today = agents.recap(agents.HISTORY, later["now"])
        assert sorted((p["project"], p["seconds"] > 0) for p in today["projects"]) == [("client-b/web", True), ("web", True)]
        assert str(tmp) not in json.dumps({**later, "today": today}), "no folder reaches the page"
        lines = [json.loads(l) for l in agents.HISTORY.read_text().splitlines()]
        agents.HISTORY.write_text("".join(json.dumps({k: v for k, v in l.items() if k != "folder"}) + "\n" for l in lines))
        forget()
        assert agents.project(str(b)) == "web", "a history from an older version holds no folder"
        assert len(agents.recap(agents.HISTORY, later["now"])["projects"]) == 2, "and its time still counts"


def test_a_name_is_free_at_a_start_only_when_its_folder_is_gone_and_the_disk_is_there():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        root = use_root(tmp)
        (tmp / "disk" / "web").mkdir(parents=True)
        (tmp / "keep").mkdir()
        (tmp / "keep" / "lib").mkdir()
        entries = [{"at": time.time() - 5, "id": "i", "name": "n", "project": n, "folder": str(f), "family": "opus", "seconds": 3} for n, f in (("web", tmp / "disk" / "web"), ("lib", tmp / "keep" / "lib"))]
        agents.HISTORY.write_text("".join(json.dumps(e) + "\n" for e in entries))
        shutil.rmtree(tmp / "disk")  # not connected
        shutil.rmtree(tmp / "keep" / "lib")  # deleted
        forget()
        assert agents.project(str(make_repo(tmp / "other", "web"))) == "other/web", "a missing disk frees nothing"
        assert agents.project(str(make_repo(tmp / "other", "lib"))) == "lib", "a deleted folder frees its name"


def test_labels_hold_under_threads_and_many_folders():
    forget()
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        dirs = [tmp / f"d{i}" / "web" for i in range(60)]
        for d in dirs:
            d.mkdir(parents=True)
        seen, errors = [], []

        def work(order):
            try:
                seen.append({str(d): agents.label(d) for d in order for _ in range(20)})
            except Exception as e:  # noqa
                errors.append(e)
        threads = [threading.Thread(target=work, args=(dirs[i * 15:] + dirs[:i * 15],)) for i in range(4)]
        class Slow(dict):
            def __contains__(self, name):
                time.sleep(0.0002)  # lets another thread in between a check and a change
                return dict.__contains__(self, name)
        with mock.patch.object(places, "_labels", Slow()):
            [t.start() for t in threads]
            [t.join() for t in threads]
        assert not errors and all(m == seen[0] for m in seen) and len(set(seen[0].values())) == 60, errors
        forget()
        many = [tmp / "many" / f"f{i}" for i in range(6000)]
        for d in many:
            d.mkdir(parents=True)
            agents.label(d)
        with within(0.5), mock.patch.object(places, "_identity") as on_disk:
            for d in many:
                agents.label(d)
        assert not on_disk.called, "a known folder is named without a look at the disk"


def test_a_path_of_the_start_folder_is_looked_up_once_per_record():
    forget()
    with tempfile.TemporaryDirectory() as tmp:
        start = Path(tmp) / "start"
        start.mkdir()
        log = Path(tmp) / "t.jsonl"
        log.write_text(compact({**call("Bash", "1", command=" ".join(f"{start}/d{i}/f" for i in range(15))), "cwd": str(start)}) + "\n")
        calls = []
        real = agents.project
        with mock.patch.object(agents, "project", lambda c: calls.append(c) or real(c)):
            assert agents.recent_projects(log) == [["start"]]
        assert len(calls) == 1, calls


def test_a_login_before_a_site_never_shows_in_a_name():
    ats = ["@", "&#64;", "&#x40;", "&commat;", "＠", "﹫"]
    ends = ["", " now", ", now", "; now", ") now", ". now", ".. now", "... now", "/r now"]
    for at in ats:
        for end in ends:
            for lead in ("", "Fix the login page so it "):
                said = f"{lead}USRNM:SECRETPW{at}host.example{end}"
                for name in (agents._title(said, True), agents._title(said), agents._condense(agents._headline(agents._asked(said)))):
                    assert "SECRETPW" not in name and "USRNM" not in name, (said, name)
    for pw in ("PW?x", "PW#x", "a?b#c"):
        assert agents._shorten(f"Use USRNM:{pw}@host.example now") == "Use host.example now", pw
    for site in ("host.example-x", "host.ex4", "host.example_x", "localhost", "10.0.0.1"):
        assert agents._shorten(f"Use USRNM:SECRETPW@{site} now") == f"Use {site} now", site
    for site, shown in (("localhost:3000.", "localhost."), ("10.0.0.1:80.", "10.0.0.1."), ("host.example:8080.", "host.example."), ("host.example:8080...", "host.example...")):
        assert agents._shorten(f"Use USRNM:SECRETPW@{site} now") == f"Use {shown} now", site
    assert agents._shorten("See https://USRNM:SECRETPW\uff20host.example/x") == "See host.example"
    assert agents._shorten("Write to alice@example.com today") == "Write to alice@example.com today", "an email has no password and stays"
    assert agents._shorten("Use USRNM:SECRETPW@host.example now") == "Use host.example now"


LOGINS = [  # a login the names cut in more address forms: its parts, as a person might write them before a site
    "USRNM:SEC/RETPW@host.example",
    "USRNM:SECRETPW@host.example:x", "USRNM:SECRETPW@host.example:80:90", "USRNM:SECRETPW@host.example.:x", "USRNM:SECRETPW@host.example.:80",
    "USRNM:SECRETPW@host.example...x", "USRNM:SECRETPW@host.example@", "USRNM:SECRETPW@host.example@x.co",
    "USRNM\uff1aSECRETPW@host.example", "https://USRNM\uff1aSECRETPW@host.example/x",
    "USRNM:SECRETPW@[::1]", "USRNM:SECRETPW@[::1]:80", "USRNM:SECRETPW@[::1]/x",
    "Key/USRNM:SECRETPW@host.example.com", "Key/USRNM:SECRETPW@host.example.com/x", "https://USRNM:SECRETPW@/x",
    "USRNM:SEC@RETPW.example@host.example/x", "USRNM:SEC@[::1]@host.example/x", "USRNM:SEC@RETPW.x@host.example/x", "USRNM:SEC@RETPW.example@host.example",
    "USRNM/x:SECRETPW@host.example", "USRNM/x\uff1aSECRETPW@host.example",
    "[::1]?USRNM\ufe55SECRETPW@host.example", "[::1]/x?USRNM\ufe55SECRETPW@host.example", "USRNM\ufe55SECRETPW@host.example",
]
SECRETS = ("USRNM", "SEC", "RETPW")


def test_a_login_never_shows_in_more_address_forms():
    for login in LOGINS:
        for at in ("@", "\uff20", "&#64;"):
            for end in ("", " now"):
                for lead in ("", "Fix the login page soon "):
                    said = lead + login.replace("@", at) + end
                    for name in (agents._title(said, True), agents._title(said), agents._condense(agents._headline(agents._asked(said))), agents._shorten(html.unescape(said))):  # the names decode first
                        assert not any(secret in (name or "") for secret in SECRETS), (said, name)
    for said, shown in (("Use USRNM:SEC/RETPW@host.example now", "Use host.example now"), ("Use USRNM:SECRETPW@host.example:x now", "Use host.example now"),
                        ("Use USRNM:SECRETPW@[::1] now", "Use [::1] now"), ("Use USRNM:SECRETPW@[::1]/x now", "Use [::1] now"), ("Use USRNM:SECRETPW@[::1]:80 now", "Use [::1]:80 now"), ("See https://[::1] now", "See [::1] now"),
                        ("Use Key/USRNM:SECRETPW@host.example.com now", "Use host.example.com now"),
                        ("Use [ab:dead]/x@host.example now", "Use [host.example now"),
                        ("Use [ab:dead:beef]/x@host.example now", "Use [host.example now"),
                        ("Use [ab::cd]~dead@host.example now", "Use [host.example now"),
                        ("Use [a::b::c]/x@host.example now", "Use [host.example now"),
                        ("Use [ab:dead:::beef]/x@host.example now", "Use [host.example now"),
                        ("Use [ab:0123456789abcdef:dead]/x@host.example now", "Use [host.example now"),
                        ("Use USRNM\uff1aSECRETPW@host.example now", "Use host.example now")):
        assert agents._shorten(said) == shown, said
    assert agents._shorten("Open sites/www.h.example/a.php and x.co:80/y@z.io now") == "Open sites/www.h.example/a.php and x.co now"


def test_a_login_after_long_padding_never_shows_in_a_name():
    for pad in ("\n", " ", "\u200b", "\u200b\n", "[](x)", "url"):
        for lead in ("", "Fix "):
            for size in range(3940, 4000, 3):
                padding = ("https://a.b/" + "x" * 4000)[:size - 1] + "\uff0c" if pad == "url" else (pad * size)[:size]
                for colon in (":", "\uff1a"):
                    said = lead + padding + "USRNM" + colon + "SECRETPW@host.example.com now"
                    for name in (agents._title(said, True), agents._title(said), agents._condense(agents._headline(agents._asked(said)))):
                        assert not any(secret in (name or "") for secret in SECRETS), (len(said), pad, name)
    assert agents._title("https://example.com/" + "x" * 5000) is None, "no word boundary in the first 4000 characters: no name"


def test_a_cut_inside_a_link_or_login_with_a_wide_mark_shows_none_of_it():
    for mark in ("\uff01", "\uff0c"):
        said = "[](x)" * 790 + "[](SEC" + mark + "RETPW,x)" + "y" * 100
        assert "SEC" not in agents._headline(said) and "RETPW" not in agents._headline(said), mark
        for size in range(3940, 4000):
            said = "Fix " + "\n" * size + "USRNM:SEC" + mark + "RETPW@host.example" + "x" * 100  # the lead keeps the cut: _head strips leading whitespace
            for name in (agents._title(said, True), agents._title(said), agents._condense(agents._headline(agents._asked(said)))):
                assert not any(secret in (name or "") for secret in SECRETS), (size, mark, name)
    for colon in (":", "\uff1a", "\ufe55"):
        said = "/" + "x" * 3984 + "/USRNM" + colon + "SECRETPW@host.example"
        for name in (agents._title(said, True), agents._title(said), agents._condense(agents._headline(said))):
            assert not any(secret in (name or "") for secret in SECRETS), (colon, name)
    assert agents._title("请" * 5000) is not None, "a long request with no space and no address mark keeps its name"
    for lead in (" ", "\n"):
        assert agents._title(lead + "x" * 5000) and agents._headline(lead + "x" * 5000), "a leading space does not take the name away"
    for mark in ("\uff20", "\ufe6b"):
        assert agents._title("x" * 10 + mark + "x" * 5000) is None, "a spaceless cut text holding a wide at-sign gets no name"


def test_open_brackets_cost_little_time():
    start = time.process_time()
    agents._shorten("[" * 64000)
    assert time.process_time() - start < 0.5


def test_a_login_form_costs_little_time():
    for bomb in ("a:" * 2000, "u:@" + "a." * 1300, "u:p/" * 1000 + "@h.example", "USRNM\uff1a" * 600, "USRNM\ufe55" * 600, "a/b:c@" * 650, "u:" + "@a" * 1990, "https://u:" + "/@" * 1990, "[::1]:" * 650, "a\uff1a" * 2000 + "@h.example", "https://" + "a:" * 1990 + "@h.example", "a/" * 2000 + "u:p@h.example", "/a:b" * 1000 + "@h.example", "u:" + "a." * 1999 + "@h", "u:p@" * 1000, "a:b@c" * 800, "u:" + "@a." * 1300, "u:p" + "@a.b;" * 790, "a/" * 1990 + ":@h.example", "u:" + "@a.b/" * 800):
        for name in (agents._shorten, lambda said: agents._title(said, True), lambda said: agents._headline(agents._asked(said))):
            with within(0.2):
                name(bomb)


def test_a_cut_login_leaves_other_names_as_before():
    for said, shown in (("See https://[SECRETKEY now", "See link now"), ("See https://USRNM:SECRETPW@/x now", "See link now"),
                        ("See https://USRNM@ now", "See link now"),
                        ("Use USRNM:SECRETPW@host.example@x.co now", "Use x.co now"), ("Open [::1]/x now", "Open [::1]/x now"),
                        ("Use USRNM:SEC@RETPW.example@host.example/x now", "Use host.example now"), ("Use USRNM:SEC@[::1]@host.example/x now", "Use host.example now"),
                        ("Use USRNM:SEC@RETPW.x@host.example/x now", "Use host.example now"), ("Use USRNM:SEC@RETPW.example@host.example now", "Use host.example now"),
                        ("请发到邮箱：alice@example.com", "请发到邮箱：alice@example.com"), ("メール：bob@example.co.jp まで", "メール：bob@example.co.jp まで"),
                        ("请看https://example.com：联系我alice@example.com", "请看example.com：联系我alice@example.com"),
                        ("Use USRNM:SECRETPW@[::1]/x now", "Use [::1] now"), ("Use USRNM:SECRETPW@[::1]/x?token=SECRETKEY now", "Use [::1] now"),
                        ("Use USRNM:SECRETPW@[::1]/x?token=SECRETKEY&email=alice@host.example/x now", "Use [::1] now"),
                        ("Use USRNM:SECRETPW@[::1]:80/x now", "Use [::1]:80 now"), ("Use USRNM:SECRETPW@[::1]:80 now", "Use [::1]:80 now"),
                        ("Use https://[::1]/x?k=a:b@SECRETKEY now", "Use [::1] now"), ("Use https://host.example:x/?k=a@SECRETKEY now", "Use host.example now"),
                        ("Use https://:#＠USRNM now", "Use link now"), ("https://[::1]/x?to=alice@host.example now", "[::1] now"),
                        ("See https://USRNM:SECRETPW@db/x?k=a@SECRET.KEY now", "See db now"),
                        ("See https://USRNM:SECRETPW@db:5432/x?k=a@SECRET.KEY now", "See db now"),
                        ("See https://host.example:x/?k=a@..SECRETKEY now", "See host.example now"),
                        ("Use USRNM:SECRETPW@host.md/x?t=a@SECRET.KEY now", "Use host.md now"), ("Use USRNM:SECRETPW@host.md/x@SECRET.KEY now", "Use host.md now"),
                        ("Use USRNM:SECRETPW@host.exa_mple/x?t=a@SECRET.KEY now", "Use host.exa_mple now"), ("Use USRNM:SECRETPW@host.example:x/x@SECRET.KEY now", "Use host.example now"),
                        ("Use USRNM:SECRETPW@[::1]:x/x@SECRET.KEY now", "Use [::1] now"), ("Use USRNM:SEC/RETPW@host.md/x@SECRET.KEY now", "Use host.md now"),
                        ("Use USRNM:SEC@RETPW.example;x@host.example now", "Use host.example now"), ("Use USRNM:SEC@a.b:x?k=@host.example now", "Use host.example now"),
                        ("Use USRNM:SEC/RE@TPW.example@host.example now", "Use host.example now"),
                        ("Use USRNM\ufe55SECRETPW@host.example now", "Use host.example now"), ("请发到邮箱\ufe55alice@example.com", "请发到邮箱\ufe55alice@example.com"),
                        ("Write to bob\ufe55 alice@example.com today", "Write to bob\ufe55 alice@example.com today")):
        assert agents._shorten(said) == shown, said
