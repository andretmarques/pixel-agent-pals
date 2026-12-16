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


def _check_pull_candidates(cases):
    now = BASE + 10
    listing = []
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home, inert_reader(), \
            mock.patch.object(agents, "listing", return_value=listing):
        root = use_root(tmp)
        for i, (commands, _) in enumerate(cases):
            sid = f"candidate-{i}"
            listing.append({"sessionId": sid, "cwd": "/x/app", "name": "Fixture", "status": "idle"})
            records, events = [], []
            for j, (command, url) in enumerate(commands):
                cid = f"b-{j}"
                reply = result(cid)
                reply["message"]["content"][0]["content"] = url
                records.extend([claude_call("Bash", cid, command=command), reply])
                events.append(item("CommandExecution", 2 + j, command=command, aggregated_output=url))
            transcript(root, "-x-app", sid, records)
            write_log(home, sid, running(*events), now)
        rows = codex.read(now)
        mismatches = []
        for i, (commands, expected) in enumerate(cases):
            sid = f"candidate-{i}"
            for reader, detail in (("Claude", agents.detail(sid)), ("Codex", codex.detail(sid, rows))):
                if detail["pulls"] != expected:
                    mismatches.append((reader, sid, commands[0][0][:80], detail["pulls"], expected))
        assert not mismatches, mismatches


def test_pull_candidates_in_details():
    api = "gh api repos/a/b/pulls"
    rejected = (
        "echo gh pr create", "printf '%s' 'line; gh pr create'", "true # gh pr create",
        "gh pr create --help", "cat <<'EOF'\ngh pr create\nEOF",
        "'gh pr create'", "gh pr create -h", "true || gh pr create", "gh pr create\ngh pr create",
        'gh pr create --title "unclosed', "cat <<'EOF'\ngh pr create",
        'gh pr create --title "$(echo x)"', api + " --method GET -Ftitle=x",
        api + " -F 'title=--method=POST' --method GET", api + " -F '--method=POST' user",
        "cat <<EOF\nexample \\\nEOF\ngh pr create", "cat <<EOF\n$(echo x)\nEOF\ngh pr create",
        "cat <<'EOF' <<'MORE'\nEOF\nMORE\ngh pr create",
        "cat <<\vEOF\nEOF\ngh pr create", "cat <<EOF\n EOF\ngh pr create",
        "cat <<'EOF'#note\nEOF\ngh pr create", "cat <<EOF#note\nEOF\ngh pr create",
        'gh pr create --title "--help" -h', 'gh pr create --title="--help" -h',
        'gh pr create --unknown "--help"', 'gh pr create --help=true --title "-h"',
    )
    accepted = (
        "gh pr cre\\\nate", api + " -Ftitle=draft", api + " --method=POST", "gh pr create", "gh pr \\\ncreate",
        api + " -ftitle=x", "gh api --method=POST '/repos/a/b/pulls'", "gh pr create # trailing",
        "gh pr create --title 'A # title && details'", "cat <<'EOF'\ngh pr create\nEOF\ngh pr create",
        "cat <<-EOF\nexample\n\tEOF\ngh pr create",
        "cat <<'EOF' # note\ngh pr create\nEOF\ngh pr create",
        'cat <<-"EOF"\t# note <<NEXT\n\t$(example)\n\tEOF\ngh pr create',
        'gh pr create --title "--help"', 'gh pr create -b "-h"',
        'gh pr create --title="--help"', 'gh pr create -b"-h"',
        'gh pr create --label "-h" --dry-run',
    )
    _check_pull_candidates([([(command, PULL_URL)], expected)
                            for commands, expected in ((rejected, []), (accepted, [PULL_URL]))
                            for command in commands])


