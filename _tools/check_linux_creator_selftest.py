"""Mocked tests for creating the hosted Linux test account."""
import dis
import json
import os
import stat
import subprocess
import sys
import threading
import time
from contextlib import contextmanager, nullcontext, redirect_stderr, redirect_stdout
from io import StringIO
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp
from unittest.mock import DEFAULT, call, patch

LIVE_CREATOR = b"10 1 S python3\n11 10 S sudo\n12 11 S timeout\n13 12 S useradd\n"


def test_creator_sample(runtime, checks):
    account = runtime.Account("synthetic", 28765, Path("/synthetic-home"))
    root = b"10 1 S python3\n"
    wrappers = b"11 10 S sudo\n12 11 S timeout\n"
    creator = b"13 12 S useradd\n"
    tree = root + wrappers + creator
    foreign = b"90 1 S sudo\n91 90 S timeout\n92 91 S useradd\n93 92 S private-foreign-child\n"
    child = b"14 13 S private-child\n"
    states = ((b"R", "running"), (b"S", "sleeping"), (b"D", "uninterruptible"))
    for label, rows in (
        *((f"{prefix} {label} phase absent", tree.replace(b"S useradd", state + b" useradd") + extra)
          for state, label in states for prefix, extra in (("live", b""), ("child", child))),
        ("exited phase complete", tree.replace(b"S useradd", b"Z useradd") + foreign),
        ("exited phase complete", tree.replace(b"S useradd", b"Z useradd <defunct>") + b"14 13 S private-child\n"),
        ("child sleeping phase absent", tree + b"14 13 S private-child\n15 14 S private-grandchild\n" + foreign),
        ("child uninterruptible phase absent", tree.replace(b"S useradd", b"D useradd") + b"14 13 S private-child\n"),
        ("live sleeping phase absent", tree + foreign + b"14 12 S private-timeout-child\n15 14 S private-grandchild\n"),
        ("live running phase absent", tree.replace(b"S useradd", b"R useradd")),
        ("live sleeping phase absent", root + b"11 10 S sudo-rs\n14 11 S sudo-rs\n12 14 S coreutils\n" + creator),
        ("unavailable", b""),
        ("unavailable", root + foreign),
        ("unavailable", wrappers + creator),
        ("unavailable", root + wrappers),
        ("unavailable", tree.replace(b"12 11", b"12 20")),
        ("unavailable", tree.replace(b"11 10", b"11 12")),
        ("unavailable", tree.replace(b"10 1 S python3", b"10 13 S python3")),
        ("unavailable", root + b"11 10 S sudo\n14 11 S sudo\n15 14 S sudo\n12 15 S timeout\n" + creator),
        ("unavailable", tree.replace(b"12 11 S timeout", b"12 11 S other")),
        ("unavailable", tree.replace(b"S useradd", b"T useradd")),
        ("unavailable", tree.replace(b"S useradd", b"S useradd <defunct>")),
        ("unavailable", tree + b"14 12 S useradd\n"),
        ("unavailable", tree + b"13 91 S private-duplicate\n"),
        ("unavailable", tree + b"private-malformed\n"),
        ("unavailable", tree + b"14 -1 S private-parent\n"),
        ("unavailable", tree + b"14 1 SS private-state\n"),
        ("unavailable", tree + b"14 1 ? private-state\n"),
        ("child sleeping phase absent", tree + b"15 1 K private-kernel\n" + child.replace(b" S ", b" P ")),
        ("unavailable", tree.replace(b"S useradd", b"P useradd")),
    ):
        output, stderr = StringIO(), StringIO()
        phase = "complete" if label.startswith("exited") else "absent"
        with patch.object(os, "getpid", return_value=10), patch.object(time, "monotonic", return_value=100), \
                patch.object(runtime, "run", return_value=subprocess.CompletedProcess(
                    (), 0, rows, b"private-ps-stderr")) as ps, \
                patch.object(checks, "creator_diagnostic", return_value=phase) as diagnostic, \
                redirect_stdout(output), redirect_stderr(stderr):
            actual = checks.creator_sample(runtime, account, deadline=101)
            assert actual == label, (actual, label)
        ps.assert_called_once_with("/usr/bin/ps", "-e", "-o", "pid=,ppid=,s=,comm=", timeout=1, deadline=101)
        if label == "unavailable":
            diagnostic.assert_not_called()
        else:
            diagnostic.assert_called_once_with(runtime, account, deadline=101)
        assert output.getvalue() == stderr.getvalue() == ""

    for error in (OSError("private-error"), subprocess.CalledProcessError(1, "private-ps"),
                  subprocess.TimeoutExpired("private-ps", 1, output=b"private-partial")):
        output, stderr = StringIO(), StringIO()
        with patch.object(runtime, "run", side_effect=error), \
                patch.object(checks, "creator_diagnostic") as diagnostic, \
                redirect_stdout(output), redirect_stderr(stderr):
            assert checks.creator_sample(runtime, account, deadline=101) == "unavailable"
        diagnostic.assert_not_called()
        assert output.getvalue() == stderr.getvalue() == ""


