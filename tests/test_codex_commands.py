"""Checks for Codex command metadata and scanner limits."""
import contextlib, io, json, os, socket, subprocess, tempfile, time
from pathlib import Path
from unittest import mock

import agents, codex, server
from test_agents import call as claude_call
from test_agents import compact, make_repo, result, transcript, use_root, user
from test_codex import BASE, ESC, by_id, call, codex_home, ev, item, output, padding, ri, running, write_log
from test_shell import CHECK_COMMAND_CASES


@contextlib.contextmanager
def inert_reader():
    targets = [(subprocess, "Popen"), (os, "system"), (socket, "socket"),
               (socket, "create_connection"), (socket, "getaddrinfo")]
    if hasattr(os, "posix_spawn"):
        targets.append((os, "posix_spawn"))
    with contextlib.ExitStack() as stack:
        spies = [stack.enter_context(mock.patch.object(
            module, name, side_effect=AssertionError(name))) for module, name in targets]
        try:
            yield
        finally:
            for spy in spies:
                spy.assert_not_called()


def test_shell_check_outcomes():
    def note_call(state, cid, script="pytest"):
        agents._note(state, claude_call("Bash", cid, command=script))

    def claude_result(cid, failed):
        return user([{"type": "tool_result", "tool_use_id": cid, "is_error": failed}])

    def note_result(state, cid, failed):
        agents._note(state, claude_result(cid, failed))

    def command(t, value="pytest", **result):
        return item("CommandExecution", t, command=value, **result)

    failed_check = command(2, exit_code=1)
    pending = call(3, "pending", 'tools.exec({cmd: "pytest", sandbox_permissions:"use_default"})')
    cases, mismatches = {}, []
    with inert_reader():
        for number, (expected, script, argv) in enumerate(CHECK_COMMAND_CASES):
            outcomes = []
            for failed in (True, False):
                state = agents._Followed()
                if not failed:
                    note_call(state, "seed")
                    note_result(state, "seed", True)
                note_call(state, "candidate", script)
                note_result(state, "candidate", failed)
                outcomes.append(state.newest[1])
            expected_pair = [expected, not expected]
            if outcomes != expected_pair:
                mismatches.append(("Claude", script, expected_pair, outcomes))

            for mode, value in (("string", script), ("argv", argv), ("wrapper", ["/bin/zsh", "-lc", script])):
                if value is not None:
                    cases[f"case-{number}-{mode}-failure"] = ([command(3, value, exit_code=1)], expected)
                    cases[f"case-{number}-{mode}-success"] = (
                        [failed_check, command(3, value, exit_code=0)], not expected)

        state = agents._Followed()
        note_call(state, "first")
        assert state.newest[1] is False
        note_result(state, "first", True)
        note_call(state, "next")
        assert state.newest[1] is True
        note_result(state, "next", False)
        assert state.newest[1] is False

        state = agents._Followed()
        note_call(state, "older")
        note_call(state, "newer")
        note_result(state, "newer", True)
        note_result(state, "older", False)
        assert state.newest[1] is True, "late Claude result replaced the newer failure"

        for label, incomplete in (("pending", pending), ("missing-result", command(3))):
            cases[f"{label}-alone"] = ([incomplete], False)
            cases[f"{label}-after-failure"] = ([failed_check, incomplete], True)
        cases["recovered"] = ([failed_check, command(3, exit_code=0)], False)

        now = BASE + 10
        claude_id = "claude-recovery"
        listing = [{"sessionId": claude_id, "cwd": "/x/app", "name": "Fixture", "status": "busy"}]
        with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home, \
                mock.patch.object(time, "time", return_value=now), \
                mock.patch.object(agents, "listing", return_value=listing), \
                mock.patch.object(agents, "PLAN", Path(tmp) / "plan.json"), \
                mock.patch.object(agents, "repository", return_value=None), \
                mock.patch.object(agents, "_lookup", None), \
                mock.patch("history._counted", {}), \
                mock.patch.object(server, "source", agents), \
                mock.patch.object(server, "shared", {"state": {}, "previous": None}), \
                mock.patch.object(server, "key", return_value="fixture-key"), \
                mock.patch.object(server, "Server") as make_listener:
            root = use_root(tmp)
            transcript(root, "-x-app", claude_id, [])
            log = root / "projects" / "-x-app" / f"{claude_id}.jsonl"
            for sid, (events, _) in cases.items():
                write_log(home, sid, running(*events), now)
            server.refresh()
            server.make_server("127.0.0.1", 0)
            _, handler = make_listener.call_args.args

            def get(path, status=200):
                request = mock.Mock(path=path, wfile=io.BytesIO())
                handler.do_GET(request)
                request.send_response.assert_called_once_with(status)
                if status == 200:
                    return json.loads(request.wfile.getvalue())

            desks = {desk["id"]: desk for _, desk in agents.people(get("/fixture-key/state.json"))}
            for sid, (_, expected) in cases.items():
                detail = get(f"/fixture-key/agent/{sid}.json")
                assert detail["id"] == sid
                desk_value, detail_value = desks[sid]["trouble"], detail["trouble"]
                if desk_value is not expected or detail_value is not expected:
                    mismatches.append(("Codex keyed desk/detail", sid, expected, desk_value, detail_value))
            get("/wrong-key/state.json", 404)
            get("/wrong-key/agent/recovered.json", 404)

            for label, records, expected in (
                ("unfinished", [claude_call("Bash", "first", command="pytest")], False),
                ("failed", [claude_result("first", True)], True),
                ("pending", [claude_call("Bash", "next", command="pytest")], True),
                ("malformed", [claude_result("next", "false")], True),
                ("recovered", [claude_result("next", False)], False),
                ("failed again", [claude_call("Bash", "later", command="pytest"), claude_result("later", True)], True),
                ("legacy success", [claude_call("Bash", "legacy", command="pytest"), result("legacy")], False),
            ):
                with log.open("a") as out:
                    out.writelines(compact(record) + "\n" for record in records)
                server.refresh()
                desk = next(desk for _, desk in agents.people(get("/fixture-key/state.json")) if desk["id"] == claude_id)
                detail = get(f"/fixture-key/agent/{claude_id}.json")
                actual = (desk["trouble"], detail["trouble"])
                if actual != (expected, expected):
                    mismatches.append(("Claude keyed desk/detail", label, (expected, expected), actual))

    assert not mismatches, mismatches


