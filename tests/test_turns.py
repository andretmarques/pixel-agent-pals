"""Checks for the newest records: activity, progress, question, finished and context. Run with the others: python3 tests/test_agents.py"""
import tempfile
import shell
import turns

import agents
from test_agents import call, result, text, transcript, use_root, user


def test_progress():
    items = [{"content": f"step {i}", "status": "pending"} for i in range(5)]
    items[0]["status"] = "in_progress"
    full = call("mcp__ccd_turn__update_plan", "p1", items=items)
    assert agents.progress([full]) == (0, 5)
    assert agents.progress([full, call("mcp__ccd_turn__update_plan", "p2", advance=True),
                            call("mcp__ccd_turn__update_plan", "p3", advance=True)]) == (2, 5)
    assert agents.progress([full, call("mcp__ccd_turn__update_plan", "p2", done=[1, 3])]) == (2, 5)
    newer = [{"content": "x", "status": "completed"}, {"content": "y", "status": "pending"}]
    assert agents.progress([full, call("mcp__ccd_turn__update_plan", "p4", items=newer)]) == (1, 2)
    todos = [{"content": "a", "status": "completed"}, {"content": "b", "status": "pending"}]
    assert agents.progress([call("TodoWrite", "t1", todos=todos)]) == (1, 2)
    assert agents.progress([text("no list")]) is None


def test_question():
    asked = call("AskUserQuestion", "q1", questions=[{"question": " Close at 18:00? "}])
    assert agents.question([asked]) == "Close at 18:00?"
    assert agents.question([call("AskUserQuestion", "q1", questions=[])]) == "Waiting for your answer"
    assert agents.question([asked, result("q1")]) is None
    assert agents.question([asked, user("never mind, carry on")]) is None
    assert agents.question([text("hi")]) is None


def test_activity():
    assert agents.activity([call("Edit", "e", file_path="/x/board.py")]) == "Editing board.py"
    assert agents.activity([call("Read", "r", file_path="/x/board.py")]) == "Reading board.py"
    assert agents.activity([call("Bash", "b", command="ls", description="List the files")]) == "List the files"
    assert agents.activity([call("Bash", "b", command="ls")]) == "Using Bash"
    assert agents.activity([call("mcp__a__b_c", "m")]) == "Using b c"
    assert agents.activity([call("Edit", "e", file_path="/x/board.py"), text("done")]) == "Thinking"
    assert agents.activity([text("only words")]) == "Thinking"
    assert agents.activity([]) == "Thinking"


def test_studio_command_labels():
    direct = ["pytest", "-q"]
    assert [turns.safe_step("CommandExecution", command, 512) for command in (direct, "pytest -q", "pytest -q")] == ["Running checks"] * 3
    for command in (["viewer", "pytest"], "echo pytest", "python3 -c 'pytest()'", ["gh", "pr", "create"], "pytest && echo done"):
        assert turns.safe_step("CommandExecution", command, 512) == "Running a command", command
    assert turns.safe_step("CommandExecution", "pytest" + " " * (shell.COMMAND - 6), 512) == "Running checks"
    assert turns.safe_step("CommandExecution", "pytest" + " " * (shell.COMMAND - 5), 512) == "Running a command"
    for command in (None, "", " \t", "pytest\0-q", ["pytest", 1]):
        assert turns.safe_step("CommandExecution", command, 512) is None, command


def test_studio_file_labels():
    for path in ("src/notes.py", r"src\notes.py"):
        assert turns.safe_step("FileChange", path, 512) == "Editing notes.py"
    for path in ("/Users/Example Folder/notes.py", r"C:\Users\Example Folder\notes.py",
                 "../Example Folder/notes.py"):
        assert turns.safe_step("FileChange", path, 512) == "Editing notes.py"
    assert turns.safe_step("FileChange", "src/café notes.py", 512) == "Editing café notes.py"
    assert turns.safe_step("FileChange", "src/notes  draft.py", 512) == "Editing notes draft.py"
    assert turns.safe_step("FileChange", "a/" + "n" * 52, 512) == "Editing " + "n" * 52
    assert turns.safe_step("FileChange", "a/" + "n" * 53, 512) == "Editing files"
    assert turns.safe_step("FileChange", "/a/" + "b/" * 252 + "x.py", 512) == "Editing x.py"
    assert turns.safe_step("FileChange", "/a/" + "b/" * 253 + "x.py", 512) == "Editing files"
    for path in (None, "", "  ", "a/\x01", "a/\u202e", "a/../", "a/.", "https://example.test/a.py",
                 "example.test/a.py", "a//notes.py", "src/   /notes.py", "src/ notes /notes.py",
                 "localhost/privateToken", "LOCALHOST/privateToken", "a/notes.py?q=x", "a/<notes.py", "a/\ud800"):
        assert turns.safe_step("FileChange", path, 512) == "Editing files", repr(path)