def test_creator_budget(runtime, checks):
    account = runtime.Account("synthetic", 28765, Path("/synthetic-home"))
    rows = b"10 1 S python3\n11 10 S sudo\n12 11 S timeout\n13 12 S useradd\n"
    for ps_done, phase_done, expected_timeouts, expected in (
        (100.75, 100.875, [1, 0.25], "live sleeping phase complete"),
        (101, None, [1], "unavailable"),
        (100.75, 101, [1, 0.25], "unavailable"),
        (100.75, None, [1, 0.25], "live sleeping phase unavailable"),
    ):
        now = 100
        timeouts = []

        def start(argv, **options):
            nonlocal now
            timeouts.append(options["timeout"])
            if argv[0] == "/usr/bin/ps":
                now = ps_done
                return subprocess.CompletedProcess(argv, 0, rows)
            assert argv == (sys.executable, "-IB", runtime.__file__, "--creator-diagnostic")
            if phase_done is None:
                raise OSError("private-child-error")
            now = phase_done
            return subprocess.CompletedProcess(argv, 0, b"complete\n")

        with patch.object(time, "monotonic", side_effect=lambda: now), patch.object(os, "getpid", return_value=10), \
                patch.object(subprocess, "run", side_effect=start):
            actual = checks.creator_sample(runtime, account, deadline=101)
        assert timeouts == expected_timeouts, (timeouts, expected_timeouts)
        assert actual == expected, (actual, expected)


@contextmanager
def mock_skeleton(checks):
    paths = []
    with TemporaryDirectory() as root:
        def allocate(*, dir):
            assert dir == "/tmp"
            path = Path(mkdtemp(dir=root))
            paths.append(path)
            return str(path)

        with patch.object(checks, "mkdtemp", side_effect=allocate):
            yield paths
    assert not os.path.lexists(root)


