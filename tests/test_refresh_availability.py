"""Login refresh with invented data and independently gated filesystem reads."""
import contextlib
import copy
import http.client
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest import mock

import agents
import server as board
import places
import test_agents
import test_codex
import test_helpers


@contextlib.contextmanager
def studio():
    with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
        root = Path(tmp).resolve()
        stack.enter_context(mock.patch.multiple(agents, **{
            name: copy.copy(getattr(agents, name)) for name in (
                "PROJECTS", "SESSIONS", "DATA", "HOME", "claude", "HISTORY", "_lookup")
        }))
        for name in ("_labels", "_known", "_loaded", "_rooms", "_digests", "_places",
                     "_usage", "_followed", "_counted", "_leads", "lead_names", "_names"):
            cache = getattr(agents, name)
            saved = cache.copy()
            cache.clear()
            if isinstance(cache, list):
                stack.callback(cache.extend, saved)
            else:
                stack.callback(cache.update, saved)
            stack.callback(cache.clear)
            if isinstance(cache, list):
                cache.append(False)
        stack.enter_context(mock.patch.multiple(places, HISTORY=places.HISTORY))
        stack.enter_context(mock.patch.multiple(board, WEB=board.WEB, KEY_FILE=board.KEY_FILE,
                                               source=agents, shared={"state": {
                                                   "now": None, "rooms": [], "home": [], "today": None,
                                                   "tokens": None, "plan": None}, "previous": None}))
        test_agents.use_root(root)
        stack.enter_context(mock.patch.object(agents, "PLAN", root / "plan.json"))
        stack.enter_context(mock.patch.object(agents, "listing", test_agents.LISTING))
        home = stack.enter_context(test_codex.codex_home(root))
        stack.enter_context(mock.patch.object(test_codex, "BASE", int(time.time()) - 10))
        run = stack.enter_context(mock.patch.object(agents.subprocess, "run",
                                                    return_value=SimpleNamespace(stdout="[]")))
        key = "invented-key"
        board.KEY_FILE.write_text(key)
        with board.make_server("127.0.0.1", 0) as server:
            listener = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .01})
            listener.start()

            def get(path, deadline, key=key):
                remaining = deadline - time.monotonic()
                assert remaining > 0, "keyed reply exceeded the refresh deadline"
                conn = http.client.HTTPConnection(*server.server_address, timeout=remaining)
                try:
                    conn.request("GET", f"/{key}/{path}")
                    response = conn.getresponse()
                    return response.status, response.read()
                finally:
                    conn.close()

            try:
                yield root, home, run, get
            finally:
                server.shutdown()
                listener.join(2)
                assert not listener.is_alive()


def log(home, sid, cwd, message="Ready"):
    return test_codex.write_log(home, sid, [
        test_codex.rec("turn_context", 1, cwd=str(cwd), model="gpt-6"),
        test_codex.ev("task_complete", 2, last_agent_message=message),
    ], mtime=test_codex.BASE + 2)


class Gate:
    def __init__(self):
        self.entered, self.release, self.returned = (threading.Event() for _ in range(3))
        self.threads = []

    def hold(self):
        self.threads.append(threading.current_thread())
        self.entered.set()
        try:
            assert self.release.wait(15), "fixture gate watchdog expired"
        finally:
            self.returned.set()

    def finish(self):
        self.release.set()
        for worker in self.threads:
            worker.join(3)
            assert not worker.is_alive()


@contextlib.contextmanager
def gates(directory=None, files=None):
    listdir, read_text = os.listdir, Path.read_text
    files = files or {}

    def listing(path):
        if directory and path == agents.PROJECTS:
            directory.hold()
        return listdir(path)

    def read(path, *args, **kwargs):
        if path in files:
            files[path].hold()
        return read_text(path, *args, **kwargs)

    with mock.patch.object(os, "listdir", listing), mock.patch.object(Path, "read_text", read):
        try:
            yield
        finally:
            if directory:
                directory.finish()
            for gate in files.values():
                gate.finish()


@contextlib.contextmanager
def refreshing(*held):
    start = time.monotonic()
    thread = threading.Thread(target=board.refresh)
    thread.start()
    try:
        for gate in held:
            assert gate.entered.wait(max(0, start + 5 - time.monotonic())), "filesystem gate was not reached"
        yield start + 5
    finally:
        for gate in held:
            gate.release.set()
        thread.join(5)
        assert not thread.is_alive()


def keyed(get, path, deadline):
    status, payload = get(path, deadline)
    assert status == 200
    return json.loads(payload)


def first_state(get, deadline):
    while time.monotonic() < deadline:
        state = keyed(get, "state.json", deadline)
        if state["now"] is not None:
            return state
        time.sleep(.01)
    raise AssertionError("no usable state before the refresh deadline")


def rooms(state):
    return {agent["id"]: room["project"] for room in state["rooms"] for agent in room["agents"]}


def test_directory_wait():
    with studio() as (root, home, run, get):
        log(home, "desk", test_agents.make_repo(root, "garden"))
        gate = Gate()
        with gates(directory=gate), refreshing(gate) as deadline:
            state = first_state(get, deadline)
            assert set(rooms(state)) == {"desk"}
            assert keyed(get, "agent/desk.json", deadline)["message"] == "Ready"
            assert get("state.json", deadline, "wrong-key")[0] == 404
            assert time.monotonic() <= deadline and not gate.release.is_set()
            run.assert_not_called()
            assert state["claudePending"] is True


