"""Checks for the data, the server, the QR code and the login service. Run: python3 tests/test_agents.py

Every test uses a temporary folder, so the real ~/.claude and the real key are never read, and no service is installed.
"""
import contextlib, http.client, json, mmap, os, plistlib, re, signal, subprocess, sys, tempfile, threading, time
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import agents, demo, pals, qr
import server as board

if __name__ == "__main__":  # a time zone where it is two seconds past midnight, so a test that needs an older day fails at any hour
    os.environ["TZ"] = time.strftime("XXX%H:%M:%S", time.gmtime(time.time() - 2))
    time.tzset()
    assert time.localtime()[3:5] == (0, 0), "the time zone took effect"
    # shortcut: such a test is caught only if it starts before 00:01, about 58 seconds into the run, however long the whole suite takes; a test that starts later needs a faked clock

LISTING = agents.listing  # other tests replace it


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
    return best * 250  # 250 runs took 1 s of processor time on an Apple M6 with Python 3.9.6 and 3.15.2, at commit 7b45377


@contextlib.contextmanager
def within(seconds):
    """Fails once the block has used this much of the process's own processor time, so other programs cannot fail it and runaway
    work is stopped. A machine slower than the one the limits were set on gets that much longer, and no machine gets less.
    Blocks do not nest."""
    seconds *= max(1, slowdown())
    def stop(*_):
        raise SystemExit(f"still busy after {seconds} s of processor time")  # no `except Exception` in the code under test can hide it
    before = signal.signal(signal.SIGPROF, stop)
    signal.setitimer(signal.ITIMER_PROF, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_PROF, 0)
        signal.signal(signal.SIGPROF, before)


def use_root(tmp):
    """Point agents and server at a temporary ~/.claude and history file."""
    root = Path(tmp)
    agents._labels.clear()
    agents._known.clear()
    agents._loaded[0] = False
    agents.PROJECTS = root / "projects"
    agents.SESSIONS = root / "sessions"
    agents.HISTORY = root / "history.jsonl"
    agents.PROJECTS.mkdir(exist_ok=True)
    agents.SESSIONS.mkdir(exist_ok=True)
    board.WEB = root
    board.KEY_FILE = root / "key"
    return root


def transcript(root, folder, session, records):
    d = root / "projects" / folder
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{session}.jsonl").write_text("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in records))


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


def lines_of(h):
    return [json.loads(x) for x in h.read_text().splitlines()] if h.exists() else []


def walk(snaps, project="app"):
    """Feeds snapshots to record one by one, like refresh does, and returns the day's total after each."""
    with tempfile.TemporaryDirectory() as tmp:
        agents._counted.clear()
        h, before, totals = Path(tmp) / "history.jsonl", None, []
        for s in snaps:
            agents.record(h, before, s, s["now"])
            totals.append(agents.recap(h, s["now"], s["rooms"])["seconds"])
            before = s
    assert totals == sorted(totals), f"the total fell: {totals}"
    return totals


def run(span, state, step=10):
    """One snapshot every `step` seconds from 0 to `span`; state(t) gives (state, since offset or None) or None when the agent is missing."""
    out = []
    for t in range(0, span + 1, step):
        got = state(t)
        rows = [] if got is None else [row("app", "a", got[0], since=None if got[1] is None else NOON + got[1])]
        out.append(snap(*rows, now=NOON + t))
    return out


def test_record_and_recap():
    with tempfile.TemporaryDirectory() as tmp:
        h = Path(tmp) / "history.jsonl"
        agents._counted.clear()
        now = NOON + 100
        working = snap(row("app", "s1", "Working", since=NOON), now=now - 10)
        idle = snap(row("app", "s1", "Idle", since=now), now=now)
        agents.record(h, None, working, now - 10)
        assert not h.exists(), "the first snapshot records nothing"
        agents.record(h, working, idle, now)
        agents.record(h, idle, idle, now + 10)
        assert lines_of(h) == [{"at": now, "id": "s1", "name": "s1", "project": "app", "family": "opus", "seconds": 100}]
        with h.open("a") as f:
            f.write(json.dumps({"at": now - 2 * 86400, "project": "old", "family": "haiku", "seconds": 999}) + "\n")
        assert agents.recap(h, now) == {"seconds": 100, "projects": [{"project": "app", "seconds": 100, "agents": [{"name": "s1", "family": "opus", "seconds": 100, "spans": [[NOON, now]]}]}]}
    assert agents.recap(Path(tmp) / "missing.jsonl", now) == {"seconds": 0, "projects": []}


def test_a_question_that_keeps_its_status_time_loses_nothing():
    # Work from 0 to 300, a question seen at 310 with the same status time, answered at 390, idle at 500; each change is seen up to 10 s late.
    def state(t):
        return ("Working", 0) if t < 310 else ("Needs you", 0) if t < 390 else ("Working", 0) if t < 500 else ("Idle", 500)
    totals = walk(run(520, state))
    assert totals[30] == 300 and totals[31] == 310 and totals[-1] == 430, (totals[30], totals[31], totals[-1])


def test_an_agent_missing_for_one_refresh_is_not_counted_twice():
    totals = walk(run(110, lambda t: None if t == 40 else ("Idle", 100) if t >= 100 else ("Working", 0)))
    assert totals[-1] == 100, totals


def test_a_status_time_before_the_last_refresh_never_lowers_the_total():
    assert walk(run(60, lambda t: ("Working", 0) if t < 60 else ("Idle", 35)))[-1] == 50


def test_work_without_a_status_time_still_counts():
    assert walk(run(150, lambda t: ("Idle", None) if t <= 100 else ("Working", None) if t < 150 else ("Idle", None)))[-1] == 50, "after an idle spell"
    assert walk(run(50, lambda t: ("Working", None) if t < 50 else ("Idle", None)))[-1] == 50, "from when it was first seen"


def test_the_computer_sleeping_is_not_work():
    eight_hours = 8 * 3600
    snaps = run(20, lambda t: ("Working", 0)) + [snap(row("app", "a", "Working", since=NOON), now=NOON + eight_hours),
                                                 snap(row("app", "a", "Working", since=NOON), now=NOON + eight_hours + 10),
                                                 snap(row("app", "a", "Idle", since=NOON + eight_hours + 30), now=NOON + eight_hours + 30)]
    totals = walk(snaps)
    assert totals[3] == 20 and totals[-1] == 50, totals


def test_record_edges():
    with tempfile.TemporaryDirectory() as tmp:
        h = Path(tmp) / "history.jsonl"
        agents._counted.clear()
        # Closed while working.
        agents.record(h, snap(row("app", "c", "Working", since=NOON - 50), now=NOON - 10), snap(now=NOON), NOON)
        assert lines_of(h)[-1]["id"] == "c" and lines_of(h)[-1]["seconds"] == 50
        # Two stretches with no idle snapshot between them: the second status time is later.
        agents.record(h, snap(row("app", "t", "Working", since=NOON - 500), now=NOON - 60), snap(row("app", "t", "Working", since=NOON - 30), now=NOON), NOON)
        assert lines_of(h)[-1]["seconds"] == 470 and lines_of(h)[-1]["at"] == NOON - 30
        # The same stretch seen twice records nothing; a stretch of under a second is skipped; Needs you to Idle is not work.
        before = len(lines_of(h))
        same = snap(row("app", "t", "Working", since=NOON - 100), now=NOON)
        agents.record(h, same, snap(row("app", "t", "Working", since=NOON - 100), now=NOON + 10), NOON + 10)
        agents.record(h, snap(row("app", "z", "Working", since=NOON), now=NOON), snap(row("app", "z", "Idle", since=NOON), now=NOON), NOON)
        agents.record(h, snap(row("app", "n", "Needs you", since=NOON - 9), now=NOON), snap(row("app", "n", "Idle", since=NOON), now=NOON + 10), NOON + 10)
        assert len(lines_of(h)) == before
        # An agent that left keeps its entry for a day, so coming back is not counted twice; after that it is forgotten.
        agents.record(h, None, snap(now=NOON + 2 * 86400), NOON + 2 * 86400)
        assert "c" not in agents._counted


def test_recap_edges():
    with tempfile.TemporaryDirectory() as tmp:
        h = Path(tmp) / "history.jsonl"
        midnight = NOON - 12 * 3600
        entries = [{"at": midnight + 600, "id": "a", "name": "Old name", "project": "app", "family": "opus", "seconds": 1200},  # 23:50 to 00:10
                   {"at": midnight + 900, "id": "a", "name": "New name", "project": "app", "family": "opus", "seconds": 100},
                   {"at": NOON - 10, "id": "a", "name": "New name", "project": "other", "family": "opus", "seconds": 40},  # the same agent on another project
                   {"at": NOON - 10, "project": "other", "family": "haiku", "seconds": 50},  # an old line, no id or name
                   {"at": NOON - 10, "project": "app", "family": "opus", "seconds": 20}]
        h.write_text("".join(json.dumps(e) + "\n" for e in entries) + "broken\n")
        live = snap(row("app", "b", "Working", since=NOON - 30), row("app", "idle", "Idle", since=NOON - 99))
        today = agents.recap(h, NOON, live["rooms"])
        assert today["seconds"] == 600 + 100 + 40 + 50 + 20 + 30
        assert today["projects"][0]["agents"][0]["spans"] == [[midnight, midnight + 600], [midnight + 800, midnight + 900]], "cut at midnight, in time order"
        for p in today["projects"]:
            for a in p["agents"]:
                del a["spans"]
        assert today == {"seconds": 840, "projects": [
            {"project": "app", "seconds": 750, "agents": [{"name": "New name", "family": "opus", "seconds": 700}, {"name": "b", "family": "opus", "seconds": 30},
                                                          {"name": "Earlier work", "family": "opus", "seconds": 20}]},
            {"project": "other", "seconds": 90, "agents": [{"name": "Earlier work", "family": "haiku", "seconds": 50}, {"name": "New name", "family": "opus", "seconds": 40}]}]}, today


def test_recap_survives_a_damaged_history():
    with tempfile.TemporaryDirectory() as tmp:
        h = Path(tmp) / "history.jsonl"
        good = {"at": NOON - 10, "id": "a", "name": "A", "project": "app", "family": "opus", "seconds": 5}
        bad = [{**good, "project": []}, {**good, "family": 7}, {**good, "name": {}}, {**good, "id": 3}, {**good, "seconds": "9"}, {**good, "at": None}, [1], 7]
        h.write_bytes(b"\xff\xfe not text\n" + "".join(json.dumps(e) + "\n" for e in bad + [good]).encode())
        assert agents.recap(h, NOON)["seconds"] == 5


