"""Private reported Codex usage from synthetic rollout files."""
import os
import tempfile
import time
from contextlib import contextmanager
from unittest import mock

import agents
import codex
import test_codex as x
import test_codex_mtime as mtime


@contextmanager
def daily_home():
    # Keep ordinary records clear of midnight, including under the suite's synthetic TZ.
    noon = int(time.mktime(time.localtime(x.BASE)[:3] + (12, 0, 0, 0, 0, -1)))
    with tempfile.TemporaryDirectory() as tmp, x.codex_home(tmp) as home, \
            mock.patch.object(x, "BASE", noon), mock.patch.dict(codex._cache, clear=True):
        yield home


def measurement(thread="a", response="r", counts=(10, 4, 3), t=2, **fields):
    usage = dict(zip(("input_tokens", "cached_input_tokens", "output_tokens"), counts))
    return x.rec("token_usage_record", t, thread_id=thread, response_id=response, usage=usage, **fields)


def studio(now=None):
    return codex.read(x.BASE + 100 if now is None else now, studio=True)


def test_reported_counts():
    with daily_home() as home:
        stamp = x.BASE
        for records, expected in (
            ([measurement(), measurement(response="s")], 18),
            ([measurement(counts=(10, 10, 0))], 0),
            ([measurement(counts=(10, 0, 3))], 13),
        ):
            path = x.write_log(home, "a", records, stamp)
            rows = studio()
            batch = codex._cache[path][1].measurements
            assert isinstance(batch, tuple) and len(batch) == len(records)
            assert all(row[1:4] == ("a", rec["payload"]["response_id"],
                                    tuple(rec["payload"]["usage"].values()))
                       for row, rec in zip(reversed(batch), records))
            assert rows.tokens == {None: expected}

        keys = tuple(measurement()["payload"]["usage"])
        bad = []
        for key in keys:
            for value in (None, -1, True, "4", 4.0, float("nan"), float("inf"), 10**400, 2**63):
                row = measurement()
                row["payload"]["usage"][key] = value
                bad.append(row)
            row = measurement()
            del row["payload"]["usage"][key]
            bad.append(row)
        bad.extend([
            measurement(counts=(3, 4, 0)), measurement(thread=" "), measurement(thread="a" * 257),
            measurement(response=""), measurement(response="r" * 257),
            dict(measurement(), timestamp="2026-01-01T12:00:02"),
            dict(measurement(), timestamp="2026-01-01T12:00:02." + "0" * 64 + "Z"),
            dict(measurement(), type="event_msg"), dict(measurement(), payload=[]),
            x.rec("token_usage_record", 2, thread_id="a", response_id="r",
                  thread_total_usage=measurement()["payload"]["usage"]),
            x.ev("token_count", 2, info={"total_token_usage": {"total_tokens": 200}}),
        ])
        for row in bad:
            for neighbor in ([], [measurement(response="ok")]):
                path = x.write_log(home, "a", [row, *neighbor], stamp)
                with path.open("ab") as log:
                    log.write(b'{"type":"token_usage_record","x":"' + b"x" * 64_000 + b'\n')
                os.utime(path, (stamp, stamp))
                codex._cache.clear()
                total = studio().tokens
                assert total == ({None: 9} if neighbor else None), (row, total)


def turn(thread, turn_id, cwd, *rows, t=1):
    return [x.ev("task_started", t, turn_id=turn_id),
            x.rec("turn_context", t, thread_id=thread, turn_id=turn_id, cwd=cwd,
                  model="gpt-6.2-sol", effort="high"),
            *rows, x.ev("task_complete", t + 5, turn_id=turn_id)]


