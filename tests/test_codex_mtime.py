"""Checks for Codex log ordering and cache identity at nanosecond precision."""
import os
import tempfile
from contextlib import contextmanager, suppress
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import codex
import codex_discovery
import test_codex as x
from test_codex import asked, codex_home, write_log

NOW = 1_790_000_060
SECONDS = 1_790_000_000.25
NS = 1_790_000_000_250_000_000


def projected_stat(ns_by_path):
    real_stat = Path.stat

    def stat(path, *args, **kwargs):
        found = real_stat(path, *args, **kwargs)
        if path not in ns_by_path:
            return found
        return SimpleNamespace(st_mode=found.st_mode, st_size=found.st_size,
                               st_mtime=SECONDS, st_mtime_ns=ns_by_path[path])

    return mock.patch.object(Path, "stat", stat)


def check_duplicate(delta, title):
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home, mock.patch.dict(codex._cache, clear=True):
        a = write_log(home, "a", [asked("North desk.")], SECONDS, {"id": "same"})
        z = write_log(home, "z", [asked("South desk.")], SECONDS, {"id": "same"})
        assert a.parent == z.parent and a.name < z.name
        with projected_stat({a: NS, z: NS + delta}):
            assert a.stat().st_mtime == z.stat().st_mtime == SECONDS
            assert a.stat().st_mtime_ns == NS
            assert z.stat().st_mtime_ns == a.stat().st_mtime_ns + delta
            winners = []
            for order in ((a, z), (z, a)):
                with mock.patch.object(codex, "_rollouts", return_value=(list(order), True)) as walk:
                    (winner, _), = codex.sessions(NOW)
                    walk.assert_called_once()
                    winners.append((winner["id"], winner["name"]))
                    for studio in (True, False):
                        walk.reset_mock()
                        rows = codex.read(NOW, studio=studio)
                        walk.assert_called_once()
                        assert list(rows) == ["same"]
                        winner = rows["same"][0]
                        winners.append((winner["id"], winner["name"]))
            assert winners == [("same", title)] * 6, winners


def test_codex_ns_order():
    check_duplicate(1, "South desk.")


def test_codex_ns_tie():
    check_duplicate(0, "North desk.")


def test_codex_ns_edit():
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home, mock.patch.dict(codex._cache, clear=True):
        path = write_log(home, "edit", [asked("North desk.")], SECONDS, None)
        size = path.stat().st_size
        ns_by_path = {path: NS}
        with projected_stat(ns_by_path), mock.patch.object(codex, "open", create=True, wraps=open) as spy:
            for title, stamp, expected_opens in (("North desk.", NS, 1),
                                                 ("South desk.", NS + 1, 2),
                                                 ("North desk.", NS, 3)):
                if expected_opens > 1:
                    assert write_log(home, "edit", [asked(title)], SECONDS, None) == path
                    ns_by_path[path] = stamp
                st = path.stat()
                assert (st.st_size, st.st_mtime, st.st_mtime_ns) == (size, SECONDS, stamp)
                observed = []
                for studio in (True, True, False):
                    row = codex.read(NOW, studio=studio)["edit"][0]
                    if studio:
                        assert type(row["since"]) is float and row["since"] == SECONDS == path.stat().st_mtime
                    opens = sum(call.args[0] == path for call in spy.call_args_list)
                    observed.append((row["name"], opens))
                assert observed == [(title, expected_opens)] * 3, observed