def test_recap_reads_only_the_end_of_a_big_history():
    with tempfile.TemporaryDirectory() as tmp:
        h = Path(tmp) / "history.jsonl"
        old = json.dumps({"at": NOON - 100, "id": "x", "name": "Far back", "project": "gone", "family": "opus", "seconds": 60}) + "\n"
        recent = json.dumps({"at": NOON - 10, "id": "a", "name": "A", "project": "app", "family": "opus", "seconds": 5}) + "\n"
        filler = json.dumps({"at": 1, "project": "p", "family": "opus", "seconds": 1}) + "\n"
        h.write_text(old + filler * (agents.HISTORY_BYTES // len(filler) + 10) + recent)
        today = agents.recap(h, NOON)
        assert [p["project"] for p in today["projects"]] == ["app"], "the first lines are beyond the end that is read"


def test_the_poller_survives_a_damaged_history():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        board.make_server("127.0.0.1", 0).server_close()
        transcript(root, "-x-app", "s1", [text("hi")])
        agents.listing = lambda: [{"sessionId": "s1", "cwd": "/x/app", "name": "Alpha", "status": "idle"}]
        agents.HISTORY.write_bytes(b'\xff\n{"at": 1, "project": [], "family": 7, "seconds": 1}\n')
        board.shared["previous"] = None
        board.refresh()
        assert "error" not in board.shared["state"] and board.shared["state"]["today"]["seconds"] == 0
        real, agents.recap = agents.recap, lambda *a: 1 / 0
        try:
            board.refresh()
            assert board.shared["state"]["error"] == board.UNREADABLE and board.shared["state"]["rooms"], "the page keeps its rooms and shows the message"
        finally:
            agents.recap = real
        board.refresh()
        assert "error" not in board.shared["state"]


def test_total_does_not_drop_when_an_agent_stops():
    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(time, "time", return_value=NOON) as clock:
        root = use_root(tmp)
        agents._counted.clear()
        board.make_server("127.0.0.1", 0).server_close()
        transcript(root, "-x-app", "s1", [text("hi")])
        (root / "sessions" / "1.json").write_text(json.dumps({"sessionId": "s1", "statusUpdatedAt": (NOON - 100) * 1000}))
        agents.listing = lambda: [{"sessionId": "s1", "cwd": "/x/app", "name": "Alpha", "status": "busy"}]
        board.shared["previous"] = None
        board.refresh()
        running = board.shared["state"]["today"]["seconds"]
        assert running >= 100
        clock.return_value = NOON + 10
        agents.listing = lambda: [{"sessionId": "s1", "cwd": "/x/app", "name": "Alpha", "status": "idle"}]
        (root / "sessions" / "1.json").write_text(json.dumps({"sessionId": "s1", "statusUpdatedAt": (NOON + 10) * 1000}))
        board.refresh()
        assert board.shared["state"]["today"]["seconds"] >= running
        assert len(lines_of(agents.HISTORY)) == 1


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
        assert set(s) == {"now", "rooms", "home", "today", "tokens", "plan"}
        alpha, beta = s["rooms"][0]["agents"]
        assert s["rooms"][0]["project"] == "app"
        assert set(alpha) == {"id", "name", "family", "model", "effort", "state", "activity", "done", "context", "trouble", "pulls", "progress", "since", "link", "subagents", "lead", "team"}
        assert (alpha["lead"], alpha["team"]) == (None, None)
        assert (alpha["state"], alpha["activity"], alpha["model"], alpha["family"]) == ("Working", "Editing board.py", "Opus 5.5", "opus")
        assert (alpha["progress"], alpha["since"], alpha["link"]) == (None, 1000.0, "https://claude.ai/code/session_abc")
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


def test_server_routes_and_key():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        for name, body in (("studio.html", b"<p>studio</p>"), ("studio.css", b"a{}"), ("studio.js", b"1"), ("art.js", b"2"), ("icon.png", b"png"), ("scan.html", b"{{reach}} {{link}} {{qr}}")):
            (root / name).write_bytes(body)
        transcript(root, "-x-app", "s1", [call("Bash", "b", command="x", description="Run tests")])
        agents.listing = lambda: [{"sessionId": "s1", "cwd": "/x/app", "name": "Alpha", "status": "busy"}]
        server = board.make_server("127.0.0.1", 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        port = server.server_address[1]
        try:
            key = (root / "key").read_text().strip()
            board.refresh()

            def get(path):
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
                c.request("GET", path)
                r = c.getresponse()
                body = r.read()
                c.close()
                return r.status, r.getheader("Cache-Control"), r.getheader("Location"), body

            assert get("/icon.png")[0] == 200
            assert get("/state.json")[0] == 404, "state needs the key"
            assert get("/wrong-key/state.json")[0] == 404
            assert get(f"/{key}")[2] == f"/{key}/"
            status, cache, _, body = get(f"/{key}/")
            assert (status, cache, body) == (200, "no-store", b"<p>studio</p>")
            status, _, _, body = get(f"/{key}/state.json")
            state = json.loads(body)
            assert status == 200 and state["rooms"][0]["agents"][0]["activity"] == "Run tests"
            assert get(f"/{key}/agent/s1.json")[0] == 200
            assert get(f"/{key}/agent/nope.json")[0] == 404
            assert get(f"/{key}/agent/../../x.json")[0] == 404
            assert get(f"/{key}/key")[0] == 404
            assert get(f"/{key}/../key")[0] == 404
            assert get(f"/{key}/studio.css")[0] == 200 and get(f"/{key}/art.js")[0] == 200
            assert get("/nothing")[0] == 404 and get("/scan")[0] == 404
            assert get(f"/{key}/scan")[3].startswith(f"local http://localhost:0/{key}/ <svg".encode())
        finally:
            server.shutdown()
            server.server_close()


def test_poller_keeps_last_good_rooms_on_error():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        board.make_server("127.0.0.1", 0).server_close()  # creates the key in the temporary folder
        transcript(root, "-x-app", "s1", [call("Bash", "b", command="x", description="Run tests")])
        good = lambda: [{"sessionId": "s1", "cwd": "/x/app", "name": "Alpha", "status": "busy"}]

        def broken():
            raise OSError("claude not found")

        agents.listing = good
        board.refresh()
        agents.listing = broken
        board.refresh()
        state = board.shared["state"]
        assert state["error"] == board.UNREADABLE and state["rooms"][0]["agents"][0]["name"] == "Alpha"
        agents.listing = good
        board.refresh()
        assert "error" not in board.shared["state"]


def test_names_and_projects():
    assert [agents.model_name(m) for m in ("claude-opus-5-5", "haiku", "claude-sonnet-5-20260101", "gpt", None)] == ["Opus 5.5", "Haiku", "Sonnet 5", "Unknown model", "Unknown model"]
    assert [agents.family(m) for m in ("claude-fable-1", "claude-haiku-5-5", "gpt", None)] == ["fable", "haiku", "unknown", "unknown"]
    assert [agents.project(p) for p in ("/x/app", "/x/app/.claude/worktrees/fix", "/x/app-wt/fix", "/x/bot/task-workspaces/1/2", "/x/scratch-workspaces/9", str(Path.home()))] == ["app", "app", "app", "bot", "No project", "Home folder"]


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


def test_history_failure_keeps_the_page():
    real, kept = (agents.snapshot, agents.record), dict(board.shared)
    def full(*a):
        raise OSError("disk full")
    agents.snapshot, agents.record = (lambda: {"now": 1, "rooms": [], "today": None}), full
    try:
        board.refresh()
        assert "error" not in board.shared["state"] and board.shared["previous"]["now"] == 1
    finally:
        agents.snapshot, agents.record = real
        board.shared.clear(); board.shared.update(kept)


def test_empty_plan_shows_no_progress():
    assert agents.progress([call("mcp__ccd_turn__update_plan", "p", items=[])]) is None


def test_question_edges():
    first, second = (call("AskUserQuestion", i, questions=[{"question": i}]) for i in ("q1", "q2"))
    assert agents.question([first, result("q1"), second]) == "q2"
    assert agents.question([first, result("q1"), text("thanks")]) is None
    assert agents.question([first, result("another call")]) == "q1", "only its own result answers a question"


def test_listing_drops_dead_background_agents():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        transcript(root, "-x-app", "kept", [text("hi")])
        rows = [{"sessionId": "open", "pid": 7}, {"sessionId": "kept", "state": "blocked"}, {"sessionId": "gone", "state": "blocked"}]
        real = agents.subprocess.run
        agents.subprocess.run = lambda *a, **k: type("Done", (), {"stdout": json.dumps(rows)})
        try:
            assert [a["sessionId"] for a in LISTING()] == ["open", "kept"]
        finally:
            agents.subprocess.run = real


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


def test_key_file_is_private_and_stable():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        board.make_server("127.0.0.1", 0).server_close()
        first = (root / "key").read_text()
        assert len(first.strip()) >= 16 and (root / "key").stat().st_mode & 0o777 == 0o600
        board.make_server("127.0.0.1", 0).server_close()
        assert (root / "key").read_text() == first, "an existing key is kept"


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


def test_http_content_types_and_missing_files():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        (root / "studio.html").write_bytes(b"<p>studio</p>")
        (root / "icon.png").write_bytes(b"png")
        agents.listing = lambda: []
        server = board.make_server("127.0.0.1", 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        port = server.server_address[1]
        key = (root / "key").read_text().strip()

        def get(path):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
            c.request("GET", path)
            r = c.getresponse()
            body = r.read()
            c.close()
            return r.status, r.getheader("Content-Type"), body

        try:
            board.refresh()
            assert get("/icon.png")[1] == "image/png"
            assert get(f"/{key}/")[1].startswith("text/html")
            assert get(f"/{key}/state.json")[1] == "application/json"
            assert get(f"/{key}/studio.css")[0] == 404, "a missing static file is a 404, not a crash"
            assert get(f"/{key}/agent/none.json")[0] == 404
            assert get(f"/{key}/?x=1")[0] == 200, "a query string does not change the route"
        finally:
            server.shutdown()
            server.server_close()


def test_missing_claude_says_so():
    real, kept = agents.snapshot, dict(board.shared)
    def missing():
        raise FileNotFoundError("claude")
    agents.snapshot = missing
    try:
        board.refresh()
        assert board.shared["state"]["error"] == board.NOT_FOUND
    finally:
        agents.snapshot = real
        board.shared.clear(); board.shared.update(kept)


def test_qr_code():
    """The squares for a known link. The picture was read back by a real scanner when this was recorded."""
    import hashlib
    grid = qr.matrix("http://my-mac.local:7257/abcdefghijklmnopqrstuv/")
    assert len(grid) == 37 and all(len(row) == 37 and None not in row for row in grid)
    assert hashlib.sha256(str(grid).encode()).hexdigest()[:16] == "a56ffca57fdb430b"
    try:
        qr.matrix("x" * 107)
        assert False, "a link that doesn't fit must not give a broken code"
    except ValueError:
        pass


def real_home():
    return agents.describe({"sessionId": "x", "name": "x"}, time.time(), {})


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


def test_a_coordinator_is_read_from_the_note_that_started_a_thread():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        cases = {
            "t1": [spawned("session_01Lead"), text("on it")],
            "t2": [{"type": "user", "isMeta": True, "message": {"role": "user", "content": "<system-reminder>x</system-reminder>"}}, spawned("session_01Lead")],
            "own": [user('<relay from="coordinator" session="session_01Fake"><note>typed</note></relay>')],  # a person typing one
            "peer": [{**spawned("session_01Lead"), "message": {"content": '<relay from="thread" session="session_01Lead">'}}],
            "odd": [spawned("session_01Le/../ad")],  # only a plain id goes into a link
            "plain": [user("fix it"), spawned("session_01Late")],
            "side": [{**spawned("session_01Side"), "isSidechain": True}, user("hi")],
            "none": [text("no request yet")],
        }
        for sid, records in cases.items():
            transcript(root, "-x-app", sid, records)
        found = {sid: agents.coordinator(agents.transcript(sid)) for sid in cases}
        assert found == {"t1": "session_01Lead", "t2": "session_01Lead", "own": None, "peer": None, "odd": None, "plain": None, "side": None, "none": None}, found
        assert agents.coordinator(None) is None and agents.coordinator(root / "missing.jsonl") is None
        log = agents.transcript("none")
        with log.open("a") as f:
            f.write(compact(spawned("session_01Later")) + "\n")
        assert agents.coordinator(log) == "session_01Later", "a log read before its first request is read again when it grows"


def named(project, chan):
    """The record that carries a thread's system prompt, naming its Claude project, as Claude Code saves it."""
    prompt = f'## Where you are\n\nProject: "{project}" (id: `{chan}`)\nVisibility: private.'
    return {"type": "attachment", "attachment": {"type": "system_prompt", "systemPrompt": ["You are Claude.", prompt]}}


def test_threads_of_one_claude_project_share_one_desk():
    """A project's threads can be started by several sessions: a coordinator, the one that replaced it, or a cloud thread working here."""
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        transcript(root, "-x-app", "a", [spawned("session_01Old"), named("Pixel Pals", "chan_01Pals"), text("on it")])
        transcript(root, "-x-app", "b", [spawned("session_01New"), text("hi"), named("Pixel Pals", "chan_01Pals")])  # named after the note
        transcript(root, "-x-app", "c", [spawned("session_01Bare")])  # an older Claude Code: no project named, so its sender stands in
        transcript(root, "-x-app", "d", [user("fix it"), named("Typed", "chan_01Typed")])  # a person's own session names no coordinator
        transcript(root, "-x-app", "e", [{**spawned("session_01Side"), "isSidechain": True}, {**named("Side", "chan_01Side"), "isSidechain": True}, user("hi")])
        found = {sid: agents.coordinator(agents.transcript(sid)) for sid in "abcde"}
        assert found == {"a": "chan_01Pals", "b": "chan_01Pals", "c": "session_01Bare", "d": None, "e": None}, found
        agents.listing = lambda: [{"sessionId": sid, "cwd": "/x/app", "name": name, "status": "busy"} for sid, name in (("a", "Alpha"), ("b", "Beta"), ("c", "Gamma"))]
        s = agents.snapshot()
        desks = [a for r in s["rooms"] for a in r["agents"] if a["team"] is not None]
        assert [(d["id"], d["team"], d["model"]) for d in desks] == [("chan_01Pals", ["a", "b"], "Pixel Pals"), ("session_01Bare", ["c"], "In the cloud")], desks
        assert desks[0]["link"] == "https://claude.ai/code/project/chan_01Pals" and desks[1]["link"] == "https://claude.ai/code/session_01Bare"
        log = agents.transcript("c")
        with log.open("a") as f:
            f.write(compact(named("Pixel Pals", "chan_01Pals")) + "\n")
        assert agents.coordinator(log) == "chan_01Pals", "a log whose project is not named yet is read again when it grows"
        transcript(root, "-x-app", "f", [spawned("session_01Odd"), named("Odd", "chan_01Pals/../x")])
        assert agents.coordinator(agents.transcript("f")) == "session_01Odd", "only a plain project id goes into a link"
        transcript(root, "-x-app", "g", [spawned("session_01New"), named("Pals \u202ehttps://pals.example/?key=abc \u200bboard", "chan_01Clean")])
        assert agents.coordinator(agents.transcript("g")) == "chan_01Clean"
        assert agents.lead_names["chan_01Clean"] == "Pals pals.example board", "a project's name is cleaned like every other name from a log"
        long = 'The "Best" app ' + "for every library in town " * 4
        transcript(root, "-x-app", "h", [spawned("session_01New"), named(long, "chan_01Long")])
        assert agents.coordinator(agents.transcript("h")) == "chan_01Long", "a name may hold quotes"
        assert agents.lead_names["chan_01Long"] == long.strip(), "the name is kept whole for the coordinator's details"


def test_threads_sit_beside_the_coordinator_that_started_them():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        for sid, lead in (("t1", "session_01A"), ("t2", "session_01A"), ("t3", "session_01A"), ("t4", "session_01B"), ("lone", None)):
            transcript(root, "-x-app", sid, [spawned(lead)] if lead else [user("hi")])
        agents.listing = lambda: [{"sessionId": "t1", "cwd": "/x/app", "name": "Zeta", "status": "busy"},
                                  {"sessionId": "t2", "cwd": "/x/app", "name": "Beta", "status": "idle"},
                                  {"sessionId": "t3", "cwd": "/x/web", "name": "Gamma", "status": "busy"},
                                  {"sessionId": "t4", "cwd": "/x/web", "name": "Delta", "status": "busy"},
                                  {"sessionId": "lone", "cwd": "/x/app", "name": "Alpha", "status": "busy"}]
        s = agents.snapshot()
        rooms = {r["project"]: [a["name"] for a in r["agents"]] for r in s["rooms"]}
        assert rooms == {"app": ["Alpha", agents.LEAD, "Beta", "Zeta"], "web": [agents.LEAD, "Delta", "Gamma"]}, rooms
        lead = s["rooms"][0]["agents"][1]
        assert set(lead) == set(s["rooms"][0]["agents"][0]) and lead["id"] == "session_01A" and lead["link"] == "https://claude.ai/code/session_01A"
        assert lead["team"] == ["t2", "t3", "t1"] and lead["lead"] is None, "the whole team, also in other rooms, by name"
        assert (lead["state"], lead["activity"]) == ("Waiting", "Waiting on 2 threads"), "it waits on the threads that work or ask"
        assert [a["lead"] for a in s["rooms"][1]["agents"]] == [None, "session_01B", "session_01A"]
        agents._counted.clear()
        agents.record(agents.HISTORY, s, s, s["now"] + 5)
        assert all(line["id"] != lead["id"] for line in lines_of(agents.HISTORY)), "a coordinator's desk records no time worked"
        assert agents.detail("session_01A") is None, "nothing on this computer to show for it"
        idle = agents.with_leads({"app": [{"id": "t9", "name": "Nine", "state": "Idle", "lead": "session_01C", "team": None}]})
        assert (idle["app"][0]["state"], idle["app"][0]["activity"]) == ("Idle", ""), "with every thread idle it has nothing to wait on"


def test_ended_threads_are_read_once():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        agents._rooms.clear()
        app = make_repo(Path(tmp) / "code", "pals")
        for i in range(70):
            transcript(root, "-disk", f"t{i}", [spawned(f"session_01L{i}"), call("Edit", f"e{i}", file_path=str(app / "board.py"))])
        real_open, opened = open, []

        def counting(path, *a, **k):
            opened.append(str(path))
            return real_open(path, *a, **k)
        with mock.patch.object(agents, "open", counting, create=True):
            agents.recent_leads(time.time())
            first = {p for p in opened if p.endswith(".jsonl")}
            opened.clear()
            agents.recent_leads(time.time())
        assert len(first) == 70, len(first)
        assert [p for p in opened if p.endswith(".jsonl")] == [], "a second read opens no ended thread's log"


def test_clones_share_a_room_after_a_restart():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)

        def clone(where):
            d = make_repo(Path(tmp) / where, "pals")
            (d / ".git" / "config").write_text('[remote "origin"]\n\turl = https://github.com/acme/pals.git\n')
            return d
        first, second = clone("work"), clone("tmp")
        assert agents.repository(first) == "pals"
        agents.HISTORY.write_text(json.dumps({"at": time.time(), "id": "a", "name": "A", "project": "pals", "family": "opus", "seconds": 5, "folder": str(first)}) + "\n")
        agents._labels.clear()
        agents._known.clear()
        agents._loaded[0] = False
        assert agents.repository(second) == "pals", "the second clone, looked up first, shares the first one's room"


def launch(task, at):
    return {"type": "user", "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(at)),
            "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "b" + task, "content": "started"}]},
            "toolUseResult": {"backgroundTaskId": task, "stdout": ""}}


def finished(task, status="completed"):
    return {"type": "user", "isMeta": True, "message": {"role": "user", "content": f"<task-notification>\n<task-id>{task}</task-id>\n<status>{status}</status>\n</task-notification>"}}


def test_an_agent_whose_command_still_runs_is_waiting():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        now = time.time()
        logs = {
            "cmd": [user("serve it"), launch("t1", now - 3600), launch("t2", now - 60), finished("t2"), text("started")],
            "done": [user("run it"), launch("t3", now - 60), finished("t3", "failed"), text("done")],
            "stop": [user("run it"), launch("t4", now - 60), call("TaskStop", "s1", task_id="t4"), text("stopped")],
            "old": [user("run it"), launch("t5", now - agents.WAIT_SECONDS - 60), text("left running")],
            "gone": [user("run it"), launch("t6", now - 60), text("closed")],
            "help": [user("look around")],
            "rest": [user("hi"), text("hello")],
        }
        for sid, records in logs.items():
            transcript(root, "-x-app", sid, records)
        helper = root / "projects" / "-x-app" / "help" / "subagents" / "agent-1.jsonl"
        helper.parent.mkdir(parents=True)
        helper.write_text(json.dumps(text("busy")) + "\n")
        agents.listing = lambda: [{"sessionId": sid, "cwd": "/x/app", "name": sid, "status": "idle", **({} if sid == "gone" else {"pid": 7})} for sid in logs]
        s = agents.snapshot()
        seen = {a["name"]: (a["state"], a["activity"]) for r in s["rooms"] for a in r["agents"]}
        seen.update({a["name"]: (a["state"], "home") for a in s["home"]})
        assert seen == {"cmd": ("Waiting", "Waiting on 1 background command"), "done": ("Idle", ""), "stop": ("Idle", ""), "old": ("Idle", ""),
                        "gone": ("Idle", ""), "help": ("Waiting", "Waiting on 1 helper"), "rest": ("Idle", "")}, seen
        cmd = next(a for a in s["rooms"][0]["agents"] if a["name"] == "cmd")
        assert cmd["since"] == int(now - 3600), "waiting since the oldest command still running"
        agents._counted.clear()
        agents.record(agents.HISTORY, s, s, s["now"] + 5)
        assert not lines_of(agents.HISTORY), "waiting is not time worked"


def test_a_command_started_long_ago_still_counts():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        now = time.time()
        log = root / "projects" / "-x-app" / "long.jsonl"
        log.parent.mkdir(parents=True)
        filler = (b'{"type":"progress","data":"' + b"c" * 1000 + b'"}\n') * 9500  # about 9.5 MB between the launch and the end
        log.write_bytes(compact(launch("t1", now - 3600)).encode() + b"\n" + filler + compact(text("still going")).encode() + b"\n")
        assert len(agents.follow(log)[0]) == 1, "a launch more than 8 MB back is still running"
        agents.listing = lambda: [{"sessionId": "long", "cwd": "/x/app", "name": "Long", "status": "idle", "pid": 7}]
        assert agents.snapshot()["rooms"][0]["agents"][0]["state"] == "Waiting"
        with log.open("ab") as f:
            f.write(compact(finished("t1")).encode() + b"\n")
        os.utime(log, (time.time() + 1,) * 2)
        assert agents.follow(log)[0] == [], "the next read drops it"
        log.write_bytes(compact(launch("t2", now - 60)).encode() + b"\n")
        assert len(agents.follow(log)[0]) == 1, "a log rewritten shorter is read again from its start"


def test_a_finish_is_read_where_claude_code_writes_it():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        now = time.time()
        notices = {
            "user": finished("user1"),
            "queue": {"type": "queue-operation", "operation": "enqueue", "content": finished("queue1")["message"]["content"]},
            "queued": {"type": "attachment", "attachment": {"type": "queued_command", "prompt": finished("queued1")["message"]["content"]}},
        }
        for name, notice in notices.items():
            transcript(root, "-x-app", name, [launch(f"{name}1", now - 60), notice])
            assert agents.follow(root / "projects" / "-x-app" / f"{name}.jsonl")[0] == [], name
        for name, said in {"bare": "<task-id>quoted1</task-id>", "whole": finished("quoted1")["message"]["content"]}.items():
            for content in (said, [{"type": "text", "text": said}]):
                quoted = {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "bquoted1", "content": content}]}}
                transcript(root, "-x-app", name, [launch("quoted1", now - 60), quoted])
                agents._followed.clear()
                assert len(agents.follow(root / "projects" / "-x-app" / f"{name}.jsonl")[0]) == 1, (name, "a tool result that quotes a notice is not a finish")