def test_reported_identity():
    with daily_home() as home:
        stamp = x.BASE
        a = turn("a", "turn-a", "/garden", measurement(turn_id="turn-a"),
                 measurement(response="s", turn_id="turn-a"))
        replay = turn("a", "replay", "/pond",
                      measurement(t=12, turn_id="replay", session_id="unrelated"), t=11)
        replay[2]["payload"] = dict(reversed(list(replay[2]["payload"].items())))
        b = turn("b", "turn-b", "/pond", measurement("b", turn_id="turn-b"),
                 measurement(turn_id="turn-b"))
        for order in (1, -1):
            path = x.write_log(home, "a", a + replay if order == 1 else replay + a, stamp + order)
            x.write_log(home, "b", b, stamp - order)
            assert studio().tokens == {"/garden": 18, "/pond": 9}

        conflict = measurement(counts=(11, 5, 3), turn_id="turn-b")
        x.write_log(home, "b", b + [conflict, b[-2]], stamp)
        assert studio().tokens == {"/garden": 9, "/pond": 9}
        x.write_log(home, "b", b, stamp)
        x.write_log(home, "a", a + replay + [conflict, a[-3]], stamp)
        assert studio().tokens == {"/garden": 9, "/pond": 9}
        path.unlink()
        assert studio().tokens == {"/pond": 9}
        x.write_log(home, "a", a, stamp - 1)
        x.write_log(home, "replacement", [], stamp, meta={"id": "a"})
        assert studio().tokens == {"/pond": 9}

        older = x.write_log(home, "a", turn("a", "yesterday", "/garden",
                            measurement(t=2 - 90000, turn_id="yesterday"), t=1 - 90000)
                            + replay, stamp, meta={"id": "a"})
        newer = x.write_log(home, "replacement", [], stamp, meta={"id": "a"})
        b_path = x.write_log(home, "b", [measurement()], stamp)
        for delta in (-1, 0, 1):
            with mtime.projected_stat({older: mtime.NS, newer: mtime.NS + delta}), \
                    mock.patch.object(codex, "_rollouts", return_value=([newer, older, b_path], True)) as walk:
                assert studio().tokens is None
                walk.assert_called_once()
        with mtime.projected_stat({older: mtime.NS, newer: mtime.NS + 2}):
            x.write_log(home, "replacement", replay, stamp, meta={"id": "a"})
            assert studio().tokens == {"/pond": 9}
        for delta, expected in ((-1, None), (0, None), (1, {"/pond": 9})):
            with mtime.projected_stat({older: mtime.NS, newer: mtime.NS + delta}), \
                    mock.patch.object(codex, "_rollouts", return_value=([b_path, newer, older], True)) as walk:
                assert studio().tokens == expected
                walk.assert_called_once()


def test_reported_projects():
    with daily_home() as home:
        born = turn("a", "first", "/garden", measurement(turn_id="first"))
        resumed = turn("a", "second", "/pond",
                       measurement(response="s", counts=(10, 0, 3), t=12, turn_id="second"), t=11)
        for meta in (None, x.spawned("absent", "Seed")):
            path = x.write_log(home, "a", born + resumed, x.BASE, meta=meta)
            rows = studio()
            assert rows.tokens == {"/garden": 9, "/pond": 13}
            if meta:
                assert isinstance(codex._cache[path][1], codex.HelperFacts)
            assert studio().tokens == {"/garden": 9, "/pond": 13}

        start, ctx, row, end = born
        for records in (
            [row], [start, row, ctx, end],
            [start, ctx, dict(ctx, payload=dict(ctx["payload"], cwd="/elsewhere")), row, end],
            [start, dict(ctx, payload=dict(ctx["payload"], turn_id="wrong")), row, end],
            [start, dict(ctx, payload=dict(ctx["payload"], thread_id="foreign")), row, end],
            [start, dict(ctx, payload=dict(ctx["payload"], cwd="relative")), row, end],
            [start, dict(ctx, payload=dict(ctx["payload"], cwd="/x\0y")), row, end],
            [start, ctx, row, x.ev("task_complete", 6, turn_id="wrong")],
            [start, ctx, row, x.ev("task_complete", 6, turn_id="first", thread_id="foreign")],
            born + turn("a", "first", "/elsewhere", row),
            [start, *[x.rec("turn_context", 1, thread_id="a", turn_id=str(i), cwd="/pond")
                      for i in range(2047)], ctx, row, end],
            [start, *[x.rec("turn_context", 1, thread_id="a", turn_id=str(i), cwd="/pond")
                      for i in range(2048)], ctx, row, end],
        ):
            x.write_log(home, "a", records, x.BASE)
            assert studio().tokens == ({"/garden": 9} if len(records) == 2051 else {None: 9})


