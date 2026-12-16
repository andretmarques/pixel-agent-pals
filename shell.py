"""Recognize checks and direct or literal shell pull request commands in local logs."""
import itertools, re


CHECKS = re.compile(r"(?<![\w-])(?:test|tests|pytest|jest|vitest|mocha|rspec|tox|nox|tsc|lint|eslint|ruff|mypy|build|make|cargo|gradle|mvn|xcodebuild|ctest)(?![\w-])")
# Programs that only look at files, move them, print, install or steer the shell: a check's name after one of them is only mentioned.
LOOKERS = set("""grep egrep fgrep rg ag ack find fd ls tree cat bat head tail less more sed awk cut sort uniq wc diff cmp stat file du df echo printf cd pushd mkdir rmdir rm cp mv ln touch chmod
    chown tar zip unzip curl wget git gh which type command hash man open code vim nano test [ [[ for case select function export alias set unset read kill pkill pgrep ps rsync scp
    date basename dirname realpath pwd pip pip3 brew apt apt-get tee gzip sha256sum""".split())
INSTALLS, BUILDERS = {"install", "i", "add", "remove", "uninstall", "pip"}, {"make", "mvn", "gradle", "gradlew"}  # npm install jest runs no check, make install does
BEFORE = re.compile(r"\w+=.*|-.*|\d[\d.]*[smhd]?|[!{]|if|then|else|elif|while|until|do|time|env|sudo|nice|nohup|exec|timeout|caffeinate|xargs|rtk")  # words that may stand before the program
SHELL = re.compile(r"(?:^|[\s;&|(/])(?:ba|da|z)?sh(?!\S)[^;&|\n]*$")
SHELL_C = re.compile(r"\b(?:ba|da|z)?sh(?:\s+[\w+-]+)*\s+-\w*c\s*$")
ORDINARY = re.compile(r"""'[^']*'|"[^"\\]*(?:\\.[^"\\]*)*"|\\.|\$\(\([^()]*\)\)|(?<!\S)#[^\n]*""", re.S)
QUOTES = re.compile(r"""(?<![^ \t\n;&|])\$'(?:[^'\\]|\\.)*'|""" + ORDINARY.pattern, re.S)
HEREDOC_DELIMITER = r"(?P<quote>['\"]?)(?P<delimiter>[A-Za-z_]\w*)(?P=quote)"
WRITTEN = re.compile(r'"[^"<$]*\$\([^"<)]*(?=<<)|(?<![^ \t\n;&|])\(\((?:[\w \t=+*<-]|\([\w \t=+*<-]*\))*\)\)|'
                     + QUOTES.pattern + r"|(?<!<)<<(?!<)-?\s*" + HEREDOC_DELIMITER)  # <<EOF outside quotes or in "$(: the lines up to EOF are text, unless a shell reads them
SHELLS = {"sh", "bash", "dash", "zsh"}
OPAQUE_WORD = re.compile(r'''[\s;&|()<>`'"\\]''')
CREATION_TOKEN = re.compile(r"""([A-Za-z0-9_./:+-]+|'[A-Za-z0-9_./:+ -]+'|"[A-Za-z0-9_./:+ -]+")(?:[ \t]+|\Z)""")
COMMAND = 200_000  # characters of a command looked at


