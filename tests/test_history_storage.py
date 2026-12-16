"""Work history and room names in disposable local stores."""
import contextlib
import hashlib
import io
import json
import multiprocessing
import os
import stat
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

import agents
import common
import places
import server as board
from test_agents import NOON, make_repo, row, snap, use_root
from test_places import saved_name
from test_refresh_availability import Gate, keyed, log, rooms, studio


def record(history, project="desk", folder=None, sid="work", at=NOON):
    agents._counted.pop(sid, None)
    before = snap(row(project, sid, "Working", at - 8), now=at - 8)
    agents.record(history, before, snap(now=at), at, {project: str(folder)} if folder else {})


def test_cold_registry():
    with studio() as (root, home, _, get):
        history = places.HISTORY
        garden = make_repo(root, "garden")
        neighbor = make_repo(root, "neighbor")
        spare = make_repo(root, "spare")
        alias = root / "alias"
        alias.symlink_to(garden)
        clone = make_repo(root / "clone", "garden")
        for repo in (garden, clone):
            (repo / ".git/config").write_text('[remote "origin"]\n  url = https://example.com/team/garden.git\n')
        reserved = make_repo(root, "reserved")
        deleted = root / "deleted"
        disconnected = root / "away" / "garden"
        reclaimed = make_repo(root, "reclaimed")
        log(home, "desk", garden)
        log(home, "other", neighbor)
        log(home, "reserved", reserved)
        history.write_text(saved_name(garden, "Old patio") + saved_name(garden, "Saved patio")
                           + saved_name(spare, "Saved patio") + saved_name(deleted, "reclaimed")
                           + saved_name(disconnected, "away garden") + saved_name(reserved, "Home folder")
                           + "x" * 1_000_002 + "\n"
                           + saved_name(neighbor, "Saved neighbor"))

        def check():
            board.refresh()
            deadline = time.monotonic() + 2
            state = keyed(get, "state.json", deadline)
            assert rooms(state) == {"desk": "Saved patio", "other": "Saved neighbor", "reserved": "Home folder"}, rooms(state)
            assert places.label(alias) == places.repository(clone) == "Saved patio"
            assert places.label(spare) == "spare" and places.label(reclaimed) == "reclaimed"
            assert places._labels["away garden"] == str(disconnected)
            detail = keyed(get, "agent/desk.json", deadline)
            assert detail["id"] == "desk" and str(root) not in json.dumps([state, detail])

        check()
        inode = history.stat().st_ino
        record(history, "Unregistered")
        record(history, "x" * 1_000_000)
        assert not any(name == "Unregistered" for _, name in places._latest(history))
        assert history.stat().st_ino != inode
        for _ in range(2):
            with mock.patch.multiple(places, _loaded=[False], _known={}, _labels={}, _rooms={}):
                check()
        deleted.mkdir()
        with mock.patch.multiple(places, _loaded=[False], _known={}, _labels={}):
            assert places.label(deleted) == "reclaimed"