def test_pull_candidate_limits():
    limit = codex.shell.COMMAND
    at_limit = "gh pr create".ljust(limit)
    over_limit = at_limit + " "
    _check_pull_candidates([([(over_limit, PULL_URL[:-2] + "99"), ("gh pr create", PULL_URL)], [PULL_URL])])
    match = codex.shell._pull_made
    argv = ["gh", "pr", "create", "--title"]
    value = "x" * (limit - len(" ".join(argv)) - 1)
    for command in (at_limit, argv + [value]):
        assert match(command) is True
    for command in (over_limit, argv + [value + "x"], "", [], None, [None], "gh pr create\0",
                    argv + ["a\0b"], CREATE + [""] * limit, 'gh pr create --title "'.ljust(limit, "x")):
        assert match(command) is False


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
            [*CREATE, "--title", "--help"], [*CREATE, "-b-h"],
            ["bash", "-c", "gh pr create"],
            ["/usr/bin/gh", "api", "/" + endpoint, "-XPOST"],
            ["gh", "api", "--method", "POST", endpoint], api + ["--method=POST"],
            ["gh", "api", "-Ftitle=x", endpoint], ["sh", "-c", "gh pr cre\\\nate"],
            *[api + [opt + "title=x"] for opt in ("-f", "-F", "--field=", "--raw-field=")],
            *[api + marker for marker in (["-X", "POST"], ["--method", "POST"], ["-XPOST"])],
            *[api + [opt, "title=An orchard"] for opt in ("-f", "-F", "--field", "--raw-field")],
        ]
        other = [
            ["printf", "gh", "pr", "create"], ["gh", "pr create"], api, api + ["-X", "GET", "-f", "title=draft"],
            api + ["-XPOST", "-F"], api + ["-X"], api + ["--field", "title"], api + ["-f", "=draft"], api + ["-f", "title="],
            ["gh", "api", "user", "-f", field], ["gh", "api", "user", "--field", field, "-X", "POST"],
            api + ["--flag", "-XPOST"], ["bash", "-lc", "gh api user -f 'note=repos/orchard/bench/pulls'"],
            api + ["--help", "-XPOST"], create + ["-h"], create + ["--help=true"],
            [*CREATE, "--title", "--help", "-h"], [*CREATE, "--title=--help", "-h"],
            api + ["--method=GET", "-Ftitle=x"], api + ["-Ftitle="],
            api + [endpoint, "-XPOST"], api + ["-XPOST", "-XGET"], api + ["-XPOST", "--method=POST"],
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
        with mock.patch.object(codex.shell, "_pull_words_from_text", side_effect=AssertionError("argv retokenized")):
            assert codex.shell._pull_made(create) is True
            assert codex.shell._pull_made(multi) is True
            assert codex.shell._pull_made(["gh pr create"]) is False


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


PULL_URL = "https://github.com/orchard/bench/pull/42"
CREATE = ["gh", "pr", "create"]
SHELL_CREATE = ["/bin/zsh", "-lc", "./gh pr create --fill"]
SWITCHES = ("--fill", "-f", "--fill-first", "--fill-verbose", "--draft", "-d", "--no-maintainer-edit")
PAIRS = ("--title", "-t", "--body", "-b", "--body-file", "-F", "--base", "-B", "--head", "-H")
INVALID_OPTIONS = (
    ["operand"], ["--title"], ["--title", "--help"], ["--body", ""], ["-b", " \n "], ["-F", "-"],
    ["--"], ["--title=Title"], ["-tTitle"], ["-df"], ["--unknown"], ["-R", "me/other"],
    ["--repo", "me/other"], ["--editor"], ["-e"], ["--recover", "MARKER"],
    ["--attach", "MARKER"], ["--fill-verbose", "extra"],
    *(options for opt in ("--help", "-h", "--web", "-w", "--dry-run")
      for options in ([opt, "--draft"], ["--draft", opt])),
)


def _pull_item(url=PULL_URL, *, command=CREATE, t=2):
    return item("CommandExecution", t, command=command, exit_code=0, aggregated_output=url)


def _assert_studio_pulls(rows, sid, expected):
    pulls = rows[sid][0]["pulls"]
    assert pulls == expected, (sid, pulls, expected)
    assert codex.detail(sid, rows)["pulls"] == expected, sid


def _check_pull_logs(cases):
    now = BASE + 10
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home, inert_reader():
        for sid, (records, _) in cases.items():
            write_log(home, sid, running(*records), now)
        rows = codex.read(now, studio=True)
        for sid, (_, expected) in cases.items():
            _assert_studio_pulls(rows, sid, expected)


def test_studio_pull_commands():
    valid = [CREATE, ["/usr/bin/gh", "pr", "create"], *[CREATE + [opt] for opt in SWITCHES],
             *[CREATE + [opt, "An orchard"] for opt in PAIRS],
             CREATE + ["-B", "main", "--draft", "-t", "An orchard", "-F", "/private/MARKER",
                       "--body", "First line\nSecond line", "-t", "Replacement", "--draft"],
             ["sh", "-c", "gh pr create"]]
    invalid = ["gh pr create", ["env", *CREATE], ["sudo", *CREATE],
               ["echo", *CREATE], ["gh", "api", "repos/orchard/bench/pulls", "-XPOST"],
               ["gh", "pr", "view"], ["gh", "PR", "create"], ["gh", "pr create"], ["gh", "pr"],
               [], [None, "pr", "create"], ["", "pr", "create"], ["  ", "pr", "create"],
               ["gh\0", "pr", "create"], ["gh", "", "create"], ["gh", "pr", 1],
               CREATE + ["-t", "x\0y"], CREATE + ["-t", 1]]
    invalid += [CREATE + suffix for suffix in INVALID_OPTIONS]
    cases = {f"valid-{i}": ([_pull_item(command=command)], [PULL_URL]) for i, command in enumerate(valid)}
    cases.update({f"invalid-{i}": ([_pull_item(command=command)], []) for i, command in enumerate(invalid)})
    _check_pull_logs(cases)


def test_studio_shell_receipts():
    import shlex

    script = SHELL_CREATE[2]
    cases = {"sample": ([_pull_item(PULL_URL + "\n", command=SHELL_CREATE)], [PULL_URL])}
    lookalikes = [script, SHELL_CREATE + [""]]
    for command in [SHELL_CREATE, *lookalikes]:
        assert codex._command({"command": command}) == script
    valid = [[prefix + name, flag, "gh pr create"] for prefix in ("", "/bin/")
             for name in ("sh", "bash", "dash", "zsh") for flag in ("-c", "-lc")]
    valid_scripts = [
        "/usr/bin/gh pr create",
        *[f"gh pr create {opt}" for opt in SWITCHES],
        *[f'gh pr create {opt} "An orchard"' for opt in PAIRS],
        """ \tgh\tpr create -B main --draft -t "An orchard" -b 'Two words' -F /private/MARKER -H team:fix-1 -t Again --draft\t """,
        script.ljust(200_000),
    ]
    valid.extend(["sh", "-c", value] for value in valid_scripts)
    valid.append(CREATE + ["-b", "An opaque $value;\nSecond line"])
    invalid = [
        *lookalikes, SHELL_CREATE + ["extra"], SHELL_CREATE[:2], ["/bin/zsh", "-lc", " \t"],
        ["/bin/zsh", "-lc", None], [None, "-lc", script], ["/bin/zsh", 1, script],
        ["sh", "-nc", script], ["sh", "-l", "-c", script], ["fish", "-c", script],
        ["env", *SHELL_CREATE], ["sudo", *SHELL_CREATE],
    ]
    invalid_scripts = [
        "sh -c 'gh pr create'", "echo gh pr create", "VAR=value gh pr create",
        "gh api repos/orchard/bench/pulls -XPOST",
        *["gh pr create " + " ".join(shlex.quote(word) for word in suffix) for suffix in INVALID_OPTIONS],
        'gh pr create -t " "', 'gh pr create -t "-draft"',
        "'gh' pr create", "gh 'pr' create", 'gh pr "create"', "gh pr create '--draft'",
        "gh pr create -t 'A'B", 'gh pr create -t "A"\'B\'', "gh pr create -t 'A\"",
        'gh pr create -t "unfinished', "gh pr create -t $(echo title)", "gh pr create -t ${TITLE}",
        "gh pr create; gh pr create", "gh pr create && gh pr create",
        script.ljust(200_001), script.ljust(200_000) + ";", 'gh pr create -t "'.ljust(199_999, "a"),
    ]
    for bad in ("\\", "$", "`", "*", "?", "[", "]", "~", "{", "}", "(", ")", "#",
                ">", "<", "|", ";", "&", "\0", "\r", "\n", "\v", "\f", "\u00a0", "é"):
        invalid_scripts.extend((f"gh{bad}pr create", f'gh pr create -t "A{bad}B"', script + bad))
    invalid.extend(["sh", "-c", value] for value in invalid_scripts)
    cases.update({f"valid-{i}": ([_pull_item(command=command)], [PULL_URL]) for i, command in enumerate(valid)})
    cases.update({f"invalid-{i}": ([_pull_item(command=command)], []) for i, command in enumerate(invalid)})
    _check_pull_logs(cases)


def test_studio_receipt_provenance():
    for decoy in (SHELL_CREATE[2], CREATE):
        _check_receipt_provenance(decoy)


def _check_receipt_provenance(decoy):
    shell, flag, script = SHELL_CREATE
    matching = SHELL_CREATE if isinstance(decoy, str) else CREATE
    invalid = {
        "bad-flag": ["sh", "-nc", script],
        "fish": ["fish", "-c", script],
        "short": SHELL_CREATE[:2],
        "extra": SHELL_CREATE + ["extra"],
        "extra-empty": SHELL_CREATE + [""],
        "split-flags": [shell, "-l", "-c", script],
        "bad-executable": [None, flag, script],
        "bad-option": [shell, 1, script],
        "bad-script": [shell, flag, None],
        "nul-executable": [shell + "\0", flag, script],
        "nul-option": [shell, flag + "\0", script],
        "nul-script": [shell, flag, script + "\0"],
        "blank-script": [shell, flag, " \t"],
        "different-script": [shell, flag, "echo nope"],
        "view": ["gh", "pr", "view"],
        "api": ["gh", "api", "repos/orchard/bench/pulls", "-XPOST"],
        "blank-direct": [" ", "pr", "create"],
        "nul-direct": ["gh", "pr", "create\0"],
        "bad-direct": ["gh", "pr", 1],
        "empty": [],
        "null": None,
        "freeform": script,
    }
    cases = {"matching": ([_pull_item(PULL_URL + "\n", command=matching)], [PULL_URL])}
    cases.update({sid: ([_pull_item(command=command)], []) for sid, command in invalid.items()})
    cases["missing"] = ([item("CommandExecution", 2, exit_code=0, aggregated_output=PULL_URL)], [])

    with mock.patch.object(codex, "_command", return_value=decoy) as normalize:
        _check_pull_logs(cases)
    normalize.assert_has_calls(
        [mock.call(record["payload"]["item"]) for records, _ in cases.values() for record in records],
        any_order=True,
    )


def test_studio_pull_evidence():
    for command in (CREATE, SHELL_CREATE):
        _check_pull_evidence(command)


def _check_pull_evidence(command):
    exits = ("exit_code", "exitCode")
    outputs = ("aggregated_output", "aggregatedOutput")

    def completed(**fields):
        return item("CommandExecution", 2, id="same", **fields)

    cases = {}

    def add(name, fields, expected=()):
        cases[name] = ([completed(command=command, **fields)], list(expected))

    for exit_key in exits:
        for output_key in outputs:
            for ending in ("", "\n", "\r\n"):
                add(f"valid-{exit_key}-{output_key}-{ending!r}", {exit_key: 0, output_key: PULL_URL + ending}, [PULL_URL])
    add("duplicate-aliases", dict.fromkeys(exits, 0) | dict.fromkeys(outputs, PULL_URL + "\r\n"), [PULL_URL])
    add("missing-exit", {outputs[0]: PULL_URL})
    add("missing-output", {exits[0]: 0})
    for i, bad in enumerate((False, True, 0.0, None, "", "0", -1, 1, [], {})):
        add(f"bad-exit-{i}", {exits[0]: bad, outputs[0]: PULL_URL})
        for direction, values in enumerate(((bad, 0), (0, bad))):
            add(f"exit-conflict-{i}-{direction}", dict(zip(exits, values)) | {outputs[0]: PULL_URL})
    for i, bad in enumerate((None, "", 42, False, [], {}, PULL_URL + "\n", "https://github.com/orchard/bench/pull/43")):
        for direction, values in enumerate(((bad, PULL_URL), (PULL_URL, bad))):
            add(f"output-conflict-{i}-{direction}", {exits[0]: 0} | dict(zip(outputs, values)))

    prefix = "https://github.com/"
    valid = ("O/r/pull/1", "Orchard-Lab/Bench_v2.x/pull/42", f'{"a" * 39}/{"B" * 100}/pull/{"9" * 19}')
    for i, suffix in enumerate(valid):
        add(f"valid-path-{i}", {exits[0]: 0, outputs[0]: prefix + suffix}, [prefix + suffix])
    invalid = (f'{"a" * 40}/b/pull/1', f'a/{"b" * 101}/pull/1', f'a/b/pull/{"9" * 20}',
               "/b/pull/1", "a//pull/1", "a/./pull/1", "a/../pull/1", "-a/b/pull/1",
               "a-/b/pull/1", "a--b/c/pull/1", "é/b/pull/1", "a/b/pull/１", "a/b/pull/0",
               "a/b/pull/01", "a/%62/pull/1", "a/b/pull/1?x=y", "a/b/pull/1#fragment", "a/b/pull/1/")
    decorated = [prefix + suffix for suffix in invalid]
    decorated += [PULL_URL.replace("github.com", host) for host in
                  ("github.com.example", "githubXcom", "github.com:443", "user@github.com", "GitHub.com")]
    decorated += [PULL_URL.replace("https:", "http:"), "\x1b[0m" + PULL_URL, " " + PULL_URL,
                  PULL_URL + " ", PULL_URL + "\r", PULL_URL + "\n\n", PULL_URL + "\r\n\r\n",
                  "Created " + PULL_URL, '{"url":"' + PULL_URL + '"}', PULL_URL + "\n" + PULL_URL]
    for i, value in enumerate(decorated):
        add(f"decorated-{i}", {exits[0]: 0, outputs[0]: value})

    fields = {"command": command, "exit_code": 0, "aggregated_output": PULL_URL}
    for key in fields:
        first, second = completed(**{key: fields[key]}), completed(**{k: v for k, v in fields.items() if k != key})
        cases[f"split-{key}"] = ([first, second], [])
        cases[f"split-reversed-{key}"] = ([second, first], [])
    for i, record in enumerate((
        ri("item_completed", 2, item={"type": "CommandExecution", **fields}),
        ev("item_started", 2, item={"type": "CommandExecution", **fields}),
        item("FileChange", 2, **fields), item("McpToolCall", 2, **fields),
        ri("custom_tool_call_output", 2, call_id="same", output=PULL_URL),
    )):
        cases[f"wrong-item-{i}"] = ([record], [])

    _check_pull_logs(cases)

    at_limit = PULL_URL.ljust(20_000, "x")
    over_limit = at_limit + "x"
    cases = {"neighbor": ([_pull_item(command=command)], [PULL_URL])}
    for size, value in ((20_000, at_limit), (20_001, over_limit), (1_000_000, PULL_URL.ljust(1_000_000, "x"))):
        cases[f"length-{size}"] = ([_pull_item(value, command=command)], [])
    for direction, values in enumerate(((PULL_URL, over_limit), (over_limit, PULL_URL))):
        fields = dict(zip(outputs, values))
        cases[f"oversized-alias-{direction}"] = ([completed(command=command, exit_code=0, **fields)], [])
    with mock.patch.object(codex, "STUDIO_PULL", wraps=codex.STUDIO_PULL) as pattern:
        _check_pull_logs(cases)
    assert pattern.fullmatch.call_count == 2
    assert {args[0] for args, _ in pattern.fullmatch.call_args_list} == {PULL_URL, at_limit}


def test_studio_receipt_tokenization():
    script = SHELL_CREATE[2].ljust(200_000)
    argv = ["/bin/zsh", "-lc", script]

    def completed(**fields):
        return item("CommandExecution", 2, id="same", command=argv, **fields)

    oversized = PULL_URL.ljust(20_001, "x")
    rejected = [
        completed(exit_code=1, aggregated_output=PULL_URL),
        completed(exit_code=False, aggregated_output=PULL_URL),
        completed(aggregated_output=PULL_URL),
        completed(exit_code=0, exitCode=1, aggregated_output=PULL_URL),
        completed(exit_code=0, exitCode=False, aggregated_output=PULL_URL),
        completed(exit_code=0),
        completed(exit_code=0, aggregated_output=42),
        completed(exit_code=0, aggregated_output=PULL_URL, aggregatedOutput=PULL_URL[:-2] + "43"),
        completed(exit_code=0, aggregated_output=PULL_URL + "\n", aggregatedOutput=PULL_URL + "\r\n"),
        completed(exit_code=0, aggregated_output=oversized, aggregatedOutput=PULL_URL),
        completed(exit_code=0, aggregated_output=PULL_URL, aggregatedOutput=oversized),
        completed(exit_code=0, aggregated_output="Created " + PULL_URL),
    ]
    assert sum(len(json.dumps(record)) + 1 for record in rejected) < agents.CAP - codex.HEAD
    cases = {"failed-wrappers": (rejected, [])}
    for i, fragment in enumerate((
        item("CommandExecution", 2, id="same", exit_code=0),
        item("CommandExecution", 2, id="same", aggregated_output=PULL_URL),
        ri("custom_tool_call_output", 2, call_id="same", output=PULL_URL),
    )):
        cases[f"failed-then-fragment-{i}"] = ([rejected[0], fragment], [])
        cases[f"fragment-then-failed-{i}"] = ([fragment, rejected[0]], [])

    with mock.patch.object(codex.shell, "CREATION_TOKEN", wraps=codex.shell.CREATION_TOKEN) as spy:
        _check_pull_logs(cases)
        assert spy.match.call_count == 0, ("early-tokenization", spy.match.call_count)

        canonical = PULL_URL + "\n"
        valid = completed(exit_code=0, exitCode=0, aggregated_output=canonical, aggregatedOutput=canonical)
        _check_pull_logs({"valid-wrapper": ([valid], [PULL_URL])})
        assert [args[1] for args, _ in spy.match.call_args_list] == [0, 5, 8, 15]

        _check_pull_logs({
            "valid-direct": ([_pull_item()], [PULL_URL]),
            "overlong-wrapper": ([_pull_item(command=["/bin/zsh", "-lc", script + " "])], []),
        })
        assert spy.match.call_count == 4

    class OversizedOutput(str):
        def __eq__(self, other):
            raise AssertionError("oversized output compared")

        __ne__ = __eq__

    record = completed(exit_code=0, aggregated_output=OversizedOutput(oversized),
                       aggregatedOutput=OversizedOutput(oversized))
    with mock.patch.object(codex, "STUDIO_PULL", wraps=codex.STUDIO_PULL) as pattern:
        assert codex._receipt(record["payload"]["item"]) is None
        pattern.fullmatch.assert_not_called()


def test_studio_pull_order():
    import test_codex as x
    from test_codex_daily import daily_home, measurement, studio

    now = BASE + 10
    base = PULL_URL.rsplit("/", 1)[0] + "/"
    accepted = [_pull_item(base + str(n)) for n in (1, 2, 3, 4, 5, 6, 7, 8, 6)]
    mixed = accepted[:-2] + [_pull_item(base + str(n), command=SHELL_CREATE) for n in (8, 6)]
    rejected = [_pull_item(base + str(n), command=CREATE + ["--dry-run"]) for n in range(91, 96)]
    newer = [item("FileChange", 3, changes=[{"path": f"src/n{i}.py"}]) for i in range(10)]
    newer.append(item("CommandExecution", 4, command=["pytest"], exit_code=1))
    dense = [_pull_item(PULL_URL, command=CREATE + ["--web"])] * 3000

    def full():
        return codex.read(now)

    def room():
        return codex.read(now, studio=True)

    def lightweight():
        return by_id(codex.sessions(now))

    for model in ("new-unlisted-model", "gpt-6.2-astra"):
        for first in (room, full, lightweight):
            for blocks, full_order in (
                (accepted + rejected, [95, 94, 93, 92, 91]),
                (rejected + accepted, [6, 8, 7, 5, 4]),
                (mixed + rejected, [95, 94, 93, 92, 91]),
                (rejected + mixed, [6, 8, 7, 5, 4]),
            ):
                with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home, inert_reader(), \
                        mock.patch.object(agents, "repository", return_value=None), \
                        mock.patch.object(agents, "project", return_value=None):
                    records = running(*blocks, *newer, model=model)
                    path = write_log(home, "ordered", records, now)
                    size = path.stat().st_size
                    with x.count_reads() as reads:
                        rows = first()
                        room_rows = rows if first is room else room()
                        expected = [base + str(n) for n in (6, 8, 7, 5, 4)]
                        _assert_studio_pulls(room_rows, "ordered", expected)
                        assert (rows if first is full else full())["ordered"][0]["pulls"] == [base + str(n) for n in full_order]
                        assert (rows if first is lightweight else lightweight())["ordered"]["pulls"] == []
                        room_rows["ordered"][0]["pulls"].clear()
                        with mock.patch.object(codex, "_parts", side_effect=AssertionError("unexpected log scan")):
                            _assert_studio_pulls(room(), "ordered", expected)
                        assert room_rows["ordered"][0]["trouble"]
                        assert sum(reads.values()) == size, reads

    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home, inert_reader():
        path = write_log(home, "dense", running(*accepted, *dense, *newer), now)
        assert path.stat().st_size < agents.CAP
        _assert_studio_pulls(room(), "dense", [base + str(n) for n in (6, 8, 7, 5, 4)])

    with daily_home() as home, inert_reader():
        noon = x.BASE
        write_log(home, "a", [_pull_item(), measurement(), ev(
            "token_count", 3, info={"last_token_usage": {"total_tokens": 25_000}, "model_context_window": 100_000},
            rate_limits={"limit_id": "codex", "primary": {
                "window_minutes": 300, "used_percent": 11, "resets_at": noon + 600}},
        )], noon)
        for _ in range(2):
            rows = studio()
            _assert_studio_pulls(rows, "a", [PULL_URL])
            assert rows["a"][0]["context"] == 0.25
            assert rows.tokens == {None: 9}
            assert rows.limits == {"hours": {"used": 11, "resets": noon + 600}}