def test_reported_local_day():
    original = os.environ.get("TZ")
    try:
        with daily_home() as home:
            for day, next_day, start, before, after, end in (
                ("03-08", "03-09", "05:00", "06:30", "07:30", "04:00"),
                ("11-01", "11-02", "04:00", "05:30", "06:30", "05:00"),
            ):
                os.environ["TZ"] = "America/New_York"
                time.tzset()
                noon = int(codex.datetime.fromisoformat(f"2026-{day}T12:00:00+00:00").timestamp())
                midnight = int(codex.datetime.fromisoformat(f"2026-{next_day}T{end}:00+00:00").timestamp())
                timestamps = [f"{int(start[:2])-1:02}:59:59.999999999Z", start + ":00Z",
                              before + ":00Z", after + ":00Z", "12:00:00.000000000Z",
                              "13:00:00.000000001+01:00"]
                records = [dict(measurement(response=str(n), counts=(n, 0, 0)),
                                timestamp=f"2026-{day}T{stamp}")
                           for n, stamp in zip((9, 2, 3, 4, 5, 6), timestamps)]
                limit = x.ev("token_count", 0, rate_limits={
                    "limit_id": "codex", "primary": {
                        "window_minutes": 10080, "used_percent": 99, "resets_at": noon + 1000,
                    },
                })
                limit["timestamp"] = records[-1]["timestamp"]
                path = x.write_log(home, "a", [*records, limit], noon)
                assert studio(noon).tokens == {None: 14}
                with x.count_reads() as warm:
                    advanced = studio(noon + 0.000001)
                    assert advanced.tokens == {None: 20} and advanced.limits is None
                    assert studio(noon).tokens == {None: 14}
                    assert studio(midnight).tokens is None
                    os.environ["TZ"] = "UTC0"
                    time.tzset()
                    assert studio(noon).tokens == {None: 23}
                    assert warm == {}
                if day == "11-01":
                    os.environ["TZ"] = "America/New_York"
                    time.tzset()
                    first_midnight = midnight - 25 * 3600
                    os.utime(path, (first_midnight, first_midnight))
                    assert studio(midnight - 1).tokens is None
    finally:
        if original is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = original
        time.tzset()


def test_reported_short_reads():
    import codex_index

    for part in ("whole", "head", "tail", "index"):
        with daily_home() as home:
            cap = 4096 if part in ("head", "tail") else 8192
            earlier = [x.asked("Older title.")]
            x.write_log(home, "older", earlier, x.BASE - 1, meta={"id": "a"})
            end = x.ev("task_complete", 4, last_agent_message="Fresh reply.")
            limits = x.ev("token_count", 3, rate_limits={
                "limit_id": "codex", "primary": {
                    "window_minutes": 10080, "used_percent": 0, "resets_at": x.BASE + 1000,
                },
            })
            records = ([x.ri("reasoning", 1, data="x" * 8000)] if cap == 4096 else [])
            path = x.write_log(home, "a", [*records, measurement(), limits, end,
                                         x.ri("reasoning", 5, data="discard me")], x.BASE)
            index = home / "session_index.jsonl"
            index.write_text('{"id":"a","thread_name":"Known name"}\n{"padding":"xxx"}\n')
            attempts, index_short_reads = [], []

            def short_open(target, *args, **kwargs):
                f = open(target, *args, **kwargs)
                if target == path:
                    attempts.append(target)
                if target == (index if part == "index" else path):
                    read = f.read
                    call = 0

                    def short_read(n):
                        nonlocal call
                        call += 1
                        data = read(n)
                        if call == (2 if part == "tail" else 1):
                            if target == index:
                                index_short_reads.append(len(data) - len(data[:-10]))
                            return data[:-10]
                        return data

                    f.read = short_read
                return f

            with mock.patch.object(agents, "CAP", cap):
                with mock.patch.object(codex, "open", create=True, side_effect=short_open), \
                        mock.patch.object(codex_index, "open", create=True, side_effect=short_open):
                    rows = studio()
                    assert rows.tokens == ({None: 9} if part == "index" else None)
                    assert attempts == [path]
                    assert rows.limits["week"]["used"] == 0
                    detail = codex.detail("a", rows)
                    assert (detail["name"], detail["message"]) == ("Known name", "Fresh reply.")
                    assert index_short_reads == ([10] if part == "index" else [])
                with x.count_reads() as retry:
                    assert studio().tokens == {None: 9}
                    assert (path in retry) == (part != "index")
                with x.count_reads() as warm:
                    assert studio().tokens == {None: 9}
                    assert path not in warm


