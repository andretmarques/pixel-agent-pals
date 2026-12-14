"""Checks for reading Codex's session logs into agents. Run with the others: python3 tests/test_agents.py"""
import contextlib, io, json, os, tempfile, time
import socket, stat, subprocess
from copy import deepcopy
from pathlib import Path
from unittest import mock

import agents, codex
from test_agents import call as claude_call
from test_agents import make_repo, slowdown, text, transcript, use_root, within

BASE = 1_790_000_000  # record times are fixed; a log's change time is set with os.utime
ESC = 'tools.exec({cmd: "mkdir build", sandbox_permissions:"require_escalated", justification:"Allow mkdir in /srv/shared/secret/build?"})'
PLAIN = 'tools.exec({cmd: "ls", sandbox_permissions:"use_default"})'


def iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(BASE + t)) + ".000Z"


def rec(kind, t, **payload):
    return {"timestamp": iso(t), "type": kind, "payload": payload}


def ev(kind, t, **k):
    return rec("event_msg", t, type=kind, **k)


def ri(kind, t, **k):
    return rec("response_item", t, type=kind, **k)


def ctx(model="gpt-6.2-sol", effort="high", t=1):
    return rec("turn_context", t, model=model, effort=effort, cwd="/x/app")


def item(kind, t, **k):
    return ev("item_completed", t, item={"type": kind, **k})


def asked(words, t=1):
    return item("UserMessage", t, content=[{"type": "text", "text": words}])


def call(t, cid, args):
    return ri("custom_tool_call", t, name="exec", call_id=cid, input=args)


def output(t, cid):
    return ri("custom_tool_call_output", t, call_id=cid, output="o" * 2000)


def running(*more, model="gpt-6.2-sol"):
    return [ev("task_started", 0), ctx(model), asked("Please fix the login page."), *more]


