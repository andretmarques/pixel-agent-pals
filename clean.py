"""The one cleaning step for log text that reaches the page."""
import html, re, unicodedata
from ipaddress import IPv6Address
from itertools import chain


NAME = 60  # longest made-up name
SEG = r"/[^/\s\"'`;|&<>()$*?\\,:=]+"
PATH = re.compile(r"(?<![\w.~/-])(?:~(?:%s)+|(?:%s){2,})" % (SEG, SEG))  # unquoted: absolute two folders deep, or under ~
QUOTED = re.compile(r"[\"'](~?/[^\"'\n]+)[\"']")  # quoted, so a folder name may hold spaces


TITLE_NUMERIC = re.compile(r"&#(?:[0-9]+|[xX][0-9a-fA-F]+);?")


def _prefix(said, *, decode):
    """Collect enough cleaned characters to decide the display cut."""
    remaining = 2 * PREFIX + 1
    start, size, parts = 0, len(said), []
    while start < size and remaining:
        end = min(start + remaining, size)
        if decode and end < size:
            amp = said.rfind("&", start, end)
            if amp > start:
                end = amp
            elif amp == start:
                numeric = TITLE_NUMERIC.match(said, start)
                if numeric:
                    end = max(end, numeric.end())
                elif remaining < 34:
                    # Named references use at most 32 characters between & and ;.
                    end = min(start + 34, size)
                    following = said.find("&", start + 1, end)
                    if following >= 0:
                        end = following
        block = said[start:end]
        text = INVISIBLE.sub("", html.unescape(block) if decode else block)
        if not parts:
            text = text.lstrip()
        if text:
            parts.append(text[:remaining])
            remaining -= min(len(text), remaining)
        elif "&" not in block:
            # Skip exact copies of a block that contributed no text.
            while said.startswith(block, end):
                end += len(block)
        start = end
    return "".join(parts)


def _title(value, derived=False):
    """A title as the page shows it, cleaned as a request is and condensed when Claude Code wrote it, or None when it has nothing to read in it."""
    try:
        head = _head(value, decode=True)
    except ValueError:
        return None  # The interpreter rejected a numeric reference needed for the title.
    title = _fit(_shorten(head))
    title = _condense(title) if derived else title
    return title if any(c.isalnum() for c in title) else None


def _head(said, *, decode=False):
    """The first PREFIX characters without hidden marks or leading whitespace, and without the word the cut splits: half a login shows half a password."""
    said = _prefix(said, decode=decode)
    if len(said) <= PREFIX:
        return said
    keep = re.match(r"(?s).*\s", said[:PREFIX + 1])  # back to the last space: a wide mark can sit inside a login or a link
    if keep:
        return keep[0]
    head = said[:PREFIX]
    guard = re.search(r"[:\uff1a\ufe55@\uff20\ufe6b(\[]", head)
    if not guard:
        return head
    # A marker beyond the visible head can still make the whole candidate a login.
    if guard[0] != "：" or len(said) > 2 * PREFIX:
        return ""
    left, _, right = head.partition("：")
    if (left[:1].isalpha() and right[:1].isalpha()
            and all(_prose_char(c) for c in left)
            and all(_prose_char(c) for c in right)
            and all(_prose_char(c) for c in said[PREFIX:])):
        return head
    return ""


def _prose_char(char):
    return not char.isascii() and (char.isalpha() or unicodedata.category(char).startswith("M"))