def test_a_plan_update_with_a_number_as_done_is_ignored():
    items = [{"content": f"s{i}", "status": "pending"} for i in range(3)]
    full = call("TodoWrite", "t", todos=items)
    assert agents.progress([full, call("mcp__ccd_turn__update_plan", "d", done=5)]) == (0, 3)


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


def test_a_failed_check_keeps_its_cue_after_large_replies():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        failed = {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "b1", "content": "x", "is_error": True}]}}
        transcript(root, "-x-app", "big", [call("Bash", "b1", command="pytest"), failed, *[text("x" * 500_000) for _ in range(20)]])
        log = root / "projects" / "-x-app" / "big.jsonl"
        assert agents.follow(log)[1] is True, "20 replies of 500 KB after the failed check do not clear it"
        assert agents._followed[log].offset == log.stat().st_size, "the next read starts where this one stopped"


def test_a_large_log_is_read_over_several_refreshes():
    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(agents, "PIECE", 1000), mock.patch.object(agents, "READ", 3000):
        root, now = use_root(tmp), time.time()
        failed = {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "b1", "content": "x", "is_error": True}]}}
        title = {"type": "custom-title", "customTitle": "Tidy the shop"}
        transcript(root, "-x-app", "long", [launch("t1", now - 60), call("Bash", "b1", command="pytest"), failed, title, *[text("x" * 300) for _ in range(60)]])
        log = root / "projects" / "-x-app" / "long.jsonl"
        size, at, seen = log.stat().st_size, [0], []
        os.utime(log, (now - 2 * agents.KEEP_SECONDS,) * 2)  # also when nobody has changed it for a day
        (root / "sessions" / "1.json").write_text(json.dumps({"sessionId": "long", "nameSource": "derived"}))
        agents.listing = lambda: [{"sessionId": "long", "cwd": str(tmp), "name": "x", "status": "idle", "pid": 1}]
        shown = lambda: next(a for s in [agents.snapshot()] for a in s["home"] + [a for r in s["rooms"] for a in r["agents"]])
        while at[-1] < size:
            a = shown()
            at.append(agents._followed[log].offset if log in agents._followed else size)  # forgotten once it is read
            seen.append((a["state"], a["trouble"], a["name"]))
            assert 0 < at[-1] - at[-2] <= 4000, at
            if len(at) == 3:  # its panel opens, which reads on once
                agents.detail("long")
                assert 0 < agents._followed[log].offset - at[-1] <= 4000, "the panel reads a piece of the log, not two"
                at.append(agents._followed[log].offset)
        a = shown()
        seen.append((a["state"], a["trouble"], a["name"]))
        assert min(b - a for a, b in zip(at, at[1:-1])) >= 3000, "every read but the last uses the whole limit"
        assert len(at) > 5 and set(seen[:-2]) == {("Idle", False, "Tidy the shop")}, seen  # both were in the first read, but a later line could end or fix them
        assert seen[-1] == ("Waiting", True, "Tidy the shop"), "read to its end, though the log did not change"
        with mock.patch.object(agents, "follow", side_effect=AssertionError("read again")):
            assert shown()["trouble"], "then the digest is kept"


