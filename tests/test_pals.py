"""Checks for the command, the status line and the login service. Run with the others: python3 tests/test_agents.py"""
import contextlib, errno, io, json, os, plistlib, socket, subprocess, sys, tempfile, threading
from pathlib import Path
from unittest import mock

import agents, pals, server


def test_plan_comes_from_the_status_line():
    with tempfile.TemporaryDirectory() as tmp:
        agents.PLAN, kept = Path(tmp) / "plan.json", agents.PLAN
        try:
            assert agents.plan(100) is None
            stdin = mock.Mock(buffer=mock.Mock(read=lambda n: json.dumps({"rate_limits": {"five_hour": {"used_percentage": 23.5, "resets_at": 500},
                                                                                         "seven_day": {"used_percentage": 140, "resets_at": 50}}}).encode()))
            with mock.patch.object(sys, "stdin", stdin), mock.patch("builtins.print") as said:
                pals.statusline([])
            assert said.call_args[0][0] == "5-hour 24% · week 140%"
            assert agents.plan(100) == {"hours": {"used": 24, "resets": 500}}, "a limit that has reset is left out"
            agents.PLAN.write_text("broken")
            assert agents.plan(100) is None
        finally:
            agents.PLAN = kept


def run_statusline(home, stdin, *args):
    """The real command, in its own process, with its files in a temporary folder."""
    env = {**os.environ, "PIXEL_AGENT_PALS_HOME": str(home)}
    return subprocess.run([sys.executable, str(Path(pals.__file__)), "statusline", *args], input=stdin, capture_output=True, env=env, timeout=60)


def limits(five, week=140):
    return json.dumps({"rate_limits": {"five_hour": {"used_percentage": five, "resets_at": 500}, "seven_day": {"used_percentage": week, "resets_at": 50}}}).encode()


def test_statusline_loads_neither_the_server_nor_the_qr_code():
    with tempfile.TemporaryDirectory() as tmp:
        code = "import sys, pals; sys.argv = ['pals', 'statusline']; pals.main(); print(sorted({'server', 'qr'} & set(sys.modules)))"
        env = {**os.environ, "PIXEL_AGENT_PALS_HOME": tmp}
        r = subprocess.run([sys.executable, "-c", code], input=b"{}", capture_output=True, env=env, cwd=Path(pals.__file__).parent, timeout=60)
        assert r.returncode == 0 and r.stdout.decode().splitlines()[-1] == "[]", r


def test_statusline_skips_a_limit_that_is_not_a_number():
    with tempfile.TemporaryDirectory() as tmp:
        for bad in (float("nan"), float("inf"), "x"):
            r = run_statusline(tmp, limits(bad))
            assert r.returncode == 0 and r.stdout == b"week 140%\n", (bad, r.returncode, r.stdout, r.stderr)


def test_statusline_skips_a_number_too_large_for_a_float():
    with tempfile.TemporaryDirectory() as tmp:
        huge = b"1" + b"0" * 400
        body = b'{"rate_limits": {"five_hour": {"used_percentage": ' + huge + b', "resets_at": 500}, "seven_day": {"used_percentage": 140, "resets_at": 50}}}'
        r = run_statusline(tmp, body)
        assert r.returncode == 0 and r.stdout == b"week 140%\n", (r.returncode, r.stdout[:80], r.stderr[-300:])


def test_a_reading_with_no_usable_limit_keeps_the_last_good_plan():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        assert run_statusline(tmp, limits(23.5)).returncode == 0
        r = run_statusline(tmp, limits(float("nan"), week=float("nan")))
        assert r.returncode == 0 and json.loads((home / "plan.json").read_text())["five_hour"]["used_percentage"] == 23.5, r.stderr


def test_a_reading_with_no_usable_reset_time_is_printed_and_keeps_the_last_good_plan():
    with tempfile.TemporaryDirectory() as tmp:
        assert run_statusline(tmp, limits(23.5)).returncode == 0
        good = (Path(tmp) / "plan.json").read_bytes()
        for bad in (None, float("nan")):
            r = run_statusline(tmp, json.dumps({"rate_limits": {"five_hour": {"used_percentage": 30, "resets_at": bad}}}).encode())
            assert r.returncode == 0 and r.stdout == b"5-hour 30%\n", (bad, r.returncode, r.stdout, r.stderr)
            assert (Path(tmp) / "plan.json").read_bytes() == good, bad
        mixed = {"five_hour": {"used_percentage": 30, "resets_at": float("nan")}, "seven_day": {"used_percentage": 50, "resets_at": 900}}
        r = run_statusline(tmp, json.dumps({"rate_limits": mixed}).encode())
        saved = json.loads((Path(tmp) / "plan.json").read_text())
        assert r.stdout == b"5-hour 30% \xc2\xb7 week 50%\n" and "five_hour" not in saved and saved["seven_day"] == mixed["seven_day"], (r.stdout, saved)