def _asked(said, decode=html.unescape):
    """What the person asked, from a user record's text, in one pass over its leading tagged blocks: a command with its
    arguments, a relayed note, else the text after the blocks. Shell lines and Claude Code's own blocks are skipped.
    Empty when nothing is left or a tag never closes."""
    i, name, args = 0, "", ""
    while True:
        while i < len(said) and said[i].isspace():
            i += 1
        tag = TAG.match(said, i)
        if not tag:
            return decode(" ".join(filter(None, (name, args))) if name else said[i:].strip())
        end = said.find(f"</{tag[1]}>", tag.end())
        if end < 0:
            return ""
        inner = said[tag.end():end]
        if tag[1] == "command-name":
            name = inner.strip()
        elif tag[1] == "command-args":
            args = inner.strip()
        elif tag[1] == "relay" and "<note>" in inner and "</note>" in inner:
            return decode(inner.split("<note>", 1)[1].split("</note>", 1)[0].strip())
        i = end + len(tag[1]) + 3


TAG = re.compile(r"<([\w-]+)[^>]*>")
MARKERS = re.compile(r"\[(?:Image #\d+|Pasted text #\d+(?: \+\d+ lines)?)\]|(?<![\w/*])\*\*(?=[^\s*/])|(?<=[^\s*/])\*\*(?![\w/*])")  # what Claude Code puts in for a picture or a paste, and bold (not the stars of a file pattern)
LINKS = re.compile(r"!?\[([^\]]{0,200})\]\([^)\s]*\)")  # a Markdown link shows its text
MARKS = re.compile(r"^(?:\s|>|#+(?=\s)|[-*+•](?=\s)|\d{1,3}[.)](?=\s|$)|\[[ xX]\](?=\s|$)|__)*")  # a quote, heading, bullet, checkbox, number or bold at a line's start
INVISIBLE = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f​﻿‪-‮⁦-⁩]")  # control characters, and marks that hide or reverse text; the joiner stays for emoji and Indic scripts
FILES = "js|jsx|ts|tsx|py|md|json|ya?ml|html|css"  # a name with one of these endings, in any case, is a file and no site
ENDS = "\\s，。！？；：、（）「」『』《》【】—…"  # what ends an address
AT = "@＠﹫"  # the at-sign, full-width and small
LOCATIONS = re.compile(  # shortcut: an unquoted folder name with a space is cut at the space, since prose cannot tell where it ends
    r"(?:[a-zA-Z][a-zA-Z0-9+]{0,30}://|(?:(?<![/\\~])|(?<=//))(?=[wW]{3}\.[\w-]+\.\w))(?P<address>[^" + ENDS + "]+)"
    r"|(?<!\w)(?P<q>[\"'])(?P<quoted>~(?:/[^/\"'\n]+)+|(?:/[^/\"'\n]+){2,})/?(?P=q)"  # a quoted folder name may hold spaces
    "|" + PATH.pattern + "/?")
# After LOCATIONS, match a bare site followed by /, ? or #, or a login before a site, even at the end of the text.
# A user name and password before the site go with the match, and a port of digits before / is no password. Labels, parts, the user name and the password are capped, so each start does bounded work.
_LABELS = r"(?:[\w-]{1,63}\.){1,29}"
_HOST = r"(?:" + _LABELS + r"(?!(?i:" + FILES + r")\.?[/?#:])[^\W\d_]{2,24}\.?|(?i:localhost)|\d{1,3}(?:\.\d{1,3}){3}(?!/\d))(?::\d+)?"
_SITE = r"(?:(?:" + _LABELS + r"[\w-]{1,63}|(?i:localhost))(?::\d+)?)"  # any dotted site: a password makes it an address
_NO_OPENER = r"(?![(\[{<\"'`])"
_START = r"(?:(?<![\w/\\~-])(?<![\w-]\.)|(?<=//))" + _NO_OPENER
_NAMED = r"[^" + ENDS + r"/?#:" + AT + r"]{0,200}"
_ASCII = "[^" + ENDS + "?#:" + AT + "\x80-\U0010ffff]{0,200}"  # a user name before a full-width colon: in Chinese or Japanese, a word before one is a label
_V6 = r"\[[\da-fA-F:.]{2,45}\](?::\d+)?"  # an IPv6 address in brackets, after a login only
_V6_ENTRY = (r"(?:(?<=\[)(?=(?![^\]]{0,45}::[^\]]{0,45}::)[^\]]{0,45}(?<!:)::(?!:)"
             r"|(?:[^:\]]{0,5}:){7}|(?:[^:\]]{0,5}:){6}[^:\]]{0,5}\.)|(?<=:))")