def _runs_check(command):
    """Whether a shell command runs a test, build or linter, and doesn't only mention one."""
    cut = len(command) > COMMAND
    command = command[:COMMAND]
    if not CHECKS.search(command):
        return False
    simple = not cut and not any(marker in command for marker in ("$(", "`", "#", "\\\n"))

    def reads(at):
        start = max(0, at - 100)
        if not SHELL.search(command, start, at):
            return False
        if not simple:
            return True
        head = command[start:at]
        separator = max(map(head.rfind, "\n;&|"))
        # A clipped window needs a newline after a plain prefix from the start of the command.
        if start and not ("\n" in head and row <= plain_prefix_rows):
            return True
        if separator >= 0:
            unquoted = QUOTES.sub(lambda token: " " * len(token[0]), head)
            if unquoted[separator] != head[separator] or "${" in unquoted[:separator]:
                return True
        segment = head[separator + 1:]
        words = segment.split()
        if (len(words) >= 2 and re.fullmatch(r"[\w./+ \t-]+", segment)
                and (separator < 0 or not re.search(r"['\"]", unquoted[:separator]))):
            program = words[0].split("/")
            operand = 2 if words[1] == "--" else 1
            if program[-1] in SHELLS and ".." not in program and len(words) > operand:
                script = words[operand]
                path = script.split("/")
                parts = [part for part in path if part not in ("", ".")]
                descriptor = segment[-1] not in " \t" and re.fullmatch(r"[0-9]+", words[-1])
                if (path[-1] not in ("", ".", "..") and ".." not in path
                        and not script.startswith(("-", "+")) and not descriptor
                        and not (script.startswith("/") and parts[0] in ("dev", "proc"))):
                    prefix = head[:separator + 1].rsplit("\n", 1)[-1]
                    delimiter = m[0][2:].removeprefix("-").lstrip(" \t")
                    if (row == plain_prefix_rows
                            and re.fullmatch(r"(?:[ \t]*[\w./+-][\w./+ \t-]*(?:&&|\|\||[;&|]))?", prefix)
                            and m.end() == starts[row] + len(lines[row].rstrip(" \t"))
                            and delimiter == m[1] + m[2] + m[1]):
                        return None  # Script input needs an exact first closer.
        if words[:2] == ["sudo", "-u"] and len(words) >= 3 and re.fullmatch(r"[\w.-]+", words[2]):
            words = words[3:]
        owner = next(itertools.dropwhile(BEFORE.fullmatch, words), "")
        if owner[:1] in ("'", '"') and owner.endswith(owner[0]):
            owner = owner[1:-1]
        else:
            owner = owner.removeprefix("\\")
        return not re.fullmatch(r"(?:[\w./-]*/)?(?:cat|echo)", owner)

    lines = command.split("\n")
    last, plain_prefix_rows = {}, 0
    for i, line in enumerate(lines):
        last[line.strip()] = i  # a text needs a closing line after its opener
        if simple and i == plain_prefix_rows and re.fullmatch(r"[\w./+ \t-]*", line):
            plain_prefix_rows += 1
    starts = list(itertools.accumulate((len(line) + 1 for line in lines), initial=0))
    dropped, row, at, m, inside = set(), 0, 0, WRITTEN.search(command), False
    dropped_text = False
    while m:  # over the whole command at once: a quote may span lines
        row, at = row + command.count("\n", at, m.start()), m.start()
        if inside and m[0][0] == '"':  # the " that ends a "$( with a text in it
            inside, m = False, WRITTEN.search(command, at + 1)
        elif m[2] and last.get(m[2], -1) > row and (reader := reads(at)) is not True:
            end = next(j for j in range(row + 1, len(lines)) if lines[j].strip() == m[2])
            if reader is None:
                closer = lines[end].lstrip("\t") if m[0].startswith("<<-") else lines[end]
                if closer != m[2]:
                    m = WRITTEN.search(command, m.end())
                    continue
            else:
                dropped_text = True
            dropped.update(range(row + 1, end + 1))
            row, at = end + 1, starts[end + 1]
            m = WRITTEN.search(command, at)
        else:
            inside, m = inside or (m[0][0] == '"' and m[0][-1] != '"'), WRITTEN.search(command, m.end())
    command = "\n".join(line for i, line in enumerate(lines) if i not in dropped)

    if simple and ("'" in command or '"' in command):
        residue = QUOTES.sub("", command)
        if ("'" in residue or '"' in residue) and command.count("<<") <= 1:
            if "<<" not in command or dropped_text:
                return False
            # An open quote can consume the opener up to the delimiter's first quote.
            if "<<" not in residue:
                opener = command.index("<<")
                line_start = command.rfind("\n", 0, opener) + 1
                if re.fullmatch(r"[ \t]*cat(?:[ \t]+>[ \t]*[\w./-]+)?[ \t]*", command[line_start:opener]):
                    hidden = WRITTEN.match(command, opener)
                    if hidden and hidden[2] and last.get(hidden[2], -1) > command.count("\n", 0, opener):
                        return False

    def plain(m):
        """A quoted text as one word, unless it is a command itself."""
        ansi = m[0].startswith("$'")
        inner = m[0][2 if ansi else 1:-1]
        if not ansi and m[0][0] in "\\#$":
            return " " if m[0] == "\\\n" or m[0][0] == "#" else "_"
        if SHELL_C.search(m.string, max(0, m.start() - 60), m.start()):
            return ORDINARY.sub(plain, m[0]) if ansi and re.search(r"""\\['"]""", inner) else f"\n{inner}\n"
        if m[0][0] == '"' and "$(" in inner:
            return "_" + inner[inner.index("$("):]
        return "_" if re.search(r"[\s;&|()`]", inner) else inner
    for part in re.split(r"[;&|(\n`]", QUOTES.sub(plain, command)):
        if not CHECKS.search(part):
            continue
        words = re.sub(r"[<>]+\s*\S*", " ", part).replace(")", " ").split()
        if _checks_words(words):
            return True
    return False