def test_git_waits():
    for field in ("pointer", "origin", "combined"):
        with studio() as (root, home, run, get):
            main = test_agents.make_repo(root, "main")
            tree = test_agents.make_repo(root, "tree", main)
            log(home, "desk", tree)
            log(home, "other", test_agents.make_repo(root, "garden"))
            files = {tree / ".git": Gate()} if field != "origin" else {}
            if field == "combined":
                clone = test_agents.make_repo(root, "clone")
                log(home, "third", clone)
                files[clone / ".git/config"] = Gate()
            if field == "origin":
                files[main / ".git/config"] = Gate()
            directory = Gate() if field == "combined" else None
            held = ([directory] if directory else []) + list(files.values())
            with gates(directory, files), refreshing(*held) as deadline:
                state = first_state(get, deadline)
                assert rooms(state)["desk"] == "No project" and rooms(state)["other"] == "garden"
                assert keyed(get, "agent/desk.json", deadline)["message"] == "Ready"
                assert all(not gate.release.is_set() for gate in held)
                if directory:
                    run.assert_not_called()
            board.refresh()
            state = keyed(get, "state.json", time.monotonic() + 5)
            assert rooms(state)["desk"] == "main"


def claude_log(root, run, cwd, records, sid="claude-desk", status="busy"):
    rows = json.loads(run.return_value.stdout)
    rows.append({"sessionId": sid, "cwd": str(cwd), "status": status, "pid": 1})
    run.return_value.stdout = json.dumps(rows)
    test_agents.transcript(root, "invented", sid, records)
    return agents.PROJECTS / "invented" / (sid + ".jsonl")


def tool_path(path):
    return test_agents.call("Read", "one", file_path=str(path))


def test_uncached_panel():
    with studio() as (root, home, run, get):
        cwd = test_agents.make_repo(root, "base")
        tool = test_agents.make_repo(root, "tools")
        path = claude_log(root, run, cwd, [tool_path(tool), test_agents.text("Earlier")])
        log(home, "desk", cwd)
        gate = Gate()
        with mock.patch.object(agents, "recent_projects", wraps=agents.recent_projects) as lookup:
            with gates(files={tool / ".git/config": gate}), refreshing(gate) as deadline:
                first_state(get, deadline)
                assert path not in agents._digests
                calls = lookup.call_count
                with path.open("a") as out:
                    out.write(test_agents.compact(test_agents.text("Fresh")) + "\n")
                assert keyed(get, "agent/claude-desk.json", deadline)["message"] == "Fresh"
                assert lookup.call_count == calls and path not in agents._digests
                assert not gate.release.is_set()
        board.refresh()
        assert agents._cached(path)["projects"] == [["tools"]]
        assert agents.digest(path)["projects"] == [["tools"]]


def test_history_neighbour():
    with studio() as (root, home, run, get):
        old = test_agents.make_repo(root / "old", "orchard")
        new = test_agents.make_repo(root / "new", "orchard")
        garden = test_agents.make_repo(root, "garden")
        agents.HISTORY.write_text(json.dumps({"folder": str(old), "project": "orchard"}) + "\n")
        test_codex.write_log(home, "desk", [
            test_codex.ev("task_started", 0),
            test_codex.rec("turn_context", 1, cwd=str(garden), model="gpt-6"),
            test_codex.asked("Tend the garden."),
        ], mtime=test_codex.BASE + 2)
        log(home, "other", new)
        gate = Gate()
        with gates(files={old / ".git/config": gate}):
            start = time.monotonic()
            thread = threading.Thread(target=board.refresh)
            thread.start()
            try:
                assert gate.entered.wait(2)
                state = first_state(get, start + 5)
                assert rooms(state) == {"desk": "garden", "other": "new/orchard"}
                assert keyed(get, "agent/other.json", start + 5)["message"] == "Ready"
                thread.join(2)
                assert not thread.is_alive()
                log(home, "desk", garden)
                board.refresh()
                lines = [row for row in test_agents.lines_of(agents.HISTORY) if row.get("id") == "desk"]
                assert len(lines) == 1 and lines[0]["project"] == "garden" and "folder" not in lines[0]
                assert not agents._loaded[0] and not agents._labels and not agents._known
                assert not agents._rooms and not agents._places and not agents._digests
            finally:
                gate.release.set()
                thread.join(5)
                assert not thread.is_alive()
        assert not agents._loaded[0] and not agents._labels
        board.refresh()
        assert agents._labels["orchard"] == str(old)
        assert rooms(board.shared["state"]) == rooms(state)