def test_codex_direct_options():
    now = BASE + 10
    cases = {}
    wrapped_failure = item("CommandExecution", 2, command=["/bin/zsh", "-lc", "pytest -q"], exit_code=1)
    for config in ("/orchard/demo/pytest.ini", "settings.ini"):
        argv = ["pytest", "-c", config]
        for code in (1, 0):
            sid = f"{config.rsplit('/', 1)[-1]}-{code}"
            completed = item("CommandExecution", 3, command=argv, exit_code=code)
            cases[sid] = (argv, running(*([wrapped_failure] if code == 0 else []), completed), code != 0)

    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home:
        for sid, (_, records, _) in cases.items():
            write_log(home, sid, records, now)
        with mock.patch.object(agents, "repository", return_value=None), inert_reader():
            sessions = by_id(codex.sessions(now))
            full, studio = codex.read(now), codex.read(now, studio=True)
            details = {sid: (codex.detail(sid, full), codex.detail(sid, studio)) for sid in cases}
        mismatches = []
        for sid, (_, _, expected) in cases.items():
            panel, studio_panel = details[sid]
            for mode, row in (("sessions", sessions[sid]), ("full", full[sid][0]), ("studio", studio[sid][0]),
                              ("full detail", panel), ("studio detail", studio_panel)):
                if row["trouble"] is not expected:
                    mismatches.append((sid, mode, expected, row["trouble"]))
        assert not mismatches, mismatches

        for sid, (argv, _, expected) in cases.items():
            config = argv[2]
            panel, studio_panel = details[sid]
            assert panel["steps"][0] == "pytest -c " + config.rsplit("/", 1)[-1], panel["steps"]
            assert studio_panel["steps"] == ["Running checks"] * (1 if expected else 2), (sid, studio_panel["steps"])
            decoded = codex._command({"command": argv})
            assert decoded == argv, decoded
            paths = (config,) if config.startswith("/") else ()
            assert codex._call_paths("CommandExecution", {}, decoded) == paths


