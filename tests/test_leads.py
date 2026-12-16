"""Checks for Claude project coordinators. Run with the others: python3 tests/test_agents.py"""
import io, json, os, subprocess, tempfile, threading, time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from pathlib import Path
from unittest import mock

import agents, leads, places, server
from test_agents import LOGINS, SECRETS, call, compact, lines_of, make_repo, named, spawned, text, transcript, use_root, user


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
        assert desks[0]["action"] == desks[1]["action"] == "claude"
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
        agents.record(places.HISTORY, s, s, s["now"] + 5)
        assert all(line["id"] != lead["id"] for line in lines_of(places.HISTORY)), "a coordinator records no work"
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
        with mock.patch.object(agents, "open", counting, create=True), mock.patch.object(leads, "open", counting, create=True):
            agents.recent_leads(time.time())
            first = {p for p in opened if p.endswith(".jsonl")}
            opened.clear()
            agents.recent_leads(time.time())
        assert len(first) == 70, len(first)
        assert [p for p in opened if p.endswith(".jsonl")] == [], "a second read opens no ended thread's log"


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
            assert rooms_of(agents.snapshot()) == {"No project": [("Mine", None)]}, "a coordinator needs a listed thread to appear"
            agents.listing = lambda: [{"sessionId": "live", "cwd": "/Volumes/Disk", "name": "Live", "status": "busy", "pid": 2}]
            s = agents.snapshot()
            assert rooms_of(s) == {"pals": [(agents.LEAD, ["live"]), ("Live", None)]}, "a thread that names no project sits in its coordinator's room"
            assert s["rooms"][0]["agents"][0]["since"] is None
            os.utime(root / "projects" / "-disk" / "live.jsonl", (time.time() - agents.HOME_SECONDS - 60,) * 2)
            agents.listing = lambda: [{"sessionId": "live", "cwd": "/Volumes/Disk", "name": "Live", "status": "idle"}]
            s = agents.snapshot()
            assert [a["id"] for a in s["home"]] == ["live"] and rooms_of(s) == {}, "the coordinator leaves with its last thread"


def test_a_project_replaced_by_one_of_its_name_leaves_with_its_threads():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        agents._rooms.clear()
        with mock.patch("time.time", return_value=1700000000) as clock, mock.patch.dict(agents._counted, clear=True):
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
            previous = None
            agents.listing = lambda: listed("new1")
            s = agents.snapshot()
            agents.record(places.HISTORY, previous, s, s["now"])
            assert lines_of(places.HISTORY) == []
            previous = s
            assert desks(s)["chan_01Old"] == ["old1"] and "old2" in {a["id"] for a in s["home"]}, "before the name is taken again, the old project shows"
            clock.return_value = now + 10
            agents.listing = lambda: listed(None)
            s = agents.snapshot()
            agents.record(places.HISTORY, previous, s, s["now"])
            previous = s
            assert "chan_01Old" not in desks(s) and not {"old1", "old2"} & shown(s), "the replaced project and its threads leave the rooms and home"
            saved = lines_of(places.HISTORY)
            assert [(e["id"], e["at"], e["seconds"]) for e in saved] == [("old1", now + 10, 10)]
            assert desks(s)["chan_01New"] == ["new1"] and [a["model"] for r in s["rooms"] for a in r["agents"] if a["team"] is not None].count("Site 002") == 1
            assert {"chan_01TwinA", "chan_01TwinB", "chan_01Blank1", "chan_01Blank2"} <= desks(s).keys(), "overlapping log ranges and empty names keep separate coordinators"
            assert {"twinA1", "twinA2", "twinB", "blank1", "blank2", "new1"} <= shown(s) and "chan_01Lib" not in desks(s) and "lib" in {a["id"] for a in s["home"]}
            before = (desks(s), shown(s))
            clock.return_value = now + 20
            for cache in (agents._leads, agents.lead_names, agents._rooms, agents._places):
                cache.clear()
            s = agents.snapshot()
            agents.record(places.HISTORY, previous, s, s["now"])
            assert (desks(s), shown(s)) == before, "restart preserves coordinators and threads"
            assert lines_of(places.HISTORY) == saved