def test_codex_ns_repair():
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home, mock.patch.dict(codex._cache, clear=True):
        z = write_log(home, "z", [asked("North desk.")], SECONDS, {"id": "same"})
        a = write_log(home, "a", [asked("South desk.")], SECONDS, {"id": "same"})
        valid = a.read_bytes()
        assert valid[:1] == b"{"
        a.write_bytes(b"!" + valid[1:])
        ns_by_path = {z: NS, a: NS + 1}
        with projected_stat(ns_by_path), mock.patch.object(codex, "open", create=True, wraps=open) as spy:
            st = a.stat()
            assert (z.stat().st_mtime, z.stat().st_mtime_ns) == (SECONDS, NS)
            assert (st.st_size, st.st_mtime, st.st_mtime_ns) == (len(valid), SECONDS, NS + 1)
            for _ in range(2):
                rows = codex.read(NOW, studio=True)
                assert list(rows) == ["same"]
                assert rows["same"][0]["name"] == "North desk."
                assert codex._cache[a][1] is None
                assert sum(call.args[0] == a for call in spy.call_args_list) == 1

            a.write_bytes(valid)
            ns_by_path[a] = NS + 2
            st = a.stat()
            assert (st.st_size, st.st_mtime, st.st_mtime_ns) == (len(valid), SECONDS, NS + 2)
            rows = codex.read(NOW, studio=True)
            assert list(rows) == ["same"]
            title = rows["same"][0]["name"]
            opens = sum(call.args[0] == a for call in spy.call_args_list)
            assert (title, opens) == ("South desk.", 2), (title, opens)


WARM_NOON = int(datetime(2026, 12, 13, 12).timestamp())


def dated_log(home, day, sid, stamp, records=None):
    source = write_log(home, sid, x.running() if records is None else records, stamp)
    folder = home / "sessions" / day
    folder.mkdir(parents=True, exist_ok=True)
    target = source.rename(folder / source.name)
    if folder != source.parent:
        with suppress(OSError):
            source.parent.rmdir()
            source.parent.parent.rmdir()
            source.parent.parent.parent.rmdir()
    return target


def touch(path, stamp):
    os.utime(path, (stamp, stamp))


@contextmanager
def fresh_walk():
    with mock.patch.object(codex_discovery, "_state", None), mock.patch.object(codex, "_cache", {}), \
            mock.patch.object(codex_discovery, "monotonic", return_value=0) as tick:
        yield tick


@contextmanager
def count_walk():
    scan, stat = os.scandir, Path.stat
    scans, stats = [], []

    def scandir(path):
        scans.append(Path(path))
        return scan(path)

    def transcript_stat(path, *args, **kwargs):
        if path.name.startswith("rollout-"):
            stats.append(path)
        return stat(path, *args, **kwargs)

    with mock.patch.object(os, "scandir", scandir), mock.patch.object(Path, "stat", transcript_stat):
        yield scans, stats


