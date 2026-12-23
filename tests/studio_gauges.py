"""Front-desk limit dials: which windows show, when they expire, how they paint, and that no layout moves for them."""

from copy import deepcopy
import json
import re

from studio_bubbles import BUBBLE_ACCESSOR, bubble_fixture
from studio_calls import call_fixture
from studio_scene import CLOCK, coverage, refresh_fixture, require, scene
from studio_spotlight import TV, TV_URL


CASES = ("gauge-windows", "gauge-expiry", "gauge-dials", "gauge-desk", "gauge-phone", "gauge-resize", "gauge-tv")
NAMES = {"claude": "Claude", "codex": "Codex"}
# (provider, window) -> used and resets (epoch seconds), then the text a dial shows in UTC and en-US: window, percent and reset.
TABLE = {("claude", "hours"): (0, 471600, "5h", "0%", "Tue 11:00 AM"), ("claude", "week"): (50, 640800, "7d", "50%", "Thu 10:00 AM"),
         ("codex", "hours"): (90, 547500, "5h", "90%", "Wed 08:05 AM"), ("codex", "week"): (100, 208800, "7d", "100%", "Sat 10:00 AM")}
MIXED = tuple(TABLE)
CLAUDE_WEEK, CODEX_WEEK = MIXED[1], MIXED[3]
CODEX_TOKENS = {"total": 30000, "projects": [{"project": "bike-route-finder", "tokens": 18000}, {"project": "recipe-box", "tokens": 12000}]}   # as demo.py reports them
INK, LEAF, BULB = [42, 28, 23, 255], [79, 148, 80, 255], [255, 181, 90, 255]   # art.js INK, LEAF and LIGHT.bulb
OLD_INK = [29, 37, 34, 255]                                                     # art.js OLD_DIAL needle, #1d2522
TIPS = [(2, 10), (10, 2), (18, 8), (18, 10)]                                    # where the needles for 0, 50, 90 and 100% end on a 21x11 dial
SIZES = ((600, 820), (760, 900), (834, 1178), (834, 1078), (900, 820), (1180, 820), (1194, 802))
CALLERS = (0, 1, 2, 3, 6, "pair")
ACCESSOR = BUBBLE_ACCESSOR + "Object.assign(window.studioLayout, {render, loop, setUsage: (list) => { data.usage = list; render(); }});\n"
TV_ACCESSOR = TV + """
tvGeometry.zoom = () => { getComputedStyle(stage).transform; transformTransition()?.finish(); return new DOMMatrixReadOnly(getComputedStyle(stage).transform).a; };
""" + ACCESSOR
EVENING = "Date.prototype.getHours = () => HOUR;\n"
STANDALONE = "Object.defineProperty(navigator, 'standalone', {value: true});\n"
FAIL = lambda route: route.fulfill(status=503, body="")

# Everything is read from the page in one call, never through Locator.evaluate_all, which crashes Firefox.
LOOK = r"""() => {
    const studio = window.studioLayout, plan = studio.plan, q = s => document.querySelector(s), all = s => [...document.querySelectorAll(s)];
    const rect = n => { const r = n.getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; };
    const words = node => { const found = [], walker = document.createTreeWalker(node, NodeFilter.SHOW_TEXT);
        for (let t; (t = walker.nextNode());) if (t.data.trim()) { const r = document.createRange(); r.selectNodeContents(t); found.push(...[...r.getClientRects()].map(b => [b.left, b.top, b.width, b.height])); }
        return found; };
    const gauges = q('.gauges'), corner = q('.corner'), board = q('.board'), sound = q('.sound'), stage = q('.studio');
    const rem = parseFloat(getComputedStyle(document.documentElement).fontSize), top = stage.getBoundingClientRect().top, s = plan.scale;
    const tuples = all('.gauges .gauge-row').flatMap(row => [...row.querySelectorAll('.gauge')].map(g => {
        const [short, percent] = g.querySelectorAll('.gauge-reading > span, .gauge-reading > b');
        return [row.querySelector('.gauge-provider').textContent, short.textContent, percent.textContent, g.lastElementChild.textContent.replace(/\s/g, ' ')]; }));
    const hit = n => { const [x, y, w, h] = rect(n), at = document.elementFromPoint(x + w / 2, y + h / 2); return !!at && n.contains(at); };
    const shown = n => { const r = n.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
    return {
        key: [plan.scale, plan.calls, plan.compact, plan.phone, plan.wall, plan.front],
        rows: plan.rows.map(r => [r.units, r.min, r.rooms.map(x => x.project)]),
        zones: plan.zones.map(z => [z.x, z.y, z.w, z.h]), lobby: [plan.lobby.x, plan.lobby.y, plan.lobby.w, plan.lobby.h],
        gap: [top + (plan.lobby.y + plan.lobby.h) * s, plan.zones.length ? top + plan.zones[0].y * s : null],
        calls: all('.call').map(rect), corner: rect(corner), board: rect(board), sound: rect(sound), stage: rect(stage),
        strip: !!plan.strip, hidden: gauges.hidden, empty: gauges.childElementCount === 0, tuples,
        gauges: rect(gauges), gaugeWords: words(gauges), gaugeAria: gauges.getAttribute('aria-hidden'),
        scroll: [gauges.scrollWidth - gauges.clientWidth, gauges.scrollHeight - gauges.clientHeight],
        others: [['call', all('.call').filter(shown).map(rect)], ['gone', all('.gone').filter(shown).map(rect)], ['board', [rect(board)]], ['sound', [rect(sound)]]],
        tap: [board.getBoundingClientRect().height / rem, sound.getBoundingClientRect().height / rem], hits: [hit(board), hit(sound)],
        head: q('.board .head') ? rect(q('.board .head')) : null, counts: all('.board .count').map(rect),
        boardText: board.textContent, bars: all('.board .bar .to').map(n => n.textContent), high: all('.gauge.high .gauge-reading b').map(n => n.textContent),
        boardScroll: board.scrollHeight - board.clientHeight, label: board.getAttribute('aria-label'),
        old: all('.gauge.old').map(g => [g.closest('.gauge-row').querySelector('.gauge-provider').textContent, g.querySelector('.gauge-reading > span').textContent]),
        panel: q('.panel').open ? q('.panel').textContent : '', viewport: [innerWidth, innerHeight], lost: q('.lost').textContent,
        focusable: all('.gauges button, .gauges a, .gauges input, .gauges select, .gauges [tabindex]').length,
    };
}"""
# What a Codex gauge draws and holds, so a Claude reading's age can be shown to leave it alone. Pixels, because Firefox encodes the same ones to different data URLs.
CODEX = """() => [...document.querySelectorAll('.gauge-row')].filter(r => r.querySelector('.gauge-provider').textContent === 'Codex')
    .flatMap(r => [...r.querySelectorAll('.gauge')].map(g => [g.outerHTML, [...g.querySelector('canvas').getContext('2d').getImageData(0, 0, 21, 11).data].join()]))"""
