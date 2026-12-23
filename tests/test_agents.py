"""Checks for the snapshot, the panel, going home, pull requests and damaged data, and the runner for every tests/test_*.py.

Every test uses a temporary folder, so the real ~/.claude and the real key are never read, and no service is installed.
"""
import contextlib, json, mmap, os, re, signal, sys, tempfile, time
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import agents, demo, places
import server as board

if __name__ == "__main__":  # a time zone where it is two seconds past midnight, so a test that needs an older day is caught only if it starts before 00:01
    os.environ["TZ"] = time.strftime("XXX%H:%M:%S", time.gmtime(time.time() - 2))
    time.tzset()
    assert time.localtime()[3:5] == (0, 0), "the time zone took effect"
    # shortcut: a test that needs an older day is caught only if it starts before 00:01 (about 58 seconds into the run); a test that starts later needs a faked clock

LISTING = agents.listing  # other tests replace it
os.environ["CODEX_HOME"] = os.path.join(tempfile.gettempdir(), f"pixel-agent-pals-no-codex-{os.getpid()}")  # the real ~/.codex is never read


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


def call(name, id, **inp):
    return {"type": "assistant", "message": {"model": "claude-opus-5-5", "content": [{"type": "tool_use", "id": id, "name": name, "input": inp}]}}


def text(s, model="claude-opus-5-5"):
    return {"type": "assistant", "message": {"model": model, "content": [{"type": "text", "text": s}]}}


def compact(rec):
    return json.dumps(rec, separators=(",", ":"))


def user(s):
    return {"type": "user", "message": {"role": "user", "content": s}}


def result(id):
    return {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": id, "content": "ok"}]}}


def row(project, id, state, since=None, family="opus"):
    return (project, {"id": id, "name": id, "family": family, "model": "Opus 5.5", "effort": None, "state": state,
                      "activity": "", "progress": None, "since": since, "link": None, "subagents": []})


NOON = time.mktime(time.localtime()[:3] + (12, 0, 0, 0, 0, -1))  # a fixed point inside today, so midnight never cuts a test


def snap(*rows, now=NOON):
    rooms = {}
    for project, a in rows:
        rooms.setdefault(project, []).append(a)
    return {"now": now, "rooms": [{"project": p, "agents": v} for p, v in rooms.items()], "home": [], "today": None}


def slowdown():
    """How many times longer this machine takes than the one the limits were set on, for plain text work that never calls agents,
    so a slower agents.py cannot raise it."""
    text, best = "x y\n" * 50_000, float("inf")
    for _ in range(3):  # the fastest of three runs, since noise only lengthens a run
        start = time.process_time()
        re.sub(r"\s+", " ", text).split("\n")
        best = min(best, time.process_time() - start)
    # shortcut: The reference rate is 250 text benchmark runs per second of processor time.
    # Remeasure it if the benchmark, reference machine or reference Python changes.
    return best * 250


@contextlib.contextmanager
def within(seconds):
    """Fails once the block has used this much of the process's own processor time, so other programs cannot fail it and runaway
    work is stopped. A machine slower than the one the limits were set on gets that much longer, and no machine gets less.
    Blocks do not nest."""
    factor = max(1, slowdown())
    def stop(*_):
        # No `except Exception` in the code under test can hide it.
        raise SystemExit(f"processor time limit exceeded (within({seconds}), {seconds} s × {factor})")
    before = signal.signal(signal.SIGPROF, stop)
    signal.setitimer(signal.ITIMER_PROF, seconds * factor)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_PROF, 0)
        signal.signal(signal.SIGPROF, before)


def test_within_scales_processor_time():
    for slowdown_factor, expected in ((3, 3), (0.5, 1)):
        previous = mock.Mock()
        with mock.patch.object(sys.modules[__name__], "slowdown", return_value=slowdown_factor), \
                mock.patch.object(signal, "signal", return_value=previous) as register, \
                mock.patch.object(signal, "setitimer") as arm:
            try:
                with within(1):
                    arm.assert_called_once_with(signal.ITIMER_PROF, expected)
                    register.assert_called_once()
                    signum, callback = register.call_args.args
                    assert signum == signal.SIGPROF, signum
                    callback(signal.SIGPROF, None)
            except SystemExit as error:
                assert str(error) == f"processor time limit exceeded (within(1), 1 s × {expected})", str(error)
            else:
                raise AssertionError("the timer handler did not exit")
            assert arm.call_args_list == [mock.call(signal.ITIMER_PROF, expected), mock.call(signal.ITIMER_PROF, 0)]
            assert register.call_args_list == [mock.call(signal.SIGPROF, callback), mock.call(signal.SIGPROF, previous)]


def use_root(tmp):
    """Point agents and server at a temporary ~/.claude and history file."""
    root = Path(tmp)
    places._labels.clear()
    places._known.clear()
    places._loaded[0] = False
    agents._lookup = None
    agents.PROJECTS = root / "projects"
    agents.SESSIONS = root / "sessions"
    agents.DATA = root
    agents.PLAN = root / "plan.json"  # fixed at import, so DATA alone leaves the real limits file readable
    agents.HOME = root
    agents.claude = lambda: "/x/claude"  # tests start with Claude Code installed; one that tests its absence says otherwise
    places.HISTORY = root / "history.jsonl"
    agents.PROJECTS.mkdir(exist_ok=True)
    agents.SESSIONS.mkdir(exist_ok=True)
    board.WEB = root
    board.KEY_FILE = root / "key"
    return root


def transcript(root, folder, session, records):
    d = root / "projects" / folder
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{session}.jsonl").write_text("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in records))


def lines_of(h):
    return [json.loads(x) for x in h.read_text().splitlines()] if h.exists() else []


def test_snapshot_shape_and_fields():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        transcript(root, "-x-app", "s1", [user("fix it"), call("Edit", "e1", file_path="/x/board.py")])
        (root / "sessions" / "1.json").write_text(json.dumps({"sessionId": "s1", "statusUpdatedAt": 1000000, "bridgeSessionId": "session_abc"}))
        agents.listing = lambda: [
            {"sessionId": "s1", "cwd": "/x/app", "name": "Alpha", "status": "busy"},
            {"sessionId": "s2", "cwd": "/x/app", "name": "Beta", "status": "idle"},
        ]
        s = agents.snapshot()
        assert set(s) == {"now", "rooms", "home", "today", "tokens", "plan", "usage"}
        alpha, beta = s["rooms"][0]["agents"]
        assert s["rooms"][0]["project"] == "app"
        assert set(alpha) == {"id", "name", "family", "model", "effort", "state", "activity", "done", "context", "trouble", "pulls", "progress", "since", "link", "action", "subagents", "lead", "team"}
        assert (alpha["lead"], alpha["team"]) == (None, None)
        assert (alpha["state"], alpha["activity"], alpha["model"], alpha["family"]) == ("Working", "Editing board.py", "Opus 5.5", "opus")
        assert (alpha["progress"], alpha["since"], alpha["link"]) == (None, 1000.0, "https://claude.ai/code/session_abc")
        assert alpha["action"] == beta["action"] == "claude"
        assert (beta["state"], beta["activity"], beta["link"], beta["model"]) == ("Idle", "", None, "Unknown model")