def test_coordinator_name_evidence():
    now = 1700000000
    a, b = "chan_01A", "chan_01B"
    literal, encoded = "Release 1", "Release &#49;"

    def stamp(path, offset):
        os.utime(path, (now + offset,) * 2)

    def write_log(root, sid, project, name, offset, sender="session_01Demo"):
        records = [spawned(sender)]
        if name is not None:
            records.append(named(name, project))
        transcript(root, "-x-app", sid, records)
        path = root / "projects" / "-x-app" / f"{sid}.jsonl"
        stamp(path, offset)
        return path

    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        sibling = write_log(root, "sibling", a, "Old", -60)
        older = write_log(root, "older", a, literal, -40)
        newer = write_log(root, "newer", b, literal, -20)
        agents.recent_leads(now)
        listed = [sibling, older, newer]
        assert leads.replaced(listed) == {a}, "the selected label has one listed source"
        stamp(sibling, -20)
        assert leads.replaced(listed) == set(), "a differently named sibling counts at the boundary"
        stamp(sibling, -10)
        assert leads.replaced(listed) == set(), "a differently named sibling also counts in an overlap"
        stamp(older, -20)
        assert leads.replaced([older, newer]) == set(), "identical sources with equal endpoints stay"

    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        exact = write_log(root, "exact", a, literal, -50)
        conflict = write_log(root, "conflict", a, encoded, -40)
        for spelling, name in (("literal", literal), ("encoded", encoded)):
            for offset, replaced in ((-60, {b}), (-30, {a})):
                peer = write_log(root, f"peer-{spelling}{offset}", b, name, offset)
                agents.recent_leads(now)
                listed = [exact, conflict, peer]
                assert leads.replaced(listed) == set(), "an ambiguous ID can neither replace nor be replaced"
                assert leads.replaced(listed[::-1]) == set(), "reversing a warm listing retains the ambiguity"
                match = exact if name == literal else conflict
                assert leads.replaced([match, peer]) == replaced, "an omitted log supplies no evidence even while cached"

    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        ended = write_log(root, "ended", a, encoded, -7201)
        older = write_log(root, "older", a, encoded, -40)
        newer = write_log(root, "newer", b, encoded, -20)
        agents.recent_leads(now)
        assert leads.replaced([ended, older, newer]) == {a}, "repeated identical spellings qualify"
        assert leads.replaced([ended, newer]) == {a}, "a listed log outside the room lookup window still counts"
        write_log(root, "unlisted", a, "Other", -10)
        agents.recent_leads(now)
        assert leads.replaced([ended, older, newer]) == set(), "the selected label needs a listed source"

    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        older = write_log(root, "older", a, literal, -60)
        newer = write_log(root, "newer", b, literal, -30)
        blank1 = write_log(root, "blank1", "chan_01Blank1", "\u200b", -50)
        blank2 = write_log(root, "blank2", "chan_01Blank2", "\u200b", -40)
        cloud1 = write_log(root, "cloud1", None, None, -45, "session_01Cloud1")
        cloud2 = write_log(root, "cloud2", None, None, -25, "session_01Cloud2")
        invalid = write_log(root, "invalid", "chan_01Bad/../x", literal, -20)
        assert leads.replaced([older, blank1, blank2, cloud1, cloud2, invalid, None]) == set()
        assert leads.replaced([older, newer]) == {a}
        with mock.patch.object(leads, "open", side_effect=AssertionError, create=True):
            assert leads.replaced([newer, older]) == {a}, "final observations are returned without reopening"
        newer.unlink()
        assert leads.replaced([older, newer]) == set(), "a failed stat cannot reuse a final observation"
        unreadable = write_log(root, "unreadable", b, literal, -10)
        with mock.patch.object(leads, "open", side_effect=PermissionError, create=True) as read:
            assert leads.replaced([older, unreadable]) == set()
        read.assert_called_once_with(unreadable, "rb")


def test_warm_unreadable_log_cannot_change_replacement():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        older, newer = "chan_01Old", "chan_01New"
        logs = []
        for stamp, project in enumerate((older, newer), start=1700000000):
            transcript(root, "-x-app", project, [spawned("session_01Demo"), named("Release 1", project)])
            log = agents.transcript(project)
            os.utime(log, (stamp, stamp))
            assert agents.coordinator(log) == project
            logs.append(log)

        assert leads.replaced(logs) == {older}
        for unreadable, project in zip(reversed(logs), (newer, older)):
            with mock.patch.object(os, "access", side_effect=lambda path, mode: path != unreadable):
                assert leads.replaced(logs) == set(), f"unreadable {project} cannot participate in replacement"
                assert agents.coordinator(unreadable) == project, "warm coordinator consumers keep their team"