def test_creator_timer(runtime, checks, timings=("pending", "late", "start error", "on time", "late store", "missing home",
                                         "certification pending", "before store")):
    account = runtime.Account("pals0123456789ab", 28765, Path("/home/pals0123456789ab"))
    observe = checks.creator_sample
    for timing in timings:
        sampling, release = threading.Event(), threading.Event()
        early = timing in ("on time", "late store", "certification pending", "before store")
        sampled, worker, now = False, None, 55
        timeouts = []

        def start(argv, **options):
            nonlocal now
            timeouts.append(options["timeout"])
            if argv[0] == "/usr/bin/ps":
                now = 100.75
                return subprocess.CompletedProcess(argv, 0, LIVE_CREATOR, b"private-ps-stderr")
            assert argv == (sys.executable, "-IB", runtime.__file__, "--creator-diagnostic")
            if now == 100.75:
                now = 100.875
                return subprocess.CompletedProcess(argv, 0, b"account-only\n", b"private-early-stderr")
            phase = b"account-only\n" if timing == "missing home" else b"complete\n"
            return subprocess.CompletedProcess(argv, 0, phase, b"private-late-stderr")

        def sample(r, candidate, **options):
            nonlocal now, sampled
            assert r is runtime and candidate == account
            if early:
                label = observe(r, candidate, **options)
                assert label == "live sleeping phase account-only"
                if timing == "late store":
                    now = 101.125
                sampled = True
                return label
            sampling.set()
            assert release.wait(5)
            return "child sleeping phase complete"

        def clock():
            reading = now
            if timing == "certification pending" and sampled and threading.current_thread() is worker:
                sampling.set()
                assert release.wait(5)
            return reading

        def capture_before_store():
            capture = timer.call_args.args[1]
            offset = next(op.offset for op in dis.get_instructions(capture) if op.opname == "STORE_DEREF")

            def at_instruction(_, instruction):
                nonlocal now
                if instruction == offset:
                    sampling.set()
                    now = 101.125

            if hasattr(sys, "monitoring"):
                monitoring = sys.monitoring
                tool = monitoring.DEBUGGER_ID
                event = monitoring.events.INSTRUCTION
                monitoring.use_tool_id(tool, "creator timer self-test")
                try:
                    monitoring.register_callback(tool, event, at_instruction)
                    monitoring.set_local_events(tool, capture.__code__, event)
                    capture()
                finally:
                    monitoring.set_local_events(tool, capture.__code__, 0)
                    monitoring.register_callback(tool, event, None)
                    monitoring.free_tool_id(tool)
                return

            def trace(frame, event, _):
                if frame.f_code is not capture.__code__:
                    return None
                if event == "call":
                    frame.f_trace_opcodes = True
                elif event == "opcode":
                    at_instruction(frame.f_code, frame.f_lasti)
                return trace

            previous_trace = sys.gettrace()
            sys.settrace(trace)
            try:
                capture()
            finally:
                sys.settrace(previous_trace)

        def admin(*args, **options):
            nonlocal now, worker
            assert len(paths) == 1, "creator must receive one skeleton"
            timer.return_value.start.assert_called_once_with()
            now = 100
            if timing in ("late", "certification pending"):
                worker = threading.Thread(target=timer.call_args.args[1], daemon=True)
                worker.start()
                assert sampling.wait(5)
                if early:
                    now = 115
            elif timing == "before store":
                capture_before_store()
                assert sampling.is_set()
                now = 115
            elif early:
                timer.call_args.args[1]()
                now = 115
            return subprocess.CompletedProcess(args, 124,
                                               b"private-creator-stdout", b"private-creator-stderr")

        with mock_skeleton(checks) as paths, mock_provision(runtime) as (calls, timer, _, _, output), \
                patch.object(checks, "creator_sample", side_effect=sample) as snapshot, \
                patch.object(time, "monotonic", side_effect=clock), \
                patch.object(os, "getpid", return_value=10), patch.object(subprocess, "run", side_effect=start):
            calls.pop("admin").side_effect = admin
            calls["lookup"].return_value = account
            if timing == "start error":
                timer.return_value.start.side_effect = RuntimeError("private-timer-start")
            try:
                runtime.exercise(account, b"", "claude")
            except subprocess.CalledProcessError:
                if worker is not None:
                    assert worker.is_alive()
            else:
                raise AssertionError("creator timeout passed")
            finally:
                release.set()
                if worker is not None:
                    worker.join(5)
                    assert not worker.is_alive()
            assert not os.path.lexists(paths[0])
        timer.return_value.cancel.assert_called_once_with()
        timer.return_value.join.assert_not_called()
        assert snapshot.call_count == int(early or timing == "late")
        assert timeouts == ([1, 0.25, 1] if early else [1])
        for operation in calls.values():
            operation.assert_not_called()
        label = "live sleeping phase account-only" if timing == "on time" else "unavailable"
        postmortem = "mismatch" if timing == "missing home" else "complete"
        assert output.getvalue() == (f"creator sample {label}\ncreator diagnostic {postmortem}\n"
                                     "fail creator-timeout\nfail provision\n"), (timing, output.getvalue())


def test_creator_diagnostic_labels(runtime, checks, account):
    for candidate, label, deadline in (
        (runtime.Account("synthetic", 28765, Path("/synthetic-home")), "account-only", 101),
        (account, "absent", time.monotonic() + 1),
    ):
        raw = subprocess.CompletedProcess((), 0, (label + "\n").encode(), b"private-stderr")
        with patch.object(runtime, "run", return_value=raw) as runner:
            for limit in (None, deadline):
                assert checks.creator_diagnostic(runtime, candidate, deadline=limit) == label
                assert (runner.call_args.kwargs["timeout"], runner.call_args.kwargs["deadline"]) == (1, limit)


