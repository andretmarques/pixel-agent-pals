"""Checks for saved Claude Code plan limits."""
import errno
import fcntl
import io
import json
import os
import select
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

import agents
import pals
from test_pals import run_statusline

HOURS, WEEK = "five_hour", "seven_day"
WORDS = {HOURS: b"5-hour", WEEK: b"week"}


def row(percent, reset):
    return {"used_percentage": percent, "resets_at": reset}


def report(rows):
    return json.dumps({"rate_limits": rows}).encode()


def without_seen(path):
    """The saved file as the status line's input shaped it: the stamp is checked in test_plan_seen. Takes a path or the bytes."""
    rows = json.loads(path if isinstance(path, bytes) else path.read_bytes())
    return {key: {field: value for field, value in saved.items() if field != "seen"} for key, saved in rows.items()}


def assert_output(result, output):
    assert (result.returncode, result.stdout, result.stderr) == (0, output, b""), result


def test_partial_plan():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "plan.json"
        now = int(time.time())
        for first, second in ((HOURS, WEEK), (WEEK, HOURS)):
            initial = {HOURS: row(23.5, now + 600), WEEK: row(63.25, now + 3600)}
            initial[first]["resets_at"], initial[second]["resets_at"] = now + 600, now + 3600
            assert run_statusline(tmp, report(initial)).returncode == 0
            update = row(41, initial[first]["resets_at"])
            result = run_statusline(tmp, report({first: update}))
            expected = {**initial, first: update}
            saved = without_seen(path)
            assert saved.get(second) == expected[second], saved
            assert saved == expected, saved
            assert_output(result, WORDS[first] + b" 41%\n")
            with mock.patch.object(agents, "PLAN", path):
                survivor = expected[second]
                assert agents.plan(now + 600) == {
                    agents.WINDOWS[second]: {"used": round(survivor["used_percentage"]), "resets": now + 3600,
                                                     "seen": json.loads(path.read_bytes())[second]["seen"]}
                }
                assert agents.plan(now + 3600) is None


def test_plan_input():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "plan.json"
        now = int(time.time())
        live = row(23.5, now + 600)
        exact = report({HOURS: live}).ljust(1_000_000)
        overflow = exact + b"junk"
        for raw in (b"", b"{", b"[]", b'{"rate_limits":[]}', report({HOURS: []}),
                    b"[" * 2000 + b"]" * 2000, overflow):
            assert_output(run_statusline(tmp, raw), b"\n")
            assert not path.exists()
            assert_output(run_statusline(tmp, raw, "cat"), raw[:1_000_000])
        assert_output(run_statusline(tmp, exact), b"5-hour 24%\n")
        before = path.read_bytes()
        for reading in ({"used_percentage": 30}, row(30, "unknown")):
            assert_output(run_statusline(tmp, report({HOURS: reading})), b"5-hour 30%\n")
            assert path.read_bytes() == before


def statusline(raw, now):
    stdin = mock.Mock(buffer=mock.Mock(read=lambda n: raw[:n]))
    with mock.patch.object(sys, "stdin", stdin), mock.patch.object(pals.time, "time", return_value=now), \
            mock.patch("builtins.print") as said:
        pals.statusline([])
    return said


def test_plan_seen():
    now = 1_800_000_000
    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(agents, "PLAN", Path(tmp) / "plan.json"):
        path = agents.PLAN
        stored = lambda: json.loads(path.read_bytes())
        statusline(report({HOURS: row(23.5, now + 600), WEEK: row(63.25, now + 7200)}), now)
        assert [stored()[k]["seen"] for k in (HOURS, WEEK)] == [now, now]
        statusline(report({HOURS: row(30, now + 4000)}), now + 3600)
        assert [stored()[k]["seen"] for k in (HOURS, WEEK)] == [now + 3600, now], "a partial report keeps the other window's reading time"
        statusline(report({HOURS: {**row(31, now + 4100), "seen": 5}}), now + 3601)
        assert stored()[HOURS]["seen"] == now + 3601, "a time on standard input never wins"
        assert agents.plan(now + 3602) == {"hours": {"used": 31, "resets": now + 4100, "seen": now + 3601},
                                           "week": {"used": 63, "resets": now + 7200, "seen": now}}
        for bad in (True, "x", float("nan"), float("inf"), "huge"):
            path.write_text(json.dumps({WEEK: {**row(63.25, now + 7200), "seen": bad}}).replace('"huge"', "1" + "0" * 400))
            statusline(report({HOURS: row(30, now + 600)}), now)
            assert "seen" not in stored()[WEEK] and stored()[WEEK]["used_percentage"] == 63.25, bad
            assert agents.plan(now)["week"]["seen"] is None
        path.write_text(json.dumps({WEEK: row(63.25, now + 7200)}))  # a file from before the stamp
        assert agents.plan(now) == {"week": {"used": 63, "resets": now + 7200, "seen": None}}


