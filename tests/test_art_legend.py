"""Checks that the active README studio table describes the live art cues."""

import re
from itertools import dropwhile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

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
    in_block = False
    for line in readme.split("\n"):
        if fence:
            if re.fullmatch(rf" {{0,3}}{fence[0]}{{{len(fence)},}}[ \t]*", line):
                fence = ""
            lines.append("")
            continue
        if in_block or (not in_comment and re.match(r" {0,3}<!--", line)):
            in_block = "-->" not in line
            lines.append("")
            continue
        if not in_comment and re.match(r" {4}| {0,3}\t", line):
            lines.append(line)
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
            elif "|" in before:
                # Mark the row unsupported instead of turning a comment into a cell delimiter.
                visible += r"\|"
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
    section = readme_section(readme, "## Read the studio")
    lines = list(dropwhile(lambda line: not line.strip(" \t"), section.splitlines()))
    cell_pair = re.compile(r" {0,3}\|([^|]*)\|([^|]*)\|")
    header = cell_pair.fullmatch(lines[0].rstrip()) if lines else None
    if (not header or tuple(folded(cell) for cell in header.groups()) != ("what you see", "what it means")
            or len(lines) < 2 or not re.fullmatch(r" {0,3}\|\s*:?-{3,}:?\s*\|\s*:?-{3,}:?\s*\|", lines[1].rstrip())):
        raise ValueError("README.md needs the What you see / What it means table under '## Read the studio'. Restore its header and separator.")
    rows = []
    for line in lines[2:]:
        row = cell_pair.fullmatch(line.rstrip())
        if not row or r"\|" in line:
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
    problems = check_readme((ROOT / "README.md").read_text())
    assert not problems, "\n".join(problems)


def test_legend_does_not_count_hidden_or_mismatched_words():
    heading = "## Read the studio"
    header = "| WHAT YOU SEE | What it means |\n"
    separator = "| --- | --- |\n"
    cue, meaning = "coordinator ticket", "newly noticed thread"
    ticket = f"|{cue}|{meaning}|\n"
    clipboard = "| coordinator clipboard | checking a thread |\n"
    other_rows = "".join(
        f"| {left} | {right} |\n" for name, (left, right) in DRAWINGS.items()
        if name not in {"ticket", "clipboard"}
    )
    table = header + separator + other_rows + clipboard + ticket
    legend = heading + "\n\n" + table
    without = replace_text(legend, ticket, "")
    decoy = header + separator + ticket
    fenced = "   ```markdown\n<!--\n" + legend + "   ```` \t\n\n"
    commented = "<!--\n```markdown\n" + legend + "-->\n\n"
    for edited in (
        without,
        without + "\n" + decoy,
        without + "\n## Another section\n\n" + decoy,
        replace_text(legend, ticket, f"| {meaning} | {cue} |\n"),
        replace_text(legend, ticket, f"| A note | {meaning} |\n| Extra | {cue} |\n"),
        replace_text(legend, ticket, f"| {cue} | A thread |\n| {meaning} | Extra |\n"),
        replace_text(legend, ticket, f"| {cue} <!-- | --> | {meaning} |\n"),
        replace_text(legend, ticket, f"| {cue} <!-- | --> {meaning} |\n"),
        replace_text(legend, ticket, rf"| {cue} <!-- \| --> {meaning} |" + "\n"),
        fenced + without,
        commented + without,
        replace_text(legend, ticket, "<!-- hidden table break -->\n" + ticket),
        replace_text(legend, ticket, "```\nhidden table break\n```\n" + ticket),
    ):
        problem, = check_readme(edited)
        assert all(part in problem for part in ("README.md", "'ticket'", cue, meaning)), problem
    escaped = check_readme(replace_text(legend, ticket, rf"|{cue} \| {meaning}|" + "\n"))
    assert escaped, "escaped ticket separator accepted"
    problem, = escaped
    assert all(part in problem for part in ("README.md", "'ticket'", cue, meaning)), problem
    hidden_cue = replace_text(legend, clipboard, "| Note <!-- Coordinator clipboard --> | checking a thread |\n")
    problem = next(item for item in check_readme(hidden_cue) if "'clipboard'" in item)
    assert all(part in problem for part in ("coordinator clipboard", "checking a thread")), problem
    assert check_readme(fenced + commented + legend) == []
    assert check_readme(heading + "\n \t\n" + "".join("   " + line for line in table.splitlines(keepends=True))) == []

    for prefix in ("<!-- note -->", "   <!-- note\n-->"):
        for target, text, diagnostic in (
            ("heading", heading, "missing the exact heading"),
            ("header", header, "Restore its header and separator."),
        ):
            try:
                check_readme(replace_text(legend, text, prefix + text))
            except ValueError as error:
                assert heading in str(error) and diagnostic in str(error), error
            else:
                raise AssertionError(f"comment closing line accepted as {target}: {prefix!r}")
        assert check_readme(prefix + heading + "\n" + legend) == []

    inline = replace_text(legend, ticket, f"|{cue}|<!-- note -->{meaning}|\n")
    assert check_readme(inline) == []

    for indent in ("    ", "\t", " \t"):
        assert check_readme(indent + "<!--\n\n" + legend) == []
        for malformed in (
            replace_text(legend, header, "| Wrong label | What it means |\n"),
            replace_text(legend, separator, "| Text | Text |\n"),
            replace_text(legend, header, indent + header),
            replace_text(legend, separator, indent + separator),
            replace_text(legend, header + separator, indent + header + indent + separator),
            heading + "\n\n" + "".join(indent + line for line in table.splitlines(keepends=True)),
        ):
            try:
                check_readme(malformed)
            except ValueError as error:
                assert heading in str(error) and "What you see / What it means" in str(error), error
            else:
                raise AssertionError(f"malformed section or table was accepted: {indent!r}")
        problem, = check_readme(replace_text(legend, ticket, indent + ticket))
        assert all(part in problem for part in ("README.md", "'ticket'", cue, meaning)), problem

    try:
        check_readme(replace_text(legend, heading, heading + " notes"))
    except ValueError as error:
        assert "README.md" in str(error) and heading in str(error), error
    else:
        raise AssertionError("malformed section heading was accepted")
