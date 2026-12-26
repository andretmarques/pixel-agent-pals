"""Checks for tokens counted from the logs. Run with the others: python3 tests/test_agents.py"""
import contextlib, io, json, os, tempfile, time
from decimal import Decimal
from pathlib import Path
from unittest import mock

import agents, codex, places
import test_codex as x
import test_refresh_availability as f
from test_agents import NOON, compact, text, transcript, use_root
from test_follow import _TranscriptRead


def test_usage_resumes_after_read_error():
    at = 1_700_000_000
    day = time.localtime(at)[:3]
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(at))
    first, second = [(compact({"type": "assistant", "timestamp": stamp, "message": {
        "id": key, "model": "claude-opus-5-5", "usage": {"output_tokens": count}, "content": [],
    }}) + "\n").encode() for key, count in (("first", 42), ("second", 9))]
    with tempfile.TemporaryDirectory() as tmp:
        log = Path(tmp) / "usage.jsonl"
        log.write_bytes(first + second)
        mtime = log.stat().st_mtime_ns
        state = agents._Usage()
        reader = _TranscriptRead(log, len(first), "read")
        with mock.patch.object(agents, "PIECE", len(first)), mock.patch.object(agents, "open", reader.open, create=True):
            read = agents._read_usage(log, state, 10_000, day)
            assert reader.seeks == [0, 153] and reader.errors == 1
            assert read == state.offset == len(first) == 153, "usage reports the 153 bytes processed before interruption"
            assert {key: reply[3] for key, reply in state.replies.items()} == {"first": 42}

            reader.fault = None
            reader.seeks.clear()
            assert agents._read_usage(log, state, 10_000, day) == len(second)
            assert reader.seeks[0] == 153 and 0 not in reader.seeks
            assert state.offset == len(first) + len(second) and log.stat().st_mtime_ns == mtime
            assert {key: reply[3] for key, reply in state.replies.items()} == {"first": 42, "second": 9}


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


def _limit_window(minutes, used, **extra):
    return {"window_minutes": minutes, "used_percent": used, "resets_at": x.BASE + 20, **extra}


def _limit_reading(t, primary=None, secondary=None, **extra):
    return x.ev("token_count", t, rate_limits={"limit_id": "codex", "primary": primary, "secondary": secondary, **extra})


def test_codex_usage_latest():
    with tempfile.TemporaryDirectory() as tmp, x.codex_home(tmp) as home:
        now = x.BASE + 10
        x.write_log(home, "older", [_limit_reading(1, _limit_window(300, 30))], now)
        winning = _limit_reading(5, _limit_window(10080, 5), credits={"balance": "MARKER-BILLING"})
        winning["timestamp"] = winning["timestamp"].replace("Z", "+00:00")
        bad = _limit_reading(8, _limit_window(300, 99))
        absent = x.ev("token_count", 8, rate_limits={"primary": _limit_window(300, 99)})
        wrong = x.rec("response_item", 8, **bad["payload"])
        winner = x.write_log(home, "winner", [
            _limit_reading(5, _limit_window(300, 99)), winning, _limit_reading(3, _limit_window(300, 3)),
            *(_limit_reading(8, _limit_window(300, 99), limit_id=key) for key in ("premium", "Codex", [])),
            absent, {**bad, "timestamp": x.iso(8).removesuffix(".000Z")},
            {**bad, "timestamp": "invalid"}, wrong, _limit_reading(12, _limit_window(300, 99)),
        ], now - 1)
        week = {"week": {"used": 5, "resets": x.BASE + 20}}
        assert codex.read(now, studio=True).limits == week
        assert codex.read(now + 2, studio=True).limits == week, "A future report stays ignored until its log changes"
        assert codex.read(x.BASE + 2, studio=True).limits == {"hours": {"used": 30, "resets": x.BASE + 20}}
        assert codex.read(x.BASE + 4, studio=True).limits == {"hours": {"used": 3, "resets": x.BASE + 20}}

        copied = {**winning, "timestamp": x.iso(9)}
        x.write_log(home, "fork", [copied], now - 2)
        x.write_log(home, "older", [_limit_reading(8, _limit_window(300, 80))], now)
        x.write_log(home, "duplicate", [_limit_reading(10, _limit_window(300, 99))],
                    now - 1, meta={"id": "older"})
        x.write_log(home, "helper", [_limit_reading(10, _limit_window(300, 99))],
                    now, meta=x.spawned("older", "Helper"))
        rows = codex.read(now, studio=True)
        assert rows.limits == week
        assert [h["id"] for h in rows["older"][0]["subagents"]] == ["helper"]

        tie = [_limit_reading(9, _limit_window(300, 11))]
        x.write_log(home, "a-tie", tie, now - 2)
        assert codex.read(now, studio=True).limits == {"hours": {"used": 11, "resets": x.BASE + 20}}
        x.write_log(home, "older", [_limit_reading(10)], now)
        assert codex.read(now, studio=True).limits is None
        with winner.open("ab") as stream:
            stream.write(b"\n")
        assert codex.read(now + 2, studio=True).limits == {"hours": {"used": 99, "resets": x.BASE + 20}}