def test_registry_bootstrap():
    with studio() as (root, home, _, get):
        history = places.HISTORY
        garden = make_repo(root, "garden")
        log(home, "desk", garden)
        # Registration has no size limit, even with no duration and unrelated fields.
        first = {"folder": str(garden), "project": "Saved patio", "extra": "x" * 2_000_001}
        large_name = "É" * 1_000_001
        huge = json.dumps(first).encode()[:-1] + b', "oldNumber": ' + b"7" * 5_001 + b"}\r\n"
        bad = b'{"folder":"oops","project":"\xff"}\n'
        final = json.dumps({"folder": " disconnected /a ", "project": large_name}, ensure_ascii=False).encode()
        history.write_bytes(huge + bad + final)
        history_before = history.read_bytes()
        gate, scans = Gate(), []
        fold = places.fold_names

        def slow(stream, latest, start, end):
            if start == 0:
                scans.append(end)
                gate.hold()
            fold(stream, latest, start, end)

        with mock.patch.object(places, "fold_names", slow):
            try:
                for _ in range(2):
                    started = time.monotonic()
                    board.refresh()
                    assert gate.entered.is_set() and time.monotonic() - started < 2
                    assert not places._loaded[0] and not places._known and "desk" not in places._rooms
                    assert scans == [len(history_before)], scans
            finally:
                gate.finish()
            assert not places._loaded[0] and not places._known and "desk" not in places._rooms
            board.refresh()
            assert rooms(keyed(get, "state.json", time.monotonic() + 2)) == {"desk": "Saved patio"}
            assert scans == [len(history_before)] and history.read_bytes() == history_before
            assert places.label(" disconnected /a ") == large_name

    with tempfile.TemporaryDirectory() as tmp:
        root = use_root(tmp)
        local = make_repo(root, "local")
        history = places.HISTORY
        raw_path = " relative /\udcff"
        good = saved_name(raw_path, "Replacement character \ufffd")
        bad = saved_name(local, "Invalid @").encode().replace(b"@", b"\xff")
        # A literal replacement character is valid. An invalid byte cannot claim a path.
        history.write_bytes(good.replace("\\ufffd", "\ufffd").encode() + bad)
        assert places._latest(history) == ((raw_path, "Replacement character \ufffd"),)
        assert places.label(local) == "local"

    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(common, "HISTORY_BYTES", 256):
        root = use_root(tmp)
        history = places.HISTORY
        garden = make_repo(root, "garden")
        history.write_text(saved_name(garden, "Saved patio") + "x" * 600 + "\n")
        replace = os.replace

        def fail_index(source, target):
            if target == root / "history.rooms.json":
                raise OSError("checkpoint temporarily unavailable")
            replace(source, target)

        with mock.patch.object(places, "fold_names", wraps=places.fold_names) as fold:
            with mock.patch.object(os, "replace", fail_index):
                for _ in range(2):
                    assert places.label(garden) == "garden" and not places._loaded[0]
            assert places.label(garden) == "Saved patio"
            assert sum(call.args[2] == 0 and call.args[3] > 0 for call in fold.call_args_list) == 1
        assert history.stat().st_size > 512  # a cold migration never trims work

    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(common, "HISTORY_BYTES", 256):
        root = use_root(tmp)
        history, index = places.HISTORY, root / "history.rooms.json"
        garden = make_repo(root, "garden")
        old = (saved_name(garden, "Saved patio") + "x" * 600 + "\n").encode()
        history.write_bytes(old)
        gate, fold = Gate(), places.fold_names

        def slow_writer(stream, latest, start, end):
            if start == 0:
                gate.hold()
            fold(stream, latest, start, end)

        with mock.patch.object(places, "fold_names", slow_writer):
            try:
                started = time.monotonic()
                with rejected():
                    record(history, "Next patio", garden)
                assert gate.entered.is_set() and time.monotonic() - started < 2
                assert history.read_bytes() == old and not index.exists()
            finally:
                gate.finish()
        assert history.read_bytes() == old and index.is_file()
        record(history, "Next patio", garden)
        assert history.stat().st_size <= 512 and places.label(garden) == "Next patio"


@contextlib.contextmanager
def rejected():
    try:
        yield
    except OSError:
        return
    raise AssertionError("expected a work history I/O error")