def test_history_named_rooms():
    for registered in (True, False):
        with studio() as (root, home, _, get):
            start = test_codex.BASE
            names = {"alpha": "No project", "beta": "Home folder"} if registered else {"gamma": "No project"}
            logs, expected = [], []
            for sid, name in names.items():
                cwd = test_agents.make_repo(root, name) if registered else home
                logs.append(test_codex.write_log(home, sid, [
                    test_codex.ev("task_started", 0),
                    test_codex.rec("turn_context", 1, cwd=str(cwd), model="gpt-6"),
                    test_codex.asked("Review the draft.", 1),
                ], mtime=start + 2))
                expected.append((sid, name, 20, str(cwd) if registered else None))

            with mock.patch.object(time, "time", return_value=start + 10) as clock:
                board.refresh()
                deadline = time.monotonic() + 5
                state = keyed(get, "state.json", deadline)
                assert rooms(state) == names
                replies = [state]
                for room in state["rooms"]:
                    desk, = room["agents"]
                    assert (desk["state"], desk["since"]) == ("Working", start)
                    detail = keyed(get, f"agent/{desk['id']}.json", deadline)
                    assert detail["id"] == desk["id"]
                    replies.append(detail)
                for _, name, _, folder in expected:
                    assert agents._labels.get(name) == folder
                for path in logs:
                    path.unlink()
                clock.return_value = start + 20
                board.refresh()
                replies.append(keyed(get, "state.json", time.monotonic() + 5))
                payload = json.dumps(replies)
                assert root.name not in payload and '"folder"' not in payload and '"previous_folders"' not in payload

            rows = test_agents.lines_of(agents.HISTORY)
            actual = sorted((r["id"], r["project"], r["seconds"], r.get("folder")) for r in rows)
            assert actual == sorted(expected), actual
            if not registered:
                assert "folder" not in rows[0]


def test_history_recovery():
    import io

    for fail_recap in (False, True):
        err = io.StringIO()
        with studio() as (root, home, _, get), contextlib.redirect_stderr(err):
            start = test_codex.BASE
            orchard = test_agents.make_repo(root / "old", "orchard")
            alpha = test_agents.make_repo(root / "alpha", "garden")
            beta = test_agents.make_repo(root / "beta", "garden")
            agents.HISTORY.write_text(json.dumps({"folder": str(orchard), "project": "orchard"}) + "\n")

            def working_log(sid, cwd, offset):
                return test_codex.write_log(home, sid, [
                    test_codex.ev("task_started", offset),
                    test_codex.rec("turn_context", offset + 1, cwd=str(cwd), model="gpt-6"),
                    test_codex.asked("Tend the garden.", offset + 1),
                ], mtime=start + offset + 2)

            def check_page(sid=None, error=None):
                deadline = time.monotonic() + 5
                state = keyed(get, "state.json", deadline)
                assert rooms(state) == ({sid: "garden"} if sid else {})
                assert state.get("error") == error
                replies = [state]
                for desk in ("alpha", "beta"):
                    route = f"agent/{desk}.json"
                    if desk == sid:
                        replies.append(keyed(get, route, deadline))
                    else:
                        assert get(route, deadline)[0] == 404
                payload = json.dumps(replies)
                assert '"folder"' not in payload and '"previous_folders"' not in payload
                assert root.name not in payload
                return state

            alpha_log = working_log("alpha", alpha, 0)
            gate = Gate()
            with mock.patch.object(time, "time", return_value=start + 10) as clock:
                with gates(files={orchard / ".git/config": gate}):
                    board.refresh()
                    assert gate.entered.is_set() and not gate.release.is_set()
                    state = check_page("alpha")
                    assert rooms(state) == {"alpha": "garden"} and not agents._labels
                    desk, = state["rooms"][0]["agents"]
                    assert (desk["state"], desk["since"]) == ("Working", start)
                    alpha_folders = board.shared.get("previous_folders")

                alpha_log.unlink()
                beta_log = working_log("beta", beta, 10)
                clock.return_value = start + 20
                with mock.patch.object(agents, "recap", wraps=agents.recap,
                                       side_effect=RuntimeError("recap failed") if fail_recap else None), \
                        mock.patch.object(agents, "record", wraps=agents.record) as record:
                    board.refresh()
                assert agents._labels["garden"] == str(beta)
                rows = [row for row in test_agents.lines_of(agents.HISTORY) if "id" in row]
                first, = rows
                assert (first["id"], first["project"], first["seconds"]) == ("alpha", "garden", 20)
                assert "folder" not in first, f"alpha's provisional history points to beta: {first['folder'] == str(beta)}"
                if fail_recap:
                    record.assert_called_once()
                    assert board.shared["previous"] is record.call_args.args[2]
                    assert rooms(board.shared["previous"]) == {"beta": "garden"}
                    check_page("alpha", board.UNREADABLE)
                else:
                    check_page("beta")
                beta_folders = board.shared["previous_folders"]

                beta_log.unlink()
                clock.return_value = start + 30
                board.refresh()
                first_after, second = [row for row in test_agents.lines_of(agents.HISTORY) if "id" in row]
                assert first_after == first
                assert (second["id"], second["seconds"], second.get("folder")) == ("beta", 20, str(beta)), second
                assert alpha_folders == {}
                assert beta_folders == {"garden": str(beta)}
                check_page()
                assert root.name not in err.getvalue()