def _discovery_logs(home):
    from test_tokens import _limit_reading, _limit_window

    a = x.write_log(home, "a", [measurement(), _limit_reading(4, _limit_window(300, 11))], x.BASE)
    b = x.write_log(home, "b", [measurement("b")], x.BASE)
    return a, b


def _check_discovery(rows, desks, tokens, events=()):
    assert list(rows) == desks, (events, list(rows))
    assert rows.limits == {"hours": {"used": 11, "resets": x.BASE + 20}}, (events, rows.limits)
    assert rows.tokens == tokens, (events, rows.tokens)


def test_reported_discovery(only=None):
    scan = os.scandir
    for fault, warm, first in (("deny", True, False), ("partial", True, False),
                               ("deny", False, False), ("deny", True, True),
                               ("partial", True, True)):
        if only is not None and fault != only:
            continue
        with daily_home() as home:
            a, b = _discovery_logs(home)
            month = a.parent.parent
            failed = month / "14"
            failed.mkdir()
            b = b.rename(failed / b.name)
            visits, events = [], []

            def listing(path):
                path = x.Path(path)
                visits.append(path)
                if path == month:
                    return ordered_days()
                if path == failed:
                    if fault == "deny":
                        events.append("PermissionError")
                        raise PermissionError("fixture")
                    return x.partial_scandir(scan, path, events)
                return scan(path)

            @contextmanager
            def ordered_days():
                with scan(month) as entries:
                    yield iter(sorted(entries, key=lambda entry: entry.name, reverse=first))

            def poll():
                return studio(x.BASE + 10)

            if warm:
                _check_discovery(poll(), ["a", "b"], {None: 18})
            with mock.patch.object(os, "scandir", listing), x.count_reads() as reads:
                rows = poll()
            assert events == (["PermissionError"] if fault == "deny" else ["EIO", "closed"]), events
            _check_discovery(rows, ["a"], None, events)
            assert visits == [home / "sessions", month.parent, month,
                              *((failed, a.parent) if first else (a.parent, failed))], visits
            assert b not in codex._cache
            assert reads == ({} if warm else {a: a.stat().st_size}), reads
            with x.count_reads() as reads, mock.patch.object(os, "scandir", wraps=scan) as walk:
                _check_discovery(poll(), ["a", "b"], {None: 18})
            x.assert_scans(walk, home / "sessions", month.parent, month, a.parent, failed)
            assert reads == {b: b.stat().st_size}, reads
            with x.count_reads() as reads:
                _check_discovery(poll(), ["a", "b"], {None: 18})
            assert reads == {}, reads
            b.unlink()
            _check_discovery(poll(), ["a"], {None: 9})