def test_registry_damage():
    for damage in ("checksum", "version", "pair", "cursor", "inode", "json", "missing history"):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(common, "HISTORY_BYTES", 256):
            root = use_root(tmp)
            history, index = places.HISTORY, root / "history.rooms.json"
            garden = make_repo(root, "garden")
            history.write_text(saved_name(garden, "Saved patio"))
            record(history, "x" * 600)
            assert index.is_file(), "compaction must persist names"
            good, old = index.read_bytes(), history.read_bytes()
            digest, payload = good.split(b"\n", 1)
            version, cursors, pairs = json.loads(payload)
            if damage == "missing history":
                history.rename(root / "held")
            elif damage == "checksum":
                index.write_bytes(b"0" * len(digest) + b"\n" + payload)
            else:
                if damage == "version":
                    version = True
                elif damage == "pair":
                    pairs += pairs
                elif damage == "cursor":
                    cursors[-1][1] = len(old) + 1
                elif damage == "inode":
                    cursors = [[0, 0]]
                payload = b"[" if damage == "json" else json.dumps([version, cursors, pairs]).encode()
                index.write_bytes(hashlib.sha256(payload).hexdigest().encode() + b"\n" + payload)
            bad = index.read_bytes()

            @places.bounded(2)
            def cold():
                try:
                    places.label(garden)
                except places.Pending:
                    return
                raise AssertionError("damaged names must defer registration")

            cold()
            assert not places._known and not places._loaded[0]
            with rejected():
                record(history, "y" * 600, sid="retry")
            assert index.read_bytes() == bad
            if damage == "missing history":
                assert not history.exists()
                (root / "held").rename(history)
            assert history.read_bytes() == old
            index.write_bytes(good)
            assert places.label(garden) == "Saved patio"


def test_registry_interruption():
    for failure in ("rooms swap", "history swap", 1, 2, 3, 4):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(common, "HISTORY_BYTES", 256):
            root = use_root(tmp)
            history, index = places.HISTORY, root / "history.rooms.json"
            garden = make_repo(root, "garden")
            seed = (saved_name(garden, "Old patio") + "x" * 180 + "\n").encode()
            history.write_bytes(seed)
            newest = "Saved patio " + "x" * 600
            replace, fsync = os.replace, os.fsync
            syncs = []

            def swap(source, target):
                if (failure, target) in (("rooms swap", index), ("history swap", history)):
                    raise OSError("injected replace failure")
                replace(source, target)

            def sync(fd):
                syncs.append(fd)
                if len(syncs) == failure:
                    raise OSError("injected sync failure")
                fsync(fd)

            with mock.patch.object(os, "replace", swap), mock.patch.object(os, "fsync", sync), rejected():
                record(history, newest, garden)
            assert history.read_bytes() == (b"\n" if failure == 4 else seed)
            assert not list(root.glob("history*.new"))
            saved = newest if failure in ("history swap", 3, 4) else "Old patio"
            assert places.label(garden) == saved
            record(history, "next", sid="next")
            with mock.patch.multiple(places, _loaded=[False], _known={}, _labels={}):
                assert places.label(garden) == saved
            assert agents.recap(history, NOON)["seconds"] == 8
            record(history, "z" * 600, sid="compact")
            with mock.patch.multiple(places, _loaded=[False], _known={}, _labels={}):
                assert places.label(garden) == saved


@contextlib.contextmanager
def process(ctx, target, *args):
    worker = ctx.Process(target=target, args=args)
    worker.start()
    try:
        yield worker
    finally:
        if worker.is_alive():
            worker.terminate()
        worker.join(5)
        assert not worker.is_alive()
        worker.close()


def paused_write(history, folder, project, entered, release):
    replace = os.replace

    def swap(source, target):
        if target == history:
            entered.set()
            assert release.wait(5)
        replace(source, target)

    with mock.patch.object(common, "HISTORY_BYTES", 256), mock.patch.object(os, "replace", swap):
        record(history, project, folder, sid="first")


def peer_write(history, folder, entered, finished, installed=False):
    with mock.patch.object(common, "HISTORY_BYTES", 256):
        entered.set()
        if installed:
            with mock.patch.object(places, "__file__", str(history.parent / "app/places.py")), rejected():
                record(history, "Peer patio", folder, sid="peer", at=NOON + 10)
        else:
            record(history, "Peer patio", folder, sid="peer", at=NOON + 10)
        finished.set()