def test_codex_warm_walk():
    from test_codex_daily import measurement
    from test_tokens import _limit_reading, _limit_window

    now = WARM_NOON
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home, fresh_walk() as tick:
        with mock.patch.object(x, "BASE", now - 10):
            today = dated_log(home, "2026/12/13", "today", now - 5,
                              x.running(measurement("today"), _limit_reading(4, _limit_window(300, 11))))
        old = dated_log(home, "2023/11/01", "old", now - 10)
        for i in range(400):
            day = date(2024, 1, 1) + timedelta(days=i)
            dormant = dated_log(home, f"{day:%Y/%m/%d}", str(i), now - 86520)

        calls = {"sessions": lambda: codex.sessions(now), "studio": lambda: codex.read(now, studio=True),
                 "full": lambda: codex.read(now)}

        def poll(elapsed, mode, cost, ids, opened):
            tick.reset_mock()
            tick.return_value = elapsed
            with count_walk() as (scans, stats), x.count_reads() as reads:
                rows = calls[mode]()
            found = [agent["id"] for agent, _ in rows] if mode == "sessions" else list(rows)
            assert found == ids, (elapsed, found)
            observed = len(scans), len(stats), len(set(scans)), len(set(stats))
            assert observed == (*cost, *cost), (elapsed, observed)
            assert set(reads) == opened, (elapsed, reads)
            tick.assert_called_once_with()
            with fresh_walk():
                cold = calls[mode]()
            assert rows == cold
            if mode != "sessions":
                assert all(len(row) == 5 for row in rows.values())
            if mode == "studio":
                assert rows.tokens == cold.tokens == {None: 9}
                assert rows.limits == cold.limits == {"hours": {"used": 11, "resets": now + 10}}
                assert codex.detail("today", rows) == codex.detail("today", cold)

        active = ["today", "old"]
        poll(0, "sessions", (423, 402), active, {today, old})
        for elapsed, mode in ((1, "sessions"), (10, "studio"), (20, "full")):
            poll(elapsed, mode, (7, 2), active, set())
        assert dormant not in codex._cache
        day_stamp = dormant.parent.stat().st_mtime_ns
        touch(dormant, now - 2)
        assert dormant.parent.stat().st_mtime_ns == day_stamp
        # The isolated cold comparison would see the resumed log before the warm walk.
        tick.reset_mock()
        tick.return_value = 29.999
        with count_walk() as (scans, stats), x.count_reads() as reads:
            rows = calls["studio"]()
        assert list(rows) == active, list(rows)
        assert (len(scans), len(set(scans)), len(stats), len(set(stats)), reads) == (7, 7, 2, 2, {})
        tick.assert_called_once_with()
        resumed = ["399", *active]
        poll(30, "studio", (423, 402), resumed, {dormant})
        poll(31, "sessions", (10, 3), resumed, set())
        touch(dormant, now - 86520)
        poll(32, "sessions", (10, 3), active, set())
        assert dormant not in codex._cache
        with dormant.open("a") as log:
            log.write(dormant.read_text().splitlines()[-1] + "\n")
        touch(dormant, now - 1)
        tick.return_value = 59
        assert list(calls["studio"]()) == active
        poll(60, "studio", (423, 402), resumed, {dormant})


def test_codex_warm_days():
    now = WARM_NOON
    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home, fresh_walk() as tick:
        dated_log(home, "2023/01/01", "expired", now - 86401)
        assert codex.read(now) == {}
        with count_walk() as (scans, stats):
            assert codex.read(now) == {}
        assert (len(scans), len(stats)) == (1, 0), (scans, stats)
        yesterday = dated_log(home, "2026/12/12", "yesterday", now - 86401)
        anchor = dated_log(home, "2026/12/11", "anchor", now - 20)
        tick.return_value = 30
        assert list(codex.read(now)) == ["anchor"]
        anchor.unlink()
        touch(yesterday, now - 11)
        today = dated_log(home, "2026/12/13", "today", now - 10)
        tick.return_value = 31
        found = list(codex.read(now))
        assert found == ["today", "yesterday"], found
        sibling = dated_log(home, "2024/11/01", "stale-sibling", now - 86402)
        boundary = dated_log(home, "2024/11/01", "boundary", now - 86400, [asked("North desk.")])
        tick.return_value = 60
        assert list(codex.read(now)) == ["today", "yesterday", "boundary"]
        with count_walk() as (_, stats):
            assert codex.read(now)["boundary"][0]["name"] == "North desk."
        assert len(stats) == 3 and boundary in stats and sibling not in stats
        assert dated_log(home, "2024/11/01", "boundary", now - 86400, [asked("South desk.")]) == boundary
        touch(boundary, now - 86399)
        assert codex.read(now)["boundary"][0]["name"] == "South desk."
        assert "boundary" not in codex.read(now + 2)
        assert boundary not in codex._cache
        today.unlink()
        assert list(codex.read(now)) == ["yesterday"]

    with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home, fresh_walk() as tick:
        before = datetime(2026, 12, 31, 23, 59).timestamp()
        after = datetime(2027, 1, 1, 0, 1).timestamp()
        dated_log(home, "2027/01/01", "january", before - 100000)
        dormant = dated_log(home, "2024/05/01", "dormant", before - 86401)
        assert codex.read(before) == {}
        tick.return_value = 1
        dated_log(home, "2027/01/01", "new", after)
        assert list(codex.read(before, snapshot_time=after)) == ["new"]
        touch(dormant, after + 1)
        tick.return_value = 29.999
        assert list(codex.read(before - 3600)) == ["new"]
        tick.return_value = 30
        assert list(codex.read(before - 3600)) == ["dormant", "new"]
        with mock.patch.object(codex_discovery, "datetime") as calendar, count_walk() as (scans, stats):
            calendar.fromtimestamp.side_effect = OverflowError("fixture")
            assert list(codex.read(before - 3600)) == ["dormant", "new"]
        assert (len(scans), len(stats)) == (7, 3)


