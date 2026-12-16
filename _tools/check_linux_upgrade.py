"""Verify replacement on the disposable mixed Linux account."""
import hashlib
import io
import json
import os
import re
import runpy
import stat
import time
from pathlib import Path


def fingerprint(info):
    return info.st_dev, info.st_ino, info.st_uid, info.st_mode


def pin(r, path, kind):
    info = path.lstat()
    r.require(info.st_uid == os.getuid() and stat.S_IFMT(info.st_mode) == kind)
    identity = fingerprint(info)
    body = None
    if kind == stat.S_IFREG:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as file:
            opened = os.fstat(file.fileno())
            r.require(fingerprint(opened) == identity and info.st_nlink == opened.st_nlink == 1)
            body = file.read()
    elif kind == stat.S_IFLNK:
        body = os.readlink(path)
    return (*identity, body)


def listing(r):
    path = Path.home() / ".claude/listing-called"
    entry = pin(r, path, stat.S_IFREG)
    r.require(re.fullmatch(rb"(called [1-9][0-9]*\n)+", entry[4]))
    return entry


def health(r, port, key, deadline, baseline, pid):
    cases = r.CASES["claude"], r.CASES["codex"]
    while True:
        row = r.state(port, key, deadline, cases[0])
        r.require(not row["home"] and all(case.reply not in json.dumps(row) for case in cases))
        if row["now"] is not None:
            r.require(r.desk_matches(row, *cases))
            break
        r.require(not row["rooms"])
        r.pause(deadline)
    r.read_replies(port, key, deadline, cases)
    r.remaining(deadline, 25)
    current = listing(r)
    r.require(current[:4] == baseline[:4] and current[4].startswith(baseline[4])
              and f"called {pid}".encode() in current[4][len(baseline[4]):].splitlines())
    r.remaining(deadline, 25)
    denial_deadline = time.monotonic() + 10
    r.denials(port, key, cases, deadline=denial_deadline)
    r.remaining(denial_deadline, 10)


def load_checks(r):
    return runpy.run_path(str(Path(__file__).with_name("check_install_archives.py")),
                          init_globals={"r": r})


def directories(r, home, paths):
    parents = {parent for path in paths for parent in path.parents if parent.is_relative_to(home)}
    return {path: pin(r, path, stat.S_IFDIR) for path in sorted(parents, key=lambda path: len(path.parts))
            if r.present(path)}


def original_inputs(r, home):
    sessions = home / ".codex/sessions"
    pin(r, home / ".codex", stat.S_IFDIR)
    rollout = sessions
    for _ in range(4):
        pin(r, rollout, stat.S_IFDIR)
        entries = list(rollout.iterdir())
        r.require(len(entries) == 1)
        rollout, = entries
    r.require(re.fullmatch(r"rollout-.*-tide\.jsonl", rollout.name))
    case = r.CASES["claude"]
    return (home / r.CLAUDE_FIXTURE_BIN / "claude", home / ".claude/listing.json",
            home / ".claude/projects/invented" / f"{case.sid}.jsonl",
            home / ".codex/session_index.jsonl", rollout)


def inputs_unchanged(r, sources):
    home = Path.home()
    marker = home / ".claude/listing-called"
    for path, saved in sources.items():
        if path == marker:
            entry = listing(r)
            r.require(entry[:4] == saved[:4] and entry[4].startswith(saved[4]))
            sources[path] = entry
        else:
            r.require(pin(r, path, stat.S_IFMT(saved[3])) == saved)
    r.require(all(path in sources for path in original_inputs(r, home)))


def tree(r, root):
    entries = {".": pin(r, root, stat.S_IFDIR)}
    for path in root.iterdir():
        if stat.S_ISDIR(path.lstat().st_mode):
            entries.update((str(Path(path.name) / name), value) for name, value in tree(r, path).items())
        else:
            entries[path.name] = pin(r, path, stat.S_IFREG)
    return entries


def start_time(pid):
    fields = Path(f"/proc/{pid}/stat").read_bytes().rsplit(b") ", 1)[1].split()
    return int(fields[19])


def require_live_unit(r, fragment, pid, started, deadline):
    expected = {"ActiveState": "active", "FragmentPath": str(fragment), "MainPID": str(pid)}
    r.require(pid > 0 and r.unit_properties(*expected, deadline=deadline) == expected
              and start_time(pid) == started)