def test_codex_usage_fractional_timestamps():
    with tempfile.TemporaryDirectory() as tmp, x.codex_home(tmp) as home:
        now = x.BASE + 10
        stamp = x.iso(5).removesuffix(".000Z")
        offset_stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(x.BASE + 5 + 5400))
        for n, (timestamps, used) in enumerate((
            ([stamp + ".1234Z", stamp + ".123Z"], 27),
            ([offset_stamp + ".123456789+01:30", stamp + ".123456788Z"], 27),
            ([offset_stamp + ".123400+01:30", stamp + ".1234Z"], 5),
            ([stamp + ".1234Z", stamp + ".Z"], 27),
            ([stamp + ".1234Z", stamp + ".1234"], 27),
        )):
            records = [{**_limit_reading(5, _limit_window(300, percent)), "timestamp": timestamp}
                       for timestamp, percent in zip(timestamps, (27, 5))]
            x.write_log(home, "fractional", records, now - n)
            expected = {"hours": {"used": used, "resets": x.BASE + 20}}
            actual = codex.read(now, studio=True).limits
            assert actual == expected, (timestamps, actual)


def test_codex_usage_read_time():
    start = int(NOON)
    with f.studio() as (_root, home, _run, get), mock.patch.object(x, "BASE", start), \
            mock.patch.object(time, "time", return_value=start) as clock:
        zero = _limit_window(10080, 0)
        expired = _limit_window(300, 80, resets_at=start + 2)
        future = _limit_reading(4, _limit_window(10080, 99))

        def discover():
            clock.return_value = start + 1
            x.write_log(home, "tail", [_limit_reading(2, zero, expired), future], start + 1)
            return []

        def observed(*args):
            data = parts(*args)
            clock.return_value = start + 2
            return data

        parts = codex._parts
        with mock.patch.object(agents, "listing", side_effect=discover), \
                mock.patch.object(codex, "_parts", side_effect=observed) as cold:
            f.board.refresh()
        assert cold.call_count == 1

        clock.return_value = start + 4
        deadline = time.monotonic() + 2
        first = f.keyed(get, "state.json", deadline)
        with mock.patch.object(codex, "_parts", wraps=parts) as warm:
            f.board.refresh()
        second = f.keyed(get, "state.json", deadline)
        warm.assert_not_called()
        assert (first["now"], second["now"]) == (start, start + 4)
        expected = [{"provider": "claude", "limits": None},
                    {"provider": "codex", "limits": {"week": {"used": 0, "resets": start + 20}}}]
        assert [first["usage"], second["usage"]] == [expected, expected], (first["usage"], second["usage"])


def test_codex_usage_shared_live_cache():
    start = x.BASE + 10
    for read in (codex.read, codex.sessions):
        with tempfile.TemporaryDirectory() as tmp, x.codex_home(tmp) as home, \
                mock.patch.object(time, "time", return_value=start) as clock:
            log = x.write_log(home, "desk", [_limit_reading(11, _limit_window(10080, 0))], start)
            parts = codex._parts

            def observed(*args):
                data = parts(*args)
                clock.return_value = start + 1
                return data

            with mock.patch.object(codex, "_parts", side_effect=observed), x.count_reads() as cold:
                assert read()
            assert cold == {log: log.stat().st_size}
            with x.count_reads() as warm:
                limits = codex.read(studio=True).limits
            assert not warm
            assert limits == {"week": {"used": 0, "resets": x.BASE + 20}}, (read.__name__, limits)