# The painted canvas pixels: the needle tip, its mirror, one pixel of the amber arc and one of the green arc.
PIXELS = """tips => [...document.querySelectorAll('.gauges canvas')].map((canvas, i) => {
    const c = canvas.getContext('2d'), at = (x, y) => [...c.getImageData(x, y, 1, 1).data];
    return {size: [canvas.width, canvas.height], css: canvas.getBoundingClientRect().width, tip: at(...tips[i]), mirror: at(20 - tips[i][0], tips[i][1]), amber: at(19, 5), green: at(10, 0)};
})"""
# One render() on a phone: the strip's lookups and style reads, counted on the page itself.
READS = """() => {
    const strip = document.querySelector('.gauges'), style = window.getComputedStyle, lookup = document.querySelector;
    let reads = 0, lookups = 0;
    window.getComputedStyle = (node, ...rest) => { if (node === strip) reads++; return style(node, ...rest); };
    document.querySelector = (selector) => { if (selector === '.gauges') lookups++; return lookup.call(document, selector); };
    try { window.studioLayout.render(); } finally { window.getComputedStyle = style; delete document.querySelector; }
    return [reads, lookups];
}"""
CONTRAST = r"""() => {
    const lum = color => { const [r, g, b] = color.match(/[\d.]+/g).slice(0, 3).map(v => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; }); return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
    const strip = document.querySelector('.gauges'), back = lum(getComputedStyle(strip).backgroundColor);
    return [strip, ...strip.querySelectorAll('.gauge-provider, .gauge, .gauge span, .gauge b')].map(n => {
        const front = lum(getComputedStyle(n).color); return (Math.max(front, back) + 0.05) / (Math.min(front, back) + 0.05); });
}"""


def window(provider, key, seen=None):   # a Claude reading is fresh unless a case sets its time
    row = {"used": TABLE[provider, key][0], "resets": TABLE[provider, key][1]}
    if seen is not None or provider == "claude":
        row["seen"] = CLOCK - 60 if seen is None else seen
    return row


def same_words(text):   # WebKit on a Mac joins a date and a time with "at", and engines differ in which space they use
    return re.sub(r"(\bJan(?: 1)?) at ", r"\1 ", re.sub(r"\s", " ", text))


def usage(*keys, seen=None):   # seen: {(provider, key): time of the reading}
    found = {}
    for provider, key in keys:
        found.setdefault(provider, {})[key] = window(provider, key, (seen or {}).get((provider, key)))
    return [{"provider": p, "limits": limits, **({"tokens": CODEX_TOKENS} if p == "codex" else {})} for p, limits in found.items()]


def expected(*keys):
    return [[NAMES[p], *TABLE[p, k][2:]] for p, k in keys]


def with_usage(state, usage_list):
    return {**state, "usage": usage_list}


def close(a, b, tolerance=.2):
    if isinstance(a, list):
        return isinstance(b, list) and len(a) == len(b) and all(close(x, y, tolerance) for x, y in zip(a, b))
    if isinstance(a, (int, float)) and not isinstance(a, bool):
        return isinstance(b, (int, float)) and abs(a - b) <= tolerance
    return a == b