def service_identity(r, port, deadline):
    home = Path.home()
    data, cli, fragment, wants = r.service_paths(home)
    directories(r, home, (data / "app", cli, fragment, wants))
    pid = r.service(port, deadline=deadline)
    started = start_time(pid)
    env = r.service_environment(home, pid, check_home=True)
    r.require(not any(entry.startswith(b"PIXEL_AGENT_PALS_HOME=") for entry in env))
    require_live_unit(r, fragment, pid, started, deadline)
    r.require(r.listening(pid, port))
    return pid, started


def installed_snapshot(r, home):
    data, cli, fragment, wants = r.service_paths(home)
    key, settings, launcher = (data / name for name in ("key", "settings.json", "run"))
    fixed = directories(r, home, (data / "app", cli, fragment, wants))
    fixed.update((path, pin(r, path, stat.S_IFREG)) for path in (key, settings, launcher, fragment))
    fixed.update((path, pin(r, path, stat.S_IFLNK)) for path in (cli, wants))
    r.require(not ({path.name for path in data.iterdir()} - {"app", "key", "settings.json", "run", "history.jsonl"}))
    history = data / "history.jsonl"
    if r.present(history):
        pin(r, history, stat.S_IFREG)
    return fixed, tree(r, data / "app")


def identity(r, port, deadline):
    pid, started = service_identity(r, port, deadline)
    home = Path.home()
    data, cli, fragment, wants = r.service_paths(home)
    key, settings, launcher = (data / name for name in ("key", "settings.json", "run"))
    fixed, installed = installed_snapshot(r, home)
    r.require(fixed[cli][4] == str(launcher) and fixed[wants][4] == str(fragment))
    r.require(stat.S_IMODE(fixed[key][3]) == 0o600 and re.fullmatch(rb"[A-Za-z0-9_-]{22}", fixed[key][4]))
    saved = json.loads(fixed[settings][4])
    r.require(saved == {"port": port, "wifi": False} and type(saved["port"]) is int and saved["wifi"] is False)
    wrapper = f"""#!/bin/sh
exec '{r.PYTHON}' '{data / "app/pals.py"}' "$@"
"""
    r.require(fixed[launcher][4] == wrapper.encode() and fixed[launcher][3] & stat.S_IXUSR)
    r.remaining(deadline, 25)
    return fixed, installed, pid, started


def immutable(snapshot):
    fixed, installed = snapshot
    return fixed, {name: pin for name, pin in installed.items()
                   if name != "__pycache__" and not name.startswith("__pycache__/")}


def live_unchanged(r, live, running):
    _, expected, payload, check_app, replaced_pid = live
    r.require(running == expected[2:] and start_time(running[0]) == running[1])
    if replaced_pid is not None:
        r.require(not r.present(Path(f"/proc/{replaced_pid}")))
    snapshot = installed_snapshot(r, Path.home())
    check_app(payload, snapshot[1])
    r.require(immutable(snapshot) == immutable(expected[:2]))


def guard(r, account, sources, live):
    deadline = time.monotonic() + 15
    home = account.home
    r.require(r.lookup(account) == account and dict(os.environ) == r.command_env == r.fixture_env(account, "upgrade")
              and r.runtime_present(account, private=True) and r.manager_state(account, deadline) == b"active\n")
    paths = r.service_paths(home)
    if live is None:
        ancestors = directories(r, home, paths)
    r.run(r.SYSTEMCTL, "--user", "show-environment", deadline=deadline)
    inputs_unchanged(r, sources)

    def require_absent_unit():
        r.require(r.unit_properties("LoadState", "ActiveState", deadline=deadline) ==
                  {"LoadState": "not-found", "ActiveState": "inactive"})

    if live is None:
        require_absent_unit()
    else:
        running = service_identity(r, live[0], deadline)
    inputs_unchanged(r, sources)
    data, cli, fragment, _ = paths
    r.require(not any(r.present(home / path) for path in (".claude.json", ".curlrc", ".config/curlrc"))
              and not r.present(data / "app.new"))
    for directory, allowed in ((home / r.CLAUDE_FIXTURE_BIN, {"claude"}), (cli.parent, {cli.name})):
        if r.present(directory):
            pin(r, directory, stat.S_IFDIR)
            r.require({path.name for path in directory.iterdir()} <= allowed)
    if live is None:
        r.require(directories(r, home, paths) == ancestors and not any(r.present(path) for path in paths))
        require_absent_unit()
    else:
        live_unchanged(r, live, running)
        pid, started = live[1][2:]
        require_live_unit(r, fragment, pid, started, deadline)
    for path in (home, account.runtime, account.runtime / "bus"):
        saved = sources[path]
        r.require(pin(r, path, stat.S_IFMT(saved[3])) == saved)
    r.require(r.manager_state(account, deadline) == b"active\n" and r.lookup(account) == account)
    r.remaining(deadline, 15)