def test_late_reads():
    with studio() as (root, home, run, get):
        old = test_agents.make_repo(root, "old")
        new = test_agents.make_repo(root, "new")
        path = log(home, "desk", old)
        directory, origin = Gate(), Gate()
        with gates(directory, {old / ".git/config": origin}):
            start = time.monotonic()
            thread = threading.Thread(target=board.refresh)
            thread.start()
            try:
                assert directory.entered.wait(2) and origin.entered.wait(3)
                assert rooms(first_state(get, start + 5)) == {"desk": "No project"}
                thread.join(2)
                assert not thread.is_alive()
                for reply in ("Second", "Third"):
                    log(home, "desk", new, reply)
                    log(home, "new", new)
                    board.refresh()
                    assert rooms(board.shared["state"]) == {"desk": "new", "new": "new"}
                    assert keyed(get, "agent/desk.json", time.monotonic() + 2)["message"] == reply
                assert len(directory.threads) == len(origin.threads) == 1
                extra = [test_agents.make_repo(root, name) for name in ("left", "right")]
                for folder in extra:
                    log(home, folder.name, folder)
                extra_gates = {folder / ".git/config": Gate() for folder in extra}
                with gates(files=extra_gates):
                    board.refresh()
                    assert all(gate.entered.is_set() for gate in extra_gates.values())
                    assert len(places._reads.live) == 3 and len(agents._discovery_reads.live) == 1
                    assert all(worker.is_alive() and worker.daemon
                               for gate in [directory, origin, *extra_gates.values()] for worker in gate.threads)
                    for i in range(12):
                        folder = test_agents.make_repo(root, f"extra-{i}")
                        log(home, f"extra-{i}", folder)
                    board.refresh()
                    saturated = rooms(board.shared["state"])
                    assert len(saturated) == 16 and set(saturated.values()) == {"No project"}
                    assert keyed(get, "agent/desk.json", time.monotonic() + 2)["message"] == "Third"
                    assert len(places._reads.live) == 3 and len(agents._discovery_reads.live) == 1
                    assert all(len(gate.threads) == 1 for gate in extra_gates.values())
                    for sid in set(saturated) - {"desk", "new"}:
                        next(home.rglob(f"*T10-00-00-{sid}.jsonl")).unlink()
                before = copy.deepcopy((board.shared, agents._labels, agents._known, agents._rooms,
                                        agents._counted, test_agents.lines_of(agents.HISTORY)))
                directory.finish()
                origin.finish()
                assert before == (board.shared, agents._labels, agents._known, agents._rooms,
                                  agents._counted, test_agents.lines_of(agents.HISTORY))
            finally:
                directory.release.set()
                origin.release.set()
                thread.join(5)
        path.unlink()
        board.refresh()
        assert rooms(board.shared["state"]) == {"new": "new"}
        assert "claudePending" not in board.shared["state"]
        assert "old" not in agents._labels


def test_join_expiry():
    h = test_helpers
    for advance in ("seating", "recap", "tokens"):
        with studio(), h.mixed() as f:
            f.save((h.CP, h.XC), age=120)
            child, parent = h.sid(h.XC), h.sid(h.CP)
            owner, name = (agents, "project") if advance == "seating" else (agents, advance)
            original = getattr(owner, name)

            def cross(*args, **kwargs):
                agents.time.time.return_value = h.NOW + 1
                return original(*args, **kwargs)

            with mock.patch.object(owner, name, side_effect=cross), mock.patch.object(agents, "record", wraps=agents.record) as record:
                board.refresh()
                desks = h.desks(board.shared["state"])
                attached = advance != "seating"
                assert (child in [a["id"] for a in desks[parent]["subagents"]]) == attached, advance
                assert (agents.detail(child) is None) == attached
                assert (child in [a["id"] for a in agents.detail(parent)["subagents"]]) == attached
                assert (child in h.desks(record.call_args.args[2])) != attached
                board.refresh()
                assert agents.detail(child) is not None
                assert child not in [a["id"] for a in agents.detail(parent)["subagents"]]


def test_recovery_sound():
    node = shutil.which("node")
    if not node:
        playwright = importlib.util.find_spec("playwright")
        if playwright and playwright.origin:
            bundled = Path(playwright.origin).parent / "driver/node"
            if bundled.is_file():
                node = str(bundled)
    if not node:
        return
    source = (Path(__file__).resolve().parents[1] / "web/studio.js").read_text()
    refresh = source[source.index("let busy = false"):source.index("addEventListener('resize', render);")]
    script = """
const assert = require('node:assert/strict');
const document = {hidden: false}, art = {isRobot: (family) => family.startsWith('codex')};
const TV = true, FINISHED = 'done', lost = {};
const $ = () => lost, render = () => {}, direct = () => {}, labels = () => {};
const withLeavers = (next) => next;
let data, next, waitingBefore, doneBefore, clockSkew, seen, openId;
const alerts = [], spotlights = [];
const chime = (kind = 'waiting') => alerts.push(kind), spotlight = (id) => spotlights.push(id);
const everyone = () => data.rooms.flatMap((r) => r.agents);
const queue = () => everyone().filter((a) => a.state === 'Needs you');
const get = async () => ({ok: true, json: async () => next});
const send = async (codex = {}, claude = [], extra = {}) => {
  next = {now: 1, rooms: [{agents: [{id: 'desk', family: 'codex-sol', ...codex}, ...claude]}], ...extra};
  await refresh();
};
""" + refresh + """
(async () => {
  for (const empty of [false, true]) for (const kind of [null, 'waiting', 'done']) {
    for (const flag of [{}, {claudePending: false}, {claudePending: 'false'}, {claudePending: 1}]) {
      waitingBefore = doneBefore = null;
      alerts.length = spotlights.length = 0;
      await send({}, [], {claudePending: true});
      await send({}, [], {claudePending: true});
      if (empty) await send();
      const codex = kind === 'waiting' ? {state: 'Needs you'} : {done: kind === 'done'};
      const returning = [{id: 'finished', family: 'opus', done: true},
                         {id: 'waiting', family: 'sonnet', state: 'Needs you'}];
      await send(codex, returning, flag);
      assert.equal(claudeReturning, false, JSON.stringify(flag));
      await send(codex, returning);
      assert.deepEqual(alerts, kind ? [kind] : []);
      assert.deepEqual(spotlights, kind ? ['desk'] : []);
      await send(codex, [{id: 'finished', family: 'opus'}]);
      await send(codex, [{id: 'finished', family: 'opus', done: true}]);
      assert.deepEqual(alerts.slice(-1), ['done']);
      assert.deepEqual(spotlights.slice(-1), ['finished']);
      await send({}, [], flag);
      assert.equal(claudeReturning, false);
      await send({}, [{id: 'waiting', family: 'sonnet', state: 'Needs you'}], flag);
      assert.deepEqual(alerts, [...(kind ? [kind] : []), 'done', 'waiting']);
      assert.deepEqual(spotlights.slice(-1), ['waiting']);
    }
  }
})().catch((error) => { console.error(error); process.exitCode = 1; });
"""
    result = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr


def partial_state():
    with studio() as (root, home, run, get):
        log(home, "desk", test_agents.make_repo(root, "garden"))
        with mock.patch.object(agents, "listing", side_effect=agents.Pending):
            board.refresh()
        return keyed(get, "state.json", time.monotonic() + 2)


def test_host_controls():
    import io

    for mode in ("claude", "codex", "mixed", "empty", "no-command", "no-tools",
                 "absent", "blocked", "cold-pending"):
        with studio() as (root, home, run, get), contextlib.ExitStack() as stack:
            cwd = test_agents.make_repo(root, "garden")
            claude = mode in ("claude", "mixed")
            codex = mode in ("codex", "mixed", "no-command", "absent")
            if claude:
                claude_log(root, run, cwd, [test_agents.text("Ready")])
            if codex:
                log(home, "desk", cwd)
            if mode in ("no-command", "no-tools"):
                stack.enter_context(mock.patch.object(agents, "claude", return_value=None))
                if mode == "no-tools":
                    os.rmdir(home)
            if mode == "absent":
                agents.HOME = root / "missing"
            if mode == "blocked":
                def denied(path):
                    raise PermissionError("INVENTED-PRIVATE-MARKER")
                stack.enter_context(mock.patch.object(os, "listdir", side_effect=denied))
            if mode == "cold-pending":
                stack.enter_context(mock.patch.object(agents, "listing", side_effect=agents.Pending))
            leads = stack.enter_context(mock.patch.object(agents, "recent_leads", wraps=agents.recent_leads))
            err = stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
            board.refresh()
            state = keyed(get, "state.json", time.monotonic() + 2)
            here = mode in ("claude", "codex", "mixed", "empty")
            assert leads.call_count == int(here)
            assert run.call_count == int(here)
            assert set(rooms(state)) == (({"desk"} if codex else set()) | ({"claude-desk"} if claude else set()))
            if mode in ("no-tools", "blocked", "cold-pending"):
                assert state["now"] is None
            if mode == "blocked":
                assert state["error"] == board.BLOCKED
            if mode == "no-tools":
                assert state["error"] == board.NOT_FOUND
            assert "INVENTED-PRIVATE-MARKER" not in err.getvalue() + json.dumps(state)
            assert "claudePending" not in state


