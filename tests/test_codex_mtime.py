"""Checks for Codex log ordering and cache identity at nanosecond precision."""
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import codex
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
