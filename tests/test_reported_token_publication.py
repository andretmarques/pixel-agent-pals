"""Publication checks for reported Codex token totals using invented data."""
import contextlib, io, itertools, json, os, time
from unittest import mock

import agents, codex, places
import test_codex as x
import test_refresh_availability as f
from test_codex_daily import measurement, turn
from test_agents import NOON, text
from test_places import linked_home


def _limit_window(minutes, used, **extra):
    return {"window_minutes": minutes, "used_percent": used, "resets_at": x.BASE + 20, **extra}


def _limit_reading(t, primary=None, secondary=None, **extra):
    return x.ev("token_count", t, rate_limits={"limit_id": "codex", "primary": primary, "secondary": secondary, **extra})


def _reported_usage(limits, *projects):
    return {"provider": "codex", "limits": limits, "tokens": {
        "total": sum(n for _, n in projects),
        "projects": [{"project": name, "tokens": n} for name, n in projects],
    }}


def _reported_turn(sid, cwd, message, *, counts=(10, 4, 3), turn_id="turn", at=1, **fields):
    records = turn(sid, turn_id, cwd, measurement(
        sid, "response-" + turn_id, counts, at + 1, turn_id=turn_id, **fields), t=at)
    records[-1]["payload"]["last_agent_message"] = message
    return records


def test_reported_publication():
    with mock.patch.object(time, "time", return_value=NOON) as clock, f.studio() as (root, home, run, get):
        cwd = f.test_agents.make_repo(root, "garden")
        sid = "shared-desk"
        panel = f"agent/{sid}.json"
        week = {"week": {"used": 0, "resets": x.BASE + 20}}
        hours = {"hours": {"used": 5, "resets": x.BASE + 100, "seen": None}}   # the saved plan below holds no reading time
        claude = {"provider": "claude", "limits": hours}
        codex_entry = _reported_usage(week, ("garden", 9))

        def poll(usage, *, pending=False):
            deadline = time.monotonic() + 5
            f.board.refresh()
            state = f.keyed(get, "state.json", deadline)
            assert state["usage"] == usage, state["usage"]
            keys = {"now", "rooms", "home", "today", "tokens", "plan", "usage"}
            assert set(state) == (keys | {"claudePending", "error"} if pending else keys), state
            return state

        with mock.patch.object(agents, "claude", return_value=None):
            empty = poll([])
            assert (empty["plan"], empty["tokens"]) == (None, {"total": 0, "projects": []})
        reply = text("Claude reply")
        reply.update(type="assistant", sessionId=sid, cwd=str(cwd), timestamp=x.iso(1))
        reply["message"].update(id="reply", usage={"input_tokens": 40, "output_tokens": 2})
        log = f.claude_log(root, run, cwd, [reply], sid=sid)
        os.utime(log, (NOON, NOON))
        agents.PLAN.write_text(json.dumps({"five_hour": {"used_percentage": 5, "resets_at": x.BASE + 100}}))
        claude_tokens = {"total": 42, "projects": [{"project": "garden", "tokens": 42}]}
        assert poll([claude])["tokens"] == claude_tokens
        reading = _limit_reading(3, _limit_window(10080, 0))

        def write(counts=(10, 4, 3), message="Codex reply"):
            return x.write_log(home, sid, [*_reported_turn(sid, str(cwd), message, counts=counts),
                                           reading], clock.return_value)

        write()
        with mock.patch.object(agents, "claude", return_value=None):
            solo = poll([codex_entry])
            assert (solo["plan"], solo["tokens"]) == (None, {"total": 0, "projects": []})
            assert f.keyed(get, panel, time.monotonic() + 5)["message"] == "Codex reply"
        both = poll([claude, codex_entry])
        assert (both["plan"], both["tokens"]) == (hours, claude_tokens)
        assert f.keyed(get, panel, time.monotonic() + 5)["message"] == "Claude reply"
        with mock.patch.object(agents, "listing", side_effect=agents.Pending):
            clock.return_value += 1
            pending = poll([codex_entry], pending=True)
            assert pending["claudePending"] and pending["error"] == f.board.SLOW_PROJECTS
            assert f.rooms(pending) == {sid: "garden"}
        with mock.patch.object(agents, "tokens", side_effect=OSError("fixture token read")),                 contextlib.redirect_stderr(io.StringIO()):
            recovered = poll([claude, codex_entry])
            assert (recovered["plan"], recovered["tokens"]) == (hours, None)

        clock.return_value = x.BASE + 20
        poll([claude, _reported_usage(None, ("garden", 9))])
        write((10, 10, 0))
        poll([claude, _reported_usage(None, ("garden", 0))])
        reading = _limit_reading(21, _limit_window(10080, 7, resets_at=x.BASE + 40))
        clock.return_value += 2
        write((3, 4, 0))
        renewed = {"provider": "codex", "limits": {"week": {"used": 7, "resets": x.BASE + 40}}}
        poll([claude, renewed])
        clock.return_value = x.BASE + 40
        poll([claude])
    _check_reported_intake_failures()