def test_incomplete_listed_project_cannot_replace_or_be_replaced():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        a, b = "chan_01A", "chan_01B"
        logs = []
        for sid, project, stamp in (("first", a, 10), ("peer", b, 20), ("sibling", a, 30)):
            transcript(root, "-x-app", sid, [spawned("session_01Demo"), named("Release 1", project)])
            log = agents.transcript(sid)
            os.utime(log, (stamp, stamp))
            assert agents.coordinator(log) == project
            logs.append(log)
        first, peer, sibling = logs
        assert leads.replaced(logs) == set(), "the sibling overlaps the peer"

        def check(reason):
            for stamp, older in ((20, a), (5, b)):
                os.utime(peer, (stamp, stamp))
                with mock.patch.object(leads, "open", side_effect=AssertionError, create=True):
                    assert leads.replaced([first, peer]) == {older}, "unlisted siblings do not count"
                    for listed in (logs, logs[::-1]):
                        gone = leads.replaced(listed)
                        assert not gone, (reason, older, gone)

        with mock.patch.object(os, "access", side_effect=lambda path, mode: path != sibling):
            check("unreadable sibling")

        stat = Path.stat

        def denied(path, *args, **kwargs):
            if path == sibling:
                raise PermissionError(path)
            return stat(path, *args, **kwargs)

        with mock.patch.object(Path, "stat", denied):
            check("failed stat")
        sibling.unlink()
        check("missing sibling")
        sibling.mkdir()
        os.utime(sibling, (1, 1))
        assert leads.replaced([sibling, peer]) == set(), "a directory cannot supply a cached name"
        check("directory at the cached path")


def test_replacement_uses_successful_log_stat_including_epoch():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        older, newer = "chan_01Old", "chan_01New"
        logs = []
        for stamp, project in enumerate((older, newer)):
            transcript(root, "-x-app", project, [spawned("session_01Demo"), named("Release 1", project)])
            log = agents.transcript(project)
            os.utime(log, (stamp, stamp))
            assert agents.coordinator(log) == project
            logs.append(log)
        newer_log = logs[1]
        assert leads.replaced(logs) == {older}, "epoch is a real modification time"

        os.utime(logs[0], (1, 1))
        os.utime(newer_log, (2, 2))
        stat = Path.stat

        def stat_until_denied(path, *args, **kwargs):
            nonlocal remaining
            if path == newer_log:
                if remaining == 0:
                    raise PermissionError(path)
                remaining -= 1
            return stat(path, *args, **kwargs)

        with mock.patch.object(Path, "stat", stat_until_denied):
            remaining = 0
            assert leads.replaced(logs) == set(), "missing metadata supplies no timestamp"
            remaining = 1
            replaced = leads.replaced(logs)
            assert replaced == {older}, replaced


def test_a_login_in_a_project_name_never_shows():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        for i, login in enumerate(LOGINS):
            for j, (lead, at) in enumerate((l, a) for l in ("", "Fix the login page soon ") for a in ("@", "\uff20", "&#64;")):
                name = lead + login.replace("@", at) + " now"
                transcript(root, "-x-app", f"l{i}-{j}", [spawned("session_01New"), named(name, f"chan_01L{i}x{j}")])
                assert agents.coordinator(agents.transcript(f"l{i}-{j}")) == f"chan_01L{i}x{j}"
                shown = agents.lead_names[f"chan_01L{i}x{j}"]
                assert not any(secret in shown for secret in SECRETS), (name, shown)
        transcript(root, "-x-app", "enc", [spawned("session_01New"), named("Board USRNM:SECRETPW&#64;host.example now", "chan_01Enc")])
        assert agents.coordinator(agents.transcript("enc")) == "chan_01Enc" and agents.lead_names["chan_01Enc"] == "Board host.example now"


