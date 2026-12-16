"""Checks for logins in names. Run with the others: python3 tests/test_agents.py"""
import html, time

import agents, clean, codex, leads, turns
from test_agents import LOGINS, SECRETS, user, within
from test_codex import asked
from test_names import derived_names


def test_login_at_sign_encodings():
    ats = ["@", "&#64;", "&#x40;", "&commat;", "＠", "﹫"]
    ends = ["", " now", ", now", "; now", ") now", ". now", ".. now", "... now", "/r now"]
    for at in ats:
        for end in ends:
            for lead in ("", "Fix the login page so it "):
                said = f"{lead}USRNM:SECRETPW{at}host.example{end}"
                for form, name in (
                        ("derived title", agents._title(said, True)),
                        ("title", agents._title(said)),
                        ("request", agents._condense(agents._headline(agents._asked(said)))),
                ):
                    assert name is not None and "SECRETPW" not in name and "USRNM" not in name, (at, form, said, name)


def test_login_punctuation():
    for pw in ("PW?x", "PW#x", "a?b#c"):
        assert agents._shorten(f"Use USRNM:{pw}@host.example now") == "Use host.example now", pw
    for site, shown in (("localhost:3000.", "localhost."), ("10.0.0.1:80.", "10.0.0.1."), ("host.example:8080.", "host.example."), ("host.example:8080...", "host.example...")):
        assert agents._shorten(f"Use USRNM:SECRETPW@{site} now") == f"Use {shown} now", site


def test_login_address_forms():
    for site in ("host.example-x", "host.ex4", "host.example_x", "localhost", "10.0.0.1"):
        assert agents._shorten(f"Use USRNM:SECRETPW@{site} now") == f"Use {site} now", site
    assert agents._shorten("See https://USRNM:SECRETPW\uff20host.example/x") == "See host.example"
    assert agents._shorten("Write to alice@example.com today") == "Write to alice@example.com today", "an email has no password and stays"
    assert agents._shorten("Use USRNM:SECRETPW@host.example now") == "Use host.example now"


def test_a_login_never_shows_in_more_address_forms():
    for login in LOGINS:
        for at in ("@", "\uff20", "&#64;"):
            for end in ("", " now"):
                for lead in ("", "Fix the login page soon "):
                    said = lead + login.replace("@", at) + end
                    for form, name in (
                            ("derived title", agents._title(said, True)),
                            ("title", agents._title(said)),
                            ("request", agents._condense(agents._headline(agents._asked(said)))),
                            ("decoded address", agents._shorten(html.unescape(said))),  # the names decode first
                    ):
                        assert not any(secret in (name or "") for secret in SECRETS), (login, form, said, name)
    for said, shown in (("Use USRNM:SEC/RETPW@host.example now", "Use host.example now"), ("Use USRNM:SECRETPW@host.example:x now", "Use host.example now"),
                        ("Use USRNM:SECRETPW@[::1] now", "Use [::1] now"), ("Use USRNM:SECRETPW@[::1]/x now", "Use [::1] now"), ("Use USRNM:SECRETPW@[::1]:80 now", "Use [::1]:80 now"), ("See https://[::1] now", "See [::1] now"),
                        ("Use Key/USRNM:SECRETPW@host.example.com now", "Use host.example.com now"),
                        ("Use [ab:dead]/x@host.example now", "Use [host.example now"),
                        ("Use [ab:dead:beef]/x@host.example now", "Use [host.example now"),
                        ("Use [ab::cd]~dead@host.example now", "Use [host.example now"),
                        ("Use [a::b::c]/x@host.example now", "Use [host.example now"),
                        ("Use [ab:dead:::beef]/x@host.example now", "Use [host.example now"),
                        ("Use [ab:0123456789abcdef:dead]/x@host.example now", "Use [host.example now"),
                        ("Use USRNM\uff1aSECRETPW@host.example now", "Use host.example now")):
        assert agents._shorten(said) == shown, said
    assert agents._shorten("Open sites/www.h.example/a.php and x.co:80/y@z.io now") == "Open sites/www.h.example/a.php and x.co now"


def test_a_login_after_long_padding_never_shows_in_a_name():
    for pad in ("\n", " ", "\u200b", "\u200b\n", "[](x)", "url"):
        for lead in ("", "Fix "):
            for size in range(3940, 4000, 3):
                padding = ("https://a.b/" + "x" * 4000)[:size - 1] + "\uff0c" if pad == "url" else (pad * size)[:size]
                for colon in (":", "\uff1a"):
                    said = lead + padding + "USRNM" + colon + "SECRETPW@host.example.com now"
                    for name in (agents._title(said, True), agents._title(said), agents._condense(agents._headline(agents._asked(said)))):
                        assert not any(secret in (name or "") for secret in SECRETS), (len(said), pad, name)
    assert agents._title("https://example.com/" + "x" * 5000) is None, "The URL exceeds 4000 characters, has no whitespace through the cut and contains a colon in the first 4000, so it gets no title."