def paused_scan(history, entered, release, result):
    fold = places.fold_names

    def scan(stream, latest, start, end):
        if start == 0:
            entered.set()
            assert release.wait(5)
        fold(stream, latest, start, end)

    with mock.patch.object(common, "HISTORY_BYTES", 256), mock.patch.object(places, "fold_names", scan):
        result.send(places._latest(history))


def test_registry_race():
    ctx = multiprocessing.get_context("spawn")
    for mode in ("replacement", "migration", "growth", "stop"):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(common, "HISTORY_BYTES", 256):
            root = use_root(tmp)
            history, reference = places.HISTORY, root / "reference.jsonl"
            garden = make_repo(root, "garden")
            saved = saved_name(garden, "Old patio").encode()
            size = 260 if mode == "growth" else 480
            seed = saved + b"x" * (size - len(saved) - 1) + b"\n"
            history.write_bytes(seed)
            reference.write_bytes(seed)
            entered, release, started, finished = (ctx.Event() for _ in range(4))
            first = "First patio " + "x" * 600 if mode == "stop" else "First patio"
            if mode in ("migration", "growth"):
                result, send = ctx.Pipe(duplex=False)
                with process(ctx, paused_scan, history, entered, release, send) as writer:
                    try:
                        assert entered.wait(5)
                        if mode == "migration":
                            assert places._latest(history) == ((str(garden), "Old patio"),)
                            record(history, first, garden, sid="first")
                            record(history, "Peer patio", garden, sid="peer", at=NOON + 10)
                        else:
                            record(history, "Peer patio", garden, sid="peer", at=NOON + 10)
                            assert history.stat().st_size <= 512 and not (root / "history.rooms.json").exists()
                    finally:
                        release.set()
                    assert result.poll(5) and result.recv() == ((str(garden), "Peer patio"),)
                    writer.join(5)
                    assert writer.exitcode == 0, writer.exitcode
                result.close()
                send.close()
            else:
                with process(ctx, paused_write, history, garden, first, entered, release) as writer:
                    assert entered.wait(5) and history.read_bytes() == seed
                    if mode == "stop":
                        writer.terminate()
                        writer.join(5)
                        assert writer.exitcode == -15, writer.exitcode
                        assert places.label(garden) == first
                        record(history, "Peer patio", garden, sid="peer", at=NOON + 10)
                        assert not (root / "history.jsonl.new").exists()
                    else:
                        with process(ctx, peer_write, history, garden, started, finished) as peer:
                            try:
                                assert started.wait(5)
                                assert not finished.wait(.15), "peer appended before replacement"
                            finally:
                                release.set()
                            for worker in (writer, peer):
                                worker.join(5)
                                assert worker.exitcode == 0, worker.exitcode
            with mock.patch.object(common, "HISTORY_BYTES", 4096):
                if mode != "growth":
                    record(reference, first, garden, sid="first")
                record(reference, "Peer patio", garden, sid="peer", at=NOON + 10)
            assert places._latest(history) == ((str(garden), "Peer patio"),)
            if mode != "stop":
                assert agents.recap(history, NOON + 10) == agents.recap(reference, NOON + 10)
            else:
                assert agents.recap(history, NOON + 10)["seconds"] == 8


