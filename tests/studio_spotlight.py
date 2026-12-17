"""Focus after Close while a call walks, and TV close-ups started while the stage is still zoomed."""

from copy import deepcopy
from math import dist

from studio_bubbles import bubble_fixture
from studio_fit import PANEL_ACCESSOR, panel_response


CASES = ("focus-moving", "focus-settled", "focus-moved-on", "focus-vanished", "tv-standard", "tv-reduced")
CALL = '.call[data-open="0-0"]'
FOCUS = PANEL_ACCESSOR + """
window.movingCall = { closes: [], focusins: [], step: advance,
    state() { const node = stage.querySelector('.call[data-open="0-0"]'), actor = actors.get('0-0'), active = document.activeElement;
        return { path: actor?.path.length ?? null, connected: !!node?.isConnected, visibility: node ? getComputedStyle(node).visibility : null,
                 callFocused: !!node && node === active, chosen: active?.id === 'focus-witness', focus: active?.tagName ?? null }; },
    settle() { let frame = 0; for (; frame < 60 && actors.get('0-0').path.length; frame++) advance(1 / 12); return frame; } };
panel.addEventListener('close', () => movingCall.closes.push(movingCall.state()));
stage.addEventListener('focusin', (e) => { if (e.target.dataset.open === '0-0') movingCall.focusins.push(e.target.className); });
"""
WITNESS = """() => {
    const field = document.createElement('input');
    field.id = 'focus-witness';
    field.setAttribute('aria-label', 'Focus witness');
    field.style.cssText = 'position:fixed;inset:10px auto auto 10px;z-index:10000';
    document.body.append(field);
}"""
TV_URL = "history.replaceState(null, '', '?tv');\n"
# The centre is measured from the layout width, not the transform the product reads, so the check cannot agree with itself.
TV = """
const transformTransition = () => stage.getAnimations().find((animation) => animation.transitionProperty === 'transform');
const originalSpotlight = spotlight;
window.tvGeometry = {
    records: [],
    beginReturn() {
        getComputedStyle(stage).transform;
        transformTransition()?.finish();
        const zoom = getComputedStyle(stage).transform;
        if (!this.endHold || zoom === 'none') throw new Error('the first alert did not start a zoom');
        this.endHold();
        const returning = getComputedStyle(stage).transform;
        const transition = transformTransition();
        if (!transition) throw new Error(`no return transition from ${zoom} to ${returning}`);
        transition.pause();
        transition.currentTime = transition.effect.getTiming().duration * 0.4;
        return new DOMMatrixReadOnly(getComputedStyle(stage).transform).a;
    },
};
spotlight = (id) => {
    const call = stage.querySelector(`.call[data-for="${CSS.escape(id)}"]`);
    const area = stage.getBoundingClientRect(), box = call.getBoundingClientRect();
    const scale = area.width / stage.offsetWidth;
    const center = [(box.left + box.width / 2 - area.left) / scale,
                    (box.top + box.height / 2 - area.top) / (area.height / stage.offsetHeight)];
    const record = { id, scale, center, wasZoomed: stage.classList.contains('close-up') };
    const setTimer = window.setTimeout;
    window.setTimeout = (callback, delay) => { record.hold = delay; tvGeometry.endHold = callback; return 0; };
    try {
        originalSpotlight(id);
        record.origin = stage.style.transformOrigin.trim().split(/\\s+/).slice(0, 2).map(parseFloat);
        tvGeometry.records.push(record);
    } finally {
        window.setTimeout = setTimer;
    }
};
"""