@contextmanager
def mock_provision(runtime, records=(None, None), existing=None, state=b"inactive\n"):
    names = ("admin", "lookup", "start_manager", "run_fixture", "run_mixed", "retire", "stop_manager", "remove_account")
    with patch.multiple(runtime, **dict.fromkeys(names, DEFAULT)) as calls, \
            patch.object(runtime, "records", return_value=records), patch.object(threading, "Timer") as timer, \
            patch.object(runtime, "present", side_effect=lambda path: path == existing) as present, \
            patch.object(runtime, "manager_state", return_value=state) as manager, \
            redirect_stdout(StringIO()) as output, redirect_stderr(StringIO()) as stderr:
        yield calls, timer, present, manager, output
    assert stderr.getvalue() == ""


def test_provision_guards(runtime, checks, account):
    guards = (
        ("name-only", (object(), None), None, b"inactive\n"),
        ("UID-only", (None, object()), None, b"inactive\n"),
        ("double", (object(), object()), None, b"inactive\n"),
        *((f"existing {field}", (None, None), getattr(account, field), b"inactive\n")
          for field in ("home", "linger", "runtime")),
        ("active manager", (None, None), None, b"active\n"),
        ("allocation failure", (None, None), None, b"inactive\n"),
    )
    for mode, (case, records, existing, state) in product(runtime.FIXTURE_SWITCHES, guards):
        failure, seen = OSError("private-skeleton-allocation"), None
        with mock_provision(runtime, records, existing, state) as (calls, timer, present, manager, output), \
                patch.object(checks, "mkdtemp", side_effect=failure) as allocate:
            try:
                runtime.exercise(account, b"", mode)
            except (RuntimeError, OSError) as error:
                seen = error
        allocating = case == "allocation failure"
        assert allocate.call_args_list == ([call(dir="/tmp")] if allocating else []), (mode, case, "allocation")
        assert (seen is failure if allocating else isinstance(seen, RuntimeError)), (mode, case)
        if existing is not None:
            present.assert_any_call(existing)
        if case == "active manager":
            manager.assert_called_once_with(account)
        assert output.getvalue() == "fail provision\n"
        for operation in (timer, *calls.values()):
            operation.assert_not_called()