_V6_REST = r"[\da-fA-F]{0,4}(?::[\da-fA-F]{0,4}){0,7}(?:\.[\d.]{0,12})?\](?=[/?#:,;.!)" + ENDS + r"]|$)"
# A login may follow a slash. Neither match starts inside a bracketed IPv6 address.
_LSTART = r"(?!" + _V6_ENTRY + _V6_REST + r")(?:" + _START + r"|(?<=/)" + _NO_OPENER + ")"
# shortcut: a site of one label (db) is not read as a login, and after https:// a login ends at its first /, ? or #, where the path starts. Upgrade when such names show.
# A login is a user name (it may hold a /), a colon (full-width or small too), a password and an at-sign before any site, whatever follows the site: an email has no password, so it stays.
# Four ways in: an email or nothing before a site and a path; a login up to the first at-sign before a site and a path; a password without / up to the first at-sign before a site that ends there;
# else a password that holds / ? # only before its first at-sign before a site. The last two read on to the last at-sign before the path, as a password may hold one.
_TAIL = r"(?:[^" + ENDS + r"/?#\\]{0,200}[" + AT + r"](?=\w|" + _V6 + r"))?"  # on to the last at-sign before the path
_USERNAME = r"[^" + ENDS + r"?#:" + AT + r"]{0,200}"
_LOGIN = _LSTART + r"(?:" + _USERNAME + ":|" + _ASCII + "[：﹕])" + r"(?!\d+[/?#])"
_HOST_PATH = _HOST + r"[/?#]"
_SITE_OR_V6 = r"(?:" + _SITE + "|" + _V6 + ")"
_BARE_PATH = _START + r"(?:" + _NAMED + r"[" + AT + r"](?=" + _HOST_PATH + r")|(?=" + _HOST_PATH + r"))"
_LOGIN_PATH = _LOGIN + r"\S{0,200}?[" + AT + r"](?=" + _HOST_PATH + r"|" + _V6 + r"[/?#])"
_LOGIN_END = _LOGIN + r"[^\s/]{0,200}?[" + AT + r"](?=" + _SITE + r"\.*(?![\w." + AT + r"-])(?!:\S))" + _TAIL
_LOGIN_FALLBACK = (_LOGIN + r"(?:[^\s" + AT + r"]|[" + AT + r"](?!" + _SITE_OR_V6 + r")){0,200}"
                   + r"[" + AT + r"](?=" + _SITE_OR_V6 + r")" + _TAIL)
BARE = re.compile(r"(?:" + "|".join((_BARE_PATH, _LOGIN_PATH, _LOGIN_END, _LOGIN_FALLBACK))
                  + r")(?P<address>[^" + ENDS + "]+)")
SENTENCE = re.compile(r"(?<!\.[^\W\d_])[.!?]+(?=\s|$)|[。！？।॥۔؟]+")  # not the dot of "e.g." or "U.S."
HONORIFIC = re.compile(r"(?:^|(?<=[\s/(]))(?:Dr|Mr|Mrs)$")
PLAIN_CONTINUATION = re.compile(r"(?: [A-Za-z ]*\.?)?")
PREFIX, SENTENCE_MIN = 4000, 8  # characters of a request read; shortest sentence
OPENS = {")": "(", "]": "[", "}": "{", ">": "<"}  # a closing bracket and the one that opens it
ADDRESS_MARKS = ("*", "**", "__")
BRACKETED_HOST = re.compile(r"(?<!\S)" + _V6 + r"\Z")
ADJACENT_SITE = re.compile(r"/[A-Za-z0-9]+/(?:<colon>|:)[A-Za-z0-9]{1,200}@(" + _HOST + r")")