def test_history_permissions():
    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(common, "HISTORY_BYTES", 256):
        root = use_root(tmp)
        history, index = places.HISTORY, root / "history.rooms.json"
        record(history)
        assert not stat.S_IMODE(history.stat().st_mode) & 0o077
        history.chmod(0o644)
        reads = []
        open_path = Path.open

        @contextlib.contextmanager
        def watch(path, mode):
            with open_path(path, mode) as stream:
                proxy = mock.Mock(wraps=stream)

                def read(size=-1):
                    reads.append(size)
                    return stream.read(size)

                proxy.read.side_effect = read
                yield proxy

        def open_history(path, mode="r", *args, **kwargs):
            if path == history and mode == "a+b":
                return watch(path, mode)
            return open_path(path, mode, *args, **kwargs)

        with mock.patch.object(Path, "open", open_history), mock.patch.object(os, "replace") as replace:
            record(history, sid="followup", at=NOON + 10)
            replace.assert_not_called()
        assert reads == [1], reads
        assert history.stat().st_mode & 0o777 == 0o600
        old = history.read_bytes()

        def denied(path, mode="r", *args, **kwargs):
            if path == history and mode == "a+b":
                raise PermissionError("write-only history")
            return open_path(path, mode, *args, **kwargs)

        with mock.patch.object(Path, "open", denied), rejected():
            record(history, "x" * 600)
        assert history.read_bytes() == old and not index.exists()
        record(history, "x" * 600)
        assert not index.stat().st_mode & 0o077 and not history.stat().st_mode & 0o077
        assert not list(root.glob("history*.new"))

        other = root / "other.jsonl"
        other.write_bytes(b"untouched")
        for create_link in (lambda: history.symlink_to(other), lambda: os.link(other, history)):
            history.unlink()
            create_link()
            with rejected():
                record(history)
            assert other.read_bytes() == b"untouched"

    with studio() as (root, home, _, get):
        history = places.HISTORY
        garden = make_repo(root, "garden")
        log(home, "desk", garden)
        board.refresh()
        now = board.shared["state"]["now"]
        board.shared["previous"] = snap(row("garden", "prior", "Working", now - 8), now=now - 8)
        history.symlink_to(root / "absent")
        board.refresh()
        state = keyed(get, "state.json", time.monotonic() + 2)
        assert rooms(state) == {"desk": "garden"} and "error" not in state
        assert history.is_symlink() and not (root / "absent").exists()


def test_registry_uninstall():
    from test_pals import uninstall_fixture
    import pals

    with uninstall_fixture() as (data, _, stop):
        history = data / "history.jsonl"
        index = data / "history.rooms.json"
        target = data.parent / "outside"
        target.write_bytes(b"untouched")
        history.write_bytes(b"old work")
        index.symlink_to(target)
        (data / "history.jsonl.new").write_bytes(b"staged work")
        (data / "history.rooms.json.new").write_bytes(b"staged names")
        unknown = data / "history-user.new"
        unknown.touch()
        pals.uninstall()
        stop.assert_called_once_with()
        assert target.read_bytes() == b"untouched"
        assert set(data.iterdir()) == {unknown}, list(data.iterdir())

    with uninstall_fixture() as (data, _, _):
        keep = data / "history.rooms.json"
        keep.mkdir()
        (keep / "own").touch()
        (data / "history.jsonl").symlink_to(data.parent / "missing")
        pals.uninstall()
        assert set(data.iterdir()) == {keep} and list(keep.iterdir()) == [keep / "own"]

    ctx = multiprocessing.get_context("spawn")
    with uninstall_fixture() as (data, _, _):
        history = data / "history.jsonl"
        history.touch()
        keep = data / "unknown"
        keep.touch()
        teardown = Gate()
        started, finished = ctx.Event(), ctx.Event()
        cleanup = places.cleanup_history

        def hold(path):
            cleanup(path)
            teardown.hold()

        with mock.patch.object(places, "cleanup_history", hold):
            uninstall = threading.Thread(target=pals.uninstall)
            uninstall.start()
            try:
                assert teardown.entered.wait(5)
                with process(ctx, peer_write, history, data, started, finished, True) as writer:
                    try:
                        assert started.wait(5)
                        assert not finished.wait(.15), "writer escaped the uninstall lock"
                    finally:
                        teardown.release.set()
                    writer.join(5)
                    assert writer.exitcode == 0, writer.exitcode
            finally:
                teardown.finish()
                uninstall.join(5)
        assert not uninstall.is_alive() and set(data.iterdir()) == {keep}