def test_needs_you_from_unanswered_question():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        transcript(root, "-x-app", "s1", [user("ask me"), call("AskUserQuestion", "q1", questions=[{"question": "Which one?"}])])
        agents.listing = lambda: [{"sessionId": "s1", "cwd": "/x/app", "name": "Q", "status": "idle", "pid": 7}]
        a = agents.snapshot()["rooms"][0]["agents"][0]
        assert (a["state"], a["activity"]) == ("Needs you", "Which one?")
        agents.listing = lambda: [{"sessionId": "s1", "cwd": "/x/app", "name": "Q", "status": "idle"}]
        assert agents.snapshot()["rooms"][0]["agents"][0]["state"] == "Idle", "a closed session waits for nobody"


def test_detail_only_for_listed_agents():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        records = [call("Bash", f"b{i}", command="x", description=f"step {i}") for i in range(10)]
        records.append(text("x" * 1000))
        transcript(root, "-x-app", "s1", records)
        agents.listing = lambda: [{"sessionId": "s1", "cwd": "/x/app", "name": "Alpha", "status": "busy"}]
        d = agents.detail("s1")
        assert d["name"] == "Alpha"
        assert d["steps"] == [f"step {i}" for i in range(9, 1, -1)], "eight newest, newest first"
        assert d["message"] == "x" * 600
        assert agents.detail("../../x") is None
        assert agents.detail("missing") is None


def test_long_transcript_with_half_written_line_is_fast():
    scans, passed, pieces = [], [], agents._pieces

    class Counting(mmap.mmap):
        def __init__(self, *_, **__):
            scans.append(0)

        def __getitem__(self, part):
            data = super().__getitem__(part)
            scans[-1] += len(data) + 1  # and its newline
            return data

    def counted(*a):
        for piece in pieces(*a):
            passed.append(len(piece))
            yield piece

    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        filler = (b'{"type":"progress","data":"' + b"a" * 1000 + b'"}\n') * 50000  # about 50 MB
        d = root / "projects" / "-x-big"
        d.mkdir(parents=True)
        log = d / "s9.jsonl"
        with log.open("wb") as f:
            f.write((compact(call("Bash", "old", command="x", description="far away")) + "\n").encode())
            f.write(filler)
            f.write((compact(text("near the end", model="claude-sonnet-5-5")) + "\n").encode())
            f.write(b'{"type":"assistant","mess')
        agents.listing = lambda: [{"sessionId": "s9", "cwd": "/x/big", "name": "Big", "status": "busy"}]
        with within(1), mock.patch.object(agents.mmap, "mmap", Counting), mock.patch.object(agents, "_pieces", counted), \
                mock.patch.object(agents.json, "loads", wraps=json.loads) as parsed:
            a = agents.snapshot()["rooms"][0]["agents"][0]
        line = len(filler) // 50000
        assert scans and max(scans) <= agents.CAP + line, f"a scan reads the end of a big transcript, not {max(scans)} bytes"
        assert sum(passed) == log.stat().st_size - len(b'{"type":"assistant","mess'), "what it says about checks and commands is read once"
        assert parsed.call_count <= 5, f"only lines that are asked for are parsed, not {parsed.call_count}"
        assert (a["model"], a["activity"]) == ("Sonnet 5.5", "Thinking")


def test_names_and_projects():
    assert [agents.model_name(m) for m in ("claude-opus-5-5", "haiku", "claude-sonnet-5-20260101", "gpt", None)] == ["Opus 5.5", "Haiku", "Sonnet 5", "Unknown model", "Unknown model"]
    assert [agents.family(m) for m in ("claude-fable-1", "claude-haiku-5-5", "gpt", None)] == ["fable", "haiku", "unknown", "unknown"]
    assert [agents.project(p) for p in ("/x/app", "/x/app/.claude/worktrees/fix", "/x/app-wt/fix", "/x/bot/task-workspaces/1/2", "/x/scratch-workspaces/9", str(Path.home()))] == ["app", "app", "app", "bot", "No project", "Home folder"]


def test_cache_keeps_one_version_per_file():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        transcript(root, "-x-app", "busy", [text("hi")])
        log = agents.transcript("busy")
        agents._digests.clear()
        for mtime in range(1, 200):
            os.utime(log, (mtime, mtime))
            agents._cached(log)
        assert len(agents._digests) == 1
        for n in range(agents.KEPT + 20):
            agents._cached(Path(tmp) / f"missing-{n}")
        assert len(agents._digests) == agents.KEPT


def test_listing_drops_dead_background_agents():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        transcript(root, "-x-app", "kept", [text("hi")])
        rows = [
            {"sessionId": "open", "cwd": "/x/app", "status": "idle", "pid": 7},
            {"sessionId": "kept", "cwd": "/x/app", "state": "blocked"},
            {"sessionId": "gone", "cwd": "/x/app", "state": "blocked"},
        ]
        done = type("Done", (), {"stdout": json.dumps(rows)})
        with mock.patch.object(agents, "listing", LISTING), mock.patch.object(agents, "PLAN", root / "plan.json"), mock.patch.object(agents.subprocess, "run", return_value=done):
            before = agents.detail("open")
            s = agents.snapshot()
            desks = [a["id"] for r in s["rooms"] for a in r["agents"]]
            assert desks == ["kept"], desks
            assert s["home"] == []
            assert before is None and agents.detail("open") is None
            assert [a["sessionId"] for a in LISTING()] == ["kept"]

            transcript(root, "-x-app", "open", [text("ready")])
            s = agents.snapshot()
            assert sorted(a["id"] for r in s["rooms"] for a in r["agents"]) == ["kept", "open"]
            assert s["home"] == []
            assert agents.detail("open")["message"] == "ready"
            assert [a["sessionId"] for a in LISTING()] == ["open", "kept"]
            log = root / "projects/-x-app/open.jsonl"
            log.write_bytes(b"")
            assert log.stat().st_size == 0
            assert [a["sessionId"] for a in LISTING()] == ["open", "kept"]


