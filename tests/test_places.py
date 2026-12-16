"""Checks for which project and room a folder is. Run with the others: python3 tests/test_agents.py"""
import contextvars, errno, json, os, tempfile, threading, time
from concurrent.futures import Future
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

import agents, common, places, server
from test_agents import NOON, call, lines_of, make_repo, spawned, text, transcript, use_root, user, within


def test_clones_share_a_room_after_a_restart():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)

        def clone(where):
            d = make_repo(Path(tmp) / where, "pals")
            (d / ".git" / "config").write_text('[remote "origin"]\n\turl = https://github.com/acme/pals.git\n')
            return d
        first, second = clone("work"), clone("tmp")
        assert agents.repository(first) == "pals"
        places.HISTORY.write_text(json.dumps({"at": time.time(), "id": "a", "name": "A", "project": "pals", "family": "opus", "seconds": 5, "folder": str(first)}) + "\n")
        places._labels.clear()
        places._known.clear()
        places._loaded[0] = False
        assert agents.repository(second) == "pals", "the second clone, looked up first, shares the first one's room"


def test_repository_and_project_see_through_worktrees():
    with tempfile.TemporaryDirectory() as tmp:
        use_root(tmp)
        main, home = make_repo(tmp, "alpha"), Path(tmp) / "home"
        tree = make_repo(Path(tmp) / "elsewhere", "unrelated-name", worktree_of=main)
        sub, dot, bad, bare = (make_repo(tmp, n) for n in ("outer-sub", ".hidden", "broken", "fix"))
        (main / "src" / "deep").mkdir(parents=True)
        (sub / ".git").rmdir()
        (sub / ".git").write_text("gitdir: ../.git/modules/outer-sub\n")
        (bad / ".git").rmdir()
        (bad / ".git").write_bytes(b"\xff\xfe\x00")
        (bare / ".git").rmdir()
        (bare / ".git").write_text(f"gitdir: {tmp}/tool.git/worktrees/fix\n")
        (home / "x").mkdir(parents=True)
        (home / ".git").mkdir()
        assert [agents.repository(p) for p in (main, main / "src", main / "src" / "missing.py", tree, tree / "x" / "y", sub, bare)] == \
            ["alpha"] * 5 + ["outer-sub", "tool"]
        assert [agents.repository(p) for p in (dot, dot / "x", bad, Path(tmp) / "gone" / "deeper", "/", "/a\0b")] == [None] * 6
        assert [agents.project(str(p)) for p in (main / "src" / "deep", tree)] == ["alpha", "alpha"], "a subfolder or a worktree starts in the project's room"
        with mock.patch.dict(os.environ, HOME=str(home)):
            assert agents.repository(home / "x") is None and agents.project(str(home / "x")) == "x" and agents.project(str(home)) == "Home folder"
        with mock.patch("os.path.ismount", lambda p: p == "/Volumes/Disk"):
            assert agents.project("/Volumes/Disk") == "No project" and agents.project("/Volumes/Disk/app") == "app"

        real, linked = linked_home(Path(tmp).resolve())
        tree = make_repo(real, "desk", worktree_of=real)
        linked_tree = make_repo(real, "linked-desk", worktree_of=linked)
        notes = real / "notes"
        notes.mkdir()
        with mock.patch.dict(os.environ, HOME=str(linked)), mock.patch.object(places, "origin", wraps=places.origin) as origin:
            assert agents.repository(notes) is None
            assert agents.repository(tree) is None
            assert agents.repository(linked_tree) is None
            assert agents.project(str(notes)) == "notes"
            origin.assert_not_called()
            assert agents.repository(main) == "alpha"
            origin.assert_called_once_with(main / ".git")


def test_repository_probes_unresolved_identity_once():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        home = root / "home"
        home.mkdir()
        garden = make_repo(root, "garden")
        leaf, owner = garden / "missing", root / "tool"
        bare = root / "fix"
        bare.mkdir()
        (bare / ".git").write_text(f"gitdir: {owner}.git/worktrees/fix\n")
        stat, counts = os.stat, {}
        for start, target, missing, not_directory in (
                (leaf, leaf, (garden, None), (garden, None)),
                (bare, owner, (owner, None), None)):
            for error, expected in ((FileNotFoundError, missing), (NotADirectoryError, not_directory),
                                    (PermissionError, None), (ValueError, None)):
                case = (target.name, error.__name__)
                counts[case] = 0

                def probe(path, *args, **kwargs):
                    assert Path(path) != target / ".git", "unresolved Git metadata was probed"
                    if Path(path) == target:
                        counts[case] += 1
                        raise error(str(path))
                    return stat(path, *args, **kwargs)

                # Room naming runs after the walk and has its own identity checks.
                with mock.patch.dict(os.environ, HOME=str(home)), mock.patch.object(os, "stat", probe), \
                        mock.patch.object(places, "origin", wraps=places.origin) as origin:
                    assert places._repository(start) == expected, case
                    assert origin.call_args_list == ([mock.call(garden / ".git")] if expected == (garden, None) else []), case
        duplicates = {case: count for case, count in counts.items() if count != 1}
        assert not duplicates, f"expected one stat per visit, got {duplicates}"