def test_distinct_coordinator_names():
    from test_refresh_availability import board, keyed, studio

    start = 1700000000
    cases = (
        ("older", "chan_01Old", "Release &#49;", "Release 1", -60),
        ("newer", "chan_01New", "Release 1", "Release 1", -30),
        ("board", "chan_01Board", "Board USRNM:SECRETPW&#64;host.example now", "Board host.example now", -20),
    )
    private = ("&#49;", "&#64;", "USRNM", "SECRETPW")
    with studio() as (root, _, run, get), mock.patch.object(time, "time", return_value=start) as clock:
        rows = []
        cwd = make_repo(root, "app")
        for sid, project, source, _, offset in cases:
            transcript(root, "-x-app", sid, [spawned("session_01Demo"), named(source, project), text("On it")])
            os.utime(agents.transcript(sid), (start + offset,) * 2)
            (root / "sessions" / f"{sid}.json").write_text(json.dumps({"sessionId": sid, "statusUpdatedAt": start * 1000}))
            rows.append({"sessionId": sid, "cwd": str(cwd), "name": sid.title(), "status": "busy", "pid": 1})
        run.return_value.stdout = json.dumps(rows)

        responses = []
        for offset in (0, 10, 20):
            if offset == 20:
                for cache in (agents._leads, agents.lead_names, agents._rooms, agents._places):
                    cache.clear()
            clock.return_value = start + offset
            board.refresh()
            deadline = time.monotonic() + 5
            state = keyed(get, "state.json", deadline)
            assert state["now"] == start + offset, state["now"]
            desks = {a["id"]: a for room in state["rooms"] for a in room["agents"] if a["team"] is not None}
            responses.append(state)
            for sid, project, _, label, _ in cases:
                assert desks[project]["team"] == [sid]
                assert desks[project]["model"] == label
                assert desks[project]["link"] == f"https://claude.ai/code/project/{project}"
                panel = keyed(get, f"agent/{sid}.json", deadline)
                assert (panel["id"], panel["lead"], panel["state"], panel["since"], panel["message"]) == (
                    sid, project, "Working", start, "On it")
                responses.append(panel)

        run.return_value.stdout = "[]"
        clock.return_value = start + 30
        board.refresh()
        state = keyed(get, "state.json", time.monotonic() + 5)
        assert state["now"] == start + 30
        history = lines_of(places.HISTORY)
        assert {row["id"] for row in history} == {sid for sid, *_ in cases}
        published = json.dumps([*responses, state, history])
        assert all(value not in published for value in private)


def test_pending_lead_history():
    from test_refresh_availability import Gate, board, gates, keyed, rooms, studio

    with studio() as (root, _, run, get):
        start = 1700000000
        alpha, beta, own = (make_repo(root, name) for name in ("alpha", "beta", "own"))
        scratch = root / "scratch-workspaces" / "desk"
        rows = []
        for offset, (sid, lead, edited, cwd) in enumerate((
                ("older", "session_01A", alpha, None), ("sibling", "session_01A", None, own),
                ("latest", "session_01A", beta, None), ("desk", "session_01A", None, scratch),
                ("other-source", "session_01B", own, None), ("other", "session_01B", None, scratch))):
            records = [spawned(lead)]
            if edited:
                records.append(call("Edit", "e", file_path=str(edited / "board.py")))
            transcript(root, "-disk", sid, records)
            os.utime(agents.transcript(sid), (start - 10 + offset,) * 2)
            if cwd:
                rows.append({"sessionId": sid, "cwd": str(cwd), "name": sid, "status": "busy",
                             "statusUpdatedAt": start * 1000})
        run.return_value.stdout = json.dumps(rows)
        gate = Gate()
        with mock.patch.object(time, "time", return_value=start) as clock:
            with gates(files={beta / ".git/config": gate}):
                board.refresh()
                assert gate.entered.is_set()
                deadline = time.monotonic() + 5
                state = keyed(get, "state.json", deadline)
                panel = keyed(get, "agent/desk.json", deadline)
                held = rooms(state)
                trusted = "desk" in agents._rooms
                assert agents.transcript("latest") not in agents._places
                assert held["sibling"] == held["other"] == "own"
                assert str(root) not in json.dumps([state, panel])
            clock.return_value += 10
            board.refresh()
            recovered = rooms(keyed(get, "state.json", time.monotonic() + 5))
            run.return_value.stdout = json.dumps([row for row in rows if row["sessionId"] != "desk"])
            clock.return_value += 10
            board.refresh()
        history = [row for row in lines_of(places.HISTORY) if row["id"] == "desk"]
        spans = [(row["project"], row["seconds"], row.get("folder")) for row in history]
        observed = held["desk"], trusted, recovered["desk"], spans
        assert observed == (
            "No project", False, "beta", [("No project", 10, None), ("beta", 10, str(beta))]), observed
        assert "folder" not in history[0]