def test_statusline_prints_the_limits_when_its_own_command_cannot_start():
    with tempfile.TemporaryDirectory() as tmp:
        plain = Path(tmp) / "plain"
        plain.write_text("#!/bin/sh\necho hi\n")  # not executable
        for command in ("missing-command-x", str(plain)):
            r = run_statusline(tmp, limits(23.5), command, "arg")
            assert r.returncode == 0 and r.stdout == b"5-hour 24% \xc2\xb7 week 140%\n", (command, r.returncode, r.stdout, r.stderr)
        for command in ("missing-command-x", str(plain)):  # one string: the shell reports it with exit 127 or 126
            r = run_statusline(tmp, limits(23.5), command)
            assert r.returncode == 0 and r.stdout == b"5-hour 24% \xc2\xb7 week 140%\n", (command, r.returncode, r.stdout, r.stderr)
        r = run_statusline(tmp, limits(23.5), "bash", str(Path(tmp) / "missing.sh"))  # separate words: bash starts, and reports its script with exit 127
        assert r.returncode == 0 and r.stdout == b"5-hour 24% \xc2\xb7 week 140%\n", (r.returncode, r.stdout, r.stderr)


def test_statusline_keeps_the_output_of_a_script_that_ends_with_127():
    with tempfile.TemporaryDirectory() as tmp:
        script = Path(tmp) / "script"
        script.write_text("#!/bin/sh\necho kept\nexit 127\n")
        script.chmod(0o755)
        r = run_statusline(tmp, limits(23.5), str(script))
        assert r.returncode == 0 and r.stdout == b"kept\n", (r.returncode, r.stdout, r.stderr)
        quiet = Path(tmp) / "quiet"
        quiet.write_text("#!/bin/sh\nexit 127\n")
        quiet.chmod(0o755)
        r = run_statusline(tmp, limits(23.5), str(quiet))
        assert r.returncode == 0 and r.stdout == b"5-hour 24% \xc2\xb7 week 140%\n", (r.returncode, r.stdout, r.stderr)


def test_statusline_runs_its_own_command_with_the_same_input():
    with tempfile.TemporaryDirectory() as tmp:
        body = limits(23.5)
        for args in (("cat",), ("cat", "-")):
            r = run_statusline(tmp, body, *args)
            assert r.returncode == 0 and r.stdout == body, (args, r.returncode, r.stdout, r.stderr)


def test_statusline_leaves_no_temporary_file_behind():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        assert run_statusline(tmp, limits(23.5)).returncode == 0
        assert sorted(p.name for p in home.iterdir()) == ["plan.json"]
        (home / "plan.json").unlink()
        (home / "plan.json" / "kept").mkdir(parents=True)  # the replace fails: plan.json is a folder
        r = run_statusline(tmp, limits(23.5))
        assert r.returncode == 0 and sorted(p.name for p in home.iterdir()) == ["plan.json"], (r.stderr, sorted(p.name for p in home.iterdir()))


def test_statusline_writes_past_a_leftover_plan_new_folder():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        (home / "plan.new").mkdir()
        r = run_statusline(tmp, limits(23.5))
        assert r.returncode == 0 and json.loads((home / "plan.json").read_text())["five_hour"]["used_percentage"] == 23.5, r.stderr


def test_two_sessions_at_once_each_finish_cleanly():
    with tempfile.TemporaryDirectory() as tmp:
        results = []
        workers = [threading.Thread(target=lambda i=i: results.append(run_statusline(tmp, limits(23.5 if i % 2 else 30)))) for i in range(4)]
        for w in workers:
            w.start()
        for w in workers:
            w.join()
        assert [r.returncode for r in results] == [0] * 4, [r.stderr for r in results]
        assert sorted(p.name for p in Path(tmp).iterdir()) == ["plan.json"]
        assert json.loads((Path(tmp) / "plan.json").read_text())["five_hour"]["used_percentage"] in (23.5, 30)