def linked_home(root):
    real = make_repo(root, "fixture-home")
    linked = root / "linked"
    linked.symlink_to(real, target_is_directory=True)
    return real, linked


def test_home_identity():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(Path(tmp).resolve())
        real, linked = linked_home(root)
        with mock.patch.dict(os.environ, HOME=str(linked)):
            with mock.patch.object(places, "observe", side_effect=AssertionError("fast path used the disk")):
                assert agents.project(str(linked)) == "Home folder"
                assert agents.project(str(root / "scratch-workspaces" / "desk")) == "No project"
            with mock.patch.object(places, "repository", wraps=places.repository) as lookup, mock.patch("os.path.ismount", return_value=True):
                assert agents.project(str(real)) == "Home folder"
                lookup.assert_not_called()
            identity, stat = places._identity, os.stat

            def no_git(path, *args, **kwargs):
                assert Path(path) != real / ".git", "lookup probed HOME's Git metadata"
                return stat(path, *args, **kwargs)

            with mock.patch("os.path.ismount", return_value=False), mock.patch.object(os, "stat", no_git), \
                    mock.patch.object(places, "origin", wraps=places.origin) as origin:
                for unknown in ({real, linked}, {real}, {linked}):
                    with mock.patch.object(places, "_identity", lambda p: None if Path(p) in unknown else identity(p)):
                        assert agents.project(str(root / "gone")) == "gone"
                        assert agents.repository(real) is None
                origin.assert_not_called()


def test_clones_of_one_repository_share_a_room():
    with tempfile.TemporaryDirectory() as tmp:
        use_root(tmp)
        def clone(where, url):
            d = make_repo(Path(tmp) / where, "pals")
            (d / ".git" / "config").write_text(f'[core]\n\tbare = false\n[remote "origin"]\n\turl = {url}\n\tfetch = +refs/heads/*\n')
            return d
        first = clone("work", "https://github.com/Acme/pals.git")
        assert agents.repository(first) == "pals"
        temp = [clone("tmp.a", "git@github.com:acme/pals.git"), clone("tmp.b", "ssh://git@github.com:22/acme/pals"), clone("tmp.c", "https://u:p@github.com/acme/pals/")]
        assert [agents.repository(d) for d in temp] == ["pals"] * 3, "https, ssh and a password make no second room"
        other = clone("fork", "https://github.com/someone/pals.git")
        plain = make_repo(Path(tmp) / "loose", "pals")
        assert (agents.repository(other), agents.repository(plain)) == ("fork/pals", "loose/pals"), "another repository keeps its own room"
        assert [agents.origin(d / ".git") for d in (first, plain)] == ["github.com/acme/pals", None]


def test_a_reused_inode_does_not_give_a_new_folder_the_old_name():
    with tempfile.TemporaryDirectory() as tmp:
        use_root(tmp)
        old, new = Path(tmp) / "old", Path(tmp) / "new"
        old.mkdir(), new.mkdir()
        key, name = places._identity(old), agents.project(str(old))
        assert name == "old", "the original folder has its own room name"
        old.rmdir()  # the inode now belongs to a folder that has another path
        with mock.patch.object(places, "_identity", lambda f: key if str(f) == str(new) else None):
            assert agents.project(str(new)) == "new", "a deleted folder's room name stays with it"


def seen(tmp, cwd, picks):
    """recent_projects of a session started in `cwd`; each pick is a folder, or a tuple of folders one call names. Oldest first."""
    log = Path(tmp) / "t.jsonl"
    log.write_text("".join(json.dumps({**call("Bash", str(i), command=" ".join(f"{p}/f" for p in (pick if isinstance(pick, tuple) else (pick,)))),
                                       "cwd": str(cwd)}) + "\n" for i, pick in enumerate(picks)))
    return agents.recent_projects(log)


def room_after(tmp, cwd, picks):
    agents._rooms.clear()
    return agents.room("s", str(cwd), seen(tmp, cwd, picks))