def test_a_cut_inside_a_link_or_login_with_a_wide_mark_shows_none_of_it():
    for mark in ("\uff01", "\uff0c"):
        said = "[](x)" * 790 + "[](SEC" + mark + "RETPW,x)" + "y" * 100
        assert "SEC" not in agents._headline(said) and "RETPW" not in agents._headline(said), mark
        for size in range(3940, 4000):
            said = "Fix " + "\n" * size + "USRNM:SEC" + mark + "RETPW@host.example" + "x" * 100  # the lead keeps the cut: _head strips leading whitespace
            for name in (agents._title(said, True), agents._title(said), agents._condense(agents._headline(agents._asked(said)))):
                assert not any(secret in (name or "") for secret in SECRETS), (size, mark, name)
                assert name == "Fix", (size, mark, name)
    for colon in (":", "\uff1a", "\ufe55"):
        said = "/" + "x" * 3984 + "/USRNM" + colon + "SECRETPW@host.example"
        for name in (agents._title(said, True), agents._title(said), agents._condense(agents._headline(said))):
            assert not any(secret in (name or "") for secret in SECRETS), (colon, name)
    assert agents._title("请" * 5000) is not None, "a long request with no space and no address mark keeps its name"
    for lead in (" ", "\n"):
        assert agents._title(lead + "x" * 5000) and agents._headline(lead + "x" * 5000), "a leading space does not take the name away"
    for mark in ("\uff20", "\ufe6b"):
        assert agents._title("x" * 10 + mark + "x" * 5000) is None, "a spaceless cut text holding a wide at-sign gets no name"


def test_long_unspaced_address_controls():
    def outputs(raw):
        return agents._headline(raw), agents._title(raw), agents._title(raw, True)

    empty = ("", None, None)
    prose = "修复：检查".ljust(8000, "字")
    for pos in (3999, 4000, 7999):
        for mark in "@＠﹫":
            got = outputs(prose[:pos] + mark + prose[pos + 1:])
            assert got == empty, (pos, mark, got)
    for mark in ("&#64;", "&#x40;", "&commat;", "&#xFF20;", "&#xFE6B;"):
        raw = prose[:-1] + mark
        got = outputs(raw)
        assert got == empty, (mark, got)
        for wrapped in ("<relay><note>" + raw + "</note></relay>", "<command-name>" + raw + "</command-name>"):
            got = agents._headline(agents._asked(wrapped))
            assert got == "", (mark, got)
    for tail in ("：", ":", "﹕", " ", "9", "A", "\u200d", "/x/y", ".md/x", "?k=x", "#key",
                 "[](https://host.example/r)", "<system-reminder>skip</system-reminder>"):
        got = outputs(prose[:5000] + tail)
        assert got == empty, (tail, got)

    invented = [f"user{colon}" + "Fabricated" * 500 for colon in ":：﹕"]
    invented += ["私密账号：" + "密" * 5000, "user：" + "字" * 5000]
    for prefix in invented:
        got = outputs(prefix + "@host.example")
        assert got == empty, (prefix[:10], got)

    key = "CUTTOKEN" * 625
    port = "8" * 5000
    tail = "。" + "字" * 5000
    for form, crossing in (
        ("https://example.com/p", "https://USRNM:" + key + "@example.com/p"),
        ("file:///parent/leaf", "file:///parent/" + key),
        ("www.example.com:443/p", f"www.example.com:{port}/p"),
        ("example.com:443/p", f"example.com:{port}/p"),
        ("a@host.example/p", "a@host.example/" + key),
        ("USRNM:PW@example.com", "USRNM:PW@example.com:" + port),
        ("USRNM：PW@localhost:80", "USRNM：PW@localhost:" + port),
        ("USRNM﹕PW﹫10.0.0.1:80/r", "USRNM﹕PW﹫10.0.0.1:80/" + key),
        ("USRNM:PW@[::1]:80/r", f"USRNM:PW@[::1]:{port}/r"),
        ("[::1]/r", "[::1]/" + key),
        ("USRNM:P/W?Q#R@wrong@host.example", "USRNM:P/W?Q#R@wrong@host.example:" + port),
        ("/parent/USRNM:PW&#64;example.com", f"/parent/USRNM:{key}&#64;example.com"),
        ("~/parent/USRNM:PW@example.com", f"~/parent/USRNM:{key}@example.com"),
        ('"/parent/USRNM:PW@example.com"', f'"/parent/USRNM:{key}@example.com"'),
        ("[](https://example.com/p)", f"[](https://example.com/{key})"),
    ):
        end = form[-1] if form.endswith(('"', ')')) else ""
        address = form[:-1] if end else form
        got = outputs(address + "/" + key[:3800] + end + tail)
        assert got == empty, (form, "complete", got)
        got = outputs(crossing)
        assert got == empty, (form, "crossing", got)

    for host in ("www.example.com", "example.com", "localhost", "10.0.0.1"):
        site = host.removeprefix("www.")
        complete = site + "。"
        for separator in "/?#":
            start = host + separator
            headline, title, derived = outputs(start + key[:3800] + tail)
            assert headline == complete, (start, headline)
            assert title and title.startswith(complete) and len(title) <= 60, (start, title)
            assert derived and derived.startswith(complete) and len(derived) <= 24, (start, derived)
            got = outputs(start + key)
            assert got == (site, site, site), (start, got)