def test_registry_uninstall_retry():
    import pals
    from test_pals import uninstall_fixture

    for owned in (True, False):
        with uninstall_fixture() as (data, output, stop):
            launcher = data / "run"
            launcher.write_bytes(b"launch")
            outside = data.parent / "outside"
            outside.write_bytes(b"keep target")
            target = launcher if owned else outside
            pals.COMMAND.symlink_to(target)
            history = data / "history.jsonl"
            stores = (history, data / "history.rooms.json", data / "history.jsonl.new", data / "history.rooms.json.new")
            for path in stores:
                path.write_bytes(b"old data")
            keep = data / "unknown"
            keep.write_bytes(b"keep file")
            entry = data / "app/pals.py"
            failure = OSError("app removal denied before deletion")

            with mock.patch.object(sys, "argv", ["pals", "uninstall"]), \
                    mock.patch.object(places, "__file__", str(entry.with_name("places.py"))):
                with mock.patch.object(pals.shutil, "rmtree", side_effect=failure) as remove:
                    try:
                        pals.main()
                    except OSError as error:
                        assert error is failure
                    else:
                        raise AssertionError("uninstall swallowed the removal error")
                    remove.assert_called_once_with(entry.parent)
                assert output.getvalue() == ""
                assert entry.is_file() and all(not path.exists() for path in stores)
                assert pals.COMMAND.is_symlink(), "failed uninstall removed the command link"
                assert pals.COMMAND.resolve(strict=True) == target.resolve(strict=True)
                assert launcher.read_bytes() == b"launch"
                record(history, sid="after-failure")
                assert json.loads(history.read_bytes())["id"] == "after-failure"

                pals.main()
                with rejected():
                    record(history, sid="after-uninstall")

            assert stop.call_count == 2
            assert output.getvalue().splitlines()[0] == "Removed the installed pixel-agent-pals app."
            assert set(data.iterdir()) == {keep} and keep.read_bytes() == b"keep file"
            assert outside.read_bytes() == b"keep target"
            if owned:
                assert not pals.COMMAND.is_symlink() and not pals.COMMAND.exists()
            else:
                assert pals.COMMAND.is_symlink() and pals.COMMAND.resolve(strict=True) == outside.resolve()


def test_registry_uninstall_preserves_replaced_command():
    import pals
    from test_pals import uninstall_fixture

    with uninstall_fixture() as (data, _, _):
        launcher = data / "run"
        launcher.touch()
        pals.COMMAND.symlink_to(launcher)
        outside = data.parent / "outside"
        outside.write_bytes(b"outside")
        remove_app = pals.shutil.rmtree

        def replace_command(path):
            remove_app(path)
            assert pals.COMMAND.is_symlink(), "uninstall removed the command before app removal finished"
            pals.COMMAND.unlink()
            pals.COMMAND.symlink_to(outside)

        with mock.patch.object(pals.shutil, "rmtree", replace_command):
            pals.uninstall()
        assert pals.COMMAND.is_symlink(), "uninstall unlinked the replacement command"
        assert pals.COMMAND.resolve(strict=True) == outside.resolve()
        assert outside.read_bytes() == b"outside" and not data.exists()


def test_registry_uninstall_resolves_command_before_cleanup():
    import pals
    from test_pals import uninstall_fixture

    with uninstall_fixture() as (data, output, _):
        launcher = data / "run"
        launcher.touch()
        pals.COMMAND.symlink_to(launcher)
        entry = data / "app/pals.py"
        key = data / common.KEY_NAME
        history = data / "history.jsonl"
        key.write_bytes(b"key")
        history.write_bytes(b"old work")
        failure = PermissionError("cannot resolve command")
        resolve = Path.resolve

        def denied(path, *args, **kwargs):
            if path == pals.COMMAND:
                raise failure
            return resolve(path, *args, **kwargs)

        with mock.patch.object(Path, "resolve", denied):
            try:
                pals.uninstall()
            except PermissionError as error:
                assert error is failure
            else:
                raise AssertionError("uninstall swallowed the ownership error")
        assert output.getvalue() == ""
        assert pals.COMMAND.resolve(strict=True) == launcher.resolve()
        assert entry.is_file() and key.read_bytes() == b"key" and history.read_bytes() == b"old work"