def test_recent_projects_reads_paths_in_any_value():
    with tempfile.TemporaryDirectory() as tmp:
        root, a, b, spaced, home = use_root(tmp), make_repo(tmp, "alpha"), make_repo(tmp, "beta"), make_repo(tmp, "My Repo"), Path(tmp) / "home"
        make_repo(home, "x")
        log = root / "t.jsonl"
        recs = [call("Edit", "1", file_path=f"{a}/x.py"),
                call("Bash", "2", command=f"cd {a} && cp 'src.txt' \"{b}/dst.txt\"; ls /tmp"),
                call("Grep", "3", pattern="no path", path="relative/dir"),
                call("mcp__x__y", "4", nested={"list": [f"{b}/z"]}),
                {**call("Edit", "5", file_path=f"{a}/h.py"), "isSidechain": True},
                call("Bash", "6", command="curl https://example.com/a/b")]
        log.write_text("".join(json.dumps(r) + "\n" for r in recs))
        assert agents.recent_projects(log) == [["beta"], ["beta", "alpha"], ["alpha"]], "newest first, a project once per call, none for the rest"
        log.write_text("".join(json.dumps(call("Read", str(i), file_path=f"{a if i % 2 else b}/f")) + "\n" for i in range(50)))
        got = agents.recent_projects(log)
        assert len(got) == agents.CALLS and got[0] == ["alpha"] and agents.recent_projects(root / "missing.jsonl") == [], "at most 20 calls"
        recs = [call("Edit", "1", file_path=f"{spaced}/f.py"), call("Bash", "2", command=f'cd "{spaced}" && ls'),
                call("Bash", "3", command=f"git -C {a} status"), call("Bash", "4", command="cd ~/x")]
        log.write_text("".join(json.dumps(r) + "\n" for r in recs))
        with mock.patch.dict(os.environ, HOME=str(home)):
            assert agents.recent_projects(log) == [["x"], ["alpha"], ["My Repo"], ["My Repo"]], "quoted paths whole, ~ expanded, unquoted as before"
        real, linked = linked_home(root.resolve())
        garden = make_repo(real, "garden")
        notes = real / "notes"
        notes.mkdir()
        with mock.patch.dict(os.environ, HOME=str(linked)):
            assert seen(tmp, real, [notes, garden]) == [["garden"]]
        # one call with 50,000 paths, and the same in a list
        log.write_text(json.dumps(call("Bash", "1", command=" ".join(f"/q/d{i}/f" for i in range(50000)), more=[f"/q/e{i}/f" for i in range(50000)])) + "\n")
        with within(0.5), mock.patch.object(agents, "repository", wraps=agents.repository) as looked_up:
            agents.recent_projects(log)
        assert 0 < looked_up.call_count <= agents.PATHS, looked_up.call_count
        # helper transcripts are not searched for projects
        log.write_text(json.dumps(call("Edit", "1", file_path=f"{a}/x.py")) + "\n")
        (root / "h.jsonl").write_text(log.read_text())
        assert agents._cached(root / "h.jsonl", helper=True)["projects"] == [] and agents._cached(log)["projects"] == [["alpha"]]


