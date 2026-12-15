"""First-request sentence checks for Claude Code and Codex."""
import json
import time

import agents
import clean
import server as board
import turns
from test_agents import user
from test_codex import asked, write_log
from test_names import derived_names
from test_readme import keys_of
from test_refresh_availability import claude_log, keyed, studio

GREETING_WORK = (
    ("Hi there. Hello there! Can you fix the login?", "Fix the login"),
    ("Hi there. Can you? Fix login", "Fix login"),
    ("Hi there.\n........ Fix login\nReset tests", "Reset tests"),
    ("Hi there.\n........ Fix login", "Hi there."),
)


def test_greeting_sources():
    greeting = "Hi there."
    link = "[\nhello!\n](https://host.example/hidden)\nFix login"
    path = "/tmp/hello!!! Fix login"
    url = "https://hello/hidden!!! Fix login"
    short = "Go. Then reset the build."
    cases = (
        (link, "hello!"),
        (greeting + "\n" + link, "hello!"),
        ("[hello!!!](https://host.example/hidden) Fix login", "hello!!!"),
        (path, "hello!!!"),
        (greeting + " " + path, "hello!!!"),
        (url, "hello!!!"),
        (greeting + "\n" + url, "hello!!!"),
        (short, "Go. Then reset…"),
        (greeting + " " + short, "Go. Then reset…"),
        (greeting + "\n" + short, "Go. Then reset…"),
        (greeting + "\nHello there!\nFix login", "Fix login"),
        (greeting + "\nPlease\nFix login", "Fix login"),
        ("> **Hi there.**\n\n[Image #1]\n> fix login. Then rest.", "Fix login."),
        ("Hi there.\nSee https://user:FAKE@host.example/hidden?token=FAKE now", "See host.example now"),
        *GREETING_WORK,
        ("Hi there. Hello there! Fix login", "Fix login"),
        ("Hi there. ........ Fix login\nReset the build", "Reset the build"),
        ("Hi there.\nPlease\n........ Fix login\nFix search", "Fix search"),
        ("Hi there. Please! Can you? Kindly! Fix login", "Fix login"),
        ("Hi there. Please! Can you? Go. Then reset the build.", "Go. Then reset…"),
        ("Hi there. Please! [hello!!!](https://host.example/hidden) Fix login", "hello!!!"),
        ("Hi there.\n" + "=" * 60 + " Fix login\nReset tests", "Reset tests"),
        ("Hi there.\n[1.](https://example.com) Hello there! Fix login", "Fix login"),
        ("Hi there.\n[\n1.\u200b](https://example.com) Hello there! Fix login", "Fix login"),
        ("Hi there.\n[**1.**](https://example.com) Hello there! Fix login", "Fix login"),
        ("Hi there.\n[1.\nhello!\n](https://example.com) Hello there! Fix login", "hello!"),
        ("Hi there. Can you?! Fix login", "Fix login"),
        ("Hi there. Can you!? Fix login", "Fix login"),
    )
    for i, (raw, want) in enumerate(cases):
        got = derived_names(raw, f"source{i}")[::2]
        assert got == [want] * 2, (raw, got)


def test_greeting_bounds():
    greeting = "Hi there.\n"
    work = "Fix login"
    at_limit = greeting.ljust(clean.PREFIX - len(work), "\n") + work
    past_limit = greeting.ljust(clean.PREFIX + 1, "\n") + work
    lead = "Hi there. " + "Please! Can you? " * 8 + "\n........ Fix login\n"
    cases = (
        ("Hi there.", "Hi there."),
        ("Hello there!", "Hello there!"),
        ("Hi there. Hello there!", "Hi there."),
        ("Hi there is a bug", "There is a bug"),
        ("Hello there.py crashes", "there.py crashes"),
        (at_limit, "Fix login"),
        (past_limit, "Hi there."),
        ("Hi there. Please!", "Hi there."),
        ("Hi there. Can you?", "Hi there."),
        ("Hi there.\nPlease", "Hi there."),
        ("Hi there.\nHello there", "Hi there."),
        ("Hi there. ........ Fix login", "Hi there."),
        ("Hi there. Please! Can you? Kindly!", "Hi there."),
        (lead.ljust(clean.PREFIX - 5, "\n") + "Reset", "Reset"),
        (lead.ljust(clean.PREFIX - 4, "\n") + "Reset", "Hi there."),
        ("Hi there. Can you?!", "Hi there."),
    )
    for i, (raw, want) in enumerate(cases):
        got = derived_names(raw, f"bound{i}")[::2]
        assert got == [want] * 2, (i, got)
    assert clean._headline("") == ""
    assert clean._headline(past_limit + " " + "x" * 1_000_000) == "Hi there."
    assert clean._headline(greeting + "ß" + "a" * 59) == "SS" + "a" * 57 + "…"
    repeated = "Dr. " * 990 + "Jones. Then go"
    assert clean._headline(greeting + repeated) == clean._headline(repeated)


def test_desk_sentence_panels():
    greeting = "Hi there. Can you fix the login?"
    honorifics = "Ask Mr. Smith/Dr. Jones about it"
    cases = (
        ([greeting], "Fix the login", "Hi there.", None),
        ([greeting, honorifics], "Fix the login", "Hi there.", honorifics),
        ([honorifics, greeting], "Ask Mr. Smith/Dr. Jones…", honorifics, "Hi there."),
        ([honorifics, honorifics], "Ask Mr. Smith/Dr. Jones…", honorifics, None),
        (["Hi there. ........ Fix login", "Later"], "Hi there.", "Hi there.", "Later"),
    )
    cases += tuple(([raw, "Later"], desk, "Hi there.", "Later") for raw, desk in GREETING_WORK)
    with studio() as (root, home, run, get):
        for i, (requests, _, _, _) in enumerate(cases):
            sid = f"claude-{i}"
            claude_log(root, run, root, [user(raw) for raw in requests], sid=sid)
            (agents.SESSIONS / f"{sid}.json").write_text(json.dumps({"sessionId": sid, "nameSource": "derived"}))
            write_log(home, f"codex-{i}", [asked(raw, t) for t, raw in enumerate(requests, 1)])
        board.refresh()
        deadline = time.monotonic() + 5
        state = keyed(get, "state.json", deadline)
        desks = {a["id"]: a["name"] for _, a in agents.people(state)}
        assert not {"title", "request"} & keys_of(state)
        for i, (_, name, title, request) in enumerate(cases):
            for sid in (f"claude-{i}", f"codex-{i}"):
                detail = keyed(get, f"agent/{sid}.json", deadline)
                assert detail["id"] == sid, detail["id"]
                assert detail["title"] == title, (sid, detail["title"])
                assert ("request" in detail) == (request is not None), (sid, detail.get("request"))
                assert detail.get("request") == request, (sid, detail.get("request"))
                assert desks[sid] == detail["name"] == name, (sid, desks[sid], detail["name"])

    assert clean.request_text(greeting) == "Hi there."
    assert clean.request_text(honorifics) == honorifics
    assert clean.request_text("Ask Sam (Dr. Jones) about it. Then go.") == "Ask Sam (Dr. Jones) about it."
    assert clean.request_text("Hi there!!! fix login") == "Hi there!!!"
    assert clean.request_text("Hey there! Can you add tests") == "Hey there!"
    relay = dict(user(f"<relay><note>{greeting}</note></relay>"), isMeta=True)
    assert turns.claude_request(relay) == ("Fix the login", "Hi there.")
