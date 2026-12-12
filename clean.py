"""The one cleaning step for log text that reaches the page."""
import html, re


NAME = 60  # longest made-up name
SEG = r"/[^/\s\"'`;|&<>()$*?\\,:=]+"
PATH = re.compile(r"(?<![\w.~/-])(?:~(?:%s)+|(?:%s){2,})" % (SEG, SEG))  # unquoted: absolute two folders deep, or under ~
QUOTED = re.compile(r"[\"'](~?/[^\"'\n]+)[\"']")  # quoted, so a folder name may hold spaces


def _title(value, derived=False):
    """A title as the page shows it, cleaned as a request is and condensed when Claude Code wrote it, or None when it has nothing to read in it."""
    title = _fit(_shorten(INVISIBLE.sub("", html.unescape(value[:PREFIX]))))
    title = _condense(title) if derived else title
    return title if any(c.isalnum() for c in title) else None


def _asked(said):
    """What the person asked, from a user record's text, in one pass over its leading tagged blocks: a command with its
    arguments, a relayed note, else the text after the blocks. Shell lines and Claude Code's own blocks are skipped.
    Empty when nothing is left or a tag never closes."""
    i, name, args = 0, "", ""
    while True:
        while i < len(said) and said[i].isspace():
            i += 1
        tag = TAG.match(said, i)
        if not tag:
            return html.unescape(" ".join(filter(None, (name, args))) if name else said[i:].strip())
        end = said.find(f"</{tag[1]}>", tag.end())
        if end < 0:
            return ""
        inner = said[tag.end():end]
        if tag[1] == "command-name":
            name = inner.strip()
        elif tag[1] == "command-args":
            args = inner.strip()
        elif tag[1] == "relay" and "<note>" in inner and "</note>" in inner:
            return html.unescape(inner.split("<note>", 1)[1].split("</note>", 1)[0].strip())
        i = end + len(tag[1]) + 3


TAG = re.compile(r"<([\w-]+)[^>]*>")
MARKERS = re.compile(r"\[(?:Image #\d+|Pasted text #\d+(?: \+\d+ lines)?)\]|(?<![\w/*])\*\*(?=[^\s*/])|(?<=[^\s*/])\*\*(?![\w/*])")  # what Claude Code puts in for a picture or a paste, and bold (not the stars of a file pattern)
LINKS = re.compile(r"!?\[([^\]]{0,200})\]\([^)\s]*\)")  # a Markdown link shows its text
MARKS = re.compile(r"^(?:\s|>|#+(?=\s)|[-*+•](?=\s)|\d{1,3}[.)](?=\s|$)|\[[ xX]\](?=\s|$)|__)*")  # a quote, heading, bullet, checkbox, number or bold at a line's start
INVISIBLE = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f​﻿‪-‮⁦-⁩]")  # control characters, and marks that hide or reverse text; the joiner stays for emoji and Indic scripts
FILES = "js|jsx|ts|tsx|py|md|json|ya?ml|html|css"  # a name with one of these endings, in any case, is a file and no site
ENDS = "\\s，。！？；：、（）「」『』《》【】—…"  # what ends an address
LOCATIONS = re.compile(  # shortcut: an unquoted folder name with a space is cut at the space, since prose cannot tell where it ends
    r"(?:[a-zA-Z][a-zA-Z0-9+]{0,30}://|(?:(?<![/\\~])|(?<=//))(?=[wW]{3}\.[\w-]+\.\w))(?P<address>[^" + ENDS + "]+)"
    r"|(?<!\w)(?P<q>[\"'])(?P<quoted>~(?:/[^/\"'\n]+)+|(?:/[^/\"'\n]+){2,})/?(?P=q)"  # a quoted folder name may hold spaces
    "|" + PATH.pattern + "/?")
# A web address without https:// or www., read in what LOCATIONS left: it starts a word and has a site with a dot, localhost or an IP address, then /, ? or #.
# A user name and password before the site go with the match, and a port of digits before / is no password. Labels, parts, the user name and the password are capped, so each start does bounded work.
AT = "@＠﹫"  # the at-sign, full-width and small
_HOST = (r"(?:(?:[\w-]{1,63}\.){1,29}(?!(?i:" + FILES + r")\.?[/?#:])[^\W\d_]{2,24}\.?|(?i:localhost)|\d{1,3}(?:\.\d{1,3}){3}(?!/\d))(?::\d+)?")
_SITE = r"(?:(?:(?:[\w-]{1,63}\.){1,29}[\w-]{1,63}|(?i:localhost))(?::\d+)?)"  # any dotted site: a password makes it an address
_START = r"(?:(?<![\w/\\~-])(?<![\w-]\.)|(?<=//))(?![(\[{<\"'`])"
_NAMED = r"[^" + ENDS + r"/?#:" + AT + r"]{0,200}"
# shortcut: a password with a / or a site of one label (db) is not read as a login; a real URL ends the login at /, and a one-label site is no web address. Upgrade when such names show.
# The second way in is a login with a password and a site (of any form) that ends the text or is followed by no more address: an email has no password, so it stays.
BARE = re.compile(_START + r"(?:" + _NAMED + r"(?::(?!\d+[/?#])\S{0,200}?)?[" + AT + r"](?=" + _HOST + r"[/?#])"
                  r"|" + _NAMED + r":(?!\d+[/?#])[^\s/]{0,200}?[" + AT + r"](?=" + _SITE + r"(?:\.(?![\w." + AT + r"-])|(?![\w." + AT + r"-]))(?!:\S))"
                  r"|(?=" + _HOST + r"[/?#]))(?P<address>[^" + ENDS + "]+)")