def test_studio_step_order():
    now = BASE + 10
    actions = [item("FileChange", t, changes=[{"path": f"src/f{t}.py"}]) for t in range(10)]
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home:
        for sid, records in (("ordered", running(*actions, item("McpToolCall", 11, tool="private__MARKER", arguments="MARKER"))),
                             ("unknown-model", running(*actions, model="new-unlisted-model")),
                             ("no-context", [item("FileChange", t, changes=[{"path": f"src/f{t}.py"}]) for t in range(10)])):
            write_log(home, sid, records, now)
        with inert_reader():
            rows = codex.read(now, studio=True)
        expected = [f"Editing f{i}.py" for i in range(9, 1, -1)]
        assert all(codex.detail(sid, rows)["steps"] == expected for sid in ("ordered", "unknown-model", "no-context"))

    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home:
        with mock.patch.object(agents, "CAP", 1024):
            write_log(home, "ordered", running(
                item("FileChange", 1, changes=[{"path": "old.py"}]),
                item("UserMessage", 2, content=[{"type": "text", "text": "x" * 1800}]),
                *[item("FileChange", t + 2, changes=[{"path": f"f{t}.py"}]) for t in range(10)],
                item("McpToolCall", 13, tool="private__MARKER", arguments="MARKER")), now)
            with inert_reader():
                rows = codex.read(now, studio=True)
            assert codex.detail("ordered", rows)["steps"] == ["Editing f9.py", "Editing f8.py"]

    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home:
        write_log(home, "warm", running(item("CommandExecution", 2, command=["viewer", "pytest"]),
                                         item("CommandExecution", 3, command=["pytest", "-q"])), now)
        with mock.patch.object(agents, "repository", return_value=None), \
                mock.patch.object(codex, "_parts", wraps=codex._parts) as scan, inert_reader():
            full = codex.read(now)
            studio = codex.read(now, studio=True)
            full_steps = codex.detail("warm", full)["steps"]
            studio_steps = codex.detail("warm", studio)["steps"]
        assert full_steps[:2] == ["pytest -q", "viewer pytest"]
        assert studio_steps == ["Running checks", "Running a command"]
        assert scan.call_count == 1, "warm Studio reuses the full reader's scan"
        assert codex.detail("ordered", codex.read(now, studio=True)) is None