def test_the_room_is_the_project_most_calls_touched():
    with tempfile.TemporaryDirectory() as tmp:
        use_root(tmp)
        a, b, c, d = (make_repo(tmp, n) for n in ("alpha", "beta", "gamma", "delta"))
        outside = Path(tmp) / "scratch-workspaces" / "9"
        outside.mkdir(parents=True)
        plain = Path(tmp) / "plain"
        plain.mkdir()
        assert room_after(tmp, a, [a] * 9 + [b] * 11) == "beta", "11 of 20 moves it"
        assert room_after(tmp, a, [a] * 10 + [b] * 10) == "alpha", "10 of 20 is not more than half"
        assert room_after(tmp, a, [a] * 16 + [b] * 4) == "alpha", "four calls elsewhere do not move it"
        assert room_after(tmp, a, [a] * 5 + [b] * 5 + [c] * 2) == "alpha", "no project with more than half: the start folder"
        assert room_after(tmp, a, [b] * 5 + [a] * 2) == "beta", "five calls do"
        for cwd, name in ((outside, "No project"), (Path.home(), "Home folder")):
            assert room_after(tmp, cwd, [b] * 4) == name, "four calls do not move a session started outside any project"
            assert room_after(tmp, cwd, [b] * 5) == "beta" and agents.room("s", str(cwd), []) == "beta", "five do, and it stays"
        assert room_after(tmp, outside, [b] * 5 + [a] * 5) == "No project", "five of ten is not more than half"
        assert room_after(tmp, outside, []) == "No project", "no calls: what it is today"
        assert room_after(tmp, plain, [plain] * 15 + [b] * 5) == "plain", "a project folder without git stays"
        assert room_after(tmp, plain, [plain] * 6 + [b] * 14) == "beta", "and moves with enough calls elsewhere"
        assert room_after(tmp, plain, [b]) == "plain", "one call elsewhere does not move it"
        assert room_after(tmp, outside, [outside] * 3) == "No project", "its own folder counts for nothing"
        assert room_after(tmp, a, [(a, b)] * 20) == "alpha", "a project named in every call has no edge over the start folder"
        picks = [(b, c, d)] * 11 + [a] * 9
        moved = room_after(tmp, a, picks)
        assert moved in ("beta", "gamma", "delta") and agents.room("s", str(a), seen(tmp, a, picks)) == moved, "a tie: one of them, and the same next time"
        agents._rooms["s"] = ["gamma", time.time()]
        assert agents.room("s", str(a), [["alpha"]] * 3 + [["beta"]] * 3) == "gamma", "no majority: the room it had"
        assert agents.room("s", str(a), [["beta"]] * 6) == "beta"
        assert agents.room("s", str(a), [["alpha", "beta"]] * 6) == "beta", "a tie holding its room stays"
        assert agents.room("s", str(a), []) == "beta", "and it remembers"
        root, junk = use_root(tmp), [call("Read", "j", file_path=1), {"type": "assistant", "message": "odd"}, call("Read", "k", file_path="/no/such/dir/at/all")]
        transcript(root, "-a", "s1", junk + [call("Edit", str(i), file_path=f"{b}/f{i}") for i in range(7)])
        transcript(root, "-a", "s2", [text("hello")])
        agents._rooms.clear()
        agents.listing = lambda: [{"sessionId": s, "cwd": str(a), "name": s, "status": "busy"} for s in ("s1", "s2")]
        assert [(r["project"], [x["id"] for x in r["agents"]]) for r in agents.snapshot()["rooms"]] == [("alpha", ["s2"]), ("beta", ["s1"])], "through snapshot"


def test_one_call_moves_a_thread_but_not_a_session():
    with tempfile.TemporaryDirectory() as tmp:
        root, outside = use_root(tmp), Path(tmp) / "scratch-workspaces" / "9"
        outside.mkdir(parents=True)
        alpha, beta = (make_repo(tmp, n) for n in ("alpha", "beta"))
        look = [call("Read", "r", file_path=str(beta / "notes.md"))]
        transcript(root, "-x", "busy", [spawned("session_01Lead")] + [call("Edit", str(i), file_path=f"{alpha}/f{i}") for i in range(9)])
        transcript(root, "-x", "short", [spawned("session_01Lead")] + look)
        transcript(root, "-x", "typed", [user("have a look")] + look)
        # a thread without a room joins the coordinator's newest thread: were that this one, it would be in beta without the rule
        os.utime(root / "projects/-x/short.jsonl", (time.time() - 60,) * 2)
        agents.listing = lambda: [{"sessionId": s, "cwd": str(outside), "name": s, "status": "busy"} for s in ("busy", "short", "typed")]
        agents._rooms.clear()
        assert agents.room("inside", str(alpha), [["beta"]] * 4, "session_01Lead") == "alpha", "four calls do not move a thread started in a project"
        assert agents.room("inside", str(alpha), [["beta"]] * 5, "session_01Lead") == "beta", "five do"
        for refresh in range(2):
            where = {a["id"]: r["project"] for r in agents.snapshot()["rooms"] for a in r["agents"]}
            assert where == {"busy": "alpha", "short": "beta", "typed": "No project", "session_01Lead": "alpha"}, (refresh, where)  # one thread in each room: the coordinator takes the first by name


def hold(module, name, at):
    """Replaces `module.name` so its first call on `at` waits until `go` is set; `inside` is set while it waits."""
    real, inside, go, first = getattr(module, name), threading.Event(), threading.Event(), []

    def slow(arg, *rest):
        if str(arg) == str(at) and not first:
            first.append(arg)
            inside.set()
            go.wait(30)
        return real(arg, *rest)
    return mock.patch.object(module, name, slow), inside, go