def test_combined_budget():
    import common

    clock = mock.Mock(wraps=time)
    clock.time.return_value = test_agents.NOON
    with studio() as (root, home, run, get), mock.patch.object(agents, "time", clock):
        test_codex.BASE = test_agents.NOON - 10
        cwd = test_agents.make_repo(root, "coding")
        log(home, "desk", cwd, message="Desk report complete")
        for i in range(47):
            log(home, f"extra-{i}", cwd)
        configs = []
        for i in range(6):
            project = test_agents.make_repo(root, f"seat-{i}")
            claude_log(root, run, project, [test_agents.text("Ready")], sid=f"claude-{i}")
            configs.append(project / ".git/config")
        for i in range(3):
            project = test_agents.make_repo(root, f"usage-{i}")
            sid = f"usage-{i}"
            test_agents.transcript(root, "usage", sid, [{
                "type": "assistant", "sessionId": sid, "cwd": str(project),
                "timestamp": test_codex.iso(i + 1),
                "message": {"id": sid, "usage": {"input_tokens": 99, "output_tokens": 1}},
            }])
            os.utime(agents.PROJECTS / "usage" / (sid + ".jsonl"), (test_agents.NOON,) * 2)
            configs.append(project / ".git/config")

        discover, metadata = agents._discovery_reads.observe, places._reads.observe
        held = {"seat": Gate(), "usage": Gate()}
        observations, exhausted, waits = [], [], []
        missed_gates = []
        elapsed = 0.0

        def tracked(tag, original, key, read, seconds):
            caller = threading.current_thread()
            gate = held.get(tag)

            class Completion(threading.Event):
                def wait(self, timeout=None):
                    if threading.current_thread() is caller:
                        # Give the fixture worker time to start before spending the real completion wait.
                        if gate is not None and not gate.entered.wait(max(0, deadline - time.monotonic())):
                            missed_gates.append(tag)
                        waits.append((tag, timeout))
                    return super().wait(timeout)

            def worker(*args, **kwargs):
                thread = threading.Thread(*args, **kwargs)
                cleanup.callback(join_worker, thread)
                return thread

            with mock.patch.multiple(
                common, threading=SimpleNamespace(Event=Completion, Thread=worker),
                time=SimpleNamespace(monotonic=lambda: 0.0),
            ):
                return original(key, read, seconds)

        def observe(key, read, seconds):
            nonlocal elapsed
            fn, args = key
            scope = places._scope.get()
            if scope is not None and scope.end is not None and elapsed >= scope.end:
                exhausted.append((fn.__name__, args, seconds, elapsed, scope.end))
            config = Path(args[0]) / ".git/config" if fn is places._repository else None
            if config not in configs:
                return metadata(key, read, seconds)
            group = "seat" if configs.index(config) < 6 else "usage"
            observations.append((group, scope, scope.seconds, seconds))
            elapsed += seconds
            if sum(tag == group for tag, *_ in observations) != (5 if group == "seat" else 2):
                raise agents.Pending

            def blocked():
                held[group].hold()
                return read()

            return tracked(group, metadata, key, blocked, seconds)

        def join_worker(worker):
            if worker.ident is not None:
                worker.join(3)
                assert not worker.is_alive(), worker

        place_clock = SimpleNamespace(time=lambda: test_agents.NOON, monotonic=lambda: elapsed)
        with mock.patch.object(places, "time", place_clock), \
                mock.patch.object(places._reads, "observe", observe), \
                mock.patch.object(agents._discovery_reads, "observe", side_effect=lambda *args: tracked(
                    "claude", discover, *args)) as discovery, contextlib.ExitStack() as cleanup:
            deadline = time.monotonic() + 5
            with refreshing():
                try:
                    state = first_state(get, deadline)
                    discovery.assert_called_once_with("claude", mock.ANY, 1)
                    actual_waits = [(tag, round(seconds, 12) if seconds is not None else None)
                                    for tag, seconds in waits]
                    assert actual_waits[:1] == [("claude", 1)], f"discovery wait: {actual_waits}"
                    assert run.call_count == 1, f"command count: {run.call_args_list}"
                    assert run.call_args.args[0] == ["/x/claude", "agents", "--json"], f"command: {run.call_args}"
                    assert run.call_args.kwargs["timeout"] == 20, f"command timeout: {run.call_args}"
                    seat_scopes = {(scope, budget) for tag, scope, budget, _ in observations if tag == "seat"}
                    usage_scopes = {(scope, budget) for tag, scope, budget, _ in observations if tag == "usage"}
                    assert (len(seat_scopes) == len(usage_scopes) == 1
                            and next(iter(seat_scopes))[0] is not next(iter(usage_scopes))[0]
                            and {budget for _, budget in seat_scopes} == {2}
                            and {budget for _, budget in usage_scopes} == {.5}), (
                        f"metadata scopes: seat={seat_scopes}, usage={usage_scopes}")
                    grants = [(tag, round(seconds, 12)) for tag, _, _, seconds in observations]
                    assert grants == [("seat", .4)] * 5 + [("usage", .4), ("usage", .1)], f"grant trace: {grants}"
                    assert actual_waits[1:] == [("seat", .4), ("usage", .1)], f"metadata waits: {actual_waits}"
                    assert not exhausted, f"exhausted dispatches: {exhausted}"
                    assert not missed_gates, f"gate-entry watchdog expired: {missed_gates}"
                    for group, gate in held.items():
                        assert gate.entered.is_set(), f"{group} gate was not reached before first keyed state"
                        assert not gate.release.is_set() and not gate.returned.is_set(), group
                    assert set(rooms(state)) == {"desk"} | {f"extra-{i}" for i in range(47)} | {f"claude-{i}" for i in range(6)}
                    assert state["tokens"]["total"] == 300
                    assert sum(len(room["agents"]) for room in state["rooms"]) == 54
                    message = keyed(get, "agent/desk.json", deadline)["message"]
                    assert message == "Desk report complete", f"desk reply: {message!r}"
                    neighbor = keyed(get, "agent/extra-0.json", deadline)["message"]
                    assert neighbor == "Ready", f"extra-0 reply: {neighbor!r}"
                    for group, gate in held.items():
                        assert gate.entered.is_set() and not gate.release.is_set() and not gate.returned.is_set(), group
                        assert len(gate.threads) == 1 and gate.threads[0].is_alive(), group
                    assert time.monotonic() <= deadline
                finally:
                    for gate in held.values():
                        gate.release.set()


def test_exit_blocked():
    script = """
import threading
import test_refresh_availability as t

with t.studio() as (root, home, run, get):
    cwd = t.test_agents.make_repo(root, 'garden')
    t.log(home, 'desk', cwd)
    directory, origin = t.Gate(), t.Gate()
    forever = threading.Event()
    def hold(gate):
        gate.entered.set()
        forever.wait()
    directory.hold = lambda: hold(directory)
    origin.hold = lambda: hold(origin)
    with t.gates(directory, {cwd / '.git/config': origin}):
        t.board.refresh()
        assert directory.entered.is_set() and origin.entered.is_set()
        assert t.rooms(t.board.shared['state']) == {'desk': 'No project'}
"""
    with subprocess.Popen([sys.executable, "-B", "-c", script],
                          cwd=Path(__file__).resolve().parents[1],
                          env={**os.environ, "PYTHONPATH": str(Path(__file__).parent.resolve())}) as child:
        try:
            assert child.wait(timeout=5) == 0
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=3)


