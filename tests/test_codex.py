"""Checks for reading Codex's session logs into agents. Run with the others: python3 tests/test_agents.py"""
import contextlib, io, json, os, tempfile, time
from pathlib import Path
from unittest import mock

import agents, codex
from test_agents import text, transcript, use_root, within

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
        questions = {
            "q1": ESC,
            "q2": 'x({"sandbox_permissions": "require_escalated", "justification": "Say \\"yes\\""})',
            "q3": "x({sandbox_permissions:'require_escalated', justification:'It\\'s read-only'})",
            "q4": 'x({sandbox_permissions:"require_escalated"})',
            "q5": 'x({my_sandbox_permissions:"require_escalated", justification:"No"})',
            "q6": PLAIN,
        }
        for i, args in questions.items():
            write_log(home, i, running(call(2, "c", args)))
        write_log(home, "astra", running(model="gpt-6.2-astra"))
        write_log(home, "nomodel", [ev("task_started", 0), asked("Hi")])
        write_log(home, "fin", [*running(), ev("task_complete", 7)])
        bare = write_log(home, "bare", [])
        got = by_id(codex.sessions(now))
        assert got["w"]["name"] == "Fix login flow" and got["blank"]["name"] == "Fix the login page."
        assert got["none"]["name"] == "Unnamed agent"
        assert [got[i]["activity"] for i in ("q1", "q2", "q3", "q4")] == ["Allow mkdir in build?", 'Say "yes"', "It's read-only", "Waiting for your answer"]
        assert all(got[i]["state"] == "Needs you" for i in ("q1", "q2", "q3", "q4"))
        assert got["q5"]["state"] == got["q6"]["state"] == "Working", "only the call's own permission asks"
        assert got["astra"]["model"] == "gpt-6.2-astra" and got["nomodel"]["model"] == "Unknown model"
        assert got["q1"]["since"] == float(agents._when(call(2, "c", ESC)))
        assert got["fin"]["since"] == float(agents._when(ev("task_complete", 7)))
        assert got["bare"]["since"] == bare.stat().st_mtime
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home, mock.patch.object(agents, "CAP", 2048):
        write_log(home, "head", [ev("task_started", 0), ctx("gpt-6-terra"), *padding()])
        assert by_id(codex.sessions(now))["head"]["model"] == "gpt-6-terra", "the model is read from the log's start when the tail has none"


def test_codex_shape_and_family():
    now = time.time()
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home:
        root = use_root(tmp)
        transcript(root, "-x-app", "s1", [{**text("done"), "effort": "high"}])
        (root / "sessions" / "s1.json").write_text(json.dumps({"sessionId": "s1", "statusUpdatedAt": 1000000}))
        log = agents.transcript("s1")
        d = agents.describe({"sessionId": "s1", "status": "busy", "pid": 1}, now, agents.session_info(), log, agents.digest(log))
        assert d["since"] == 1000.0 and d["effort"] == "high"
        assert all(d[k] is None for k in ("context", "progress", "link", "lead", "team"))
        write_log(home, "w", running(), now - 10)
        write_log(home, "a", running(call(2, "c", ESC)), now - 20)
        write_log(home, "f", [*running(), ev("task_complete", 5)], now - 30)
        found = codex.sessions(now)
        assert len(found) == 3
        for c, _ in found:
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
        real = codex._read

        def remove_first(path, *rest):
            path.unlink(missing_ok=True) if path.name.endswith("-vanish.jsonl") else None
            return real(path, *rest)
        with within(5), mock.patch.object(codex, "_read", remove_first):
            found = by_id(codex.sessions(now))
        assert set(found) == {"good", "weird", "big"}, set(found)
        assert (found["good"]["state"], found["good"]["activity"]) == ("Needs you", "Allow mkdir in build?")
        assert (found["weird"]["state"], found["weird"]["activity"], found["weird"]["model"]) == ("Working", "Running a command", "Unknown model")
        assert found["big"]["state"] == "Needs you"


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


def test_codex_faster_than_claude():
    now = time.time()
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home, within(30):
        root = use_root(tmp)
        for n in range(200):
            body, claude = [], []
            for turn in range(2):
                t = turn * 10
                body += [ev("task_started", t), ctx()]
                claude.append({"type": "user", "message": {"role": "user", "content": "go"}})
                for k in range(5):
                    body += [ri("reasoning", t + k, encrypted_content="r" * 1500), call(t + k, f"c{k}", PLAIN), output(t + k, f"c{k}"), item("CommandExecution", t + k, aggregated_output="o" * 2000)]
                    claude += [{"type": "assistant", "message": {"model": "claude-opus-5-5", "content": [{"type": "thinking", "thinking": "t" * 1500}]}},
                               {"type": "assistant", "message": {"model": "claude-opus-5-5", "content": [{"type": "tool_use", "id": f"t{turn}{k}", "name": "Bash", "input": {"command": "ls"}}]}},
                               {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": f"t{turn}{k}", "content": "r" * 4000}]}}]
                if n % 2 or turn == 0:
                    body.append(ev("task_complete", t + 9))
            write_log(home, f"s{n}", body, meta={"base_instructions": "b" * 20_000})
            transcript(root, "-x-app", f"c{n}", claude)
        logs = sorted((root / "projects" / "-x-app").glob("*.jsonl"))
        assert len(codex.sessions(now)) == 200 and len(logs) == 200
        best = {"codex": float("inf"), "claude": float("inf")}
        for _ in range(3):
            codex._cache.clear()  # a cold read, as the Claude loop below is
            with mock.patch.object(codex, "_parse", wraps=codex._parse) as parsed:
                start = time.process_time()
                codex.sessions(now)
            assert parsed.call_count == 200, "every log was parsed, so the timing is cold"
            best["codex"] = min(best["codex"], time.process_time() - start)
            agents._digests.clear(), agents._followed.clear(), agents._names.clear()
            start = time.process_time()
            for log in logs:
                agents.digest(log)
            best["claude"] = min(best["claude"], time.process_time() - start)
        assert best["codex"] < best["claude"], f"codex {best['codex']:.3f} s, claude {best['claude']:.3f} s"