def test_home_identity_timeout():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(Path(tmp).resolve())
        real, linked = linked_home(root)
        patch, inside, go = hold(places, "_identity", real)
        project = places.bounded(2)(places.project)
        reads = places._reads
        with mock.patch.dict(os.environ, HOME=str(linked)), patch, \
                mock.patch.object(reads, "observe", wraps=reads.observe) as observe, \
                mock.patch.object(places, "repository", wraps=places.repository) as lookup:
            try:
                try:
                    actual = project(str(real))
                except places.Pending:
                    pass
                else:
                    raise AssertionError(f"expected Pending, got {actual!r}")
                assert inside.is_set()
                observe.assert_called_once()
                assert 0 < observe.call_args.args[2] <= .4
            finally:
                go.set()
                if observe.call_args:
                    key = observe.call_args.args[0]
                    deadline = time.monotonic() + 2
                    while key in reads.live and time.monotonic() < deadline:
                        time.sleep(.01)
                    assert key not in reads.live
            lookup.assert_not_called()
            assert not places._known and not places._labels
            assert project(str(real)) == "Home folder"
            lookup.assert_not_called()


def test_a_slow_disk_holds_up_only_its_own_lookup():
    with tempfile.TemporaryDirectory() as tmp:
        use_root(tmp)
        slow, known, fresh = (Path(tmp) / n for n in ("slow", "known", "fresh"))
        for d in (slow, known, fresh):
            d.mkdir()
        assert agents.label(known) == "known"  # preload history to isolate the slow identity read
        patch, inside, go = hold(places, "_identity", slow)
        got, done = [], []
        with patch:
            first = threading.Thread(target=lambda: got.append(agents.label(slow)), daemon=True)
            first.start()
            try:
                assert inside.wait(30), "the slow folder is being looked at"
                other = threading.Thread(target=lambda: done.append((agents.label(known), agents.label(fresh))), daemon=True)
                other.start()
                other.join(30)
                assert done == [("known", "fresh")] and not got, "a known and a new folder are named while another folder's disk hangs"
            finally:
                go.set()
                first.join(30)
        assert got == ["slow"]


def test_a_slow_first_load_lets_others_on_and_keeps_the_names_it_reads():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        use_root(tmp)
        kept, other = make_repo(tmp / "client-a", "web"), make_repo(tmp / "client-b", "web")
        places.HISTORY.write_text(json.dumps({"at": time.time(), "id": "a", "name": "A", "project": "web", "family": "opus", "seconds": 5, "folder": str(kept)}) + "\n")
        # Both callers start cold. The second publishes before the first reads the rewritten history.
        patch, inside, go = hold(places, "_history_lines", places.HISTORY)
        got, done = [], []
        with patch:
            first = threading.Thread(target=lambda: got.append(agents.label(kept)), daemon=True)
            first.start()
            try:
                assert inside.wait(30), "the first load is reading the history"
                later = threading.Thread(target=lambda: done.append(agents.label(other)), daemon=True)
                later.start()
                later.join(30)
                assert done == ["client-b/web"] and not got, "another lookup loads for itself and leaves the history's name alone"
                places.HISTORY.write_text(json.dumps({"at": time.time(), "id": "b", "name": "B", "project": "web", "family": "opus", "seconds": 5, "folder": str(other)}) + "\n")
            finally:
                go.set()
                first.join(30)
        assert got == ["web"] and agents.label(other) == "client-b/web" and places._labels["web"] == str(kept), "the slower load, reading a newer history, changes nothing"


def race(first, then, at, remote=None):
    """Names of `first`, whose disk read of `at` is held open, and of `then`, looked up meanwhile; `then` must not wait for it."""
    patch, inside, go = hold(places, "_identity", at)
    got, done = [], []
    with patch:
        a = threading.Thread(target=lambda: got.append(agents.label(first, remote)), name="first", daemon=True)
        a.start()
        try:
            assert inside.wait(30), "the first lookup is at the disk"
            b = threading.Thread(target=lambda: done.append(agents.label(then, remote)), daemon=True)
            b.start()
            b.join(30)
            assert done and not got, "the second lookup ends first"
        finally:
            go.set()
            a.join(30)
    return got + done