def test_plan_bounds():
    now = 1_800_000_000
    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(agents, "PLAN", Path(tmp) / "plan.json"):
        path = agents.PLAN
        for key, other, duration in ((HOURS, WEEK, 18_000), (WEEK, HOURS, 604_800)):
            for percent in (0, 23.5, 100):
                for reset in (now + 0.5, now + duration, now + duration + 1, now + duration + 60):
                    live = row(percent, reset)
                    path.unlink(missing_ok=True)
                    statusline(report({key: live}), now).assert_called_once_with(f"{WORDS[key].decode()} {round(percent)}%")
                    assert without_seen(path).get(key) == live
            before = path.read_bytes()
            bad_numbers = (True, False, [], {}, float("inf"), -float("inf"), 10**400)
            bad_percent = (-0.01, -10, 100.01, 140, None, "30", float("nan"), *bad_numbers)
            bad_reset = (now - 1, now, now + duration + 60.5, now + duration + 61, 999999999999, now * 1000, *bad_numbers)
            for reading in [row(value, now + 600) for value in bad_percent] + [row(30, value) for value in bad_reset]:
                path.write_bytes(before)
                statusline(report({key: reading}), now).assert_called_once_with("")
                assert path.read_bytes() == before
                valid = row(41, now + 600)
                for mixed in ({key: reading, other: valid}, {other: valid, key: reading}):
                    path.write_bytes(before)
                    statusline(report(mixed), now).assert_called_once_with(f"{WORDS[other].decode()} 41%")
                    assert without_seen(path) == {**without_seen(before), other: valid}
            for offset in (60, 61):
                saved = row(23.5, now + duration + offset)
                path.write_bytes(json.dumps({key: saved}).encode())
                statusline(report({other: valid}), now)
                expected = {key: saved, other: valid} if offset == 60 else {other: valid}
                assert without_seen(path) == expected


def test_plan_integers():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "plan.json"
        now = int(time.time())
        prior = row(23.5, now + 600)
        update = row(41, now + 3600)
        huge = b"9" * 5000
        for token in (huge, b"-" + huge):
            for key, other in ((HOURS, WEEK), (WEEK, HOURS)):
                for field in ("used_percentage", "resets_at"):
                    invalid = {**prior, field: "oversized"}
                    before = json.dumps({key: prior}).encode()
                    path.write_bytes(before)
                    raw = report({key: invalid, other: update}).replace(b'"oversized"', token)
                    assert_output(run_statusline(tmp, raw), WORDS[other] + b" 41%\n")
                    expected = {key: prior, other: update}
                    assert without_seen(path) == expected
                    assert_output(run_statusline(tmp, raw, "cat"), raw)
                    before = path.read_bytes()
                    alone = report({key: invalid}).replace(b'"oversized"', token)
                    assert_output(run_statusline(tmp, alone), b"\n")
                    assert path.read_bytes() == before
                    path.write_bytes(json.dumps({key: invalid, other: update}).encode().replace(b'"oversized"', token))
                    assert_output(run_statusline(tmp, report({key: prior})), WORDS[key] + b" 24%\n")
                    assert without_seen(path) == expected
                    path.write_bytes(json.dumps({other: {**update, "extra": "oversized"}}).encode().replace(b'"oversized"', token))
                    assert_output(run_statusline(tmp, report({key: prior})), WORDS[key] + b" 24%\n")
                    assert without_seen(path) == expected

        for sign in ("", "-"):
            edge = sign + "9" * (19 - len(sign))
            assert pals._plan_int(edge) == int(edge)
            assert pals._plan_int(edge + "9") == float("inf")
        path.write_bytes(b'{"seven_day": {"extra": ' + huge + b'}}')
        raw = report({HOURS: {**prior, "extra": "oversized"}}).replace(b'"oversized"', b"-" + huge)
        with mock.patch.object(agents, "PLAN", path), mock.patch.object(pals, "_plan_int", wraps=pals._plan_int) as decode:
            statusline(raw, now)
        long_tokens = [call.args[0] for call in decode.call_args_list if len(call.args[0]) > 19]
        assert long_tokens == [(b"-" + huge).decode(), huge.decode()]