def _checks_words(words, *, direct=False):
    if direct:
        remaining, bounded = COMMAND + 1, []
        for word in words:
            remaining -= len(word) + 1
            if remaining < 0:
                break
            bounded.append(word)
        words = bounded
    words = list(itertools.dropwhile(BEFORE.fullmatch, words))
    if not words:
        return False

    if words[0] in (".", "source"):
        operand = 2 if words[1:2] == ["--"] else 1
        if len(words) <= operand or (operand == 1 and words[1].startswith("-")):
            return False
        leaf = words[operand].rsplit("/", 1)[-1]
        if not re.fullmatch(r"[\w+-][\w.+-]*", leaf):
            return False
        if "." in leaf and not leaf.endswith((".sh", ".bash", ".dash", ".ksh", ".zsh")):
            return False
        return bool(CHECKS.search(leaf))

    program = words[0].rsplit("/", 1)[-1] if direct else words[0]
    if re.fullmatch(r"(?:.*/)?python[\d.]*", program):
        if direct:
            return _python_check(itertools.islice(words, 1, None))
        if words[1:2] == ["-m"]:  # python3 -m pytest in shell text
            words = words[2:]
    name = words[0].rsplit("/", 1)[-1] if words else ""
    if name in LOOKERS or name not in BUILDERS and INSTALLS.intersection(words[1:2]):
        return False
    if name == "ssh" and len(words) == 2 and words[1] and not words[1].startswith("-"):
        return False
    if (name, words[1:2]) in (("npm", ["ls"]), ("docker", ["ps"])):
        return False
    if direct:
        if re.split(r"\s", name, maxsplit=1)[0] in SHELLS:
            return False
        operands = words[3:] if words[1:2] in (["-c"], ["-lc"]) else words[1:]
        return any(not OPAQUE_WORD.search(word) and CHECKS.search(word)
                   for word in itertools.chain((name,), operands))
    return bool(CHECKS.search(" ".join(words)))


def _python_check(args):
    """Classify the Python execution operand from bounded argv."""
    for word in args:
        if word == "-":
            return False
        if word == "--":
            word = next(args, "")
            break
        if not word.startswith("-"):
            break
        if word == "--check-hash-based-pycs":
            if next(args, "") not in ("always", "default", "never"):
                return False
            continue
        for index in range(1, len(word)):
            flag = word[index]
            if flag in "bBdEiIOPqRsSuvx":
                continue
            if flag not in "WXm":  # Includes -c, which runs inline code.
                return False
            value = word[index + 1:] or next(args, "")
            if flag == "m":
                return all(part.isidentifier() for part in value.split(".")) and bool(CHECKS.search(value))
            if not value.strip():
                return False
            break
    else:
        return False
    return bool(word and word != "-" and not OPAQUE_WORD.search(word) and CHECKS.search(word))


def _pr_create(words):
    return words[0].rsplit("/", 1)[-1] == "gh" and words[1:3] == ["pr", "create"]


STUDIO_CREATION_VALUE_OPTIONS = {"--title", "-t", "--body", "-b", "--body-file", "-F", "--base", "-B", "--head", "-H"}
PULL_CREATION_VALUE_OPTIONS = STUDIO_CREATION_VALUE_OPTIONS | {
    "--assignee", "-a", "--attach", "--label", "-l", "--milestone", "-m", "--project", "-p",
    "--recover", "--repo", "-R", "--reviewer", "-r", "--template", "-T",
}
PULL_ENDPOINT = re.compile(r"/?repos/[A-Za-z0-9._-]+/[A-Za-z0-9._-]+/pulls")
PULL_OPTION = re.compile(r"(-[XfF])(.*)|(--method|--field|--raw-field)(?:=(.*))?", re.S)
CAT_HEREDOC = re.compile(r"cat[ \t]*<<(?P<strip_tabs>-?)[ \t]*" + HEREDOC_DELIMITER
                         + r"(?:[ \t]+#[^\n]*|[ \t]*)\n")
HEREDOC_EXPANSION = re.compile(r"\\[\\$`]|([$`]|\\\Z)")


def _after_cat_heredoc(command, opener):
    pos = opener.end()
    while (line_end := command.find("\n", pos)) >= 0:
        line = command[pos:line_end]
        pos = line_end + 1
        if opener["strip_tabs"]:
            line = line.lstrip("\t")
        if line == opener["delimiter"]:
            return pos
        # A continued body line can change which physical line closes the heredoc.
        if not opener["quote"] and any(m[1] for m in HEREDOC_EXPANSION.finditer(line)):
            return None
    return None