def test_codex_usage_rollback(start=9, end=6):
    with tempfile.TemporaryDirectory() as tmp, x.codex_home(tmp) as home, mock.patch.object(codex, "time") as clock:
        logs = [x.write_log(home, str(t), [_limit_reading(t, _limit_window(10080, used))], x.BASE + t)
                for t, used in ((8, 80), (4, 20))]
        logs.append(x.write_log(home, "bee", [], x.BASE, meta=x.spawned("4", "Bee")))
        frame = x.BASE + 5
        expected = {9: {"week": {"used": 80, "resets": x.BASE + 20}},
                    6: {"week": {"used": 20, "resets": x.BASE + 20}}}
        clock.time.return_value = x.BASE + 9
        with mock.patch.object(codex, "_parts", wraps=codex._parts) as parts, x.count_reads() as cold:
            assert codex.read(studio=True, snapshot_time=frame).limits == expected[9]
        assert [call.args[0] for call in parts.call_args_list] == logs
        assert cold == {p: p.stat().st_size for p in logs}
        attach = codex._attach

        def move_clock(*args):
            attach(*args)
            clock.time.return_value = x.BASE + end

        with x.count_reads() as warm, mock.patch.object(codex, "_parts", wraps=codex._parts) as parts:
            for t in (6, 9):
                clock.time.return_value = x.BASE + t
                assert codex.read(studio=True, snapshot_time=frame).limits == expected[t]
            clock.time.return_value = x.BASE + start
            clock.time.reset_mock()
            with mock.patch.object(codex, "_attach", side_effect=move_clock) as attached:
                rows = codex.read(studio=True, snapshot_time=frame)
        parts.assert_not_called()
        attached.assert_called_once()
        assert list(rows) == ["8", "4"]
        assert [h["name"] for h in rows["4"][0]["subagents"]] == ["Bee"]
        assert warm == {}
        assert rows.limits == expected[end], (start, end, rows.limits, expected[end])
        clock.time.assert_called_once_with()


def test_codex_usage_advance():
    test_codex_usage_rollback(6, 9)


def _usage_poll(home, paths=(), *, snapshot_time=None):
    with mock.patch.object(codex, "_parts", wraps=codex._parts) as parts, \
            x.count_reads() as counts, mock.patch("builtins.open", wraps=open) as opened, \
            mock.patch.object(os, "scandir", wraps=os.scandir) as walk:
        rows = codex.read(studio=True, snapshot_time=snapshot_time)
    assert [call.args[0] for call in parts.call_args_list] == list(paths)
    assert [call.args[0] for call in opened.call_args_list] == list(paths)
    assert counts == {path: min(path.stat().st_size, agents.CAP) for path in paths}
    day = home / "sessions/2026/12/13"
    x.assert_scans(walk, day, *tuple(day.parents)[:3])
    return rows


def test_codex_usage_same_root(warm_first=False):
    for polls in (
        [(9, 6, 20), (9, 6, 20), (6, 9, 80), (9, 9, 80)],
        [(9, 10, 80)],
        [(6, 9, 20), (9, 9, 20)],
    ):
        with tempfile.TemporaryDirectory() as tmp, x.codex_home(tmp) as home, mock.patch.object(codex, "time") as clock:
            log = x.write_log(home, "only-root", [
                _limit_reading(t, _limit_window(10080, used, account=f"MARKER-ACCOUNT-{t}"),
                               credits={"balance": f"MARKER-CREDITS-{t}"},
                               extra={"prompt": f"MARKER-PROMPT-{t}"})
                for t, used in ((4, 20), (8, 80))
            ], x.BASE + 8)
            real_read = codex._read

            def poll(intake, cutoff, used, paths=()):
                def move_clock(*args):
                    facts = real_read(*args)
                    assert clock.time.call_args_list == [mock.call()] * len(paths)
                    clock.time.return_value = x.BASE + cutoff
                    return facts

                clock.time.reset_mock()
                clock.time.return_value = x.BASE + intake
                with mock.patch.object(codex, "_read", side_effect=move_clock) as read:
                    rows = _usage_poll(home, paths, snapshot_time=x.BASE + 5)
                read.assert_called_once()
                assert clock.time.call_args_list == [mock.call()] * (len(paths) + 1)
                assert list(rows) == ["only-root"]
                expected = {"week": {"used": used, "resets": x.BASE + 20}}
                assert rows.limits == expected, (intake, cutoff, bool(paths), rows.limits, expected)
                rows.limits["week"]["used"] = 99

            if warm_first:
                poll(9, 9, 80, (log,))
                poll(9, 6, 20)
                return
            for index, (intake, cutoff, used) in enumerate(polls):
                poll(intake, cutoff, used, () if index else (log,))
            if polls[0][0] == 6:
                with log.open("ab") as stream:
                    stream.write(b"\n")
                poll(9, 9, 80, (log,))
            assert codex._cache[log][1].reports == (
                ((x.BASE + 4, Decimal("0")), (("week", 20, x.BASE + 20),)),
                ((x.BASE + 8, Decimal("0")), (("week", 80, x.BASE + 20),)),
            )


