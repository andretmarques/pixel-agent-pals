"""Checks for the names of agents and rooms. Run with the others: python3 tests/test_agents.py"""
import json, tempfile, time
from pathlib import Path

import agents
from test_agents import text, use_root, transcript, user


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