def test_two_lookups_of_one_new_folder_agree_on_its_name():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        use_root(tmp)
        web = tmp / "x" / "web"
        web.mkdir(parents=True)
        (tmp / "link").symlink_to(web)
        assert race(tmp / "link", web, tmp / "link") == ["web", "web"], "a link looked up while its folder is named gets that name"
        old, new, alias = tmp / "old", tmp / "new", tmp / "alias"
        old.mkdir(), new.mkdir()
        key = places._identity(old)
        assert agents.label(old) == "old"
        old.rmdir()  # its inode now belongs to the new folder, which the alias links to
        with mock.patch.object(places, "_identity", lambda f: key if str(f) in (str(new), str(alias)) else None):
            assert race(new, alias, old) == ["alias", "alias"], "a name another lookup gave this folder meanwhile is taken, not a second one"
        assert [n for n, p in places._labels.items() if p in (str(web), str(alias), str(new))] == ["web", "alias"]
        api, real = tmp / "z" / "api", places._identity
        api.mkdir(parents=True)
        with mock.patch.object(places, "_identity", lambda f: None if threading.current_thread().name == "first" else real(f)):
            assert race(api, api, api) == ["api", "api"], "a lookup whose look at the disk fails takes the name another gave the path meanwhile"
        one, two = make_repo(tmp / "c1", "pals"), make_repo(tmp / "c2", "pals")
        assert race(one, two, one, "github.com/acme/pals") == ["pals", "pals"], "two new clones of one repository share a room"


def test_no_disk_is_read_while_the_name_lock_is_held():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        use_root(tmp)
        a, b = make_repo(tmp / "work", "pals"), make_repo(tmp / "tmp", "pals")
        for d in (a, b):
            (d / ".git" / "config").write_text('[remote "origin"]\n\turl = https://github.com/acme/pals.git\n')
        places.HISTORY.write_text("".join(json.dumps({"at": time.time(), "id": "a", "name": "A", "project": n, "family": "opus", "seconds": 5, "folder": str(f)}) + "\n"
                                          for n, f in (("pals", a), ("lib", tmp / "gone" / "lib"))))
        (tmp / "link").symlink_to(a)
        fresh = tmp / "fresh"
        fresh.mkdir()
        held = {}

        def spy(name, real):
            def look(*args):
                held.setdefault(name, []).append(places._lock._is_owned())
                return real(*args)
            return mock.patch.object(places.os.path if name == "exists" else places, name, look)
        # Check lock ownership during each real filesystem operation.
        with spy("_identity", places._identity), spy("origin", places.origin), spy("_history_lines", places._history_lines), spy("exists", os.path.exists):
            names = [agents.repository(b), agents.label(a), agents.label(tmp / "link"), agents.label(fresh), agents.label(fresh)]
        assert names == ["pals", "pals", "pals", "fresh", "fresh"], names
        assert sorted(held) == ["_history_lines", "_identity", "exists", "origin"] and not any(any(v) for v in held.values()), held


def saved_name(folder, name):
    return json.dumps({"folder": str(folder), "project": name}) + "\n"


def saved_workspaces(tmp):
    a, b, c = (make_repo(Path(tmp) / team, "workspace") for team in ("team-a", "team-b", "team-c"))
    places.HISTORY.write_text(saved_name(a, "team-a/workspace") + saved_name(b, "workspace"))
    return a, b, c


def history_open(visit):
    real_open = Path.open

    def open_path(path, mode="r", *args, **kwargs):
        if path == places.HISTORY and mode == "rb":
            return visit(lambda: real_open(path, mode, *args, **kwargs))
        return real_open(path, mode, *args, **kwargs)

    return mock.patch.object(Path, "open", open_path)


def fail_history(attempts, operation=None, failures=1):
    def visit(open_file):
        attempts.append(operation)
        if len(attempts) > failures:
            return open_file()
        if operation is None:
            raise OSError(errno.EMFILE, "injected history open failure")

        @contextmanager
        def damaged():
            with open_file() as stream:
                file = mock.Mock(wraps=stream)
                if operation in ("end seek", "start seek"):
                    def seek(offset, whence=0):
                        if whence == (2 if operation == "end seek" else 0):
                            raise OSError(errno.EIO, "injected history seek failure")
                        return stream.seek(offset, whence)
                    file.seek.side_effect = seek
                else:
                    file.read.side_effect = (FileNotFoundError(errno.ENOENT, "injected missing stream")
                                             if operation == "missing stream" else OSError(errno.EIO, "injected history read failure"))
                yield file
        return damaged()

    return history_open(visit)


def test_saved_room_name_retries_after_io_error():
    for operation, failures in ((None, 1), (None, 2), ("end seek", 1), ("start seek", 1), ("read", 1), ("missing stream", 1)):
        with tempfile.TemporaryDirectory() as tmp:
            use_root(tmp)
            a, b, c = saved_workspaces(tmp)
            with places.HISTORY.open("a") as history:
                history.write("invalid JSON\n")
            attempts = []
            remote = "example.com/team-a/workspace"
            with fail_history(attempts, operation, failures):
                for i in range(failures):
                    assert places.label(a, remote) == "workspace", (operation, i)
                    assert not places._loaded[0], (operation, i)
                    assert not places._known and not places._labels, (operation, i)
                    assert len(attempts) == i + 1
                assert places.label(a, remote) == "team-a/workspace", operation
                assert places.label(b) == "workspace" and places.label(c) == "team-c/workspace"
            assert places._labels["team-a/workspace"] == str(a) and places._labels["workspace"] == str(b)
            assert len(attempts) == failures + 1