def test_lead_room_order():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        now = time.time()
        lead = "session_01Order"
        for i, sid in enumerate(("older", "unknown", "latest")):
            transcript(root, "-disk", sid, [spawned(lead)])
            os.utime(agents.transcript(sid), (now - 3 + i,) * 2)
        for candidates, expected in (
                (("alpha", None, "Home folder"), "alpha"), (("alpha", agents.Pending, None), agents.Pending),
                ((agents.Pending, "No project", "beta"), "beta"), ((None, "No project", "Home folder"), None)):
            answers = [value() if value is agents.Pending else value for value in candidates]
            with mock.patch.object(agents, "thread_room", side_effect=answers):
                decision = agents.recent_leads(now)[lead]["room"]
            assert decision == expected, (candidates, decision)
        scratch = "/scratch-workspaces/order"
        with mock.patch.dict(agents._rooms, clear=True):
            assert agents.room("plain", scratch, [], lead, lead_room=decision) == "No project"
            assert agents.room("named", str(root / "own"), [], lead, lead_room=agents.Pending) == "own"
            assert agents.room("tools", scratch, [["tools"]], lead, lead_room=agents.Pending) == "tools"
            assert agents.room("named", scratch, [], lead, lead_room=agents.Pending) == "own"


def _derived_row(root, sid, cwd):
    (root / "sessions" / f"{sid}.json").write_text(json.dumps({"sessionId": sid, "nameSource": "derived"}))
    return {"sessionId": sid, "cwd": str(cwd), "status": "busy", "pid": 1}


def _desks(state):
    return {agent["id"]: agent for room in state["rooms"] for agent in room["agents"]}


@contextmanager
def _recent_poll_root(rows):
    with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
        for cache in (agents._names, leads._leads, leads.lead_names, agents._rooms, agents._places):
            stack.enter_context(mock.patch.dict(cache, clear=True))
        stack.enter_context(mock.patch.multiple(agents, listing=lambda: rows, codex_installed=lambda: False,
                                               plan=lambda now: None, tokens=lambda now: None))
        yield use_root(tmp)


def _detail_across_refresh(project):
    rows = []
    with mock.patch.object(agents, "_lookup", None), _recent_poll_root(rows) as root, \
            mock.patch.object(server, "shared", {"state": {}, "previous": None}), \
            mock.patch.object(agents, "tokens", return_value=None):
        rows.append(_derived_row(root, "live", make_repo(root, "app")))
        transcript(root, "original", "live", [spawned("session_A"), named("Atlas", "chan_A")])
        live = agents.transcript("live")
        old = int(time.time()) - agents.LEAD_SECONDS - 10
        os.utime(live, (old, old))
        server.KEY_FILE.write_text("invented-key")
        with mock.patch.object(server, "Server", side_effect=lambda addr, handler: handler):
            handler = server.make_server("127.0.0.1", 0)

        def get(path):
            request = mock.Mock(path=f"/invented-key/{path}", wfile=io.BytesIO())
            handler.do_GET(request)
            request.send_response.assert_called_once_with(200)
            return json.loads(request.wfile.getvalue())

        def refresh():
            previous = agents._lookup
            with mock.patch.object(agents, "transcript", return_value=live):
                server.refresh()
            state = get("state.json")
            assert "error" not in state and agents._lookup is not previous, state
            return _desks(state)

        def check_atlas(desks):
            name = desks["chan_A"]["model"]
            assert name == "Atlas", name
            assert agents._lookup[0].leads == {"chan_A": "Atlas"}

        def caches():
            return agents._names.copy(), leads._leads.copy(), leads.lead_names.copy()

        check_atlas(refresh())
        warm = caches()
        assert set(warm[0]) == set(warm[1]) == {live} and warm[2] == {"chan_A": "Atlas"}
        transcript(root, "alternate", "live", [spawned("session_B"), named("Lotus", project), text("Alternate reply")])
        alternate = live.parent.parent / "alternate" / "live.jsonl"
        os.utime(alternate, (old + 1, old + 1))
        parsed, release = threading.Event(), threading.Event()
        project_of = leads._project_of

        def pause(rec):
            found = project_of(rec)
            if found and found[0] == "Lotus":
                parsed.set()
                assert release.wait(5)
            return found

        def panel():
            detail = get("agent/live.json")
            assert (detail["lead"], detail["message"], detail["name"]) == (
                project, "Alternate reply", "Fix the export button."), detail

        with mock.patch.object(leads, "_project_of", pause), ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(panel)
            try:
                assert parsed.wait(5)
                check_atlas(refresh())
                assert caches() == warm
            finally:
                release.set()
            future.result(timeout=5)

        after = caches()
        check_atlas(_desks(get("state.json")))
        if project == "chan_A":
            check_atlas(refresh())  # A late label write first reaches the desk on this poll.
            assert caches() == warm
        assert after[1] == warm[1], ("alternate observation", alternate in after[1])
        assert after[0] == warm[0], ("alternate first request", alternate in after[0])
        assert after[2] == warm[2], after[2]
        panel()
        assert caches() == warm, ("alternate first request", alternate in agents._names)
        if project != "chan_A":
            check_atlas(refresh())
            assert caches() == warm
        rows.clear()
        assert not refresh()
        assert caches() == ({}, {}, {})