def test_codex_trouble():
    def command(value, code=1, **fields):
        return item("CommandExecution", 2, command=value, exit_code=code, **fields)

    wrapped = command(["/bin/zsh", "-lc", "pytest -q"])
    cases = {"wrapped": ([wrapped], True), "new-turn": ([wrapped, ev("task_started", 8)], True),
             "beyond-project-lookback": ([wrapped, *[command("ls")] * 401], True),
             "snake-priority": ([wrapped, command("pytest", 0, exitCode=1)], False),
             "snake-null": ([wrapped, command("pytest", None, exitCode=0)], True)}
    for suffix in (["bash", "-c", "pytest -q"], ["bash -c", "pytest"]):
        name = len(suffix)
        grep, printf = command(["grep", *suffix]), command(["printf", *suffix], 0)
        cases.update({f"grep-{name}": ([grep], False), f"printf-{name}": ([wrapped, printf], True),
                      f"recovered-{name}": ([wrapped, printf, command(["python3", "-m", "pytest"], 0)], False)})
    cases["wrapped-recovery"] = ([wrapped, command(["dash", "-c", "pytest"], 0)], False)
    cases["unrelated-failure"] = ([command("ls")], False)
    for i, value in enumerate(("pytest -q", "/bin/zsh -lc 'npm test'", ["sh", "-c", "cat 'a b.txt' && pytest -q"],
                               ["python3", "-m", "pytest"], ["npm", "run", "lint"])):
        cases[f"check-{i}"] = ([item("CommandExecution", 2, command=value, exitCode=101 if i % 2 else 2)], True)

    invalid = [{}, {"exit_code": None}, {"exit_code": True}, {"exit_code": False},
               {"exit_code": 1.0}, {"exit_code": 0.0}, {"exit_code": "1"}, {"exit_code": "0"}]
    for i, fields in enumerate(invalid):
        bad = item("CommandExecution", 2, command="pytest", **fields)
        cases[f"invalid-result-set-{i}"] = ([bad], False)
        cases[f"invalid-result-clear-{i}"] = ([wrapped, bad], True)
    envelope = ri("item_completed", 2, item={"type": "CommandExecution", "command": "pytest", "exit_code": 1})
    cases["wrong-envelope-set"] = ([envelope], False)
    envelope_pass = ri("item_completed", 2, item={"type": "CommandExecution", "command": "pytest", "exit_code": 0})
    cases["wrong-envelope-clear"] = ([wrapped, envelope_pass], True)

    rejected = [[], ["pytest", 1], [" ", "pytest"], ["pytest", "a\0b"], {"script": "pytest"},
                ["bash", "-lc"], ["bash", "-lc", "  ", "pytest"]]
    ignored = []
    direct_mentions = [["runner", "-c", "npm test"], ["runner", "-lc", "pytest"]]
    for operand in ("pytest", "pytest -q"):
        rejected.extend(["bash", opt, operand] for opt in ("-nc", "-n", "-xc", "-bogusc", " -c "))
        rejected.extend([shell, "-nc", operand] for shell in ("./bash", "/bin/bash"))
        rejected.append(["bash", "-n", "-c", operand])
        direct_mentions.extend((["bash -c", operand], ["other-sh", "-c", operand]))
        ignored.extend((["env", "bash", "-nc", operand], ["sh", "-c", "ls", operand],
                        ["sh", "-c", "true", operand]))
    for i, value in enumerate(rejected + ignored + direct_mentions):
        cases[f"ignored-set-{i}"] = ([command(value)], False)
        cases[f"ignored-clear-{i}"] = ([wrapped, command(value, 0)], True)

    passed = command(["pytest", "-c", "settings.ini"], 0)
    python_modes = (
        ("grouped-inline", ["-B", "-c", "build=1/0"], ["-B", "-c", "build=1"], False),
        ("inline-args", ["-c", "raise SystemExit(1)", "pytest"], ["-c", "pass", "pytest"], False),
        ("stdin", ["-", "build"], ["-", "build"], False),
        ("script-args", ["tool.py", "pytest"], ["tool.py", "pytest"], False),
        ("module-args", ["-m", "tool", "build"], ["-m", "tool", "build"], False),
        ("check-module", ["-m", "pytest", "install"], ["-m", "pytest", "install"], True),
        ("check-script", ["tests/test_agents.py", "install"], ["tests/test_agents.py", "install"], True),
    )
    python_argv = []
    for code, seed in ((1, passed), (0, wrapped)):
        prior = code == 0
        cases[f"python-prior-{code}"] = ([seed], prior)
        for name, failing, succeeding, check in python_modes:
            argv = ["python3", *(failing if code else succeeding)]
            python_argv.append(argv)
            cases[f"python-{name}-{code}"] = ([seed, command(argv, code)], code != 0 if check else prior)

    script = "  cat 'a b.txt' && pytest -q\n"
    wrappers = [[prefix + name, option, script, "ls"] for prefix in ("", "./", "../tools/", "/bin/")
                for name in ("sh", "bash", "dash", "zsh") for option in ("-c", "-lc")]
    for i, argv in enumerate(wrappers):
        cases[f"wrapper-{i}"] = ([command(argv)], True)
    cases["ignore-trailing-ls"] = ([command(["sh", "-c", "pytest", "ls"])], True)
    for n in (199_994, 199_995):
        script_at_limit = " " * n + "pytest"
        cases[f"legacy-bound-{n}"] = ([command(script_at_limit)], n == 199_994)
        cases[f"wrapped-bound-{n}"] = ([command(["bash", "-c", script_at_limit])], n == 199_994)

    cases["pending"] = ([wrapped, call(3, "c", ESC)], False)
    cases["answered"] = ([wrapped, call(3, "c", ESC), output(4, "c")], True)
    expected_states = {"pending": "Needs you"}
    now = BASE + 10
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home:
        for sid, (records, _) in cases.items():
            write_log(home, sid, running(*records), now)
        with inert_reader():
            sessions, full, studio = by_id(codex.sessions(now)), codex.read(now), codex.read(now, studio=True)
            details = {sid: (codex.detail(sid, full), codex.detail(sid, studio)) for sid in cases}
        mismatches = []
        for sid, (_, expected) in cases.items():
            state = expected_states.get(sid, "Working")
            panel, studio_panel = details[sid]
            for mode, row in (("sessions", sessions[sid]), ("full", full[sid][0]), ("studio", studio[sid][0]),
                              ("full detail", panel), ("studio detail", studio_panel)):
                if row["trouble"] is not expected or row["state"] != state:
                    mismatches.append((sid, mode, (state, expected), (row["state"], row["trouble"])))
        assert not mismatches, mismatches
        assert all(codex._command({"command": argv}) == script for argv in wrappers)
        assert all(codex._command({"command": argv}) == "" for argv in rejected)
        for argv in direct_mentions + python_argv:
            assert codex._command({"command": argv}) == argv, argv


