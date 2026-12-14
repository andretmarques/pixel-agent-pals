"""Check that the shell test rejects a heredoc guard mutation in a disposable copy."""
import argparse
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path


def expected_failure(result: subprocess.CompletedProcess, root: Path, baseline_stderr: str) -> bool:
    header = "Traceback (most recent call last):"
    lines = result.stderr.splitlines()
    if result.returncode != 1 or lines.count(header) != 1 or lines[-1] != "StopIteration":
        return False
    start = lines.index(header)
    if lines[:start] != baseline_stderr.splitlines()[:start]:
        return False

    shell_test = "test_a_check_counts_only_when_it_runs"
    runs_assertion = 'assert [c for c in RUNS if not agents._runs_check(c)] == [], "these run one"'
    frames = [
        ("tests/test_agents.py", ("<module>",), "fn()"),
        ("tests/test_shell.py", (shell_test, "<listcomp>") if sys.version_info < (3, 12) else (shell_test,),
         runs_assertion),
        ("shell.py", ("_runs_check",),
         "end = next(j for j in range(row + 1, len(lines)) if lines[j].strip() == m[2])"),
    ]
    cursor = start + 1
    for name, functions, source in frames:
        path = root / name
        source_lines = path.read_text(encoding="utf-8").splitlines()
        locations = [i for i, line in enumerate(source_lines, 1) if line.strip() == source]
        if len(locations) != 1:
            return False
        for function in functions:
            frame = f'  File "{path}", line {locations[0]}, in {function}'
            if lines[cursor:cursor + 2] != [frame, f"    {source}"]:
                return False
            cursor += 2
            if re.fullmatch(r"    [ ~^]*[~^][ ~^]*", lines[cursor]):
                cursor += 1
    return cursor == len(lines) - 1


def export_tree(git, commit: str, root: Path) -> None:
    for entry in git("ls-tree", "-rz", "--full-tree", commit).split(b"\0")[:-1]:
        info, name = entry.split(b"\t", 1)
        mode, kind, oid = info.split()
        if kind != b"blob" or mode not in (b"100644", b"100755"):
            raise ValueError(f"unsupported tree entry {os.fsdecode(name)!r}")
        if any(part in (b"", b".", b"..") for part in name.split(b"/")):
            raise ValueError(f"invalid tree path {os.fsdecode(name)!r}")
        path = root / os.fsdecode(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        data = git("cat-file", "blob", oid.decode("ascii"))
        with path.open("xb") as file:
            file.write(data)
        path.chmod(int(mode[-3:], 8))


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="python3 _tools/check_heredoc_guard.py", add_help=False, allow_abbrev=False,
        description="Check committed source in a disposable copy. The baseline must pass "
                    "and the heredoc guard mutation must fail with StopIteration in the shell test.",
    )
    parser.add_argument("-h", "--help", action="store_true", help="show this help message and exit")
    if parser.parse_args().help:
        parser.print_help()
        return
    stage = "setup"
    try:
        checkout = Path(__file__).resolve().parents[1]
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}

        def git(*args):
            return subprocess.check_output(
                ["git", "--no-replace-objects", *args], cwd=checkout, env=env, stderr=subprocess.PIPE,
            )

        top = os.fsdecode(git("rev-parse", "--show-toplevel").removesuffix(b"\n"))
        if Path(top).resolve() != checkout:
            raise ValueError("the tool must be in the checkout's _tools directory")
        commit = git("rev-parse", "--verify", "HEAD^{commit}").decode("ascii").strip()
        # gettempdir may probe the current checkout by writing a file.
        configured_temp = env.get("TMPDIR") or env.get("TEMP") or env.get("TMP")
        for candidate in filter(None, (configured_temp, "/tmp")):
            parent = Path(candidate).resolve()
            if not any(path.samefile(checkout) for path in (parent, *parent.parents)):
                break
        else:
            raise ValueError("no temporary directory outside the checkout")
        with tempfile.TemporaryDirectory(prefix="pals-heredoc-", dir=parent) as scratch:
            root = Path(scratch).resolve()
            export_tree(git, commit, root)
            shell = root / "shell.py"
            before = shell.read_bytes()
            anchor = b"last.get(m[2], -1) > row"
            if before.count(anchor) != 1:
                raise ValueError("expected exactly one heredoc guard in copied shell.py")

            command = [sys.executable, "-E", "-B", "tests/test_agents.py"]
            env.update(TMPDIR=str(root), NO_COLOR="1")
            stage = "baseline"
            baseline = subprocess.run(command, cwd=root, env=env, capture_output=True, text=True)
            if baseline.returncode != 0 or baseline.stdout.splitlines()[-1:] != ["ok"]:
                raise ValueError(f"expected exit 0 and final stdout line 'ok', got exit {baseline.returncode}")

            stage = "mutation"
            shell.write_bytes(before.replace(anchor, b"last.get(m[2], -1) >= 0", 1))
            mutated = subprocess.run(command, cwd=root, env=env, capture_output=True, text=True)
            if not expected_failure(mutated, root, baseline.stderr):
                raise ValueError(f"expected the shell test's StopIteration traceback, got exit {mutated.returncode}")
            stage = "cleanup"
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{stage}: {error}\n")
    print(f"{commit}: baseline passed. test_a_check_counts_only_when_it_runs rejected the mutation with StopIteration.")


if __name__ == "__main__":
    main()
