"""Measure the shipped Studio with invented data and optional Playwright browsers."""
import argparse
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
STABLE = """async () => {
    let timer;
    function frame() {
        return new Promise(resolve => window.layoutFrame(resolve));
    }
    function geometry() {
        return JSON.stringify([...document.querySelectorAll('.rooms *, .queue *')].map(e => {
            const r = e.getBoundingClientRect();
            return [r.x, r.y, r.width, r.height];
        }));
    }
    try {
        await Promise.race([
            (async () => {
                await document.fonts.ready;
                let before;
                for (;;) {
                    await frame();
                    const after = geometry();
                    if (after === before) return;
                    before = after;
                }
            })(),
            new Promise((_, reject) => {
                timer = setTimeout(() => reject(new Error('Studio geometry did not stabilize')), 10000);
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
                    route.fulfill(json=state)
                elif asset == url + "studio.js":
                    response = route.fetch(timeout=TIMEOUT, max_redirects=0)
                    if not response.ok:
                        raise RuntimeError(f"Studio script HTTP {response.status}")
                    root_size = f"document.documentElement.style.fontSize = '{case['percent']}%';\n"
                    clock = f"Date.now = () => {CLOCK * 1000};\n"
                    route.fulfill(response=response, body=root_size + clock + PREAMBLE + response.text() + ACCESSOR)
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
            yield page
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


def run_engine(browser, url: str) -> None:
    engine = browser.browser_type.name
    print(f"engine {engine} version={browser.version}", flush=True)
    address = urlsplit(url)
    with closing(HTTPConnection(address.hostname, address.port, timeout=10)) as connection:
        connection.request("GET", address.path + "state.json")
        with connection.getresponse() as response:
            if response.status != 200:
                raise RuntimeError(f"fixture seed HTTP {response.status}")
            base = json.load(response)
    cases = list(plate_cases())
    ids = {case["id"] for case in cases}
    if len(cases) != 16 or len(ids) != len(cases):
        raise ValueError(f"{engine}: malformed plate case table count={len(cases)}, unique={len(ids)}")
    if any(not re.fullmatch(r"[a-z0-9-]+", case["id"]) for case in cases):
        raise ValueError(f"{engine}: malformed case ID")

    faults, measured = [], []
    for case in cases:
        tag = f"{engine} {case['id']}"
        print(f"case {tag} viewport={case['width']}x{case['height']}", flush=True)
        try:
            state, expected = plate_fixture(case, base)
            with scene(browser, url, case, state) as page:
                check_plates(page, {**case, "expected": expected})
        except LayoutFault as error:
            rule, detail = str(error).split(" ", 1)
            fault = f"{rule} {tag} {detail}"
            faults.append(fault)
            print(f"measured fault: {fault}", flush=True)
        except Exception as error:
            raise RuntimeError(f"{tag}: {error}") from error
        measured.append(case["id"])

    if len(measured) != len(ids) or set(measured) != ids:
        faults.append(f"coverage {engine} matrix expected={sorted(ids)} measured={measured}")
    print(f"{engine} cases={len(measured)} plate_cases={len(cases)} faults={len(faults)}", flush=True)
    if faults:
        raise LayoutFault(faults[0])


def main() -> int:
    parser = Arguments(description=__doc__)
    parser.add_argument("engine", nargs="?", choices=ENGINES)
    parser.add_argument("--plates-only", action="store_true", help="Run the plate matrix (default)")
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
                    run_engine(browser, url)
                except LayoutFault as error:
                    faults.append(str(error))
                finally:
                    browser.close()
    except Exception as error:
        message = re.sub(r"https?://[^\s'\"<>]+", "[URL]", str(error)).replace(key, "[key]")
        print(f"error: {message}", file=sys.stderr, flush=True)
        return 2
    if faults:
        print(f"fail: {faults[0]}", flush=True)
        return 1
    print("ok: Studio layout", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