def test_a_refresh_that_reaches_the_limit_and_the_end_at_once_is_unfinished():
    with tempfile.TemporaryDirectory() as tmp:
        root, now = use_root(tmp), time.time()
        failed = {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "b1", "content": "x", "is_error": True}]}}
        transcript(root, "-x-app", "edge", [launch("t1", now - 60), call("Bash", "b1", command="pytest"), failed])
        log = root / "projects" / "-x-app" / "edge.jsonl"
        agents.listing = lambda: [{"sessionId": "edge", "cwd": str(tmp), "name": "edge", "status": "idle", "pid": 1}]
        shown = lambda: next(a for s in [agents.snapshot()] for a in s["home"] + [a for r in s["rooms"] for a in r["agents"]])
        with mock.patch.object(agents, "READ", log.stat().st_size):  # the first read reaches the limit on the last byte
            first = shown()
            assert agents._followed[log].offset == log.stat().st_size, "the whole log was read"
            assert (first["state"], first["trouble"]) == ("Idle", False), "a read that stops at the limit cannot know it reached the end"
            second = shown()
            assert (second["state"], second["trouble"]) == ("Waiting", True), "the next refresh finds nothing more"


def test_a_long_log_keeps_its_place_when_its_digest_is_dropped():
    starts, pieces = [], agents._pieces

    def counted(path, state, *limit):
        if path == log and not state.offset:
            starts.append(path)
        yield from pieces(path, state, *limit)

    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(agents, "PIECE", 1000), mock.patch.object(agents, "READ", 3000), \
            mock.patch.object(agents, "KEPT", 1), mock.patch.object(agents, "_pieces", counted):  # two logs and a cache of one: each refresh drops a digest
        root, now = use_root(tmp), time.time()
        failed = {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "b1", "content": "x", "is_error": True}]}}
        transcript(root, "-x-app", "long", [launch("t1", now - 60), call("Bash", "b1", command="pytest"), failed, *[text("x" * 300) for _ in range(60)]])
        transcript(root, "-x-app", "small", [text("hi")])
        log = root / "projects" / "-x-app" / "long.jsonl"
        for name in ("long", "small"):
            os.utime(root / "projects" / "-x-app" / f"{name}.jsonl", (now - 2 * agents.KEEP_SECONDS,) * 2)  # nobody has changed them for a day
        agents.listing = lambda: [{"sessionId": s, "cwd": str(tmp), "name": s, "status": "idle", "pid": 1} for s in ("long", "small")]
        states = []
        for _ in range(20):
            s = agents.snapshot()
            states.append(next(a for a in s["home"] + [a for r in s["rooms"] for a in r["agents"]] if a["name"] == "long")["state"])
        assert "Waiting" in states and set(states[states.index("Waiting"):]) == {"Waiting"}, states
        assert len(starts) == 1, f"read from its start {len(starts)} times"


def test_a_log_read_halfway_goes_on_after_a_missed_listing():
    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(agents, "PIECE", 1000), mock.patch.object(agents, "READ", 3000):
        root = use_root(tmp)
        transcript(root, "-x-app", "half", [text("x" * 300) for _ in range(60)])
        log = root / "projects" / "-x-app" / "half.jsonl"
        listed = lambda: [{"sessionId": "half", "cwd": str(tmp), "name": "half", "status": "idle", "pid": 1}]
        agents.listing = listed
        agents.snapshot()
        at = agents._followed[log].offset
        assert 0 < at < log.stat().st_size, at
        os.utime(log, (time.time() - 2 * agents.KEEP_SECONDS,) * 2)
        agents.listing = lambda: []  # one listing without it, while its log is a day old
        agents.snapshot()
        agents.listing = listed
        agents.snapshot()
        assert log in agents._followed and agents._followed[log].offset > at, "it goes on from where it stopped"


def test_only_the_newest_unanswered_checks_wait_for_a_result():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        log = root / "projects" / "-x-app" / "many.jsonl"
        answer = lambda id, error: {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": id, "content": "x", "is_error": error}]}}
        checks = [call("Bash", f"b{i}", command="pytest") for i in range(200)]
        transcript(root, "-x-app", "many", [call("Bash", "b199", command="pytest"), *checks])  # the newest has the id of the oldest
        agents.follow(log)
        assert len(agents._followed[log].waiting) <= 50, len(agents._followed[log].waiting)
        with log.open("a") as f:
            f.write(compact(answer("b199", True)) + "\n" + json.dumps(answer("b198", False)) + "\n")
        assert agents.follow(log)[1] is True, "the result of the newest check counts, and an older one does not replace it"
        assert not {"b198", "b199"} & agents._followed[log].waiting.keys(), "a result is found with and without a space after its key"


def test_odd_ids_of_checks_do_not_stop_a_read():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        failed = lambda id: {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": id, "content": "x", "is_error": True}]}}
        for n, id in enumerate(("b" * 300, "caf\u00e9", "")):
            log = root / "projects" / "-x-app" / f"{n}.jsonl"
            transcript(root, "-x-app", str(n), [])
            log.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in (call("Bash", "\\", command="pytest"), call("Bash", id, command="pytest"), failed(id))), encoding="utf-8")
            assert agents.follow(log)[1] is True, id
        transcript(root, "-x-app", "half", [call("Bash", "\ud800", command="pytest"), text("on"), call("Bash", "b1", command="pytest"), failed("b1")])
        assert agents.follow(root / "projects" / "-x-app" / "half.jsonl")[1] is True, "an id that is no text does not stop the read"


def test_a_read_of_one_log_holds_up_nothing_else():
    reading, go_on, pieces = threading.Event(), threading.Event(), agents._pieces

    def held(path, state, *limit):  # holds the first read of the large log until the others are done
        if path == large:
            reading.set()
            go_on.wait(60)
        yield from pieces(path, state, *limit)

    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(agents, "_pieces", held):
        root = use_root(tmp)
        folder, done, first = make_repo(tmp, "alpha"), [], []
        large, small = (root / "projects" / "-x-app" / f"{name}.jsonl" for name in ("large", "small"))
        for log in (large, small):
            transcript(root, "-x-app", log.stem, [launch("t1", time.time() - 60)])
        agents.listing = lambda: []
        reader = threading.Thread(target=lambda: first.append(len(agents.follow(large)[0])), daemon=True)
        reader.start()
        try:
            assert reading.wait(30), "the large log is being read"
            for work in (lambda: agents.label(str(folder)), lambda: len(agents.follow(small)[0]), lambda: len(agents.snapshot()["rooms"])):
                worker = threading.Thread(target=lambda: done.append(work()), daemon=True)
                worker.start()
                worker.join(30)
            assert done == ["alpha", 1, 0] and not first, "a name lookup, a read of another log and the pruning do not wait for it"
        finally:
            go_on.set()
            reader.join(30)
        assert first == [1], "and the read itself ends well"


def test_a_read_that_waited_for_another_does_not_start_over():
    class Late:  # another thread reads on between the call and its turn
        def __enter__(self):
            state.lock = threading.Lock()
            with log.open("a") as f:
                f.write(compact(launch("t2", now - 30)) + "\n")
            agents.follow(log)

        def __exit__(self, *_):
            pass

    with tempfile.TemporaryDirectory() as tmp:
        root, now = use_root(tmp), time.time()
        transcript(root, "-x-app", "s1", [launch("t1", now - 60)])
        log = root / "projects" / "-x-app" / "s1.jsonl"
        agents.follow(log)
        state = agents._followed[log]
        state.lock = Late()
        with mock.patch.object(state, "reset") as reset:
            assert len(agents.follow(log)[0]) == 2
        assert not reset.called, "the log grew, so it was not rewritten"


def test_a_missing_log_leaves_no_state():
    with tempfile.TemporaryDirectory() as tmp:
        gone = Path(tmp) / "gone.jsonl"
        assert agents.follow(gone) == ([], False, None, True) and gone not in agents._followed


def test_a_log_nobody_has_changed_for_a_day_is_forgotten():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        transcript(root, "-x-app", "old", [call("Bash", "b1", command="x")])
        log = root / "projects" / "-x-app" / "old.jsonl"
        agents.follow(log)
        assert log in agents._followed
        os.utime(log, (time.time() - agents.KEEP_SECONDS - 60,) * 2)
        agents.listing = lambda: []
        agents.snapshot()
        assert log not in agents._followed


def test_a_long_whole_log_nobody_lists_for_a_day_keeps_its_place():
    starts, pieces = [], agents._pieces

    def counted(path, state, *limit):
        if path == log and not state.offset:
            starts.append(path)
        yield from pieces(path, state, *limit)

    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(agents, "PIECE", 1000), mock.patch.object(agents, "READ", 3000), \
            mock.patch.object(agents, "_pieces", counted):
        root, now = use_root(tmp), time.time()
        transcript(root, "-x-app", "long", [launch("t1", now - 60), call("Bash", "b1", command="pytest"), *[text("x" * 300) for _ in range(60)]])
        log = root / "projects" / "-x-app" / "long.jsonl"
        listed = lambda: [{"sessionId": "long", "cwd": str(tmp), "name": "long", "status": "idle", "pid": 1}]
        shown = lambda: next(a for s in [agents.snapshot()] for a in s["home"] + [a for r in s["rooms"] for a in r["agents"]])["state"]
        agents.listing = listed
        for _ in range(20):
            agents.snapshot()
        assert agents._followed[log].whole and agents._followed[log].offset == log.stat().st_size >= agents.READ
        os.utime(log, (time.time() - 2 * agents.KEEP_SECONDS,) * 2)
        agents.listing = lambda: []
        agents.snapshot()
        assert log in agents._followed, "a long log keeps its place: a read from its start would take refreshes"
        starts.clear()
        agents.listing = listed
        assert shown() == "Waiting", "listed again, it shows its running command at once"
        assert not starts, "listed again, it is not read from its start"


