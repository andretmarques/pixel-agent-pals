"""Saved Codex titles from disposable session indexes."""
import json
import os
import tempfile
import time
from pathlib import Path
from unittest import mock

import codex
import test_codex as x


def index_row(sid, title):
    return json.dumps({"id": sid, "thread_name": title}, ensure_ascii=False).encode() + b"\n"


def test_index_modes():
    with tempfile.TemporaryDirectory() as tmp, x.codex_home(tmp) as home:
        repo = x.make_repo(home.parent, "Garden")
        context = x.rec("turn_context", 1, cwd=str(repo), model="gpt-6.2-sol")
        edit = x.item("FileChange", 2, changes={str(repo / "seeds.py"): {}})
        x.write_log(home, "early", x.running(context, edit), x.BASE)
        x.write_log(home, "late", x.running(), x.BASE)
        index = home / "session_index.jsonl"
        head = index_row("early", "Early") + index_row("late", "Old") + index_row("unrelated", "Index only")
        end = index_row("late", "Latest")
        pad = b'{"padding":true}' + b" " * 1024 + b"\n"
        count, rest = divmod(8390760 - len(head) - len(end), len(pad))
        index.write_bytes(head + pad * (count - 1) + pad[:-1] + b" " * rest + b"\n" + end)
        assert index.stat().st_size == 8390760

        sessions = {row[0]["id"]: row for row in codex.sessions(x.BASE)}
        full = codex.read(x.BASE)
        studio = codex.read(x.BASE, studio=True)
        for rows, size in ((sessions, 2), (full, 5), (studio, 5)):
            assert set(rows) == {"early", "late"}
            titles = rows["early"][0]["name"], rows["late"][0]["name"]
            assert titles == ("Early", "Latest"), titles
            assert all(len(row) == size for row in rows.values())
        assert full["early"][2] == [["Garden"]]
        assert studio["early"][2] == studio["late"][2] == []
        assert codex.detail("early", studio)["title"] == "Early"
        assert codex.detail("late", studio)["title"] == "Latest"


def test_index_lines():
    import codex_index

    with tempfile.TemporaryDirectory() as tmp, x.codex_home(tmp) as home:
        index = home / "session_index.jsonl"
        wanted = frozenset({"a"})
        valid = index_row("a", "Old").replace(b"\n", b"\r\n")
        malformed = (
            b'{"id":"a","thread_name":"\xff"}\n{bad}\n'
            + b"[" * 2000 + b"]" * 2000 + b"\n"
            + b'["a","Wrong"]\n{"id":[],"thread_name":"Wrong"}\n{"id":"a","thread_name":42}\n'
        )
        others = b"".join(index_row(f"other-{n}", "Unrelated") for n in range(3000))
        data = valid + malformed + others
        first, rest = index_row("a", "Café").rstrip(b"\n").split(b"\xa9")
        pad = (-(len(data) + len(first))) % 65536
        index.write_bytes(data + b" " * pad + first)
        assert index.stat().st_size % 65536 == 0
        assert codex_index.names(home, wanted, studio=True) == {"a": ("Old", "Old")}
        with index.open("ab") as stream:
            stream.write(b"\xa9" + rest)
        assert codex_index.names(home, wanted, studio=True) == {"a": ("Café", "Café")}
        with index.open("ab") as stream:
            stream.write(b"\n" + index_row("a", "  "))
        assert codex_index.names(home, wanted, studio=True) == {"a": (None, None)}

        fit = codex_index.title_pair

        def clean(title, derived):
            if title == "Rejected":
                raise ValueError(title)
            return fit(title, derived)

        with mock.patch.object(codex_index, "title_pair", clean):
            index.write_bytes(valid + index_row("a", "Rejected"))
            for studio in (False, True):
                assert codex_index.names(home, wanted, studio=studio) == {"a": ("Old", "Old")}
            with index.open("ab") as stream:
                stream.write(index_row("a", "Current"))
            for studio in (False, True):
                assert codex_index.names(home, wanted, studio=studio) == {"a": ("Current", "Current")}

        cap = 8 * 1024 * 1024
        exact = index_row("a", "Exact")
        too_long = index_row("a", "Overflow")
        index.write_bytes(b" " * (cap + 1 - len(exact)) + exact + b" " * (cap + 2 - len(too_long)) + too_long)
        pairs = codex_index.names(home, wanted, studio=False)
        assert pairs == {"a": ("Exact", "Exact")}, pairs
        with index.open("ab") as stream:
            stream.write(index_row("a", "Following"))
        assert codex_index.names(home, wanted, studio=False) == {"a": ("Following", "Following")}