@contextlib.contextmanager
def listed_command(root, rows):
    done = type("Done", (), {"stdout": json.dumps(rows)})
    with mock.patch.object(agents, "listing", LISTING), mock.patch.object(agents, "PLAN", root / "plan.json"), \
            mock.patch.object(agents.subprocess, "run", return_value=done), \
            mock.patch.object(agents, "transcript", wraps=agents.transcript) as lookup:
        yield lookup


def transcript_pair(root):
    transcript(root, "-x-app", "gone", [text("Selected reply")])
    transcript(root, "-x-app", "empty", [])
    log = root / "projects/-x-app/gone.jsonl"
    rows = [{"sessionId": sid, "cwd": "/x/app", "status": "busy", "pid": 7} for sid in ("gone", "empty")]
    return log, rows


def check_transcript_pair(state, candidate, resolve, lookup, keep_gone):
    expected = ["gone", "empty"] if keep_gone else ["empty"]
    accepted = [a["sessionId"] for a, _ in candidate[0]]
    assert accepted == expected, accepted
    seated = sorted(a["id"] for r in state["rooms"] for a in r["agents"])
    assert seated == sorted(expected), seated
    assert state["home"] == []
    assert set(resolve.call_args.args[1]) == {"claude:" + sid for sid in expected}
    assert lookup.call_args_list == [mock.call("gone"), mock.call("empty")], lookup.call_args_list
    agents.publish(candidate)
    assert agents.detail("empty")["id"] == "empty"
    lookup.reset_mock()
    gone = agents.detail("gone")
    if keep_gone:
        assert gone["id"] == "gone"
        lookup.assert_called_once_with("gone")
    else:
        assert gone is None
        lookup.assert_not_called()


def test_selected_transcript_disappears():
    for unlink_at in ("selection", "description", "peer"):
        with tempfile.TemporaryDirectory() as tmp:
            root = use_root(tmp)
            log, rows = transcript_pair(root)
            if unlink_at == "description":
                transcript(root, "-x-older", "gone", [text("Older reply")])
                os.utime(root / "projects/-x-older/gone.jsonl", (1, 1))
            real_lookup, real_describe = agents.transcript, agents.describe

            def select(sid):
                selected = real_lookup(sid)
                if selected == log and unlink_at == "selection" and not removed:
                    log.unlink()
                    removed.append(sid)
                return selected

            def describe(agent, *args):
                desk = real_describe(agent, *args)
                if (desk["id"], unlink_at) in (("gone", "description"), ("empty", "peer")):
                    log.unlink()
                    removed.append("gone")
                return desk

            removed = []
            with listed_command(root, rows) as lookup:
                with mock.patch.object(lookup, "side_effect", select), mock.patch.object(agents, "describe", describe), \
                        mock.patch.object(agents.helpers, "resolve", wraps=agents.helpers.resolve) as resolve:
                    state, candidate = agents.build_snapshot()
                assert removed == ["gone"], removed
                check_transcript_pair(state, candidate, resolve, lookup, keep_gone=unlink_at == "peer")
                if unlink_at == "peer":
                    lookup.reset_mock()
                    with mock.patch.object(agents.helpers, "resolve", wraps=agents.helpers.resolve) as resolve:
                        state, candidate = agents.build_snapshot()
                    check_transcript_pair(state, candidate, resolve, lookup, keep_gone=False)


def test_selected_transcript_stat_errors():
    for error in (FileNotFoundError(), NotADirectoryError(), PermissionError(), OSError("unknown")):
        with tempfile.TemporaryDirectory() as tmp:
            root = use_root(tmp)
            log, rows = transcript_pair(root)
            real_describe, real_stat = agents.describe, Path.stat
            armed, hits = False, []

            def describe(agent, *args):
                nonlocal armed
                if agent["sessionId"] == "empty":
                    armed = False
                    assert hits, f"no stat after describe before the peer for {type(error).__name__}"
                desk = real_describe(agent, *args)
                if desk["id"] == "gone":
                    armed = True
                return desk

            def stat(path, *args, **kwargs):
                if armed and path == log:
                    hits.append(path)
                    raise error
                return real_stat(path, *args, **kwargs)

            with listed_command(root, rows) as lookup:
                with mock.patch.object(agents, "describe", describe), mock.patch.object(Path, "stat", stat), \
                        mock.patch.object(agents.helpers, "resolve", wraps=agents.helpers.resolve) as resolve:
                    state, candidate = agents.build_snapshot()
                assert hits == [log], hits
                check_transcript_pair(state, candidate, resolve, lookup, keep_gone=type(error) in (PermissionError, OSError))


def test_transcript_once_per_read():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        now = int(time.time())
        transcript(root, "-x-app", "busy", [text("Busy reply")])
        transcript(root, "-x-app", "idle", [text("Older idle reply")])
        transcript(root, "-x-new", "idle", [text("Newer idle reply", model="claude-sonnet-5-5")])
        older, newer = (root / "projects" / folder / "idle.jsonl" for folder in ("-x-app", "-x-new"))
        os.utime(older, (now - 3600,) * 2)
        os.utime(newer, (now - 1800,) * 2)
        helper = root / "projects/-x-app/busy/subagents/agent-example.jsonl"
        helper.parent.mkdir(parents=True)
        helper.write_text(compact(text("Helper reply")) + "\n")
        os.utime(helper, (now, now))
        rows = [{"sessionId": sid, "cwd": "/x/app", "name": name, "status": status, "pid": 7}
                for sid, name, status in (("busy", "Zebra", "busy"), ("idle", "Idle", "idle"),
                                          ("busy", "Alpha", "busy"), ("missing", "First", "busy"),
                                          ("missing", "Second", "idle"))]
        calls = [mock.call(sid) for sid in ("busy", "idle", "missing")]
        with listed_command(root, rows) as lookup, mock.patch.object(agents.time, "time", return_value=now) as clock:
            assert LISTING() == rows[:3]
            assert lookup.call_args_list == calls, lookup.call_args_list
            lookup.reset_mock()
            idle = agents.detail("idle")
            assert idle["message"] == "Newer idle reply"
            assert lookup.call_args_list == calls, lookup.call_args_list
            lookup.reset_mock()
            busy = agents.detail("busy")
            assert busy["name"] == "Zebra" and [h["id"] for h in busy["subagents"]] == ["agent-example"]
            assert lookup.call_args_list == calls, lookup.call_args_list
            assert agents._lookup is None

            for second in (now, now + 1):
                clock.return_value = second
                lookup.reset_mock()
                with mock.patch.object(agents.helpers, "resolve", wraps=agents.helpers.resolve) as resolve:
                    state, candidate = agents.build_snapshot()
                assert lookup.call_args_list == calls, lookup.call_args_list
                assert [a for a, _ in candidate[0]] == rows[:3]
                assert set(resolve.call_args.args[1]) == {"claude:idle"}
                desks = [a for room in state["rooms"] for a in room["agents"]]
                assert sorted((a["name"], [h["id"] for h in a["subagents"]])
                              for a in desks if a["id"] == "busy") == [("Alpha", ["agent-example"]), ("Zebra", ["agent-example"])]
                seated_idle = [(a["id"], a["model"]) for a in desks if a["id"] == "idle"]
                home = [(a["id"], a["since"]) for a in state["home"]]
                if second == now:
                    assert seated_idle == [("idle", "Sonnet 5.5")] and home == [], (seated_idle, home)
                else:
                    assert seated_idle == [] and home == [("idle", now - 1800)], (seated_idle, home)
                agents.publish(candidate)
            assert agents.detail("idle")["message"] == "Newer idle reply"

        os.utime(older, (now - 1800,) * 2)
        for first, second in ((older, newer), (newer, older)):
            with mock.patch.object(Path, "glob", return_value=iter((first, second))):
                assert agents.transcript("idle") == first