def shorten_log_text(said: str) -> str:
    """Decode selected raw log text once and remove hidden marks before shortening."""
    return _shorten(INVISIBLE.sub("", html.unescape(said)))


def _shorten(said):
    """Cut addresses to their sites and paths to their last parts in prepared text.

    Scan schemes, www. and slash paths before bare sites.
    """
    first_cut = len(said)

    def scan(pattern, text, original):
        records = []
        shift = 0

        def replace(m):
            nonlocal shift, first_cut
            pending = []
            replacement = _location(m, original, pending, unshifted=m.end() <= first_cut)
            delta = len(replacement) - (m.end() - m.start())
            start, width, mark = pending[0] if pending else (m.start(), None, "")
            if pattern is LOCATIONS:
                # After a cut, a duplicate can match the original text at the wrong offset.
                if delta and m.start() < first_cut:
                    first_cut = m.start()
                # Both lists use coordinates in the output of this scan.
                left = start + shift
                right = m.start() + shift + len(replacement)
                insertion = m.start() + shift + width if width is not None else None
                records.append((left, right, 0, insertion, mark))
                shift += delta
            else:
                insertion = m.start() + width if width is not None else None
                records.append((start, m.end(), delta, insertion, mark))
            return replacement

        return pattern.sub(replace, text), records

    first, first_records = scan(LOCATIONS, said, None)
    plain, second_records = scan(BARE, first, said)
    return _display(plain, first_records, second_records)


def _display(plain, first, second):
    edits = []
    i = j = end = shift = 0
    while i < len(first) or j < len(second):
        if j == len(second) or (i < len(first) and first[i][0] <= second[j][0]):
            left, right, delta, insertion, mark = first[i]
            i += 1
        else:
            left, right, delta, insertion, mark = second[j]
            j += 1
        if left < end or right <= left:
            return plain
        if insertion is not None or mark:
            if insertion is None or mark not in ADDRESS_MARKS:
                return plain
            position = insertion + shift
            if (not 0 <= left + shift < position <= right + shift + delta <= len(plain)
                    or (edits and position <= edits[-1][0])):
                return plain
            edits.append((position, mark))
        end = right
        shift += delta

    if not edits:
        return plain
    parts = []
    start = 0
    for position, mark in edits:
        parts.extend((plain[start:position], mark))
        start = position
    parts.append(plain[start:])
    return "".join(parts)


def _after_bracketed_host(text, end):
    if not end or text[end - 1] != "]":
        return False
    host = BRACKETED_HOST.search(text, max(0, end - 47), end)
    if host is None:
        return False
    try:
        IPv6Address(host[0][1:-1])
    except ValueError:
        return False
    return True


def _whole_token(text, start, end):
    return ((start == 0 or text[start - 1].isspace())
            and (end == len(text) or text[end].isspace()))