def test_codex_usage_retention():
    def week(used):
        return {"week": {"used": used, "resets": x.BASE + 20}}

    def report(t, used):
        return _limit_reading(t, _limit_window(10080, used))

    order = [12, 11, 8, 2, 1, 7, 9, 10, 6, 5, 4, 3]
    for stamps, pad, competing in ((order, False, False), (order[::-1], False, True), (order, True, False)):
        with tempfile.TemporaryDirectory() as tmp, x.codex_home(tmp) as home, mock.patch.object(codex, "time") as clock:
            records = ([report(14, 99), x.ri("reasoning", 1, encrypted_content="x" * agents.CAP)] if pad else [])
            records += [report(t, t) for t in stamps]
            records += [report(8, used) for used in range(77, 89)]
            records += [report(15, 99), {**report(14, 99), "timestamp": "invalid"},
                        x.rec("response_item", 14, **report(14, 99)["payload"])]
            log = x.write_log(home, "wide", records, x.BASE + 12)
            paths = [log]
            if competing:
                paths.append(x.write_log(home, "other", [report(3, 33)], x.BASE + 3))
            if pad:
                assert log.stat().st_size > 8_388_608
            clock.time.return_value = x.BASE + (14 if pad else 13)
            assert _usage_poll(home, paths).limits == week(12)
            for cutoff, used in [(4, 33 if competing else None), (5, 5), (6, 6), (7, 7), (8, 88),
                                 (9, 9), (10, 10), (11, 11), (12, 12), (15, 12)]:
                clock.time.return_value = x.BASE + cutoff
                actual = _usage_poll(home).limits
                expected = None if used is None else week(used)
                assert actual == expected, (cutoff, actual, expected)
            assert codex._cache[log][1].reports == tuple(
                ((x.BASE + t, Decimal("0")), (("week", used, x.BASE + 20),))
                for t, used in ((5, 5), (6, 6), (7, 7), (8, 88), (9, 9), (10, 10), (11, 11), (12, 12))
            )

    for count, first in ((7, 1), (8, 1), (9, 2)):
        with tempfile.TemporaryDirectory() as tmp, x.codex_home(tmp) as home, mock.patch.object(codex, "time") as clock:
            log = x.write_log(home, "count", [report(t, t) for t in range(1, count + 1)], x.BASE + 9)
            clock.time.return_value = x.BASE + 10
            with mock.patch.object(codex, "_windows", wraps=codex._windows) as normalize:
                assert _usage_poll(home, (log,)).limits == week(count)
            clock.time.return_value = x.BASE + 1
            assert _usage_poll(home).limits == (week(1) if first == 1 else None)
            clock.time.return_value = x.BASE + first
            assert _usage_poll(home).limits == week(first)
            assert normalize.call_count == min(count, 8)
            assert codex._cache[log][1].reports == tuple(
                ((x.BASE + t, Decimal("0")), (("week", t, x.BASE + 20),)) for t in range(first, count + 1)
            )

    with tempfile.TemporaryDirectory() as tmp, x.codex_home(tmp) as home, mock.patch.object(codex, "time") as clock:
        stamp = x.iso(5).removesuffix(".000Z")
        offset_stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(x.BASE + 5 + 5400))
        records = [{**report(5, used), "timestamp": timestamp} for used, timestamp in (
            (51, offset_stamp + ".1234567890+01:30"),
            (59, stamp + ".123456789Z"),
            (50, stamp + ".123456788Z"),
        )]
        log = x.write_log(home, "fractional", records + [report(t, t) for t in range(6, 13)], x.BASE + 12)
        clock.time.return_value = x.BASE + 13
        assert _usage_poll(home, (log,)).limits == week(12)
        clock.time.return_value = x.BASE + 5.123
        assert _usage_poll(home).limits is None
        clock.time.return_value = x.BASE + 5.124
        assert _usage_poll(home).limits == week(59)
        assert codex._cache[log][1].reports == (
            ((x.BASE + 5, Decimal("0.123456789")), (("week", 59, x.BASE + 20),)),
            *(((x.BASE + t, Decimal("0")), (("week", t, x.BASE + 20),)) for t in range(6, 13)),
        )