def test_detail_does_not_rename_project():
    _detail_across_refresh("chan_A")


def test_detail_does_not_cache_alternate():
    _detail_across_refresh("chan_B")


def _recent_sibling_frames(replacement):
    rows, frames = [], []
    with _recent_poll_root(rows) as root:
        cwd = make_repo(root, "app")
        now = int(time.time())
        logs = [("ended", "Orchid", "chan_A"), ("live", "Atlas", "chan_A")]
        if replacement:
            logs.append(("newer", "Atlas", "chan_B"))
        for i, (sid, label, project) in enumerate(logs):
            rows.append(_derived_row(root, sid, cwd))
            transcript(root, "-disk", sid, [spawned("session_A"), named(label, project)])
            stamp = now - 100 + i
            os.utime(agents.transcript(sid), (stamp, stamp))
        for poll in range(4):
            if poll == 1:
                del rows[0]
            state, lookup = agents.build_snapshot()
            agents.publish(lookup)
            frames.append((leads.lead_names["chan_A"], lookup[0].leads, _desks(state), state["home"]))
    return frames


def test_recent_sibling_label():
    frames = _recent_sibling_frames(replacement=False)
    labels = [(name, sampled["chan_A"], desks["chan_A"]["model"]) for name, sampled, desks, _ in frames]
    assert labels == [("Atlas",) * 3] * 4, labels
    assert all(desks["chan_A"]["team"] == ["live"] for _, _, desks, _ in frames[1:])


def test_recent_sibling_replacement():
    frames = _recent_sibling_frames(replacement=True)
    visible = ["live" in desks for _, _, desks, _ in frames]
    assert visible == [False] * 4, visible
    for _, _, desks, home in frames:
        assert set(desks) == {"newer", "chan_B"}, set(desks)
        assert not {"ended", "live"} & {agent["id"] for agent in home}, home


def test_recent_lead_reads():
    with _recent_poll_root([]) as root:
        for i in range(70):
            records = [spawned("session_A"), named("Atlas", "chan_A")] if i else [user("Check the printer.")]
            transcript(root, "-disk", f"ended{i}", records)
        paths = {agents.transcript(f"ended{i}") for i in range(70)}
        counts = []
        with mock.patch.object(leads, "open", wraps=open, create=True) as opened:
            for poll in range(3):
                agents.snapshot()
                counts.append(opened.call_count)
                if poll == 0:
                    assert {call.args[0] for call in opened.call_args_list} == paths
                opened.reset_mock()
        assert counts == [70, 0, 0], counts


def test_prune_listed_names():
    from test_refresh_availability import studio

    with studio() as (root, _, run, _):
        run.return_value.stdout = json.dumps([_derived_row(root, "live", make_repo(root, "app"))])
        transcript(root, "-disk", "live", [spawned("session_A"), named("Orchid", "chan_A")])
        agents.snapshot()
        path = agents.transcript("live")
        name, observation = agents._names[path], leads._leads[path]
        for i in range(2048):
            obsolete, key = path.with_name(f"old{i}.jsonl"), f"chan_X{i}"
            agents._names[obsolete] = (1, "Old", True)
            leads._leads[obsolete] = (1, key, True, ("Old", key, "Old"))
            leads.lead_names[key] = "Old"
        assert len(agents._names) == len(leads._leads) == len(leads.lead_names) == 2049

        agents.snapshot()
        assert agents._names == {path: name}, ("first requests", len(agents._names))
        assert leads._leads == {path: observation}, ("observations", len(leads._leads))
        assert leads.lead_names == {"chan_A": "Orchid"}, ("labels", len(leads.lead_names))
        assert agents._names[path] is name and leads._leads[path] is observation
        assert agents._leads is leads._leads and agents.lead_names is leads.lead_names