def test_published_transcript_moves():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        now = int(time.time())
        transcript(root, "recipes", "recipe", [text("First reply")])
        first = root / "projects/recipes/recipe.jsonl"
        helper = first.with_suffix("") / "subagents/agent-example.jsonl"
        helper.parent.mkdir(parents=True)
        helper.write_text(compact(text("Native helper reply")) + "\n")
        os.utime(first, (now, now))
        rows = [{"sessionId": sid, "cwd": "/x/recipes", "status": "busy", "pid": 7} for sid in ("recipe", "new")]
        with listed_command(root, rows) as lookup:
            state = agents.snapshot()
            desk, = [a for room in state["rooms"] for a in room["agents"]]
            published_helpers = [h.copy() for h in desk["subagents"]]
            assert [h["id"] for h in published_helpers] == ["agent-example"]
            published_lookup = agents._lookup
            helper.unlink()

            def current(message):
                lookup.reset_mock()
                panel = agents.detail("recipe")
                assert panel["message"] == message, panel["message"]
                assert panel["subagents"] == published_helpers and agents._lookup is published_lookup
                lookup.assert_called_once_with("recipe")

            with mock.patch.object(agents, "listing", side_effect=AssertionError("published detail listed again")):
                with first.open("a") as log:
                    log.write(compact(text("Updated reply")) + "\n")
                os.utime(first, (now + 1,) * 2)
                current("Updated reply")
                transcript(root, "new-project", "recipe", [text("Relocated reply")])
                os.utime(root / "projects/new-project/recipe.jsonl", (now + 2,) * 2)
                current("Relocated reply")

            transcript(root, "new-project", "new", [text("New desk reply")])
            _, candidate = agents.build_snapshot()
            with mock.patch.object(agents, "listing", side_effect=AssertionError("published detail listed again")):
                lookup.reset_mock()
                assert agents.detail("new") is None
                lookup.assert_not_called()
                current("Relocated reply")
                agents.publish(candidate)
                assert agents.detail("new")["message"] == "New desk reply"
                assert agents.detail("recipe")["subagents"] == []


def test_uncached_detail_propagates_command_launch_errors():
    with tempfile.TemporaryDirectory() as tmp:
        use_root(tmp)
        with mock.patch.object(agents, "listing", LISTING), mock.patch.object(agents.subprocess, "run") as run:
            for error in (FileNotFoundError("claude disappeared"), PermissionError("cannot execute claude")):
                run.side_effect = error
                try:
                    agents.detail("s1")
                except type(error) as raised:
                    assert raised is error
                else:
                    assert False, f"uncached detail swallowed {error!r}"
            run.reset_mock()
            with mock.patch.object(agents.os, "listdir", side_effect=PermissionError("projects")):
                assert agents.detail("s1") is None
                run.assert_not_called()


def test_without_claude_code_nothing_runs_and_nothing_fails():
    for found, home in ((None, False), ("/x/claude", False), (None, True), ("/x/claude", True)):  # no command, no folder, only one of them, and both
        with tempfile.TemporaryDirectory() as tmp:
            root = use_root(tmp)
            now = NOON
            reply = {"type": "assistant", "sessionId": "s1", "cwd": str(root), "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(now)),
                     "message": {"id": "m1", "model": "claude-opus-5-5", "usage": {"input_tokens": 42}, "content": []}}
            transcript(root, "-x-app", "s1", [reply])  # what a Claude Code that is gone leaves behind
            plan = root / "plan.json"
            plan.write_text(json.dumps({"five_hour": {"used_percentage": 5, "resets_at": now + 3600}}))
            agents._usage.clear()
            done = type("Done", (), {"stdout": "[]"})
            with mock.patch.object(agents, "PLAN", plan), mock.patch.object(agents, "claude", return_value=found), \
                    mock.patch.object(agents, "listing", LISTING), mock.patch.object(agents, "HOME", root if home else root / "missing"), \
                    mock.patch.object(agents.time, "time", return_value=now), \
                    mock.patch.object(agents.subprocess, "run", return_value=done) as run:
                available = bool(found and home)
                assert agents.detail("s1") is None
                if not available:
                    run.assert_not_called()
                run.reset_mock()
                with mock.patch.object(agents, "present", wraps=agents.present) as probe:
                    if available:
                        s = agents.snapshot()
                    else:
                        projects = mock.Mock()
                        projects.exists.side_effect = projects.glob.side_effect = PermissionError("projects")
                        if not home:
                            agents._lookup = ([{"sessionId": "s1", "cwd": "/x/app", "name": "Alpha"}], {})
                        with mock.patch.object(agents, "PROJECTS", projects), \
                                mock.patch.object(agents, "session_info", wraps=agents.session_info) as sessions, \
                                mock.patch.object(agents, "plan", wraps=agents.plan) as read_plan:
                            if home:
                                try:
                                    agents.snapshot()
                                except FileNotFoundError:
                                    pass
                                else:
                                    assert False, "HOME without the command must report it missing"
                            else:
                                s = agents.snapshot()
                                assert agents._lookup == ([], {}) and agents.detail("s1") is None
                                assert s["tokens"] == {"total": 0, "projects": []}
                            projects.exists.assert_not_called()
                            projects.glob.assert_not_called()
                            sessions.assert_not_called()
                            read_plan.assert_not_called()
                            run.assert_not_called()
                assert probe.call_count == 1, (found, home)
                assert agents.tokens(now)["total"] == (42 if available else 0), (found, home)
                if available or not home:
                    assert s["plan"] == ({"hours": {"used": 5, "resets": now + 3600, "seen": None}} if available else None), (found, home)
                    assert s["rooms"] == [] and s["home"] == [], (found, home)
                assert bool(run.call_count) == available, (found, home)