SENTENCE = re.compile(r"(?<!\.[^\W\d_])[.!?]+(?=\s|$)|[。！？।॥۔؟]+")  # not the dot of "e.g." or "U.S."
PREFIX, SENTENCE_MIN = 4000, 8  # characters of a request read; shortest sentence
OPENS = {")": "(", "]": "[", "}": "{", ">": "<"}  # a closing bracket and the one that opens it


def _shorten(said):
    """Web addresses cut to their site and folder paths to their last part: those with a scheme, www. or a slash first, then bare ones."""
    return BARE.sub(_location, LOCATIONS.sub(_location, said))


def _location(m):
    if m["address"]:  # only the site: the rest can hold a key
        address = m["address"].rstrip(")]}>\"'`.,;:!?*_")
        parts = re.split(r"[/?#\\]", address, maxsplit=1)
        site = re.split("[%s]" % AT, parts[0])[-1]
        site = re.sub(r"(?i)^www\.", "", re.match(r"\[[\da-fA-F:.]*\]|[\w.-]*", site)[0])
        tail = m["address"][len(address):]
        if len(parts) > 1:  # after a path the key can end in _ or *, or close a bracket it opened
            tail = "".join(c for c in tail if c not in "_*" and OPENS.get(c, "\n") not in address)
        return (site or (m[0][:5].lower() == "file:" and re.split(r"[?#]", address)[0].rstrip("/").rsplit("/", 1)[-1]) or "link") + tail
    if m["quoted"]:
        return m["q"] + m["quoted"].rstrip("/").rsplit("/", 1)[-1] + m["q"]
    body = m[0].rstrip(".!")
    return (body.rstrip("/").rsplit("/", 1)[-1] or m[0]) + m[0][len(body):]  # the sentence's own dot stays


def _fit(said):
    """At most NAME characters: cut at a space only when more than half is kept, and never after a joiner."""
    said = " ".join(said.split())
    if len(said) <= NAME:
        return said
    head = said[:NAME - 1]
    space = head.rfind(" ")
    return (head[:space] if space * 2 > NAME else head).rstrip("‍") + "…"


def _headline(said):
    """The first line of a request with something to read, without marks, paths cut to their last part, up to the end of its first sentence."""
    for line in INVISIBLE.sub("", MARKERS.sub("", LINKS.sub(r"\1", said[:PREFIX]))).splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            continue
        line = MARKS.sub("", line, 1).strip()
        if any(c.isalnum() for c in line):
            line = _shorten(line)
            return _fit(next((line[:m.end()] for m in SENTENCE.finditer(line) if m.end() >= SENTENCE_MIN), line))
    return ""


LONG = 16  # longest name cut to one word: 15 letters and "…" fit one line of a 155 px desk name
SHORT = 24  # longest condensed name: two lines of a 155 px desk name at 1.0625rem bold (390x844, and 12 agents at 1180x820)
FILLER = re.compile(r"(?i)(?:(?:please|pls|kindly|(?:hi|hey|hello)(?: claude| there(?=[,!.]+(?:\s|$)))?|would you like (?:me )?to|(?:can|could|would|will) (?:you|we)|i(?:['’]d| would) like (?:you )?to"
                    r"|i (?:want|need) (?:you )?to|we need to|let['’]?s|help me|go ahead and)(?=[\s,!.:;]|$)[\s,!.:;]*)+")
SMALL = set("a an the and or but nor for to of in on at by with from into about as so than that which who where when while if is are was be "
            "your my our its their this these those".split())  # words a cut name does not end on


def _condense(said):
    """A derived name as a few whole words: a polite or asking opening dropped, then at most SHORT characters, cut after a whole word
    that says something, or at LONG characters when one word is left. Empty when nothing is left to read."""
    rest = FILLER.match(said)
    rest = said[rest.end():] if rest else said
    if rest != said and any(c.isalnum() for c in rest):
        rest = rest.rstrip("?？")
        first = rest.split(" ", 1)[0].rstrip(",!.:;")
        said = rest[0].upper() + rest[1:] if first.isalpha() and first.islower() else rest
    if len(said) > SHORT:
        space = said.rfind(" ", 0, SHORT)
        words = said[:space].split(" ") if space > 0 else [said]
        while len(words) > 1 and words[-1].rstrip(",;:").lower() in SMALL:
            words.pop()
        said = (" ".join(words) if len(words) > 1 else words[0][:LONG - 1]).rstrip(",;:-–—\u200d") + "…"
    return said if any(c.isalnum() for c in said) else ""