def case_of(width=1180, height=820, percent=100, locale="en-US", **more):   # Playwright's own default is the system's, so every case pins one
    return dict(width=width, height=height, percent=percent, accessor=ACCESSOR, timezone="UTC", locale=locale, **more)


def base_state(base, rooms=2, desks=3):
    return bubble_fixture(dict(rooms=rooms, desks=desks, activity="short", mode="ordinary"), base)


def no_gauges(look, name):
    require(look["hidden"] and look["empty"] and not look["tuples"] and not look["strip"], "gauge-none",
            f"{name} tuples={look['tuples']} hidden={look['hidden']} empty={look['empty']}")
    require(not re.search(r"%|limit", look["label"], re.I), "gauge-label", f"{name} the board's name speaks of limits: {look['label']!r}")


def same_layout(look, plain, name, corner=False):
    for field in ("key", "rows", "zones", "lobby", "calls", *(("corner",) if corner else ())):
        require(close(look[field], plain[field]), "gauge-moved", f"{name} {field} {look[field]} != {plain[field]} without usage")


def board_has_no_limits(look, projects, name):
    require(not re.search(r"\d+%", look["boardText"]) and set(look["bars"]) <= projects, "gauge-board-bars",
            f"{name} the whiteboard shows a limit bar: {look['boardText']!r} bars={look['bars']}")


def inside(box, frame, tolerance=.5):
    (x, y, w, h), (fx, fy, fw, fh) = box, frame
    return x >= fx - tolerance and y >= fy - tolerance and x + w <= fx + fw + tolerance and y + h <= fy + fh + tolerance


def windows_case(browser, url, base):
    def spoiled(literal):   # one bad window beside its valid sibling and the other provider
        return [{"provider": "claude", "limits": {"hours": literal, "week": window(*CLAUDE_WEEK)}}, usage(CODEX_WEEK)[0]]

    runs = [("claude", usage(*MIXED[:2]), expected(*MIXED[:2])), ("codex", usage(*MIXED[2:]), expected(*MIXED[2:])),
            ("mixed", usage(*MIXED), expected(*MIXED)), ("partial", usage(MIXED[0], CODEX_WEEK), expected(MIXED[0], CODEX_WEEK))]
    runs += [(f"used {bad!r}", spoiled({"used": bad, "resets": 471600}), expected(CLAUDE_WEEK, CODEX_WEEK)) for bad in (None, "5", "NaN", -1, 101)]
    runs += [("used missing", spoiled({"resets": 471600}), expected(CLAUDE_WEEK, CODEX_WEEK))]
    runs += [(f"resets {bad!r}", spoiled({"used": 20, "resets": bad}), expected(CLAUDE_WEEK, CODEX_WEEK)) for bad in (None, 8999, 9000, 0, 1e13, 1e16)]
    runs += [("resets missing", spoiled({"used": 20}), expected(CLAUDE_WEEK, CODEX_WEEK))]
    projects = {p["project"] for p in base["today"]["projects"]}
    with scene(browser, url, case_of(), base_state(base)) as (page, current, errors):
        for name, listing, want in runs:
            refresh_fixture(page, current, errors, with_usage(current[0], listing))
            look = page.evaluate(LOOK)
            board_has_no_limits(look, projects, name)
            tuples = look["tuples"]
            require(tuples == want, "gauge-windows", f"{name} {tuples} != {want}")
        print(f"  gauge-windows {len(runs)} listings matched the table", flush=True)
        for bad in ("used", "resets"):   # a numeric NaN, which JSON cannot carry
            page.evaluate("""bad => { const hours = {used: 20, resets: 471600}; hours[bad] = NaN;
                studioLayout.setUsage([{provider: 'claude', limits: {hours, week: {used: 50, resets: 640800}}}, {provider: 'codex', limits: {week: {used: 100, resets: 208800}}}]); }""", bad)
            tuples = page.evaluate(LOOK)["tuples"]
            require(tuples == expected(CLAUDE_WEEK, CODEX_WEEK) and not errors, "gauge-windows", f"numeric NaN in {bad}: {tuples} errors={errors}")
        # Claude without a window says there is no current reading and points to the README, and Codex with one keeps the fork note.
        refresh_fixture(page, current, errors, with_usage(current[0], [{"provider": "claude", "limits": {}}, *usage(CODEX_WEEK)]))
        page.evaluate("() => document.querySelector('.board').click()")
        text = page.evaluate(LOOK)["panel"]
        require("No current reading of your Claude plan" in text and "turn on the status line" not in text and "A fork can copy an older reading" in text, "gauge-notes", text[:300])
        page.evaluate("() => document.querySelector('.panel').close()")
    for locale, short in (("en-US", False), ("en-GB", True)):   # one reset wording on the dial, the Today row and the button's name
        with scene(browser, url, case_of(locale=locale), with_usage(base_state(base), usage(*MIXED))) as (page, current, errors):
            look = page.evaluate(LOOK)
            words = {k: TABLE[k][4].replace(" AM", "") if short else TABLE[k][4] for k in MIXED}
            require(look["tuples"] == [[NAMES[p], *TABLE[p, k][2:4], words[p, k]] for p, k in MIXED], "gauge-locale", f"{locale} dials {look['tuples']}")
            label = same_words(look["label"])
            page.evaluate("() => document.querySelector('.board').click()")
            rows = page.evaluate("() => [...document.querySelectorAll('.panel li.line > .to')].map(n => n.textContent)")
            for (provider, key), row in zip(MIXED, map(same_words, rows)):
                as_of = "" if provider != "claude" else " \u00b7 as of 1 Jan 02:29" if short else " \u00b7 as of Jan 1 02:29 AM"
                need = f"{'5-hour' if key == 'hours' else 'Weekly'} limit, resets {words[provider, key]}{as_of}"
                require(row == need and f"resets {words[provider, key]}" in label, "gauge-locale", f"{locale} row {row!r} label {label!r} want {need!r}")
            require(len(rows) == len(MIXED), "gauge-locale", f"{locale} rows {rows}")
    nothing = [{"provider": "claude", "limits": {"hours": {"used": 101, "resets": 471600}}}, {"provider": "codex", "limits": {"week": {"used": 1, "resets": 100}}}]
    for width, height in ((1180, 820), (390, 844)):
        plain_state = with_usage(base_state(base), [])
        with scene(browser, url, case_of(width, height), plain_state) as (page, current, errors):
            plain = page.evaluate(LOOK)
            no_gauges(plain, f"{width}x{height} plain")
            board_has_no_limits(plain, projects, f"{width}x{height} plain")
            if width == 1180:
                require(set(plain["bars"]) == projects, "gauge-board-bars", f"the plain board shows {plain['bars']}, not the project bars {projects}")
            for name, listing in (("empty list", []), ("nothing valid", nothing)):
                refresh_fixture(page, current, errors, with_usage(plain_state, listing))
                look = page.evaluate(LOOK)
                no_gauges(look, f"{width}x{height} {name}")
                board_has_no_limits(look, projects, f"{width}x{height} {name}")
                same_layout(look, plain, f"{width}x{height} {name}", corner=True)