def test_first_history_outcomes():
    for contents in ("saved", "empty", "absent"):
        with tempfile.TemporaryDirectory() as tmp:
            use_root(tmp)
            a = make_repo(Path(tmp) / "team-a", "workspace")
            if contents != "absent":
                places.HISTORY.write_text(saved_name(a, "team-a/workspace") + "invalid JSON\n" if contents == "saved" else "")
            name = "team-a/workspace" if contents == "saved" else "workspace"
            attempts = []
            with fail_history(attempts, failures=0):
                assert places.label(a) == places.label(a) == name
            assert places._loaded[0] and places._labels == {name: str(a)} and len(attempts) == 1

    for operation in (None, "end seek", "start seek", "read", "missing stream"):
        with tempfile.TemporaryDirectory() as tmp:
            use_root(tmp)
            history = places.HISTORY
            history.write_text(json.dumps({"at": NOON, "seconds": 10, "project": "workspace"}) + "\n")
            with fail_history([], operation):
                assert common._history_lines(history) == []
            with fail_history([], operation):
                assert agents.recap(history, NOON) == {"seconds": 0, "projects": []}


def test_saved_names_use_only_the_history_tail():
    for inside in (False, True):
        with tempfile.TemporaryDirectory() as tmp:
            use_root(tmp)
            a, b, c = saved_workspaces(tmp)
            padding = "x" * 1_000_002 + "\n"
            row = saved_name(b, "workspace")
            places.HISTORY.write_text((padding + row if inside else row + padding) + saved_name(a, "Saved override"))
            assert places.label(c) == ("team-c/workspace" if inside else "workspace")
            assert (str(b) in places._known) == inside
            assert places.label(a) == "Saved override"
            assert places._labels["workspace"] == str(b if inside else c)


@contextmanager
def label_worker(folder, release, remote=None):
    result = Future()

    def lookup():
        try:
            result.set_result(places.label(folder, remote))
        except BaseException as error:
            result.set_exception(error)

    thread = threading.Thread(target=contextvars.Context().run, args=(lookup,), daemon=True)
    thread.start()
    try:
        yield result
    finally:
        release.set()
        thread.join(5)
        assert not thread.is_alive()
        result.result()


def test_failed_first_load_races_a_success():
    for fail_first in (True, False):
        with tempfile.TemporaryDirectory() as tmp:
            use_root(tmp)
            a, b, c = saved_workspaces(tmp)
            inside, release = threading.Event(), threading.Event()

            def visit(open_file):
                first = not inside.is_set()
                if first:
                    inside.set()
                    assert release.wait(5)
                if first != fail_first:
                    raise OSError(errno.EMFILE, "injected history open failure")
                return open_file()

            with history_open(visit), label_worker(b if fail_first else a, release) as held:
                assert inside.wait(5)
                with label_worker(a if fail_first else b, threading.Event()) as peer:
                    assert peer.result(5) == "workspace"
                    assert not held.done()
                    if fail_first:
                        assert not places._loaded[0] and not places._labels and not places._known
                    else:
                        assert places._loaded[0] and places._labels["workspace"] == str(b)
                release.set()
                assert held.result(5) == ("workspace" if fail_first else "team-a/workspace")
            assert places.label(a) == "team-a/workspace" and places.label(b) == "workspace"
            assert places.label(c) == "team-c/workspace" and places._labels["workspace"] == str(b)


def test_failed_label_keeps_its_private_maps():
    with tempfile.TemporaryDirectory() as tmp:
        use_root(tmp)
        _, b, c = saved_workspaces(tmp)
        remote = "example.com/team-c/workspace"
        clone = make_repo(Path(tmp) / "clone", "workspace")
        for repo in (c, clone):
            (repo / ".git/config").write_text(f'[remote "origin"]\n\turl = https://{remote}.git\n')
        alias = Path(tmp) / "alias"
        alias.symlink_to(c)
        patch, inside, release = hold(places, "_identity", c)
        attempts = []
        with fail_history(attempts), patch, label_worker(c, release, remote) as held:
            assert inside.wait(5)
            with label_worker(b, threading.Event()) as peer:
                assert peer.result(5) == "workspace"
                assert not held.done() and places._loaded[0]
                labels, known = places._labels.copy(), places._known.copy()
                assert labels["workspace"] == str(b)
            release.set()
            assert held.result(5) == "workspace"
        assert len(attempts) == 2
        assert places._labels == labels and places._known == known
        assert str(c) not in known and places._identity(c) not in known and ("remote", remote) not in known
        assert places.repository(c) == places.label(alias) == places.repository(clone) == "team-c/workspace"
        assert places.label(b) == "workspace"


