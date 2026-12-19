"""Open the shipped Studio page with invented data, and the assertions every browser check shares."""

from contextlib import contextmanager
import json
import re
from urllib.parse import urlsplit


TIMEOUT = 10_000
CLOCK = 9000


class LayoutFault(Exception):
    """A named assertion against a measured case."""


def fixture_rows(state):
    rows = [row for room in state["rooms"] for row in room["agents"]]
    ids = [row["id"] for row in rows]
    if (not rows or len(ids) != len(set(ids)) or
            any(not re.fullmatch(r"[0-9]+-[0-9]+", aid) for aid in ids) or
            len({room["project"] for room in state["rooms"]}) != len(state["rooms"]) or
            state["home"] or not isinstance(state["now"], (int, float)) or not state["now"]):
        raise ValueError("malformed fixture: expected unique room and desk IDs, a clock and empty home")
    return rows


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
                                  reduced_motion=case.get("motion", "no-preference"), timezone_id=case.get("timezone"), locale=case.get("locale"),
                                  service_workers="block")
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


def refresh_fixture(page, current, errors, state):
    fixture_rows(state)
    current[0] = state
    page.evaluate(REFRESH)
    ready(page, state, errors)