def expiry_case(browser, url, base):
    state = with_usage(base_state(base), [{"provider": "claude", "limits": {"hours": {"used": 40, "resets": CLOCK + 20}}},
                                          {"provider": "codex", "limits": {"week": {"used": 60, "resets": CLOCK + 30}}}])
    projects = [{"project": f"project-{i}", "seconds": 600 - i, "agents": [{"name": f"Agent {i}", "family": "opus", "seconds": 600 - i, "spans": [[CLOCK - 500, CLOCK - 10]]}]} for i in range(30)]
    state["today"] = {"seconds": sum(p["seconds"] for p in projects), "projects": projects}   # a dialog long enough to scroll
    tick = [0]

    def at(page, seconds):   # the browser clock moves, and the frame loop runs once
        page.evaluate("t => { Date.now = () => t * 1000; }", seconds)
        tick[0] += 1000
        page.evaluate("t => window.studioLayout.loop(t)", tick[0])
        look = page.evaluate(LOOK)
        claude = "Claude Code: 5-hour limit" in look["label"] and "5-hour limit" in look["panel"]
        codex = "Codex log limits: Weekly limit" in look["label"] and "Weekly limit" in look["panel"]
        return [[t[0] for t in look["tuples"]], claude, codex, look["hidden"]], look

    def dialog_kept(page, when):   # the dialog keeps its scroll place and the focused Close button through a repaint
        scroll, close = page.evaluate("() => { const p = document.querySelector('.panel'), a = document.activeElement; return [p.scrollTop, a.matches('.panel .close') && a.isConnected]; }")
        require(abs(scroll - 400) <= 1 and close, "gauge-expiry", f"{when}: scrollTop {scroll}, Close focused {close}")

    both, only_codex, none = [["Claude", "Codex"], True, True, False], [["Codex"], False, True, False], [[], False, False, True]

    def fetch_fails(page):
        page.route(url + "state.json", FAIL, times=1)
        page.evaluate("() => window.studioLayout.refresh()")

    with scene(browser, url, case_of(), state) as (page, current, errors):
        page.focus(".board")
        page.keyboard.press("Enter")
        page.wait_for_function("() => document.querySelector('.panel').open")
        room = page.evaluate("() => { const p = document.querySelector('.panel'); p.scrollTop = 400; p.querySelector('.close').focus(); return p.scrollHeight - p.clientHeight; }")
        require(room > 600, "gauge-expiry", f"the dialog scrolls only {room} px")
        require(at(page, CLOCK + 19.999)[0] == both, "gauge-expiry", "t+19.999")
        refresh_fixture(page, current, errors, state)   # the same snapshot again keeps the clock running
        for seconds in (CLOCK + 20, CLOCK + 29.999):
            shape = at(page, seconds)[0]
            require(shape == only_codex, "gauge-expiry", f"t+{seconds - CLOCK} {shape}")
            dialog_kept(page, f"t+{seconds - CLOCK} expiry")
        refresh_fixture(page, current, errors, state)
        dialog_kept(page, "refresh after the expiry")
        fetch_fails(page)   # the retained snapshot still expires
        try:
            shape, look = at(page, CLOCK + 30)
            require(shape == none and look["lost"], "gauge-expiry", f"t+30 {shape} lost={look['lost']!r}")
            warned = look["corner"]
            shape = at(page, CLOCK + 25)[0]   # the browser clock moved back
            require(shape == none, "gauge-expiry", f"a window came back at t+25 {shape}")
        finally:
            page.unroute(url + "state.json", FAIL)
        page.evaluate("() => document.querySelector('.panel').close()")
        page.evaluate("() => { Date.now = () => 9100000; }")
        refresh_fixture(page, current, errors, {**state, "now": CLOCK + 100, "usage": [
            {"provider": "claude", "limits": {"hours": {"used": 30, "resets": CLOCK + 200}}}]})
        shape, look = at(page, CLOCK + 100)
        require(look["tuples"] == [["Claude", "5h", "30%", "Thu 02:33 AM"]], "gauge-expiry", f"a new snapshot {look['tuples']}")
    turning = with_usage(state, [{"provider": "claude", "limits": {"hours": {"used": 40, "resets": CLOCK + 99999, "seen": CLOCK - 3590}}}])
    with scene(browser, url, case_of(), turning) as (page, current, errors):
        fetch_fails(page)   # the retained snapshot still turns old
        try:
            require(not at(page, CLOCK + 9.999)[1]["old"], "gauge-old", "dim before t+10")
            dim = at(page, CLOCK + 10)[1]["old"]
            require(dim == [["Claude", "5h"]], "gauge-old", f"t+10 old gauges {dim}")
        finally:
            page.unroute(url + "state.json", FAIL)
        refresh_fixture(page, current, errors, turning)   # clears the lost notice, which a scene may not end with
    plain = with_usage(state, [])
    with scene(browser, url, case_of(), plain) as (page, current, errors):
        fetch_fails(page)
        try:
            corner = page.evaluate(LOOK)["corner"]
            require(close(corner, warned), "gauge-expiry", f"the expired corner {warned} differs from the corner without usage {corner}")
        finally:
            page.unroute(url + "state.json", FAIL)
        refresh_fixture(page, current, errors, plain)


