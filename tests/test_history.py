"""Checks for the history file: record and recap. Run with the others: python3 tests/test_agents.py"""
import json, tempfile, time
from pathlib import Path
from unittest import mock

import agents, common, places
import server as board
from test_agents import NOON, aged, lines_of, row, snap, text, transcript, use_root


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


def test_history_owner():
    with tempfile.TemporaryDirectory() as tmp, mock.patch.multiple(
        places, HISTORY=Path(tmp) / "unused", _labels={}, _known={}, _loaded=[False]
    ):
        root = use_root(tmp)
        assert places.HISTORY == root / "history.jsonl", places.HISTORY
        folder = root / "app"
        folder.mkdir()
        places.HISTORY.write_text(json.dumps({"folder": str(folder), "project": "Saved"}) + "\n")
        assert places.label(folder) == "Saved"

        with mock.patch.object(places, "_labels", {"desk": str(folder)}), mock.patch.dict(agents._counted, clear=True):
            for sid, arguments, expected in (("default", (), str(folder)), ("empty", ({},), None)):
                h = root / f"{sid}.jsonl"
                before = snap(row("desk", sid, "Working", NOON), now=NOON)
                agents.record(h, before, snap(now=NOON + 10), NOON + 10, *arguments)
                saved = lines_of(h)
                assert len(saved) == 1, saved
                assert saved[0].get("folder") == expected, saved
                assert ("folder" in saved[0]) == (expected is not None), saved
                assert agents.recap(h, NOON + 10)["seconds"] == 10

    assert not {"HISTORY", "_labels", "_known", "_loaded"}.intersection(vars(agents))