def _location(m, original=None, pending=None, *, unshifted=False):
    if m["address"]:  # only the site: the rest can hold a key
        body = m["address"]
        address = body.rstrip(")]}>\"'`.,;:!?*_")
        if body[:1] == "[" and "]" in body and "]" not in address:  # an IPv6 address keeps its bracket
            address = body[:body.find("]") + 1]
        parts = re.split(r"[/?#\\]", address, maxsplit=1)
        site = re.split("[%s]" % AT, parts[0])[-1 if m.re is LOCATIONS else 0]  # BARE starts at the site; a web address ends its login at the last at-sign
        site = re.sub(r"(?i)^www\.", "", re.match(r"\[[\da-fA-F:.]*\]" + (r"(?::\d+)?" if m.re is BARE else "") + r"|[\w.-]*", site)[0])
        # A folder reduced to its last part in the first pass can look like prose.
        if (m.re is BARE and m[0] == body
                and site.endswith(".") and body.startswith((site + "/", site + ":"))
                and PLAIN_CONTINUATION.fullmatch(m.string, m.end())
                and original is not None and original.endswith(m.string[m.start():])):
            site = site[:-1]
        tail = body[len(address):]
        if len(parts) > 1:  # after a path the key can end in _ or *, or close a bracket it opened
            marks = tail.rstrip(",.!?")
            tail = "".join(c for c in tail if c not in "_*" and OPENS.get(c, "\n") not in address)
            if (pending is not None and marks in ADDRESS_MARKS and site
                    and address[len(parts[0])] == "/" and address[-1].isalnum()
                    and m[0][:5].lower() != "file:" and not any(c in address for c in "?#\\" + AT)
                    and "*" not in parts[1] and "__" not in parts[1]
                    and (m.re is not BARE or m[0] == body)):
                start = m.start() - len(marks)
                if m.re is BARE and body.startswith("_"):
                    # The bare match can start inside the opening marks.
                    start = m.start() if marks == "__" and body[2:3].isalnum() else -1
                if (start >= 0 and (start == 0 or m.string[start - 1].isspace())
                        and m.string[start:start + len(marks)] == marks):
                    pending.append((start, len(site), next(mark for mark in ADDRESS_MARKS if mark == marks)))
        if m.re is BARE:
            start, end = m.span()
            if (re.fullmatch(r":[0-9]{1,5},/[A-Za-z0-9]{1,200}@", m.string[start:m.start("address")])
                    and _after_bracketed_host(m.string, start)):
                return "," + site + tail
            if (unshifted and m[0] == body and parts[0] == site and original is not None
                    and _whole_token(m.string, start, end) and original.startswith(body, start)
                    and _whole_token(original, start, end)):
                adjacent = ADJACENT_SITE.fullmatch(body, len(site))
                if adjacent:
                    host = adjacent[1]
                    _, dot, ending = host.rpartition(".")
                    if (dot and ending.isalpha() and not re.fullmatch(FILES, ending, re.I)
                            and not host.lower().startswith("www.")):
                        return site + "/" + host
        return (site or (m[0][:5].lower() == "file:" and re.split(r"[?#]", address)[0].rstrip("/").rsplit("/", 1)[-1]) or "link") + tail
    if m["quoted"]:
        return m["q"] + m["quoted"].rstrip("/").rsplit("/", 1)[-1] + m["q"]
    body = m[0].rstrip(".!")
    leaf = body.rstrip("/").rsplit("/", 1)[-1] or m[0]
    if (_after_bracketed_host(m.string, m.start())
            and (m.end() == len(m.string) or m.string[m.end()].isspace())
            and re.fullmatch(r"(?:/[\w.-]+){2,}", body)):
        leaf = "/" + leaf
    return leaf + m[0][len(body):]  # the sentence's own dot stays


def _fit(said):
    """At most NAME characters: cut at a space only when more than half is kept, and never after a joiner."""
    said = " ".join(said.split())
    if len(said) <= NAME:
        return said
    head = said[:NAME - 1]
    space = head.rfind(" ")
    return (head[:space] if space * 2 > NAME else head).rstrip("‍") + "…"


def _honorific_period(line, stop):
    start = stop.start()
    if stop[0] != "." or not HONORIFIC.search(line, max(0, start - 4), start):
        return False
    i = stop.end()
    while i < len(line) and line[i].isspace():
        i += 1
    initial = line[i:i + 1]
    return initial.isalpha() and initial.isupper()