def dials_case(browser, url, base, engine):
    state = with_usage(base_state(base), usage(*MIXED))
    for hour in (12, 20):
        with scene(browser, url, case_of(input=EVENING.replace("HOUR", str(hour))), state) as (page, current, errors):
            page.evaluate("() => window.studioLayout.loop(5000)")   # sets the evening class from the clock
            look = page.evaluate(LOOK)
            print(f"  gauge-dials {engine} hour={hour} {json.dumps(look['tuples'])}", flush=True)
            require(look["tuples"] == expected(*MIXED), "gauge-dials", f"hour {hour} {look['tuples']}")
            require(look["high"] == ["90%", "100%"], "gauge-dials", f"hour {hour} amber marks {look['high']}")
            evening = page.evaluate("() => document.documentElement.classList.contains('evening')")
            require(evening == (hour == 20), "gauge-dials", f"hour {hour} evening={evening}")
            ratios = page.evaluate(CONTRAST)
            require(len(ratios) > 4 and min(ratios) >= 4.5, "gauge-contrast", f"hour {hour} lowest {min(ratios):.2f} of {len(ratios)}")
            require(look["gaugeAria"] == "true" and not look["focusable"], "gauge-aria", f"aria-hidden={look['gaugeAria']} focusable={look['focusable']}")
            for provider, key in MIXED:
                phrase = (f"{'Claude Code' if provider == 'claude' else 'Codex log limits'}: {'5-hour' if key == 'hours' else 'Weekly'} limit "
                          f"{TABLE[provider, key][3]} {'used as of Jan 1 02:29 AM' if provider == 'claude' else 'reported'}, resets")
                require(phrase in same_words(look["label"]), "gauge-name", f"{phrase!r} not in {look['label']!r}")
            fresh_codex = page.evaluate(CODEX)
            require(len(fresh_codex) == 2 and not look["old"], "gauge-old", f"hour {hour} fresh readings are old {look['old']}")
            long_ago = {MIXED[0]: CLOCK - 3540, MIXED[1]: CLOCK - 3660, MIXED[2]: CLOCK - 172800, MIXED[3]: CLOCK - 172800}
            with scene(browser, url, case_of(input=EVENING.replace("HOUR", str(hour))), with_usage(state, usage(*MIXED, seen=long_ago))) as (aged, aged_state, aged_errors):
                aged.evaluate("() => window.studioLayout.loop(5000)")
                dim = aged.evaluate(LOOK)
                require(dim["old"] == [["Claude", "7d"]], "gauge-old", f"hour {hour} old gauges {dim['old']}")
                ink = aged.evaluate("() => getComputedStyle(document.querySelector('.gauge.old')).color")   # --board-ink-old, day then evening
                require(ink == ("rgb(90, 102, 98)" if hour == 12 else "rgb(184, 196, 191)"), "gauge-old", f"hour {hour} old text colour {ink}")
                ratios = aged.evaluate(CONTRAST)
                require(len(ratios) > 4 and min(ratios) >= 4.5, "gauge-contrast", f"hour {hour} old reading, lowest {min(ratios):.2f} of {len(ratios)}")
                require(aged.evaluate(CODEX) == fresh_codex, "gauge-old", f"hour {hour} a Claude reading's age changed the Codex gauges")
                if hour == 12:
                    tips = [d["tip"] for d in aged.evaluate(PIXELS, TIPS)[:2]]
                    require(tips == [INK, OLD_INK], "gauge-old", f"needles {tips}")
                    refresh_fixture(aged, aged_state, aged_errors, {**aged_state[0], "now": CLOCK + 172800, "usage": usage(*MIXED, seen={k: CLOCK for k in MIXED[:2]})})
                    later = aged.evaluate(LOOK)
                    label = same_words(later["label"])
                    aged.evaluate("() => document.querySelector('.board').click()")
                    row = same_words(aged.evaluate("() => document.querySelectorAll('.panel li.line > .to')[1].textContent"))
                    require("Weekly limit 50% used as of Jan 1 02:30 AM, resets" in label and row == "Weekly limit, resets Thu 10:00 AM \u00b7 as of Jan 1 02:30 AM",
                            "gauge-old", f"as-of words: {label!r} {row!r}")
                    print(f"  gauge-old {engine} fresh=59m old=61m,2d codex same", flush=True)
            if hour == 20:
                continue
            stops = page.evaluate("() => [...document.querySelectorAll('.corner button, .corner a, .corner [tabindex]')].map(n => n.className.split(' ')[0])")
            require(stops == ["board", "sound"], "gauge-tab", f"tab stops in the corner {stops}")   # WebKit's Tab skips buttons, so the order is read, not pressed
            dials = page.evaluate(PIXELS, TIPS)
            require(len(dials) == 4 and all(d["size"] == [21, 11] for d in dials), "gauge-paint", f"dials {dials}")
            require(all(abs(d["css"] - d["size"][0]) < .01 for d in dials), "gauge-paint", f"dials are not drawn 1:1 at a 16 px root {dials}")
            for used, tip, dial in zip((0, 50, 90, 100), TIPS, dials):
                require(dial["tip"] == INK, "gauge-needle", f"{used}% needle tip {tip} is {dial['tip']}")
                require(used == 50 or dial["mirror"] != INK, "gauge-needle", f"{used}% ink at the mirrored tip")
                require(dial["amber"] == BULB and dial["green"] == LEAF, "gauge-arc", f"{used}% arc amber {dial['amber']} green {dial['green']}")
            edge = [{"provider": "claude", "limits": {"hours": {"used": 80, "resets": 471600}, "week": {"used": 79, "resets": 640800}}}]
            refresh_fixture(page, current, errors, with_usage(state, edge))   # the amber mark starts at exactly 80%
            marks = page.evaluate(LOOK)["high"]
            require(marks == ["80%"], "gauge-dials", f"amber marks at 79 and 80%: {marks}")
    widths = {}
    for percent, width in ((120, 21), (150, 42), (175, 42)):   # 1.3125rem would be 25.2, 31.5 (a tie, rounds up) and 36.75 px: art pixels one and two device pixels wide side by side
        with scene(browser, url, case_of(percent=percent), state) as (page, _, _):
            dials = page.evaluate(PIXELS, TIPS)
        require(len(dials) == 4 and all(d["size"] == [21, 11] and abs(d["css"] - width) < .01 for d in dials), "gauge-paint",
                f"{percent}% root: dials are not {width} CSS px wide {dials}")
        widths[percent] = width
    fresh, aged = usage(*MIXED), usage(*MIXED, seen={MIXED[0]: CLOCK - 3660, MIXED[1]: CLOCK - 3660})
    looks = []
    for listing in (fresh, aged):   # an old reading dims and adds no width, at a phone and a 175% root
        with scene(browser, url, case_of(390, 844, percent=175), with_usage(base_state(base), listing)) as (page, _, _):
            page.evaluate("() => document.querySelector('.board').click()")
            looks.append(page.evaluate(LOOK))
            panel = page.evaluate("() => { const p = document.querySelector('.panel'); return [p.scrollWidth, p.clientWidth]; }")
            require(panel[0] <= panel[1], "gauge-old", f"175% Today panel scrolls sideways {panel}")
    require(not looks[0]["old"] and len(looks[1]["old"]) == 2 and all(close(looks[0][f], looks[1][f], .5) for f in ("gauges", "gaugeWords", "scroll")),
            "gauge-old", f"175% phone strip moved with an old reading: {looks[0]['gauges']} {looks[1]['gauges']}")
    print(f"  gauge-paint {engine} roots {' '.join(f'{p}%={w}' for p, w in widths.items())}", flush=True)