def test_listing_controls_pruning():
    from test_refresh_availability import log, studio

    with studio() as (root, home, run, _):
        cwd = make_repo(root, "app")
        run.return_value.stdout = json.dumps([_derived_row(root, "live", cwd)])
        transcript(root, "-disk", "live", [spawned("session_A"), named("Orchid", "chan_A")])
        agents.snapshot()
        live = agents.transcript("live")
        observation = leads._leads[live]
        stale = root / "stale.jsonl"
        agents._names[stale] = (1, "Old", True)
        leads._leads[stale] = (1, "chan_Old", True, ("Old", "chan_Old", "Old"))
        leads.lead_names["chan_Old"] = "Old"
        caches = agents._names, leads._leads, leads.lead_names
        saved = tuple(cache.copy() for cache in caches)
        log(home, "desk", cwd)

        for error in (agents.Pending, agents._ProjectsBlocked):
            with mock.patch.object(agents, "listing", side_effect=error):
                state = agents.snapshot()
            assert state["claudePending"] is True
            assert set(_desks(state)) == {"live", "chan_A", "desk"}
            assert caches == saved

        failed = subprocess.CalledProcessError(1, "claude")
        run.side_effect = failed
        try:
            agents.snapshot()
        except subprocess.CalledProcessError as error:
            assert error is failed
        else:
            raise AssertionError("the listing command failure must propagate")
        finally:
            run.side_effect = None
        assert caches == saved

        with mock.patch.object(agents, "listing", return_value=None):
            state = agents.snapshot()
        assert set(_desks(state)) == {"desk"} and "claudePending" not in state
        assert caches == saved

        run.return_value.stdout = "[]"
        assert set(_desks(agents.snapshot())) == {"desk"}
        assert not agents._names and leads._leads == {live: observation}
        assert leads._leads[live] is observation and leads.lead_names == {"chan_A": "Orchid"}

        old = int(time.time()) - agents.LEAD_SECONDS - 1
        os.utime(live, (old, old))
        assert set(_desks(agents.snapshot())) == {"desk"}
        assert not any(caches), tuple(map(len, caches))


def test_warm_project_survives():
    from test_refresh_availability import studio

    with studio() as (root, _, run, _):
        cwd = make_repo(root, "app")
        rows = [_derived_row(root, sid, cwd) for sid in ("departed", "live")]
        now = time.time()
        for sid, label, stamp in (("live", "Atlas", now - 2), ("departed", "Orchid", now - 1)):
            transcript(root, "-disk", sid, [spawned("session_A"), named(label, "chan_A")])
            os.utime(agents.transcript(sid), (stamp, stamp))
        run.return_value.stdout = json.dumps(rows)
        assert _desks(agents.snapshot())["chan_A"]["model"] == "Orchid"
        live = agents.transcript("live")
        observation = leads._leads[live]
        agents.transcript("departed").unlink()
        run.return_value.stdout = json.dumps(rows[1:])

        with mock.patch.object(leads, "open", side_effect=AssertionError, create=True):
            for _ in range(2):
                state, lookup = agents.build_snapshot()
                agents.publish(lookup)
                assert set(agents._names) == set(leads._leads) == {live}
                assert leads._leads[live] is observation
                assert lookup[0].leads == leads.lead_names == {"chan_A": "Orchid"}
                desks = _desks(state)
                assert desks["chan_A"]["model"] == "Orchid" and desks["chan_A"]["team"] == ["live"]


def test_ended_room_before_pruning():
    from test_refresh_availability import studio

    with studio() as (root, _, run, _), mock.patch("os.path.ismount", lambda p: p == "/Volumes/Disk"):
        app = make_repo(root, "pals")
        transcript(root, "-disk", "ended", [
            spawned("session_A"), named("Orchid", "chan_A"), call("Edit", "e1", file_path=str(app / "board.py"))])
        ended = agents.transcript("ended")
        run.return_value.stdout = json.dumps([_derived_row(root, "ended", "/Volumes/Disk")])
        assert agents.snapshot()["rooms"][0]["project"] == "pals"
        assert ended in agents._names and ended in leads._leads
        observation = leads._leads[ended]
        assert agents._places[ended][1] == "pals"

        transcript(root, "-disk", "live", [spawned("session_A"), named("Orchid", "chan_A")])
        run.return_value.stdout = json.dumps([_derived_row(root, "live", "/Volumes/Disk")])
        state = agents.snapshot()
        assert [room["project"] for room in state["rooms"]] == ["pals"]
        desks = _desks(state)
        assert set(desks) == {"live", "chan_A"}
        assert desks["chan_A"]["team"] == ["live"] and desks["chan_A"]["model"] == "Orchid"
        assert ended not in agents._names and leads._leads.get(ended) is observation
        assert agents._places[ended][1] == "pals"