def test_plan_compatibility():
    now = 1_800_000_000
    live = {HOURS: row(23.5, now + 600), WEEK: row(63.25, now + 3600)}
    expected = {"hours": {"used": 24, "resets": now + 600, "seen": None}, "week": {"used": 63, "resets": now + 3600, "seen": None}}
    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(agents, "PLAN", Path(tmp) / "plan.json"):
        path = agents.PLAN
        reading = {**live, HOURS: {**live[HOURS], "extra": ["old"]}, "unknown": {}}
        for saved in (reading, *({**reading, "at": at} for at in (0, now + 100, None, {"old": True}))):
            path.write_text(json.dumps(saved))
            assert agents.plan(now) == expected
            statusline(report({WEEK: live[WEEK]}), now)
            assert without_seen(path) == live
        unusable = (row(101, now + 600), row(23.5, now), row(23.5, now + 18_061), [])
        for raw in (b"broken", b"[" * 2000 + b"]" * 2000, b"[]",
                    *(json.dumps({HOURS: reading}).encode() for reading in unusable)):
            path.write_bytes(raw)
            statusline(report({WEEK: live[WEEK]}), now)
            assert without_seen(path) == {WEEK: live[WEEK]}


def test_plan_legacy_size():
    cap = 8_000_128
    now = int(time.time())
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "plan.json"
        for key, other in ((HOURS, WEEK), (WEEK, HOURS)):
            prior, update = row(23.5, now + 600), row(41, now + 3600)
            rows = {key: {**prior, "extra": "é" * 170_000}}
            raw = json.dumps({"rate_limits": rows}, ensure_ascii=False, separators=(",", ":")).encode()
            old = json.dumps({"at": now, **json.loads(raw)["rate_limits"]}).encode()
            assert len(raw) <= 1_000_000 < len(old) <= cap
            exact = json.dumps({key: prior}).encode().ljust(cap)
            for before in (old, exact):
                path.write_bytes(before)
                assert_output(run_statusline(tmp, report({other: update})), WORDS[other] + b" 41%\n")
                assert without_seen(path) == {key: prior, other: update}

            overflow = exact + b" "
            path.write_bytes(overflow)
            assert_output(run_statusline(tmp, report({other: row(140, now + 3600)})), b"\n")
            assert path.read_bytes() == overflow

            fdopen = os.fdopen
            read = mock.Mock()

            @contextmanager
            def record_read(*args, **kwargs):
                with fdopen(*args, **kwargs) as stream:
                    if args[1] != "rb":
                        yield stream
                        return
                    read.side_effect = stream.read
                    yield mock.Mock(read=read)

            with mock.patch.object(agents, "PLAN", path), mock.patch.object(os, "fdopen", record_read):
                statusline(report({other: update}), now)
            read.assert_called_once_with(cap + 1)
            assert without_seen(path) == {other: update}
            assert_output(run_statusline(tmp, report({key: prior})), WORDS[key] + b" 24%\n")
            assert without_seen(path) == {key: prior, other: update}


def test_plan_overlap():
    with tempfile.TemporaryDirectory() as tmp, ThreadPoolExecutor(max_workers=2) as pool:
        path = Path(tmp) / "plan.json"
        now = int(time.time())
        hours, week = row(23.5, now + 600), row(63.25, now + 3600)
        paused, contended, release, owner_done, acquired, second_ready = (threading.Event() for _ in range(6))
        replace, flock, open_fd = Path.replace, fcntl.flock, os.open
        worker = threading.local()

        def save(key, reading):
            worker.second = key == WEEK
            try:
                pals._save_plan({key: reading})
            finally:
                if key == HOURS:
                    owner_done.set()

        def pause(source, target):
            if not worker.second:
                paused.set()
                assert release.wait(5), "owner was not released"
            return replace(source, target)

        def lock(fd, mode):
            try:
                flock(fd, mode)
            except BlockingIOError:
                assert worker.second
                contended.set()
                second_ready.set()
                assert owner_done.wait(5), "owner did not finish"
                raise
            if worker.second:
                acquired.set()

        def open_plan(name, *args, **kwargs):
            if name == path and getattr(worker, "second", False):
                assert acquired.is_set(), "second writer read before locking"
            return open_fd(name, *args, **kwargs)

        with mock.patch.object(agents, "PLAN", path), mock.patch.object(Path, "replace", pause), \
                mock.patch.object(fcntl, "flock", lock), mock.patch.object(os, "open", open_plan):
            first = pool.submit(save, HOURS, hours)
            second = None
            try:
                if paused.wait(5):
                    second = pool.submit(save, WEEK, week)
                    second.add_done_callback(lambda future: second_ready.set())
                    second_ready.wait(5)
            finally:
                release.set()
            first.result(timeout=5)
            assert second is not None, "owner did not reach replace"
            second.result(timeout=5)
            assert contended.is_set(), "second writer did not contend on the directory"
        assert without_seen(path) == {HOURS: hours, WEEK: week}


