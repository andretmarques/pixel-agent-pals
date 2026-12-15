"""Mocked tests for the hosted Linux install fixture."""
import os
import re
import subprocess
import sys
import time
from pathlib import Path

def run(runtime):
    Account = runtime.Account
    creator_diagnostic = runtime.creator_diagnostic
    exercise = runtime.exercise
    run = runtime.run
    from contextlib import redirect_stderr, redirect_stdout
    from io import StringIO
    from tempfile import TemporaryDirectory
    from unittest.mock import patch

    with TemporaryDirectory() as root:
        passwd_path = Path(root) / "private-passwd"
        home = Path(root) / "private-home"
        fixture = Account("private-name", os.getuid(), home)
        row = f"{fixture.name}:x:{fixture.uid}:100:private-gecos:{home}:/bin/sh\n"
        observed = {}
        for case, content in (
            ("empty", ""), ("missing home", row), ("malformed", "bad:private-passwd\n"),
        ):
            passwd_path.write_text(content)
            observed[case] = creator_diagnostic(fixture, passwd_path)
        passwd_path.write_text(row)
        home.touch()
        observed["non-directory home"] = creator_diagnostic(fixture, passwd_path)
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
            observed[case] = creator_diagnostic(fixture, passwd_path)
        other_owner = Account(fixture.name, fixture.uid + 1, home)
        passwd_path.write_text(row.replace(f":{fixture.uid}:", f":{other_owner.uid}:", 1))
        observed["wrong owner"] = creator_diagnostic(other_owner, passwd_path)
        observed["read error"] = creator_diagnostic(fixture, home)
        expected = {case: "mismatch" for case in observed}
        expected.update(empty="absent", complete="complete", malformed="unavailable",
                        **{"invalid gid": "unavailable", "out-of-range gid": "unavailable",
                           "out-of-range uid": "unavailable"})
        expected["read error"] = "unavailable"
        assert observed == expected, {case: (value, expected[case]) for case, value in observed.items()
                                      if value != expected[case]}

    account = Account("pals0123456789ab", 28765, Path("/home/pals0123456789ab"))
    for status, label in ((123, ""), (125, ""), (124, "absent"), (124, "complete"),
                          (124, "mismatch"), (124, "unavailable"), (0, ""), (None, "")):
        output = StringIO()
        creator = subprocess.CompletedProcess((), status, b"creator stdout", b"creator stderr")
        outer_timeout = subprocess.TimeoutExpired((), 65) if status is None else None
        with patch(runtime.__name__ + ".admin", return_value=creator, side_effect=outer_timeout) as sudo, \
                patch(runtime.__name__ + ".records", return_value=(None, None)), \
                patch(runtime.__name__ + ".present", return_value=False), \
                patch(runtime.__name__ + ".manager_state", return_value=b"inactive\n"), \
                patch(runtime.__name__ + ".lookup", return_value=account) as check_account, \
                patch(runtime.__name__ + ".start_manager"), patch(runtime.__name__ + ".run_fixture"), \
                patch(runtime.__name__ + ".stop_manager") as stop, patch(runtime.__name__ + ".remove_account") as remove, \
                patch(runtime.__name__ + ".run", return_value=subprocess.CompletedProcess((), 0, (label + "\n").encode())) as child, \
                redirect_stdout(output), redirect_stderr(output):
            try:
                exercise(account, b"", "claude")
            except subprocess.CalledProcessError as error:
                assert error.returncode == status
            except subprocess.TimeoutExpired as error:
                assert error is outer_timeout
            else:
                assert status == 0, "creator failure did not propagate"
        assert sudo.call_args.args[:5] == (
            "/usr/bin/timeout", "--foreground", "--kill-after=1s", "60s", "/usr/sbin/useradd")
        assert sudo.call_args.kwargs == {"timeout": 65, "check": False}
        if status == 0:
            stop.assert_called_once_with(account)
            remove.assert_called_once_with(account)
            assert check_account.call_args.kwargs == {"home_required": False}
            assert re.fullmatch(r"pass provision .*s\npass manager .*s\npass fixture .*s\npass retirement .*s\n",
                                output.getvalue())
        else:
            check_account.assert_not_called()
            stop.assert_not_called()
            remove.assert_not_called()
            expected = {123: "", 124: f"creator diagnostic {label}\nfail creator-timeout\n",
                        125: "fail creator-unconfirmed\n", None: "fail creator-unconfirmed\n"}
            assert output.getvalue() == expected[status] + "fail provision\n", (status, output.getvalue())
        assert child.call_count == (status == 124)
    with patch(runtime.__name__ + ".run", return_value=subprocess.CompletedProcess((), 0, b"absent\n", b"")) as runner:
        assert creator_diagnostic(account) == "absent"
    assert runner.call_args.kwargs["timeout"] == 1
    real_run = run
    for case, code in (
        ("timeout", "import time; time.sleep(3)"),
        ("child error", "print('complete'); raise SystemExit(7)"),
        ("invalid output", "print('complete\\nprivate-child-marker')"),
    ):
        def controlled_child(*argv, **options):
            return real_run(sys.executable, "-IB", "-c", code, **options)

        started = time.monotonic()
        with patch(runtime.__name__ + ".run", side_effect=controlled_child):
            assert creator_diagnostic(account) == "unavailable", case
        assert time.monotonic() - started < 2.5, case
    print("ok")
