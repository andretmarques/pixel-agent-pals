"""Opt-in browser checks through the standard discovery command."""
import os
from pathlib import Path
import subprocess
import sys


def test_studio_layout() -> None:
    enabled = os.environ.get("PALS_STUDIO_LAYOUT", "0")
    if enabled == "0":
        print("skip studio layout: set PALS_STUDIO_LAYOUT=1 to run the browser plate checks", file=sys.stderr)
        return
    if enabled != "1":
        print("error: PALS_STUDIO_LAYOUT must be 0 or 1", file=sys.stderr)
        raise SystemExit(2)
    command = [sys.executable, "-B"]
    if sys.flags.no_site:
        command.append("-S")
    command.extend([str(Path(__file__).with_name("check_studio_layout.py")), "--plates-only"])
    result = subprocess.run(command)
    if result.returncode:
        raise SystemExit(result.returncode)