def desk_state(base, callers, usage_list):
    if callers == "pair":
        state = call_fixture(base)[1]
    else:
        state = base_state(base, rooms=2, desks=6)
        for i, agent in enumerate([a for room in state["rooms"] for a in room["agents"]][:callers]):
            agent.update(state="Needs you", activity="Keep the old column order?", since=1000 + i)
    return with_usage(state, usage_list)


def desk_checks(look, plain, name, counts):
    same_layout(look, plain, name)
    phone, compact = look["key"][3], look["key"][2]
    if look["strip"]:
        require(not look["hidden"] and look["tuples"] == expected(*MIXED), "gauge-desk", f"{name} strip {look['tuples']}")
        gauges = look["gauges"]
        require(look["gaugeWords"] and all(inside(box, gauges) for box in look["gaugeWords"]), "gauge-text", f"{name} text outside {gauges}")
        require(max(look["scroll"]) <= 1, "gauge-text", f"{name} strip clips {look['scroll']}")
        require(inside(gauges, look["stage"]) or phone, "gauge-text", f"{name} strip leaves the stage {gauges} {look['stage']}")
        require(phone or inside(gauges, look["corner"]), "gauge-text", f"{name} strip leaves the corner {gauges} {look['corner']}")
        gx, gy, gw, gh = gauges
        for kind, boxes in look["others"]:
            for x, y, w, h in boxes:
                require(min(gx + gw, x + w) - max(gx, x) <= .5 or min(gy + gh, y + h) - max(gy, y) <= .5, "gauge-overlap",
                        f"{name} strip {gauges} over a {kind} {[x, y, w, h]}")
    else:
        require(look["hidden"] and (compact or not look["tuples"]), "gauge-compact", f"{name} hidden={look['hidden']} compact={compact}")
    require(not (compact and not phone) or look["hidden"], "gauge-compact", f"{name} the dials stay while calls crowd the desk")
    require(min(look["tap"]) >= 2.75 - .01 and all(look["hits"]), "gauge-tap", f"{name} tap={look['tap']} hits={look['hits']}")
    if look["head"]:
        for box in (look["head"], *look["counts"]):
            require(inside(box, look["board"]), "gauge-board", f"{name} board row {box} outside {look['board']}")
        require(look["boardScroll"] <= 1, "gauge-board", f"{name} board clips by {look['boardScroll']}")
    counts[len(look["counts"])] = counts.get(len(look["counts"]), 0) + 1