def test_studio_result_publication():
    with mock.patch.object(time, "time", return_value=NOON), f.studio() as (root, home, _, get):
        cwd = str(f.test_agents.make_repo(root, "garden"))
        sid = "desk"
        records = _reported_turn(sid, cwd, "Latest reply.", counts=(10, 10, 0))
        records[-1:-1] = [
            x.ri("message", 3, role="assistant", content=[{"type": "output_text", "text": "Earlier update."}]),
            x.item("CommandExecution", 4, command=["pytest", "-q"]),
        ]
        records.append(_limit_reading(7, _limit_window(10080, 0)))
        log = x.write_log(home, sid, records, NOON)
        week = {"week": {"used": 0, "resets": x.BASE + 20}}

        pairs = codex.sessions(NOON)
        pair, = pairs
        full = codex.read(NOON)
        result = codex.read(NOON, studio=True)
        assert type(pairs) is list and type(pair) is tuple and len(pair) == 2
        assert (pair[0]["id"], pair[1]) == (sid, cwd)
        assert type(full) is dict and type(full[sid]) is type(result[sid]) is tuple
        assert full[sid][1:] == (cwd, [], ["pytest -q"], "Latest reply.")
        assert result[sid][1:] == (cwd, [], ["Running checks"], "Latest reply.")
        assert result.limits == week and result.tokens == {cwd: 0}

        with mock.patch.object(agents, "claude", return_value=None), mock.patch.object(codex, "read", wraps=codex.read) as read:
            f.board.refresh()
        read.assert_called_once_with(studio=True, snapshot_time=NOON, home=home)
        log.unlink()
        deadline = time.monotonic() + 5
        state = f.keyed(get, "state.json", deadline)
        panel = f.keyed(get, f"agent/{sid}.json", deadline)
        assert state["usage"] == [_reported_usage(week, ("garden", 0))]
        assert (state["plan"], state["tokens"]) == (None, {"total": 0, "projects": []})
        assert agents.people(state) == [("garden", result[sid][0])]
        assert panel == {**result[sid][0], "steps": ["Running checks"], "message": "Latest reply.", "link": None}, panel
        serialized = json.dumps(state)
        assert "Latest reply." not in serialized and "Running checks" not in serialized

        assert result.rows[sid] is result[sid]
        assert json.dumps(result) == json.dumps(result.rows) == json.dumps({sid: result[sid]})
        copied = result.copy()
        assert copied.rows == result.rows and copied.rows is not result.rows
        assert (copied.limits, copied.tokens) == (week, {cwd: 0})
        plain = dict(result)
        assert type(plain) is dict and plain == result.rows
        copied.rows.pop(sid)
        assert sid not in copied and sid in result
        accepted = result.for_detail(result.named_items())
        assert accepted.limits is accepted.tokens is None and sid in accepted