def test_codex_usage_empty_guard(only=None):
    resets, expiry = x.BASE + 20, x.BASE + 7
    fallback = {"week": {"used": 20, "resets": resets}}
    zero = {"hours": {"used": 0, "resets": resets}}
    expired = _limit_window(300, 9, resets_at=expiry)
    tied_empty = {**_limit_reading(6), "timestamp": x.iso(6).replace(".000Z", ".0000+00:00")}
    for label, middle, expected, windows in (
        ("missing", [x.ev("token_count", 6)], fallback, None),
        ("wrong id", [_limit_reading(6, limit_id="other")], fallback, None),
        ("bad stamp", [{**_limit_reading(6), "timestamp": "invalid"}], fallback, None),
        ("empty", [_limit_reading(6)], None, ()),
        ("invalid-slots", [_limit_reading(6, _limit_window(301, 7), _limit_window(300, "7"))], None, ()),
        ("expired", [_limit_reading(6, expired)], None, (("hours", 9, expiry),)),
        ("zero", [_limit_reading(6, _limit_window(300, 0), expired)], zero, (("hours", 0, resets),)),
        ("empty-tie", [_limit_reading(6, _limit_window(300, 9)), tied_empty], None, ()),
    ):
        if only is not None and label != only:
            continue
        for competing in (False, True):
            with tempfile.TemporaryDirectory() as tmp, x.codex_home(tmp) as home, mock.patch.object(codex, "time") as clock:
                log = x.write_log(home, "guard", [
                    _limit_reading(4, _limit_window(10080, 20)), *middle,
                    _limit_reading(8, _limit_window(10080, 80)),
                ], x.BASE + 8)
                paths = [log]
                if competing:
                    paths.append(x.write_log(home, "other", [_limit_reading(3, _limit_window(10080, 33))], x.BASE + 3))
                clock.time.return_value = x.BASE + 9
                assert _usage_poll(home, paths).limits == {"week": {"used": 80, "resets": resets}}
                for cutoff, limits in ((7, expected), (9, {"week": {"used": 80, "resets": resets}}), (4, fallback)):
                    clock.time.return_value = x.BASE + cutoff
                    actual = _usage_poll(home).limits
                    assert actual == limits, (label, competing, cutoff, actual, limits)
                retained_middle = () if windows is None else (((x.BASE + 6, Decimal("0")), windows),)
                assert codex._cache[log][1].reports == (
                    ((x.BASE + 4, Decimal("0")), (("week", 20, resets),)),
                    *retained_middle,
                    ((x.BASE + 8, Decimal("0")), (("week", 80, resets),)),
                )


def test_codex_usage_windows():
    with tempfile.TemporaryDirectory() as tmp, x.codex_home(tmp) as home:
        now = x.BASE + 6
        zero = _limit_window(10080, 0, resets_at=now + 1)
        week = {"week": {"used": 0, "resets": now + 1}}
        hours = _limit_window(300, 12.6)
        rounded = {"hours": {"used": 13, "resets": x.BASE + 20}}
        sid = "2eb48dd6-b5cc-4afb-b036-309c60273fee"
        context = x.ev("token_count", 4, info={"last_token_usage": {"total_tokens": 25}, "model_context_window": 100})
        x.write_log(home, sid, x.running(context, _limit_reading(6, None, zero)), now)
        rows = codex.read(now, studio=True)
        assert rows.limits == week
        assert rows[sid][0]["context"] == 0.25 and rows[sid][0]["link"] is None
        full = codex.read(now)
        assert type(full) is dict and len(full[sid]) == len(rows[sid]) == 5
        assert codex.detail(sid, rows)["link"] == "codex://threads/" + sid
        assert "limits" not in codex.detail(sid, rows)
        assert len(codex.sessions(now)[0]) == 2

        log = x.write_log(home, sid, x.running(context, _limit_reading(6, zero, hours)), now)
        version = log.stat().st_mtime_ns
        first = codex.read(now, studio=True)
        assert first.limits == {**week, **rounded}
        first.limits["hours"]["used"] = 99
        with x.count_reads() as warm:
            assert codex.read(now + 1, studio=True).limits == rounded
            assert codex.read(x.BASE + 20, studio=True).limits is None
        assert warm == {} and log.stat().st_mtime_ns == version

        malformed = [None, [], *(_limit_window(minutes, 1) for minutes in (301, 300.0, True))]
        odd = (None, True, "12", float("nan"), float("inf"), 10 ** 399)
        malformed += [_limit_window(300, value) for value in odd]
        malformed += [_limit_window(300, 1, resets_at=value)
                      for value in (*odd, now, now - 1, now + .5, 253402300800)]
        for n, window in enumerate(malformed):
            x.write_log(home, sid, [_limit_reading(6, window, zero)], now - 100 + n)
            assert codex.read(now, studio=True).limits == week, window
        for n, (used, expected) in enumerate(((-10, 0), (111, 100))):
            x.write_log(home, sid, [_limit_reading(6, _limit_window(300, used), hours)], now - n)
            assert codex.read(now, studio=True).limits == {"hours": {"used": expected, "resets": x.BASE + 20}}

        x.write_log(home, sid, [_limit_reading(5, hours),
                                _limit_reading(6, _limit_window(300, 2, resets_at=now + 1), hours)], now)
        assert codex.read(now, studio=True).limits == {"hours": {"used": 2, "resets": now + 1}}
        assert codex.read(now + 1, studio=True).limits is None, "An expired primary cannot revive either older slot"

    hours = _limit_window(300, 12, resets_at=x.BASE + 9)
    active = {"hours": {"used": 12, "resets": x.BASE + 9}}
    week = {"week": {"used": 0, "resets": x.BASE + 20}}
    for slots, arrival, expiry in [((), None, None), ((hours,), active, None),
                                   ((hours, _limit_window(10080, 0)), {**active, **week}, week)]:
        with tempfile.TemporaryDirectory() as tmp, x.codex_home(tmp) as home, mock.patch.object(codex, "time") as clock:
            x.write_log(home, "4", [_limit_reading(4, _limit_window(10080, 20))], x.BASE + 4)
            x.write_log(home, "8", [_limit_reading(8, *slots)], x.BASE + 8)
            clock.time.return_value = x.BASE + 8
            frame = x.BASE + 5
            assert codex.read(studio=True, snapshot_time=frame).limits == arrival
            with x.count_reads() as warm:
                clock.time.reset_mock()
                clock.time.side_effect = [x.BASE + 9, x.BASE + 20]
                assert codex.read(studio=True, snapshot_time=frame).limits == expiry
                clock.time.assert_called_once_with()
                clock.time.side_effect = None
                clock.time.return_value = x.BASE + 3
                assert codex.read(studio=True, snapshot_time=frame).limits is None
                clock.time.return_value = x.BASE + 8
                assert codex.read(studio=True, snapshot_time=frame).limits == arrival
            assert warm == {}