def test_with_claude_code_the_listing_reaches_the_snapshot():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        transcript(root, "-x-app", "s1", [text("hi")])
        rows = [{"sessionId": "s1", "cwd": "/x/app", "name": "Alpha", "status": "busy", "pid": 7}]
        agents.listing = LISTING
        done = type("Done", (), {"stdout": json.dumps(rows)})
        with mock.patch.object(agents, "claude", return_value="/x/claude"), mock.patch.object(agents.subprocess, "run", return_value=done) as run:
            real = agents.snapshot()
        assert run.call_count == 1
        agents.listing = lambda: rows
        places._labels.clear(), places._known.clear()
        expected = agents.snapshot()
        assert {k: v for k, v in real.items() if k != "now"} == {k: v for k, v in expected.items() if k != "now"} and real["rooms"][0]["agents"][0]["name"] == "Alpha"


def test_subagents_and_link():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        transcript(root, "-x-app", "s1", [call("Bash", "b", command="x", description="Parent")])
        sub = root / "projects" / "-x-app" / "s1" / "subagents"
        sub.mkdir(parents=True)
        (sub / "agent-run.jsonl").write_text(compact(text("working", model="claude-haiku-5-5")) + "\n")
        (sub / "agent-run.meta.json").write_text(json.dumps({"description": "Zeta check"}))
        (sub / "agent-done.jsonl").write_text(compact(text("done", model="claude-haiku-5-5")) + "\n")
        (sub / "agent-done.meta.json").write_text(json.dumps({"description": "Done one", "finished": True}))
        (sub / "agent-old.jsonl").write_text(compact(text("old")) + "\n")
        (sub / "agent-old.meta.json").write_text(json.dumps({"description": "Old one"}))
        old = time.time() - agents.ACTIVE_SECONDS - 60
        os.utime(sub / "agent-old.jsonl", (old, old))
        (root / "sessions" / "2.json").write_text(json.dumps({"sessionId": "s1", "statusUpdatedAt": 5000, "bridgeSessionId": "local_abc"}))
        agents.listing = lambda: [{"sessionId": "s1", "cwd": "/x/app", "name": "Alpha", "status": "idle"}]
        a = agents.snapshot()["rooms"][0]["agents"][0]
        assert [s["name"] for s in a["subagents"]] == ["Zeta check"]
        assert a["subagents"][0] == {"id": "agent-run", "name": "Zeta check", "family": "haiku", "model": "Haiku 5.5", "effort": None, "state": "Working"}
        assert a["link"] is None, "only a session_ bridge id makes a link"
        assert a["since"] == 5.0


def test_detail_without_text():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        transcript(root, "-x-app", "s1", [user("hello")])
        agents.listing = lambda: [{"sessionId": "s1", "cwd": "/x/app", "name": "Alpha", "status": "idle"}]
        d = agents.detail("s1")
        assert (d["steps"], d["message"], d["activity"]) == ([], None, "")


def test_states_and_order():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        transcript(root, "-x-Zed", "z1", [call("Bash", "b", command="x", description="Zed work")])
        transcript(root, "-x-app", "a1", [text("just words")])
        listing = [
            {"sessionId": "z1", "cwd": "/x/Zed", "name": "beta", "status": "working"},
            {"sessionId": "a1", "cwd": "/x/app", "name": "Gamma", "state": "waiting"},
            {"sessionId": "a2", "cwd": "/x/app", "name": "alpha", "status": "something-new"},
            {"sessionId": "a3", "cwd": "/x/app", "name": "delta", "status": "busy"},
        ]
        agents.listing = lambda: listing
        s = agents.snapshot()
        assert [r["project"] for r in s["rooms"]] == ["app", "Zed"], "rooms sort without case"
        app = s["rooms"][0]["agents"]
        assert [a["name"] for a in app] == ["alpha", "delta", "Gamma"], "agents sort by name"
        assert [a["state"] for a in app] == ["Idle", "Working", "Needs you"]
        assert app[2]["activity"] == "Waiting for you" and app[0]["activity"] == ""
        assert s["rooms"][1]["agents"][0]["activity"] == "Zed work"


def test_reads_stop_at_the_cap():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        far = root / "projects" / "-x-far"
        far.mkdir(parents=True)
        pad = (b'{"type":"progress","data":"' + b"b" * 1000 + b'"}\n') * 9000  # about 9 MB of other records
        (far / "f1.jsonl").write_bytes(compact(text("very old", model="claude-opus-5-5")).encode() + b"\n" + pad)
        assert agents.digest(far / "f1.jsonl")["model"] is None, "a model more than 8 MB back is not read"
        assert agents.digest(far / "f1.jsonl")["turns"] == []
        assert agents._cached(far / "f1.jsonl") is agents._cached(far / "f1.jsonl"), "the cache holds unchanged files"


def test_subagent_fallbacks():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        sub = root / "projects" / "-x-app" / "p1" / "subagents" / "deep"
        sub.mkdir(parents=True)
        (sub / "agent-k.jsonl").write_text(compact(text("hi", model="claude-sonnet-5-5")) + "\n")
        (sub / "agent-k.meta.json").write_text(json.dumps({"agentType": "Explore", "model": "claude-haiku-5-5", "effort": "low"}))
        (sub / "agent-n.jsonl").write_text("")
        (sub / "agent-n.meta.json").write_text("[]")
        assert [(s["name"], s["model"], s["effort"]) for s in agents.subagents("p1", time.time())] == [("Explore", "Sonnet 5.5", "low"), ("Subagent", "Unknown model", None)], "meta fills in what the transcript lacks; bad meta is ignored"


def real_home():
    return agents.describe({"sessionId": "x", "name": "x"}, time.time(), {}, None, agents.EMPTY)