def _check_reported_intake_failures(only=None):
    for fault in ("short", "cap", "decode", "fold", "deadline", "discovery"):
        if only is not None and fault != only:
            continue
        with mock.patch.object(time, "time", return_value=NOON) as clock, f.studio() as (root, home, run, get):
            garden = f.test_agents.make_repo(root, "garden")
            claude_log = f.claude_log(root, run, garden, [{
                "type": "assistant", "sessionId": "claude-desk", "cwd": str(garden), "timestamp": x.iso(1),
                "message": {"id": "reply", "model": "claude-sonnet-5-5", "usage": {"output_tokens": 42}},
            }])
            os.utime(claude_log, (NOON, NOON))
            x.write_log(home, "desk", _reported_turn("desk", str(garden), "Prior Codex reply"), NOON)
            f.board.refresh()
            state = f.keyed(get, "state.json", time.monotonic() + 5)
            claude = {"provider": "claude", "limits": None}
            assert state["usage"] == [claude, _reported_usage(None, ("garden", 9))]
            clock.return_value += 1
            reading = _limit_reading(3, _limit_window(10080, 31))
            week = {"week": {"used": 31, "resets": x.BASE + 20}}
            records = _reported_turn("desk", str(garden), "New Codex reply")
            if fault == "cap":
                records.insert(3, x.ri("reasoning", 3, data="x" * 4096))
            log = x.write_log(home, "desk", [*records, reading, x.ri("reasoning", 7, data="expendable")],
                              clock.return_value)
            start = time.monotonic()
            events = []

            def short(path, *args, **kwargs):
                stream = open(path, *args, **kwargs)
                if path == log:
                    read = stream.read
                    stream.read = lambda n: read(n)[:-5]
                return stream

            if fault == "short":
                patch = mock.patch.object(codex, "open", create=True, side_effect=short)
            elif fault == "cap":
                patch = mock.patch.object(agents, "CAP", 2048)
            elif fault == "decode":
                patch = mock.patch.object(codex, "_measurement", side_effect=OSError("fixture decode"))
            elif fault == "fold":
                localtime = time.localtime

                def fold_time(at):
                    if at == records_time:
                        raise OSError("fixture response date")
                    return localtime(at)

                records_time = x.BASE + 2
                patch = mock.patch.object(time, "localtime", side_effect=fold_time)
            elif fault == "discovery":
                denied = log.parent.with_name("14")
                denied.mkdir()
                scan = os.scandir

                def listing(path):
                    if os.fspath(path).rstrip(os.sep) == str(denied):
                        events.append("PermissionError")
                        raise PermissionError("fixture directory listing")
                    return scan(path)

                patch = mock.patch.object(os, "scandir", listing)
            else:
                patch = mock.patch.object(codex, "monotonic", side_effect=itertools.chain((0,), itertools.repeat(1)))
            with patch:
                f.board.refresh()
            state = f.keyed(get, "state.json", start + 5)
            if fault == "discovery":
                assert events == ["PermissionError"], events
            assert state["usage"] == [claude, {"provider": "codex", "limits": week}], (fault, events, state["usage"])
            assert state["tokens"] == {"total": 42, "projects": [{"project": "garden", "tokens": 42}]}
            detail = f.keyed(get, "agent/desk.json", start + 5)
            assert detail["message"] == "New Codex reply"
            if fault == "discovery":
                payloads = json.dumps((state, detail))
                assert str(denied) not in payloads
                assert "fixture directory listing" not in payloads

            if fault == "short":
                with mock.patch.object(agents, "listing", side_effect=agents.Pending), \
                        mock.patch.object(codex, "open", create=True, side_effect=short):
                    f.board.refresh()
                pending = f.keyed(get, "state.json", start + 5)
                assert pending["claudePending"] and pending["error"] == f.board.SLOW_PROJECTS
                assert pending["usage"] == [{"provider": "codex", "limits": week}]
                assert f.rooms(pending) == {"claude-desk": "garden", "desk": "garden"}
                assert f.keyed(get, "agent/desk.json", start + 5)["message"] == "New Codex reply"

            f.board.refresh()
            state = f.keyed(get, "state.json", time.monotonic() + 5)
            assert state["usage"] == [claude, _reported_usage(week, ("garden", 9))], (fault, state["usage"])