def test_codex_warm_root():
    now = WARM_NOON
    with tempfile.TemporaryDirectory() as tmp, codex_home(Path(tmp).resolve()) as north, fresh_walk():
        south, alias = north.with_name("south"), north.with_name("alias")
        keys = []
        for home, title, sid in ((north, "North desk.", "north-old"), (south, "South desk.", "south-old")):
            version = dated_log(home, "2026/12/13", "same", now - 1, [asked(title)]).stat()
            keys.append((version.st_size, version.st_mtime_ns))
            dated_log(home, "2023/11/01", sid, now - 2)
        assert keys[0] == keys[1]

        def check(home, title, sid):
            folder = home / "sessions"
            paths = {folder / day / f"rollout-2026-12-13T10-00-00-{name}.jsonl"
                     for day, name in (("2026/12/13", "same"), ("2023/11/01", sid))}
            with x.count_reads() as reads:
                rows = codex.read(now, home=home)
            assert list(rows) == ["same", sid]
            assert rows["same"][0]["name"] == title, rows["same"][0]["name"]
            assert set(reads) == paths, reads
            assert set(codex._cache) == paths

        check(north, "North desk.", "north-old")
        check(south, "South desk.", "south-old")
        check(north, "North desk.", "north-old")
        cwd = Path.cwd()
        try:
            os.chdir(north.parent)
            with mock.patch.dict(os.environ, {"CODEX_HOME": north.name}), x.count_reads() as reads:
                assert list(codex.read(now)) == ["same", "north-old"]
        finally:
            os.chdir(cwd)
        assert reads == {}
        check(north / ".." / north.name, "North desk.", "north-old")
        alias.symlink_to(north, target_is_directory=True)
        check(alias, "North desk.", "north-old")
        alias.unlink()
        alias.symlink_to(south, target_is_directory=True)
        check(alias, "South desk.", "south-old")
        (south / "sessions").rename(south / "moved")
        dated_log(south, "2026/12/13", "same", now - 1, [asked("North desk.")])
        dated_log(south, "2023/11/01", "new-old", now - 2)
        check(alias, "North desk.", "new-old")
        rolled = south / "sessions/2023/11/01"
        rolled.rename(south / "saved-day")
        rolled.symlink_to(north / "sessions/2023/11/01", target_is_directory=True)
        file = south / "sessions/2026/12/13/rollout-2026-12-13T10-00-00-same.jsonl"
        with count_walk() as (scans, stats), x.count_reads() as reads:
            assert list(codex.read(now, home=alias)) == ["same"]
        assert not reads and stats == [alias / file.relative_to(south)]
        assert alias / "sessions/2023/11/01" not in scans
        assert all(path.is_relative_to(alias) for path in scans)
        rolled.unlink()
        (south / "saved-day").rename(rolled)
        file.unlink()
        file.symlink_to(north / "sessions/2026/12/13" / file.name)
        with count_walk() as (_, stats), x.count_reads() as reads:
            assert list(codex.read(now, home=alias)) == ["new-old"]
        assert set(reads) == set(stats) and len(stats) == 1
        assert stats[0].parent == alias / "sessions/2023/11/01"
        file.unlink()
        dated_log(south, "2026/12/13", "same", now - 1, [asked("North desk.")])
        with x.count_reads() as reads:
            assert list(codex.read(now, home=alias)) == ["same", "new-old"]
        assert set(reads) == {alias / file.relative_to(south)}
        (south / "sessions").rename(south / "saved-sessions")
        (south / "sessions").symlink_to(north / "sessions", target_is_directory=True)
        with count_walk() as (scans, stats), x.count_reads() as reads:
            assert codex.read(now, home=alias) == {}
        assert not scans and not stats and not reads and not codex._cache
        (south / "sessions").unlink()
        (south / "saved-sessions").rename(south / "sessions")
        check(alias, "North desk.", "new-old")
        with mock.patch.object(Path, "lstat", side_effect=PermissionError("fixture")):
            assert codex.read(now, home=alias, studio=True).tokens is None
        assert not codex._cache
        check(alias, "North desk.", "new-old")
        with x.count_reads() as reads:
            assert list(codex.read(now, home=alias)) == ["same", "new-old"]
        assert reads == {}

        canonical = south.resolve() / "sessions"
        other_root = (north / "sessions").lstat()
        lstat = Path.lstat

        def mismatched(path):
            return other_root if path == canonical else lstat(path)

        for fault in (mock.patch.object(Path, "lstat", mismatched),
                      mock.patch.object(Path, "resolve", side_effect=PermissionError("fixture"))):
            with fault, count_walk() as (scans, stats), x.count_reads() as reads:
                rejected = codex.read(now, home=alias, studio=True)
            assert rejected == {} and rejected.tokens is None, list(rejected)
            assert not scans and not stats and not reads and not codex._cache
            check(alias, "North desk.", "new-old")

        assert codex.read(now, home=None) == {}
        assert not codex._cache