def test_partial_join():
    h = test_helpers
    with studio() as (root, home, run, get), mock.patch.object(time, "time", return_value=h.NOW):
        fixture = h.Mixed(root, home)
        # Mixed reuses the temporary root and resets its listing state.
        run.return_value.stdout = json.dumps(fixture.rows)
        fixture.save((h.CP, h.XC), (h.XP, h.CC))
        cp, cc, xp, xc = map(h.sid, (h.CP, h.CC, h.XP, h.XC))
        for sid in (xp, "control"):
            context = test_codex.rec("turn_context", 3, cwd=str(fixture.claude_room), model="gpt-6")
            test_codex.write_log(home, sid, test_codex.running(context), h.NOW)
        gate = Gate()
        with mock.patch.object(agents, "record", wraps=agents.record) as record:
            with gates(directory=gate), refreshing(gate) as deadline:
                partial = first_state(get, deadline)
                assert partial["claudePending"] is True
                assert set(rooms(partial)) == {xp, xc, "control"}
                assert [a["id"] for a in keyed(get, f"agent/{xp}.json", deadline)["subagents"]] == ["native-codex"]
                assert set(rooms(record.call_args.args[2])) == {xp, xc, "control"}
            board.refresh()
            state = board.shared["state"]
            assert "claudePending" not in state
            assert rooms(state) == {cp: "recipes", xp: "recipes", "control": "recipes"}
            assert set(rooms(record.call_args.args[2])) == set(rooms(state))
            assert {a["id"] for a in agents.detail(cp)["subagents"]} == {"agent-native", xc}
            assert {a["id"] for a in agents.detail(xp)["subagents"]} == {"native-codex", cc}
            assert agents.detail(xc) is agents.detail(cc) is None

            run.return_value.stdout = json.dumps([fixture.rows[1]])
            board.refresh()
            assert cp not in rooms(board.shared["state"])
            assert not agents._lookup[0]  # the only Claude session is attached to a Codex parent
            last = copy.deepcopy(board.shared["state"])
            record.reset_mock()
            gate = Gate()
            with gates(directory=gate), refreshing(gate):
                cutoff = time.monotonic() + 3
                while "error" not in board.shared["state"] and time.monotonic() < cutoff:
                    time.sleep(.01)
                assert board.shared["state"] == {**last, "error": board.UNREADABLE}
                assert {a["id"] for a in agents.detail(xp)["subagents"]} == {"native-codex", cc}
                record.assert_not_called()
            run.return_value.stdout = json.dumps(fixture.rows)
            board.refresh()
            assert rooms(board.shared["state"]) == rooms(state)


def test_room_retry():
    for stalled in ("inode", "safety", "call", "lead", "token"):
        with studio() as (root, home, run, get), mock.patch.object(time, "time", return_value=test_agents.NOON):
            test_codex.BASE = test_agents.NOON - 10
            garden = test_agents.make_repo(root, "garden")
            desk = log(home, "desk", garden)
            other = test_agents.make_repo(root, "tools")
            gate = Gate()
            sid = "claude-desk"
            path = None
            expected = "tools"
            if stalled == "inode":
                alias = root / "alias"
                alias.symlink_to(garden, target_is_directory=True)
                places.label(garden)
                # Use direct label allocation so the repository walk cannot identify the alias first.
                garden.joinpath(".git").rmdir()
                path = claude_log(root, run, alias, [test_agents.text("Ready")])
                name, target, original = "_identity", str(garden), places._identity
                expected = "garden"
            elif stalled == "safety":
                name, target, original = "_safe_cwd", str(garden), agents._safe_cwd
                expected = "garden"
            elif stalled == "token":
                path = claude_log(root, run, garden, [test_agents.text("Ready")])
                test_agents.transcript(root, "usage", "unlisted", [{
                    "type": "assistant", "sessionId": "unlisted", "cwd": str(other),
                    "timestamp": test_codex.iso(1),
                    "message": {"id": "one", "usage": {"input_tokens": 99, "output_tokens": 1}},
                }])
                os.utime(agents.PROJECTS / "usage/unlisted.jsonl", (test_agents.NOON,) * 2)
            else:
                records = [tool_path(other)] * 5 + [test_agents.text("Ready")]
                if stalled == "lead":
                    records.insert(0, test_agents.spawned("session_invented"))
                path = claude_log(root, run, garden, records)
                os.utime(path, (test_agents.NOON,) * 2)

            def wait_on(folder, *args):
                if folder == target:
                    gate.hold()
                return original(folder, *args)

            with contextlib.ExitStack() as stack:
                if stalled in ("inode", "safety"):
                    owner = places if stalled == "inode" else agents
                    stack.enter_context(mock.patch.object(owner, name, wait_on))
                    # The Codex control must not share the inode gate.
                    if stalled == "inode":
                        log(home, "desk", other)
                else:
                    stack.enter_context(gates(files={other / ".git/config": gate}))
                try:
                    with refreshing(gate) as deadline:
                        state = first_state(get, deadline)
                        if stalled in ("call", "lead"):
                            assert path not in agents._digests and path not in agents._places and sid not in agents._rooms
                        if stalled == "token":
                            assert state["tokens"] == {"total": 100, "projects": [{"project": "No project", "tokens": 100}]}
                        if stalled in ("inode", "safety"):
                            assert rooms(state)[sid if stalled == "inode" else "desk"] == "No project"
                finally:
                    gate.finish()
            board.refresh()
            state = board.shared["state"]
            if stalled == "token":
                assert state["tokens"] == {"total": 100, "projects": [{"project": "tools", "tokens": 100}]}
            else:
                assert rooms(state)[sid if path else "desk"] == expected
            assert desk.exists()