def test_open_brackets_cost_little_time():
    start = time.process_time()
    agents._shorten("[" * 64000)
    assert time.process_time() - start < 0.5


def test_a_login_form_costs_little_time():
    for bomb in ("a:" * 2000, "u:@" + "a." * 1300, "u:p/" * 1000 + "@h.example", "USRNM\uff1a" * 600, "USRNM\ufe55" * 600, "a/b:c@" * 650, "u:" + "@a" * 1990, "https://u:" + "/@" * 1990, "[::1]:" * 650, "a\uff1a" * 2000 + "@h.example", "https://" + "a:" * 1990 + "@h.example", "a/" * 2000 + "u:p@h.example", "/a:b" * 1000 + "@h.example", "u:" + "a." * 1999 + "@h", "u:p@" * 1000, "a:b@c" * 800, "u:" + "@a." * 1300, "u:p" + "@a.b;" * 790, "a/" * 1990 + ":@h.example", "u:" + "@a.b/" * 800):
        for name in (agents._shorten, lambda said: agents._title(said, True), lambda said: agents._headline(agents._asked(said))):
            with within(0.2):
                name(bomb)


def test_a_cut_login_leaves_other_names_as_before():
    for said, shown in (
        ("See https://[SECRETKEY now", "See link now"),
        ("See https://USRNM:SECRETPW@/x now", "See link now"),
        ("See https://USRNM@ now", "See link now"),
        ("Use USRNM:SECRETPW@host.example@x.co now", "Use x.co now"),
        ("Open [::1]/x now", "Open [::1]/x now"),
        ("Use USRNM:SEC@RETPW.example@host.example/x now", "Use host.example now"),
        ("Use USRNM:SEC@[::1]@host.example/x now", "Use host.example now"),
        ("Use USRNM:SEC@RETPW.x@host.example/x now", "Use host.example now"),
        ("Use USRNM:SEC@RETPW.example@host.example now", "Use host.example now"),
        ("请发到邮箱：alice@example.com", "请发到邮箱：alice@example.com"),
        ("メール：bob@example.co.jp まで", "メール：bob@example.co.jp まで"),
        ("请看https://example.com：联系我alice@example.com", "请看example.com：联系我alice@example.com"),
        ("Use USRNM:SECRETPW@[::1]/x now", "Use [::1] now"),
        ("Use USRNM:SECRETPW@[::1]/x?token=SECRETKEY now", "Use [::1] now"),  # Query values for token leave [::1] intact.
        ("Use USRNM:SECRETPW@[::1]/x?token=SECRETKEY&email=alice@host.example/x now", "Use [::1] now"),  # Query values for token and email leave [::1] intact.
        ("Use USRNM:SECRETPW@[::1]:80/x now", "Use [::1]:80 now"),
        ("Use USRNM:SECRETPW@[::1]:80 now", "Use [::1]:80 now"),
        ("Use https://[::1]/x?k=a:b@SECRETKEY now", "Use [::1] now"),  # Query values for k leave [::1] intact.
        ("Use https://host.example:x/?k=a@SECRETKEY now", "Use host.example now"),  # Query values for k leave host.example intact.
        ("Use https://:#＠USRNM now", "Use link now"),
        ("https://[::1]/x?to=alice@host.example now", "[::1] now"),  # Query values for to leave [::1] intact.
        ("See https://USRNM:SECRETPW@db/x?k=a@SECRET.KEY now", "See db now"),  # Query values for k leave db intact.
        ("See https://USRNM:SECRETPW@db:5432/x?k=a@SECRET.KEY now", "See db now"),  # Query values for k leave db intact.
        ("See https://host.example:x/?k=a@..SECRETKEY now", "See host.example now"),  # Query values for k leave host.example intact.
        ("Use USRNM:SECRETPW@host.md/x?t=a@SECRET.KEY now", "Use host.md now"),  # Query values for t leave host.md intact.
        ("Use USRNM:SECRETPW@host.md/x@SECRET.KEY now", "Use host.md now"),
        ("Use USRNM:SECRETPW@host.exa_mple/x?t=a@SECRET.KEY now", "Use host.exa_mple now"),  # Query values for t leave host.exa_mple intact.
        ("Use USRNM:SECRETPW@host.example:x/x@SECRET.KEY now", "Use host.example now"),
        ("Use USRNM:SECRETPW@[::1]:x/x@SECRET.KEY now", "Use [::1] now"),
        ("Use USRNM:SEC/RETPW@host.md/x@SECRET.KEY now", "Use host.md now"),
        ("Use USRNM:SEC@RETPW.example;x@host.example now", "Use host.example now"),
        ("Use Pip:Moss@localhostx?k=@fern.example now", "Use fern.example now"),
        ("Use USRNM:SEC@a.b:x?k=@host.example now", "Use host.example now"),  # ?k= belongs to the password. The final @ selects host.example.
        ("Use USRNM:SEC/RE@TPW.example@host.example now", "Use host.example now"),
        ("Use USRNM\ufe55SECRETPW@host.example now", "Use host.example now"),
        ("请发到邮箱\ufe55alice@example.com", "请发到邮箱\ufe55alice@example.com"),
        ("Write to bob\ufe55 alice@example.com today", "Write to bob\ufe55 alice@example.com today"),
    ):
        got = agents._shorten(said)
        assert got == shown, (said, shown, got)