def desk_case(browser, url, base):
    counts, shown = {}, 0
    projects = {p["project"] for p in base["today"]["projects"]}
    for (width, height), percent, callers in [(s, p, c) for s in SIZES for p in (100, 125) for c in CALLERS]:
        for standalone in ((False, True) if callers in (0, 6) else (False,)):
            name = f"{width}x{height}-{percent}%-{callers}{'-standalone' if standalone else ''}"
            state = desk_state(base, callers, usage(*MIXED))
            with scene(browser, url, case_of(width, height, percent, input=STANDALONE if standalone else ""), state) as (page, current, errors):
                look = page.evaluate(LOOK)
                refresh_fixture(page, current, errors, with_usage(state, []))
                plain = page.evaluate(LOOK)
                no_gauges(plain, name)
                desk_checks(look, plain, name, counts)
                board_has_no_limits(look, projects, name)
                shown += look["strip"]
    print(f"  gauge-desk strips shown={shown} board count rows kept (rows: configs)={json.dumps(counts)}", flush=True)
    require(shown, "coverage", "gauge-desk never showed the dials")


def in_gap(look, name, rule):
    """The strip sits between the lobby and the first room, and the gap above that room is the measured strip."""
    gauges, (lobby, room) = look["gauges"], look["gap"]
    require(room is not None and gauges[1] >= lobby - .5 and gauges[1] + gauges[3] <= room + .5, rule, f"{name} strip {gauges} outside the gap {lobby} to {room}")
    require(-.5 <= room - (gauges[1] + gauges[3]) <= look["key"][0], rule, f"{name} gap {room - gauges[1] - gauges[3]:.2f} px is not the measured strip")


def phone_case(browser, url, base):
    scenes = 0
    for standalone in (False, True):
        for waiting in (1, 3):
            for warned in (False, True):
                seen = {}
                for motion in ("no-preference", "reduce"):
                    name = f"390x844 {motion} standalone={standalone} waiting={waiting} warning={warned}"
                    state = desk_state(base, waiting, usage(*MIXED))
                    with scene(browser, url, case_of(390, 844, motion=motion, input=STANDALONE if standalone else ""), state) as (page, current, errors):
                        if warned:
                            page.route(url + "state.json", FAIL, times=1)
                            page.evaluate("() => window.studioLayout.refresh()")
                        try:
                            look = page.evaluate(LOOK)
                        finally:
                            if warned:
                                page.unroute(url + "state.json", FAIL)
                        refresh_fixture(page, current, errors, state)
                    scenes += 1
                    gauges, (lobby, room) = look["gauges"], look["gap"]
                    require(look["key"][3] and look["strip"] and not look["hidden"] and look["tuples"] == expected(*MIXED), "gauge-phone", f"{name} strip {look['key']}")
                    require(len(look["calls"]) == waiting and all(y + h <= gauges[1] + .5 for _, y, _, h in look["calls"]), "gauge-phone", f"{name} calls {look['calls']} vs strip {gauges}")
                    require(all(inside(box, gauges) for box in look["gaugeWords"]) and max(look["scroll"]) <= 1, "gauge-phone", f"{name} text {look['scroll']}")
                    in_gap(look, name, "gauge-phone")
                    require(look["board"][1] + look["board"][3] <= look["viewport"][1], "gauge-phone", f"{name} Today below the first screen {look['board']}")
                    seen[motion] = [look[f] for f in ("key", "calls", "board", "sound", "lobby", "zones", "gauges", "corner")]
                require(close(seen["no-preference"], seen["reduce"]), "gauge-phone", f"standalone={standalone} waiting={waiting} warning={warned} motion moved the geometry")
    for keys in (MIXED[:2], MIXED[2:]):   # one provider: its single row must still fit the gap
        for waiting in (1, 3):
            with scene(browser, url, case_of(390, 844), desk_state(base, waiting, usage(*keys))) as (page, _, _):
                look = page.evaluate(LOOK)
            scenes += 1
            require(look["tuples"] == expected(*keys), "gauge-phone", f"{keys[0][0]} only, {waiting} waiting: {look['tuples']}")
            in_gap(look, f"{keys[0][0]} only, {waiting} waiting", "gauge-phone")
    print(f"  gauge-phone {scenes} scenes, normal and reduced motion matched", flush=True)