def test_reported_privacy():
    with mock.patch.object(time, "time", return_value=NOON) as clock, f.studio() as (root, home, run, get),             contextlib.redirect_stderr(io.StringIO()) as err:
        cwd = f.test_agents.make_repo(root, "garden")
        alias = root / "MARKER-FOLDER"
        alias.symlink_to(cwd)
        sid = "visible-desk"
        panel = f"agent/{sid}.json"
        private = ("MARKER-FOREIGN", "response-MARKER-RESPONSE", "MARKER-SESSION", "MARKER-ACCOUNT",
                   str(alias), "981765432", "981765428", '"rate_limits"', '"response_id"')
        reading = _limit_reading(3, _limit_window(10080, 0), account="MARKER-ACCOUNT")
        week = {"week": {"used": 0, "resets": x.BASE + 20}}
        claude = {"provider": "claude", "limits": None}

        def write(out, message):
            x.write_log(home, sid, [
                *_reported_turn(sid, str(alias), message, counts=(981765432, 981765428, out),
                                turn_id="MARKER-RESPONSE", session_id="MARKER-SESSION"),
                measurement("MARKER-FOREIGN", counts=(900, 0, 0)),
                reading], clock.return_value)

        def read_pair():
            deadline = time.monotonic() + 5
            return f.keyed(get, "state.json", deadline), f.keyed(get, panel, deadline)

        working = x.write_log(home, "working", x.running(x.rec("turn_context", 3, cwd=str(cwd))), NOON)
        write(3, "Prior reply")
        f.board.refresh()
        prior, prior_panel = read_pair()
        assert prior["usage"] == [claude, _reported_usage(week, ("garden", 7))]
        assert prior_panel["message"] == "Prior reply"
        clock.return_value += 1
        working.unlink()
        write(5, "New reply")
        with mock.patch.object(agents, "recap", side_effect=ValueError("fixture recap")):
            f.board.refresh()
        failed, failed_panel = read_pair()
        assert failed == {**prior, "error": f.board.UNREADABLE} and failed_panel == prior_panel
        f.board.refresh()
        latest, latest_panel = read_pair()
        assert latest["usage"] == [claude, _reported_usage(week, ("garden", 9))]
        assert latest_panel["message"] == "New reply"
        bad = []
        for endpoint in ("state.json", panel, "agent/MARKER-FOREIGN.json"):
            for key in ("wrong-key", ""):
                result = get(endpoint, time.monotonic() + 5, key)
                assert result == (404, b"Not found")
                bad.append(result[1].decode())
        assert get("agent/MARKER-FOREIGN.json", time.monotonic() + 5) == (404, b"Not found")
        history = places.HISTORY.read_text()
        assert history
        exposed = json.dumps([prior, failed, latest, prior_panel, latest_panel, bad]) + history + err.getvalue()
        assert all(marker not in exposed for marker in private), [marker for marker in private if marker in exposed]
        for detail in (prior_panel, latest_panel):
            assert {"usage", "limits", "plan", "tokens"}.isdisjoint(detail)
        assert all(f'"{key}"' not in history for key in ("usage", "limits", "tokens"))