def test_index_versions():
    import codex_index

    with tempfile.TemporaryDirectory() as tmp, x.codex_home(tmp) as home:
        index = home / "session_index.jsonl"
        a = x.write_log(home, "a", x.running(), x.BASE)
        b = x.write_log(home, "b", x.running(), x.BASE)
        original = index_row("a", "Old") + index_row("b", "Bee")
        index.write_bytes(original)

        def rows(folder=home):
            return codex.read(x.BASE, studio=True, home=folder)

        assert rows()["a"][0]["name"] == "Old"
        version = index.stat()
        swap = home / "replacement"
        swap.write_bytes(index_row("a", "New") + index_row("b", "Bee"))
        os.utime(swap, ns=(version.st_atime_ns, version.st_mtime_ns))
        swap.replace(index)
        assert index.stat().st_size == version.st_size and index.stat().st_mtime_ns == version.st_mtime_ns
        changed = rows()
        assert "Old" not in json.dumps(changed) and changed["a"][0]["name"] == "New"
        assert rows() == changed

        index.write_bytes(index_row("a", "Tiny"))
        assert rows()["a"][0]["name"] == "Tiny"
        index.write_bytes(original)
        assert rows()["a"][0]["name"] == "Old"
        version = index.stat()
        index.write_bytes(index_row("a", "New") + index_row("b", "Bee"))
        os.utime(index, ns=(version.st_atime_ns, version.st_mtime_ns))
        assert rows()["a"][0]["name"] == "New"
        index.unlink()
        assert rows()["a"][0]["name"] == "Fix the login page."
        index.write_bytes(original)

        calls = []
        open_index = open

        def watch(path, *args, **kwargs):
            calls.append(path)
            return open_index(path, *args, **kwargs)

        with mock.patch.object(codex_index, "open", watch, create=True):
            assert rows()["a"][0]["name"] == "Old"
            calls.clear()
            a.unlink()
            assert set(rows()) == {"b"} and rows()["b"][0]["name"] == "Bee"
            assert calls == [index], calls
            b.unlink()
            with mock.patch.object(codex_index, "names", wraps=codex_index.names) as lookup:
                assert rows() == {} and calls == [index]
                lookup.assert_not_called()

        x.write_log(home, "a", x.running(), x.BASE)
        alias = Path(tmp) / "alias"
        alias.symlink_to(home, target_is_directory=True)
        other = Path(tmp) / "other"
        other.mkdir()
        (other / index.name).write_bytes(index_row("a", "Other"))
        x.write_log(other, "a", x.running(), x.BASE)
        with mock.patch.dict(os.environ, {"CODEX_HOME": str(other)}):
            assert rows()["a"][0]["name"] == "Old"
            assert rows(alias)["a"][0]["name"] == "Old"
            assert rows(other)["a"][0]["name"] == "Other"
            assert rows(None) == {}

        scan = codex_index._scan

        def change_during_read(*args):
            result = scan(*args)
            with index.open("ab") as stream:
                stream.write(index_row("a", "Regrown"))
            return result

        with mock.patch.object(codex_index, "_scan", side_effect=change_during_read):
            assert rows()["a"][0]["name"] == "Fix the login page."
        assert rows()["a"][0]["name"] == "Regrown"