def test_codex_warm_retry():
    from test_codex_daily import measurement
    from test_codex import partial_scandir

    scan, stat = os.scandir, Path.stat
    for fault in ("stat", "listing", "open", "short"):
        with tempfile.TemporaryDirectory() as tmp, codex_home(tmp) as home, fresh_walk() as tick, \
                mock.patch.object(x, "BASE", WARM_NOON):
            a = dated_log(home, "2023/11/01", "a", x.BASE, [measurement()])
            b = dated_log(home, "2023/11/02", "b", x.BASE, [measurement("b")])
            dormant = dated_log(home, "2024/01/01", "dormant", x.BASE - 86520)
            now = x.BASE + 10
            if fault in ("stat", "listing"):
                assert codex.read(now, studio=True).tokens == {None: 18}
            events = []

            def listing(path):
                return partial_scandir(scan, path, events) if Path(path) == b.parent else scan(path)

            def denied(path, *args, **kwargs):
                if path == b:
                    raise PermissionError("fixture")
                return stat(path, *args, **kwargs)

            def attempt(path, *args, **kwargs):
                if path == b and fault == "open":
                    raise PermissionError("fixture")
                f = open(path, *args, **kwargs)
                if path == b:
                    read = f.read
                    f.read = lambda n: read(n)[:-10]
                return f

            patches = {"stat": mock.patch.object(Path, "stat", denied),
                       "listing": mock.patch.object(os, "scandir", listing),
                       "open": mock.patch.object(codex, "open", attempt, create=True),
                       "short": mock.patch.object(codex, "open", attempt, create=True)}
            if fault in ("stat", "listing"):
                tick.return_value = 1
            with patches[fault], count_walk() as (scans, stats):
                rows = codex.read(now, studio=True)
            assert list(rows) == (["a", "b"] if fault == "short" else ["a"])
            assert rows.tokens is None and b not in codex._cache
            if fault == "listing":
                assert events == ["EIO", "closed"]
            if fault in ("stat", "listing"):
                assert dormant.parent not in scans and dormant not in stats, (fault, scans, stats)
            tick.return_value = 2
            with x.count_reads() as reads, count_walk() as (scans, stats):
                recovered = codex.read(now, studio=True)
            assert list(recovered) == ["a", "b"] and recovered.tokens == {None: 18}
            assert set(reads) == {b}, (fault, reads)
            assert (dormant in stats) == (fault in ("stat", "listing")), (fault, stats)