def test_reported_projects():
    with mock.patch.object(time, "time", return_value=NOON) as clock, f.studio() as (root, home, run, get):
        garden = f.test_agents.make_repo(root, "garden")
        pond = f.test_agents.make_repo(root, "pond")
        zero = f.test_agents.make_repo(root, "zero")
        unsafe = root / "codex-alias"
        unsafe.symlink_to(home)
        meta = x.spawned("root", "Seed")
        claude = {"provider": "claude", "limits": None}

        def write(sid, cwd, helper=False, **fields):
            return x.write_log(home, sid, _reported_turn(sid, str(cwd), "Ready", **fields),
                               clock.return_value - (300 if helper else 0), meta if helper else None)

        def usage(*pairs):
            deadline = time.monotonic() + 5
            f.board.refresh()
            state = f.keyed(get, "state.json", deadline)
            assert state["usage"] == ([claude] if "claudePending" not in state else []) + [
                _reported_usage(None, *pairs)], state["usage"]
            return state

        write("root", garden)
        write("helper", pond, True)
        write("zero", zero, True, counts=(10, 10, 0))
        bad = write("unsafe", unsafe / "private", True)
        state = usage(("No project", 9), ("garden", 9), ("pond", 9), ("zero", 0))
        assert f.rooms(state) == {"root": "garden"}
        assert not f.keyed(get, "agent/root.json", time.monotonic() + 5)["subagents"]
        assert str(pond) not in places._known and str(zero) not in places._known
        for cwd in ("relative", "/missing\0folder"):
            write("unsafe", cwd, True)
            usage(("No project", 9), ("garden", 9), ("pond", 9), ("zero", 0))
        start, ctx, row, end = _reported_turn("unsafe", str(garden), "Ready")
        for uncertain in (
            [row],
            [start, row, ctx, end],
            [start, ctx, dict(ctx, payload=dict(ctx["payload"], cwd=str(pond))), row, end],
            [start, dict(ctx, payload=dict(ctx["payload"], turn_id="other")), row, end],
            [start, dict(ctx, payload=dict(ctx["payload"], thread_id="foreign")), row, end],
            [start, ctx, row, end, *turn("unsafe", "turn", str(pond), row)],
            [start, ctx, *[x.rec("turn_context", 1, turn_id=str(i), cwd=str(pond))
                           for i in range(2049)], row, end],
        ):
            x.write_log(home, "unsafe", uncertain, clock.return_value, meta)
            usage(("No project", 9), ("garden", 9), ("pond", 9), ("zero", 0))
        clipped = [start, ctx, x.ri("reasoning", 1, data="x" * 4096), row, end]
        x.write_log(home, "unsafe", clipped, clock.return_value, meta)
        with mock.patch.object(agents, "CAP", 2048):
            usage(("No project", 9), ("garden", 9), ("pond", 9), ("zero", 0))
        bad.unlink()
        write("also-garden", garden, True)
        usage(("garden", 18), ("pond", 9), ("zero", 0))

        clock.return_value += 20
        first = _reported_turn("resumed", str(garden), "First", turn_id="first")
        second = _reported_turn("resumed", str(pond), "Second", turn_id="second", at=11, counts=(10, 0, 3))
        for metadata in (None, meta):
            x.write_log(home, "resumed", [*first, *second, *first], clock.return_value, metadata)
            for _ in range(2):
                usage(("garden", 27), ("pond", 22), ("zero", 0))

        import test_helpers as h

        child = h.sid(h.XC)
        parent = h.sid(h.CP)
        left = f.test_agents.make_repo(f.test_agents.make_repo(root, "left"), "orchard")
        right = f.test_agents.make_repo(f.test_agents.make_repo(root, "right"), "orchard")
        f.claude_log(root, run, left, [text("Parent")], sid=parent)
        f.claude_log(root, run, left, [text("Hidden collision")], sid="hidden")
        x.write_log(home, child, [*_reported_turn(child, str(right), "Ready"), x.ev("task_started", 7)],
                    clock.return_value)
        (root / "helpers.txt").write_text(f"{int(clock.return_value)} {h.CP} {h.XC}\n")
        write("hidden", right)  # Claude takes this desk ID before Codex seating.
        state = usage(("garden", 27), ("pond", 22), ("right/orchard", 18), ("zero", 0))
        assert f.rooms(state)[parent] == "orchard" and child not in f.rooms(state), f.rooms(state)
        assert [a["id"] for a in f.keyed(get, f"agent/{parent}.json", time.monotonic() + 5)["subagents"]] == [child]
        with mock.patch.object(agents, "listing", side_effect=agents.Pending):
            clock.return_value += 1
            pending = usage(("garden", 27), ("pond", 22), ("right/orchard", 18), ("zero", 0))
            assert pending["error"] == f.board.SLOW_PROJECTS
        usage(("garden", 27), ("pond", 22), ("right/orchard", 18), ("zero", 0))

        safe = agents._safe_cwd

        def denied(cwd, home):
            if cwd == str(garden):
                raise OSError("fixture seat could not be named")
            return safe(cwd, home)

        with mock.patch.object(agents, "_safe_cwd", side_effect=denied) as resolve:
            state = usage(("No project", 27), ("pond", 22), ("right/orchard", 18), ("zero", 0))
            assert f.rooms(state)["root"] == "No project"
            assert sum(call.args[0] == str(garden) for call in resolve.call_args_list) == 1

    _check_reported_label_budget()
    _check_reported_cold_labels()


@contextlib.contextmanager
def reported_home_desks(root, home, run):
    real, linked = linked_home(root)
    garden = f.test_agents.make_repo(real, "garden")
    notes = real / "notes"
    notes.mkdir()
    (real / ".git" / "config").write_text('[remote "origin"]\n    url = https://example.invalid/MARKER-ORIGIN.git\n')
    with mock.patch.dict(os.environ, HOME=str(linked)):
        log = f.claude_log(root, run, real, [text("Ready")])
        os.utime(log, (NOON, NOON))
        x.write_log(home, "house", _reported_turn("house", str(linked), "Ready"), NOON)
        past = _reported_turn("repo", str(real), "Earlier", turn_id="earlier", at=-6)
        x.write_log(home, "repo", [*past, *_reported_turn("repo", str(garden), "Ready")], NOON)
        x.write_log(home, "plain", _reported_turn("plain", str(notes), "Ready"), NOON)
        yield


def test_reported_home_identity():
    with mock.patch.object(time, "time", return_value=NOON), f.studio() as (root, home, run, get), \
            reported_home_desks(root, home, run):
        deadline = time.monotonic() + 5
        f.board.refresh()
        state = f.keyed(get, "state.json", deadline)
        assert f.rooms(state) == {"claude-desk": "Home folder", "house": "Home folder", "repo": "garden", "plain": "notes"}, f.rooms(state)
        assert state["usage"][-1] == _reported_usage(None, ("Home folder", 18), ("garden", 9), ("notes", 9)), state["usage"]
        exposed = json.dumps(state)
        assert str(root) not in exposed and "MARKER-ORIGIN" not in exposed