def test_tool_lines():
    assert agents.describe_tool(call("Write", "w", file_path="/x/new.md")["message"]["content"][0]) == "Writing new.md"
    assert agents.describe_tool(call("MultiEdit", "m", file_path="/x/a.py")["message"]["content"][0]) == "Editing a.py"
    assert agents.describe_tool(call("Read", "r", file_path=None)["message"]["content"][0]) == "Using Read"
    assert agents.describe_tool(call("AskUserQuestion", "q")["message"]["content"][0]) == "Asking you a question"
    assert agents.describe_tool(call("Bash", "b", description="   ")["message"]["content"][0]) == "Using Bash"
    assert agents.activity([call("Bash", "b1", description="first"), call("Edit", "e", file_path="/x/last.py")]) == "Editing last.py"


def test_progress_edges():
    items = [{"content": f"s{i}", "status": "pending"} for i in range(3)]
    full = call("TodoWrite", "t", todos=items)
    assert agents.progress([full]) == (0, 3), "no step is in progress yet"
    assert agents.progress([full, call("mcp__ccd_turn__update_plan", "a", advance=True)]) == (0, 3)
    assert agents.progress([full, call("mcp__ccd_turn__update_plan", "a", advance=True), call("mcp__ccd_turn__update_plan", "b", advance=True)]) == (1, 3)
    assert agents.progress([full, call("mcp__ccd_turn__update_plan", "s", start=2, done=[9, 0, "x"])]) == (0, 3), "out-of-range and non-number entries are ignored"
    assert agents.progress([call("mcp__ccd_turn__update_plan", "n", items="no")]) is None
    assert agents.progress([call("mcp__ccd_turn__update_plan", "u", advance=True)]) is None, "updates without a list do nothing"


def test_empty_plan_shows_no_progress():
    assert agents.progress([call("mcp__ccd_turn__update_plan", "p", items=[])]) is None


def test_question_edges():
    first, second = (call("AskUserQuestion", i, questions=[{"question": i}]) for i in ("q1", "q2"))
    assert agents.question([first, result("q1"), second]) == "q2"
    assert agents.question([first, result("q1"), text("thanks")]) is None
    assert agents.question([first, result("another call")]) == "q1", "only its own result answers a question"


def test_a_plan_update_with_a_number_as_done_is_ignored():
    items = [{"content": f"s{i}", "status": "pending"} for i in range(3)]
    full = call("TodoWrite", "t", todos=items)
    assert agents.progress([full, call("mcp__ccd_turn__update_plan", "d", done=5)]) == (0, 3)


def test_done_context_and_trouble():
    reply = lambda s, **usage: {**text(s), "message": {**text(s)["message"], "usage": usage}}
    assert agents.finished([user("go"), reply("All done.")])
    assert not agents.finished([user("go"), call("Bash", "b1", command="ls")]), "a turn that ended in a tool call is still going"
    assert not agents.finished([reply("Done."), user("[Request interrupted by user]")])
    assert not agents.finished([])
    assert agents.context([reply("a", input_tokens=10, cache_read_input_tokens=90_000, output_tokens=10_000)]) == 0.5
    assert agents.context([reply("a", input_tokens=400_000)]) == 0.4, "past the usual window it must be the large one"
    assert agents.context([text("no counts")]) is None
    test = lambda id, cmd="python3 -m pytest": call("Bash", id, command=cmd)
    failed = lambda id, error=True: {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": id, "content": "x", "is_error": error}]}}
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)

        fresh = iter(range(1000))

        def trouble_of(*records):
            name = f"t{next(fresh)}"  # each case is its own log: follow keeps what it read of a log
            transcript(root, "-x-app", name, list(records))
            return agents.follow(root / "projects" / "-x-app" / f"{name}.jsonl")[1]
        assert trouble_of(test("t1"), failed("t1"))
        assert not trouble_of(test("t1"), failed("t1"), test("t2"), failed("t2", False)), "fixed since"
        assert not trouble_of(test("t1", "ls -la"), failed("t1")), "only tests, builds and linters count"
        assert trouble_of(test("t1"), failed("t1"), test("t2", "ls"), failed("t2", False)), "another command doesn't fix a test"
        search = "grep -rn pytest . | head"
        assert not trouble_of(test("t1", search), failed("t1")), "a search for a check's name is no check"
        assert trouble_of(test("t1"), failed("t1"), test("t2", search), failed("t2", False)), "nor does it fix one"
        assert trouble_of(test("t1", "cd app && CI=1 pytest -q"), failed("t1"))
        pr = "git commit -m \"Fix\n\nCloses #27\" && git push && gh pr create --body \"$(cat <<'EOF'\nmake the build pass\nEOF\n)\""
        assert trouble_of(test("t1"), failed("t1"), test("t2", pr), failed("t2", False)), "a commit and pull request don't fix a check"
        replies = [text(f"reply {i}") for i in range(80)]
        assert trouble_of(test("t1"), failed("t1"), *replies), "a failed check stays after 80 replies"
        assert not trouble_of(test("t1"), failed("t1"), *replies, test("t2"), failed("t2", False)), "a later passing check clears it"
        odd = {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": ["t9"], "content": "x", "is_error": True}]}}
        odd_call = {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": ["t9"], "name": "Bash", "input": {"command": "pytest"}}]}}
        assert trouble_of(test("t1"), failed("t1"), odd_call, odd), "a list id is no id"