def test_index_files():
    import codex_index

    with tempfile.TemporaryDirectory() as tmp, x.codex_home(tmp) as home:
        index = home / "session_index.jsonl"
        wanted = frozenset({"a"})
        recovered = index_row("a", "Recovered")

        def names():
            return codex_index.names(home, wanted, studio=True)

        index.touch()
        assert names() == {}
        index.unlink()
        target = home / "invented"
        target.write_bytes(recovered)
        with mock.patch.object(codex_index, "open", create=True) as opened:
            index.mkdir()
            assert names() == {}
            index.rmdir()
            os.mkfifo(index)
            assert names() == {}
            index.unlink()
            index.symlink_to(target)
            assert names() == {}
            index.unlink()
            opened.assert_not_called()

        index.write_bytes(recovered)

        def simulated_race(path, flags):
            assert path == str(index)
            assert flags & os.O_NOFOLLOW and flags & os.O_NONBLOCK, flags
            raise OSError("injected nonblocking open failure")

        with mock.patch.object(os, "open", side_effect=simulated_race) as opened:
            assert names() == {}
            opened.assert_called_once()
        with mock.patch.object(codex_index, "open", create=True, side_effect=PermissionError):
            assert names() == {}

        for failure in ("descriptor", "eof", "replacement"):
            streams = []

            def fail(path, *args, **kwargs):
                stream = open(target if failure == "descriptor" else path, *args, **kwargs)
                streams.append(stream)
                if failure == "eof":
                    stream.read = lambda n: b""
                if failure == "replacement":
                    read = stream.read

                    def replace_after_read(n):
                        data = read(n)
                        swap = home / "swap"
                        swap.write_bytes(recovered)
                        swap.replace(index)
                        return data

                    stream.read = replace_after_read
                return stream

            with mock.patch.object(codex_index, "open", side_effect=fail, create=True):
                assert names() == {}, failure
            assert len(streams) == 1 and streams[0].closed
        assert names() == {"a": ("Recovered", "Recovered")}


def test_index_publication():
    import agents
    import codex_index
    from test_refresh_availability import Gate, board, first_state, keyed, log, refreshing, studio

    for blocked in ("scan", "lstat", "replace"):
        with studio() as (root, home, _, get):
            log(home, "desk", x.make_repo(root, "Garden"))
            index = home / "session_index.jsonl"
            index.write_bytes(index_row("desk", "Saved title"))
            gate = Gate()
            real_scan, real_lstat = codex_index._scan, Path.lstat

            def scan(*args):
                if blocked != "lstat":
                    gate.hold()
                return real_scan(*args)

            def lstat(path):
                if blocked == "lstat" and path == index and not gate.entered.is_set():
                    gate.hold()
                return real_lstat(path)

            def desk(state):
                return next(agent for _, agent in agents.people(state) if agent["id"] == "desk")

            reads = codex_index._reads
            with mock.patch.object(codex_index, "_scan", side_effect=scan) as scans, \
                    mock.patch.object(Path, "lstat", lstat), \
                    mock.patch.object(reads, "observe", wraps=reads.observe) as observe:
                try:
                    with refreshing(gate) as deadline:
                        first = first_state(get, deadline)
                        fallback = keyed(get, "agent/desk.json", deadline)
                        assert desk(first)["name"] == fallback["name"] == "Unnamed agent"
                        assert fallback["message"] == "Ready"
                        assert get("state.json", deadline, "wrong-key")[0] == 404
                        assert time.monotonic() <= deadline and not gate.release.is_set()
                        board.refresh()
                        assert keyed(get, "agent/desk.json", deadline) == fallback
                        assert len(gate.threads) == 1 and gate.threads[0].daemon
                        assert scans.call_count == (0 if blocked == "lstat" else 1)
                        if blocked == "replace":
                            swap = home / "swap"
                            swap.write_bytes(index_row("desk", "New title"))
                            swap.replace(index)
                finally:
                    gate.finish()

                assert keyed(get, "agent/desk.json", deadline) == fallback
                assert desk(keyed(get, "state.json", deadline))["name"] == "Unnamed agent"
                board.refresh()
                expected = "New title" if blocked == "replace" else "Saved title"
                detail = keyed(get, "agent/desk.json", deadline)
                assert detail["name"] == detail["title"] == expected
                assert desk(keyed(get, "state.json", deadline))["name"] == expected
                assert scans.call_count == (2 if blocked == "replace" else 1), scans.call_count

                budgets = [call.args[2] for call in observe.call_args_list]
                assert budgets == [0.4, 0.4, 0.4], budgets