def install(r, account, sources, live, port, archive, script):
    args = ("--local", "--port", str(port)) if live is None else ()
    argv = ("/bin/sh", str(script), *args)
    env = {**r.command_env, "PIXEL_AGENT_PALS_SOURCE": archive.as_uri()}
    baseline = listing(r)
    guard(r, account, sources, live)
    result = r.run(*argv, env=env, timeout=90)
    exited = time.monotonic()
    deadline = exited + 25
    if live is not None:
        old_pid = live[1][2]
        stopped = exited + 15
        while r.present(Path(f"/proc/{old_pid}")):
            r.pause(stopped)
        if time.monotonic() > stopped:
            raise TimeoutError
    inputs_unchanged(r, sources)
    discovery = [line for line in result.stdout.splitlines()
                 if line.startswith((b"It shows your ", b"Neither Claude Code nor Codex"))]
    r.require(discovery == [b"It shows your Claude Code agents and Codex sessions."])
    return result.stdout, deadline, baseline


def upgrade(r, account, receipts):
    checks = load_checks(r)
    home = account.home
    r.require(len(receipts) == 3 and all(re.fullmatch(rb"[a-f0-9]{64}", part) for part in receipts))
    r.require(receipts[1] != receipts[2])
    sources = {path: pin(r, path, kind) for path, kind in (
        (home, stat.S_IFDIR), (account.runtime, stat.S_IFDIR), (account.runtime / "bus", stat.S_IFSOCK),
    )}
    r.require(all(stat.S_IMODE(sources[path][3]) == 0o700 for path in (home, account.runtime)))
    paths = original_inputs(r, home)
    sources.update(directories(r, home, paths))
    sources.update((home / name, pin(r, home / name, stat.S_IFDIR)) for name in ("garden", "harbor"))
    sources.update((path, pin(r, path, stat.S_IFREG)) for path in paths)
    inputs = {path: sources[path][4] for path in paths}
    r.require(r.input_digest(inputs).encode() == receipts[0])
    sources[home / ".claude/listing-called"] = listing(r)
    archives = []
    for index, (_, expected) in enumerate(checks["UPGRADE_REVISIONS"], 1):
        archive = home / f"upgrade-{index}.tar.gz"
        saved = sources[archive] = pin(r, archive, stat.S_IFREG)
        r.require(hashlib.sha256(saved[4]).hexdigest().encode() == receipts[index])
        payload = checks["validated_payload"](io.BytesIO(saved[4]), expected, checks["UPGRADE_INSTALLER"])
        script = home / f"upgrade-{index}.sh"
        with script.open("xb") as file:
            file.write(payload["install.sh"][1])
        sources[script] = pin(r, script, stat.S_IFREG)
        r.require(sources[script][4] == payload["install.sh"][1])
        archives.append((archive, script, payload))

    port = r.free_port()
    r.require(port != 7257)
    live = None
    data = r.service_paths(home)[0]
    key, settings = data / "key", data / "settings.json"
    old_pid = None
    for label, (archive, script, payload) in zip(("first", "replacement"), archives):
        with r.stage(f"upgrade {label}"):
            output, deadline, baseline = install(r, account, sources, live, port, archive, script)
            current = identity(r, port, deadline)
            fixed, installed, pid, _ = current
            checks["check_app"](payload, installed)
            saved_key = fixed[key][4].decode()
            r.require(r.saved_link(output) == (port, saved_key))
            if live is not None:
                previous = live[1][0]
                r.require(pid != old_pid and all(fixed[path] == previous[path] for path in (key, settings)))
            else:
                old_pid = pid
            health(r, port, saved_key, deadline, baseline, pid)
            live = port, current, payload, checks["check_app"], old_pid if pid != old_pid else None
            deadline = time.monotonic() + 15
            live_unchanged(r, live, service_identity(r, port, deadline))
            r.remaining(deadline, 15)
            inputs_unchanged(r, sources)
    with r.stage("upgrade teardown"):
        r.uninstall(port, pid, inputs, preflight=lambda: guard(r, account, sources, live))
        r.require(not r.present(data) and not r.present(Path(f"/proc/{old_pid}")))
        inputs_unchanged(r, sources)
