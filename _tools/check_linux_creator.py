"""Create the disposable Linux account, and say what its creator was doing when it hangs."""
import json
import os
import re
import stat
import subprocess
import sys
import threading
import time
from contextlib import suppress
from pathlib import Path
from tempfile import mkdtemp


def creator_sample(r, account, *, deadline) -> str:
    rows = {}
    try:
        result = r.run("/usr/bin/ps", "-e", "-o", "pid=,ppid=,s=,comm=", timeout=1, deadline=deadline)
        for line in result.stdout.removesuffix(b"\n").split(b"\n"):
            if re.search(rb"[\x00-\x1f\x7f]", line):
                return "unavailable"
            pid, parent, state, command = line.split(None, 3)
            if not (pid.isdigit() and parent.isdigit() and re.fullmatch(rb"[A-Za-z]", state)):
                return "unavailable"
            pid, parent = int(pid), int(parent)
            if not pid or pid == parent or pid in rows:
                return "unavailable"
            rows[pid] = parent, state, command
        root = os.getpid()
        parent = rows.pop(root)[0]
    except (KeyError, OSError, ValueError, subprocess.SubprocessError):
        return "unavailable"
    seen = {root}
    while parent in rows and parent not in seen:
        seen.add(parent)
        parent = rows[parent][0]
    if parent in seen:
        return "unavailable"
    sudo_names = (b"sudo", b"sudo-rs")
    sudo = {pid for pid, (parent, _, cmd) in rows.items() if parent == root and cmd in sudo_names}
    sudo |= {pid for pid, (parent, _, cmd) in rows.items() if parent in sudo and cmd in sudo_names}
    timeouts = {pid for pid, (parent, _, cmd) in rows.items()
                if parent in sudo and cmd in (b"timeout", b"coreutils")}
    matches = [(pid, state) for pid, (parent, state, cmd) in rows.items() if parent in timeouts
               and (cmd == b"useradd" or (state == b"Z" and cmd == b"useradd <defunct>"))]
    if len(matches) != 1:
        return "unavailable"
    pid, state = matches[0]
    if state == b"Z":
        label = "exited"
    else:
        status = {b"R": "running", b"S": "sleeping", b"D": "uninterruptible"}.get(state)
        if status is None:
            return "unavailable"
        presence = "child" if any(parent == pid for parent, _, _ in rows.values()) else "live"
        label = f"{presence} {status}"
    phase = creator_diagnostic(r, account, deadline=deadline)
    return f"{label} phase {phase}" if time.monotonic() < deadline else "unavailable"


def creator_diagnostic(r, account, passwd_path=Path("/etc/passwd"), *, deadline=None):
    data = json.dumps((account.name, account.uid, str(account.home), str(passwd_path))).encode()
    try:
        result = r.run(sys.executable, "-IB", r.__file__, "--creator-diagnostic",
                     data=data, timeout=1, deadline=deadline, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return "unavailable"
    for label in ("absent", "account-only", "complete", "mismatch", "unavailable"):
        if result.returncode == 0 and result.stdout == (label + "\n").encode():
            return label
    return "unavailable"


def observe_creator(r):
    name, uid, home, passwd_path = json.load(sys.stdin)
    expected = os.fsencode(name), uid, os.fsencode(home)
    matches = 0
    exact = False
    with open(passwd_path, "rb") as local_passwd:
        for line in local_passwd:
            fields = line.rstrip(b"\n").split(b":")
            r.require(len(fields) == 7 and fields[0] and b"\0" not in line and b"\r" not in line
                      and fields[2].isdigit() and int(fields[2]) <= 4294967295
                      and fields[3].isdigit() and int(fields[3]) <= 4294967295)
            record = fields[0], int(fields[2]), fields[5]
            if record[0] == expected[0] or record[1] == uid:
                matches += 1
                exact = record == expected
    try:
        info = Path(home).lstat()
    except FileNotFoundError:
        if matches == 1 and exact:
            return "account-only"
        return "mismatch" if matches else "absent"
    if matches == 1 and exact and stat.S_ISDIR(info.st_mode) and info.st_uid == uid:
        return "complete"
    return "mismatch"


def provision(r, account) -> None:
    r.require(re.fullmatch(r"pals[a-f0-9]{12}", account.name)
              and 20000 <= account.uid <= 29999 and account.uid != os.getuid()
              and account.home == Path("/home") / account.name)
    r.require(r.records(account) == (None, None) and not any(
        r.present(path) for path in (account.home, account.linger, account.runtime)
    ) and r.manager_state(account) == b"inactive\n")
    skeleton = mkdtemp(dir="/tmp")
    try:
        argv = ("/usr/bin/timeout", "--foreground", "--kill-after=1s", "60s",
                "/usr/sbin/useradd", "--no-log-init", "--uid", str(account.uid), "--home-dir", str(account.home),
                "--create-home", "--skel", skeleton, "--gid", "users", "--password", "!", "--", account.name)
        provisional_sample, certified = "unavailable", False

        def capture():
            nonlocal provisional_sample, certified
            deadline = time.monotonic() + 1
            provisional_sample = creator_sample(r, account, deadline=deadline)
            certified = time.monotonic() < deadline  # Timestamp the already stored sample.

        timer = threading.Timer(45, capture)
        timer.daemon = True
        try:
            try:
                timer.start()
            except RuntimeError:
                pass
            result = r.admin(*argv, timeout=65, check=False)
        except subprocess.TimeoutExpired:
            print("fail creator-unconfirmed", flush=True)
            raise
        finally:
            finished_sample = provisional_sample if certified else "unavailable"
            timer.cancel()
    finally:
        # shortcut: a failed removal after a successful run is silent and leaves an empty folder on the runner,
        # which is disposable; make it fail if the check ever runs on a persistent host
        with suppress(OSError):  # a failed cleanup must not replace the creator failure in flight
            os.rmdir(skeleton)
    if not 0 <= result.returncode <= 124:
        print("fail creator-unconfirmed", flush=True)
    if result.returncode == 124:
        print(f"creator sample {finished_sample}", flush=True)
        phase = creator_diagnostic(r, account)
        print(f"creator diagnostic {'mismatch' if phase == 'account-only' else phase}", flush=True)
        print("fail creator-timeout", flush=True)
    result.check_returncode()
    r.require(r.lookup(account) == account)
