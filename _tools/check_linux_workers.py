"""Dispatch and validate the captured hosted Linux fixture workers."""
import hashlib
import io
import os
import re
import runpy
import time
from pathlib import Path
from tempfile import TemporaryDirectory

UPGRADE_STAGES = ("upgrade first", "upgrade replacement", "upgrade teardown")


def timings(r, result, labels, *, progress=False, inputs=False, report_failure=False):
    lines = result.stdout.split(b"\n")
    elapsed = []
    for label, line in zip(labels, lines):
        match = re.fullmatch(rb"pass " + label.encode() + rb" ([0-9]{1,3}\.[0-9]{3})s", line)
        if not match:
            if (progress or (report_failure and result.returncode)) and line == b"fail " + label.encode():
                r.report(f"fail {label}")
            break
        elapsed.append(match[1].decode())
        if progress:
            passed = f"pass {label} {elapsed[-1]}s"
            if result.returncode:
                r.report(passed)  # the child failed: a broken output must not replace that
            else:
                print(passed, flush=True)
    tail = lines[len(labels):]
    # The child's standard error stays out of this error, because the log is public and nothing cleans that text.
    # It is normally empty: the child's main() prints "fail check" and drops the error. A traceback there can hold
    # the studio key, since http.client quotes the requested path in InvalidURL.
    r.require(result.returncode == 0 and len(elapsed) == len(labels))
    if inputs:
        r.require(len(tail) == 2 and tail[1] == b"" and re.fullmatch(rb"inputs [a-f0-9]{64}", tail[0]))
        return tail[0].split(b" ")[1]
    r.require(tail == [b""])
    if not progress:
        for label, seconds in zip(labels, elapsed):
            print(f"pass {label} {seconds}s", flush=True)


def run_fixture(r, account, archive, mode):
    r.write_fixture(account, "check.py", Path(r.__file__).read_bytes())
    r.write_fixture(account, "source.tar.gz", archive)
    result = r.as_fixture(account, r.PYTHON, "-IB", str(account.home / "check.py"),
                          r.FIXTURE_SWITCHES[mode], str(account.uid), mode=mode, timeout=240, check=False)
    digest = timings(r, result, r.FIXTURE_STAGES, progress=True, inputs=mode == "both")
    if mode == "both":
        upgrade(r, account, digest)


def run_mixed(r, account, archive_digest):
    try:
        cwd = Path(r.__file__).resolve().parents[1]
        sha = os.environ["EXPECTED_SHA"]
        r.require(r.run("git", "rev-parse", "HEAD", cwd=cwd).stdout == sha.encode() + b"\n")
        script = r.run("git", "show", f"{sha}:_tools/check_mixed_startup.py", cwd=cwd).stdout
        r.write_fixture(account, "mixed.py", script)
        result = r.as_fixture(account, r.PYTHON, "-IB", str(account.home / "check.py"),
                              "--mixed", str(account.uid), data=f"{sha} {archive_digest}".encode(),
                              timeout=120, check=False)
        timings(r, result, ("pointer", "combined"))
    except BaseException:
        r.report("fail mixed")
        raise


def upgrade(r, account, digest):
    deadline = time.monotonic() + 90
    cwd = Path(r.__file__).resolve().parents[1]
    system = {"PATH": r.SYSTEM_PATH, "GIT_NO_REPLACE_OBJECTS": "1"}

    def invoke(*args, **options):
        return r.run(*args, deadline=deadline, **options)

    def checkout(*args):
        return invoke("/usr/bin/git", *args, cwd=cwd, env=system, timeout=15).stdout

    sha = os.environ.get("EXPECTED_SHA", "")
    r.require(re.fullmatch(r"[a-f0-9]{40}", sha) and checkout("rev-parse", "HEAD") == sha.encode() + b"\n")
    helper = "check_install_archives.py"
    scripts = {name: checkout("show", f"{sha}:_tools/{name}") for name in (helper, "check_linux_upgrade.py")}
    r.require(all(scripts.values()))
    helper_path = Path(r.__file__).with_name(helper)
    r.require(helper_path.read_bytes() == scripts[helper])
    checks = runpy.run_path(str(helper_path), init_globals={"r": r})
    revisions = checks["UPGRADE_REVISIONS"]
    hashes = [digest]
    with TemporaryDirectory() as root:
        git = checks["archive_git"](Path(root), checkout, invoke, system, "andretmarques/pixel-agent-pals", revisions)
        for index, (revision, expected) in enumerate(revisions, 1):
            r.require(git("rev-parse", f"{revision}^{{commit}}").strip() == revision.encode())
            body = git("archive", "--format=tar.gz", f"--prefix={r.PREFIX}", revision)
            checks["validated_payload"](io.BytesIO(body), expected, checks["UPGRADE_INSTALLER"])
            scripts[f"upgrade-{index}.tar.gz"] = body
            hashes.append(hashlib.sha256(body).hexdigest().encode())
    r.require(len(set(hashes[1:])) == 2)
    for name, body in scripts.items():
        r.write_fixture(account, name, body, deadline=deadline)
    r.require(r.lookup(account) == account and r.runtime_present(account, private=True))
    r.check_linger(account)
    r.require(r.manager_state(account, deadline) == b"active\n")
    r.remaining(deadline, 90)
    result = r.as_fixture(account, r.PYTHON, "-IB", str(account.home / "check.py"), "--upgrade", str(account.uid),
                          mode="upgrade", data=b" ".join(hashes), timeout=110, check=False)
    timings(r, result, UPGRADE_STAGES, report_failure=True)