def test_codex_usage_budget():
    now = x.BASE + 6
    hours = {"hours": {"used": 11, "resets": x.BASE + 20}}
    for cap in (agents.CAP, 2048):
        with tempfile.TemporaryDirectory() as tmp, x.codex_home(tmp) as home, mock.patch.object(agents, "CAP", cap):
            head = _limit_reading(6, _limit_window(300, 99))
            tail = _limit_reading(5, _limit_window(300, 11))
            pad = x.ri("reasoning", 1, encrypted_content="x" * cap)
            wide = x.write_log(home, "wide", x.running(head, pad), now)
            outside = x.write_log(Path(tmp) / "outside", "outside", [head], now)
            (wide.parent / outside.name).symlink_to(outside)
            with x.count_reads() as cold, mock.patch("builtins.open", wraps=open) as opened, \
                    mock.patch.object(os, "scandir", wraps=os.scandir) as walk:
                rows = codex.read(now, studio=True)
                assert set(rows) == {"wide"} and rows.limits is None, "Reports outside the scanned tail are absent"
            assert cold == {wide: cap}
            assert [call.args[0] for call in opened.call_args_list] == [wide]
            x.assert_scans(walk, home / "sessions", *tuple(wide.parents)[:3])

            x.write_log(home, "wide", x.running(head, pad, tail), now)
            with x.count_reads() as changed:
                assert codex.read(now, studio=True).limits == hours
            assert changed == {wide: cap}
            with x.count_reads() as warm, mock.patch.object(os, "scandir", wraps=os.scandir) as walk:
                rows = codex.read(now, studio=True)
                assert rows.limits == hours
                assert codex.detail("wide", rows)["id"] == "wide"
            assert warm == {}
            x.assert_scans(walk, home / "sessions", *tuple(wide.parents)[:3])

            x.write_log(home, "wide", x.running(tail), now)
            with mock.patch.object(codex, "open", side_effect=PermissionError("rollout unavailable"), create=True):
                rows = codex.read(now, studio=True)
                assert rows == {} and rows.limits is None
            assert codex.read(now, studio=True).limits == hours
            wide.unlink()
            with x.count_reads() as removed:
                rows = codex.read(now, studio=True)
                assert rows == {} and rows.limits is None
            assert removed == {}

            x.write_log(home, "wide", x.running(tail), now - agents.KEEP_SECONDS)
            assert codex.read(now, studio=True).limits == hours
            with x.count_reads() as aged:
                rows = codex.read(now + 1, studio=True)
                assert rows == {} and rows.limits is None
            assert aged == {}

            with mock.patch.dict(os.environ, {"CODEX_HOME": str(home / "missing")}), x.count_reads() as missing:
                rows = codex.read(now, studio=True)
                assert rows == {} and rows.limits is None
            assert missing == {}