def test_index_publication_after_rate_reset():
    import agents
    import codex_index
    from test_codex_daily import measurement
    from test_refresh_availability import board, keyed, studio

    with studio() as (_, home, _, get):
        noon = int(time.mktime(time.localtime(x.BASE)[:3] + (12, 0, 0, 0, 0, -1)))
        reset = noon + 10
        with mock.patch.object(x, "BASE", noon):
            report = x.ev("token_count", 3, rate_limits={
                "limit_id": "codex", "primary": {
                    "window_minutes": 300, "used_percent": 71, "resets_at": reset,
                },
            })
            x.write_log(home, "desk", [measurement("desk"), report], noon)
        (home / "session_index.jsonl").write_bytes(index_row("desk", "Saved title"))
        before, after = reset - .2, reset + .2
        wall, elapsed = before, 0
        names = codex_index.names

        def lookup(*args, **kwargs):
            nonlocal wall, elapsed
            found = names(*args, **kwargs)
            wall, elapsed = after, .4
            return found

        deadline = time.monotonic() + 5
        with mock.patch.object(agents, "time", mock.Mock(wraps=time)) as snapshot_clock, \
                mock.patch.object(codex, "time", mock.Mock(wraps=time)) as reader_clock, \
                mock.patch.object(codex, "monotonic", side_effect=lambda: elapsed), \
                mock.patch.object(codex_index, "names", side_effect=lookup):
            snapshot_clock.time.return_value = before
            reader_clock.time.side_effect = lambda: wall
            board.refresh()

        state = keyed(get, "state.json", deadline)
        usage, = (row for row in state["usage"] if row["provider"] == "codex")
        assert usage["limits"] is None, usage["limits"]
        assert usage["tokens"]["total"] == 9, usage
        assert keyed(get, "agent/desk.json", deadline)["title"] == "Saved title"
        assert reader_clock.time.call_count == 2, reader_clock.time.call_count


def test_index_privacy():
    import agents
    from test_readme import keys_of
    from test_refresh_availability import board, keyed, studio

    with studio() as (root, home, _, get):
        request = "Compare recipe cards."
        x.write_log(home, "desk", x.running(x.asked(request, 2)), x.BASE)
        index = home / "session_index.jsonl"
        title = "Review https://bot:invented@reports.example/fake-secret and compare the recipe index before publication"
        index.write_bytes(index_row("desk", title) + b" " * (8 * 1024 * 1024) + b"\n")
        deadline = time.monotonic() + 5
        assert get("agent/desk.json", deadline)[0] == 404

        def published():
            board.refresh()
            state = keyed(get, "state.json", deadline)
            detail = keyed(get, "agent/desk.json", deadline)
            agent = next(agent for _, agent in agents.people(state) if agent["id"] == "desk")
            assert not {"title", "request"} & keys_of(state)
            assert all(marker not in json.dumps([state, detail]) for marker in ("bot:", "invented@", "fake-secret"))
            assert get("agent/desk.json", deadline, "wrong-key")[0] == 404
            assert len(agent["name"]) <= 24 and len(detail["title"]) <= 60
            assert agent["name"] == detail["name"]
            return detail

        first = published()
        assert (first["name"], first["title"], first["request"]) == (
            "Review reports.example…", "Review reports.example and compare the recipe index before…", request
        )
        with index.open("ab") as stream:
            stream.write(index_row("desk", request))
        match = published()
        assert match["name"] == match["title"] == request
        assert "request" not in match