def test_reported_discovery_edges():
    scan = os.scandir
    for level in range(3):
        with daily_home() as home:
            _, b = _discovery_logs(home)
            original = b.parents[level]
            failed = original.with_name("sibling")
            day = failed / b.parent.relative_to(original)
            day.mkdir(parents=True)
            b.rename(day / b.name)
            moved = home / "moved"

            class UnreadableEntry:
                name = failed.name

                def stat(self, *, follow_symlinks):
                    assert follow_symlinks is False
                    events.append("stat EIO")
                    raise OSError(5, "fixture stat")

            @contextmanager
            def listing(path):
                with scan(path) as entries:
                    yield (UnreadableEntry() if entry.name == failed.name else entry for entry in entries)

            def scandir(path):
                if fault == "stat EIO" and x.Path(path) == failed.parent:
                    return listing(path)
                if x.Path(path) == failed:
                    failed.rename(moved)
                    if fault == "file":
                        failed.touch()
                    try:
                        return scan(path)
                    except (FileNotFoundError, NotADirectoryError):
                        events.append(fault)
                        raise
                return scan(path)

            for fault in ("stat EIO", "missing", "file"):
                events = []
                _check_discovery(studio(x.BASE + 10), ["a", "b"], {None: 18})
                try:
                    with mock.patch.object(os, "scandir", scandir):
                        rows = studio(x.BASE + 10)
                    assert events == [fault], events
                    _check_discovery(rows, ["a"], None, events)
                finally:
                    if moved.exists():
                        if fault == "file":
                            failed.unlink()
                        moved.rename(failed)
                _check_discovery(studio(x.BASE + 10), ["a", "b"], {None: 18})

    with daily_home() as home:
        _discovery_logs(home)
        root = home / "sessions"
        saved = home / "saved"
        for fault in ("deny", "missing", "empty", "file", "linked", "no home", "missing parent"):
            for read in (codex.sessions, codex.read, studio):
                _check_discovery(studio(x.BASE + 10), ["a", "b"], {None: 18})
                root.rename(saved)
                configured = home
                if fault == "deny":
                    saved.rename(root)
                elif fault == "empty":
                    root.mkdir()
                elif fault == "file":
                    root.touch()
                elif fault == "linked":
                    root.symlink_to(saved, target_is_directory=True)
                elif fault == "no home":
                    configured = "~pixel-agent-pals-fixture-unknown-user"
                elif fault == "missing parent":
                    configured = home / "file"
                    configured.touch()

                def scandir(path):
                    assert path == root, path
                    if fault == "deny":
                        raise PermissionError("fixture root")
                    return scan(path)

                try:
                    with mock.patch.dict(os.environ, {"CODEX_HOME": str(configured)}), \
                            mock.patch.object(os, "scandir", side_effect=scandir) as walk, x.count_reads() as reads:
                        rows = read(x.BASE + 10)
                    if fault in ("deny", "empty"):
                        walk.assert_called_once_with(root)
                    else:
                        walk.assert_not_called()
                    assert rows == ([] if read is codex.sessions else {}), rows
                    if read is studio:
                        assert (rows.tokens, rows.limits) == (None, None)
                    assert not codex._cache and reads == {}, (codex._cache, reads)
                finally:
                    if fault == "empty":
                        root.rmdir()
                    elif fault in ("file", "linked"):
                        root.unlink()
                    elif fault == "missing parent":
                        configured.unlink()
                    if saved.exists():
                        saved.rename(root)

    with daily_home() as home:
        a, b = _discovery_logs(home)
        root = home / "sessions"
        target = root / ".logs"
        target.mkdir()
        b = b.rename(target / b.name)
        outside = home.parent / "sessions-lookalike"
        external = x.write_log(outside, "outside", [measurement("outside")], x.BASE)
        (a.parent / external.name).symlink_to(external)
        (a.parent / "rollout-dangling.jsonl").symlink_to(external.with_name("missing"))
        (a.parent.with_name("external")).symlink_to(external.parent, target_is_directory=True)
        for directory in (root, *tuple(a.parents)[1:3]):
            (directory / "ordinary").touch()
        (a.parent / b.name.upper()).write_bytes(b.read_bytes())
        deep = a.parent / "deep"
        deep.mkdir()
        (deep / b.name).write_bytes(b.read_bytes())
        with mock.patch.object(os, "scandir", wraps=scan) as walk, x.count_reads() as reads:
            _check_discovery(studio(x.BASE + 10), ["a"], {None: 9})
        x.assert_scans(walk, root, *tuple(a.parents)[:3], target)
        assert reads == {a: a.stat().st_size}, reads

        alias = home.with_name("alias")
        alias.symlink_to(home, target_is_directory=True)
        day = a.parent.with_name(".day")
        day.symlink_to("../../.logs", target_is_directory=True)
        relative = os.path.relpath(alias)
        lexical_home = x.Path(relative).absolute()
        aliased = lexical_home / day.relative_to(home) / b.name
        with mock.patch.dict(os.environ, {"CODEX_HOME": relative}), x.count_reads() as reads:
            _check_discovery(studio(x.BASE + 10), ["b", "a"], {None: 18})
        assert set(codex._cache) == {lexical_home / a.relative_to(home), aliased}, codex._cache.keys()
        assert reads.get(aliased) == b.stat().st_size, reads