def _check_historical_directory(change):
    with mock.patch.object(time, "time", return_value=NOON), f.studio() as (root, home, run, get):
        folder = root / "orchard"
        folder.mkdir()
        original_mode = folder.stat().st_mode & 0o777
        claude = {"provider": "claude", "limits": None}
        for seated in (False, True):
            sid = "orchard"
            records = _reported_turn(sid, str(folder), "Ready")
            meta = None if seated else x.spawned("absent", "Seed")
            path = x.write_log(home, sid, records, NOON, meta)

            def poll():
                f.board.refresh()
                return f.keyed(get, "state.json", time.monotonic() + 5)

            allowed = poll()
            assert allowed["usage"] == [claude, _reported_usage(None, ("orchard", 9))]
            assert f.rooms(allowed) == ({sid: "orchard"} if seated else {})

            if change == "regular file":
                folder.rmdir()
                folder.touch()
            elif change == "missing":
                folder.rmdir()
            else:
                folder.chmod(0o600)
            try:
                with contextlib.ExitStack() as access:
                    if change == "nontraversable":
                        assert folder.is_dir()
                        dot = os.path.join(folder, ".")
                        if os.geteuid() == 0:
                            stat = os.stat

                            def unprivileged(path, *args, **kwargs):
                                if path == dot:
                                    raise PermissionError(path)
                                return stat(path, *args, **kwargs)

                            access.enter_context(mock.patch.object(os, "stat", side_effect=unprivileged))
                        try:
                            os.stat(dot)
                        except PermissionError:
                            pass
                        else:
                            raise AssertionError("fixture directory still allows traversal")
                    denied = poll()
                    assert denied["usage"] == [claude, _reported_usage(None, ("No project", 9))], (
                        change, seated, denied["usage"])
                    assert f.rooms(denied) == ({sid: "orchard"} if seated else {})
            finally:
                if change == "regular file":
                    folder.unlink()
                if change == "nontraversable":
                    folder.chmod(original_mode)
                else:
                    folder.mkdir()
            assert poll()["usage"] == allowed["usage"]
            # The next variant must parse a new rollout version.
            path.unlink()


def test_reported_missing_directory():
    _check_historical_directory("missing")


def test_reported_regular_file():
    _check_historical_directory("regular file")


def test_reported_nontraversable_directory():
    _check_historical_directory("nontraversable")