@contextlib.contextmanager
def startup_panel():
    with studio() as (root, home, run, get):
        claude_log(root, run, test_agents.make_repo(root, "garden"), [test_agents.text("First reply")])
        with mock.patch.object(agents, "detail", wraps=agents.detail) as detail:
            deadline = time.monotonic() + 5
            path = "agent/claude-desk.json"
            assert get(path, deadline, "wrong-key") == (404, b"Not found")
            detail.assert_not_called()
            yield get, path, deadline, detail
            state = keyed(get, "state.json", deadline)
            assert state["now"] is not None and "error" not in state and "claudePending" not in state
            assert rooms(state) == {"claude-desk": "garden"}
            run.assert_called_once()
            assert get(path, deadline, "wrong-key") == (404, b"Not found")
            detail.assert_not_called()
            panel = keyed(get, path, deadline)
            assert (panel["id"], panel["message"]) == ("claude-desk", "First reply")
            detail.assert_called_once_with("claude-desk")
            run.assert_called_once()


def test_startup_request_first():
    with startup_panel() as (get, path, deadline, detail):
        directory = Gate()
        first, release_response = threading.Event(), threading.Event()
        send = board.BaseHTTPRequestHandler.send_response
        hold = directory.hold
        stages, responses = [], []

        def hold_directory():
            stages.append("discovery")
            first.set()
            hold()

        def hold_response(handler, status):
            if handler.path == "/invented-key/" + path:
                stages.append("response")
                first.set()
                assert release_response.wait(5)
            send(handler, status)

        with mock.patch.object(directory, "hold", hold_directory), gates(directory), mock.patch.object(
                board.BaseHTTPRequestHandler, "send_response", hold_response):
            request = threading.Thread(target=lambda: responses.append(get(path, deadline)))
            request.start()
            try:
                assert first.wait(2)
                with refreshing():
                    if stages[0] == "response":
                        assert directory.entered.wait(2)
                        directory.release.set()
                        release_response.set()
                # If the request took discovery, let the first poll finish before releasing it.
            finally:
                directory.release.set()
                release_response.set()
                request.join(3)
                assert not request.is_alive()
        state = keyed(get, "state.json", deadline)
        assert stages == ["response", "discovery"], (stages, responses[0][0], state["now"], detail.call_count)
        assert responses == [(404, b"Not found")]
        detail.assert_not_called()


def test_startup_poller_first():
    with startup_panel() as (get, path, deadline, detail):
        directory = Gate()
        with gates(directory), refreshing(directory):
            result = get(path, deadline)
            cold_calls = detail.call_count
        assert result == (404, b"Not found")
        assert cold_calls == 0, (result, cold_calls)


def test_failed_first_recap_panel():
    with studio() as (root, home, run, get):
        claude_log(root, run, root, [test_agents.text("First reply")])
        deadline = time.monotonic() + 5
        with mock.patch.object(agents, "recap", side_effect=ValueError("fixture recap")):
            board.refresh()
        assert board.shared["previous"]["now"] is not None
        state = keyed(get, "state.json", deadline)
        assert state["now"] is None and state["error"] == board.UNREADABLE
        with mock.patch.object(agents, "detail", wraps=agents.detail) as detail:
            assert get("agent/claude-desk.json", deadline) == (404, b"Not found")
            detail.assert_not_called()
        run.assert_called_once()
        board.refresh()
        state = keyed(get, "state.json", deadline)
        assert state["now"] is not None and "error" not in state and "claude-desk" in rooms(state)
        assert keyed(get, "agent/claude-desk.json", deadline)["message"] == "First reply"


def cold_command_error(error):
    with studio() as (root, home, run, get):
        run.side_effect = error
        try:
            agents.listing()
        except OSError as caught:
            assert caught is error
        else:
            raise AssertionError("standalone listing must raise the launch error")
        run.assert_called_once()
        run.reset_mock()
        with mock.patch.object(agents, "detail", wraps=agents.detail) as detail:
            deadline = time.monotonic() + 5
            path = "agent/claude-desk.json"
            assert get(path, deadline) == (404, b"Not found")
            run.assert_not_called()
            board.refresh()
            run.assert_called_once()
            state = keyed(get, "state.json", deadline)
            assert state["now"] is None and state.get("error")
            run.reset_mock()
            assert get(path, deadline) == (404, b"Not found")
            run.assert_not_called()
            detail.assert_not_called()


def test_cold_missing_command():
    cold_command_error(FileNotFoundError("fixture command"))


def test_cold_denied_command():
    cold_command_error(PermissionError("fixture command"))


def test_standalone_and_substitute_panels():
    import demo

    with studio() as (root, home, run, get):
        claude_log(root, run, root, [test_agents.text("First reply")])
        assert agents.detail("claude-desk")["message"] == "First reply"
        run.assert_called_once()
        deadline = time.monotonic() + 5
        with mock.patch.object(board, "source", demo), mock.patch.object(demo, "clock", return_value=12345):
            assert keyed(get, "agent/demo-1.json", deadline) == demo.detail("demo-1")
        fake = SimpleNamespace(detail=mock.Mock(return_value={"message": "sentinel"}))
        with mock.patch.object(board, "source", fake):
            assert keyed(get, "agent/other.json", deadline) == {"message": "sentinel"}
            fake.detail.assert_called_once_with("other")