def test_the_demo_sends_an_agent_home_and_back():
    clock = demo.clock
    try:
        for into, at_home in ((10, 1), (50, 2), (70, 1)):
            demo.clock = lambda: 90 * 1000 + into
            s = demo.snapshot()
            assert len(s["home"]) == at_home and all(a["state"] == "Idle" and s["now"] - a["since"] > agents.HOME_SECONDS for a in s["home"]), into
            assert all(r["agents"] for r in s["rooms"]) and demo.detail(s["home"][-1]["id"])["name"] == s["home"][-1]["name"]
    finally:
        demo.clock = clock


def spawned(lead, **flags):
    """The note a Claude project coordinator opens a thread with, as Claude Code saves it."""
    note = f'<relay from="coordinator" session="{lead}" current-time="2026-12-10T18:15:10Z" reason="spawn">\n  <note>Fix the export button.</note>\n</relay>'
    return {"type": "user", "isMeta": True, "projectsSession": True, "message": {"role": "user", "content": [{"type": "text", "text": note}]}, **flags}


def named(project, chan):
    """The record that carries a thread's system prompt, naming its Claude project, as Claude Code saves it."""
    prompt = f'## Where you are\n\nProject: "{project}" (id: `{chan}`)\nVisibility: private.'
    return {"type": "attachment", "attachment": {"type": "system_prompt", "systemPrompt": ["You are Claude.", prompt]}}


def launch(task, at):
    return {"type": "user", "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(at)),
            "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "b" + task, "content": "started"}]},
            "toolUseResult": {"backgroundTaskId": task, "stdout": ""}}


def finished(task, status="completed"):
    return {"type": "user", "isMeta": True, "message": {"role": "user", "content": f"<task-notification>\n<task-id>{task}</task-id>\n<status>{status}</status>\n</task-notification>"}}


def test_odd_session_files_do_not_blank_the_page():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        for sid in ("a", "b", "c"):
            transcript(root, "-x-app", sid, [text("hi")])
        (root / "sessions" / "1.json").write_text(json.dumps({"sessionId": ["a"], "statusUpdatedAt": 1000000}))
        (root / "sessions" / "2.json").write_text(json.dumps({"sessionId": "b", "statusUpdatedAt": "soon"}))
        (root / "sessions" / "3.json").write_text(json.dumps({"sessionId": "c", "statusUpdatedAt": 2000000}))
        agents.listing = lambda: [{"sessionId": s, "cwd": "/x/app", "name": s, "status": "busy"} for s in ("a", "b", "c")]
        s = agents.snapshot()
        by = {a["id"]: a for r in s["rooms"] for a in r["agents"]}
        assert set(by) == {"a", "b", "c"}, by.keys()
        assert by["a"]["since"] is None and by["b"]["since"] is None and by["c"]["since"] == 2000.0


def test_demo_matches_the_real_shape():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        transcript(root, "-x-app", "s1", [text("hi")])
        agents.listing = lambda: [{"sessionId": "s1", "cwd": "/x/app", "name": "Alpha", "status": "busy"}]
        agents.PLAN.write_text(json.dumps({"five_hour": {"used_percentage": 20, "resets_at": time.time() + 3600, "seen": time.time()}}))
        real, made_up = agents.snapshot(), demo.snapshot()
        assert real["plan"]["hours"].keys() == made_up["plan"]["hours"].keys() == made_up["plan"]["week"].keys() == {"used", "resets", "seen"}
        assert made_up["usage"] == [
            {"provider": "claude", "limits": made_up["plan"]},
            {"provider": "codex", "limits": {"week": {"used": 0, "resets": made_up["now"] + 86400}},
             "tokens": {"total": 30000, "projects": [
                 {"project": "bike-route-finder", "tokens": 18000},
                 {"project": "recipe-box", "tokens": 12000},
             ]}},
        ]
        today = made_up["today"]
        assert made_up["home"] and made_up["home"][0].keys() == {**real_home(), "project": 0}.keys(), "an agent at home has the same fields"
        assert real.keys() == made_up.keys() and agents.recap(places.HISTORY, 0).keys() == today.keys()
        assert today["seconds"] == sum(p["seconds"] for p in today["projects"])
        assert all(p["seconds"] == sum(a["seconds"] for a in p["agents"]) and p["agents"][0].keys() == {"name", "family", "seconds", "spans"} for p in today["projects"])
        assert [p["seconds"] for p in today["projects"]] == sorted((p["seconds"] for p in today["projects"]), reverse=True)