def test_reported_budget():
    for cap in (2048, 8_388_608):
        with daily_home() as home, mock.patch.object(agents, "CAP", cap):
            head = measurement(response="head", counts=(40, 0, 0))
            gap = measurement(response="gap", counts=(50, 0, 0))
            pad = x.ri("reasoning", 1, data="x" * cap)
            path = x.write_log(home, "a", [head, pad, gap, pad, measurement()], x.BASE)
            with x.count_reads() as reads, mock.patch.object(codex, "_scan", wraps=codex._scan) as scans, \
                    mock.patch.object(os, "scandir", wraps=os.scandir) as walk:
                assert studio().tokens == {None: 9}
                assert (reads, scans.call_count) == ({path: cap}, 1)
                x.assert_scans(walk, home / "sessions", *tuple(path.parents)[:3])
            with x.count_reads() as reads, mock.patch.object(os, "scandir", wraps=os.scandir) as walk:
                assert codex.detail("a", studio())["id"] == "a"
                x.assert_scans(walk, home / "sessions", *tuple(path.parents)[:3])
                walk.reset_mock()
                assert studio().tokens == {None: 9}
                x.assert_scans(walk, home / "sessions", *tuple(path.parents)[:3])
                assert reads == {}
            x.write_log(home, "a", [measurement()], x.BASE)
            with mock.patch.object(agents, "CAP", path.stat().st_size), x.count_reads() as reads:
                assert studio().tokens == {None: 9}
                assert reads == {path: agents.CAP}
            assert studio().tokens == {None: 9}
            failing = x.write_log(home, "denied", [measurement("denied")], x.BASE)
            def deny(target, *args, **kwargs):
                if target == failing:
                    raise PermissionError
                return open(target, *args, **kwargs)
            with mock.patch.object(codex, "open", create=True, side_effect=deny):
                rows = studio()
                assert list(rows) == ["a"] and rows.tokens is None
            failing.unlink()
            assert studio().tokens == {None: 9}
            path.unlink()
            assert studio().tokens is None


def test_reported_scan_eligibility():
    # One row qualifies for both readers, while a usage row qualifies only for Today.
    context = b'{"type":"turn_context"}'
    usage = b'{"type":"token_usage_record"}'
    reply = b'{"type":"event_msg","payload":{"type":"item_completed"}}'
    tail = b"\n".join((reply, usage, context))
    with mock.patch.object(codex, "parse", wraps=codex.parse) as decode:
        batch = codex._Measurements(codex._Daily(True), "a")
        records = list(codex._scan(tail, lambda line: bool(codex.WANT.search(line)), batch))
    assert [(row["type"], ordinary, daily) for row, ordinary, daily in records] == [
        ("turn_context", True, True),
        ("token_usage_record", False, True),
        ("event_msg", True, False),
    ]
    assert [call.args[0] for call in decode.call_args_list] == [context, usage, reply]


