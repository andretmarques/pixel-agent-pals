"""Checks for the bounded title and request prefix."""
import html
from unittest import mock

import clean


LIMIT = 2 * clean.PREFIX + 1
INVISIBLE = clean.INVISIBLE


def test_prefix_work():
    raw = "Bake cake " * 500_000
    want = clean._title("Bake cake " * clean.PREFIX)
    measured = {}
    headline_lines = clean._headline_lines
    for cleaner in (clean._title, clean._headline):
        with mock.patch.object(clean, "INVISIBLE", wraps=INVISIBLE) as hidden, \
                mock.patch.object(html, "unescape", wraps=html.unescape) as decode:
            def at_headline_lines(*args, **kwargs):
                measured[cleaner.__name__] = sum(len(c.args[1]) for c in hidden.sub.call_args_list)
                return headline_lines(*args, **kwargs)

            with mock.patch.object(clean, "_headline_lines", side_effect=at_headline_lines):
                assert cleaner(raw) == want
            if cleaner is clean._title:
                measured[cleaner.__name__] = sum(len(c.args[1]) for c in hidden.sub.call_args_list)
            measured[cleaner.__name__, "decode"] = sum(len(c.args[0]) for c in decode.call_args_list)
    assert all(0 < measured[fn] <= LIMIT and measured[fn, "decode"] <= LIMIT
               for fn in ("_title", "_headline")), measured


def test_prefix_padding():
    for unit in ("\u200b", " ", "\t\ufeff\n\u200b"):
        pad = unit * (5_000_000 // len(unit))
        for cleaner, empty in ((clean._title, None), (clean._headline, "")):
            assert cleaner(pad + "Bake cake") == "Bake cake"
            assert cleaner(pad[:len(pad) // 2] + "Bake cake" + pad[len(pad) // 2:]) == "Bake cake"
            assert cleaner(pad) == cleaner("") == empty
    assert clean._title("---") is None
    assert clean._headline("...") == ""
    assert clean._head("Bake" + "\u200b" * (3 * LIMIT) + " cake") == "Bake cake"
    raw = "\t\ufeff\n\u200b" * LIMIT + "Bake&#32; cake" + "\u200b" * LIMIT + " &amp; pie"
    for decode in (False, True):
        whole = html.unescape(raw) if decode else raw
        assert clean._prefix(raw, decode=decode) == INVISIBLE.sub("", whole).lstrip()[:LIMIT]


def test_prefix_entities():
    for ref in ("&amp;lt;", "&notit;", "&#x200b;", "&#65", "&bad", "&\u200bamp;", "&NotEqualTilde;"):
        short = ref + " pie"
        whole = INVISIBLE.sub("", html.unescape(short)).lstrip()
        for split in range(len(ref) + 1):
            raw = "\u200b" * (LIMIT - split) + short
            assert clean._prefix(raw, decode=True) == whole, (ref, split)
            for derived in (False, True):
                assert clean._title(raw, derived) == clean._title(short, derived), (ref, split, derived)
    assert clean._title("&#x" + "0" * LIMIT + "41;") == "A"
    assert clean._title("&amp;lt; pie") == "&lt; pie"
    assert clean._headline("&amp; pie") == "&amp; pie"
    text = "Bake cake"
    padded = " " * (LIMIT + 1) + text
    assert clean.title_pair(padded) == clean.title_pair(text) == (text, text)
    assert clean.request_text(padded) == clean.request_text(text) == text
    assert clean._headline(clean._asked(padded)) == text


def test_prefix_long_decimal():
    ref = "&#" + "0" * 5000 + "65;"
    try:
        want = html.unescape(ref)
    except ValueError:
        assert clean._title(ref) is None
        assert clean.title_pair(ref) == (None, None)
    else:
        assert want == clean._title(ref) == "A"
    ordinary = "x" * LIMIT
    assert clean._title(ordinary + ref) == clean._title(ordinary)
    # The first block loses a character, so the next block needs only one.
    raw = "\u200b" + ordinary + ref + "&amp;"
    assert clean._title(raw) == clean._title(ordinary)
    raw = "&#65;" + "x" * (LIMIT - 2) + "&amp;" + ref
    readable = "A" + "x" * (LIMIT - 2) + "&"
    assert clean._title(raw) == clean._title(readable)


def test_prefix_guard():
    lead = "Fix " + "\n" * 3990
    token = "user:pass@host.example"
    assert clean._head(lead + token) == lead
    split = "user" + "\u200b" * LIMIT + ":pa" + "\u200b" * LIMIT + "ss@host.example"
    assert clean._headline(lead + split) == clean._title(lead + split.replace(":", "&#58;")) == "Fix"

    word = "x" * clean.PREFIX
    assert clean._head(word + "\u200b" * LIMIT + " next") == word + " "
    assert clean._head(word + "&#x" + "0" * LIMIT + "20;next", decode=True) == word + " "
    prose = "修复：检查".ljust(8000, "字")
    padded = prose + "\u200b" * LIMIT
    assert clean._head(padded) == prose[:4000]
    with mock.patch.object(clean, "_prose_char", side_effect=AssertionError("overlong colon candidate")):
        assert clean._head(padded + "字") == ""
        assert clean._title(padded + "&#233;") is None
    for pos in (3999, 7999):
        before, after = prose[:pos], prose[pos + 1:]
        assert clean._title(before + "&#64;" + after) == clean._title(before + "@" + after) is None