def test_first_usage_publication():
    with f.studio() as (root, home, run, get):
        cwd = f.test_agents.make_repo(root, "garden")
        x.write_log(home, "desk", [
            x.rec("turn_context", 1, cwd=str(cwd), model="gpt-6"),
            _limit_reading(2, _limit_window(10080, 0)),
            x.ev("task_complete", 3, last_agent_message="First reply"),
        ], x.BASE + 3)
        gate = f.Gate()
        path = "agent/desk.json"
        with f.gates(directory=gate), f.refreshing(gate) as deadline:
            state = f.first_state(get, deadline)
            assert state["claudePending"] is True
            assert state["usage"] == [{"provider": "codex", "limits": {"week": {"used": 0, "resets": x.BASE + 20}}}]
            assert f.keyed(get, path, deadline)["message"] == "First reply"
            for endpoint in ("state.json", path):
                assert get(endpoint, deadline, "wrong-key") == (404, b"Not found")
            assert time.monotonic() <= deadline and not gate.release.is_set()
            run.assert_not_called()
        f.board.refresh()
        recovered = f.keyed(get, "state.json", time.monotonic() + 2)
        assert "claudePending" not in recovered
        assert recovered["usage"] == [{"provider": "claude", "limits": None}, *state["usage"]]


def test_studio_usage_requires_limits():
    with mock.patch.object(agents, "listing", return_value=None), mock.patch.object(codex, "read", return_value={}):
        try:
            agents.build_snapshot()
        except AttributeError as error:
            assert "'limits'" in str(error), error
        else:
            raise AssertionError("A studio read must supply limits explicitly")


def test_usage_publication():
    with f.studio() as (root, home, run, get), contextlib.redirect_stderr(io.StringIO()) as err, \
            mock.patch.object(time, "time", return_value=NOON) as clock, mock.patch.object(x, "BASE", int(NOON) - 10):
        cwd = f.test_agents.make_repo(root, "garden")
        sid = "shared-desk"
        reply = text("Claude reply")
        reply.update(type="assistant", sessionId=sid, cwd=str(cwd), timestamp=x.iso(1))
        reply["message"].update(id="reply", usage={"input_tokens": 40, "output_tokens": 2})
        claude_log = f.claude_log(root, run, cwd, [reply], sid=sid)
        os.utime(claude_log, (NOON, NOON))
        agents.PLAN.write_text(json.dumps({"five_hour": {"used_percentage": 5, "resets_at": x.BASE + 20}}))
        hours = {"hours": {"used": 5, "resets": x.BASE + 20, "seen": None}}
        claude = {"provider": "claude", "limits": hours}
        week = {"week": {"used": 0, "resets": x.BASE + 20}}
        codex_provider = {"provider": "codex", "limits": week}
        private_count = 981765432
        samples = []

        def read(path="state.json"):
            value = f.keyed(get, path, time.monotonic() + 2)
            samples.append(value)
            return value

        f.board.refresh()
        assert read()["usage"] == [claude]

        reading = _limit_reading(2, _limit_window(10080, 0, account="MARKER-ACCOUNT"),
                                 credits={"balance": "MARKER-CREDITS"}, path="MARKER-PATH")
        reading["payload"]["info"] = {"total_token_usage": {"total_tokens": private_count}}
        rollout = x.write_log(home, sid, [
            x.rec("turn_context", 1, cwd=str(cwd), model="gpt-6"),
            x.ri("reasoning", 1, encrypted_content="MARKER-PROMPT"),
            reading, x.ev("task_complete", 3, last_agent_message="Codex reply"),
        ], x.BASE + 3)
        path = f"agent/{sid}.json"
        with mock.patch.object(agents, "claude", return_value=None), \
                mock.patch.object(agents, "plan", wraps=agents.plan) as plan:
            clock.return_value += 1
            f.board.refresh()
            state = read()
            assert state["usage"] == [codex_provider]
            assert state["plan"] is None and state["tokens"] == {"total": 0, "projects": []}
            assert f.rooms(state) == {sid: "garden"}
            assert read(path)["message"] == "Codex reply"
            plan.assert_not_called()

        control = "control"
        control_path = f"agent/{control}.json"
        f.log(home, control, cwd, "Prior reply")
        clock.return_value += 1
        f.board.refresh()
        state = read()
        desks = [a for room in state["rooms"] for a in room["agents"] if a["id"] == sid]
        assert [a["action"] for a in desks] == ["claude"]
        assert state["usage"] == [claude, codex_provider]
        assert state["tokens"]["total"] == 42 and state["plan"] == hours
        assert read(path)["message"] == "Claude reply"

        with mock.patch.object(agents, "listing", side_effect=agents.Pending):
            clock.return_value += 1
            f.board.refresh()
            pending = read()
            assert pending["claudePending"] is True and pending["usage"] == [codex_provider]
            assert f.rooms(pending) == {sid: "garden", control: "garden"}
        with mock.patch.object(agents, "tokens", side_effect=OSError("fixture token read")):
            clock.return_value += 1
            f.board.refresh()
            recovered = read()
            assert "claudePending" not in recovered and "error" not in recovered
            assert recovered["usage"] == [claude, codex_provider]
            assert recovered["tokens"] is None and recovered["plan"] == hours

        prior_panel = read(control_path)
        control_log = x.write_log(home, control, [
            x.rec("turn_context", 1, cwd=str(cwd), model="gpt-6"),
            _limit_reading(5, _limit_window(10080, 9)),
            x.ev("task_complete", 6, last_agent_message="New reply"),
        ], x.BASE + 6)
        clock.return_value += 1
        with mock.patch.object(agents, "recap", side_effect=ValueError("fixture recap")):
            f.board.refresh()
        assert read() == {**recovered, "error": f.board.UNREADABLE}
        assert read(control_path) == prior_panel

        f.board.refresh()
        assert read()["usage"] == [claude, {"provider": "codex", "limits": {"week": {"used": 9, "resets": x.BASE + 20}}}]
        assert read(control_path)["message"] == "New reply"
        with control_log.open("a") as stream:
            stream.write(json.dumps(_limit_reading(
                7, extra={"prompt": "MARKER-EMPTY", "account": "MARKER-NESTED"})) + "\n")
        f.board.refresh()
        cleared = read()
        assert cleared["usage"] == [claude]
        assert cleared["plan"] == hours and cleared["tokens"]["total"] == 42
        assert control in f.rooms(cleared)
        assert read(control_path)["message"] == "New reply"
        rollout.unlink()
        control_log.unlink()
        f.board.refresh()
        assert read()["usage"] == [claude]
        agents.PLAN.unlink()
        f.board.refresh()
        assert read()["usage"] == [{"provider": "claude", "limits": None}]
        with mock.patch.object(agents, "claude", return_value=None):
            f.board.refresh()
            assert read()["usage"] == []

        deadline = time.monotonic() + 2
        for endpoint in ("state.json", path, control_path):
            for key in ("wrong-key", ""):
                assert get(endpoint, deadline, key) == (404, b"Not found")
        history = places.HISTORY.read_text()
        assert history
        responses_and_errors = json.dumps(samples) + err.getvalue()
        assert str(cwd) not in responses_and_errors
        exposed = responses_and_errors + history
        for secret in ("MARKER-", str(private_count), '"rate_limits"', '"limit_id"'):
            assert secret not in exposed, secret
        assert '"limits"' not in history and '"usage"' not in history
        for panel in (value for value in samples if "id" in value):
            assert {"usage", "limits", "plan", "tokens"}.isdisjoint(panel)


