"""Measure the shipped Studio with invented data and optional Playwright browsers."""
import argparse
from base64 import b64encode
from contextlib import closing, contextmanager
from http.client import HTTPConnection
from itertools import product
import json
from pathlib import Path
import re
import secrets
import sys
import tempfile
import threading
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
ENGINES = ("chromium", "webkit", "firefox")
TIMEOUT = 10_000
CLOCK = 9000
PLATE_SIZES = ((820, 900, 12, 124), (1440, 900, 4, 310))
# family, model, effort, state, minutes, progress, visible time units
PROFILES = {
    "extra": ("unknown", "Unknown model", "xhigh", "Needs you", 1439, [12, 14], ["23h", "59m"]),
    "question": ("sonnet", "Sonnet 5.5", None, "Needs you", 70, [1, 3], ["1h", "10m"]),
    "working": ("opus", "Opus 5.5", "high", "Working", 28, [12, 14], ["28 min"]),
    "new": ("haiku", "Haiku 5.5", None, "Working", 0, None, ["just now"]),
    "waiting": ("opus", "Opus 5.5", None, "Waiting", 65, [12, 14], ["1h", "5m"]),
}


class LayoutFault(Exception):
    """A named assertion against a measured case."""


class Arguments(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def plate_cases():
    for (width, height, desks, plate), percent, profile in product(
        PLATE_SIZES, (100, 125), ("extra", "question", "working", "new")
    ):
        yield dict(id=f"plate-{width}x{height}-{percent}-{profile}", width=width, height=height,
                   percent=percent, desks=desks, plate=plate, profile=profile)


def plate_fixture(case, base):
    rows, expected = [], {}
    for i in range(case["desks"]):
        profile = case["profile"] if i == 0 else "waiting" if i == case["desks"] - 1 else "working"
        family, model, effort, state, minutes, progress, units = PROFILES[profile]
        aid = f"0-{i}"
        activity = "Keep the old column order?" if state == "Needs you" else ""
        rows.append(dict(id=aid, name=f"Desk {i + 1}", family=family, model=model, effort=effort,
                         state=state, since=base["now"] - minutes * 60, progress=progress,
                         activity=activity, done=False, subagents=[]))
        expected[aid] = dict(model=model.split()[0], effort=effort, state=state, units=units,
                             count="/".join(map(str, progress)) if progress else None)
    return {**base, "rooms": [{"project": "moonbase-app", "agents": rows}], "home": []}, expected


def fixture_rows(state):
    rows = [row for room in state["rooms"] for row in room["agents"]]
    ids = [row["id"] for row in rows]
    if (not rows or len(ids) != len(set(ids)) or
            any(not re.fullmatch(r"[0-9]+-[0-9]+", aid) for aid in ids) or
            len({room["project"] for room in state["rooms"]}) != len(state["rooms"]) or
            state["home"] or not isinstance(state["now"], (int, float)) or not state["now"]):
        raise ValueError("malformed fixture: expected unique room and desk IDs, a clock and empty home")
    return rows


@contextmanager
def studio_server(key):
    sys.path.insert(0, str(ROOT))
    import agents
    import demo
    import server

    with tempfile.TemporaryDirectory(prefix="studio-layout-") as directory:
        root = Path(directory)
        agents.DATA = root
        server.KEY_FILE, server.source = root / "key", demo
        server.KEY_FILE.write_text(key, encoding="utf-8")
        demo.clock = lambda: CLOCK
        server.shared["state"] = demo.snapshot()
        with server.make_server("127.0.0.1", 0) as web:
            listener = threading.Thread(target=web.serve_forever, kwargs={"poll_interval": .01})
            listener.start()
            try:
                yield f"http://127.0.0.1:{web.server_port}/{key}/"
            finally:
                web.shutdown()
                listener.join(2)
                if listener.is_alive():
                    raise RuntimeError("Studio listener did not stop")


ACCESSOR = """
window.studioLayout = {get busy() { return busy; },
    get rows() { return everyone().map(a => [a.id, a.state, a.since]); },
    refresh};
"""
PREAMBLE = """
window.layoutFrame = window.requestAnimationFrame.bind(window);
window.requestAnimationFrame = () => 0;
window.setInterval = () => 0;
localStorage.setItem('muted', 'yes');
"""
READY = """expected => {
    const studio = window.studioLayout, lost = document.querySelector('.lost');
    return lost?.textContent.trim() || (studio && !studio.busy &&
        JSON.stringify(studio.rows) === JSON.stringify(expected));
}"""
READINESS_SNAPSHOT = """expected => {
    const studio = window.studioLayout, rows = studio?.rows;
    const lost = document.querySelector('.lost')?.textContent.trim() || '';
    const knownStatus = "Can't reach your computer. This may be out of date, and will update when it's back.";
    const snapshot = { accessor: !!studio, hidden: document.hidden,
        busy: typeof studio?.busy === 'boolean' ? studio.busy : null,
        lost: !lost || lost === knownStatus ? lost : '[redacted]', rows: 'unavailable' };
    if (!Array.isArray(rows)) return snapshot;
    snapshot.rows = 'match';
    for (let index = 0; index < Math.max(rows.length, expected.length); index++) {
        const actual = rows[index], want = expected[index];
        if (JSON.stringify(actual) === JSON.stringify(want)) continue;
        const safe = Array.isArray(actual) ? actual.slice(0, 3).map((value, field) =>
            (field === 2 ? Number.isFinite(value) : expected.some(row => row[field] === value))
                ? value : '[redacted]') : '[redacted]';
        snapshot.rows = { index, expected: want ?? null, actual: index < rows.length ? safe : null };
        break;
    }
    return snapshot;
}"""
STABILIZE = """async (geometry, {beforeFonts, afterFonts, message = 'Studio geometry did not stabilize'} = {}) => {
    let timer;
    try {
        await Promise.race([
            (async () => {
                if (beforeFonts) await beforeFonts();
                await document.fonts.ready;
                if (afterFonts) await afterFonts();
                let before;
                for (;;) {
                    await new Promise(resolve => window.layoutFrame(resolve));
                    const after = JSON.stringify(geometry());
                    if (after === before) return;
                    before = after;
                }
            })(),
            new Promise((_, reject) => {
                timer = setTimeout(() => reject(new Error(message)), 10000);
            })
        ]);
    } finally {
        clearTimeout(timer);
    }
}"""
STABLE = f"""() => ({STABILIZE})(() => [...document.querySelectorAll('.rooms *, .queue *')].map(e => {{
    const r = e.getBoundingClientRect();
    return [r.x, r.y, r.width, r.height];
}}))"""


REFRESH = """async () => {
    let timer;
    try {
        await Promise.race([
            window.studioLayout.refresh(),
            new Promise((_, reject) => {
                timer = setTimeout(() => reject(new Error('Studio refresh timed out')), 10000);
            })
        ]);
    } finally {
        clearTimeout(timer);
    }
}"""


def ready(page, state, errors):
    from playwright.sync_api import TimeoutError as PlaywrightTimeout

    expected = [[a["id"], a["state"], a["since"]] for a in fixture_rows(state)]
    try:
        page.wait_for_function(READY, arg=expected, polling=50, timeout=TIMEOUT)
    except PlaywrightTimeout:
        try:
            snapshot = json.dumps(page.evaluate(READINESS_SNAPSHOT, expected))
        except Exception:
            snapshot = "unavailable"
        detail = f"Studio readiness timed out after {TIMEOUT} ms snapshot={snapshot}"
        if errors:
            detail = f"{errors[0]} | {detail}"
        raise RuntimeError(detail) from None
    except Exception:
        if not errors:
            raise
    if errors:
        raise RuntimeError(errors[0])
    lost = page.locator(".lost").text_content(timeout=TIMEOUT).strip()
    if lost:
        raise RuntimeError("Studio status became nonempty")
    page.evaluate(STABLE)


@contextmanager
def scene(browser, url, case, state):
    fixture_rows(state)
    current = [state]
    accessor = ACCESSOR + case.get("accessor", "")
    if "mode" in case:
        from studio_bubbles import BUBBLE_ACCESSOR, instrument_seat_draw

        accessor += BUBBLE_ACCESSOR
    context = browser.new_context(viewport={k: case[k] for k in ("width", "height")},
                                  reduced_motion="no-preference", service_workers="block")
    errors = []
    try:
        page = context.new_page()
        page.set_default_timeout(TIMEOUT)
        page.on("pageerror", lambda error: errors.append(f"page error: {error}"))
        page.on("crash", lambda _: errors.append("page crashed"))

        def route_asset(route):
            try:
                asset = route.request.url
                if urlsplit(asset).netloc != urlsplit(url).netloc or urlsplit(asset).scheme != "http":
                    route.abort()
                elif asset == url + "state.json":
                    route.fulfill(json=current[0])
                elif asset == url + "studio.js":
                    response = route.fetch(timeout=TIMEOUT, max_redirects=0)
                    if not response.ok:
                        raise RuntimeError(f"Studio script HTTP {response.status}")
                    root_size = f"document.documentElement.style.fontSize = '{case['percent']}%';\n"
                    clock = f"Date.now = () => {CLOCK * 1000};\n"
                    source = response.text()
                    if "mode" in case:
                        source = instrument_seat_draw(source)
                    route.fulfill(response=response, body=root_size + clock + PREAMBLE + case.get("input", "") + source + accessor)
                else:
                    route.continue_()
            except Exception as error:
                errors.append(f"asset route: {error}")
                route.abort()

        page.route("**/*", route_asset)
        response = page.goto(url, timeout=TIMEOUT)
        if response is None or not response.ok:
            raise RuntimeError(f"Studio page HTTP {response.status if response else 'no response'}")
        ready(page, state, errors)
        try:
            yield page, current, errors
        finally:
            if errors:
                raise RuntimeError(errors[0])
            if page.locator(".lost").text_content(timeout=TIMEOUT).strip():
                raise RuntimeError("Studio status became nonempty")
    finally:
        context.close()


def require(condition, rule, detail):
    if not condition:
        raise LayoutFault(f"{rule} {detail}")


def coverage(actual, expected, what):
    require(actual, "coverage", f"no {what} measured")
    require(sorted(actual) == sorted(expected), "identity",
            f"{what}: expected {sorted(expected)}, measured {sorted(actual)}")


PLATES = r"""({ expected, plateWidth }) => {
    const rect = element => element.getBoundingClientRect();
    const clean = text => text.replace(/\s+/g, ' ').trim();
    const box = ({ left, right, top, bottom }) => ({ left, right, top, bottom });
    const overlap = (a, b) => ({
        left: Math.max(a.left, b.left), right: Math.min(a.right, b.right),
        top: Math.max(a.top, b.top), bottom: Math.min(a.bottom, b.bottom)
    });
    const area = r => r.right > r.left && r.bottom > r.top;
    const visible = el => getComputedStyle(el).visibility === 'visible' &&
        getComputedStyle(el).opacity !== '0' &&
        !el.closest('.hidden') && ![...el.getClientRects()].every(r => !area(r));
    function clip(r, el, plate) {
        let result = box(r);
        for (; el && el !== plate; el = el.parentElement) {
            const css = getComputedStyle(el), bounds = rect(el);
            const clips = axis => ['hidden', 'clip', 'scroll', 'auto'].includes(axis);
            result = overlap(result, {
                left: clips(css.overflowX) ? bounds.left + parseFloat(css.borderLeftWidth) : -Infinity,
                right: clips(css.overflowX) ? bounds.right - parseFloat(css.borderRightWidth) : Infinity,
                top: clips(css.overflowY) ? bounds.top + parseFloat(css.borderTopWidth) : -Infinity,
                bottom: clips(css.overflowY) ? bounds.bottom - parseFloat(css.borderBottomWidth) : Infinity
            });
        }
        return result;
    }
    function textWidth(line, text) {
        const sample = document.createElement('span');
        Object.assign(sample.style, { position: 'absolute', whiteSpace: 'nowrap' });
        sample.textContent = text;
        line.append(sample);
        try {
            return rect(sample).width;
        } finally {
            sample.remove();
        }
    }
    function bounds(plate) {
        const r = rect(plate), css = getComputedStyle(plate);
        return {
            left: Math.max(r.left, r.left + parseFloat(css.paddingLeft) - 0.5),
            right: Math.min(r.right, r.right - parseFloat(css.paddingRight) + 0.5),
            top: r.top, bottom: r.bottom
        };
    }
    const outside = (part, inner) => part.left < inner.left || part.right > inner.right ||
        part.top < inner.top || part.bottom > inner.bottom;
    function fragments(line, plate) {
        const words = [], parts = [];
        const walker = document.createTreeWalker(line, NodeFilter.SHOW_TEXT);
        for (let node = walker.nextNode(); node; node = walker.nextNode()) {
            const el = node.parentElement;
            if (!visible(el)) continue;
            const kind = ['state', 'steps', 'effort', 'version'].find(k => el.closest('.' + k)) || 'model';
            for (const match of node.data.matchAll(/[^ \t\r\n]+/g)) {
                if (!clean(match[0])) continue;
                const range = document.createRange();
                range.setStart(node, match.index);
                range.setEnd(node, match.index + match[0].length);
                const raw = [...range.getClientRects()].filter(area);
                const clipped = raw.map(r => clip(r, el, plate));
                const shown = clipped.filter(area);
                const whole = raw.length === 1 && shown.length === 1 &&
                    raw[0].width - (shown[0].right - shown[0].left) <= 0.01 &&
                    shown[0].top <= (raw[0].top + raw[0].bottom) / 2 &&
                    shown[0].bottom >= (raw[0].top + raw[0].bottom) / 2;
                const word = { text: clean(match[0]), kind, raw: raw.map(box), shown, whole };
                words.push(word);
                for (const r of shown) parts.push({ ...r, text: word.text, kind });
            }
        }
        for (const el of line.querySelectorAll('svg, .steps i')) {
            if (!visible(el)) continue;
            const kind = el.matches('svg') ? 'bars' : 'step';
            const r = rect(el), part = clip(r, el, plate);
            if (area(part)) parts.push({ ...part, text: kind, kind,
                intact: r.left === part.left && r.right === part.right &&
                    r.top === part.top && r.bottom === part.bottom });
        }
        return { words, parts };
    }
    // A real, fractionally clipped Range tests the same bounds predicate as every word.
    function subpixel(plate, inner) {
        const strip = document.createElement('span');
        Object.assign(strip.style, { position: 'absolute', top: '4px', width: '0.4px',
            overflow: 'hidden', whiteSpace: 'nowrap' });
        strip.textContent = 'Working';
        plate.append(strip);
        try {
            return [inner.right - 0.5, inner.right + 0.25].map(left => {
                strip.style.left = (left - rect(plate).left) + 'px';
                const [word] = fragments(strip, plate).parts;
                return word && { left: word.left, right: word.right, limit: inner.right,
                    width: word.right - word.left, outside: outside(word, inner) };
            });
        } finally {
            strip.remove();
        }
    }

    const metrics = [], faults = [];
    let strips;
    for (const plate of document.querySelectorAll('.plate')) {
        const id = plate.dataset.open, want = expected[id], inner = bounds(plate);
        const width = rect(plate).width, lines = [...plate.querySelectorAll(':scope > .line')];
        const detail = { id, width, lines: lines.length };
        metrics.push(detail);
        if (!want) continue;
        const fail = (rule, measured) => faults.push({ rule, id, measured });
        if (width !== plateWidth) fail('width', { expected: plateWidth, measured: width });
        if (lines.length !== 2) {
            fail('lines', lines.length);
            continue;
        }
        if (!strips) strips = subpixel(plate, inner);
        const [model, state] = lines.map(line => fragments(line, plate));
        detail.fragments = model.parts.length + state.parts.length;
        const shown = (line, kind) => line.words.filter(w => w.kind === kind && w.shown.length);
        const texts = words => words.map(w => w.text);
        const nowrap = getComputedStyle(lines[0]).whiteSpace;
        if (nowrap !== 'nowrap') fail('nowrap', nowrap);

        const effort = shown(model, 'effort');
        const effortText = texts(effort).join(' ');
        const effortBox = plate.querySelector('.effort');
        const effortRows = new Set(effort.flatMap(w => w.raw.map(r => r.top)));
        detail.effort = effortText;
        if (want.effort === 'xhigh' &&
            ((effort.length && (effortText !== 'Extra high' || effortRows.size !== 1 ||
                effort.some(w => !w.whole))) || (plateWidth === 310 && !effort.length))) {
            fail('pair', { text: effortText, rows: [...effortRows], ranges: effort });
        }

        for (const { parts } of [model, state]) {
            for (const part of parts) {
                if (outside(part, inner)) fail('outside', { part, inner, width: part.right - part.left });
            }
        }
        const modelText = texts(shown(model, 'model')).join(' ');
        if (modelText !== want.model || shown(model, 'model').some(w => !w.whole)) {
            fail('model', { expected: want.model, measured: modelText });
        }
        const bars = model.parts.filter(p => p.kind === 'bars');
        if (want.effort) {
            const paths = effortBox?.querySelectorAll('svg path');
            const on = (paths && [...paths].map(path => path.getAttribute('class')).join(' '));
            const expectedBars = want.effort === 'high' ? 'on on on off off' : 'on on on on off';
            if (bars.length !== 1 || !bars[0].intact || on !== expectedBars ||
                (!effort.length && Math.abs(bars[0].right - rect(lines[0]).right) > 1)) {
                fail('bars', { bars, paths: on, right: rect(lines[0]).right });
            }
        } else if (effortBox) {
            fail('effort', effortBox.textContent);
        }
        const stateWords = shown(state, 'state');
        const stateText = stateWords[0]?.text;
        const units = texts(stateWords.slice(1));
        detail.state = stateText;
        detail.time = units;
        if (stateText !== want.state || !stateWords[0]?.whole) {
            fail('state', { expected: want.state, measured: stateWords });
        }
        if (units.some((unit, i) => unit !== want.units[i])) {
            fail('time', { expected: want.units, measured: units });
        }

        const steps = plate.querySelector('.steps');
        const count = shown(state, 'steps');
        detail.count = texts(count).join(' ');
        if (want.count) {
            const first = state.words.find(w => w.kind === 'state')?.raw[0];
            const stateWidth = first ? first.right - first.left : Infinity;
            const gap = parseFloat(getComputedStyle(lines[1]).columnGap);
            const countWidth = textWidth(lines[1], want.count);
            const lineWidth = rect(lines[1]).width;
            const required = getComputedStyle(document.documentElement).fontSize === '16px' ||
                stateWidth + gap + countWidth <= lineWidth;
            Object.assign(detail, { stateWidth, gap, countWidth, lineWidth, required });
            if ((required || count.length) && (detail.count !== want.count || count.some(w => !w.whole))) {
                fail('count', { expected: want.count, measured: count, stateWidth, gap,
                    countWidth, lineWidth });
            }
            if (steps?.querySelectorAll('i').length &&
                state.parts.some(p => p.kind === 'step' && !p.intact)) fail('step', state.parts);
        } else if (steps) {
            fail('count', { expected: null, measured: steps.textContent });
        }
        for (const [index, measured] of [model, state].entries()) {
            const words = measured.words.filter(w => w.shown.length);
            const centers = words.flatMap(w => w.raw.map(r => (r.top + r.bottom) / 2));
            if (Math.max(...centers) - Math.min(...centers) > 0.5) {
                fail('row', { line: index + 1, centers });
            }
            for (const word of words) {
                if (!word.whole) fail('word', word);
            }
            const sorted = [...measured.parts].sort((a, b) => a.left - b.left);
            for (let i = 1; i < sorted.length; i++) {
                const a = sorted[i - 1], b = sorted[i], intersection = overlap(a, b);
                if (intersection.right - intersection.left > 0.5 &&
                    intersection.bottom - intersection.top > 0.5) fail('overlap', { a, b });
            }
        }
    }
    return { metrics, faults, strips, root: parseFloat(getComputedStyle(document.documentElement).fontSize) };
}"""


def measured_faults(faults):
    if faults:
        fault = faults[0]
        raise LayoutFault(f"{fault['rule']} {fault['id']} measured={json.dumps(fault['measured'])}")


def check_plates(page, case: dict) -> None:
    result = page.evaluate(PLATES, {"expected": case["expected"], "plateWidth": case["plate"]})
    metrics = result["metrics"]
    coverage([entry["id"] for entry in metrics], case["expected"], "plates")
    require(result["root"] == 16 * case["percent"] / 100, "root", f"measured {result['root']}px")
    require(sum(entry.get("fragments", 0) for entry in metrics), "coverage", "no plate fragments measured")
    print(f"  plates={len(metrics)} rem={result['root']} widths={sorted({e['width'] for e in metrics})}"
          f" fragments={sum(e.get('fragments', 0) for e in metrics)} strips={result['strips']}"
          f" first={metrics[0]} last={metrics[-1]}", flush=True)
    measured_faults(result["faults"])
    inside, across = result["strips"] or (None, None)
    require(inside and across and 0 < inside["width"] < 1 and 0 < across["width"] < 1 and
            not inside["outside"] and across["outside"], "outside", f"strip control {result['strips']}")


def check_coordinator_slot(browser, url, base) -> None:
    from studio_bubbles import bubble_fixture

    case = dict(width=834, height=1178, percent=100)
    fixture = {**case, "rooms": 1, "desks": 5, "activity": "short", "mode": "ordinary"}
    state = bubble_fixture(fixture, base)
    rows = state["rooms"][0]["agents"]
    for i in range(2, 5):
        rows[i].update(team=[rows[i % 2]["id"]], state="Waiting",
                       name=f"Fixture coordinator {i}")
    expected_plates = ["0-0", "0-1"]
    expected_tags = ["0-2", "0-3", "0-4"]
    with scene(browser, url, case, state) as (page, _, _errors):
        result = page.evaluate("""() => {
            const stage = document.querySelector('.studio');
            const rect = node => {
                const r = node.getBoundingClientRect();
                return {id: node.dataset.open ?? '', left: r.left - stage.getBoundingClientRect().left,
                    width: r.width, height: r.height};
            };
            return {viewport: [innerWidth, innerHeight], root: parseFloat(getComputedStyle(document.documentElement).fontSize),
                signs: document.querySelectorAll('.studio .sign').length,
                plates: [...stage.querySelectorAll('.plate')].map(rect),
                tags: [...stage.querySelectorAll('.tag')].map(rect)};
        }""")
        coverage([item["id"] for item in result["plates"]], expected_plates, "coordinator plates")
        coverage([item["id"] for item in result["tags"]], expected_tags, "coordinator tags")
        require(result["viewport"] == [834, 1178], "viewport", f"measured {result['viewport']}")
        require(result["root"] == 16, "root", f"measured {result['root']}px")
        require(result["signs"] == 1, "coverage", f"expected one room sign, measured {result['signs']}")
        require(all(item["width"] > 0 and item["height"] > 0 for item in result["plates"] + result["tags"]),
                "coverage", f"nonpositive coordinator bounds {result}")
        by_id = {item["id"]: item for item in result["plates"]}
        first, second = by_id["0-0"], by_id["0-1"]
        require(abs(first["left"] - 18) <= 0.25, "coordinator-slot-position",
                f"834x1178 desk=0-0 left={first['left']} expected=18 width={first['width']}")
        require(all(abs(item["width"] - 244) <= 0.25 for item in (first, second)), "coordinator-slot-width",
                f"834x1178 widths={first['width']},{second['width']} expected=244")
        print(f"  coordinator plates={result['plates']} tags={[item['id'] for item in result['tags']]}", flush=True)
        require(abs(second["left"] - 298) <= 0.25, "coordinator-slot-position",
                f"834x1178 desk=0-1 left={second['left']} expected=298 width={second['width']}")


def check_seats(page, state, sample, previous_lobby=()):
    from studio_bubbles import SEATED_FRAMES, expected_seats, waiting_rows

    result = page.evaluate(SEATED_FRAMES)
    lobby = {a["id"] for a in waiting_rows(state)[:result["calls"]]}
    expected = expected_seats(state, lobby.union(previous_lobby))
    draws = result["draws"]
    seats = [seat for draw in draws for seat in draw]

    def inventory(readings):
        rooms = {room: [] for room in expected}
        for seat in readings:
            rooms.setdefault(seat["room"], []).append(seat["id"])
        return {room: sorted(ids) for room, ids in rooms.items()}

    frames = [inventory(seat for seat in seats if seat["frame"] == frame) for frame in (0, 1)]
    differences = {frame: {"expected": expected, "measured": measured}
                   for frame, measured in enumerate(frames) if measured != expected}
    require(any(expected.values()) and not differences, "coverage",
            f"{sample} seated frames={json.dumps(differences)}")
    measured = [inventory(draw) for draw in draws]
    require(measured == [expected, expected], "coverage", f"{sample} seated draws={json.dumps(measured)}")
    return sorted(seats, key=lambda seat: (seat["id"], seat["frame"]))


def check_bubbles(page, case: dict) -> None:
    from studio_bubbles import BUBBLES, SHOWN, activity_expectations

    state, sample = case["state"], case["sample"]
    expected = activity_expectations(state)
    seats = check_seats(page, state, sample, case.get("previous_lobby", ()))
    result = page.evaluate(BUBBLES, seats)
    nodes = result["nodes"]
    coverage([node["id"] for node in nodes], expected, "activity bubbles")
    counts = {kind: sum(n["kind"] == kind for n in nodes)
              for kind in ("shown", "walking", "left-out", "invisible")}
    print(f"  {sample} scale={result['scale']} wall={result['wall']} {counts}", flush=True)
    require(not counts["invisible"], "shown", f"{sample} {counts}")
    if sample != "transition":
        require(counts["shown"], "shown", f"{sample} {counts}")
    if case["mode"] == "ordinary" and case["activity"] == "short":
        target = SHOWN[case["width"], case["height"]][case["rooms"] - 4]
        require(counts["shown"] >= target, "minimum", f"shown={counts['shown']} minimum={target}")
    for node in nodes:
        aid = node["id"]
        text, room = expected[aid]
        require(node["room"] == room, "identity", f"{aid} measured in {node['room']} expected {room}")
        require(node["text"] == text, "text", f"{aid} expected {text!r}, measured {node['text']!r}")
        if node["kind"] == "walking":
            require(sample == "transition", "walking", f"{aid} still walking at {sample}")
        else:
            tree = page.locator(f'.rooms p[data-for="{aid}"]:not(.ask)').aria_snapshot(timeout=TIMEOUT)
            require(text in tree, "text", f"{aid} accessible text missing from {tree!r}")

    measured_faults(result["faults"])


def check_queue(page, waiting, layout):
    expected = [(a["id"], a["name"], a["activity"]) for a in waiting[:layout["calls"]]]
    calls = page.locator(".queue .call").evaluate_all("""nodes => nodes.map(n => [n.dataset.for, n.querySelector('b')?.textContent,
        n.querySelector('.clip')?.textContent, n.dataset.open, n.getBoundingClientRect().width, n.tagName])""")
    require([tuple(c[:3]) for c in calls] == expected, "queue-order", repr(calls))
    require(all(c[0] == c[3] and c[4] > 44 and c[5] == "BUTTON" for c in calls), "queue-action", repr(calls))
    if calls and layout["innerWidth"] > 700:
        require(max(c[4] for c in calls) - min(c[4] for c in calls) <= 1, "queue-width", repr(calls))


def check_ink(page, rows, measure, rule):
    from studio_bubbles import INK, INK_REFERENCE, INK_STYLE

    visible = [r for r in rows if not r["fallback"]]
    if not visible:
        return

    def pixels(observations):
        shot = page.screenshot(scale="css", timeout=TIMEOUT)
        records = page.evaluate(INK_STYLE, observations)
        reference_page = page.context.new_page()
        try:
            reference_page.set_viewport_size(page.viewport_size)
            reference_page.evaluate(INK_REFERENCE, records)
            reference = reference_page.screenshot(scale="css", timeout=TIMEOUT)
        finally:
            reference_page.close()
        return page.evaluate(INK, {"png": b64encode(shot).decode(), "reference": b64encode(reference).decode(),
                                   "observations": records})

    observed = pixels(visible)
    coverage([r["lead"] for r in observed], [r["lead"] for r in visible], "painted question readings")
    scroll = page.evaluate("() => [window.scrollX, window.scrollY]")
    for reading in observed:
        aid = reading["lead"]
        if reading.get("offscreen"):
            try:
                page.locator(f'.rooms p.ask[data-for="{aid}"]').scroll_into_view_if_needed(timeout=TIMEOUT)
                page.evaluate(STABLE)
                retry = [r for r in measure()["observations"] if r["lead"] == aid and not r["fallback"]]
                coverage([r["lead"] for r in retry], [aid], "scrolled question ranges")
                readings = pixels(retry)
                coverage([r["lead"] for r in readings], [aid], "scrolled ink readings")
                reading = readings[0]
            finally:
                page.evaluate("([x, y]) => window.scrollTo(x, y)", scroll)
                page.evaluate(STABLE)
        require(reading.get("painted"), rule, f"{aid} painted-question-and-dot {json.dumps(reading)}")
        require(reading["contrast"] >= 4.5, rule, f"{aid} glyph-contrast {json.dumps(reading)}")


def visit_rows(case, state, stop):
    from studio_bubbles import expected_visits

    return [(case["id"], stop, row["lead"], row["thread"]) for row in expected_visits(state)]


def check_visits(page, case: dict) -> tuple:
    from studio_bubbles import INVENTORY, SIZES, TALL, VISITS, WALL40, WIDE, expected_visits, waiting_rows

    state, stop, tag = case["state"], case["stop"], case["id"]
    expected, waiting = expected_visits(state), waiting_rows(state)
    rule = f"visit{stop}"

    seats = check_seats(page, state, tag)

    def measure():
        return page.evaluate(VISITS, {"expected": expected, "waiting": [a["id"] for a in waiting], "seats": seats})

    inventory = page.evaluate(INVENTORY)
    result = measure()
    rows, layout = result["observations"], result["layout"]
    coverage(result["ids"], [r["lead"] for r in expected], "coordinator question IDs")
    measured_faults([{**fault, "rule": rule} for fault in result["faults"]])
    actual = [(tag, stop, r["lead"], r["thread"]) for r in rows]
    coverage(actual, visit_rows(case, state, stop), "settled visits")
    check_queue(page, waiting, layout)
    for row in expected:
        aid = row["lead"]
        tree = page.locator(f'.rooms p.ask[data-for="{aid}"]').aria_snapshot(timeout=TIMEOUT)
        require(tree.count(f"{row['name']} needs you") == 1, rule,
                f"{aid} accessible-question {json.dumps({'lead': aid, 'thread': row['thread'], 'tree': tree})}")

    by_lead = {r["lead"]: r for r in rows}
    if tag == WALL40:
        require(layout["scale"] == 2 and layout["wall"] == 40 and
                sorted(layout["walls"]) == sorted([room["project"], 40] for room in state["rooms"]),
                "wall40", repr(layout))
        if stop == 1:
            room_marks = [r for r in rows if r["roomVisit"]]
            require(room_marks and not any(r["fallback"] for r in room_marks), rule, "wall40 room ink missing")
        else:
            require(all(by_lead[aid]["roomVisit"] and by_lead[aid]["fallback"]
                        for aid in ("0-3", "1-3")), rule, "wall40 expected room fallback for 0-3 and 1-3")
    if case["mode"] == "visits" and tag.startswith("bubble-") and (case["width"], case["height"]) in SIZES[:2]:
        lobby = rows[0] if stop == 1 else rows[-1]
        require(lobby["destination"] == "lobby" and not lobby["fallback"], rule, f"lobby {json.dumps(lobby)}")
    if (stop == 2 and tag in (WIDE, TALL, WALL40, "cutoff-1210x650", "cutoff-recovered")):
        row = by_lead["0-3"]
        fallback = tag in (WALL40, "cutoff-1210x650")
        require(row["thread"] == "0-1" and row["destination"] == "moonbase-app" and row["fallback"] == fallback,
                rule, f"moonbase witness {json.dumps(row)}")
        if tag == "cutoff-1210x650":
            compact = row["compact"]
            require(compact["needed"] > compact["available"] and
                    compact["paper"]["left"] >= row["region"]["left"] and
                    compact["paper"]["right"] <= row["region"]["right"],
                    rule, f"0-3 compact-height {json.dumps(compact)}")
    if tag == "cross-room":
        for aid, thread, source, destination in (("1-3", "0-1", "pocket-synth", "moonbase-app"),
                                                 ("0-3", "1-1", "moonbase-app", "pocket-synth")):
            row = by_lead[aid]
            require(row["thread"] == thread and row["destination"] == destination and
                    (row["sourceSign"] or {}).get("name") == source and
                    (row["destSign"] or {}).get("name") == destination,
                    "cross-destination", json.dumps(row))

    check_ink(page, rows, measure, rule)
    require(inventory == page.evaluate(INVENTORY), "other-labels", f"stop={stop} measurement changed non-question labels")
    head_sign = {r["lead"]: r["headSign"] for r in rows if r["headSign"] and min(r["headSign"]) > 0}
    print(f"  stop={stop} head-sign={json.dumps(head_sign)}", flush=True)
    return rows, inventory


def visit_phase(page, case, state, stop, observations, reference=None):
    rows, inventory = check_visits(page, {**case, "state": state, "stop": stop})
    if reference is not None:
        require(inventory == reference, "cross-other-labels", "labels, activities or lobby calls changed")
    passed = [(case["id"], stop, r["lead"], r["thread"], r["fallback"]) for r in rows]
    observations.extend(passed)
    print(f"  passed stop={stop} case={case['id']} visits={json.dumps([r[:4] for r in passed])}", flush=True)
    return inventory


def refresh_fixture(page, current, errors, state):
    fixture_rows(state)
    current[0] = state
    page.evaluate(REFRESH)
    ready(page, state, errors)


def bubble_case(browser, url, case, base, observations, measure):
    from studio_bubbles import (CAPTURE_VISIT, LEAD_POSITIONS, MOTION, SETTLE, SIZES, WIDE,
                                bubble_fixture, cross_room, expected_visits, waiting_rows)

    state, tag = bubble_fixture(case, base), case["id"]
    with scene(browser, url, case, state) as (page, current, errors):
        check_bubbles(page, {**case, "state": state, "sample": "initial"})
        if case["mode"] != "visits":
            return
        visit_phase(page, case, state, 1, observations)
        before = page.evaluate(LEAD_POSITIONS, expected_visits(state))
        calls = page.evaluate("() => window.studioLayout.plan.calls")
        previous_lobby = [a["id"] for a in waiting_rows(state)[:calls]]
        state = bubble_fixture(case, base, stop=1)
        refresh_fixture(page, current, errors, state)
        page.evaluate("() => window.studioLayout.advance(0)")
        check_bubbles(page, {**case, "state": state, "sample": "transition", "previous_lobby": previous_lobby})
        witness = case["rooms"] == 5 and (case["width"], case["height"]) in SIZES[:2]
        motion = page.evaluate(MOTION, {"before": before, "witness": witness, "timeout": TIMEOUT})
        if motion["remaining"]:
            raise TimeoutError(f"actors did not settle in 600 steps: {motion['remaining']}")
        require(not motion["unproven"] and not motion["visibilityFaults"] and
                (not witness or motion["witness"]["passed"]), "walking", f"stop=2 {json.dumps(motion)}")
        if witness:
            print(f"  walking 4-3 {json.dumps(motion['witness'])}", flush=True)
        if tag == WIDE:
            third = next(lead for lead in motion["leads"] if lead["id"] == "2-3")
            calls = page.evaluate("() => window.studioLayout.plan.calls")
            lobby = [a["id"] for a in waiting_rows(state)[:calls]]
            require(previous_lobby[2:3] == ["2-0"] and lobby[2:3] == ["2-1"] and
                    third["from"]["askId"] == "2-0" and third["from"]["position"][0] == "lobby" and
                    third["from"]["position"] == third["to"]["position"],
                    "visit2", f"same-slot {json.dumps(third)}")
            print(f"  same-slot {json.dumps(third)}", flush=True)
        page.evaluate(STABLE)
        check_bubbles(page, {**case, "state": state, "sample": "settled"})
        reference = visit_phase(page, case, state, 2, observations)
        if tag != WIDE:
            return

        page.evaluate(CAPTURE_VISIT)
        scroll = page.evaluate("() => [window.scrollX, window.scrollY]")
        try:
            for resize_tag, height in (("cutoff-1210x650", 650), ("cutoff-recovered", 702)):
                with measure(resize_tag):
                    page.evaluate("""() => {
                        const studio = window.studioLayout, before = studio.plan;
                        studio.resized = () => studio.plan !== before;
                    }""")
                    page.set_viewport_size({"width": 1210, "height": height})
                    page.wait_for_function(
                        "height => innerWidth === 1210 && innerHeight === height && window.studioLayout.resized()",
                        arg=height, polling=50, timeout=TIMEOUT)
                    for expression in (STABLE, SETTLE, STABLE):
                        broken = page.evaluate(expression)
                        identity = broken or page.evaluate("() => window.studioLayout.sameVisit()")
                        require(identity == {"same": True, "kind": "ask", "id": "0-1"}, "visit-identity",
                                f"0-3 expected ask 0-1 {json.dumps(identity)}")
                    visit_phase(page, {**case, "id": resize_tag, "height": height}, state, 2, observations)
        finally:
            page.evaluate("([x, y]) => window.scrollTo(x, y)", scroll)
            page.evaluate(STABLE)

    with measure("cross-room"):
        cross = cross_room(bubble_fixture(case, base, stop=1))
        with scene(browser, url, case, cross) as (page, _, _errors):
            page.evaluate(SETTLE)
            page.evaluate(STABLE)
            visit_phase(page, {**case, "id": "cross-room"}, cross, 2, observations, reference)


def sanitized(message, key):
    message = re.sub(r"https?://[^\s'\"<>]+", "[URL]", str(message))
    return " ".join(message.replace(key, "[key]").splitlines())


def case_ids(engine, cases, count, label):
    ids = {case["id"] for case in cases}
    if len(cases) != count or len(ids) != count:
        raise ValueError(f"{engine}: malformed {label} case table count={len(cases)}, unique={len(ids)}")
    if any(not re.fullmatch(r"[a-z0-9-]+", aid) for aid in ids):
        raise ValueError(f"{engine}: malformed case ID")
    return ids


def bubble_case_ids(engine, cases):
    from studio_bubbles import SHAPES, SIZES

    ids = case_ids(engine, cases, 48, "bubble")
    fields = ("width", "height", "rooms", "desks", "activity", "mode", "percent")
    configurations = [tuple(case[field] for field in fields) for case in cases]
    expected = {(width, height, rooms, desks, activity, mode, 100)
                for (width, height), (rooms, desks), activity, mode in
                product(SIZES, SHAPES, ("short", "long"), ("ordinary", "questions", "visits"))}
    measured = set(configurations)
    if measured != expected:
        raise ValueError(f"{engine}: malformed bubble case configurations unique={len(measured)}, "
                         f"missing={sorted(expected - measured)}, unexpected={sorted(measured - expected)}")
    for case, (width, height, rooms, desks, activity, mode, _) in zip(cases, configurations):
        expected_id = f"bubble-{width}x{height}-{rooms}x{desks}-{activity}-{mode}"
        if case["id"] != expected_id:
            raise ValueError(f"{engine}: malformed bubble case ID {case['id']}, expected {expected_id}")
    return ids


def check_visit_matrix(bubbles, base, observations):
    from studio_bubbles import EXTRA_COUNTS, TALL, WALL40, WIDE, bubble_fixture, cross_room

    actual = [r[:4] for r in observations]
    original = [row for row in actual if row[0].startswith("bubble-")]
    expected = [row for case in bubbles if case["mode"] == "visits" and case["id"] != WALL40
                for stop in (1, 2) for row in visit_rows(case, bubble_fixture(case, base, stop - 1), stop)]
    coverage(original, expected, "original settled visits")
    wide = next(c for c in bubbles if c["id"] == WIDE)
    for tag, count in EXTRA_COUNTS.items():
        case = dict(wide, id=tag)
        wanted = []
        for stop in (1, 2) if tag == WALL40 else (2,):
            state = bubble_fixture(case, base, stop - 1)
            if tag == "cross-room":
                state = cross_room(state)
            wanted.extend(visit_rows(case, state, stop))
        rows = [r for r in actual if r[0] == tag]
        coverage(rows, wanted, f"{tag} settled visits")
        require(len(rows) == count, "coverage", f"{tag} expected={count} measured={len(rows)}")
    coverage([r[0] for r in actual], [r[0] for r in expected] +
             [tag for tag, count in EXTRA_COUNTS.items() for _ in range(count)], "visit phase tags")
    witness = [r for r in observations if r[0] in (WIDE, TALL, *EXTRA_COUNTS)]
    fallback = sum(r[4] for r in witness)
    require((len(witness) - fallback, fallback) == (41, 4), "coverage", f"witness visible={len(witness) - fallback} fallback={fallback}")
    return len(original), {tag: sum(row[0] == tag for row in actual) for tag in EXTRA_COUNTS}, fallback


def run_engine(browser, url: str, suite: str = "plates") -> None:
    engine = browser.browser_type.name
    print(f"engine {engine} version={browser.version}", flush=True)
    address = urlsplit(url)
    key = address.path.strip("/")
    with closing(HTTPConnection(address.hostname, address.port, timeout=10)) as connection:
        connection.request("GET", address.path + "state.json")
        with connection.getresponse() as response:
            if response.status != 200:
                raise RuntimeError(f"fixture seed HTTP {response.status}")
            base = json.load(response)
    if suite == "fit":
        from studio_fit import check_coordinators, check_fit, check_matrix, check_panel_reopen, fit_cases
        from studio_panel import check_panel_header
        from studio_spotlight import check_spotlight
        from studio_calls import check_calls
        cases = list(fit_cases())
        ids = case_ids(engine, cases, 40, "fit")
    elif suite == "bubbles":
        from studio_bubbles import WALL40, WIDE, bubble_cases
        cases = list(bubble_cases())
        ids = bubble_case_ids(engine, cases)
        visits = [case for case in cases if case["mode"] == "visits"]
        if len(visits) != 16 or sum(2 * case["rooms"] for case in visits) != 144:
            raise ValueError(f"{engine}: malformed visit case table")
        wide = next(case for case in visits if case["id"] == WIDE)
        cases.append(dict(wide, id=WALL40, height=502))
    elif suite == "plates":
        cases = list(plate_cases())
        ids = case_ids(engine, cases, 16, "plate")
    else:
        raise ValueError(f"{engine}: unknown suite {suite}")
    faults, measured, observations, warnings = [], [], [], []
    @contextmanager
    def measure(case_id):
        tag = f"{engine} {case_id}"
        try:
            yield
        except LayoutFault as error:
            rule, detail = str(error).split(" ", 1)
            fault = sanitized(f"{rule} {tag} {detail}", key)
            faults.append(fault)
            print(f"measured fault: {fault}", flush=True)
        except Exception as error:
            raise RuntimeError(f"{tag}: {error}") from error

    for case in cases:
        tag = case["id"]
        print(f"case {engine} {tag} viewport={case['width']}x{case['height']}", flush=True)
        with measure(tag):
            if suite == "fit":
                check_fit(browser, url, case, base, scene, require, observations, warnings)
            elif suite == "bubbles":
                bubble_case(browser, url, case, base, observations, measure)
            else:
                state, expected = plate_fixture(case, base)
                with scene(browser, url, case, state) as (page, _, _errors):
                    check_plates(page, {**case, "expected": expected})
        measured.append(tag)
    if suite == "fit":
        check_coordinators(browser, url, base, scene, require, measure, coverage)
        check_panel_reopen(browser, url, base, scene, require, measure, coverage)
        check_panel_header(browser, url, base, scene, require, measure, coverage, STABILIZE)
        check_spotlight(browser, url, base, scene, require, measure, coverage, refresh_fixture)
        check_calls(browser, url, base, scene, require, measure, coverage, refresh_fixture)
    with measure("matrix"):
        coverage(measured, [case["id"] for case in cases], "matrix cases")
        if suite == "fit" and not faults:
            summary = check_matrix(observations, warnings, coverage)
            print(f"{engine} fit_cases={len(ids)} {summary} faults={len(faults)}", flush=True)
        elif suite == "bubbles":
            original, extras, fallback = check_visit_matrix(cases, base, observations)
            print(f"{engine} bubble_cases={len(ids)} visit_cases={len(visits)} checked_settled_visits={original}"
                  f" extras={extras} witness_visible=41 witness_fallback={fallback} faults={len(faults)}", flush=True)
    if suite == "plates":
        with measure("coordinator-slot"):
            check_coordinator_slot(browser, url, base)
            print(f"  coordinator-slot {engine} passed", flush=True)
        print(f"{engine} cases={len(measured)} plate_cases={len(cases)} faults={len(faults)}", flush=True)
    if faults:
        raise LayoutFault(faults[0])


def main() -> int:
    parser = Arguments(description=__doc__)
    parser.add_argument("engine", nargs="?", choices=ENGINES)
    parser.set_defaults(suite="plates")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--plates-only", dest="suite", action="store_const", const="plates", help="Run the plate matrix (default)")
    modes.add_argument("--bubbles-only", dest="suite", action="store_const", const="bubbles",
                       help="Run the activity and visit matrices")
    modes.add_argument("--fit-only", dest="suite", action="store_const", const="fit",
                       help="Run the fit and Home Screen matrix")
    key = secrets.token_urlsafe(16)
    faults = []
    try:
        args = parser.parse_args()
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright, studio_server(key) as url:
            for engine in (args.engine,) if args.engine else ENGINES:
                try:
                    browser = getattr(playwright, engine).launch(timeout=TIMEOUT)
                except Exception as error:
                    raise RuntimeError(f"{engine} launch: {error}") from error
                try:
                    run_engine(browser, url, args.suite)
                except LayoutFault as error:
                    faults.append(str(error))
                finally:
                    browser.close()
    except Exception as error:
        print(f"error: {sanitized(error, key)}", file=sys.stderr, flush=True)
        return 2
    if faults:
        print(f"fail: {sanitized(faults[0], key)}", flush=True)
        return 1
    print("ok: Studio layout", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