def write_log(home, sid, records, mtime=None, meta=None):
    path = home / "sessions/2026/12/13" / f"rollout-2026-12-13T10-00-00-{sid}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    first = {"timestamp": iso(0), "type": "session_meta", "payload": {"id": sid, "cwd": "/x/app", "source": "vscode", "base_instructions": "MARKER-BASE", **(meta or {})}}
    path.write_text("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in [first, *records]))
    stamp = time.time() - 60 if mtime is None else mtime
    os.utime(path, (stamp, stamp))
    return path


@contextlib.contextmanager
def codex_home(tmp):
    home = Path(tmp) / "codex"
    home.mkdir(exist_ok=True)
    with mock.patch.dict(os.environ, {"CODEX_HOME": str(home)}):
        yield home


def by_id(found):
    return {a["id"]: a for a, _ in found}


def padding():
    return [ri("reasoning", 1, encrypted_content="x" * 1000) for _ in range(5)]  # more than a patched CAP of 2048 bytes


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
    for operand in ("pytest", "pytest -q"):
        rejected.extend(["bash", opt, operand] for opt in ("-nc", "-n", "-xc", "-bogusc", " -c "))
        rejected.extend((["bash", "-n", "-c", operand], ["bash -c", operand], ["other-sh", "-c", operand]))
        ignored.extend((["env", "bash", "-nc", operand], ["sh", "-c", "ls", operand],
                        ["sh", "-c", "true", operand]))
    for i, value in enumerate(rejected + ignored):
        cases[f"ignored-set-{i}"] = ([command(value)], False)
        cases[f"ignored-clear-{i}"] = ([wrapped, command(value, 0)], True)

    script = "  cat 'a b.txt' && pytest -q\n"
    wrappers = [[prefix + name, option, script, "ls"] for prefix in ("", "/bin/")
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
        mismatches = []
        for sid, (_, expected) in cases.items():
            state = expected_states.get(sid, "Working")
            for mode, row in (("sessions", sessions[sid]), ("full", full[sid][0]), ("studio", studio[sid][0])):
                if row["trouble"] is not expected or row["state"] != state:
                    mismatches.append((sid, mode, (state, expected), (row["state"], row["trouble"])))
        assert not mismatches, mismatches
        assert all(codex._command({"command": argv}) == script for argv in wrappers)
        assert all(codex._command({"command": argv}) == "" for argv in rejected)


def test_codex_states():
    now = time.time()
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home:
        write_log(home, "w", running(call(2, "c1", PLAIN), output(3, "c1"), item("CommandExecution", 4)), now - 10)
        write_log(home, "a", running(call(2, "c1", ESC), output(3, "c1"), call(4, "c2", ESC)), now - 20)
        write_log(home, "ans", running(call(2, "c1", ESC), output(3, "c1")), now - 30)
        write_log(home, "f", [*running(item("CommandExecution", 2)), ev("task_complete", 5)], now - 40)
        write_log(home, "ab", [*running(), ev("turn_aborted", 5)], now - 50)
        write_log(home, "sub", running(), now - 60, meta={"source": {"subagent": {"thread_spawn": {}}}})
        write_log(home, "fc", running(item("FileChange", 2)), now - 70)
        write_log(home, "mcp", running(item("McpToolCall", 2)), now - 80)
        write_log(home, "th", running(item("Reasoning", 2)), now - 90)
        write_log(home, "stale", running(), now - agents.HOME_SECONDS - 1)
        write_log(home, "edge", running(), now - agents.KEEP_SECONDS + 60)
        write_log(home, "old", running(), now - agents.KEEP_SECONDS - 1)
        found = codex.sessions(now)
        got = by_id(found)
        assert [a["id"] for a, _ in found] == ["w", "a", "ans", "f", "ab", "fc", "mcp", "th", "stale", "edge"]
        assert found[0][1] == "/x/app"
        assert (got["w"]["state"], got["w"]["activity"], got["w"]["done"]) == ("Working", "Running a command", False)
        assert got["a"]["state"] == "Needs you" and got["ans"]["state"] == "Working"
        assert (got["f"]["state"], got["f"]["activity"], got["f"]["done"]) == ("Idle", "", True)
        assert (got["ab"]["state"], got["ab"]["done"]) == ("Idle", False)
        assert (got["stale"]["state"], got["stale"]["activity"], got["stale"]["done"]) == ("Idle", "", False)
        assert [got[i]["activity"] for i in ("fc", "mcp", "th")] == ["Editing files", "Using a tool", "Thinking"]
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home, mock.patch.object(agents, "CAP", 2048):
        write_log(home, "long", [ev("task_started", 0), *padding()], now - 10)
        write_log(home, "longdone", [ev("task_started", 0), *padding(), ev("task_complete", 9)], now - 20)
        got = by_id(codex.sessions(now))
        assert got["long"]["state"] == "Working", "a turn older than the tail is still running"
        assert (got["longdone"]["state"], got["longdone"]["done"]) == ("Idle", True)


def test_codex_names_and_question():
    now = time.time()
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home:
        index = [{"id": "w", "thread_name": "Old"}, {"id": "w", "thread_name": "Fix login flow"}, {"id": "blank", "thread_name": "  "}]
        (home / "session_index.jsonl").write_text("".join(json.dumps(i) + "\n" for i in index))
        write_log(home, "w", running())
        write_log(home, "blank", running())
        write_log(home, "none", [ev("task_started", 0)])
        approval = ("Needs you", "Allow mkdir in build?")
        fallback = ("Needs you", "Waiting for your answer")
        working = ("Working", "Thinking")
        await_tools = ESC.replace("tools.exec", "await tools.exec_command").replace("cmd:", "command:")
        bare_object = ESC.removeprefix("tools.exec(")[:-1]
        cases = []

        def add(name, args, expected):
            cases.append((name, running(call(2, "c", args)), *expected))

        for name, args in {
            "q1": ESC,
            "bare-object": bare_object,
            "exec-command": await_tools.removeprefix("await tools."),
            "await-tools": await_tools,
            "const-await": ("const result = " + await_tools).replace(
                'command: "mkdir build"', 'timeout_ms: 2000, command: "mkdir build {a,b}"'),
            "text-await": "text(" + await_tools + ")",
            "nested-wrappers": "api.text(await proxy.wrap(" + await_tools + "))",
            "parenthesized": "tools.exec((" + bare_object + "))",
            "leading-comments": "\ufeff// before\u2028/* before */ " + ESC,
            "dotted-trivia": ESC.replace("tools.exec", "tools /* before dot */ . // after dot\n exec"),
            "key-comment": ESC.replace("cmd:", "cmd /* key */ :"),
            "trailing-line-comment": ESC + "; // after",
            "trailing-block-comment": ESC + "; /* after */",
            "escaped-key": ESC.replace("sandbox_permissions", r"sandbox_permissi\u006fns"),
            "static-template": ESC.replace('"', '`'),
            "grouped-literal": ESC.replace('"require_escalated"', '(( "require_escalated" ))'),
            "hex-and-unicode": ESC.replace("require_escalated", r"require_\x65scalat\u{65}d"),
            "line-continuation": ESC.replace("escalated", "esca\\\r\nlated"),
            "default-before": ESC.replace("sandbox_permissions:", 'sandbox_permissions:"use_default", sandbox_permissions:'),
            "spread": ESC.replace("{", "{...options, ", 1),
            "computed": ESC.replace("{", '{["unknown"]: 1, ', 1),
            "trailing-call-comma": ESC[:-1] + ",)",
            "trailing-object-comma": ESC[:-2] + ",})",
            # Accepted scanner limit: the backtick key still requests approval.
            "template-key": ESC.replace("sandbox_permissions:", "`sandbox_permissions`:"),
            "nested-last": ESC[:-2] + ', options:{sandbox_permissions:"use_default", justification:"Fake"}})',
            "reason-before": 'x({justification:"Allow mkdir in /srv/shared/secret/build?", sandbox_permissions:"require_escalated"})',
        }.items():
            add(name, args, approval)
        for name, key in {
            "unicode": "étiquette", "dollar": "$tag", "underscore": "_flag",
            "combining": "e\u0301", "letter-number": "Ⅲ", "zwnj": "a\u200c",
        }.items():
            add("key-" + name, ESC.replace("{", "{" + key + ": true, ", 1), approval)
        for name, member in {
            "optional-chain": "n:config?.options",
            "nested-shorthand": "options:{flag}",
            "shorthand": "flag",
            "postfix-division": "n:counter++ / 2",
            **{f"key-u{code:04x}": f"a{chr(code)}:1" for code in range(0x136C, 0x1372)},
        }.items():
            add(name, ESC.replace("{", "{" + member + ", ", 1), approval)
        numbers = ("0", "-2", ".5", "5.", "1e+3", "2.5e-2", "0xFF", "0o17", "0O17", "0b10", "30_000",
                   "1_000", "0x1_ff", "0b1_0", "0O1_7", "1.2_3e4_5", "10n", "0xA_Bn", "true", "false", "null")
        for i, number in enumerate(numbers):
            add(f"value-{i}-{number}", ESC.replace("{", "{n: " + number + ", ", 1), approval)
        for name, value in {
            "division": "2000 / 2",
            "grouped-division": "(2000 / (2 + 3))",
            "regex-brace": "/}/",
            "regex-class-and-escape": r"/[}/]\/x/g",
            "template-substitutions": '`a${f(`b${{x: /}/}.x}`)}c`',
            "nested-array": '[{sandbox_permissions:"use_default"}, fn({justification:"Fake"}, [1, 2,]),]',
            "deep-array": "[" * 2000 + "0" + "]" * 2000,
        }.items():
            add(name, ESC.replace("{", "{n: " + value + ", ", 1), approval)

        escaped = r'x({"sandbox_permissi\u006fns":"require_\u0065scalated",justification:"Say \u0022yes\u0022"})'
        add("q2", r'x({"sandbox_permissions":"require_escalated","justification":"Say \"yes\""})', ("Needs you", 'Say "yes"'))
        add("q3", r"x({sandbox_permissions:'require_escalated', justification:'It\'s read-only'})", ("Needs you", "It's read-only"))
        add("escaped", escaped, ("Needs you", 'Say "yes"'))
        add("nested-after", 'x({sandbox_permissions:"require_escalated", options:{}, justification:"Later"})', ("Needs you", "Later"))

        for name, members in {
            "q4": "",
            "regex-before": "pattern:/}/, ",
            "nested-before": 'options:{timeout_ms:2000, justification:"Fake"}, ',
            "empty-reason": 'justification:"", ',
            "dynamic-reason": 'justification:"a" + "b", ',
            "duplicate-reason": 'justification:"Fake", justification:null, ',
        }.items():
            add(name, 'x({' + members + 'sandbox_permissions:"require_escalated"})', fallback)

        for name, args in {
            "q5": 'x({my_sandbox_permissions:"require_escalated", justification:"No"})',
            "q6": PLAIN,
            "quoted": """x({cmd:'echo sandbox_permissions:"require_escalated"'})""",
            "quoted-call": json.dumps(ESC),
            "keyword-property-division": """x({n:stats.in / 2, cmd:"/a,sandbox_permissions:'require_escalated',//"})""",
            "keyword-property-regex": 'x({n: config?.options.return / /a,sandbox_permissions:"require_escalated",b/.source.length, cmd:"ls"})',
            "regex": 'x({pattern: /a,sandbox_permissions:"require_escalated",b/, cmd: "ls"})',
            "regex-typeof": 'x({pattern: typeof /a,sandbox_permissions:"require_escalated",b/, cmd: "ls"})',
            "regex-await": 'x({pattern: await /a,sandbox_permissions:"require_escalated",b/, cmd: "ls"})',
            "nested": 'x({options:{sandbox_permissions:"require_escalated"}})',
            "template": 'x({cmd:`{sandbox_permissions:"require_escalated"}`})',
            "interpolation": 'x({cmd:`${`,sandbox_permissions:"require_escalated",x:`}`})',
            "interpolated-permission": 'x({sandbox_permissions:`require_${"escalated"}`})',
            "duplicate": 'x({sandbox_permissions:"require_escalated", sandbox_permissions: defaults.ordinary})',
            "duplicate-default": 'x({sandbox_permissions:"require_escalated", sandbox_permissions:"use_default"})',
            "comment": 'x({/* sandbox_permissions:"require_escalated", */ cmd:"ls"})',
            "concatenation": 'x({sandbox_permissions:"require_" + "escalated"})',
            "duplicate-shorthand": ESC[:-2] + ", sandbox_permissions})",
            "line-comment": 'x({// sandbox_permissions:"require_escalated",\n cmd:"ls"})',
            "second-call": ESC + "; " + PLAIN,
        }.items():
            add(name, args, working)
        # Accepted scanner limits for regex context and repeated commas.
        for keyword, control in (("if", "if (a)"), ("while", "while (a)"), ("for", "for (;;)")):
            args = 'x({n: function(){ CONTROL /}/.test(b) }, sandbox_permissions:"require_escalated", justification:"J"})'
            add(f"limit-regex-after-{keyword}", args.replace("CONTROL", control), working)
        add("limit-regex-after-number-dot", 'x({n:1. in /a,sandbox_permissions:"require_escalated",b/})', fallback)
        add("limit-double-comma", 'x({sandbox_permissions:"require_escalated",,})', fallback)
        for name, records in {
            "answered": [call(2, "c", escaped), output(3, "c")],
            "await-answered": [call(2, "c", await_tools), output(3, "c")],
            "newer": [call(2, "c", escaped), call(3, "d", PLAIN)],
            "newer-answered": [call(2, "c", escaped), call(3, "d", ESC), output(4, "d")],
        }.items():
            cases.append((name, running(*records), *working))

        for name, records, _, _ in cases:
            write_log(home, name, records)
        write_log(home, "astra", running(model="gpt-6.2-astra"))
        write_log(home, "nomodel", [ev("task_started", 0), asked("Hi")])
        write_log(home, "fin", [*running(), ev("task_complete", 7)])
        bare = write_log(home, "bare", [])
        got = by_id(codex.sessions(now))
        assert got["w"]["name"] == "Fix login flow" and got["blank"]["name"] == "Fix the login page."
        assert got["none"]["name"] == "Unnamed agent"
        rows = codex.read(now)
        for name, _, state, activity in cases:
            for a in (got[name], rows[name][0], codex.detail(name, rows)):
                assert (a["state"], a["activity"]) == (state, activity), name
        assert got["astra"]["model"] == "gpt-6.2-astra" and got["nomodel"]["model"] == "Unknown model"
        assert got["q1"]["since"] == float(agents._when(call(2, "c", ESC)))
        assert got["fin"]["since"] == float(agents._when(ev("task_complete", 7)))
        assert got["bare"]["since"] == bare.stat().st_mtime
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home, mock.patch.object(agents, "CAP", 2048):
        write_log(home, "head", [ev("task_started", 0), ctx("gpt-6-terra"), *padding()])
        assert by_id(codex.sessions(now))["head"]["model"] == "gpt-6-terra", "the model is read from the log's start when the tail has none"


def claude_description(tmp, now, **fields):
    root = use_root(tmp)
    transcript(root, "-x-app", "s1", [{**text("done"), "effort": "high"}])
    (root / "sessions" / "s1.json").write_text(json.dumps({"sessionId": "s1", "statusUpdatedAt": 1000000}))
    log = agents.transcript("s1")
    return agents.describe({"sessionId": "s1", "status": "busy", "pid": 1}, now, agents.session_info(), log,
                           {**agents.digest(log), **fields})


def test_codex_shape_and_family():
    now = time.time()
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home:
        d = claude_description(tmp, now)
        assert d["since"] == 1000.0 and d["effort"] == "high"
        assert all(d[k] is None for k in ("context", "progress", "link", "lead", "team"))
        write_log(home, "w", running(), now - 10)
        write_log(home, "a", running(call(2, "c", ESC)), now - 20)
        write_log(home, "f", [*running(), ev("task_complete", 5)], now - 30)
        found = codex.sessions(now)
        assert len(found) == 3
        for c, _ in found:
            assert c["action"] == "codex"
            assert set(c) == set(d), set(c) ^ set(d)
            for k in d:
                assert type(c[k]) is type(d[k]) or (c[k] is None and d[k] is None), (k, c[k], d[k])
    table = {"gpt-6.2-astra": "codex-astra", "gpt-6.2-sol": "codex-sol", "gpt-6-terra": "codex-terra", "gpt-6-luna": "codex-luna", "GPT-6-Luna": "codex-luna",
             "gpt-6.2": "codex", "gpt-solar": "codex", "consolidated": "codex", None: "codex"}
    assert {m: codex.family(m) for m in table} == table
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home:
        for i, m in enumerate(table):
            write_log(home, f"m{i}", running(model=m) if m else [ev("task_started", 0)])
        got = by_id(codex.sessions(now))
        assert [got[f"m{i}"]["family"] for i in range(len(table))] == list(table.values())
        rows = codex.read(now)
        for i, (model, expected) in enumerate(zip(table, (
            "Codex Astra 6.2", "Codex Sol 6.2", "Codex Terra 6", "Codex Luna 6", "Codex Luna 6",
            "Codex", "Codex", "Codex", "Codex",
        ))):
            a = rows[f"m{i}"][0]
            assert (a["model"], a["family"]) == (expected, table[model])
            assert got[f"m{i}"]["model"] == (model or "Unknown model")
        write_log(home, "tier", running(model="astra"), now)
        assert codex.read(now)["tier"][0]["model"] == "Codex Astra"


def spawned(parent, name):
    return {"source": {"subagent": {"thread_spawn": {"parent_thread_id": parent, "agent_nickname": name}}}}


def test_codex_helpers():
    now = time.time()
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home:
        root = write_log(home, "r", running(), now)
        write_log(home, "other", running(), now - 1)
        write_log(home, "bee", running(ctx("gpt-6-terra", "low", 3)), now - 120, spawned("r", "Bee"))
        fin = write_log(home, "fin", running(), now - 10, spawned("r", "Fin"))
        old = fin.with_name(fin.name.replace("T10-", "T09-"))
        old.write_text(fin.read_text().replace('"r"', '"other"').replace("Fin", "Old"))
        os.utime(old, (now - 20, now - 20))
        write_log(home, "stale", running(), now - 121, spawned("r", "Expired"))
        write_log(home, "pip", [ctx("astra", "medium"), *padding()], now - 20, spawned("stale", "Pip"))
        write_log(home, "cycle", running(), now, spawned("loop", "Cycle"))
        write_log(home, "loop", running(), now, spawned("cycle", "Loop"))
        write_log(home, "orphan", running(), now, spawned("missing", "Orphan"))
        write_log(home, "broken", running(), now, spawned([], "Broken"))
        with mock.patch.object(agents, "CAP", 2048):
            rows = codex.read(now)
            assert list(rows) == ["r", "other"]
            assert rows["other"][0]["subagents"] == []
            helpers = rows["r"][0]["subagents"]
            assert helpers == [
                dict(id="bee", name="Bee", family="codex-terra", model="Codex Terra 6", effort="low", state="Working"),
                dict(id="fin", name="Fin", family="codex-sol", model="Codex Sol 6.2", effort="high", state="Working"),
                dict(id="pip", name="Pip", family="codex-astra", model="Codex Astra", effort="medium", state="Working"),
            ]
            _, root_facts = codex._cache[root]
            _, helper_facts = codex._cache[fin]
            assert (root_facts.sid, root_facts.asked) == ("r", "Fix the login page.")
            assert (helper_facts.sid, helper_facts.parent, helper_facts.nickname) == ("fin", "r", "Fin")
            assert list(by_id(codex.sessions(now))) == ["r", "other"]
            assert all(a["subagents"] == [] for a, _ in codex.sessions(now))
            assert [h["name"] for h in codex.read(now + 1)["r"][0]["subagents"]] == ["Fin", "Pip"]
            assert [h["name"] for h in rows["r"][0]["subagents"]] == ["Bee", "Fin", "Pip"]


def test_codex_thread_link():
    now = int(time.time())
    u = "019abcd0-1234-7123-89ab-0123456789ab"
    v4 = "72cdef01-2345-4678-abcd-0123456789ab"
    index = "019abcd0-1234-7123-89ab-0123456789ac"
    child = "019abcd0-1234-7123-89ab-0123456789ad"
    duplicate = "019abcd0-1234-7123-89ab-0123456789ae"
    malformed_spawn = "019abcd0-1234-7123-89ab-0123456789af"
    broken = "019abcd0-1234-7123-89ab-0123456789b0"
    missing = "019abcd0-1234-7123-89ab-0123456789b1"
    nonstring = "019abcd0-1234-7123-89ab-0123456789b2"
    absent = "019abcd0-1234-7123-89ab-0123456789b3"
    invalid = ("", "demo-10", "00000000-0000-0000-0000-000000000000",
               "ffffffff-ffff-ffff-ffff-ffffffffffff", "019abcd0-1234-0123-89ab-0123456789ab",
               "019abcd0-1234-7123-c9ab-0123456789ab", u.upper(), u.replace("-", ""), "{" + u + "}",
               u + "\n", u + "/extra", u + "?extra", u + "#extra", u * 1000)
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home:
        write_log(home, "fixture", running(), now, {"id": u})
        write_log(home, "fixture-v4", running(), now, {"id": v4})
        (home / "session_index.jsonl").write_text(json.dumps({"id": index, "thread_name": "Index only"}) + "\n")
        for i, sid in enumerate(invalid):
            write_log(home, f"invalid-{i}", running(), now, {"id": sid})
        write_log(home, "helper", running(), now, {"id": child, **spawned(u, "Helper")})
        write_log(home, "duplicate-root", running(), now - 1, {"id": duplicate})
        write_log(home, "duplicate-helper", running(), now, {"id": duplicate, **spawned(u, "Newest")})
        write_log(home, "malformed-spawn", running(), now,
                  {"id": malformed_spawn, "source": {"subagent": {"thread_spawn": {}}}})
        for sid in (broken, missing, nonstring):
            log = write_log(home, sid, running(rec("turn_context", 2, cwd=f"/x/{sid}"),
                                               ev("task_complete", 5, last_agent_message=sid)), now, {"cwd": f"/x/{sid}"})
            first, _, tail = log.read_text().partition("\n")
            meta = json.loads(first)
            if sid == broken:
                first = "{broken\n" + first
            elif sid == missing:
                del meta["payload"]["id"]
                first = json.dumps(meta)
            else:
                meta["payload"]["id"] = [sid]
                first = json.dumps(meta)
            log.write_text(first + "\n" + tail)
            os.utime(log, (now, now))

        for studio in (False, True):
            rows = codex.read(now, studio=studio)
            for sid in (u, v4):
                row = rows[sid][0]
                assert row["link"] is None and row["action"] == "codex"
                panel = codex.detail(sid, rows)
                assert panel["link"] == "codex://threads/" + sid, panel["link"]
                assert panel["action"] == "codex"
                assert row["link"] is None and row["action"] == "codex"
            assert {h["id"] for h in rows[u][0]["subagents"]} == {child, duplicate}
            assert all("link" not in h and "action" not in h for h in rows[u][0]["subagents"])
            assert set(rows) == {u, v4, *invalid}
            for sid in invalid:
                panel = codex.detail(sid, rows)
                assert panel["id"] == sid and panel["link"] is None and panel["action"] == "codex"
            for sid in (index, child, duplicate, malformed_spawn, broken, missing, nonstring, absent):
                assert codex.detail(sid, rows) is None, sid
            assert codex.detail(v4, {v4: rows[u]}) is None


def test_codex_panel():
    now = time.time()
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home:
        d = claude_description(tmp, now)
        url = "https://invented:MARKER-LOGIN@host.example/MARKER-PATH"
        message = f"Read {url} and /srv/MARKER-DIR/page.py." + " Invented text" * 60
        path = write_log(home, "panel", running(
            call(2, "c", ESC), *(item("CommandExecution", 3, command=f"echo {n}") for n in range(7)),
            ev("task_complete", 4, last_agent_message=message), ev("task_started", 5),
            item("McpToolCall", 6, tool="mcp__demo__find_files", output="MARKER-OUTPUT"),
            item("FileChange", 7, changes={"/srv/MARKER-DIR/page.py": {"diff": "MARKER-DIFF"}}),
            item("CommandExecution", 8, command=f"curl {url}", aggregated_output="MARKER-OUTPUT"),
            ev("item_completed", 9, item=[]), item("Other", 10, text="MARKER-OTHER"),
            ev("task_complete", 11, last_agent_message=[]), ev("task_complete", 12, last_agent_message=" "),
            ev("task_started", 13),
        ), now)
        write_log(home, "empty", running(item("Other", 2)), now)
        write_log(home, "fallback", running(item("FileChange", 2, changes=[{}, {"path": "/srv/demo/main.py"}]),
                                           item("McpToolCall", 3, tool=[]), item("CommandExecution", 4)), now)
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
        panel = codex.detail("panel", rows)
        assert set(panel) == set(d) | {"steps", "message"}
        assert panel["steps"] == ["curl host.example", "Editing page.py", "Using find files",
                                  "echo 6", "echo 5", "echo 4", "echo 3", "echo 2"]
        assert len(panel["message"]) == 600 and "host.example" in panel["message"]
        assert "MARKER" not in json.dumps(panel)
        assert panel["state"] == "Working"
        assert codex.detail("fallback", rows)["steps"] == ["Running a command", "Using a tool", "Editing main.py"]
        empty = codex.detail("empty", rows)
        assert (empty["steps"], empty["message"]) == ([], None)
        assert codex.detail("missing", rows) is None
        path.unlink()
        assert codex.detail("panel", codex.read(now)) is None
        assert codex.detail("panel", rows) == panel
        steps = codex.detail("argv-steps", rows)["steps"]
        assert steps[:2] == ["python3 -m pytest", "pytest -q"], steps
        assert steps[2:4] == ["curl host.example", "printf hello; world!"], steps
        assert len(steps[4]) == 60 and steps[4].endswith("…"), steps
        assert steps[5:] == ["Running a command", "echo 7", "echo 6"], steps


def test_visible_codex_message():
    def reply(t, words, **fields):
        return ri("message", t, role="assistant", content=[{"type": "output_text", "text": words}], **fields)

    now = time.time()
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home:
        write_log(home, "root", running(
            ev("task_complete", 2, last_agent_message="Older completion."), ev("task_started", 3),
            reply(4, "Newest visible update.", phase="commentary"), ev("task_started", 5),
        ), now)
        for i, phase in enumerate(({}, {"phase": None}, {"phase": "legacy"}, {"phase": "final_answer"})):
            write_log(home, f"phase-{i}", running(reply(2, "Visible.", **phase)), now)
        write_log(home, "later", running(
            reply(5, "Earlier in file."), ev("task_complete", 4, last_agent_message="Later in file."),
            reply(6, " ", phase="commentary"), reply(7, [], phase="final_answer"),
            reply(8, "Hidden.", phase=["commentary"]), reply(9, "Hidden.", phase="private"),
        ), now)
        write_log(home, "empty", running(reply(2, "Hidden.", phase="unknown")), now)
        write_log(home, "parts", running(ri("message", 2, role="assistant", content=[
            {"type": "output_text", "text": "Read &amp; check​."}, None,
            {"type": "input_text", "text": "MARKER-INPUT"}, {"type": "output_text", "text": {}},
            {"type": "output_text", "text": "See https://demo:MARKER-LOGIN@host.example/MARKER-PATH and /srv/MARKER-DIR/page.py."},
        ])), now)
        for size in (599, 600, 601):
            write_log(home, str(size), running(reply(2, "x" * size)), now)
        write_log(home, "prefix", running(
            reply(2, "Fallback."), reply(3, " " * codex.PREFIX + "Beyond the prefix."),
        ), now)
        markup = ("```\n```", "**", "```python\n \n```", "~~~text\n\n~~~", "# \n## ", "**" * 300 + "Beyond the panel cap.")
        markup += ("**" * 299 + "\r\nX",)
        for end in ("\n", "\r\n", "\r", "\u2028", "\u2029"):
            markup += ("**" + end + "# **", "~~~text" + end + "~~~")
        for i, blank in enumerate(markup):
            write_log(home, f"markup-{i}", running(
                ev("task_complete", 2, last_agent_message="Still readable."), reply(3, blank, phase="commentary"),
            ), now)
        write_log(home, "markup-only", running(ev("task_complete", 2, last_agent_message="&#96;&#96;&#96;\n```")), now)
        formatted = "# Result\r\n```python\rprint(1)\u2028```\u2029**Done.**"
        write_log(home, "formatted", running(ev("task_complete", 2, last_agent_message=formatted)), now)
        write_log(home, "emoji", running(reply(2, "**✅**")), now)
        rows = codex.read(now)
        assert codex.detail("root", rows)["message"] == "Newest visible update."
        for i in range(4):
            assert codex.detail(f"phase-{i}", rows)["message"] == "Visible."
        assert codex.detail("later", rows)["message"] == "Later in file."
        assert codex.detail("empty", rows)["message"] is None
        parts = codex.detail("parts", rows)["message"]
        assert parts.startswith("Read & check.\nSee ") and "host.example" in parts and "page.py" in parts
        assert "MARKER" not in parts
        for size in (599, 600, 601):
            assert codex.detail(str(size), rows)["message"] == "x" * min(size, 600)
        assert codex.detail("prefix", rows)["message"] == "Fallback."
        for messages in (rows, codex.read(now, studio=True)):
            for i, blank in enumerate(markup):
                assert codex.detail(f"markup-{i}", messages)["message"] == "Still readable.", repr(blank)
            assert codex.detail("markup-only", messages)["message"] is None
            assert codex.detail("formatted", messages)["message"] == formatted
            assert codex.detail("emoji", messages)["message"] == "**✅**"


def test_codex_context_and_pulls():
    def count(used, window):
        return ev("token_count", 3, info={"last_token_usage": {"total_tokens": used}, "model_context_window": window,
                                         "total_token_usage": {"total_tokens": 99}})

    now = time.time()
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home:
        base = "https://github.com/orchard/bench/pull/"
        expected = [base + str(n) for n in range(6, 1, -1)]
        reply = text("done")
        reply["message"]["usage"] = {"input_tokens": 50_000}
        d = claude_description(tmp, now, turns=[reply], pulls=expected)
        invalid = [count(x, 100) for x in (True, float("nan"), float("inf"), 10 ** 400, -1, {})]
        invalid += [count(2, 0), count(2, True), ev("token_count", 3, info=[]),
                    ev("token_count", 3, info={"last_token_usage": [], "model_context_window": 100})]
        write_log(home, "main", running(
            count(25, 100), ev("task_started", 4), *invalid,
            *(item("CommandExecution", 5, command="gh pr create", aggregated_output=base + str(n)) for n in range(1, 7)),
            item("CommandExecution", 6, command="gh pr create", aggregatedOutput=base + "6 " + base + "88"),
            item("CommandExecution", 7, command="git status", aggregated_output=base + "99"),
            item("CommandExecution", 8, command="gh pr create", aggregated_output=" " * 20_000 + base + "77"),
        ), now)
        write_log(home, "zero", running(count(19, 100), count(0, 100)), now)
        write_log(home, "full", running(count(1000, 100)), now)
        write_log(home, "invalid", running(*invalid), now)
        commands = {
            10: "gh api repos/orchard/bench/pulls -X POST",
            11: "git status && gh pr create",
            12: "echo gh pr create",
            13: "printf '%s' 'line; gh pr create'",
            14: "echo 'gh api repos/orchard/bench/pulls -X POST'",
            15: "gh api repos/orchard/bench/pulls # -X POST",
            16: "gh api repos/orchard/bench/pulls --method GET -f title=draft",
            17: "cat <<'EOF'\ngh pr create\nEOF",
            18: "gh api repos/orchard/bench/pulls -H 'X-Demo: hi' --jq '-XPOST'",
            19: "gh api user -f 'note=repos/orchard/bench/pulls'",
            20: "gh api --method=POST '/repos/orchard/bench/pulls'",
            21: "true; # comment; gh pr create",
            22: "true || gh pr create",
            23: "gh pr create --help",
            24: "cat <<'EOF'\nexample\nEOF\ngh pr create",
            25: "gh pr cre\\\nate",
            26: "gh api repos/orchard/bench/pulls -Ftitle=x",
            27: "gh api repos/orchard/bench/pulls -ftitle=x",
        }
        for n, command in commands.items():
            write_log(home, f"pull-{n}", running(
                item("CommandExecution", 2, command=command, aggregated_output=base + str(n)),
            ), now)
        write_log(home, "unpaired", running(
            item("CommandExecution", 2, command="gh pr create", aggregated_output=""),
            item("CommandExecution", 3, command="git status", aggregated_output=base + "99"),
        ), now)
        endpoint = "repos/orchard/bench/pulls"
        api = ["gh", "api", endpoint]
        field = f"note={endpoint}"
        creates = [
            ["/usr/bin/gh", "pr", "create", "--title", "An orchard"],
            ["bash", "-c", "gh pr create"],
            ["bash", "-lc", commands[19]],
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
        panel = codex.detail("main", rows)
        assert panel["context"] == d["context"] == 0.25
        assert panel["pulls"] == d["pulls"] == expected
        assert codex.detail("zero", rows)["context"] == 0.0
        assert codex.detail("full", rows)["context"] == 1.0
        assert codex.detail("invalid", rows)["context"] is None
        for n, command in commands.items():
            panel = codex.detail(f"pull-{n}", rows)
            expected_pulls = [] if n in (18, 20, 25, 26, 27) else [base + str(n)]
            assert panel["pulls"] == expected_pulls, (command, panel["pulls"])
        for n, value in enumerate(creates + other):
            pulls = codex.detail(f"argv-pull-{n}", rows)["pulls"]
            assert pulls == ([base + "42"] if n < len(creates) else []), (value, pulls)
        assert codex.detail("argv-unpaired", rows)["pulls"] == []
        assert codex.detail("unpaired", rows)["pulls"] == []
        legacy = by_id(codex.sessions(now))["main"]
        assert (legacy["context"], legacy["pulls"]) == (None, [])


def test_codex_projects():
    now = time.time()
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home:
        root = use_root(tmp)
        a, b = make_repo(root, "A"), make_repo(root, "B")
        context = rec("turn_context", 1, cwd=str(a), model="gpt-6.2-sol")
        body = [ev("task_started", 0), context]
        a_log = write_log(home, "a", [*body, item("FileChange", 2, changes=[{"path": "../B/page.py"}]),
                              item("CommandExecution", 3, command=f"cat '{b}/page.py'"),
                              item("CommandExecution", 4, cwd=str(b), command="ls", aggregated_output=str(a))], now)
        calls = [
            claude_call("Edit", "1", file_path=str(b / "page.py")),
            claude_call("Bash", "2", command=f"cat '{b}/page.py'"),
            claude_call("Bash", "3", cwd=str(b), command="ls"),
        ]
        transcript(root, "-invented-A", "votes", [{**c, "cwd": str(a)} for c in calls])
        log = agents.transcript("votes")
        with mock.patch.object(agents, "repository", wraps=agents.repository) as lookup:
            assert list(by_id(codex.sessions(now))) == ["a"]
            lookup.assert_not_called()
        rows = codex.read(now)
        _, cwd, projects, _, _ = rows["a"]
        assert cwd == str(a)
        assert projects == agents.recent_projects(log) == [["B"], ["B"], ["B"]]
        assert not {"cwd", "projects"} & codex.detail("a", rows).keys()
        a_log.unlink()

        spaced = make_repo(root, "A B")
        private = make_repo(home, "private")
        for sid, value, expected in (
            ("absolute", ["cat", str(spaced / "page.py")], [["A B"]]),
            ("tilde", ["cat", "~/A B/page.py"], [["A B"]]),
            ("private", ["cat", str(private / "page.py")], []),
            ("rejected", ["bash", "-nc", f"cat '{spaced}/page.py'"], []),
            ("positional", ["bash", "-c", "true", str(spaced / "page.py")], []),
        ):
            path = write_log(home, sid, running(item("CommandExecution", 2, command=value)), now)
            with mock.patch.dict(os.environ, {"HOME": str(root)}), \
                    mock.patch.object(agents, "repository", wraps=agents.repository) as lookup, inert_reader():
                projects = codex.read(now)[sid][2]
            assert projects == expected, (sid, projects)
            if expected:
                lookup.assert_called_once_with(os.path.realpath(spaced / "page.py"))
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

        write_log(home, "many", [*body, *(item("FileChange", n, changes={f"{root}/unused-{n}-{i}": {} for i in range(35)})
                                         for n in range(100)),
                                 item("FileChange", 101, changes=[[], {"path": "/broken/\x00file"},
                                       {"path": "/broken/\udc80"}, {"path": "~\ud800"}, {"path": str(home / "x")}, {"path": str(b / "page.py")},
                                       {"path": str(b / "other.py")}, {"path": str(a / "test.py")}])], now)
        write_log(home, "old", [*body, item("FileChange", 2, changes={str(b / "old.py"): {}}),
                               *[item("FileChange", 3, changes=[]) for _ in range(agents.LOOK_BACK)]], now)
        with mock.patch.object(agents, "repository", wraps=agents.repository) as lookup:
            rows = codex.read(now)
        assert rows["many"][2] == [["B", "A"]]
        assert rows["old"][2] == []
        paths = {c.args[0] for c in lookup.call_args_list}
        assert len(paths) <= agents.LOOKUPS
        unused = [Path(p).name for p in paths if Path(p).name.startswith("unused-")]
        assert unused and all(int(name.rsplit("-", 1)[1]) < agents.PATHS for name in unused)
        assert not any(str(home) in p or "broken" in p for p in paths)


def test_codex_project_lookup_budget():
    now = time.time()
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home:
        root = use_root(tmp)
        a, b = make_repo(root, "A"), make_repo(root, "B")
        context = rec("turn_context", 1, cwd=str(a))
        invalid = [item("FileChange", 3, changes={f"/broken/\x00{i}": {}}) for i in range(agents.LOOKUPS)]
        valid = item("FileChange", 2, changes={str(b / "page.py"): {}})
        write_log(home, "budget", [ev("task_started", 0), context, valid, *invalid], now)
        projects = codex.read(now)["budget"][2]
        assert projects == [["B"]], projects


def test_codex_project_lookback():
    now = time.time()
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home:
        root = use_root(tmp)
        a, b = make_repo(root, "A"), make_repo(root, "B")
        body = [ev("task_started", 0), rec("turn_context", 1, cwd=str(a)),
                item("FileChange", 2, changes={str(b / "page.py"): {}})]
        mcp = [item("McpToolCall", 3, tool="mcp__demo__list") for _ in range(agents.LOOK_BACK)]
        write_log(home, "edge", [*body, *mcp[:-1]], now)
        write_log(home, "older", [*body, *mcp], now)
        rows = codex.read(now)
        assert rows["edge"][2] == [["B"]]
        assert rows["older"][2] == [], rows["older"][2]


def test_codex_reads_only_its_files():
    now = time.time()
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home:
        (home / "config.toml").write_text("MARKER-CONFIG")
        (home / "auth.json").write_text('{"token":"MARKER-AUTH"}')
        (home / "archived_sessions").mkdir()
        arch = write_log(Path(tmp) / "elsewhere", "arch", running())
        arch.rename(home / "archived_sessions" / arch.name)
        outside = write_log(Path(tmp) / "outside", "link", running())
        (home / "sessions/2026/12/13").mkdir(parents=True)
        (home / "sessions/2026/12/13" / outside.name).symlink_to(outside)
        write_log(home, "ok", running(ri("reasoning", 2, encrypted_content="MARKER-REASON"), call(3, "c", PLAIN), output(4, "c"),
                                      item("CommandExecution", 5, aggregated_output="MARKER-OUTPUT"), item("AgentMessage", 6, text="MARKER-AGENT")),
                  meta={"creator_account_id": "MARKER-ACCOUNT", "creator_user_id": "MARKER-USER"})
        opened, real = [], io.open

        def spy(file, *a, **k):
            if isinstance(file, (str, Path)):
                opened.append(os.path.realpath(file))
            return real(file, *a, **k)
        with mock.patch("builtins.open", spy), mock.patch("io.open", spy):
            found = codex.sessions(now)
        inside = os.path.realpath(home / "sessions") + os.sep
        assert any(p.startswith(inside) for p in opened), "the spy saw the logs"
        assert all(p.startswith(inside) or p == os.path.realpath(home / "session_index.jsonl") for p in opened), opened
        assert [a["id"] for a, _ in found] == ["ok"]
        assert "MARKER" not in json.dumps(found)
        elsewhere = Path(tmp) / "outside" / "index.jsonl"
        elsewhere.write_text(json.dumps({"id": "ok", "thread_name": "MARKER-INDEX"}) + "\n")
        (home / "session_index.jsonl").symlink_to(elsewhere)
        opened.clear()
        with mock.patch("builtins.open", spy), mock.patch("io.open", spy):
            found = codex.sessions(now)
        assert os.path.realpath(elsewhere) not in opened and "MARKER" not in json.dumps(found), "a linked index is not followed"


def test_codex_home_unchanged():
    def inventory(home):
        entries = {}
        for path in (home, *home.rglob("*")):
            try:
                s = path.lstat()
            except FileNotFoundError:
                continue
            content = None
            if stat.S_ISREG(s.st_mode):
                with contextlib.suppress(PermissionError):
                    content = path.read_bytes()
            entries[path.relative_to(home)] = (s.st_mode, s.st_size, s.st_mtime_ns, content)
        return entries

    now = time.time()
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home:
        write_log(home, "alpha", running(), now - 60)
        write_log(home, "beta", running(), now - 90)
        (home / "session_index.jsonl").write_text(json.dumps({"id": "alpha", "thread_name": "Alpha desk"}) + "\n")
        (home / "unused").mkdir()
        (home / "unused" / "note.txt").write_text("Invented data\n")
        before = inventory(home)
        rows = codex.sessions(now)
        assert [a["id"] for a, _ in rows] == ["alpha", "beta"]
        assert rows[0][0]["name"] == "Alpha desk"
        after = inventory(home)
        changed = sorted(
            str(path) for path in before.keys() | after.keys()
            if before.get(path) != after.get(path)
        )
        assert not changed, f"Codex home changed: {changed}"


def test_codex_folders():
    now = time.time()
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home:
        other = Path(tmp) / "orchard"
        original = write_log(other, "other", running(), now)
        (home / "sessions").symlink_to(other / "sessions", target_is_directory=True)
        with mock.patch("builtins.open", wraps=io.open) as opened, mock.patch("io.open", opened):
            assert codex.sessions(now) == []
            assert codex.read(now) == {}
            opened.assert_not_called()
        alias = Path(tmp) / "alias"
        alias.symlink_to(other, target_is_directory=True)
        write_log(other, "ok", running(), now)
        original.unlink()
        with mock.patch.dict(os.environ, {"CODEX_HOME": str(alias)}):
            assert list(by_id(codex.sessions(now))) == ["ok"]
            assert list(codex.read(now)) == ["ok"]


@contextlib.contextmanager
def count_reads():
    counts, real = {}, io.open

    @contextlib.contextmanager
    def spy(path, mode, **kwargs):
        with real(path, mode, **kwargs) as f:
            counts.setdefault(path, 0)
            original = f.read

            def read(size=-1):
                assert size >= 0, "Codex read needs an explicit size"
                data = original(size)
                counts[path] += len(data)
                assert counts[path] <= agents.CAP, "Codex read exceeded CAP"
                return data

            with mock.patch.object(f, "read", read):
                yield f

    with mock.patch("builtins.open", spy), mock.patch("io.open", spy), mock.patch.object(
        agents, "_scan", side_effect=AssertionError("Codex read bypassed the byte budget")
    ):
        yield counts


def test_codex_read_budget():
    now = time.time()
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home, mock.patch.object(agents, "CAP", 2048):
        big = write_log(home, "big", running(item("CommandExecution", 2, command="pytest", exit_code=1),
                                             *padding(), item("CommandExecution", 4, command="z" * 6000),
                                             ev("task_complete", 5)), now)
        good = write_log(home, "good", running(), now)
        gone = write_log(home, "gone", running(), now)
        index = home / "session_index.jsonl"
        index.write_text(json.dumps({"pad": "z" * 6000}) + "\n" + json.dumps({"id": "big", "thread_name": "Done"}) + "\n")
        real = codex._read

        def remove(path, *args):
            if path == gone:
                gone.unlink(missing_ok=True)
            return real(path, *args)

        with count_reads() as counts, mock.patch.object(codex, "_read", remove):
            found = by_id(codex.sessions(now))
        assert set(found) == {"big", "good"}
        assert found["big"]["trouble"] is False
        assert set(counts) == {big, good, index}
        assert all(0 < n <= agents.CAP for n in counts.values())
        assert (found["big"]["done"], found["big"]["name"]) == (True, "Done")

        with count_reads() as warm:
            rows = codex.read(now)
        assert set(warm) == {index}
        assert codex.detail("big", rows)["steps"] == []

    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home:
        codex._cache.clear()
        rollout = write_log(home, "root", running(), now)
        paths, parent = {rollout}, "root"
        for n in range(1000):
            sid = f"child-{n}"
            paths.add(write_log(home, sid, running(), now - agents.ACTIVE_SECONDS, spawned(parent, sid)))
            parent = sid
        with count_reads() as counts:
            with within(2):
                cold = codex.read(now)
                assert len(cold["root"][0]["subagents"]) == 1000
            assert set(counts) == paths and len(counts) == 1001
            assert all(0 < n <= agents.CAP for n in counts.values())
            counts.clear()
            with within(2):
                warm = codex.read(now)
                assert len(warm["root"][0]["subagents"]) == 1000
            assert counts == {}
            with within(2):
                later = codex.read(now + 1)
                assert later["root"][0]["subagents"] == []
            assert counts == {}
        assert len(cold["root"][0]["subagents"]) == 1000


def test_codex_damaged_inputs():
    now = time.time()
    with tempfile.TemporaryDirectory() as tmp:
        with within(5), mock.patch.dict(os.environ, {"CODEX_HOME": str(Path(tmp) / "missing")}):
            assert codex.sessions(now) == []
        empty = Path(tmp) / "empty"
        empty.mkdir()
        with within(5), mock.patch.dict(os.environ, {"HOME": str(empty)}):
            os.environ.pop("CODEX_HOME", None)
            assert Path.home() == empty and codex.sessions(now) == []
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home:
        (home / "sessions").mkdir()
        (home / "sessions").chmod(0)
        try:
            with within(5):
                assert codex.sessions(now) == []
        finally:
            (home / "sessions").chmod(0o755)
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home:
        write_log(home, "good", running(call(2, "c", ESC)), now - 100)
        folder = home / "sessions/2026/12/13"
        (folder / "rollout-2026-12-13T10-00-00-gone.jsonl").symlink_to(Path(tmp) / "nowhere")  # a log removed after the listing
        for i, first in enumerate(["1" * 400, "NaN", '{"type":"session_meta","payload":{', ""]):
            (folder / f"rollout-2026-12-13T10-00-00-bad{i}.jsonl").write_text(first)
        weird = [ev("task_started", 0), {"timestamp": float("nan"), "type": "event_msg", "payload": {"type": "item_completed", "item": {"type": "CommandExecution"}}},
                 {"type": "event_msg", "payload": {"type": "item_completed", "item": "x"}}, {"type": "turn_context", "payload": {"model": 5, "effort": 5, "cwd": 5}},
                 {"type": "event_msg", "payload": ["task_complete"]}]  # each reaches the tail reader: it holds a marker the reader looks for
        write_log(home, "weird", weird, now - 200)
        big = 'x({sandbox_permissions:"require_escalated",' + ('justification:"' + "a" * 25) * 100_000  # 4 MB, no closing quote
        write_log(home, "big", running(call(2, "c", big)), now - 300)
        write_log(home, "vanish", running(), now - 400)
        for sid, bad in (("list", []), ("dict", {})):
            write_log(home, sid, running(call(2, bad, ESC), output(3, bad)), now - 80)
        real = codex._read

        def remove_first(path, *rest):
            path.unlink(missing_ok=True) if path.name.endswith("-vanish.jsonl") else None
            return real(path, *rest)
        with within(5), mock.patch.object(codex, "_read", remove_first):
            found = by_id(codex.sessions(now))
        assert set(found) == {"good", "weird", "big", "list", "dict"}, set(found)
        assert found["list"]["state"] == found["dict"]["state"] == "Working"
        assert (found["good"]["state"], found["good"]["activity"]) == ("Needs you", "Allow mkdir in build?")
        assert (found["weird"]["state"], found["weird"]["activity"], found["weird"]["model"]) == ("Working", "Running a command", "Unknown model")
        assert (found["big"]["state"], found["big"]["activity"]) == ("Working", "Thinking")


def test_codex_cache_dedupe_and_home():
    now = time.time()
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home:
        a = write_log(home, "a", running(), mtime=now - 60)
        b = write_log(home, "b", running(), mtime=now - 90)
        opened, real = [], io.open

        def spy(file, *args, **k):
            if isinstance(file, (str, Path)) and "rollout-" in str(file):
                opened.append(Path(file).name)
            return real(file, *args, **k)

        def reads():
            opened.clear()
            with mock.patch("builtins.open", spy), mock.patch("io.open", spy):
                codex.sessions(now)
            return sorted(opened)
        assert set(reads()) == {a.name, b.name} and reads() == [], "a second call with no change reads no log"
        os.utime(a, (now - 30, now - 30))
        assert set(reads()) == {a.name}, "a touched log is read again"
        with a.open("a") as f:
            f.write(json.dumps(ev("task_complete", 9)) + "\n")
        os.utime(a, (now - 30, now - 30))  # only the size changed
        assert set(reads()) == {a.name}, "a grown log is read again"
        with mock.patch.object(agents, "CAP", 2048):
            assert a.name in reads(), "a changed CAP reads the log again"
        assert by_id(codex.sessions(now))["a"]["state"] == "Idle", "state follows the new content"
        b.unlink()
        reads()
        assert b not in codex._cache and a in codex._cache, "a removed log leaves the cache"
        old = write_log(home, "dup", running(), mtime=now - 200)
        new = old.with_name("rollout-2026-12-13T11-00-00-dup.jsonl")
        new.write_text(old.read_text().replace("fix the login page", "fix the new page"))
        os.utime(new, (now - 100, now - 100))
        dup = [x for x, _ in codex.sessions(now) if x["id"] == "dup"]
        assert [x["name"] for x in dup] == ["Fix the new page."], dup
    with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"HOME": tmp, "CODEX_HOME": "~/x"}):
        write_log(Path(tmp) / "x", "tilde", running())
        assert [a["id"] for a, _ in codex.sessions(now)] == ["tilde"]


def test_codex_cached_parse_failure():
    now = int(time.time())
    mtime = now - 60
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home:
        path = write_log(home, "content-error", running(), mtime)
        write_log(home, "healthy", [ev("task_started", 0), ctx(), asked("Healthy desk.")], mtime)
        write_log(home, "older", [ev("task_started", 0), ctx(), asked("Older desk.")],
                  mtime - 30, meta={"id": "content-error"})
        damaged = path.read_bytes()
        real_head = codex._head

        def decode(head):
            if head == damaged:
                raise ValueError("invented decoding failure")
            return real_head(head)

        def healthy_with_duplicate(title):
            found = codex.sessions(now)
            assert len(found) == 2 and set(by_id(found)) == {"healthy", "content-error"}
            assert by_id(found)["content-error"]["name"] == title
            return next(row for row in found if row[0]["id"] == "healthy")

        with mock.patch.object(codex, "_head", side_effect=decode), \
                mock.patch.object(codex, "open", create=True, wraps=open) as spy:
            healthy = deepcopy(healthy_with_duplicate("Older desk."))
            assert (healthy[0]["name"], healthy[1]) == ("Healthy desk.", "/x/app")
            assert healthy_with_duplicate("Older desk.") == healthy, "healthy row changed on unchanged read"
            opens = sum(call.args[0] == path for call in spy.call_args_list)
            assert opens == 1, opens

            write_log(home, "content-error", running(), mtime, meta={"repaired": True})
            repaired = path.stat()
            assert repaired.st_mtime == mtime and repaired.st_size != len(damaged)
            assert healthy_with_duplicate("Fix the login page.") == healthy, "healthy row changed after repair"
            opens = sum(call.args[0] == path for call in spy.call_args_list)
            assert opens == 2, opens


def test_codex_retries_open():
    now = int(time.time())
    mtime = now - 60
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home:
        path = write_log(home, "transient", running(), mtime)
        data = path.read_bytes()
        before, cap = path.stat(), agents.CAP
        first = PermissionError()
        with mock.patch.object(codex, "open", create=True, side_effect=[first, io.BytesIO(data)]) as spy:
            assert codex.sessions(now) == []
            assert list(by_id(codex.sessions(now))) == ["transient"]
            assert spy.call_count == 2
        after = path.stat()
        assert (after.st_size, after.st_mtime, agents.CAP) == (before.st_size, before.st_mtime, cap)


def test_codex_retries_read():
    now = int(time.time())
    mtime = now - 60
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home:
        path = write_log(home, "transient", running(), mtime)
        data = path.read_bytes()
        before, cap = path.stat(), agents.CAP
        first = mock.MagicMock()
        first.__enter__.return_value = first
        first.read.side_effect = OSError()
        with mock.patch.object(codex, "open", create=True, side_effect=[first, io.BytesIO(data)]) as spy:
            assert codex.sessions(now) == []
            assert list(by_id(codex.sessions(now))) == ["transient"]
            assert spy.call_count == 2
        first.read.assert_called_once()
        first.__exit__.assert_called_once()
        after = path.stat()
        assert (after.st_size, after.st_mtime, agents.CAP) == (before.st_size, before.st_mtime, cap)


def test_codex_equal_mtime():
    now = int(time.time())
    mtime = now - 60
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home:
        z = write_log(home, "z", [ev("task_started", 0), ctx(), asked("North desk.")], mtime, meta={"id": "same"})
        a = write_log(home, "a", [ev("task_started", 0), ctx(), asked("South desk.")], mtime, meta={"id": "same"})
        (a.parent.parent / "14").mkdir()
        a = a.rename(a.parent.parent / "14" / a.name)
        assert str(z) < str(a) and z.name > a.name
        assert z.stat().st_mtime == a.stat().st_mtime
        titles = []
        for order in ((z, a), (a, z)):
            with mock.patch.object(Path, "glob", return_value=iter(order)):
                (winner, _), = codex.sessions(now)
                titles.append(winner["name"])
        assert titles == ["North desk.", "North desk."], titles


def test_codex_compact_completion():
    now = int(time.time())
    mtime = now - 60
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home:
        msg = "Review complete. " + "x" * 50_000 + " invented-tail-sentinel"
        life = write_log(home, "life", running(ev("task_complete", 5, last_agent_message=msg)), mtime)
        edge = write_log(home, "edge", running(ev("task_complete", 5, last_agent_message="\u200b" * 3999 + "雪x")), mtime)
        cases = [(life, "life", msg[:600]), (edge, "edge", "雪")]
        invisible = "&#8203;" * 500 + "\u200b" * 500
        assert len(invisible) == 4000
        for sid, prefix in (("fallback", " " * 4000), ("invisible", invisible)):
            log = write_log(home, sid, running(
                ev("task_complete", 3, last_agent_message="Fallback."), ev("task_started", 4),
                ev("task_complete", 5, last_agent_message=prefix + "x" * 600),
            ), mtime)
            cases.append((log, sid, "Fallback."))
        rows = codex.read(now, studio=True)
        for log, sid, expected in cases:
            _, facts = codex._cache[log]
            assert facts.life == ("task_complete", BASE + 5)
            assert facts.message == rows[sid][4] == expected, sid


def test_codex_failed_listing():
    now = int(time.time())
    mtime = now - 60
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home:
        path = write_log(home, "cached", running(), mtime)
        assert codex.sessions(now) and path in codex._cache

        def listing():
            yield path
            raise PermissionError("invented directory iteration failure")

        with mock.patch.object(Path, "glob", return_value=listing()) as glob:
            assert codex.sessions(now) == []
            glob.assert_called_once()
        assert path not in codex._cache


def test_codex_policy_only_context():
    now = int(time.time())
    mtime = now - 60
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home:
        write_log(home, "no-model", running(rec("turn_context", 7, approval_policy="on-request")), mtime)
        a = by_id(codex.sessions(now))["no-model"]
        s = codex.read(now, studio=True)["no-model"][0]
        assert (a["model"], a["effort"], s["model"], s["family"], s["effort"]) == (
            "Unknown model", None, "Codex", "codex", None,
        )


def write_codex_workload(home: Path, now: float) -> None:
    for n in range(200):
        body = []
        for turn in range(2):
            t = turn * 10
            body += [ev("task_started", t), ctx()]
            for k in range(5):
                body += [ri("reasoning", t + k, encrypted_content="r" * 1500),
                         call(t + k, f"c{k}", PLAIN), output(t + k, f"c{k}"),
                         item("CommandExecution", t + k, aggregated_output="o" * 2000)]
            if n % 2 or turn == 0:
                body.append(ev("task_complete", t + 9))
        write_log(home, f"s{n}", body, mtime=now - 60, meta={"base_instructions": "b" * 20_000})


def test_codex_cold_reader_cpu():
    now = time.time()
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home, within(30):
        write_codex_workload(home, now)
        assert len(codex.sessions(now)) == 200
        limit = 0.120 * max(1, slowdown())
        best = float("inf")
        for _ in range(3):
            codex._cache.clear()
            with mock.patch.object(codex, "_parse", wraps=codex._parse) as parsed:
                start = time.process_time()
                found = codex.sessions(now)
                elapsed = time.process_time() - start
            assert len(found) == 200
            assert parsed.call_count == 200, "every log was parsed, so the timing is cold"
            best = min(best, elapsed)
        assert best < limit, f"Codex cold reader used {best:.6f} CPU s, budget {limit:.6f} CPU s"
