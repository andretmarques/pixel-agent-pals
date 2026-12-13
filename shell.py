"""Whether a shell command runs a test, build or linter."""
import itertools, re


CHECKS = re.compile(r"(?<![\w-])(?:test|tests|pytest|jest|vitest|mocha|rspec|tox|nox|tsc|lint|eslint|ruff|mypy|build|make|cargo|gradle|mvn|xcodebuild|ctest)(?![\w-])")
# Programs that only look at files, move them, print, install or steer the shell: a check's name after one of them is only mentioned.
LOOKERS = set("""grep egrep fgrep rg ag ack find fd ls tree cat bat head tail less more sed awk cut sort uniq wc diff cmp stat file du df echo printf cd pushd mkdir rmdir rm cp mv ln touch chmod
    chown tar zip unzip curl wget git gh which type command hash man open code vim nano test [ [[ for case select function export alias set unset read kill pkill pgrep ps rsync scp
    date basename dirname realpath pwd pip pip3 brew apt apt-get""".split())
INSTALLS, BUILDERS = {"install", "i", "add", "remove", "uninstall", "pip"}, {"make", "mvn", "gradle", "gradlew"}  # npm install jest runs no check, make install does
BEFORE = re.compile(r"\w+=.*|-.*|\d[\d.]*[smhd]?|[!{]|if|then|else|elif|while|until|do|time|env|sudo|nice|nohup|exec|timeout|caffeinate|xargs|rtk")  # words that may stand before the program
SHELL = re.compile(r"(?:^|[\s;&|(/])(?:ba|da|z)?sh(?!\S)[^;&|\n]*$")
SHELL_C = re.compile(r"\b(?:ba|da|z)?sh(?:\s+[\w+-]+)*\s+-\w*c\s*$")
QUOTES = re.compile(r"""'[^']*'|"[^"\\]*(?:\\.[^"\\]*)*"|\\.|\$\(\([^()]*\)\)|(?<!\S)#[^\n]*""", re.S)
WRITTEN = re.compile(r'"[^"<$]*\$\([^"<)]*(?=<<)|' + QUOTES.pattern + r"|(?<!<)<<(?!<)-?\s*(['\"]?)([A-Za-z_]\w*)\1")  # <<EOF outside quotes or in "$(: the lines up to EOF are text, unless a shell reads them
COMMAND = 200_000  # characters of a command looked at


def _runs_check(command):
    """Whether a shell command runs a test, build or linter, and doesn't only mention one."""
    command = command[:COMMAND]
    if not CHECKS.search(command):
        return False
    lines = command.split("\n")
    last = {line.strip(): i for i, line in enumerate(lines)}  # where each line is seen last: a text needs its closing line
    starts = list(itertools.accumulate((len(line) + 1 for line in lines), initial=0))
    dropped, row, at, m, inside = set(), 0, 0, WRITTEN.search(command), False
    while m:  # over the whole command at once: a quote may span lines
        row, at = row + command.count("\n", at, m.start()), m.start()
        if inside and m[0][0] == '"':  # the " that ends a "$( with a text in it
            inside, m = False, WRITTEN.search(command, at + 1)
        elif m[2] and last.get(m[2], -1) > row and not SHELL.search(command, max(0, at - 100), at):
            end = next(j for j in range(row + 1, len(lines)) if lines[j].strip() == m[2])
            dropped.update(range(row + 1, end + 1))
            row, at = end + 1, starts[end + 1]
            m = WRITTEN.search(command, at)
        else:
            inside, m = inside or (m[0][0] == '"' and m[0][-1] != '"'), WRITTEN.search(command, m.end())
    command = "\n".join(line for i, line in enumerate(lines) if i not in dropped)

    def plain(m):
        """A quoted text as one word, unless it is a command itself."""
        inner = m[0][1:-1]
        if m[0][0] in "\\#$":
            return " " if m[0] == "\\\n" or m[0][0] == "#" else "_"
        if SHELL_C.search(command, max(0, m.start() - 60), m.start()):
            return f"\n{inner}\n"
        if m[0][0] == '"' and "$(" in inner:
            return "_" + inner[inner.index("$("):]
        return "_" if re.search(r"[\s;&|()`]", inner) else inner
    for part in re.split(r"[;&|(\n`]", QUOTES.sub(plain, command)):
        if not CHECKS.search(part):
            continue
        words = list(itertools.dropwhile(BEFORE.fullmatch, re.sub(r"[<>]+\s*\S*", " ", part).replace(")", " ").split()))
        if words[1:2] == ["-m"] and re.fullmatch(r"(?:.*/)?python[\d.]*", words[0]):  # python3 -m pytest
            words = words[2:]
        name = words[0].rsplit("/", 1)[-1] if words else ""
        if name not in LOOKERS and (name in BUILDERS or not INSTALLS.intersection(words[1:2])) and CHECKS.search(" ".join(words)):
            return True
    return False