def test_two_sessions_never_share_a_temporary_file():
    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(agents, "PLAN", Path(tmp) / "plan.json"), mock.patch("builtins.print"), \
            mock.patch.object(sys, "stdin", mock.Mock(buffer=mock.Mock(read=lambda n: limits(23.5)))), mock.patch.object(Path, "replace"):  # both stop just before the replace
        for session in (1111, 2222):
            with mock.patch.object(os, "getpid", return_value=session):
                pals.statusline([])
        assert len(list(Path(tmp).iterdir())) == 2, list(Path(tmp).iterdir())


def test_uninstall_removes_a_status_line_file_a_killed_run_left():
    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(pals, "DATA", Path(tmp)), mock.patch.object(pals, "COMMAND", Path(tmp) / "no-command"), \
            mock.patch.object(pals, "stop") as stop, mock.patch("builtins.print"):
        (Path(tmp) / "app").mkdir()
        (Path(tmp) / "app/pals.py").touch()
        (Path(tmp) / "plan.json").write_text("{}")
        (Path(tmp) / "plan.4242.new").write_text("{}")
        (Path(tmp) / "plan.new").write_text("{}")  # the name the version before this one wrote
        pals.uninstall()
        stop.assert_called_once_with()
        assert not Path(tmp).exists(), list(Path(tmp).iterdir())


def test_uninstall_removes_a_temporary_file_the_server_left():
    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(pals, "DATA", Path(tmp)), mock.patch.object(pals, "COMMAND", Path(tmp) / "no-command"), \
            mock.patch.object(pals, "stop"), mock.patch("builtins.print"):
        (Path(tmp) / "app").mkdir()
        (Path(tmp) / "app/pals.py").touch()
        (Path(tmp) / "key").write_text("x")
        (Path(tmp) / server.KEY_FILE.with_suffix(".new").name).write_text("x")  # the server stopped before its replace
        pals.uninstall()
        assert not Path(tmp).exists(), list(Path(tmp).iterdir())


def test_uninstall_finishes_past_a_folder_named_like_a_status_line_file():
    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(pals, "DATA", Path(tmp)), mock.patch.object(pals, "COMMAND", Path(tmp) / "no-command"), \
            mock.patch.object(pals, "stop"), mock.patch("builtins.print"):
        (Path(tmp) / "app").mkdir()
        (Path(tmp) / "app/pals.py").touch()
        for name in ("plan.new", "plan.4242.new", "key.new"):
            (Path(tmp) / name).mkdir()
        pals.uninstall()
        assert not (Path(tmp) / "app").exists()


def test_settings_survive_bad_files():
    with tempfile.TemporaryDirectory() as tmp:
        pals.SETTINGS = Path(tmp) / "settings.json"
        assert pals.settings() == {"wifi": True, "port": 7257}
        for body, expected in (('{"wifi": false, "port": 9000}', (False, 9000)), ("broken", (True, 7257)), ('{"port": 0}', (True, 7257)), ('{"port": 99999}', (True, 7257)), ('{"port": "9"}', (True, 7257))):
            pals.SETTINGS.write_text(body)
            assert tuple(pals.settings().values()) == expected


def test_uninstall_leaves_other_folders_alone():
    with tempfile.TemporaryDirectory() as tmp:
        kept, pals.DATA = pals.DATA, Path(tmp)
        try:
            (Path(tmp) / "app").mkdir()
            (Path(tmp) / "app/precious").touch()
            (Path(tmp) / "key").touch()
            try:
                pals.uninstall()
                assert False, "it must refuse"
            except SystemExit:
                pass
            assert (Path(tmp) / "app/precious").exists() and (Path(tmp) / "key").exists()
        finally:
            pals.DATA = kept


def test_serve_taken_port():
    with socket.socket() as listener, tempfile.TemporaryDirectory() as tmp:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        settings = Path(tmp) / "settings.json"
        settings.write_text(json.dumps({"wifi": False, "port": port}))
        saved = settings.read_bytes()
        locked = Path(tmp) / "locked"  # an unreadable projects folder must not add a second line
        (locked / "projects").mkdir(parents=True)
        (locked / "projects").chmod(0)
        try:
            for config in (Path(tmp) / "missing", locked):
                env = {**os.environ, "PIXEL_AGENT_PALS_HOME": tmp, "CLAUDE_CONFIG_DIR": str(config)}
                r = subprocess.run([sys.executable, pals.__file__, "serve"], capture_output=True, text=True, env=env, timeout=10)
                assert r.returncode == 0, r
                assert r.stdout == "", r.stdout
                assert r.stderr == f"Port {port} is already in use. Run pixel-agent-pals start\n", r.stderr
        finally:
            (locked / "projects").chmod(0o700)
        assert settings.read_bytes() == saved