def test_reported_recovery_metadata():
    with daily_home() as home, mock.patch.object(codex, "CACHE_OBSERVATIONS", 1), \
            mock.patch.object(agents, "CAP", 120_000):
        anchor = x.write_log(home, "anchor", [measurement()], x.BASE + 1)
        contexts = [x.rec("turn_context", i, thread_id="recover", turn_id=str(i), cwd="/x/app")
                    for i in range(300)]
        head_records = [*contexts, x.asked("A recorded request."),
                        x.ri("reasoning", 1, data="h" * 140_000)]
        candidates = [x.rec("token_usage_record", 2, thread_id="recover", response_id=f"bad-{i}",
                            usage={}) for i in range(200)]
        target = x.write_log(home, "recover", [*head_records, measurement(thread="recover"),
                                                  *candidates], x.BASE)
        rows = studio()
        assert rows.tokens is None
        assert isinstance(codex._cache[target][1].measurements, int)

        anchor.unlink()
        original_parse = codex.parse
        context_decodes = 0
        candidate_decodes = 0

        def count_parse(raw):
            nonlocal context_decodes, candidate_decodes
            if b'"turn_context"' in raw:
                context_decodes += 1
            if b'"token_usage_record"' in raw:
                candidate_decodes += 1
            return original_parse(raw)

        with mock.patch.object(codex, "parse", side_effect=count_parse):
            recovered = studio()
        assert context_decodes == 0, ("warm recovery decoded head contexts", context_decodes)
        assert candidate_decodes > 0, "warm recovery skipped budgeted tail candidates"
        assert recovered.tokens == {None: 9}


def dense(sid, n):
    return [measurement(sid, response=str(i), counts=(1, 0, 0)) for i in range(n)]


def test_reported_bounds():
    class BoundedCache(dict):
        def __setitem__(self, path, entry):
            batches = [f.measurements for p, (_, f) in self.items() if p != path and f]
            if entry[1]:
                batches.append(entry[1].measurements)
            assert sum(len(batch) for batch in batches if isinstance(batch, tuple)) <= 16384
            super().__setitem__(path, entry)

    with daily_home() as home, mock.patch.object(codex, "_cache", BoundedCache()), \
            mock.patch.object(codex, "monotonic", return_value=0):
        anchor = x.write_log(home, "anchor", [], x.BASE)
        limits = x.ev("token_count", 1, info={"last_token_usage": {"total_tokens": 2},
                                             "model_context_window": 4},
                      rate_limits={"limit_id": "codex", "primary": {
                          "window_minutes": 10080, "used_percent": 0, "resets_at": x.BASE + 1000,
                      }})
        ordinary = [x.ctx(model="gpt-6.2-luna"), limits,
                    x.ev("task_complete", 1, last_agent_message="Fresh reply.")]
        for meta in (None, x.spawned("anchor", "Seed")):
            for count, validated in ((2048, 2048), (2049, 2049), (4096, 2049)):
                overflow_path = x.write_log(home, "a", [*ordinary, *dense("a", count)],
                                            x.BASE, meta=meta)
                with mock.patch.object(codex, "_measurement", wraps=codex._measurement) as calls:
                    rows = studio()
                    assert rows.tokens == ({None: 2048} if count == 2048 else None)
                    assert calls.call_count == validated
                    if meta is None:
                        detail = codex.detail("a", rows)
                        assert detail["message"] == "Fresh reply." and detail["context"] == .5
                        assert detail["model"] == "Codex Luna 6.2"
                        assert rows.limits["week"]["used"] == 0
                    else:
                        assert isinstance(codex._cache[overflow_path][1], codex.HelperFacts)
                        helper, = rows["anchor"][0]["subagents"]
                        assert helper["model"] == "Codex Luna 6.2"

        anchor.unlink()
        for repeated in (measurement(), measurement("foreign"), measurement(t=10_000)):
            x.write_log(home, "a", [repeated] * 2049, x.BASE)
            assert studio().tokens is None
            assert isinstance(codex._cache[overflow_path][1].measurements, int)

        for remove_retained in (False, True):
            codex._cache.clear()
            paths = [x.write_log(home, str(i), dense(str(i), 2048), x.BASE - i)
                     for i in range(8)]
            overflow_path.unlink(missing_ok=True)
            assert studio().tokens == {None: 16384}
            ninth = x.write_log(home, "ninth", dense("ninth", 1), x.BASE - 9)
            assert studio().tokens is None
            x.write_log(home, "ninth", dense("ninth", 2048), x.BASE - 9)
            assert studio().tokens is None
            assert sum(len(f.measurements) for _, f in codex._cache.values()
                       if f and isinstance(f.measurements, tuple)) == 16384
            with x.count_reads() as warm:
                assert studio().tokens is None
                assert warm == {}
            (paths.pop(0) if remove_retained else ninth).unlink()
            with x.count_reads() as recovery:
                assert studio().tokens == {None: 16384}
                assert recovery == ({ninth: ninth.stat().st_size} if remove_retained else {})
            for path in [*paths, ninth]:
                path.unlink(missing_ok=True)

        newest = x.write_log(home, "a", [measurement()], x.BASE)
        loser = x.write_log(home, "older", dense("a", 4096), x.BASE - 1, meta={"id": "a"})
        with mock.patch.object(codex, "_measurement", wraps=codex._measurement) as calls:
            assert studio().tokens == {None: 9}
            assert calls.call_count == 1
        newest.unlink()
        with x.count_reads() as ordinary:
            assert codex.sessions(x.BASE + 100)
            assert codex.read(x.BASE + 100)
            assert ordinary == {}
        with x.count_reads() as recovery:
            assert studio().tokens is None
            assert recovery == {loser: loser.stat().st_size}
        with x.count_reads() as warm:
            assert studio().tokens is None
            assert warm == {}
        loser.unlink()
        x.write_log(home, "a", [measurement(counts=(2**53 - 1, 0, 0))], x.BASE)
        assert studio().tokens == {None: 2**53 - 1}
        x.write_log(home, "b", [measurement("b", counts=(1, 0, 0))], x.BASE)
        assert studio().tokens is None