def test_bounded_name_retry():
    for publish in (False, True):
        with tempfile.TemporaryDirectory() as tmp:
            use_root(tmp)
            a, b, c = saved_workspaces(tmp)
            attempts = []

            @places.bounded(2)
            def deferred():
                for folder in (a, c):
                    try:
                        places.label(folder)
                    except places.Pending:
                        pass
                    else:
                        raise AssertionError("unreadable history must defer the name")
                    assert places.provisional()
                    if folder == a:
                        assert len(attempts) == 1
                        assert not places._loaded[0] and not places._labels and not places._known
                        if publish:
                            with label_worker(b, threading.Event()) as peer:
                                assert peer.result(5) == "workspace"

            @places.bounded(2)
            def recovered():
                assert places.label(a) == "team-a/workspace" and not places.provisional()

            with fail_history(attempts):
                deferred()
                assert len(attempts) == 1 + publish
                recovered()
                assert len(attempts) == 2 and places._labels["workspace"] == str(b)


def test_refresh_after_name_read_error():
    from test_refresh_availability import studio

    for publish, fail_tokens in ((True, False), (False, False), (False, True)):
        with studio() as (root, _, run, _), mock.patch.object(time, "time", return_value=NOON) as clock:
            a, b, _ = saved_workspaces(root)
            reply = {**text("Invented update"), "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOON - 5)),
                     "sessionId": "desk", "cwd": str(a)}
            reply["message"].update(id="reply", usage={"input_tokens": 100})
            transcript(root, "-test", "desk", [reply])
            os.utime(agents.PROJECTS / "-test/desk.jsonl", (NOON - 5,) * 2)
            (agents.SESSIONS / "desk.json").write_text(json.dumps({"sessionId": "desk", "statusUpdatedAt": (NOON - 5) * 1000}))
            listing = [{"sessionId": "desk", "cwd": str(a), "name": "Desk", "status": "busy"}]
            run.return_value.stdout = json.dumps(listing)
            snapshot, read_history = agents.build_snapshot, places._history_lines
            attempts, before_copy, stage = [], [], "seating"

            def build():
                nonlocal stage
                current, lookup = snapshot()
                if stage == "seating" and publish:
                    before_copy.extend((current["rooms"][0]["project"], "desk" in places._rooms,
                                        bool(places._labels), bool(places._known)))
                    stage = "peer"
                    before_copy.append(places.label(b))
                stage = "tokens"
                return current, lookup

            def read(history, *args):
                def visit(open_file):
                    attempts.append(stage)
                    if stage == "seating" or (stage == "tokens" and fail_tokens):
                        raise OSError(errno.EMFILE, "injected room history open failure")
                    return open_file()
                with history_open(visit):
                    return read_history(history, *args)

            with mock.patch.object(agents, "build_snapshot", build), mock.patch.object(places, "_history_lines", read):
                server.refresh()

            state = server.shared["state"]
            assert [(r["project"], [d["id"] for d in r["agents"]]) for r in state["rooms"]] == [("No project", ["desk"])]
            assert "desk" not in places._rooms and server.shared["previous_folders"] == {}
            assert attempts == ["seating", "peer" if publish else "tokens"]
            if publish:
                assert before_copy == ["No project", False, False, False, "workspace"]
            where = "No project" if fail_tokens else "team-a/workspace"
            assert state["tokens"] == {"total": 100, "projects": [{"project": where, "tokens": 100}]}
            if fail_tokens:
                assert not places._labels and not places._known and not places._loaded[0]
            assert not [row for row in lines_of(places.HISTORY) if row.get("id") == "desk"]

            clock.return_value += 10
            server.refresh()
            state = server.shared["state"]
            assert [(r["project"], [d["id"] for d in r["agents"]]) for r in state["rooms"]] == [("team-a/workspace", ["desk"])]
            assert state["tokens"] == {"total": 100, "projects": [{"project": "team-a/workspace", "tokens": 100}]}
            ended = [row for row in lines_of(places.HISTORY) if row.get("id") == "desk"]
            assert len(ended) == 1 and ended[0]["project"] == "No project" and "folder" not in ended[0]
