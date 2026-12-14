"""Checks for which project and room a folder is. Run with the others: python3 tests/test_agents.py"""
import json, os, tempfile, threading, time
from pathlib import Path
from unittest import mock

import agents, places
from test_agents import call, make_repo, spawned, text, transcript, use_root, user, within


def test_clones_share_a_room_after_a_restart():
    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)

        def clone(where):
            d = make_repo(Path(tmp) / where, "pals")
            (d / ".git" / "config").write_text('[remote "origin"]\n\turl = https://github.com/acme/pals.git\n')
            return d
        first, second = clone("work"), clone("tmp")
        assert agents.repository(first) == "pals"
        agents.HISTORY.write_text(json.dumps({"at": time.time(), "id": "a", "name": "A", "project": "pals", "family": "opus", "seconds": 5, "folder": str(first)}) + "\n")
        agents._labels.clear()
        agents._known.clear()
        agents._loaded[0] = False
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
        old.rmdir()  # the inode now belongs to a folder that has another path
        with mock.patch.object(places, "_identity", lambda f: key if str(f) == str(new) else None):
            assert agents.project(str(new)) != name, "a deleted folder's room name stays with it"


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


def test_a_slow_disk_holds_up_only_its_own_lookup():
    with tempfile.TemporaryDirectory() as tmp:
        use_root(tmp)
        slow, known, fresh = (Path(tmp) / n for n in ("slow", "known", "fresh"))
        for d in (slow, known, fresh):
            d.mkdir()
        assert agents.label(known) == "known"  # the history is loaded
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
        agents.HISTORY.write_text(json.dumps({"at": time.time(), "id": "a", "name": "A", "project": "web", "family": "opus", "seconds": 5, "folder": str(kept)}) + "\n")
        patch, inside, go = hold(places, "_history_lines", agents.HISTORY)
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
                agents.HISTORY.write_text(json.dumps({"at": time.time(), "id": "b", "name": "B", "project": "web", "family": "opus", "seconds": 5, "folder": str(other)}) + "\n")
            finally:
                go.set()
                first.join(30)
        assert got == ["web"] and agents.label(other) == "client-b/web" and agents._labels["web"] == str(kept), "the slower load, reading a newer history, changes nothing"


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
        assert [n for n, p in agents._labels.items() if p in (str(web), str(alias), str(new))] == ["web", "alias"]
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
        agents.HISTORY.write_text("".join(json.dumps({"at": time.time(), "id": "a", "name": "A", "project": n, "family": "opus", "seconds": 5, "folder": str(f)}) + "\n"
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
        with spy("_identity", places._identity), spy("origin", places.origin), spy("_history_lines", places._history_lines), spy("exists", os.path.exists):
            names = [agents.repository(b), agents.label(a), agents.label(tmp / "link"), agents.label(fresh), agents.label(fresh)]
        assert names == ["pals", "pals", "pals", "fresh", "fresh"], names
        assert sorted(held) == ["_history_lines", "_identity", "exists", "origin"] and not any(any(v) for v in held.values()), held