def _pull_words_from_text(command):
    """Read one literal command, optionally after a plain cat heredoc."""
    words, fragments = [], []
    pos, end = 0, len(command)
    double_quoted = closed = heredoc = False
    while pos < end:
        ch = command[pos]
        pos += 1
        if ch == "\\":
            if pos == end:
                return []
            escaped = command[pos]
            if escaped == "\n":
                pos += 1
                continue
            if not double_quoted or escaped in '\\"$`':
                pos += 1
                ch = escaped
        elif double_quoted:
            if ch == '"':
                double_quoted = False
                continue
            if ch in "$`":
                return []
        elif ch in " \t\n":
            if fragments:
                words.append("".join(fragments))
                fragments.clear()
            if ch == "\n" and words:
                closed = True
            continue
        elif ch == "#" and not fragments:
            stop = command.find("\n", pos)
            pos = end if stop < 0 else stop
            continue
        elif closed:
            return []
        elif ch == "c" and not (words or fragments or heredoc) and (opener := CAT_HEREDOC.match(command, pos - 1)):
            pos = _after_cat_heredoc(command, opener)
            if pos is None:
                return []
            heredoc = True
            continue
        elif ch == "'":
            literal = ORDINARY.match(command, pos - 1)
            if not literal:
                return []
            fragments.append(literal[0][1:-1])
            pos = literal.end()
            continue
        elif ch == '"':
            double_quoted = True
            ch = ""
        elif ch in ";&|()<>`$*?[]{}~":
            return []
        if closed:
            return []  # An escaped word after the first command is still another command.
        fragments.append(ch)
    if double_quoted:
        return []
    if fragments:
        words.append("".join(fragments))
    return words


def _pull_made(command):
    if isinstance(command, str):
        if len(command) > COMMAND or "\0" in command:
            return False
        words = _pull_words_from_text(command)
    elif isinstance(command, list):
        remaining = COMMAND + 1
        for word in command:
            if not isinstance(word, str):
                return False
            remaining -= len(word) + 1
            if remaining < 0 or "\0" in word:
                return False
        words = command
    else:
        return False

    if not words:
        return False
    if _pr_create(words):
        args = itertools.islice(words, 3, None)
        for word in args:
            if word in ("-h", "--help", "--help=true"):
                return False
            if word in PULL_CREATION_VALUE_OPTIONS:
                next(args, None)
        return True
    if words[0].rsplit("/", 1)[-1] != "gh" or words[1:2] != ["api"]:
        return False

    endpoint = post = field = False
    args = itertools.islice(words, 2, None)
    for word in args:
        if option := PULL_OPTION.fullmatch(word):
            flag = option[1] or option[3]
            value = (option[2] or None) if option[1] else option[4]
            if value is None:
                value = next(args, "")
            if flag in ("-X", "--method"):
                if post or value != "POST":
                    return False
                post = True
            else:
                if not 0 < value.find("=") < len(value) - 1:
                    return False
                field = True
        elif endpoint or not PULL_ENDPOINT.fullmatch(word):
            return False
        else:
            endpoint = True
    return endpoint and (post or field)


def _argv_command(raw, *, exact):
    if not isinstance(raw, list) or not raw or any(not isinstance(word, str) or "\0" in word for word in raw):
        return ""
    if not raw[0].strip():
        return ""
    if raw[0].rsplit("/", 1)[-1] not in SHELLS:
        return raw
    if len(raw) < 3 or (exact and len(raw) != 3) or raw[1] not in ("-c", "-lc"):
        return ""
    return raw[2] if exact or raw[2].strip() else ""


def _creation_command(raw):
    command = _argv_command(raw, exact=True)
    if isinstance(command, list):
        return _creation_args(command)
    if not command or len(command) > COMMAND:
        return False
    script = command.lstrip(" \t")
    words = []
    pos = 0
    while pos < len(script):
        token = CREATION_TOKEN.match(script, pos)
        if not token:
            return False
        words.append(token[1])
        pos = token.end()
    return bool(words) and _creation_args(words, scripted=True)


def _creation_args(words, *, scripted=False):
    if not _pr_create(words):
        return False
    options = itertools.islice(words, 3, None)
    for option in options:
        if option in ("--fill", "-f", "--fill-first", "--fill-verbose", "--draft", "-d", "--no-maintainer-edit"):
            continue
        if option in STUDIO_CREATION_VALUE_OPTIONS:
            value = next(options, "")
            if scripted and value[:1] in ("'", '"'):
                value = value[1:-1]
            if not value.startswith("-") and value.strip():
                continue
        return False
    return True