def resize_case(browser, url, base):
    """A desktop page turned into a phone lays out as a page opened there, with the strip measured once."""
    phone = case_of(390, 844)
    starts = (("corner", with_usage(base_state(base), usage(*MIXED)), lambda look: look["strip"] and not look["key"][3]),
              ("compact", desk_state(base, 6, usage(*MIXED)), lambda look: look["key"][2] and look["hidden"]))
    for name, state, shape in starts:
        with scene(browser, url, phone, state) as (page, _, _):
            ref = page.evaluate(LOOK)
        with scene(browser, url, case_of(), state) as (page, _, _):
            require(shape(page.evaluate(LOOK)), "gauge-resize", f"{name} start is not the case it names")
            page.set_viewport_size({"width": 390, "height": 844})
            page.evaluate("() => window.dispatchEvent(new Event('resize'))")
            look = page.evaluate(LOOK)
            in_gap(look, f"{name} resized", "gauge-resize")
            require(all(close(look[f], ref[f]) for f in ("key", "zones", "lobby", "gauges")), "gauge-resize", f"{name} resized {look['key']} differs from a page opened on a phone {ref['key']}")
            reads = page.evaluate(READS)
            require(reads == [1, 0], "gauge-resize", f"{name} render read the strip {reads[0]} times and looked it up {reads[1]} times")
        print(f"  gauge-resize {name} gap ok, reads={reads}", flush=True)


def tv_case(browser, url, base):
    state = with_usage(base_state(base, rooms=1, desks=2), usage(*MIXED))
    for row in state["rooms"][0]["agents"]:
        row.update(state="Working", done=False)
    asked = deepcopy(state)
    asked["rooms"][0]["agents"][0].update(state="Needs you", activity="Use the blue cover?")
    box = "() => { const g = document.querySelector('.gauges'); return [g.offsetLeft, g.offsetTop, g.offsetWidth, g.offsetHeight]; }"
    case = dict(width=1920, height=1080, percent=100, accessor=TV_ACCESSOR, input=TV_URL, timezone="UTC", locale="en-US")
    with scene(browser, url, case, state) as (page, current, errors):
        before = page.evaluate(box)
        require(page.evaluate(LOOK)["strip"], "gauge-tv", "the dials are hidden at 1920x1080")
        refresh_fixture(page, current, errors, asked)
        records = page.evaluate("() => tvGeometry.records")
        require(len(records) == 1 and records[0]["hold"] == 8000, "gauge-tv", f"close-up {records}")
        zoom = page.evaluate("() => tvGeometry.zoom()")
        require(abs(zoom - 1.8) < .001, "gauge-tv", f"close-up scale {zoom}")
        during = page.evaluate(box)
        returning = page.evaluate("() => tvGeometry.beginReturn()")
        require(1.02 < returning < 1.8, "gauge-tv", f"return scale {returning}")
        after, look = page.evaluate(box), page.evaluate(LOOK)
        require(before == during == after and look["gaugeWords"] and all(inside(b, look["gauges"]) for b in look["gaugeWords"]), "gauge-tv", f"strip {before} {during} {after}")
        print(f"  gauge-tv strip={before} close-up={zoom:.3f} hold={records[0]['hold']}", flush=True)


def check_gauges(browser, url, base, measure):
    engine = browser.browser_type.name
    run = {"gauge-windows": lambda: windows_case(browser, url, base), "gauge-expiry": lambda: expiry_case(browser, url, base),
           "gauge-dials": lambda: dials_case(browser, url, base, engine), "gauge-desk": lambda: desk_case(browser, url, base),
           "gauge-phone": lambda: phone_case(browser, url, base), "gauge-resize": lambda: resize_case(browser, url, base),
           "gauge-tv": lambda: tv_case(browser, url, base)}
    measured = []
    for case in CASES:
        with measure(case):
            run[case]()
        measured.append(case)
    coverage(measured, CASES, "gauge cases")