def test_a_half_read_log_that_is_deleted_is_forgotten_after_a_day():
    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(agents, "PIECE", 1000), mock.patch.object(agents, "READ", 3000):
        root = use_root(tmp)
        transcript(root, "-x-app", "half", [text("x" * 300) for _ in range(60)])
        log = root / "projects" / "-x-app" / "half.jsonl"
        agents.follow(log)
        assert not agents._followed[log].whole
        os.utime(log, (time.time() - 2 * agents.KEEP_SECONDS,) * 2)
        log.unlink()
        agents.listing = lambda: []
        agents.snapshot()
        assert log not in agents._followed, "a deleted log is forgotten, also when it was not read to its end"


def test_a_notice_the_agent_quotes_does_not_finish_a_command():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        now = time.time()
        transcript(root, "-x-app", "quote", [launch("t1", now - 60), text("<task-notification>\n<task-id>t1</task-id>\n</task-notification>")])
        assert len(agents.follow(root / "projects" / "-x-app" / "quote.jsonl")[0]) == 1, "a notice in the agent's own reply is a quote"


def test_a_log_is_followed_line_by_line():
    with tempfile.TemporaryDirectory() as tmp:
        log = Path(tmp) / "f.jsonl"
        log.write_bytes(b"a\n" + b"x" * 100 + b"\n" + b"b\n" + b"half")
        state = agents._Followed()
        with mock.patch.object(agents, "PIECE", 64):
            got = b"".join(agents._pieces(log, state))
            assert b"a\n" in got and b"b\n" in got and b"half" not in got, "a line over the piece is read whole, a half line waits"
            assert state.offset == len(b"a\n" + b"x" * 100 + b"\n" + b"b\n")
            with log.open("ab") as f:
                f.write(b"-end\n")
            assert b"".join(agents._pieces(log, state)) == b"half-end\n"


def test_a_line_up_to_the_limit_is_read_whole_and_once():
    import io

    class Counting(io.BufferedReader):
        def read(self, *a):
            data = super().read(*a)
            amounts.append(len(data))
            return data

        def readline(self, *a):
            data = super().readline(*a)
            amounts.append(len(data))
            return data

    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(agents, "PIECE", 64), mock.patch.object(agents, "LINE_LIMIT", 200), \
            mock.patch.object(agents, "open", lambda path, mode: Counting(io.FileIO(path)), create=True):
        log, amounts = Path(tmp) / "f.jsonl", []

        def pieces(data, *limit):
            log.write_bytes(data)
            amounts.clear()
            return list(agents._pieces(log, agents._Followed(), *limit))
        longest = b"x" * 199 + b"\n"
        assert pieces(longest) == [longest], "a line of exactly the limit is read"
        assert sum(amounts) == 200, f"its bytes are read once, not {sum(amounts)}"
        assert b"".join(pieces(b"x" * 200 + b"\nnext\n")).endswith(b"\nnext\n"), "the lines after a longer one are read"
        assert longest not in pieces(b"x" + longest), "a line over the limit is not"
        assert pieces(longest[:-1]) == [], "a line without its end waits"
        assert pieces(longest, 10) == [longest], "a line that is begun is finished, even with little of the limit left"
        assert pieces(longest + b"next\n", 10) == [longest], "and nothing is read after it"


def test_demo_matches_the_real_shape():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        transcript(root, "-x-app", "s1", [text("hi")])
        agents.listing = lambda: [{"sessionId": "s1", "cwd": "/x/app", "name": "Alpha", "status": "busy"}]
        real, made_up = agents.snapshot(), demo.snapshot()
        today = made_up["today"]
        assert made_up["home"] and made_up["home"][0].keys() == {**real_home(), "project": 0}.keys(), "an agent at home has the same fields"
        assert real.keys() == made_up.keys() and agents.recap(agents.HISTORY, 0).keys() == today.keys()
        assert today["seconds"] == sum(p["seconds"] for p in today["projects"])
        assert all(p["seconds"] == sum(a["seconds"] for a in p["agents"]) and p["agents"][0].keys() == {"name", "family", "seconds", "spans"} for p in today["projects"])
        assert [p["seconds"] for p in today["projects"]] == sorted((p["seconds"] for p in today["projects"]), reverse=True)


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


MENTIONS = [
    "grep -rn pytest .", "rg 'npm test' src | head", "git grep -n build", "find . -name tests -type d", "cat tests/test_agents.py | tail -5", "ls build", "cd tests",
    "mkdir -p build && cd build", "rm -rf build", "echo running tests", "test -f package.json", "if [ -f build ]; then echo yes; fi", "[[ -d tests ]] || exit 1",
    "git add -A && git commit -m 'Fix the build\n\nnpm test passes now'", 'git commit -m "$(cat <<\'EOF\'\nFix it\n\nRun the tests with make\nEOF\n)"', "# run the tests\nls", "ls  # then make",
    "cat > notes.md <<'EOF'\npytest\nnpm test\nEOF\nls", "python3 - <<-END\n\tprint('x')\n\tmake\n\tEND", "which pytest", "command -v pytest", "pip install pytest", "npm install --save-dev jest",
    "python3 -m pip install pytest", "brew install make", "for f in tests/*.py; do wc -l $f; done", "find . -name '*.py' | xargs grep -l pytest", "time sudo grep make /var/log/x", "node gen.js > build/out.txt 2>&1",
    "ps aux | grep vitest", "echo \"it's\" && grep 'make' x", "sed -n 1,5p tests/a.py", "echo a\\;make", "protest", "ls -la", "",
    "/usr/bin/grep -rn pytest .", "cat $(pwd)/tests/test_a.py", "cd app && \\\n  grep -rn pytest .", "rtk grep -rn pytest .",
    ". tests/env.sh && echo hi", "timeout 1.5 cat tests/x", "uv pip install pytest", "uv add pytest", "echo $((1+1)) test", "git commit -m \"don't\" && cat <<EOF > x\nmake\nEOF",
    "git commit -m \"$(cat <<'EOF'\nit's a \"build\"; make\n  EOF\n)\"", "ssh host <<EOF\nmake\nEOF",
    "grep -m 1 pytest log.txt", ".venv/bin/python3.12 -m pip install pytest", "git commit -m \"it's $(cat <<'EOF'\nmake\nEOF\n)\"", "cat sh.md <<'EOF'\nmake\nEOF",
    "git commit -m \"Fix\n\nCloses #12\" && cat > n.md <<'EOF'\nmake\nEOF", "git commit -m \"Fix\n\nMore\" && cat <<'EOF' > \"$f\"\nmake\nEOF",
    "git commit -m \"Fix\n\nCloses #27\" && git push && gh pr create --body \"$(cat <<'EOF'\nmake the build pass\nEOF\n)\"",
    "git commit -F - <<'EOF'\nDon't break it\nEOF\ngh pr create --body \"$(cat <<'EOF'\nmake\nEOF\n)\"", "bash scripts/x.sh\ncat > n.md <<'EOF'\nmake\nEOF",
    "git commit -m \"$(cat <<'EOF'\nmsg\nEOF\n)\" && echo \"x\" && cat > a <<'EOF'\nmake \"it\"\nEOF", "gh pr create --body \"$(cat <<'A'\nx\nA\ncat <<'B'\nmake\nB\n)\"",
    "gh pr create --body \"$(cat <<'EOF'\nx\nEOF\n | sed 's/a/b/')\" && cat > n.md <<'EOF'\nmake \"it\"\nEOF"]
RUNS = [
    "pytest", "npm test", "npm run build", "npm run test:unit -- --watch=false", "go test ./...", "make", "python3 -m pytest", "python3 tests/test_agents.py", "npx jest", "./gradlew build", "uv run pytest",
    "/opt/homebrew/bin/pytest -q", "'./my tools/../pytest'x; tsc", "cd app && pytest", "cd app; CI=1 NODE_ENV='a b' npm test", "(cd app && npm run lint)", "if ! npm test; then echo no; fi", "time make -j8", "timeout 60 pytest -x",
    "sudo make", "env CI=1 pytest", "npm \\\n  test", "pytest 2>&1 | tail -20", "grep -c x y || make", "ls tests && pytest", "bash -c \"cd app && npm test\"", "/bin/zsh -lc 'pytest -q'", "git ls-files '*.js' | xargs eslint",
    "out=\"$(npm test 2>&1)\"; echo \"$out\"", "out=$(pytest -q)", "cat > t.py <<EOF\nx\nEOF\npytest t.py", "cat <<< hello && make", "\"pytest\" -q", "ls\npytest", "pytest & wait", "bash scripts/test.sh", "./build.sh", "cat <<< hello\nmake", "rtk npm test",
    "pytest -k add", "go test -run remove ./...", "make install", "mvn clean install", "mvn install", "timeout 1.5 pytest", "echo 'use <<X'\nnpm test", "ls # see <<EOF\nmake", "cat <<< make\nmake", "echo $((1 << N))\npytest",
    "bash <<EOF\nnpm test\nEOF", "bash -o pipefail -c 'npm test'", "bash -eo pipefail -c \"npm test | tail\"", "python3 -m unittest tests.test_a", "pytest -m smoke",
    "echo '<<EOF'\nmake\nEOF", "ls # see <<EOF\nmake\nEOF", "echo $((1 << N))\npytest\nN", "cat <<EOF\nmake"]


def test_a_check_counts_only_when_it_runs():
    assert [c for c in MENTIONS if agents._runs_check(c)] == [], "these only mention a check"
    assert [c for c in RUNS if not agents._runs_check(c)] == [], "these run one"