HOLD_LOCK = """
import fcntl, os, sys
fd = os.open(sys.argv[1], os.O_RDONLY | os.O_DIRECTORY)
fcntl.flock(fd, fcntl.LOCK_EX)
print('locked', flush=True)
sys.stdin.buffer.read(1)
"""

ECHO_CHILD = "import sys; sys.stdout.buffer.write(b'child:' + sys.stdin.buffer.read())"

CHECK_BUSY = """
import fcntl, pals
from unittest import mock
flock = fcntl.flock
attempts = []

def busy(fd, mode):
    assert mode == fcntl.LOCK_EX | fcntl.LOCK_NB
    try:
        flock(fd, mode)
    except BlockingIOError:
        attempts.append(mode)
        raise
    raise AssertionError('acquired the held lock')

with mock.patch.object(fcntl, 'flock', busy), mock.patch.object(pals.time, 'sleep') as sleep:
    pals.statusline(ARGS)
    assert len(attempts) == 51, attempts
    assert sleep.call_args_list == [mock.call(0.01)] * 50, sleep.call_args_list
"""


def test_plan_busy():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "plan.json"
        before = b'{"old": true}'
        path.write_bytes(before)
        update = row(41, int(time.time()) + 600)
        raw = report({HOURS: update})
        with subprocess.Popen([sys.executable, "-c", HOLD_LOCK, tmp], stdin=subprocess.PIPE, stdout=subprocess.PIPE) as owner:
            try:
                assert select.select([owner.stdout], [], [], 5)[0], "lock holder did not signal"
                assert owner.stdout.readline() == b"locked\n"
                for args, output in (([], b"5-hour 41%\n"), ([sys.executable, "-c", ECHO_CHILD], b"child:" + raw)):
                    result = run_statusline(tmp, raw, snippet=CHECK_BUSY.replace("ARGS", repr(args)))
                    assert path.read_bytes() == before, "writer replaced the plan while its directory was locked"
                    assert_output(result, output)
                    assert owner.poll() is None
            finally:
                owner.stdin.close()
                try:
                    owner.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    owner.kill()
                    owner.wait(timeout=5)
        assert owner.returncode == 0
        assert_output(run_statusline(tmp, raw), b"5-hour 41%\n")
        assert without_seen(path) == {HOURS: update}


LOCK_CHILD = """
import fcntl, os, sys
fd = os.open(os.environ['PIXEL_AGENT_PALS_HOME'], os.O_RDONLY | os.O_DIRECTORY)
fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
os.close(fd)
sys.stdout.buffer.write(b'locked:' + sys.stdin.buffer.read())
"""


def test_plan_child_unlock():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "plan.json"
        update = row(41, int(time.time()) + 600)
        raw = report({HOURS: update})
        args = [sys.executable, "-c", LOCK_CHILD]
        assert_output(run_statusline(tmp, raw, *args), b"locked:" + raw)
        assert without_seen(path) == {HOURS: update}
        before = path.read_bytes()
        raw = report({WEEK: update})
        code = f"""
import pals
from pathlib import Path
from unittest import mock
with mock.patch.object(Path, 'replace', side_effect=OSError('injected replace failure')) as replace:
    pals.statusline({args!r})
    replace.assert_called_once()
"""
        assert_output(run_statusline(tmp, raw, snippet=code), b"locked:" + raw)
        assert path.read_bytes() == before
        assert list(Path(tmp).iterdir()) == [path]