def _headline_lines(said, *, protect=False):
    visible = LINKS.sub(r"\1", said)
    comparison = visible
    if protect and visible != said:
        comparison = LINKS.sub(lambda m: re.sub(r"\S", "x", m[1]), said)
    for pattern in (MARKERS, INVISIBLE):
        if visible == comparison:
            visible = comparison = pattern.sub("", visible)
            continue
        # A label can contain markup, so cut both strings where the visible text matches.
        keep = []
        start = 0
        for match in pattern.finditer(visible):
            keep.append(slice(start, match.start()))
            start = match.end()
        keep.append(slice(start, None))
        visible = "".join(visible[span] for span in keep)
        comparison = "".join(comparison[span] for span in keep)

    for line, masked in zip(visible.splitlines(), comparison.splitlines()):
        if line.lstrip().startswith(("```", "~~~")):
            continue
        left, right = MARKS.match(line).end(), len(line.rstrip())
        line = line[left:right]
        if any(c.isalnum() for c in line):
            yield line, masked[left:right]


def _work_after_greeting(first, lines):
    line, comparison = first
    opening = GREETING_SENTENCE.match(line)
    if not opening or opening[0] != comparison[:opening.end()]:
        return

    rest = line[opening.end():].lstrip()
    offset = len(line) - len(rest)
    for line, comparison in chain(((rest, comparison[offset:]),), lines):
        start = 0
        for end in chain((stop.end() for stop in SENTENCE.finditer(line)), (len(line),)):
            if start == end:
                break
            segment = line[start:end]
            # Use one stop for the filler check, including at the end of unpunctuated text.
            probe = segment.lstrip().rstrip(".!?？") + "."
            if segment != comparison[start:end] or not FILLER.fullmatch(probe):
                yield line[start:].lstrip()
                break
            start = end


def _headline(said, *, panel=False):
    """Fit the first readable sentence of a prepared request, keeping the opening in panel previews."""
    said = _head(said)
    lines = _headline_lines(said, protect=not panel)
    first = next(lines, None)
    if first is None:
        return ""
    work = () if panel else _work_after_greeting(first, lines)
    for candidate, after_greeting in chain(((line, True) for line in work), ((first[0], False),)):
        line = _shorten(candidate)
        for stop in SENTENCE.finditer(line):
            if stop.end() >= SENTENCE_MIN and not _honorific_period(line, stop):
                line = line[:stop.end()]
                break
        fitted = _fit(line)
        if after_greeting and not FILLER.match(fitted):
            fitted = _fit(_after_opening(fitted))
        if not after_greeting or _condense(fitted):
            return fitted
    return ""


LONG = 16  # longest name cut to one word: 15 letters and "…" fit one line of a 155 px desk name
SHORT = 24  # longest condensed name: two lines of a 155 px desk name at 1.0625rem bold (390x844, and 12 agents at 1180x820)
# Skip "would you like (me) to" as polite filler. Require [,!.]+ immediately after greeting "there" and whitespace or end after that to keep "there is" and "there.py". Strip any dangling zero-width joiner before the ellipsis.
GREETING = r"(?:hi|hey|hello)(?: claude| there(?=[,!.]+(?:\s|$)))?"
GREETING_SENTENCE = re.compile(GREETING + r"[.!]+(?=\s|$)", re.I)
FILLER = re.compile(rf"(?i)(?:(?:please|pls|kindly|{GREETING}|would you like (?:me )?to|(?:can|could|would|will) (?:you|we)|i(?:['’]d| would) like (?:you )?to"
                    r"|i (?:want|need) (?:you )?to|we need to|let['’]?s|help me|go ahead and)(?=[\s,!.:;]|$)[\s,!.:;]*)+")
SMALL = set("a an the and or but nor for to of in on at by with from into about as so than that which who where when while if is are was be "
            "your my our its their this these those".split())  # words a cut name does not end on


def _after_opening(rest):
    rest = rest.rstrip("?？")
    first = rest.split(" ", 1)[0].rstrip(",!.:;")
    if first.islower() and all(part.isalpha() for part in re.split("['’]", first)):
        return rest[0].upper() + rest[1:]
    return rest