def test_a_huge_command_is_read_quickly():
    pieces = ("a ", "\\\"", "cat <<A\n", "sh -c '", 'sh -c "$(', "a;", "A=1 ", "> ", " ", "-", "#", "\\\n", "$((", "sh ", "sh -a", "<<A ", "A\n<<A", "(", "`", "'", '"', "'\"", "'<<A' ", '"a$(')
    for piece in pieces:
        for start in ("", "'", '"'):
            with within(1):
                agents._runs_check("make x " + start + piece * (2_000_000 // len(piece)) + "\nA")
                agents._runs_check("# make\n" + start + piece * (2_000_000 // len(piece)))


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
        agents.HISTORY.write_text(f"{DEEP}\n{line}\n{DEEP}\n")
        assert agents.label(folder) == "pals", "the good line still names the room"
        assert agents.recap(agents.HISTORY, NOON)["seconds"] == 5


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


def test_tokens_today_count_each_reply_once():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        now, stamp = time.time(), time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
        old = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(now - 3 * 86400))
        part = lambda id, at, n: {"type": "assistant", "sessionId": "s1", "cwd": str(root), "timestamp": at,
                                  "message": {"id": id, "model": "claude-opus-5-5", "usage": {"input_tokens": n, "output_tokens": 1, "cache_read_input_tokens": 10**6}, "content": []}}
        transcript(root, "-x-app", "s1", [part("m1", stamp, 99), part("m1", stamp, 99), part("m2", old, 500), part("m3", stamp, 9)])
        agents._usage.clear()
        today = agents.tokens(now)
        assert today["total"] == 110, today
        log = root / "projects/-x-app/s1.jsonl"
        with log.open("a") as f:
            f.write(json.dumps(part("m4", stamp, 889)) + "\n" + '{"half": ')
        assert agents.tokens(now)["total"] == 1000, "only the new lines are read, and a half-written one waits"


def test_tokens_survive_odd_records():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        now, stamp = time.time(), time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
        reply = lambda id, sid="s1": {"type": "assistant", "sessionId": sid, "cwd": str(root), "timestamp": stamp,
                                      "message": {"id": id, "model": "claude-opus-5-5", "usage": {"input_tokens": 40, "output_tokens": 2}, "content": []}}
        transcript(root, "-x-app", "s1", [reply("m0", sid=["s1"]), ["usage", "assistant"], reply("m1")])
        agents._usage.clear()
        assert agents.tokens(now)["total"] == 84, "a list id is no session, a list line is no reply, the good replies count"
        assert agents.tokens(now)["total"] == 84


def test_a_reply_on_a_line_of_32_megabytes_counts():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        now, stamp = time.time(), time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
        reply = lambda id, text="", n=10: {"type": "assistant", "sessionId": "s1", "cwd": str(root), "timestamp": stamp,
                                           "message": {"id": id, "model": "claude-opus-5-5", "usage": {"input_tokens": n, "output_tokens": 1}, "content": [{"type": "text", "text": text}]}}
        transcript(root, "-x-app", "s1", [reply("a"), reply("big", "x" * ((32 << 20) - 4096), 700), reply("c")])
        agents._usage.clear()
        assert agents.tokens(now)["total"] == 11 + 701 + 11, "a long reply is read whole, not skipped"


def test_tokens_catch_up_on_large_logs():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        now, stamp = time.time(), time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
        reply = lambda id: {"type": "assistant", "sessionId": "s1", "cwd": str(root), "timestamp": stamp,
                            "message": {"id": id, "model": "claude-opus-5-5", "usage": {"input_tokens": 10, "output_tokens": 1}, "content": []}}
        transcript(root, "-x-app", "a", [reply(f"a{i}") for i in range(30)])
        transcript(root, "-x-app", "b", [reply(f"b{i}") for i in range(30)])
        agents._usage.clear()
        totals = []
        with mock.patch.object(agents, "USAGE_LIMIT", 2000), mock.patch.object(agents, "PIECE", 512):
            for _ in range(30):
                totals.append(agents.tokens(now)["total"])
        assert totals == sorted(totals) and totals[0] < 660 and max(totals) <= 660, totals
        assert totals[-1] == 660, "the following calls count the rest, each reply once"


def test_a_token_log_rewritten_shorter_is_counted_from_its_start():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        now, stamp = time.time(), time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
        reply = lambda id, n: {"type": "assistant", "sessionId": "s1", "cwd": str(root), "timestamp": stamp,
                               "message": {"id": id, "model": "claude-opus-5-5", "usage": {"input_tokens": n, "output_tokens": 1}, "content": []}}
        transcript(root, "-x-app", "s1", [reply("a", 100), reply("b", 200), reply("c", 300)])
        agents._usage.clear()
        assert agents.tokens(now)["total"] == 101 + 201 + 301
        transcript(root, "-x-app", "s1", [reply("z", 5)])
        assert agents.tokens(now)["total"] == 6, "the old replies are gone with the old file"


def test_the_newest_log_is_counted_first():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        now = NOON
        midnight = time.mktime(time.localtime(now)[:3] + (0, 0, 0, 0, 0, -1))
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(now))
        reply = lambda id, n: {"type": "assistant", "sessionId": "s1", "cwd": str(root), "timestamp": stamp,
                               "message": {"id": id, "model": "claude-opus-5-5", "usage": {"input_tokens": n, "output_tokens": 1}, "content": []}}
        for i in range(5):
            transcript(root, "-x-app", f"old{i}", [reply(f"o{i}-{j}", 10) for j in range(30)])
            os.utime(root / "projects" / "-x-app" / f"old{i}.jsonl", (midnight + 60 + i,) * 2)
        transcript(root, "-x-app", "new", [reply("n1", 1000)])
        os.utime(root / "projects/-x-app/new.jsonl", (now,) * 2)
        agents._usage.clear()
        with mock.patch.object(agents, "USAGE_LIMIT", 2000):
            assert agents.tokens(now)["total"] >= 1001, "the newest log is read first, so a short budget reaches it"


def test_tokens_open_each_log_once_per_call_over_many_logs():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        now, stamp = time.time(), time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
        for i in range(3000):
            transcript(root, "-x-app", f"s{i}", [{"type": "assistant", "sessionId": f"s{i}", "timestamp": stamp,
                                                   "message": {"id": f"m{i}", "model": "claude-opus-5-5", "usage": {"input_tokens": 1}, "content": []}}])
        agents._usage.clear()
        real_open, opened = open, []

        def counting(path, *a, **k):
            opened.append(str(path))
            return real_open(path, *a, **k)
        with mock.patch.object(agents, "open", counting, create=True):
            assert agents.tokens(now)["total"] == 3000
            opened.clear()
            assert agents.tokens(now)["total"] == 3000
        assert len([p for p in opened if p.endswith(".jsonl")]) == 3000, "each log is opened once per call, no rescan"


def test_plan_comes_from_the_status_line():
    with tempfile.TemporaryDirectory() as tmp:
        agents.PLAN, kept = Path(tmp) / "plan.json", agents.PLAN
        try:
            assert agents.plan(100) is None
            stdin = mock.Mock(buffer=mock.Mock(read=lambda n: json.dumps({"rate_limits": {"five_hour": {"used_percentage": 23.5, "resets_at": 500},
                                                                                         "seven_day": {"used_percentage": 140, "resets_at": 50}}}).encode()))
            with mock.patch.object(sys, "stdin", stdin), mock.patch("builtins.print") as said:
                pals.statusline([])
            assert said.call_args[0][0] == "5-hour 24% · week 140%"
            assert agents.plan(100) == {"hours": {"used": 24, "resets": 500}}, "a limit that has reset is left out"
            agents.PLAN.write_text("broken")
            assert agents.plan(100) is None
        finally:
            agents.PLAN = kept


def run_statusline(home, stdin, *args):
    """The real command, in its own process, with its files in a temporary folder."""
    env = {**os.environ, "PIXEL_AGENT_PALS_HOME": str(home)}
    return subprocess.run([sys.executable, str(Path(pals.__file__)), "statusline", *args], input=stdin, capture_output=True, env=env, timeout=60)


def limits(five, week=140):
    return json.dumps({"rate_limits": {"five_hour": {"used_percentage": five, "resets_at": 500}, "seven_day": {"used_percentage": week, "resets_at": 50}}}).encode()


def test_statusline_skips_a_limit_that_is_not_a_number():
    with tempfile.TemporaryDirectory() as tmp:
        for bad in (float("nan"), float("inf"), "x"):
            r = run_statusline(tmp, limits(bad))
            assert r.returncode == 0 and r.stdout == b"week 140%\n", (bad, r.returncode, r.stdout, r.stderr)


def test_statusline_skips_a_number_too_large_for_a_float():
    with tempfile.TemporaryDirectory() as tmp:
        huge = b"1" + b"0" * 400
        body = b'{"rate_limits": {"five_hour": {"used_percentage": ' + huge + b', "resets_at": 500}, "seven_day": {"used_percentage": 140, "resets_at": 50}}}'
        r = run_statusline(tmp, body)
        assert r.returncode == 0 and r.stdout == b"week 140%\n", (r.returncode, r.stdout[:80], r.stderr[-300:])


def test_a_reading_with_no_usable_limit_keeps_the_last_good_plan():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        assert run_statusline(tmp, limits(23.5)).returncode == 0
        r = run_statusline(tmp, limits(float("nan"), week=float("nan")))
        assert r.returncode == 0 and json.loads((home / "plan.json").read_text())["five_hour"]["used_percentage"] == 23.5, r.stderr


def test_a_reading_with_no_usable_reset_time_is_printed_and_keeps_the_last_good_plan():
    with tempfile.TemporaryDirectory() as tmp:
        assert run_statusline(tmp, limits(23.5)).returncode == 0
        good = (Path(tmp) / "plan.json").read_bytes()
        for bad in (None, float("nan")):
            r = run_statusline(tmp, json.dumps({"rate_limits": {"five_hour": {"used_percentage": 30, "resets_at": bad}}}).encode())
            assert r.returncode == 0 and r.stdout == b"5-hour 30%\n", (bad, r.returncode, r.stdout, r.stderr)
            assert (Path(tmp) / "plan.json").read_bytes() == good, bad
        mixed = {"five_hour": {"used_percentage": 30, "resets_at": float("nan")}, "seven_day": {"used_percentage": 50, "resets_at": 900}}
        r = run_statusline(tmp, json.dumps({"rate_limits": mixed}).encode())
        saved = json.loads((Path(tmp) / "plan.json").read_text())
        assert r.stdout == b"5-hour 30% \xc2\xb7 week 50%\n" and "five_hour" not in saved and saved["seven_day"] == mixed["seven_day"], (r.stdout, saved)


def test_statusline_prints_the_limits_when_its_own_command_cannot_start():
    with tempfile.TemporaryDirectory() as tmp:
        plain = Path(tmp) / "plain"
        plain.write_text("#!/bin/sh\necho hi\n")  # not executable
        for command in ("missing-command-x", str(plain)):
            r = run_statusline(tmp, limits(23.5), command, "arg")
            assert r.returncode == 0 and r.stdout == b"5-hour 24% \xc2\xb7 week 140%\n", (command, r.returncode, r.stdout, r.stderr)
        for command in ("missing-command-x", str(plain)):  # one string: the shell reports it with exit 127 or 126
            r = run_statusline(tmp, limits(23.5), command)
            assert r.returncode == 0 and r.stdout == b"5-hour 24% \xc2\xb7 week 140%\n", (command, r.returncode, r.stdout, r.stderr)
        r = run_statusline(tmp, limits(23.5), "bash", str(Path(tmp) / "missing.sh"))  # separate words: bash starts, and reports its script with exit 127
        assert r.returncode == 0 and r.stdout == b"5-hour 24% \xc2\xb7 week 140%\n", (r.returncode, r.stdout, r.stderr)


def test_statusline_keeps_the_output_of_a_script_that_ends_with_127():
    with tempfile.TemporaryDirectory() as tmp:
        script = Path(tmp) / "script"
        script.write_text("#!/bin/sh\necho kept\nexit 127\n")
        script.chmod(0o755)
        r = run_statusline(tmp, limits(23.5), str(script))
        assert r.returncode == 0 and r.stdout == b"kept\n", (r.returncode, r.stdout, r.stderr)
        quiet = Path(tmp) / "quiet"
        quiet.write_text("#!/bin/sh\nexit 127\n")
        quiet.chmod(0o755)
        r = run_statusline(tmp, limits(23.5), str(quiet))
        assert r.returncode == 0 and r.stdout == b"5-hour 24% \xc2\xb7 week 140%\n", (r.returncode, r.stdout, r.stderr)


def test_statusline_runs_its_own_command_with_the_same_input():
    with tempfile.TemporaryDirectory() as tmp:
        body = limits(23.5)
        for args in (("cat",), ("cat", "-")):
            r = run_statusline(tmp, body, *args)
            assert r.returncode == 0 and r.stdout == body, (args, r.returncode, r.stdout, r.stderr)


def test_statusline_leaves_no_temporary_file_behind():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        assert run_statusline(tmp, limits(23.5)).returncode == 0
        assert sorted(p.name for p in home.iterdir()) == ["plan.json"]
        (home / "plan.json").unlink()
        (home / "plan.json" / "kept").mkdir(parents=True)  # the replace fails: plan.json is a folder
        r = run_statusline(tmp, limits(23.5))
        assert r.returncode == 0 and sorted(p.name for p in home.iterdir()) == ["plan.json"], (r.stderr, sorted(p.name for p in home.iterdir()))


def test_statusline_writes_past_a_leftover_plan_new_folder():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        (home / "plan.new").mkdir()
        r = run_statusline(tmp, limits(23.5))
        assert r.returncode == 0 and json.loads((home / "plan.json").read_text())["five_hour"]["used_percentage"] == 23.5, r.stderr


def test_two_sessions_at_once_each_finish_cleanly():
    with tempfile.TemporaryDirectory() as tmp:
        results = []
        workers = [threading.Thread(target=lambda i=i: results.append(run_statusline(tmp, limits(23.5 if i % 2 else 30)))) for i in range(4)]
        for w in workers:
            w.start()
        for w in workers:
            w.join()
        assert [r.returncode for r in results] == [0] * 4, [r.stderr for r in results]
        assert sorted(p.name for p in Path(tmp).iterdir()) == ["plan.json"]
        assert json.loads((Path(tmp) / "plan.json").read_text())["five_hour"]["used_percentage"] in (23.5, 30)


def test_two_sessions_never_share_a_temporary_file():
    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(agents, "PLAN", Path(tmp) / "plan.json"), mock.patch("builtins.print"), \
            mock.patch.object(sys, "stdin", mock.Mock(buffer=mock.Mock(read=lambda n: limits(23.5)))), mock.patch.object(Path, "replace"):  # both stop just before the replace
        for session in (1111, 2222):
            with mock.patch.object(os, "getpid", return_value=session):
                pals.statusline([])
        assert len(list(Path(tmp).iterdir())) == 2, list(Path(tmp).iterdir())


def test_uninstall_removes_a_status_line_file_a_killed_run_left():
    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(pals, "DATA", Path(tmp)), mock.patch.object(pals, "COMMAND", Path(tmp) / "no-command"), \
            mock.patch.object(pals, "stop") as stop, mock.patch("builtins.print"):
        (Path(tmp) / "app").mkdir()
        (Path(tmp) / "app/pals.py").touch()
        (Path(tmp) / "plan.json").write_text("{}")
        (Path(tmp) / "plan.4242.new").write_text("{}")
        (Path(tmp) / "plan.new").write_text("{}")  # the name the version before this one wrote
        pals.uninstall()
        stop.assert_called_once_with()
        assert not Path(tmp).exists(), list(Path(tmp).iterdir())


def test_uninstall_finishes_past_a_folder_named_like_a_status_line_file():
    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(pals, "DATA", Path(tmp)), mock.patch.object(pals, "COMMAND", Path(tmp) / "no-command"), \
            mock.patch.object(pals, "stop"), mock.patch("builtins.print"):
        (Path(tmp) / "app").mkdir()
        (Path(tmp) / "app/pals.py").touch()
        for name in ("plan.new", "plan.4242.new"):
            (Path(tmp) / name).mkdir()
        pals.uninstall()
        assert not (Path(tmp) / "app").exists()


def test_settings_survive_bad_files():
    with tempfile.TemporaryDirectory() as tmp:
        pals.SETTINGS = Path(tmp) / "settings.json"
        assert pals.settings() == {"wifi": True, "port": 7257}
        for body, expected in (('{"wifi": false, "port": 9000}', (False, 9000)), ("broken", (True, 7257)), ('{"port": 0}', (True, 7257)), ('{"port": 99999}', (True, 7257)), ('{"port": "9"}', (True, 7257))):
            pals.SETTINGS.write_text(body)
            assert tuple(pals.settings().values()) == expected


def test_uninstall_leaves_other_folders_alone():
    with tempfile.TemporaryDirectory() as tmp:
        kept, pals.DATA = pals.DATA, Path(tmp)
        try:
            (Path(tmp) / "app").mkdir()
            (Path(tmp) / "app/precious").touch()
            (Path(tmp) / "key").touch()
            try:
                pals.uninstall()
                assert False, "it must refuse"
            except SystemExit:
                pass
            assert (Path(tmp) / "app/precious").exists() and (Path(tmp) / "key").exists()
        finally:
            pals.DATA = kept


def test_start_does_not_wait_for_a_name_lookup():
    with tempfile.TemporaryDirectory() as tmp:
        use_root(tmp)
        real = board.socket.getfqdn
        def slow(*a):
            raise AssertionError("looked up the computer's name")
        board.socket.getfqdn = slow
        try:
            board.make_server("127.0.0.1", 0).server_close()
        finally:
            board.socket.getfqdn = real


def test_key_is_never_empty():
    with tempfile.TemporaryDirectory() as tmp:
        use_root(tmp)
        board.KEY_FILE.touch()
        first = board.key()
        assert len(first) >= 16 and board.key() == first and board.KEY_FILE.stat().st_mode & 0o777 == 0o600


def test_blocked_folder_says_so():
    with tempfile.TemporaryDirectory() as tmp:
        use_root(tmp)
        kept, listdir = dict(board.shared), os.listdir
        def blocked(*a):
            raise PermissionError(1, "Operation not permitted")
        agents.os.listdir = blocked
        try:
            board.refresh()
            assert board.shared["state"]["error"] == board.BLOCKED
        finally:
            agents.os.listdir = listdir
            board.shared.clear(); board.shared.update(kept)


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
        assert agents.describe({"sessionId": "none", "status": "busy"}, time.time(), {})["since"] is None, "work keeps its own timing"


def test_an_agent_at_home_is_idle_for_the_record():
    home = row("app", "a", "Idle", since=NOON + 5)[1]
    before = {**snap(row("app", "a", "Working", since=NOON - 100), now=NOON), "home": []}
    after = {**snap(now=NOON + 10), "home": [{**home, "project": "app"}]}
    with tempfile.TemporaryDirectory() as tmp:
        h = Path(tmp) / "history.jsonl"
        agents._counted.clear()
        agents.record(h, before, after, NOON + 10)
        assert [x["seconds"] for x in lines_of(h)] == [105], "it stopped working at its status time, it did not go missing"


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
        assert agents.describe(listing[3], now, {})["since"] is None, "describe keeps what Claude Code says"


def test_a_missing_status_time_changes_no_time_worked():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        transcript(root, "-x-app", "s1", [text("hi")])
        agents._counted.clear()
        row = {"sessionId": "s1", "cwd": "/x/app", "name": "s1", "status": "busy"}
        agents.listing = lambda: [row]
        first = agents.snapshot()
        agents.record(agents.HISTORY, None, first, first["now"])
        row["status"] = "idle"
        aged(root / "projects" / "-x-app" / "s1.jsonl", 0)
        second = {**agents.snapshot(), "now": first["now"] + 20}
        agents.record(agents.HISTORY, first, second, second["now"])
        assert [x["seconds"] for x in lines_of(agents.HISTORY)] == [20], "the transcript's change time does not end the stretch"


def make_repo(parent, name, worktree_of=None):
    """An invented repository: a .git folder, or a .git file pointing into `worktree_of` the way a git worktree does."""
    d = Path(parent) / name
    d.mkdir(parents=True)
    (d / ".git").write_text(f"gitdir: {worktree_of}/.git/worktrees/{name}\n") if worktree_of else (d / ".git").mkdir()
    return d


def test_repository_and_project_see_through_worktrees():
    with tempfile.TemporaryDirectory() as tmp:
        main, home = make_repo(tmp, "alpha"), Path(tmp) / "home"
        tree = make_repo(Path(tmp) / "elsewhere", "unrelated-name", worktree_of=main)
        sub, dot, bad, bare = (make_repo(tmp, n) for n in ("outer-sub", ".hidden", "broken", "fix"))
        (main / "src" / "deep").mkdir(parents=True)
        (sub / ".git").rmdir()
        (sub / ".git").write_text("gitdir: ../.git/modules/outer-sub\n")
        (bad / ".git").rmdir()
        (bad / ".git").write_bytes(b"\xff\xfe\x00")
        (bare / ".git").rmdir()
        (bare / ".git").write_text(f"gitdir: {tmp}/tool.git/worktrees/fix\n")
        (home / "x").mkdir(parents=True)
        (home / ".git").mkdir()
        assert [agents.repository(p) for p in (main, main / "src", main / "src" / "missing.py", tree, tree / "x" / "y", sub, bare)] == \
            ["alpha"] * 5 + ["outer-sub", "tool"]
        assert [agents.repository(p) for p in (dot, dot / "x", bad, Path(tmp) / "gone" / "deeper", "/", "/a\0b")] == [None] * 6
        assert [agents.project(str(p)) for p in (main / "src" / "deep", tree)] == ["alpha", "alpha"], "a subfolder or a worktree starts in the project's room"
        with mock.patch.dict(os.environ, HOME=str(home)):
            assert agents.repository(home / "x") is None and agents.project(str(home / "x")) == "x" and agents.project(str(home)) == "Home folder"
        with mock.patch("os.path.ismount", lambda p: p == "/Volumes/Disk"):
            assert agents.project("/Volumes/Disk") == "No project" and agents.project("/Volumes/Disk/app") == "app"


def test_clones_of_one_repository_share_a_room():
    with tempfile.TemporaryDirectory() as tmp:
        use_root(tmp)
        def clone(where, url):
            d = make_repo(Path(tmp) / where, "pals")
            (d / ".git" / "config").write_text(f'[core]\n\tbare = false\n[remote "origin"]\n\turl = {url}\n\tfetch = +refs/heads/*\n')
            return d
        first = clone("work", "https://github.com/Acme/pals.git")
        assert agents.repository(first) == "pals"
        temp = [clone("tmp.a", "git@github.com:acme/pals.git"), clone("tmp.b", "ssh://git@github.com:22/acme/pals"), clone("tmp.c", "https://u:p@github.com/acme/pals/")]
        assert [agents.repository(d) for d in temp] == ["pals"] * 3, "https, ssh and a password make no second room"
        other = clone("fork", "https://github.com/someone/pals.git")
        plain = make_repo(Path(tmp) / "loose", "pals")
        assert (agents.repository(other), agents.repository(plain)) == ("fork/pals", "loose/pals"), "another repository keeps its own room"
        assert [agents.origin(d / ".git") for d in (first, plain)] == ["github.com/acme/pals", None]


def test_a_coordinator_has_a_desk_only_while_a_thread_is_in_a_room():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        agents._rooms.clear()
        app = make_repo(Path(tmp) / "code", "pals")
        old_thread = [spawned("session_01Proj"), call("Edit", "e1", file_path=str(app / "board.py")), *(call("Read", f"r{i}", file_path=str(app / f"f{i}.py")) for i in range(6))]
        transcript(root, "-disk", "ended", old_thread)
        transcript(root, "-disk", "live", [spawned("session_01Proj"), text("checking")])
        transcript(root, "-disk", "mine", [user("hi")])
        rooms_of = lambda s: {r["project"]: [(a["name"], a["team"]) for a in r["agents"]] for r in s["rooms"]}
        with mock.patch("os.path.ismount", lambda p: p == "/Volumes/Disk"):
            agents.listing = lambda: [{"sessionId": "mine", "cwd": "/Volumes/Disk", "name": "Mine", "status": "busy", "pid": 1}]
            assert rooms_of(agents.snapshot()) == {"No project": [("Mine", None)]}, "a coordinator none of whose threads is listed has no desk"
            agents.listing = lambda: [{"sessionId": "live", "cwd": "/Volumes/Disk", "name": "Live", "status": "busy", "pid": 2}]
            s = agents.snapshot()
            assert rooms_of(s) == {"pals": [(agents.LEAD, ["live"]), ("Live", None)]}, "a thread that names no project sits in its coordinator's room"
            assert s["rooms"][0]["agents"][0]["since"] is None
            os.utime(root / "projects" / "-disk" / "live.jsonl", (time.time() - agents.HOME_SECONDS - 60,) * 2)
            agents.listing = lambda: [{"sessionId": "live", "cwd": "/Volumes/Disk", "name": "Live", "status": "idle"}]
            s = agents.snapshot()
            assert [a["id"] for a in s["home"]] == ["live"] and rooms_of(s) == {}, "the board leaves with its last thread"


def test_a_project_replaced_by_one_of_its_name_leaves_with_its_threads():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        agents._rooms.clear()
        now = time.time()
        rows = [("old1", "Site 002", "chan_01Old", -3600, True), ("old2", "Site 002", "chan_01Old", -4000, False), ("new1", "Site 002", "chan_01New", -60, False),
                ("lib", "Library", "chan_01Lib", -5000, False), ("twinA1", "Twin", "chan_01TwinA", -300, False), ("twinB", "Twin", "chan_01TwinB", -200, False),
                ("twinA2", "Twin", "chan_01TwinA", -100, False), ("blank1", "\u200b", "chan_01Blank1", -900, False), ("blank2", "\u200b\u200b", "chan_01Blank2", -30, False)]
        for sid, name, chan, offset, _ in rows:
            transcript(root, "-x-app", sid, [spawned("session_01S"), named(name, chan), text("on it")])
            os.utime(root / "projects" / "-x-app" / f"{sid}.jsonl", (now + offset,) * 2)
        listed = lambda skip: [{"sessionId": sid, "cwd": "/x/app", "name": sid, **({"status": "busy", "pid": 1} if busy else {"status": "idle"})}
                               for sid, _, _, _, busy in rows if sid != skip]
        desks = lambda s: {a["id"]: a["team"] for r in s["rooms"] for a in r["agents"] if a["team"] is not None}
        shown = lambda s: {a["id"] for _, a in agents.people(s)}
        agents.listing = lambda: listed("new1")
        s = agents.snapshot()
        assert desks(s)["chan_01Old"] == ["old1"] and "old2" in {a["id"] for a in s["home"]}, "before the name is taken again, the old project shows"
        agents.listing = lambda: listed(None)
        s = agents.snapshot()
        assert "chan_01Old" not in desks(s) and not {"old1", "old2"} & shown(s), "the replaced project and its threads leave the rooms and home"
        assert desks(s)["chan_01New"] == ["new1"] and [a["model"] for r in s["rooms"] for a in r["agents"] if a["team"] is not None].count("Site 002") == 1
        assert {"chan_01TwinA", "chan_01TwinB", "chan_01Blank1", "chan_01Blank2"} <= desks(s).keys(), "projects in use at once keep their desks"
        assert {"twinA1", "twinA2", "twinB", "blank1", "blank2", "new1"} <= shown(s) and "chan_01Lib" not in desks(s) and "lib" in {a["id"] for a in s["home"]}
        before = (desks(s), shown(s))
        for cache in (agents._leads, agents.lead_names, agents._rooms, agents._places):
            cache.clear()
        s = agents.snapshot()
        assert (desks(s), shown(s)) == before, "a restart gives the same board"


def seen(tmp, cwd, picks):
    """recent_projects of a session started in `cwd`; each pick is a folder, or a tuple of folders one call names. Oldest first."""
    log = Path(tmp) / "t.jsonl"
    log.write_text("".join(json.dumps({**call("Bash", str(i), command=" ".join(f"{p}/f" for p in (pick if isinstance(pick, tuple) else (pick,)))),
                                       "cwd": str(cwd)}) + "\n" for i, pick in enumerate(picks)))
    return agents.recent_projects(log)


def room_after(tmp, cwd, picks):
    agents._rooms.clear()
    return agents.room("s", str(cwd), seen(tmp, cwd, picks))


def test_recent_projects_reads_paths_in_any_value():
    with tempfile.TemporaryDirectory() as tmp:
        root, a, b, spaced, home = use_root(tmp), make_repo(tmp, "alpha"), make_repo(tmp, "beta"), make_repo(tmp, "My Repo"), Path(tmp) / "home"
        make_repo(home, "x")
        log = root / "t.jsonl"
        recs = [call("Edit", "1", file_path=f"{a}/x.py"),
                call("Bash", "2", command=f"cd {a} && cp 'src.txt' \"{b}/dst.txt\"; ls /tmp"),
                call("Grep", "3", pattern="no path", path="relative/dir"),
                call("mcp__x__y", "4", nested={"list": [f"{b}/z"]}),
                {**call("Edit", "5", file_path=f"{a}/h.py"), "isSidechain": True},
                call("Bash", "6", command="curl https://example.com/a/b")]
        log.write_text("".join(json.dumps(r) + "\n" for r in recs))
        assert agents.recent_projects(log) == [["beta"], ["beta", "alpha"], ["alpha"]], "newest first, a project once per call, none for the rest"
        log.write_text("".join(json.dumps(call("Read", str(i), file_path=f"{a if i % 2 else b}/f")) + "\n" for i in range(50)))
        got = agents.recent_projects(log)
        assert len(got) == agents.CALLS and got[0] == ["alpha"] and agents.recent_projects(root / "missing.jsonl") == [], "at most 20 calls"
        recs = [call("Edit", "1", file_path=f"{spaced}/f.py"), call("Bash", "2", command=f'cd "{spaced}" && ls'),
                call("Bash", "3", command=f"git -C {a} status"), call("Bash", "4", command="cd ~/x")]
        log.write_text("".join(json.dumps(r) + "\n" for r in recs))
        with mock.patch.dict(os.environ, HOME=str(home)):
            assert agents.recent_projects(log) == [["x"], ["alpha"], ["My Repo"], ["My Repo"]], "quoted paths whole, ~ expanded, unquoted as before"
        # one call with 50,000 paths, and the same in a list
        log.write_text(json.dumps(call("Bash", "1", command=" ".join(f"/q/d{i}/f" for i in range(50000)), more=[f"/q/e{i}/f" for i in range(50000)])) + "\n")
        with within(0.5), mock.patch.object(agents, "repository", wraps=agents.repository) as looked_up:
            agents.recent_projects(log)
        assert 0 < looked_up.call_count <= agents.PATHS, looked_up.call_count
        # helper transcripts are not searched for projects
        log.write_text(json.dumps(call("Edit", "1", file_path=f"{a}/x.py")) + "\n")
        (root / "h.jsonl").write_text(log.read_text())
        assert agents._cached(root / "h.jsonl", helper=True)["projects"] == [] and agents._cached(log)["projects"] == [["alpha"]]


def test_the_room_is_the_project_most_calls_touched():
    with tempfile.TemporaryDirectory() as tmp:
        a, b, c, d = (make_repo(tmp, n) for n in ("alpha", "beta", "gamma", "delta"))
        outside = Path(tmp) / "scratch-workspaces" / "9"
        outside.mkdir(parents=True)
        plain = Path(tmp) / "plain"
        plain.mkdir()
        assert room_after(tmp, a, [a] * 9 + [b] * 11) == "beta", "11 of 20 moves it"
        assert room_after(tmp, a, [a] * 10 + [b] * 10) == "alpha", "10 of 20 is not more than half"
        assert room_after(tmp, a, [a] * 16 + [b] * 4) == "alpha", "four calls elsewhere do not move it"
        assert room_after(tmp, a, [a] * 5 + [b] * 5 + [c] * 2) == "alpha", "no project with more than half: the start folder"
        assert room_after(tmp, a, [b] * 5 + [a] * 2) == "beta", "five calls do"
        for cwd, name in ((outside, "No project"), (Path.home(), "Home folder")):
            assert room_after(tmp, cwd, [b] * 4) == name, "four calls do not move a session started outside any project"
            assert room_after(tmp, cwd, [b] * 5) == "beta" and agents.room("s", str(cwd), []) == "beta", "five do, and it stays"
        assert room_after(tmp, outside, [b] * 5 + [a] * 5) == "No project", "five of ten is not more than half"
        assert room_after(tmp, outside, []) == "No project", "no calls: what it is today"
        assert room_after(tmp, plain, [plain] * 15 + [b] * 5) == "plain", "a project folder without git stays"
        assert room_after(tmp, plain, [plain] * 6 + [b] * 14) == "beta", "and moves with enough calls elsewhere"
        assert room_after(tmp, plain, [b]) == "plain", "one call elsewhere does not move it"
        assert room_after(tmp, outside, [outside] * 3) == "No project", "its own folder counts for nothing"
        assert room_after(tmp, a, [(a, b)] * 20) == "alpha", "a project named in every call has no edge over the start folder"
        picks = [(b, c, d)] * 11 + [a] * 9
        moved = room_after(tmp, a, picks)
        assert moved in ("beta", "gamma", "delta") and agents.room("s", str(a), seen(tmp, a, picks)) == moved, "a tie: one of them, and the same next time"
        agents._rooms["s"] = ["gamma", time.time()]
        assert agents.room("s", str(a), [["alpha"]] * 3 + [["beta"]] * 3) == "gamma", "no majority: the room it had"
        assert agents.room("s", str(a), [["beta"]] * 6) == "beta"
        assert agents.room("s", str(a), [["alpha", "beta"]] * 6) == "beta", "a tie holding its room stays"
        assert agents.room("s", str(a), []) == "beta", "and it remembers"
        root, junk = use_root(tmp), [call("Read", "j", file_path=1), {"type": "assistant", "message": "odd"}, call("Read", "k", file_path="/no/such/dir/at/all")]
        transcript(root, "-a", "s1", junk + [call("Edit", str(i), file_path=f"{b}/f{i}") for i in range(7)])
        transcript(root, "-a", "s2", [text("hello")])
        agents._rooms.clear()
        agents.listing = lambda: [{"sessionId": s, "cwd": str(a), "name": s, "status": "busy"} for s in ("s1", "s2")]
        assert [(r["project"], [x["id"] for x in r["agents"]]) for r in agents.snapshot()["rooms"]] == [("alpha", ["s2"]), ("beta", ["s1"])], "through snapshot"


def test_one_call_moves_a_thread_but_not_a_session():
    with tempfile.TemporaryDirectory() as tmp:
        root, outside = use_root(tmp), Path(tmp) / "scratch-workspaces" / "9"
        outside.mkdir(parents=True)
        alpha, beta = (make_repo(tmp, n) for n in ("alpha", "beta"))
        look = [call("Read", "r", file_path=str(beta / "notes.md"))]
        transcript(root, "-x", "busy", [spawned("session_01Lead")] + [call("Edit", str(i), file_path=f"{alpha}/f{i}") for i in range(9)])
        transcript(root, "-x", "short", [spawned("session_01Lead")] + look)
        transcript(root, "-x", "typed", [user("have a look")] + look)
        # a thread without a room joins the coordinator's newest thread: were that this one, it would be in beta without the rule
        os.utime(root / "projects/-x/short.jsonl", (time.time() - 60,) * 2)
        agents.listing = lambda: [{"sessionId": s, "cwd": str(outside), "name": s, "status": "busy"} for s in ("busy", "short", "typed")]
        agents._rooms.clear()
        assert agents.room("inside", str(alpha), [["beta"]] * 4, "session_01Lead") == "alpha", "four calls do not move a thread started in a project"
        assert agents.room("inside", str(alpha), [["beta"]] * 5, "session_01Lead") == "beta", "five do"
        for refresh in range(2):
            where = {a["id"]: r["project"] for r in agents.snapshot()["rooms"] for a in r["agents"]}
            assert where == {"busy": "alpha", "short": "beta", "typed": "No project", "session_01Lead": "alpha"}, (refresh, where)  # one thread in each room: the coordinator takes the first by name


def test_time_worked_follows_the_agent_between_projects():
    def at(project, state, t, since):
        return snap(row(project, "a", state, since=NOON + since), now=NOON + t)
    snaps = [at("one", "Working", t, 0) for t in range(0, 50, 10)] + [at("two", "Working", t, 0) for t in range(50, 90, 10)] + [at("two", "Idle", 90, 90)]
    with tempfile.TemporaryDirectory() as tmp:
        agents._counted.clear()
        h, before, totals = Path(tmp) / "h.jsonl", None, []
        for s in snaps:
            agents.record(h, before, s, s["now"])
            totals.append(agents.recap(h, s["now"], s["rooms"])["seconds"])
            before = s
        assert totals == sorted(totals) and totals[-1] == 90, totals
        assert [(x["project"], x["seconds"]) for x in lines_of(h)] == [("one", 50), ("two", 40)], lines_of(h)
    agents._counted.clear()
    with tempfile.TemporaryDirectory() as tmp:
        h = Path(tmp) / "h.jsonl"
        agents.record(h, at("one", "Working", 0, 0), at("two", "Idle", 30, 30), NOON + 30)
        assert [(x["project"], x["seconds"]) for x in lines_of(h)] == [("one", 30)], "a move in the same refresh as the stop: the old project gets the time"


def test_service_file():
    kept = pals.MAC
    try:
        pals.MAC = True
        plist = plistlib.loads(pals.service_file())
        assert plist["ProgramArguments"][-1] == "serve" and plist["EnvironmentVariables"]["PATH"] == os.environ["PATH"]
        pals.MAC = False
        unit = pals.service_file().decode()
        assert 'serve"\n' in unit and 'Environment="PATH=' in unit and "WantedBy=default.target" in unit
    finally:
        pals.MAC = kept


if __name__ == "__main__":
    sys.modules["test_agents"] = sys.modules["__main__"]  # test_names imports its helpers from here
    import test_names, test_readme
    for name, fn in [*globals().items(), *vars(test_names).items(), *vars(test_readme).items()]:
        if name.startswith("test_") and callable(fn):
            agents._labels.clear(), agents._known.clear()  # room names outlive a test's folders
            agents._loaded[0] = False
            fn()
    print("ok")