def test_serve_wifi_loopback_busy():
    code = """
import pals, server
from unittest import mock

with mock.patch.object(server, "serve") as run:
    pals.main()
    run.assert_not_called()
"""
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        check_serve_wifi_busy(listener.getsockname()[1], code)


def test_serve_wifi_bind_conflict():
    port = 7433
    code = f"""
import errno, pals, server
from unittest import mock

with mock.patch.object(pals, "answers", return_value=False), \
     mock.patch.object(server, "serve", side_effect=OSError(errno.EADDRINUSE, "taken")) as run:
    pals.main()
    run.assert_called_once_with("0.0.0.0", {port})
"""
    check_serve_wifi_busy(port, code)


def check_serve_wifi_busy(port, code):
    with tempfile.TemporaryDirectory() as tmp:
        settings = Path(tmp) / "settings.json"
        settings.write_text(json.dumps({"wifi": True, "port": port}))
        saved = settings.read_bytes()
        env = {**os.environ, "PIXEL_AGENT_PALS_HOME": tmp, "CLAUDE_CONFIG_DIR": str(Path(tmp) / "missing")}
        r = subprocess.run([sys.executable, "-B", "-c", code, "serve"], capture_output=True, text=True, env=env,
                           cwd=Path(pals.__file__).parent, timeout=10)
        assert r.returncode == 0, r
        assert r.stdout == "", r.stdout
        assert r.stderr == f"Port {port} is already in use. Run pixel-agent-pals start\n", r.stderr
        assert settings.read_bytes() == saved


def test_serve_released_port():
    with mock.patch.object(server, "key", return_value="test-key"), server.make_server("127.0.0.1", 0) as listener:
        port = listener.server_port
        assert pals.answers(port)

    for wifi, host in ((True, "0.0.0.0"), (False, "127.0.0.1")):
        stderr = io.StringIO()
        with mock.patch.object(sys, "argv", ["pals", "serve"]), \
             mock.patch.object(pals, "settings", return_value={"wifi": wifi, "port": port}), \
             mock.patch.object(server, "serve") as run, contextlib.redirect_stderr(stderr):
            pals.main()
        assert stderr.getvalue() == "", stderr.getvalue()
        run.assert_called_once_with(host, port)


def test_serve_failed_bind_skips_poller():
    started = []
    with mock.patch.object(server, "make_server", side_effect=OSError(errno.EADDRINUSE, "taken")), \
         mock.patch.object(server.threading, "Thread", lambda *a, **k: started.append(k) or mock.Mock()):
        try:
            server.serve("127.0.0.1", 1)
            assert False, "it must raise"
        except OSError:
            pass
    assert started == [], "the poller must not start before the port is bound"


def test_serve_other_error():
    code = """
import errno, pals, server
from unittest import mock

with mock.patch.object(pals, "answers", return_value=False), \
     mock.patch.object(server, "serve", side_effect=OSError(errno.EACCES, "bind denied")):
    pals.main()
"""
    with tempfile.TemporaryDirectory() as tmp:
        env = {**os.environ, "PIXEL_AGENT_PALS_HOME": tmp, "CLAUDE_CONFIG_DIR": str(Path(tmp) / "missing")}
        r = subprocess.run([sys.executable, "-c", code, "serve"], capture_output=True, text=True, env=env,
                           cwd=Path(pals.__file__).parent, timeout=10)
        assert r.returncode != 0, r
        assert "PermissionError" in r.stderr and "bind denied" in r.stderr, r.stderr
        assert "Run pixel-agent-pals start" not in r.stdout + r.stderr, r


def test_service_file():
    kept = pals.MAC
    try:
        pals.MAC = True
        plist = plistlib.loads(pals.service_file())
        assert plist["ProgramArguments"][-1] == "serve" and plist["EnvironmentVariables"]["PATH"] == os.environ["PATH"]
        assert plist["RunAtLoad"] is True
        keepalive = plist["KeepAlive"]
        assert isinstance(keepalive, dict) and list(keepalive) == ["SuccessfulExit"], keepalive
        assert keepalive["SuccessfulExit"] is False, keepalive
        pals.MAC = False
        unit = pals.service_file().decode()
        assert 'serve"\n' in unit and 'Environment="PATH=' in unit and "WantedBy=default.target" in unit
        assert [line for line in unit.splitlines() if line.startswith("Restart=")] == ["Restart=on-failure"], unit
        assert [line for line in unit.splitlines() if line.startswith("RestartSec=")] == ["RestartSec=5"], unit
    finally:
        pals.MAC = kept