def test_bracketed_address_group_bounds():
    for said, shown in (
        ("Use [1:2:3:4:5:6:7:8]/x@host.example now", "Use [1:2:3:4:5:6:7:8]/x@host.example now"),
        ("Use [1:2:3:4:5:6:7:8:9]/x@host.example now", "Use [host.example now"),
        ("Use [12345:2:3:4:5:6:7:8]/x@host.example now", "Use [host.example now"),
    ):
        got = agents._shorten(said)
        assert got == shown, (said, got)


def test_a_colon_before_an_email_leaves_the_site():
    got = agents._shorten("Note:alice@example.com today")
    assert got == "example.com today", got


def test_encoded_login_readers():
    said = "Use u:FAKE&#64;h.io now"
    want = "Use h.io now"
    assert derived_names(said, "encoded-login") == [want] * 4
    assert clean.title_pair(said, True) == (want, want)
    assert turns.claude_request(user(said)) == (want, want)
    assert turns.codex_request(asked(said)["payload"]["item"]) == want
    relay = dict(user("<relay><note>" + said + "</note></relay>"), isMeta=True)
    assert turns.claude_request(relay) == (want, want)
    assert clean._headline(html.unescape(said)) == want


def test_login_cut_order():
    for length, want in ((4000, "Fix h.io"), (4001, "Fix")):
        padding = " " * (length - len("Fix u:FAKE@h.io"))
        said = "Fix " + padding + "u:FAKE&#64;h.io"
        assert clean.title_pair(said, True) == turns.claude_request(user(said)) == (want, want)
    assert turns.claude_request(user("Check this&#46; Next task")) == ("Check this.",) * 2
    assert turns.claude_request(user("Use u:FAKE&#64;h.io. Next task")) == ("Use h.io.",) * 2


def test_name_decode_depth():
    for said, desk, panel in (
        ("", None, None),
        ("Mix &amp;lt; now", "Mix &lt; now", "Mix < now"),
        ("Mix &amp;amp;lt; now", "Mix &amp;lt; now", None),
        ("Bake cake" + " " * 4000 + "&#x;", "Bake cake", None),
    ):
        assert clean.title_pair(said, True) == (desk, panel)
        assert turns.claude_request(user(said)) == (desk or "", panel or "")


def test_log_text_ownership():
    said = "  Mix  &amp;lt; u:FAKE&#64;h.io&#8203;  "
    rec = {"attachment": {"systemPrompt": f'Project: "{said}" (id: `chan_1`)'}}
    assert leads._project_of(rec) == ("Mix &lt; h.io", "chan_1", said)
    reply = dict(type="task_complete", last_agent_message=said)
    assert codex._visible_message("event_msg", reply) == "Mix  &lt; h.io"