def test_pull_requests_it_opened():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        made = lambda id, link: {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": id, "content": link}]}}
        transcript(root, "-x-app", "s1", [
            call("Bash", "b1", command="gh pr create --fill"), made("b1", "https://github.com/me/app/pull/3\n"),
            call("Bash", "b2", command="gh api repos/me/app/pulls/3/comments -f body=hi"), made("b2", '{"html_url": "https://github.com/me/app/pull/3#c1"}'),
            call("Bash", "b3", command="gh pr view 9"), made("b3", "https://github.com/me/app/pull/9"),
            call("mcp__github__create_pull_request", "m1", title="x"), made("m1", '{"html_url": "https://github.com/me/lib/pull/12"}'),
            call("Bash", "b4", command="gh api repos/me/app/pulls -f title=t -f head=h"), made("b4", '{"html_url":"https://github.com/me/app/pull/4"}')])
        assert agents.pull_requests(root / "projects/-x-app/s1.jsonl") == ["https://github.com/me/app/pull/4", "https://github.com/me/lib/pull/12", "https://github.com/me/app/pull/3"]


def test_pull_requests_and_list_ids_do_not_stop_a_read():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        transcript(root, "-x-app", "s1", [
            call("Bash", "b1", command="gh pr create --fill"), {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "b1", "content": "https://github.com/me/app/pull/3"}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": ["b9"], "content": "https://github.com/me/app/pull/7"}]}},
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": ["b9"], "name": "Bash", "input": {"command": "gh pr create"}}]}}])
        assert agents.pull_requests(root / "projects/-x-app/s1.jsonl") == ["https://github.com/me/app/pull/3"]


def test_odd_records_do_not_stop_a_snapshot():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        now = time.time()
        transcript(root, "-x-app", "odd", [
            user("run it"), launch("t1", now - 60), call("Bash", "b1", command="pytest"),
            {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "b1", "content": "x", "is_error": True}]}},
            ["backgroundTaskId", "<task-id>", "tool_result", "Bash", "/pull/"],
            {"type": "user", "sessionId": ["s"], "message": {"content": [{"type": "tool_result", "tool_use_id": ["x"], "content": "/pull/"}]}},
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": ["x"], "name": "Bash", "input": {"command": "pytest"}}]}}])
        agents.listing = lambda: [{"sessionId": "odd", "cwd": "/x/app", "name": "Odd", "status": "idle", "pid": 7}]
        a = agents.snapshot()["rooms"][0]["agents"][0]
        assert (a["state"], a["trouble"]) == ("Waiting", True), "the background command and the failed check still count"


DEEP = "[" * 200_000 + "]" * 200_000  # json.loads raises RecursionError for it, on every Python version


def test_a_log_line_nested_too_deeply_is_skipped():
    """Two logs with the same good lines, one with deep lines between them, read the same."""
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        now = time.time()
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(now))
        good = [named("Shop", "chan_01Shop"), spawned("session_01Lead"), user("fix it"), {"type": "ai-title", "aiTitle": "Fix the header"}, launch("t1", now - 60),
                call("TodoWrite", "p1", todos=[{"content": "a", "status": "completed"}, {"content": "b", "status": "pending"}]),
                call("Bash", "b1", command="gh pr create --fill"),
                {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "b1", "content": "https://github.com/me/app/pull/3"}]}},
                {**text("Done."), "timestamp": stamp}]
        good[-1]["message"].update(id="m1", usage={"input_tokens": 40, "output_tokens": 2})
        twins = [compact({**rec, "deep": "@"}).replace('"@"', DEEP) for rec in good]  # each kind of line a reader looks for, too deep to read
        transcript(root, "-x-app", "plain", good)
        transcript(root, "-x-app", "other", good)
        # A twin stands before its good line. The coordinator is looked for in the first 1,000,000 bytes only, so two twins fit before its note.
        (root / "projects/-x-app/deep.jsonl").write_text("".join(f"{twin}\n{compact(rec)}\n" for twin, rec in zip(twins, good)))
        agents.listing = lambda: [{"sessionId": sid, "cwd": "/x/app", "name": "app-1", "status": "idle", "pid": 7} for sid in ("plain", "deep", "other")]
        for sid in ("plain", "deep", "other"):
            (root / "sessions" / f"{sid}.json").write_text(json.dumps({"sessionId": sid, "nameSource": "derived"}))
        agents._usage.clear()
        rows = {a["id"]: {**a, "id": None, "since": None, "link": None} for room in agents.snapshot()["rooms"] for a in room["agents"]}
        assert rows.keys() >= {"plain", "deep", "other"}, "one log with such a line takes nobody off the board"
        assert rows["deep"] == rows["plain"], (rows["deep"], rows["plain"])
        assert rows["plain"]["name"] == "Fix the header" and rows["plain"]["state"] == "Waiting" and rows["plain"]["progress"] == [1, 2], rows["plain"]
        logs = [root / f"projects/-x-app/{sid}.jsonl" for sid in ("plain", "deep")]
        assert [agents.pull_requests(log) for log in logs] == [["https://github.com/me/app/pull/3"]] * 2
        assert [agents.coordinator(log) for log in logs] == ["chan_01Shop"] * 2
        assert agents.tokens(now)["total"] == 3 * 42, "the reply in each log counts"
        (root / "projects/-x-app/first.jsonl").write_text("\n".join([twins[2], compact(user("Add a dark mode."))]) + "\n")
        assert agents._first_request((root / "projects/-x-app/first.jsonl").read_bytes().split(b"\n")) == "Add a dark mode."


def test_files_nested_too_deeply_count_as_damaged():
    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(agents, "PLAN", Path(tmp) / "plan.json"):
        root = use_root(tmp)
        (root / "sessions/a.json").write_text(DEEP)
        (root / "sessions/b.json").write_text('{"sessionId": "b"}')
        assert list(agents.session_info()) == ["b"]
        for broken in ('{"half": ', DEEP):
            try:
                assert not agents.parse(broken), "nothing is read from it"
            except ValueError:
                continue
            raise AssertionError("damaged text raises ValueError, so every reader skips it")
        agents.PLAN.write_text(DEEP)
        assert agents.plan(100) is None
        sub = root / "projects/-x-app/p1/subagents"
        sub.mkdir(parents=True)
        (sub / "agent-k.jsonl").write_text(compact(text("hi", model="claude-sonnet-5-5")) + "\n")
        (sub / "agent-k.meta.json").write_text(DEEP)
        assert [(s["name"], s["model"]) for s in agents.subagents("p1", time.time())] == [("Subagent", "Sonnet 5.5")]
        folder = root / "shop"
        folder.mkdir()
        line = json.dumps({"at": NOON, "id": "a", "name": "A", "project": "pals", "family": "opus", "seconds": 5, "folder": str(folder)})
        places.HISTORY.write_text(f"{DEEP}\n{line}\n{DEEP}\n")
        assert agents.label(folder) == "pals", "the good line still names the room"
        assert agents.recap(places.HISTORY, NOON)["seconds"] == 5


def test_a_tool_call_nested_deeper_than_a_function_can_call_itself():
    value = ["last"]
    for n in range(5000):
        value = [f"{n}", value]
    assert list(agents._strings({"a": ["x", {"b": "y"}], "c": "z"})) == ["x", "y", "z"], "in the order they are written"
    assert list(agents._strings(value)) == [*(f"{n}" for n in reversed(range(5000))), "last"]
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        (root / "shop/.git").mkdir(parents=True)
        line = compact(call("Edit", "e1", deep="@")).replace('"@"', "[" * 5000 + json.dumps(f"{root}/shop/a.py") + "]" * 5000)
        transcript(root, "-x-app", "s1", [user("fix it")])
        with (root / "projects/-x-app/s1.jsonl").open("a") as f:
            f.write(line + "\n")
        agents.listing = lambda: [{"sessionId": sid, "cwd": "/x/app", "name": sid, "status": "busy", "pid": 7} for sid in ("s1", "s2")]
        assert {a["id"] for room in agents.snapshot()["rooms"] for a in room["agents"]} == {"s1", "s2"}
        readable = sys.version_info >= (3, 12)  # older Pythons read about 990 levels and skip the line
        assert agents.recent_projects(root / "projects/-x-app/s1.jsonl") == ([["shop"]] if readable else [])


