"""Checks for separators between shortened session-name labels."""
from pathlib import Path

import agents, clean
from test_names import derived_names


def _bare_scan(raw, first):
    match = clean.LOCATIONS.search(raw)
    limit = match.start() if match else len(raw)
    return clean.BARE.sub(lambda m: clean._location(m, raw, unshifted=m.end() <= limit), first)


def test_adjacent_address_labels():
    cases = [
        ("see example.com/a/<colon>ab@example.com", None, "see example.com/example.com", "see example.com/example…"),
        ("see example.com/a/:ab@example.com", None, "see example.com/example.com", "see example.com/example…"),
        ("see [::1]/a/b/c", "see [::1]/c", "see [::1]/c", "see [::1]/c"),
        ("Test [::1]:8080,/a@host.example", None, "Test [::1],host.example", "Test [::1],host.example"),
    ]
    for i, (raw, stage, full, desk) in enumerate(cases):
        first = clean.LOCATIONS.sub(clean._location, raw)
        assert first == (stage or raw), (raw, "LOCATIONS", first)
        second = _bare_scan(raw, first)
        assert second == full, (raw, "BARE", second)
        assert clean._shorten(raw) == clean._headline(raw) == clean._title(raw) == full, raw
        names = derived_names(raw, f"address-label-{i}")
        assert names == [desk] * 4, (raw, names)
        assert clean.title_pair(raw, True) == (desk, None), raw
        assert clean.request_text(raw) == "", raw


def test_adjacent_address_privacy():
    cases = [
        ("see a.co/Hide8/:Mask9@b.io", "see a.co/b.io"),
        ("see a.co/Hide8/<colon>Mask9@b.io", "see a.co/b.io"),
        ("see [::1]/Hide8/Hide7/c.md", "see [::1]/c.md"),
        ("Test [::1]:8080,/Mask9@host.example?q=Hide7", "Test [::1],host.example"),
        ("see a.co/Hide8/:Mask9@b.io/Trap6?q=Hide7", "see a.co"),
        ("see a.co/Hide8/<colon>Mask9@b.io?q=Hide7", "see a.co"),
        ("see a.co/?to=:Mask9@Trap6.io", "see a.co"),
        ("see a.co/Hide8/user:Mask9@Trap6.io", "see a.co"),
        ("Test [::1]:Mask9@host.example", "Test [::1]host.example"),
        ("see /a/b/c", "see c"),
        ("see [::1]/x", "see [::1]/x"),
        ("see a.co/login@corp.io/x", "see a.co"),
        ("Test [::1]:8080,/" + "a" * 122 + "@host.example", "Test [::1],host.example"),
    ]
    for i, (raw, expected) in enumerate(cases):
        names = [clean._shorten(raw), clean._headline(raw), clean._title(raw)]
        names.extend(derived_names(raw, f"address-privacy-{i}"))
        assert names == [expected] * 7, (raw, names)
        desk, title = clean.title_pair(raw, True)
        request = clean.request_text(raw)
        for value in (*names, desk, title, request):
            if value is not None:
                assert all(marker not in value for marker in ("Mask9", "Hide8", "Hide7", "Trap6", "@")), (raw, value)


def test_adjacent_address_scan_controls():
    pair = "a.co/Hide8/:Mask9@b.io"
    cases = [
        ("see [::::]/a/b/c", "see [::::]c", "see [::::]c"),
        ("see [::ffff:192.0.2.1]/a/b/c", "see [::ffff:192.0.2.1]/c", "see [::ffff:192.0.2.1]/c"),
        ("Test [::ffff:192.0.2.999]:8080,/a@host.example", None, "Test [::ffff:192.0.2.999]host.example"),
        (f"https://x.co/p {pair}", f"x.co {pair}", "x.co a.co"),
        (f"{pair} https://x.co/p", f"{pair} x.co", "a.co/b.io x.co"),
    ]
    for raw, stage, expected in cases:
        first = clean.LOCATIONS.sub(clean._location, raw)
        assert first == (stage or raw), (raw, "LOCATIONS", first)
        second = _bare_scan(raw, first)
        assert second == expected, (raw, "BARE", second)
        shortened = clean._shorten(raw)
        assert shortened == expected, (raw, shortened)

    # The URL loses exactly one token and a space, aligning the two copies.
    token = "a.co/x/:u@b.io"
    url = "https://x.co/pppppp"
    raw = f"{url} {token} {token}"
    first = clean.LOCATIONS.sub(clean._location, raw)
    assert first == f"x.co {token} {token}", first
    standalone = clean.BARE.sub(lambda m: clean._location(m, raw), first)
    assert standalone == "x.co a.co a.co", standalone
    assert _bare_scan(raw, first) == "x.co a.co a.co"
    shifted = clean._shorten(raw)
    assert shifted == "x.co a.co a.co", shifted

    raw = f"{token} {url} {token}"
    first = clean.LOCATIONS.sub(clean._location, raw)
    assert _bare_scan(raw, first) == "a.co/b.io x.co a.co"
    assert clean._shorten(raw) == "a.co/b.io x.co a.co"