def test_codex_command_pulls():
    now = BASE + 10
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home:
        base = "https://github.com/orchard/bench/pull/"
        endpoint = "repos/orchard/bench/pulls"
        api = ["gh", "api", endpoint]
        field = f"note={endpoint}"
        create = ["/usr/bin/gh", "pr", "create", "--title", "An orchard"]
        multi = api + ["--method", "POST", "-F", "title=An orchard", "--raw-field", "note=a=b"]
        creates = [
            create, multi,
            ["bash", "-c", "gh pr create"],
            ["bash", "-lc", "gh api user -f 'note=repos/orchard/bench/pulls'"],
            ["/usr/bin/gh", "api", "/" + endpoint, "-XPOST"],
            *[api + marker for marker in (["-X", "POST"], ["--method", "POST"], ["-XPOST"])],
            *[api + [opt, "title=An orchard"] for opt in ("-f", "-F", "--field", "--raw-field")],
        ]
        other = [
            ["printf", "gh", "pr", "create"], ["gh", "pr create"], api, api + ["-X", "GET", "-f", "title=draft"],
            api + ["-XPOST", "-F"], api + ["-X"], api + ["--field", "title"], api + ["-f", "=draft"], api + ["-f", "title="],
            ["gh", "api", "user", "-f", field], ["gh", "api", "user", "--field", field, "-X", "POST"],
            api + ["--flag", "-XPOST"], ["gh", "api", "--method", "POST", endpoint], api + ["--method=POST"],
            ["gh", "api", "-f", field], ["gh", "api", field, "-X", "POST"],
            ["gh", "api", endpoint + "/extra", "-XPOST"], ["gh", "api", endpoint + "?x=y", "-XPOST"],
            ["gh", "api", "//" + endpoint, "-XPOST"], ["gh", "api", "repos//bench/pulls", "-XPOST"],
            ["bash", "-nc", "gh pr create /orchard/A/page.py"],
            ["bash", "-c", "true", "gh pr create"],
            multi + ["--field", "note="],
        ]
        for n, value in enumerate(creates + other):
            write_log(home, f"argv-pull-{n}", running(
                item("CommandExecution", 2, command=value, aggregated_output=base + "42", aggregatedOutput=base + "88"),
            ), now)
        write_log(home, "argv-unpaired", running(
            item("CommandExecution", 2, command=["gh", "pr", "create"]),
            item("CommandExecution", 3, command=["git", "status"], aggregated_output=base + "42"),
        ), now)
        with inert_reader():
            rows = codex.read(now)
        for n, value in enumerate(creates + other):
            pulls = codex.detail(f"argv-pull-{n}", rows)["pulls"]
            assert pulls == ([base + "42"] if n < len(creates) else []), (value, pulls)
        assert codex.detail("argv-unpaired", rows)["pulls"] == []
        with mock.patch.object(agents, "PULL_MADE", wraps=agents.PULL_MADE) as matcher:
            assert codex._pull_made(create) is True
            assert codex._pull_made(multi) is True
        matcher.match.assert_not_called()
        matcher.search.assert_not_called()