def test_reported_deadline():
    with daily_home() as home:
        old = x.write_log(home, "a", [measurement(), x.ev("task_complete", 3, last_agent_message="Fresh reply.")],
                          x.BASE)

        def expire_after_first():
            yield 0
            yield 1
            while True:
                yield 1

        with mock.patch.object(codex, "monotonic", create=True, side_effect=expire_after_first()):
            rows = studio()
            assert rows.tokens is None
            assert codex.detail("a", rows)["message"] == "Fresh reply."
        with mock.patch.object(codex, "monotonic", side_effect=[0, 1]), x.count_reads() as interrupted:
            rows = studio()
            assert rows.tokens is None
            assert codex.detail("a", rows)["message"] == "Fresh reply."
            assert interrupted == {old: old.stat().st_size}
        with mock.patch.object(codex, "monotonic", return_value=0), x.count_reads() as retry:
            assert studio().tokens == {None: 9}
            assert retry == {old: old.stat().st_size}
        with mock.patch.object(codex, "monotonic", side_effect=expire_after_first()), x.count_reads() as warm:
            assert studio().tokens is None
            assert warm == {}
        with x.count_reads() as warm:
            assert studio().tokens == {None: 9}
            assert warm == {}

    # Optional parsers consume candidate budgets even when every measurement is unusable.
    for files, candidates, pad, expected in (
        (1, 8193, "", 8192),
        (5, 8000, "", 32767),
        (3, 6, "x" * (1024**2), 15),
    ):
        with daily_home() as home, mock.patch.object(codex, "monotonic", return_value=0):
            x.write_log(home, "a", [measurement()], x.BASE)
            broken = x.rec("token_usage_record", 2, pad=pad, marker="candidate")
            helper_paths = []
            for i in range(files):
                path = x.write_log(home, f"helper-{i}", [broken] * candidates, x.BASE - 1 - i,
                                   meta=x.spawned("a", "Seed"))
                helper_paths.append(path)
            parse, decoded = codex.parse, 0

            def count(raw):
                nonlocal decoded
                if b'"marker":"candidate"' in raw:
                    decoded += 1
                return parse(raw)

            with mock.patch.object(codex, "parse", count):
                assert studio().tokens is None
            assert all(isinstance(codex._cache[path][1], codex.HelperFacts)
                       for path in helper_paths)
            assert decoded == expected, (files, candidates, decoded)
            with x.count_reads() as recovery:
                assert studio().tokens == (None if files == 1 else {None: 9})
                assert len(recovery) == (0 if files == 1 else 1)