def _condense(said):
    """Drop a polite opening and keep a readable derived name of at most SHORT characters."""
    rest = FILLER.match(said)
    rest = said[rest.end():] if rest else said
    if rest != said and any(c.isalnum() for c in rest):
        said = _after_opening(rest)
    cut = _cut_name(said)
    if cut or len(said) <= SHORT:
        return cut
    first = said.split(" ", 1)[0]
    start = next((i for i, c in enumerate(first) if c.isalnum()), -1)
    return _cut_name(said[start:]) if start >= LONG - 1 else ""


def _cut_name(said):
    if len(said) > SHORT:
        space = said.rfind(" ", 0, SHORT)
        head = said[:SHORT - 1]
        if (0 < space and space * 2 <= SHORT and said.find(" ") == space
                and any(c.isalnum() for c in head[:space])
                and any(c.isalnum() for c in head[space + 1:])):
            said = head
        else:
            words = said[:space].split(" ") if space > 0 else [said]
            while len(words) > 1 and words[-1].rstrip(",;:").lower() in SMALL:
                words.pop()
            said = " ".join(words) if len(words) > 1 else words[0][:LONG - 1]
        said = said.rstrip(",;:-–—\u200d") + "…"
    return said if any(c.isalnum() for c in said) else ""


SGR = re.compile(r"(?:\x1b\[|\x9b)[0-9:;]{0,64}m")
PANEL_HIDDEN = re.compile(r"(?!\s)" + INVISIBLE.pattern)
PANEL_ADDRESS = re.compile("[" + AT + ":：﹕]")
PANEL_NUMERIC = re.compile(r"&#(?:([0-9]+)|[xX]([0-9a-fA-F]+));")
PANEL_BAD_NUMERIC = re.compile(r"&#(?![0-9]+;|[xX][0-9a-fA-F]+;)")


def _panel_entity(match):
    digits = (match[1] or match[2]).lstrip("0")
    code = int(digits or "0", 10 if match[1] else 16) if len(digits) <= 3 else -1
    # HTML drops some controls and maps C1 CSI and NEL to punctuation. Inspect them as written.
    return chr(code) if 0 <= code < 32 or code in (0x85, 0x9b) else match[0]


RELAY_MARK = re.compile(r"<\s*(?:/\s*)?(?:relay|note)\b>?", re.I)
PANEL_WORD = re.compile(r"\S+")
PANEL_TAG = re.compile(r"</?[a-zA-Z][\w-]*>")
PANEL_REFERENCE = re.compile(r"[/\\" + AT + r"]|\]\s*\(|(?i:www\.)|(?<![\w.-])[\w.-]+\.[\w-]+[?#][\w%]")
PANEL_QUOTE = re.compile(r"""["`“”‘]|(?<!\w)['’]|(?<![sS])['’](?!\w)""")
PANEL_SPLIT = re.compile(r"(?<!\S)(?:[\w+.-]+\s*:\s+//|[\w-]+(?:\.[\w-]+)+\s+/)")
PANEL_PUNCTUATION = re.compile(r"[.,;:!?…]*(?=\s|$)")
PANEL_PATH = re.compile(r"(?:~?/*[\w.%+-]+)(?:/+[\w.%+-]+)*/?")
PANEL_WEB = re.compile(
    r"(?P<scheme>(?P<http>https?://)|//)?(?P<login>[\w.-]+:[\w.%+-]+@)?"
    r"(?P<host>(?:[\w-]+\.)*[\w-]+)(?::[0-9]+)?"
    r"(?P<path>/(?:[\w.%~+-]+/)*[\w.%~+-]*)?(?P<suffix>[?#][\w.%~+&=-]+)?",
    re.I,
)