def test_plan_failure():
    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(agents, "PLAN", Path(tmp) / "plan.json"):
        path = agents.PLAN
        foreign = path.with_suffix(".foreign.new")
        foreign.write_bytes(b"untouched")
        before = b'{"old": true}'
        raw = report({HOURS: row(41, int(time.time()) + 600)})
        open_fd, fdopen = os.open, os.fdopen

        def denied(name, *args, **kwargs):
            if name == path:
                raise PermissionError("injected read denial")
            return open_fd(name, *args, **kwargs)

        def partial(fd, *args, **kwargs):
            stream = fdopen(fd, *args, **kwargs)
            if args != ("w",):
                return stream
            class BrokenStream:
                def __enter__(self):
                    return self
                def __exit__(self, *exc):
                    stream.close()
                def write(self, body):
                    stream.write(body[:5])
                    stream.flush()
                    raise OSError("injected partial write")
            return BrokenStream()

        def child(*args, **kwargs):
            fd = open_fd(tmp, os.O_RDONLY | os.O_DIRECTORY)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                os.close(fd)
            assert kwargs["input"] == raw
            return subprocess.CompletedProcess(args, 127, stdout=b"")

        path.write_bytes(before)
        owned_name = path.with_suffix(f".{os.getpid()}.new")
        owned_name.write_bytes(b"pre-existing")
        open_temp = os.open

        def temp_denied(name, *args, **kwargs):
            if name == owned_name:
                raise PermissionError("injected temp open denial")
            return open_temp(name, *args, **kwargs)

        with mock.patch.object(os, "open", autospec=True, side_effect=temp_denied), \
                mock.patch.object(sys, "stdin", mock.Mock(buffer=io.BytesIO(raw))), \
                mock.patch.object(subprocess, "run", side_effect=child) as started, mock.patch("builtins.print") as said:
            pals.statusline(["test-child"])
            started.assert_called_once()
            said.assert_called_once_with("5-hour 41%")
        assert path.read_bytes() == before
        assert owned_name.read_bytes() == b"pre-existing"
        owned_name.unlink()

        for module, name, failure in ((os, "open", denied), (os, "fdopen", partial),
                                      (Path, "replace", OSError("injected replace failure"))):
            path.write_bytes(before)
            with mock.patch.object(module, name, autospec=True, side_effect=failure) as fail, \
                    mock.patch.object(sys, "stdin", mock.Mock(buffer=io.BytesIO(raw))), \
                    mock.patch.object(subprocess, "run", side_effect=child) as started, mock.patch("builtins.print") as said:
                pals.statusline(["test-child"])
                started.assert_called_once()
                said.assert_called_once_with("5-hour 41%")
            assert fail.called
            assert path.read_bytes() == before, name
            assert set(Path(tmp).iterdir()) == {path, foreign}
            assert foreign.read_bytes() == b"untouched"


def test_plan_uninstall_race():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "plan.json"
        raw = report({HOURS: row(41, int(time.time()) + 600)})
        code = f'''\
import os
from pathlib import Path
import pals
real_open = os.open
plan = Path({str(path)!r})
def unlink_after_exclusive(name, flags, *args, **kwargs):
    fd = real_open(name, flags, *args, **kwargs)
    if flags & os.O_EXCL and Path(name).parent == plan.parent:
        plan.unlink(missing_ok=True)
        Path(name).unlink(missing_ok=True)
    return fd
os.open = unlink_after_exclusive
pals.statusline([])
'''
        result = run_statusline(tmp, raw, snippet=code)
        assert_output(result, b"5-hour 41%\n")
        assert not path.exists()
        assert not list(Path(tmp).glob("plan*.new"))


def test_plan_rechecks_after_contention():
    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(agents, "PLAN", Path(tmp) / "plan.json"):
        path = agents.PLAN
        now = 1_800_000_000
        short, long = row(23.5, now + 1), row(41, now + 600)
        for saved, incoming, expected in ((short, long, {WEEK: long}), (long, short, {HOURS: long})):
            before = json.dumps({HOURS: saved}).encode()
            path.write_bytes(before)
            raw = report({WEEK: incoming})
            with mock.patch.object(fcntl, "flock", wraps=fcntl.flock, side_effect=[BlockingIOError(errno.EAGAIN, "busy"), mock.DEFAULT]), \
                    mock.patch.object(pals.time, "sleep") as pause, mock.patch.object(pals.time, "time", side_effect=[now, now + 1]), \
                    mock.patch.object(sys, "stdin", mock.Mock(buffer=io.BytesIO(raw))), mock.patch("builtins.print") as said:
                pals.statusline([])
                pause.assert_called_once_with(0.01)
                said.assert_called_once_with(f"week {round(incoming['used_percentage'])}%")
            assert without_seen(path) == expected
            if incoming == short:
                assert path.read_bytes() == before
