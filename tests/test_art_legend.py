"""Checks that the active README studio table describes the live art cues."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
README = (ROOT / "README.md").read_text()

DRAWINGS = {
    "mascot": ("hat or robot topper", "model family"),
    "drawMascot": ("hat or robot topper", "model family"),
    "drawMini": ("small pals", "helpers"),
    "shell": ("wall color", "project name"),
    "poster": ("posters", "project name"),
    "shelf": ("shelf", "project name"),
    "look": ("curtains", "project name"),
    "clock": ("clock", "viewing screen"),
    "windowFrame": ("window", "day and evening"),
    "floorLamp": ("lamps", "time of day"),
    "stringLights": ("string lights", "time of day"),
    "desk": ("desk nameplate", "session name"),
    "hands": ("typing hands", "working"),
    "laptop": ("bright laptop", "working"),
    "smoke": ("smoke", "failed"),
    "flag": ("green flag", "finished"),
    "trophy": ("trophy", "pull request"),
    "mug": ("mug", "context window"),
    "ticket": ("coordinator ticket", "newly noticed thread"),
    "clipboard": ("coordinator clipboard", "checking a thread"),
    "frontDesk": ("front desk and bell", "need you"),
    "sleepZ": ("sleeping Zs", "idle"),
}


def active_readme(readme):
    # shortcut: top-level fences and HTML comments, revisit if the checked sections use nested blocks.
    lines, fence, in_comment = [], "", False
    for line in readme.split("\n"):
        if fence:
            if re.fullmatch(rf" {{0,3}}{fence[0]}{{{len(fence)},}}[ \t]*", line):
                fence = ""
            lines.append("")
            continue
        if not in_comment and (opening := re.match(r" {0,3}(`{3,}|~{3,})", line)):
            fence = opening[1]
            lines.append("")
            continue
        visible = ""
        while line:
            before, delimiter, line = line.partition("-->" if in_comment else "<!--")
            if not in_comment:
                visible += before
            if delimiter:
                in_comment = not in_comment
        lines.append(visible)
    return "\n".join(lines)


def readme_section(readme, heading):
    match = re.search(rf"^{re.escape(heading)}\n(.*?)(?=^##[ \t]|\Z)", readme, re.M | re.S)
    if not match:
        raise ValueError(f"README.md is missing the exact heading '{heading}'. Restore it or update the check.")
    return match[1]


def folded(text):
    return " ".join(text.casefold().split())


def has_phrase(text, phrase):
    return re.search(rf"(?<!\w){re.escape(folded(phrase))}(?!\w)", folded(text)) is not None


def legend_rows(readme):
    lines = readme_section(readme, "## Read the studio").lstrip("\n \t").splitlines()
    cell_pair = re.compile(r"\|([^|]*)\|([^|]*)\|")
    header = cell_pair.fullmatch(lines[0].strip()) if lines else None
    if (not header or tuple(folded(cell) for cell in header.groups()) != ("what you see", "what it means")
            or len(lines) < 2 or not re.fullmatch(r"\|\s*:?-{3,}:?\s*\|\s*:?-{3,}:?\s*\|", lines[1].strip())):
        raise ValueError("README.md needs the What you see / What it means table under '## Read the studio'. Restore its header and separator.")
    rows = []
    for line in lines[2:]:
        row = cell_pair.fullmatch(line.strip())
        if not row:
            break
        rows.append(row.groups())
    return rows


def check_legend(rows):
    problems = []
    for name, (cue, meaning) in sorted(DRAWINGS.items()):
        if not any(has_phrase(left, cue) and has_phrase(right, meaning) for left, right in rows):
            problems.append(f"README.md needs a legend row for '{name}' with '{cue}' on the left and '{meaning}' on the right.")
    return problems


def check_readme(readme):
    return check_legend(legend_rows(active_readme(readme)))


def replace_text(text, old, new):
    changed = text.replace(old, new, 1)
    assert changed != text, old
    return changed


def test_active_readme_legend():
    assert check_readme(README) == []


def test_legend_does_not_count_hidden_or_mismatched_words():
    ticket = re.search(r"^\| Coordinator ticket \|[^\n]*\n", README, re.M)[0]
    cue, meaning = (cell.strip() for cell in ticket.split("|")[1:3])
    without = replace_text(README, ticket, "")
    moved = replace_text(without, "\n## Who's who",
                         "\n| What you see | What it means |\n| --- | --- |\n" + ticket + "\n## Who's who")
    heading = "## Read the studio"
    legend = heading + "\n" + readme_section(README, heading)
    fenced = "   ```markdown\n<!--\n" + legend + "   ```` \t\n\n"
    commented = "<!--\n```markdown\n" + legend + "-->\n\n"
    for edited in (
        without,
        moved,
        replace_text(README, ticket, f"| {meaning} | {cue} |\n"),
        replace_text(README, ticket, f"| A note | {meaning} |\n| Extra | {cue} |\n"),
        replace_text(README, ticket, f"| {cue} | A thread |\n| {meaning} | Extra |\n"),
        replace_text(without, heading, fenced + heading),
        replace_text(without, heading, commented + heading),
        replace_text(README, ticket, "<!-- hidden table break -->\n" + ticket),
        replace_text(README, ticket, "```\nhidden table break\n```\n" + ticket),
    ):
        problem, = check_readme(edited)
        assert all(part in problem for part in ("README.md", "'ticket'", "coordinator ticket", "newly noticed thread")), problem
    hidden_cue = replace_text(README, "| Coordinator clipboard |", "| Note <!-- Coordinator clipboard --> |")
    problem = next(item for item in check_readme(hidden_cue) if "'clipboard'" in item)
    assert all(part in problem for part in ("coordinator clipboard", "checking a thread")), problem
    assert check_readme(replace_text(README, heading, fenced + commented + heading)) == []
    try:
        check_readme(replace_text(README, heading, heading + " notes"))
    except ValueError as error:
        assert "README.md" in str(error) and heading in str(error), error
    else:
        raise AssertionError("malformed section heading was accepted")