def _panel_reference(word, *, target=False):
    """Admit a whole plain path or an address the existing cleaner recognizes."""
    if len(word) > PREFIX:
        return False, False
    if not target:
        word = word.rstrip(".,;!…")
        word = word.removesuffix("?")
    web = PANEL_WEB.fullmatch(word)
    if web and not web["http"] and ("." not in web["host"] or (web["suffix"] and not web["path"])):
        web = None
    if web and (web["scheme"] or web["login"] or "/" in word or word.lower().startswith("www.")):
        # The bare login matcher can start inside a link label.
        if web["login"] and (web["scheme"] == "//" or target and not web["scheme"]):
            return False, False
        start = 2 if web["scheme"] == "//" else 0
        site = LOCATIONS.fullmatch(word, start) or BARE.fullmatch(word, start)
        address_start = web.end("scheme") if web["scheme"] else web.start("host")
        if site and site["address"] and site.start("address") == address_start:
            return True, True
        if web["scheme"] or web["login"]:
            return False, False
    path = (target or "/" in word) and not word.startswith("//") and PANEL_PATH.fullmatch(word)
    return bool(path), False


def _panel_references(text):
    if not PANEL_REFERENCE.search(PANEL_TAG.sub("", text)):
        return True
    if PANEL_QUOTE.search(text) or PANEL_SPLIT.search(text) or re.search(r"[\v\f\x85]", text):
        return False
    pos, addresses = 0, 0
    while word := PANEL_WORD.search(text, pos):
        link = LINKS.match(text, word.start(), word.start() + PREFIX)
        if link:
            end = PANEL_PUNCTUATION.match(text, link.end())
            if (not end or "[" in link[1] or "(" in link[1]
                    or any(c != " " and c.isspace() for c in link[1])
                    or link.start() < PREFIX < end.end()):
                return False
            target = text[link.end(1) + 2:link.end() - 1]
            valid, address = _panel_reference(target, target=True)
            if not valid:
                return False
            addresses += address
            words = link[1].split()
            pos = end.end()
        else:
            words = (word[0],)
            pos = word.end()
        for part in words:
            if PANEL_REFERENCE.search(PANEL_TAG.sub("", part)):
                valid, address = _panel_reference(part)
                if not valid or (link and address):
                    return False
                addresses += address
            elif (any(c in part for c in "[]=\\") or part.startswith(("?", "#")) and len(part) > 1
                  or PANEL_ADDRESS.search(part.rstrip(":：﹕"))):
                return False
        if addresses > 1:
            return False
    return True


def _panel_source(text):
    """Check a complete candidate before handing it to the bounded display cleaners."""
    for layer in range(3):
        text = SGR.sub("", text)
        if "\x1b" in text or "\x9b" in text:
            return ""
        text = PANEL_HIDDEN.sub("", text)
        if "&" not in text:
            break
        if PANEL_BAD_NUMERIC.search(text):
            return ""
        try:
            decoded = html.unescape(PANEL_NUMERIC.sub(_panel_entity, text))
        except ValueError:
            return ""
        if layer == 2:
            if text != decoded or "&#" in text:
                return ""
        elif text == decoded:
            break
        text = decoded
    # Anyone with the studio link can read this text. Check the whole address
    # before a line or length cut can hide its login boundary.
    if PANEL_ADDRESS.search(text) and any(c != " " and c.isspace() for c in text):
        return ""
    return text if not RELAY_MARK.search(text) and _panel_references(text.lstrip()) else ""


def title_text(value):
    title = _fit(_shorten(_head(_panel_source(value))))
    return title if any(c.isalnum() for c in title) else None


def title_pair(value, derived=False):
    desk = _title(value, derived)
    return (desk, title_text(value)) if desk else (None, None)


def request_name(said: str) -> str:
    """Derive a desk name from raw request text."""
    return _condense(_headline(_asked(said)))


def request_text(said):
    """Extract and validate the panel preview from raw request text."""
    if RELAY_MARK.search(said):
        return ""
    return _headline(_asked(said, _panel_source), panel=True)


def panel_text(title, request, name):
    fields = {"title": title} if title else {}
    if request and request != (title or name):
        fields["request"] = request
    return fields