def skeleton_identity(paths):
    path, = paths
    info = path.lstat()
    assert stat.S_ISDIR(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o700
    assert info.st_uid == os.getuid() and not any(path.iterdir())
    return info.st_dev, info.st_ino


def check_creator(runtime, checks, account, mode, creator, expected_error, *,
                  rows=None, phase=None, diagnostic=None, lookup_error=None, cleanup_fails=False):
    def admin(*args, **options):
        nonlocal skeleton
        written.append(args)  # from here on useradd may have written the account
        skeleton = skeleton_identity(paths)
        timer.return_value.start.assert_called_once_with()
        if rows is not None:
            timer.call_args.args[1]()
        if isinstance(creator, BaseException):
            raise creator
        return creator

    def run_child(*args, **options):
        if args[0] == "/usr/bin/ps":
            return subprocess.CompletedProcess(args, 0, rows, b"private-ps-stderr")
        assert args == (sys.executable, "-IB", runtime.__file__, "--creator-diagnostic")
        assert options["timeout"] == 1 and options["check"] is False
        label = diagnostic if options["deadline"] is None else phase
        return subprocess.CompletedProcess(args, 0, (label + "\n").encode(), b"private-diagnostic-stderr")

    def removed_then_fails(path):  # the folder is gone and the removal still fails, as when it was removed already
        real_rmdir(path)
        raise FileNotFoundError(path)

    skeleton, retire, real_rmdir, written = None, runtime.retire, os.rmdir, []
    with mock_skeleton(checks) as paths, patch.object(os, "rmdir", side_effect=removed_then_fails) if cleanup_fails else nullcontext(), \
            mock_provision(runtime) as (calls, timer, _, _, output), \
            patch.object(runtime, "records", side_effect=lambda _: (account, account) if written else (None, None)), \
            patch.object(os, "getpid", return_value=10), patch.object(time, "monotonic", return_value=100), \
            patch.object(runtime, "run", side_effect=run_child) as child:
        calls["admin"].side_effect = admin
        calls["lookup"].configure_mock(return_value=account, side_effect=lookup_error)
        calls["retire"].side_effect = retire
        try:
            runtime.exercise(account, b"", mode)
        except subprocess.CalledProcessError as error:
            assert type(error) is type(expected_error) and vars(error) == vars(expected_error)
        except (subprocess.TimeoutExpired, KeyboardInterrupt, RuntimeError) as error:
            assert error is expected_error
        else:
            assert expected_error is None, "creator failure did not propagate"
        assert skeleton is not None and not os.path.lexists(paths[0])
        calls["admin"].assert_called_once_with(
            "/usr/bin/timeout", "--foreground", "--kill-after=1s", "60s", "/usr/sbin/useradd",
            "--no-log-init", "--uid", "28765", "--home-dir", "/home/pals0123456789ab",
            "--create-home", "--skel", str(paths[0]), "--gid", "users", "--password", "!", "--", "pals0123456789ab",
            timeout=65, check=False)
    assert timer.call_count == 1 and timer.call_args.args[0] == 45 and timer.return_value.daemon is True
    timer.return_value.cancel.assert_called_once_with()
    ps_calls = [entry for entry in child.call_args_list if entry.args[0] == "/usr/bin/ps"]
    diagnostics = [entry.kwargs["deadline"] for entry in child.call_args_list if entry.args[0] != "/usr/bin/ps"]
    assert len(ps_calls) == int(rows is not None)
    assert diagnostics == ([101] if phase is not None else []) + ([None] if diagnostic is not None else [])
    return calls, output.getvalue()


def test_creator_results(runtime, checks, account):
    zombie = LIVE_CREATOR.replace(b"S useradd", b"Z useradd") + b"90 1 S private-process\n"
    child = b"  14   13 D synthetic-child\n"
    failed = "fail provision\n"
    unconfirmed = "fail creator-unconfirmed\n" + failed

    def exited(code, output, **options):
        creator = subprocess.CompletedProcess((), code, b"creator stdout", b"creator stderr")
        error = subprocess.CalledProcessError(code, (), creator.stdout, creator.stderr)
        return creator, error, output, options

    def timed_out(rows, sample, phase, diagnostic):
        output = f"creator sample {sample}\ncreator diagnostic {diagnostic}\nfail creator-timeout\n" + failed
        return exited(124, output, rows=rows, phase=phase, diagnostic=diagnostic)

    lookup = RuntimeError("private-lookup")
    interrupted = KeyboardInterrupt("private-interruption")
    timeout = subprocess.TimeoutExpired((), 65)
    failures = (
        exited(123, failed), exited(123, failed, rows=LIVE_CREATOR + child, phase="complete"), exited(125, unconfirmed),
        (subprocess.CompletedProcess((), 0), lookup, failed, dict(rows=LIVE_CREATOR, phase="complete", lookup_error=lookup)),
        (interrupted, interrupted, failed, dict(rows=LIVE_CREATOR + child, phase="complete")),
        (timeout, timeout, unconfirmed, {}), (timeout, timeout, unconfirmed, dict(rows=zombie, phase="complete")),
        timed_out(zombie, "exited phase complete", "complete", "absent"),
        timed_out(zombie, "exited phase unavailable", "unavailable", "complete"),
        timed_out(zombie, "exited phase absent", "absent", "mismatch"),
        timed_out(zombie + b"private-malformed\n", "unavailable", None, "unavailable"),
        timed_out(LIVE_CREATOR + child, "child sleeping phase complete", "complete", "unavailable"),
        timed_out(LIVE_CREATOR, "live sleeping phase account-only", "account-only", "complete"),
        timed_out(LIVE_CREATOR.replace(b"S useradd", b"D useradd"), "live uninterruptible phase complete", "complete", "complete"),
        timed_out(LIVE_CREATOR + b"14 13\rD synthetic-child\n", "unavailable", None, "complete"),
        timed_out(LIVE_CREATOR + child + b"\n", "unavailable", None, "complete"),
        timed_out(LIVE_CREATOR + b"14 13 Q synthetic-child\n", "child sleeping phase complete", "complete", "complete"),
    )
    for mode, (creator, error, expected_output, options), cleanup_fails in product(runtime.FIXTURE_SWITCHES, failures, (False, True)):
        calls, output = check_creator(runtime, checks, account, mode, creator, error, cleanup_fails=cleanup_fails, **options)
        lookup_calls = calls.pop("lookup")  # the creator and retirement both call it
        retiring = call(account, home_required=False)
        assert lookup_calls.call_args_list == ([call(account), retiring] if error is lookup else [retiring] * 3), lookup_calls.call_args_list
        calls.pop("admin")
        # the account exists when the creator fails, so it is retired; a failed lookup stops retirement at its first step
        retired = ("retire",) if error is lookup else ("retire", "stop_manager", "remove_account")
        for name, operation in calls.items():
            assert operation.call_count == (name in retired), (mode, name)
        assert output == expected_output + ("fail retirement\n" if error is lookup else "pass retirement 0.000s\n"), (mode, output)


def test_creator_broken_output(runtime, checks, account):
    closed = StringIO()
    closed.close()
    for creator in (subprocess.TimeoutExpired((), 65), subprocess.CompletedProcess((), 125), subprocess.CompletedProcess((), 124)):
        with mock_skeleton(checks), mock_provision(runtime) as (calls, *_), \
                patch.object(checks, "creator_diagnostic", return_value="absent"):
            calls["admin"].side_effect = [creator]
            sys.stdout = closed  # redirect_stdout in mock_provision puts the real one back
            try:
                checks.provision(runtime, account)
            except Exception as seen:
                assert seen is creator or type(seen) is subprocess.CalledProcessError and seen.returncode == creator.returncode, repr(seen)
            else:
                raise AssertionError("a creator failure passed")


def test_verified_retirement(runtime, checks, account):
    expected_output = "pass provision 0.000s\npass manager 0.000s\npass fixture 0.000s\npass retirement 0.000s\n"
    for mode, rows, cleanup_fails in product(runtime.FIXTURE_SWITCHES, (None, LIVE_CREATOR), (False, True)):
        calls, output = check_creator(runtime, checks, account, mode, subprocess.CompletedProcess((), 0), None,
                                      rows=rows, phase="complete" if rows else None, cleanup_fails=cleanup_fails)
        lookup = calls["lookup"]
        assert lookup.call_args_list[:2] == [call(account), call(account)]
        calls["start_manager"].assert_called_once_with(account)
        calls["run_fixture"].assert_called_once_with(account, b"", mode)
        assert calls["run_mixed"].call_count == int(mode == "codex")
        for name in ("retire", "stop_manager", "remove_account"):
            calls[name].assert_called_once_with(account)
        assert lookup.call_args.kwargs == {"home_required": False}
        assert output == expected_output, (mode, output)


def run(runtime):
    checks = runtime.creator_checks()
    Account = runtime.Account
    creator_diagnostic = checks.creator_diagnostic
    run = runtime.run
    limit = 60  # seconds: a busy computer can start Python slowly; only a hanging child waits this long

    hung = []

    def patient(*argv, **options):
        try:
            return run(*argv, **{**options, "timeout": limit})
        except subprocess.TimeoutExpired as error:
            hung.append(error)  # creator_diagnostic turns it into "unavailable", which some cases expect
            raise

    with TemporaryDirectory() as root, patch.object(runtime, "run", patient):
        passwd_path = Path(root) / "private-passwd"
        home = Path(root) / "private-home"
        fixture = Account("private-name", os.getuid(), home)
        row = f"{fixture.name}:x:{fixture.uid}:100:private-gecos:{home}:/bin/sh\n"
        observed = {}

        def observe(account=fixture, source=passwd_path):
            later = creator_diagnostic(runtime, account, source)
            assert not hung, "a diagnostic hung"
            early = creator_diagnostic(runtime, account, source, deadline=time.monotonic() + limit)
            assert not hung, "a diagnostic hung"
            return early, later

        passwd_path.write_text(row)
        data = json.dumps((fixture.name, fixture.uid, str(home), str(passwd_path))).encode()
        raw = run(sys.executable, "-IB", runtime.__file__, "--creator-diagnostic", data=data, timeout=limit)
        assert raw.stdout == b"account-only\n", raw.stdout
        for case, content in (
            ("empty", ""), ("missing home", row), ("duplicate without home", row * 2),
            ("malformed", "bad:private-passwd\n"),
        ):
            passwd_path.write_text(content)
            observed[case] = observe()
        passwd_path.write_text(row)
        home.touch()
        observed["non-directory home"] = observe()
        home.unlink()
        home.symlink_to(passwd_path.parent, target_is_directory=True)
        observed["symlink home"] = observe()
        home.unlink()
        home.mkdir()
        for case, content in (
            ("complete", row),
            ("wrong name", row.replace(fixture.name, "other-name")),
            ("wrong uid", row.replace(f":{fixture.uid}:", f":{fixture.uid + 1}:", 1)),
            ("invalid gid", row.replace(":100:", ":users:", 1)),
            ("out-of-range gid", row.replace(":100:", ":4294967296:", 1)),
            ("out-of-range uid", row.replace(f":{fixture.uid}:", ":4294967296:", 1)),
            ("wrong home field", row.replace(str(home), str(home / "other"))),
            ("duplicate", row * 2),
            ("conflicting name", row + row.replace(f":{fixture.uid}:", f":{fixture.uid + 1}:", 1)),
            ("conflicting uid", row + row.replace(fixture.name, "other-name")),
            ("orphan home", ""),
        ):
            passwd_path.write_text(content)
            observed[case] = observe()
        other_owner = Account(fixture.name, fixture.uid + 1, home)
        passwd_path.write_text(row.replace(f":{fixture.uid}:", f":{other_owner.uid}:", 1))
        observed["wrong owner"] = observe(other_owner)
        observed["read error"] = observe(source=home)
        invalid_home = passwd_path / "child"
        passwd_path.write_text(row.replace(str(home), str(invalid_home)))
        observed["lstat error"] = observe(Account(fixture.name, fixture.uid, invalid_home))
        expected = {case: "mismatch" for case in observed}
        expected.update(empty="absent", complete="complete", malformed="unavailable",
                        **{"missing home": "account-only", "invalid gid": "unavailable", "out-of-range gid": "unavailable",
                           "out-of-range uid": "unavailable", "read error": "unavailable",
                           "lstat error": "unavailable"})
        for case, (early, later) in observed.items():
            assert early == later == expected[case], (case, early, later, expected[case])

    account = Account("pals0123456789ab", 28765, Path("/home/pals0123456789ab"))
    test_creator_sample(runtime, checks)
    test_creator_budget(runtime, checks)
    test_creator_timer(runtime, checks)
    test_provision_guards(runtime, checks, account)
    test_creator_results(runtime, checks, account)
    test_creator_broken_output(runtime, checks, account)
    test_verified_retirement(runtime, checks, account)
    test_creator_diagnostic_labels(runtime, checks, account)
    for case, code in (
        ("timeout", f"import time; time.sleep({limit + 2})"),
        ("child error", "print('complete'); raise SystemExit(7)"),
        ("invalid output", "print('complete\\nprivate-child-marker')"),
        ("partial output", "print('complete', end='')"),
    ):
        # only the hanging child tests the real 1 s limit: under it a slow start would hide what the others print
        start, allowed = (run, 1) if case == "timeout" else (patient, limit)
        real_popen = subprocess.Popen

        def controlled_child(*argv, **options):
            return start(sys.executable, "-IB", "-c", code, **options)

        for early in (False, True):
            started = time.monotonic()
            spawned = []

            def spawn(*argv, **options):  # only a child that really started counts
                spawned.append(real_popen(*argv, **options))
                return spawned[-1]

            with patch(runtime.__name__ + ".run", side_effect=controlled_child), \
                    patch.object(subprocess, "Popen", side_effect=spawn):
                deadline = time.monotonic() + allowed if early else None
                assert creator_diagnostic(runtime, account, deadline=deadline) == "unavailable", case
            assert spawned, f"{case}: the child never started"
            assert not hung, "a diagnostic hung"
            assert time.monotonic() - started < limit + 1.5, case
    print("ok")