def test_usage_collision_during_outage():
    with mock.patch.object(time, "time", return_value=NOON) as clock, f.studio() as (root, home, run, get):
        cwd = f.test_agents.make_repo(root, "garden")
        sid = "shared-desk"
        f.claude_log(root, run, cwd, [text("Saved reply")], sid=sid)
        agents.PLAN.write_text(json.dumps({"five_hour": {"used_percentage": 5, "resets_at": x.BASE + 20}}))
        rollout = x.write_log(home, sid, [_limit_reading(1, _limit_window(300, 30, resets_at=x.BASE + 11))])

        def read(path="state.json"):
            return f.keyed(get, path, time.monotonic() + 2)

        f.board.refresh()
        prior = read()
        assert prior["usage"] == [
            {"provider": "claude", "limits": {"hours": {"used": 5, "resets": x.BASE + 20, "seen": None}}},
            {"provider": "codex", "limits": {"hours": {"used": 30, "resets": x.BASE + 11}}},
        ]
        with mock.patch.object(agents, "listing", side_effect=agents.Pending):
            rollout.unlink()
            clock.return_value = x.BASE + 11
            with contextlib.redirect_stderr(io.StringIO()):
                f.board.refresh()
            assert read() == {**prior, "error": f.board.UNREADABLE}
            x.write_log(home, sid, [_limit_reading(11, _limit_window(10080, 0), account="MARKER-ACCOUNT")])
            zero = {"provider": "codex", "limits": {"week": {"used": 0, "resets": x.BASE + 20}}}
            for offset, usage in ((12, [zero]), (20, [])):
                clock.return_value = x.BASE + offset
                f.board.refresh()
                state = read()
                assert state["usage"] == usage, state["usage"]
                assert state["now"] == clock.return_value and state["plan"] is None
                assert state["claudePending"] and state["error"] == f.board.SLOW_PROJECTS
                desks = [a for room in state["rooms"] for a in room["agents"]]
                assert [(a["id"], a["action"]) for a in desks] == [(sid, "claude")] and not state["home"]
                panel = read(f"agent/{sid}.json")
                assert panel["message"] == "Saved reply" and panel["action"] == "claude"
                assert "MARKER-" not in json.dumps([state, panel])
                observed = f.board.shared["previous"]
                assert observed["status"] == "pending" and not observed["observed"] and not observed["rooms"]