def test_installed_plan_uninstall():
    import pals
    from test_pals import limits, uninstall_fixture

    for remove_at_lock in (False, True):
        with uninstall_fixture() as (data, output, _):
            entry = data / "app/pals.py"
            plan = data / "plan.json"
            keep = data / "keep.txt"
            keep.write_bytes(b"keep")
            pals.LAUNCHER.touch()
            pals.COMMAND.symlink_to(pals.LAUNCHER)
            remove_app, flock = pals.shutil.rmtree, pals.fcntl.flock

            def remove(path):
                assert pals.COMMAND.resolve(strict=True) == pals.LAUNCHER.resolve(strict=True)
                assert not plan.exists() and entry.is_file()
                remove_app(path)

            def acquire(fd, operation):
                flock(fd, operation)
                entry.unlink()

            def statusline(percent):
                stdin = mock.Mock(buffer=io.BytesIO(limits(percent, week="invalid")))
                with mock.patch.object(sys, "stdin", stdin), contextlib.redirect_stdout(io.StringIO()) as line:
                    pals.statusline([])
                assert line.getvalue() == f"5-hour {percent}%\n"

            with mock.patch.object(agents, "PLAN", plan), \
                    mock.patch.object(places, "__file__", str(entry.with_name("places.py"))):
                statusline(11)
                assert json.loads(plan.read_bytes())["five_hour"]["used_percentage"] == 11
                if remove_at_lock:
                    plan.unlink()
                    with mock.patch.object(pals.fcntl, "flock", acquire):
                        statusline(37)
                    assert not plan.exists(), "statusline wrote after the entry disappeared at lock acquisition"
                else:
                    with mock.patch.object(pals.shutil, "rmtree", remove):
                        pals.uninstall()
                    assert output.getvalue().startswith("Removed the installed pixel-agent-pals app.\n")
                    statusline(37)
                    assert set(data.iterdir()) == {keep}, sorted(path.name for path in data.iterdir())
                assert keep.read_bytes() == b"keep"


def test_plan_cleanup_under_lock():
    import pals
    from test_pals import uninstall_fixture

    with uninstall_fixture() as (data, _, _):
        plan, legacy, temporary = (data / name for name in ("plan.json", "plan.new", "plan.4242.new"))
        for path in (plan, legacy, temporary):
            path.write_bytes(b"old plan")
        unrelated = {data / name for name in ("plan-notes.new", "plan.01.new", "plan.x.new")}
        for path in unrelated:
            path.write_bytes(b"unrelated")
        directory = data / "plan.777.new"
        directory.mkdir()
        target = data.parent / "outside"
        target.write_bytes(b"outside")
        attempted = threading.Event()
        lock = pals.helpers.lock

        def uninstall_lock(path):
            attempted.set()
            return lock(path)

        with mock.patch.object(pals.helpers, "lock", uninstall_lock), ThreadPoolExecutor(1) as peer:
            with lock(data):
                uninstall = peer.submit(pals.uninstall)
                assert attempted.wait(5), "uninstall did not attempt the directory lock"
                assert all(path.exists() for path in (plan, legacy, temporary)), "uninstall removed a plan before locking"
                plan.write_bytes(b"final plan")
                legacy.unlink()
                legacy.symlink_to(data.parent / "missing")
                temporary.unlink()
                temporary.symlink_to(target)
            uninstall.result(timeout=5)

        assert set(data.iterdir()) == unrelated | {directory}, sorted(path.name for path in data.iterdir())
        assert all(path.read_bytes() == b"unrelated" for path in unrelated)
        assert directory.is_dir() and target.read_bytes() == b"outside"