def test_history_ceiling():
    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(common, "HISTORY_BYTES", 256):
        root = use_root(tmp)
        h, reference = places.HISTORY, root / "reference.jsonl"
        seed = (json.dumps({"folder": str(root / "garden"), "project": "garden"}) + "\n").encode()
        h.write_bytes(seed)
        reference.write_bytes(seed)
        agents._counted.clear()
        for i in range(12):
            now, sid = NOON + i * 10, str(i)
            before = snap(row("desk", sid, "Working", now - 8), now=now - 8)
            agents.record(h, before, snap(now=now), now, {})
            with reference.open("ab") as stream:
                stream.write((json.dumps({"at": now, "id": sid, "name": sid, "project": "desk",
                                          "family": "opus", "seconds": 8}) + "\n").encode())
            assert h.stat().st_size <= 512, h.stat().st_size
            today = agents.recap(h, now)
            assert today == agents.recap(reference, now), today
        assert today["seconds"] == 16, today

    for window in (256, 1_000_000):
        tail = {"at": NOON - 5, "id": "a", "project": "desk", "name": "a", "family": "opus", "seconds": 8}
        fields = {"at": NOON, "id": "a", "name": "a", "project": "desk", "family": "opus", "seconds": 8}
        final = (json.dumps(fields) + "\n").encode()
        crlf = json.dumps(tail).encode() + b"\r\n"
        # Put the cut on the line start, on its preceding LF, or inside a UTF-8 code point.
        for ending in (crlf + b" " * (window - len(final) - len(crlf) - 1) + b"\n",
                       crlf + b" " * (window - len(final) - len(crlf)) + b"\n",
                       "é".encode() + b" " * (window - len(final) - len(crlf) - 1) + b"\n" + crlf,
                       crlf + b'{"id":"torn'):
            for overflow in (0, 1):
                with tempfile.TemporaryDirectory() as tmp, mock.patch.object(common, "HISTORY_BYTES", window):
                    h, reference = Path(tmp) / "history.jsonl", Path(tmp) / "reference.jsonl"
                    separator = b"" if ending.endswith(b"\n") else b"\n"
                    padding = 2 * window + overflow - len(ending + separator + final)
                    seed = b"x" * (padding - 1) + b"\n" + ending
                    h.write_bytes(seed)
                    reference.write_bytes(seed + separator + final)
                    agents._counted.clear()
                    before = snap(row("desk", "a", "Working", NOON - 8), now=NOON - 8)
                    agents.record(h, before, snap(now=NOON), NOON, {})
                    size = h.stat().st_size
                    if overflow:
                        assert size <= window + 1, size
                    else:
                        assert size == 2 * window, size
                    assert agents.recap(h, NOON) == agents.recap(reference, NOON)
                    next_fields = {**fields, "family": "codex", "at": NOON + 10}
                    before = snap(row("desk", "a", "Working", NOON + 2, family="codex"), now=NOON + 2)
                    agents.record(h, before, snap(now=NOON + 10), NOON + 10, {})
                    with reference.open("ab") as stream:
                        stream.write((json.dumps(next_fields) + "\n").encode())
                    assert agents.recap(h, NOON + 10) == agents.recap(reference, NOON + 10)

        for count in (1, 4):
            with tempfile.TemporaryDirectory() as tmp, mock.patch.object(common, "HISTORY_BYTES", window):
                h, reference = Path(tmp) / "history.jsonl", Path(tmp) / "reference.jsonl"
                projects = ["x" * (2 * window)] if count == 1 else ["x" * (window * 3 // 4)] * (count - 1) + ["desk"]
                incoming = [{**fields, "id": str(i), "name": str(i), "project": project}
                            for i, project in enumerate(projects)]
                reference.write_bytes("".join(json.dumps(line) + "\n" for line in incoming).encode())
                agents._counted.clear()
                before = snap(*(row(item["project"], item["id"], "Working", NOON - 8) for item in incoming),
                              now=NOON - 8)
                agents.record(h, before, snap(now=NOON), NOON, {})
                assert h.stat().st_size <= window + 1
                assert agents.recap(h, NOON) == agents.recap(reference, NOON)
                if count == 1:
                    assert h.read_bytes() == b"\n"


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


def test_record_separates_history_tail():
    with tempfile.TemporaryDirectory() as tmp:
        use_root(tmp)
        h = places.HISTORY
        good = json.dumps({"at": NOON - 10, "id": "a", "name": "A", "project": "App", "family": "opus", "seconds": 5}).encode()
        before = snap(row("App", "b", "Working", since=NOON - 30), now=NOON - 10)
        expected = {"at": NOON, "id": "b", "name": "b", "project": "App", "family": "opus", "seconds": 30}
        for seed, separator in ((None, b""), (b"", b""), (good + b"\n", b""), (good + b"\r\n", b""),
                                (good + b'\n{"id":"torn', b"\n"), (good, b"\n")):
            agents._counted.clear()
            prefix = seed or b""
            if seed is not None:
                h.write_bytes(seed)
            agents.record(h, None, before, NOON - 10)
            if seed is None:
                assert not h.exists()
            else:
                assert h.read_bytes() == prefix
            agents.record(h, before, snap(now=NOON), NOON)
            actual = h.read_bytes()
            assert actual == prefix + separator + (json.dumps(expected) + "\n").encode(), actual
            assert agents.recap(h, NOON)["seconds"] == (35 if prefix else 30)


def test_record_appends_to_write_only_history():
    with tempfile.TemporaryDirectory() as tmp:
        use_root(tmp)
        h = places.HISTORY
        good = json.dumps({"at": NOON - 10, "id": "a", "name": "A", "project": "App", "family": "opus", "seconds": 5}).encode()
        before = snap(row("App", "b", "Working", since=NOON - 30), now=NOON - 10)
        expected = {"at": NOON, "id": "b", "name": "b", "project": "App", "family": "opus", "seconds": 30}
        open_path = Path.open

        def open_write_only(path, mode="r", *args, **kwargs):
            if path == h:
                modes.append(mode)
                if mode == "a+b":
                    raise PermissionError("history is write-only")
            return open_path(path, mode, *args, **kwargs)

        for prefix, separator in ((b"", b""), (good + b"\n", b"\n"), (good + b'\n{"id":"torn', b"\n")):
            agents._counted.clear()
            h.write_bytes(prefix)
            modes = []
            with mock.patch.object(Path, "open", open_write_only):
                agents.record(h, before, snap(now=NOON), NOON)
            assert modes == ["a+b", "ab"]
            assert h.read_bytes() == prefix + separator + (json.dumps(expected) + "\n").encode()
            rows = [json.loads(x) for x in common._history_lines(h) if x not in ("", '{"id":"torn')]
            assert rows == ([json.loads(good), expected] if prefix else [expected])
            assert agents.recap(h, NOON)["seconds"] == (35 if prefix else 30)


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


def test_recap_skips_overflowing_ranges():
    with tempfile.TemporaryDirectory() as tmp:
        h = Path(tmp) / "history.jsonl"
        t = NOON - 10
        a = {"at": t, "id": "a", "name": "A", "project": "App", "family": "opus", "seconds": 5}
        b = {**a, "id": "b", "name": "B", "seconds": 6}
        for at, seconds in ((1.5e308, -1.5e308), (-1.5e308, 1.5e308), (10**308, -10**308), (-10**308, 10**308)):
            x = {**a, "id": "x", "name": "X", "at": at, "seconds": seconds}
            h.write_text("".join(json.dumps(e) + "\n" for e in (a, x, b)))
            today = agents.recap(h, NOON)
            assert today["seconds"] == 11 and len(today["projects"]) == 1
            assert [(e["name"], e["seconds"], e["spans"]) for e in today["projects"][0]["agents"]] == [
                ("B", 6, [[t - 6, t]]), ("A", 5, [[t - 5, t]])]
        h.write_text(json.dumps(b) + "\n")
        assert agents.recap(h, NOON)["seconds"] == 6


def test_history_uses_physical_lines():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        h = places.HISTORY
        assert common._history_lines(h) == []
        assert agents.recap(h, NOON) == {"seconds": 0, "projects": []}
        h.write_bytes(b"")
        assert common._history_lines(h) == []
        assert agents.recap(h, NOON) == {"seconds": 0, "projects": []}

        folder = root / "shop"
        folder.mkdir()
        name = "Alice\u2028Smith"
        first = {"at": NOON - 10, "id": "a", "name": name, "project": "App", "family": "opus", "seconds": 5}
        a = json.dumps({**first, "folder": str(folder)}, ensure_ascii=False)
        b = json.dumps({**first, "id": "b", "name": "B", "seconds": 6}, ensure_ascii=False)
        h.write_bytes(a.encode() + b"\r\n\xffbad\rpart\n" + b.encode())
        lines = common._history_lines(h)
        assert lines == [a, "\ufffdbad\rpart", b], ascii(lines)
        assert agents.label(folder) == "App"
        today = agents.recap(h, NOON)
        assert today["seconds"] == 11
        assert [x["name"] for x in today["projects"][0]["agents"]] == ["B", name]


def test_recap_reads_only_the_end_of_a_big_history():
    with tempfile.TemporaryDirectory() as tmp:
        h = Path(tmp) / "history.jsonl"
        old = json.dumps({"at": NOON - 100, "id": "x", "name": "Far back", "project": "gone", "family": "opus", "seconds": 60}) + "\n"
        recent = json.dumps({"at": NOON - 10, "id": "a", "name": "A", "project": "app", "family": "opus", "seconds": 5}) + "\n"
        filler = json.dumps({"at": 1, "project": "p", "family": "opus", "seconds": 1}) + "\n"
        h.write_text(old + filler * (common.HISTORY_BYTES // len(filler) + 10) + recent)
        today = agents.recap(h, NOON)
        assert [p["project"] for p in today["projects"]] == ["app"], "the first lines are beyond the end that is read"


def test_a_big_history_drops_its_first_line_because_the_read_starts_mid_line():
    with tempfile.TemporaryDirectory() as tmp:
        h = Path(tmp) / "history.jsonl"
        h.write_text("first line, cut in the middle\nsecond\nthird\n")
        # The +2 limit and one extra byte start the read three bytes before the second line.
        # The read discards the remaining fragment of the first line.
        with mock.patch.object(common, "HISTORY_BYTES", len("second\nthird\n") + 2):
            assert common._history_lines(h) == ["second", "third"], "the broken first line is skipped, the rest is read"
        assert common._history_lines(h) == ["first line, cut in the middle", "second", "third"], "a small history is read whole"


def test_a_big_history_keeps_its_first_line_when_the_cut_lands_on_a_line_start():
    with tempfile.TemporaryDirectory() as tmp:
        h = Path(tmp) / "history.jsonl"
        h.write_text("a\nbbbb\ncc\n")
        with mock.patch.object(common, "HISTORY_BYTES", len("bbbb\ncc\n")):  # the read begins exactly where bbbb does
            assert common._history_lines(h) == ["bbbb", "cc"], "a whole first line is kept"
        with mock.patch.object(common, "HISTORY_BYTES", len("a\nbbbb\ncc\n")):
            assert common._history_lines(h) == ["a", "bbbb", "cc"], "a history of exactly the limit is read whole"
        with mock.patch.object(common, "HISTORY_BYTES", len("a\nbbbb\ncc\n") - 1):  # one byte over: the extra byte still starts at the file's first byte
            assert common._history_lines(h) == ["a", "bbbb", "cc"], "a history one byte over the limit keeps its first line"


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
        assert len(lines_of(places.HISTORY)) == 1


def test_an_agent_at_home_is_idle_for_the_record():
    home = row("app", "a", "Idle", since=NOON + 5)[1]
    before = {**snap(row("app", "a", "Working", since=NOON - 100), now=NOON), "home": []}
    after = {**snap(now=NOON + 10), "home": [{**home, "project": "app"}]}
    with tempfile.TemporaryDirectory() as tmp:
        h = Path(tmp) / "history.jsonl"
        agents._counted.clear()
        agents.record(h, before, after, NOON + 10)
        assert [x["seconds"] for x in lines_of(h)] == [105], "it stopped working at its status time, it did not go missing"


def test_a_missing_status_time_changes_no_time_worked():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        transcript(root, "-x-app", "s1", [text("hi")])
        agents._counted.clear()
        row = {"sessionId": "s1", "cwd": "/x/app", "name": "s1", "status": "busy"}
        agents.listing = lambda: [row]
        first = agents.snapshot()
        agents.record(places.HISTORY, None, first, first["now"])
        row["status"] = "idle"
        aged(root / "projects" / "-x-app" / "s1.jsonl", 0)
        second = {**agents.snapshot(), "now": first["now"] + 20}
        agents.record(places.HISTORY, first, second, second["now"])
        assert [x["seconds"] for x in lines_of(places.HISTORY)] == [20], "the transcript's change time does not end the stretch"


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


def observed(offset, status, *rows, attached=()):
    view = snap(*rows, now=NOON + offset)
    visible = {("codex:" if a["family"].startswith("codex") else "claude:") + a["id"] for _, a in rows}
    return dict(view, status=status, observed=visible | set(attached), attached=set(attached))


def test_observation_gap():
    for move_codex, registered in ((False, True), (True, True), (False, False)):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(agents._counted, clear=True):
            path = Path(tmp) / "history"
            codex = row("Kitchen", "x", "Working", NOON - 10, "codex-sol")
            claude = row("Garden", "c", "Working", NOON - 10)
            recovered = ("Meadow", claude[1])
            before, totals, confirmed = None, [], []
            folders = {"Garden": "/garden", "Kitchen": "/kitchen", "Meadow": "/meadow", "Pantry": "/pantry"} if registered else {}
            for offset in (-10, 0, 10, 20, 30, 40):
                if offset == 20 and move_codex:
                    codex = ("Pantry", codex[1])
                rows = (codex, claude) if offset < 10 else (codex,) if offset < 30 else (codex, recovered) if offset == 30 else ()
                after = observed(offset, "pending" if offset in (10, 20) else "fresh", *rows)
                agents.record(path, before, after, after["now"], folders)
                today = agents.recap(path, after["now"], after["rooms"])
                totals.append(today["seconds"])
                confirmed.append(sum(a["seconds"] for p in today["projects"] for a in p["agents"] if a["name"] == "c"))
                before = after
            assert totals == [0, 20, 30, 40, 50, 70], totals
            assert confirmed == [0, 10, 10, 10, 10, 20], confirmed

            def saved(at, seconds, sid, project, family):
                line = dict(at=NOON + at, seconds=seconds, id=sid, name=sid, project=project, family=family)
                return dict(line, folder=folders[project]) if registered else line

            lines = lines_of(path)
            assert [e for e in lines if e["id"] == "c"] == [saved(0, 10, "c", "Garden", "opus"), saved(40, 10, "c", "Meadow", "opus")]
            assert [e for e in lines if e["id"] == "x"] == (
                [saved(20, 30, "x", "Kitchen", "codex-sol"), saved(40, 20, "x", "Pantry", "codex-sol")] if move_codex
                else [saved(40, 50, "x", "Kitchen", "codex-sol")])

    for status in ("fresh", "absent", "pending"):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(agents._counted, clear=True):
            path = Path(tmp) / "history"
            c = row("Garden", "c", "Working", NOON - 10)
            before = None
            for sample in ((observed(0, status), observed(20, "fresh", c)) if status == "pending" else
                           (observed(-10, "fresh", c), observed(0, "fresh", c), observed(10, status), observed(20, "fresh", c))):
                agents.record(path, before, sample, sample["now"], {})
                before = sample
            assert agents.recap(path, sample["now"], sample["rooms"])["seconds"] == 30
            assert [e["seconds"] for e in lines_of(path)] == ([] if status == "pending" else [20])


def test_owner_handoff():
    for old, new in (("opus", "codex-sol"), ("codex-sol", "opus")):
        for late_since in (False, True):
            with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(agents._counted, clear=True):
                path = Path(tmp) / "history"
                first = row("Garden", "same", "Working", NOON - 10, old)
                first[1]["name"] = "Original"
                renamed = ("Garden", dict(first[1], name="Previous desk"))
                arrival = row("Garden", "same", "Working", NOON + (35 if late_since else -10), new)
                arrival[1]["name"] = "New desk"
                before = observed(-10, "fresh", first)
                middle = observed(20, "fresh", renamed)
                after = observed(30, "fresh", arrival)
                for previous, view in ((None, before), (before, middle), (middle, after)):
                    agents.record(path, previous, view, view["now"], {})
                end = NOON + 40

                def named(today):
                    return [(a["name"], a["family"], a["seconds"]) for a in today["projects"][0]["agents"]]

                expected = [("Previous desk", old, 40), ("New desk", new, 5 if late_since else 10)]
                assert named(agents.recap(path, end, after["rooms"])) == expected
                agents.record(path, after, observed(40, "fresh"), end, {})
                assert named(agents.recap(path, end)) == expected
                assert [(e["id"], e["at"], e["seconds"]) for e in lines_of(path)] == [
                    ("same", NOON + 30, 40), ("same", end, expected[-1][2])]