def check_focus(browser, url, base, scene, require, refresh_fixture, mode):
    state = bubble_fixture(dict(rooms=1, desks=2, activity="short", mode="ordinary"), base)
    first = state["rooms"][0]["agents"][0]
    first.update(state="Needs you", since=base["now"] - 100, activity="Use the blue cover?")
    changed = deepcopy(state)
    changed["rooms"][0]["agents"][1].update(state="Needs you", since=base["now"] - 200, activity="Keep the earlier drawing?")
    detail = dict(first, title="Review the field guide", message="The draft is ready.")
    case = dict(width=390, height=844, percent=100, accessor=FOCUS)
    with scene(browser, url, case, state) as (page, current, errors):
        step = lambda: page.evaluate("movingCall.step(0)")
        look = lambda: page.evaluate("movingCall.state()")

        def hidden(record):
            require(record["path"] == 1 and record["visibility"] == "hidden" and record["connected"],
                    "focus-fixture", f"call not hidden mid-walk: {record}")

        panel_response(page, url, detail, page.locator(CALL).click, require)
        page.evaluate("panelFixture.shows[0]")
        panel_response(page, url, detail, lambda: refresh_fixture(page, current, errors, changed), require)
        page.evaluate("panelFixture.shows[1]")
        step()
        hidden(look())
        if mode == "focus-settled":
            require(page.evaluate("movingCall.settle()") > 0, "focus-fixture", "the call did not walk")
        page.locator(".panel[open] .close").click()
        page.wait_for_function("movingCall.closes.length === 1", polling=25)
        closed = page.evaluate("movingCall.closes[0]")
        start = page.evaluate("movingCall.focusins.length")
        if mode == "focus-moved-on":   # an input, because WebKit and Firefox on macOS do not focus a clicked button
            page.evaluate(WITNESS)
            page.locator("#focus-witness").click()
            record = look()
            require(record["chosen"] and record["visibility"] == "hidden", "focus-fixture", f"witness: {record}")
        if mode == "focus-vanished":
            gone = deepcopy(changed)
            gone["rooms"][0]["agents"][0].update(state="Working", activity="Preparing the draft")
            refresh_fixture(page, current, errors, gone)
            require(page.locator(CALL).count() == 0, "focus-fixture", "the call did not leave")
            refresh_fixture(page, current, errors, changed)   # no frame between: the rebuild alone must drop the pending focus
            step()
            hidden(look())
        page.evaluate("movingCall.settle()")
        final = look()
        require(final["path"] == 0 and final["visibility"] == "visible", "focus-fixture", f"not settled: {final}")
        later = page.evaluate("start => movingCall.focusins.slice(start)", start)
        ok = {"focus-moving": not closed["callFocused"] and final["callFocused"],
              "focus-settled": closed["callFocused"],
              "focus-moved-on": final["chosen"] and not later,
              "focus-vanished": not final["callFocused"] and not later and final["focus"] in ("BODY", "DIALOG")}[mode]
        require(ok, "focus-return", f"at close {closed}, settled {final}, later focus {later}")


def check_tv(browser, url, base, scene, require, refresh_fixture, mode):
    state = bubble_fixture(dict(rooms=1, desks=2, activity="short", mode="ordinary"), base)
    for row in state["rooms"][0]["agents"]:
        row.update(state="Working", done=False)
    first, second = deepcopy(state), deepcopy(state)
    first["rooms"][0]["agents"][0].update(state="Needs you", activity="Use the blue cover?")
    for row in second["rooms"][0]["agents"]:
        row.update(state="Needs you", activity="Keep the earlier drawing?")
    case = dict(width=1180, height=820, percent=100, accessor=TV, input=TV_URL)
    reduced = mode == "tv-reduced"
    with scene(browser, url, case, state) as (page, current, errors):
        if reduced:
            page.emulate_media(reduced_motion="reduce")
        page.locator(".studio").evaluate("stage => getComputedStyle(stage).transform")
        refresh_fixture(page, current, errors, first)
        require(len(page.evaluate("tvGeometry.records")) == 1, "tv-first-alert", "no close-up for the first alert")
        if not reduced:   # the stubbed hold keeps the reduced-motion close-up
            returning = page.evaluate("tvGeometry.beginReturn()")
            require(returning > 1.02, "tv-return", f"return scale {returning}")
        refresh_fixture(page, current, errors, second)
        records = page.evaluate("tvGeometry.records")
    require([record["id"] for record in records] == ["0-0", "0-1"], "tv-alert-order", repr(records))
    idle, again = records
    require(all(record["hold"] == 8000 for record in records), "tv-hold", repr(records))
    require(abs(idle["scale"] - 1) < .001 and dist(idle["origin"], idle["center"]) < 4, "tv-idle-origin", repr(idle))
    if reduced:
        require(again["wasZoomed"] and abs(again["scale"] - 1.8) < .001, "tv-held", repr(again))
    else:
        require(not again["wasZoomed"] and again["scale"] > 1.02, "tv-in-flight", repr(again))
    offset = dist(again["origin"], again["center"])
    require(offset < 4, "tv-origin", f"{offset:.3f} CSS px at stage scale {again['scale']:.5f}")


def check_spotlight(browser, url, base, scene, require, measure, coverage, refresh_fixture):
    measured = []
    for mode in CASES:
        check = check_tv if mode.startswith("tv-") else check_focus
        with measure(mode):
            check(browser, url, base, scene, require, refresh_fixture, mode)
        measured.append(mode)
    coverage(measured, CASES, "spotlight cases")