def test_name_cache_relisting():
    from test_refresh_availability import studio

    with studio() as (root, _, run, _):
        cwd = make_repo(root, "app")
        row = _derived_row(root, "live", cwd)
        run.return_value.stdout = json.dumps([row])
        records = [spawned("session_A"), named("Orchid", "chan_A")]
        transcript(root, "-disk", "live", records)
        desk = _desks(agents.snapshot())["live"]
        assert (desk["name"], desk["lead"]) == ("Fix the export button.", "chan_A")
        live = agents.transcript("live")
        original, mtime = live.read_bytes(), live.stat().st_mtime
        live.unlink()
        assert not _desks(agents.snapshot())
        assert agents.detail("live") is None
        assert not agents._names and not leads._leads and not leads.lead_names

        live.write_bytes(original)
        desks = _desks(agents.snapshot())
        assert desks["live"]["name"] == "Fix the export button." and desks["chan_A"]["model"] == "Orchid"
        assert live in agents._names and live in leads._leads
        live.unlink()
        assert not _desks(agents.snapshot())
        assert not agents._names and not leads._leads and not leads.lead_names

        relay = spawned("session_B")
        note = relay["message"]["content"][0]
        note["text"] = note["text"].replace("Fix the export button.", "Repair the print menu.")
        transcript(root, "-disk", "live", [relay, named("Lotus", "chan_B")])
        os.utime(live, (mtime + 2, mtime + 2))
        desks = _desks(agents.snapshot())
        assert (desks["live"]["name"], desks["live"]["lead"]) == ("Repair the print menu.", "chan_B")
        assert desks["chan_B"]["model"] == "Lotus"

        old = mtime - agents.LEAD_SECONDS - 1
        os.utime(live, (old, old))
        run.return_value.stdout = json.dumps([_derived_row(root, "empty", cwd)])
        transcript(root, "-disk", "empty", [])
        empty = agents.transcript("empty")
        desks = _desks(agents.snapshot())
        assert set(desks) == {"empty"} and desks["empty"]["lead"] is None
        assert set(agents._names) == set(leads._leads) == {empty}
        assert leads._leads[empty] == (0, None, False, None)
        with empty.open("a") as stream:
            for record in records:
                stream.write(compact(record) + "\n")
        desks = _desks(agents.snapshot())
        assert (desks["empty"]["name"], desks["empty"]["lead"]) == ("Fix the export button.", "chan_A")
        assert desks["chan_A"]["model"] == "Orchid"


def test_prune_listed_replacement():
    from test_refresh_availability import studio

    with studio() as (root, _, run, _):
        cwd = make_repo(root, "app")
        rows, paths = [], set()
        for sid, project, stamp in (("old", "chan_A", 10), ("new", "chan_B", 20)):
            rows.append(_derived_row(root, sid, cwd))
            transcript(root, "-disk", sid, [spawned("session_A"), named("Orchid", project)])
            path = agents.transcript(sid)
            os.utime(path, (stamp, stamp))
            paths.add(path)
        run.return_value.stdout = json.dumps(rows)
        lock = getattr(leads, "_lead_lock", None)
        assert lock is not None, "writes and sweep need the same lock"
        entries = []

        @contextmanager
        def observed_lock():
            with lock:
                yield
                entries.append((set(leads._leads), leads.lead_names.copy()))

        stack = ExitStack()
        observed = mock.MagicMock()
        observed.__enter__.side_effect = lambda: stack.enter_context(observed_lock())
        observed.__exit__.side_effect = stack.__exit__
        with mock.patch.object(leads, "_lead_lock", observed):
            for minimum in (3, 1):
                entries.clear()
                desks = _desks(agents.snapshot())
                assert set(desks) == {"new", "chan_B"} and desks["chan_B"]["team"] == ["new"]
                assert set(leads._leads) == paths
                assert leads.lead_names == {"chan_A": "Orchid", "chan_B": "Orchid"}
                assert len(entries) >= minimum, entries
                assert entries[-1] == (paths, {"chan_A": "Orchid", "chan_B": "Orchid"})
                if minimum == 3:
                    assert entries[0] == ({agents.transcript("old")}, {"chan_A": "Orchid"})
                    assert entries[1] == entries[-1]