def test_a_result_too_deep_to_write_back_is_skipped():
    """Newer Pythons read text nested more deeply than they can write: on a Mac, 3.15 reads 120,000 levels and writes 104,000."""
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        made = lambda id, content: {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": id, "content": content}]}}
        log = root / "projects/-x-app/s1.jsonl"
        transcript(root, "-x-app", "s1", [call("Bash", "b1", command="gh pr create"), made("b1", "https://github.com/me/app/pull/3"), made("b2", ["deep", "/pull/"])])
        with log.open("a") as f:
            f.write(compact(made("b3", ["@", "/pull/"])).replace('"@"', "[" * 120_000 + "]" * 120_000) + "\n")
        real = json.dumps

        def dumps(value, **kw):  # the same failure on every Python
            if value == ["deep", "/pull/"]:
                raise RecursionError
            return real(value, **kw)
        assert agents.pull_requests(log) == ["https://github.com/me/app/pull/3"]
        with mock.patch.object(json, "dumps", dumps):
            assert agents.pull_requests(log) == ["https://github.com/me/app/pull/3"]


def test_idle_agents_go_home_after_half_an_hour():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        now = time.time()
        listing = []
        for sid, project, status, minutes in [("i29", "app", "idle", 29), ("i31", "app", "idle", 31), ("w5", "app", "busy", 300),
                                              ("q5", "app", "waiting", 300), ("h40", "app", "idle", 40), ("solo", "solo", "idle", 90)]:
            transcript(root, f"-x-{project}", sid, [text("hi")])
            (root / "sessions" / f"{sid}.json").write_text(json.dumps({"sessionId": sid, "statusUpdatedAt": (now - minutes * 60) * 1000}))
            listing.append({"sessionId": sid, "cwd": f"/x/{project}", "name": sid, "status": status})
        helper = root / "projects" / "-x-app" / "h40" / "subagents" / "agent-1.jsonl"
        helper.parent.mkdir(parents=True)
        helper.write_text(json.dumps(text("busy")) + "\n")
        agents.listing = lambda: listing
        s = agents.snapshot()
        assert [a["name"] for a in s["rooms"][0]["agents"]] == ["h40", "i29", "q5", "w5"], "29 minutes, Working, Needs you and a running helper stay"
        assert [(a["name"], a["project"]) for a in s["home"]] == [("i31", "app"), ("solo", "solo")]
        assert [r["project"] for r in s["rooms"]] == ["app"], "a room with nobody left is gone"
        assert agents.detail("solo")["name"] == "solo", "the details answer for an agent at home"


def test_idle_without_a_status_time_uses_the_transcript():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        for sid, age in (("old", 3600), ("new", 60)):
            transcript(root, "-x-app", sid, [text("hi")])
            os.utime(root / "projects" / "-x-app" / f"{sid}.jsonl", (time.time() - age,) * 2)
        agents.listing = lambda: [{"sessionId": s, "cwd": "/x/app", "name": s, "status": "idle"} for s in ("old", "new")]
        s = agents.snapshot()
        assert [a["name"] for a in s["home"]] == ["old"] and [a["name"] for a in s["rooms"][0]["agents"]] == ["new"]
        assert agents.describe({"sessionId": "none", "status": "busy"}, time.time(), {}, None, agents.EMPTY)["since"] is None, "work keeps its own timing"


def aged(path, seconds):
    os.utime(path, (time.time() - seconds,) * 2)


def test_going_home_looks_at_helpers_and_the_status_word():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        now = time.time()
        listing = []
        for sid, status, pid, minutes in [("quiet", "idle", 1, 40), ("late", "idle", 1, 40), ("run", "running", 1, 40), ("bare", None, None, 40), ("nopid", "running", None, 40)]:
            transcript(root, "-x-app", sid, [text("hi")])
            if sid != "bare":
                (root / "sessions" / f"{sid}.json").write_text(json.dumps({"sessionId": sid, "statusUpdatedAt": (now - minutes * 60) * 1000}))
            aged(root / "projects" / "-x-app" / f"{sid}.jsonl", 40 * 60 if sid == "bare" else 10)
            listing.append({"sessionId": sid, "cwd": "/x/app", "name": sid, **({"status": status} if status else {}), **({"pid": pid} if pid else {})})
        for sid, silent in (("quiet", 5), ("late", 31)):  # a helper that stopped writing, not counted as running any more
            log = root / "projects" / "-x-app" / sid / "subagents" / "agent-1.jsonl"
            log.parent.mkdir(parents=True)
            log.write_text(json.dumps(text("busy")) + "\n")
            aged(log, silent * 60)
        agents.listing = lambda: listing
        s = agents.snapshot()
        assert [a["name"] for a in s["rooms"][0]["agents"]] == ["quiet", "run"], "a helper that wrote 5 minutes ago and a live process with an unknown word stay"
        assert sorted(a["name"] for a in s["home"]) == ["bare", "late", "nopid"]
        by = {a["name"]: a for a in s["home"]}
        assert by["late"]["since"] == (root / "projects" / "-x-app" / "late" / "subagents" / "agent-1.jsonl").stat().st_mtime, "the list says when the last sign of life was: its helper's"
        assert by["bare"]["since"] == (root / "projects" / "-x-app" / "bare.jsonl").stat().st_mtime, "without a status time the transcript time is the sign"
        log = agents.transcript(listing[3]["sessionId"])
        assert agents.describe(listing[3], now, {}, log, agents._cached(log))["since"] is None, "describe keeps what Claude Code says"


def make_repo(parent, name, worktree_of=None):
    """An invented repository: a .git folder, or a .git file pointing into `worktree_of` the way a git worktree does."""
    d = Path(parent) / name
    d.mkdir(parents=True)
    (d / ".git").write_text(f"gitdir: {worktree_of}/.git/worktrees/{name}\n") if worktree_of else (d / ".git").mkdir()
    return d


if __name__ == "__main__":
    sys.modules["test_agents"] = sys.modules["__main__"]  # the other test files import their helpers from here
    no_data = tempfile.TemporaryDirectory()
    others = [__import__(p.stem) for p in sorted(Path(__file__).parent.glob("test_*.py")) if p.stem != "test_agents"]
    for name, fn in [*globals().items(), *(item for m in others for item in vars(m).items())]:
        if name.startswith("test_") and callable(fn):
            places._labels.clear(), places._known.clear()  # room names outlive a test's folders
            places._loaded[0], agents._lookup = False, None
            agents.DATA = Path(no_data.name) / "missing"
            places.HISTORY, agents.PLAN = agents.DATA / "history.jsonl", agents.DATA / "plan.json"
            try:
                fn()
            except SystemExit:
                print(f"{getattr(fn, '__module__', None) or '<unknown>'}.{name}", file=sys.stderr, flush=True)
                raise
    print("ok")