def _check_reported_label_budget():
    with mock.patch.object(time, "time", return_value=NOON) as clock, f.studio() as (root, home, run, get):
        garden = f.test_agents.make_repo(root, "garden")
        f.log(home, "desk", garden)
        folders = [f.test_agents.make_repo(root, name) for name in ("alpha", "beta", "gamma")]
        for folder in folders:
            x.write_log(home, folder.name, _reported_turn(folder.name, str(folder), "Ready"), NOON,
                        x.spawned("desk", folder.name))
        claude = {"provider": "claude", "limits": None}
        fallback = [claude, _reported_usage(None, ("No project", 27))]
        gate = f.Gate()
        safe = agents._safe_cwd
        attempts, waits = [], []

        def hold(cwd, codex_home):
            if cwd in targets:
                attempts.append(cwd)
                gate.hold()
            return safe(cwd, codex_home)

        def wait(key, read, seconds):
            waits.append(seconds)
            return optional(key, read, seconds)

        targets = {str(path) for path in folders}
        with mock.patch.object(agents, "_safe_cwd", side_effect=hold),                 mock.patch.object(places._usage_reads, "observe", side_effect=wait):
            optional = places.Reads.observe.__get__(places._usage_reads)
            try:
                # The worker is blocked across two publications, including a new ordinary seat.
                start = time.monotonic()
                f.board.refresh()
                assert gate.entered.is_set() and time.monotonic() < start + 5
                state = f.keyed(get, "state.json", start + 5)
                assert state["usage"] == fallback
                assert len(places._usage_reads.live) == 1 and not places._reads.live
                rival = f.test_agents.make_repo(root / "other", "alpha")
                f.log(home, "rival", rival)
                clock.return_value += 1
                f.board.refresh()
                state = f.keyed(get, "state.json", start + 5)
                assert state["usage"] == fallback and f.rooms(state)["rival"] == "alpha"
                assert attempts == [str(folders[0])] and len(gate.threads) == 1
                assert waits and all(0 < seconds <= .1 for seconds in waits), waits
                assert targets.isdisjoint(places._known)
            finally:
                gate.finish()

        assert f.keyed(get, "state.json", time.monotonic() + 5)["usage"] == fallback
        f.board.refresh()
        state = f.keyed(get, "state.json", time.monotonic() + 5)
        assert state["usage"] == [claude, _reported_usage(
            None, ("beta", 9), ("gamma", 9), (root.name + "/alpha", 9))]
        assert all(str(folder) not in places._known for folder in folders)

        tick, budgets = [0], []

        def limited(key, read, seconds):
            budgets.append((key[1][0], seconds))
            tick[0] += min(.06, seconds)
            if seconds < .06:
                raise agents.Pending
            return None

        with mock.patch.object(time, "monotonic", side_effect=lambda: tick[0]), \
                mock.patch.object(places._usage_reads, "observe", side_effect=limited):
            f.board.refresh()
        assert [path for path, _ in budgets] == sorted(targets)[:2]
        assert [round(seconds, 3) for _, seconds in budgets] == [.1, .04]
        assert f.keyed(get, "state.json", time.monotonic() + 5)["usage"] == fallback

        tick[0] = 0
        reports = agents.helpers.reports

        def exhaust(*args):
            tick[0] = 3
            return reports(*args)

        with mock.patch.object(time, "monotonic", side_effect=lambda: tick[0]),                 mock.patch.object(agents.helpers, "reports", side_effect=exhaust),                 mock.patch.object(places._usage_reads, "observe") as optional:
            f.board.refresh()
            optional.assert_not_called()
        assert f.keyed(get, "state.json", time.monotonic() + 5)["usage"] == fallback

        folders = {str(root / f"extra-{i:03}") for i in range(agents.LOOKUPS + 1)}
        for i, folder in enumerate(sorted(folders)):
            x.write_log(home, f"extra-{i}", _reported_turn(f"extra-{i}", folder, "Ready"), NOON,
                        x.spawned("desk", "Extra"))
        attempted = []

        def record(cwd, codex_home):
            if cwd in targets or cwd in folders:
                attempted.append(cwd)
                return None
            return safe(cwd, codex_home)

        with mock.patch.object(agents, "_safe_cwd", side_effect=record),                 mock.patch.object(time, "monotonic", return_value=0):
            f.board.refresh()
        state = f.keyed(get, "state.json", time.monotonic() + 5)
        assert attempted == sorted(targets | folders)[:agents.LOOKUPS]
        assert state["usage"] == [claude, _reported_usage(None, ("No project", 9 * (len(folders) + 3)))]


def _check_reported_cold_labels():
    with mock.patch.object(time, "time", return_value=NOON) as clock, f.studio() as (root, home, run, get):
        saved = f.test_agents.make_repo(root, "alpha")
        fresh = f.test_agents.make_repo(root / "peer", "alpha")
        history = json.dumps({"folder": str(saved), "project": "alpha", "at": NOON, "seconds": 1}) + "\n"
        places.HISTORY.write_text(history)
        x.write_log(home, "seed", _reported_turn("seed", str(fresh), "Ready"), NOON, x.spawned("absent", "Seed"))
        claude = {"provider": "claude", "limits": None}

        def poll(name):
            f.board.refresh()
            state = f.keyed(get, "state.json", time.monotonic() + 5)
            assert state["usage"] == [claude, _reported_usage(None, (name, 9))]

        with mock.patch.object(places, "_latest", side_effect=OSError("fixture blocked history")):
            poll("No project")
        assert not places._known and not places._labels and not places._loaded[0]
        poll("peer/alpha")
        assert not places._known and not places._labels and not places._loaded[0]
        assert places.HISTORY.read_text() == history
        x.write_log(home, "desk", _reported_turn("desk", str(saved), "Ready"), NOON)
        clock.return_value += 1
        f.board.refresh()
        state = f.keyed(get, "state.json", time.monotonic() + 5)
        assert f.rooms(state) == {"desk": "alpha"}
        assert state["usage"] == [claude, _reported_usage(None, ("alpha", 9), ("peer/alpha", 9))]
        assert places._known[str(saved)] == "alpha" and str(fresh) not in places._known