def test_codex_command_steps():
    now = BASE + 10
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home:
        url = "https://invented:MARKER-LOGIN@host.example/MARKER-PATH"
        write_log(home, "argv-steps", running(
            *[item("CommandExecution", 2, command=["echo", str(n)]) for n in range(8)],
            item("CommandExecution", 3, command=["bash", "-nc", "pytest"]),
            item("CommandExecution", 4, command=["echo", "x" * 100]),
            item("CommandExecution", 5, command=["printf", "hello; world!"]),
            item("CommandExecution", 6, command=["curl", url]),
            item("CommandExecution", 7, command=["sh", "-c", "pytest -q", "MARKER-TRAIL"]),
            item("CommandExecution", 8, command=["python3", "-m", "pytest"]),
        ), now)
        with inert_reader():
            rows = codex.read(now)
        steps = codex.detail("argv-steps", rows)["steps"]
        assert steps[:2] == ["python3 -m pytest", "pytest -q"], steps
        assert steps[2:4] == ["curl host.example", "printf hello; world!"], steps
        assert len(steps[4]) == 60 and steps[4].endswith("…"), steps
        assert steps[5:] == ["Running a command", "echo 7", "echo 6"], steps


def test_codex_command_projects():
    now = BASE + 10
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home:
        root = use_root(os.path.realpath(tmp))
        make_repo(root, "A")
        spaced = make_repo(root, "A B")
        private = make_repo(home, "private")
        for sid, value, filename in (
            ("absolute", ["cat", str(spaced / "page.py")], "page.py"),
            ("tilde", ["cat", "~/A B/page.py"], "page.py"),
            ("config", ["pytest", "-c", str(spaced / "settings.ini")], "settings.ini"),
            ("private", ["cat", str(private / "page.py")], None),
            ("rejected", ["bash", "-nc", f"cat '{spaced}/page.py'"], None),
            ("positional", ["bash", "-c", "true", str(spaced / "page.py")], None),
        ):
            path = write_log(home, sid, running(item("CommandExecution", 2, command=value)), now)
            with mock.patch.dict(os.environ, {"HOME": str(root)}), \
                    mock.patch.object(agents, "repository", wraps=agents.repository) as lookup, inert_reader():
                projects = codex.read(now)[sid][2]
            assert projects == ([["A B"]] if filename else []), (sid, projects)
            if filename:
                lookup.assert_called_once_with(os.path.realpath(spaced / filename))
            else:
                lookup.assert_not_called()
            path.unlink()

        script = "cat '/orchard/A B/page.py'"
        expected_paths = ("/orchard/A B/page.py", "/orchard/A")
        assert list(agents._paths(script)) == list(expected_paths)
        assert codex._call_paths("CommandExecution", {}, script) == expected_paths
        wrapped = codex._command({"command": ["sh", "-c", script, "/orchard/ignored"]})
        assert codex._call_paths("CommandExecution", {}, wrapped) == expected_paths
        assert codex._call_paths("CommandExecution", {"cwd": "/orchard"}, ["cat"]) == ("/orchard",)


def test_codex_command_tail():
    now = BASE + 10
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home, mock.patch.object(agents, "CAP", 2048):
        write_log(home, "big", running(item("CommandExecution", 2, command="pytest", exit_code=1),
                                       *padding(), item("CommandExecution", 4, command="z" * 6000),
                                       ev("task_complete", 5)), now)
        with inert_reader():
            found = by_id(codex.sessions(now))
        assert found["big"]["trouble"] is False
        assert found["big"]["done"] is True


def test_codex_scanner_limits():
    now = BASE + 10
    working = ("Working", "Thinking")
    fallback = ("Needs you", "Waiting for your answer")
    cases = {}

    def add(name, args, expected):
        cases[name] = (running(call(2, "c", args)), expected)

    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home:
        for keyword, control in (("if", "if (a)"), ("while", "while (a)"), ("for", "for (;;)")):
            args = 'x({n: function(){ CONTROL /}/.test(b) }, sandbox_permissions:"require_escalated", justification:"J"})'
            add(f"limit-regex-after-{keyword}", args.replace("CONTROL", control), working)
        add("limit-regex-after-number-dot", 'x({n:1. in /a,sandbox_permissions:"require_escalated",b/})', fallback)
        add("limit-double-comma", 'x({sandbox_permissions:"require_escalated",,})', fallback)

        for sid, (records, _) in cases.items():
            write_log(home, sid, records, now)
        with inert_reader():
            sessions, full = by_id(codex.sessions(now)), codex.read(now)
            for sid, (_, expected) in cases.items():
                for row in (sessions[sid], full[sid][0], codex.detail(sid, full)):
                    assert (row["state"], row["activity"]) == expected, (sid, row)
