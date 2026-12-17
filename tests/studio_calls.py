"""Lobby calls on a phone: readable, and in the same place before and during a coordinator's visit."""

from copy import deepcopy
import json

from studio_bubbles import BUBBLE_ACCESSOR, SETTLE, bubble_fixture


CASES = ("calls-steady", "calls-visit", "calls-standing")
THREADS = {"0-0": "Fix 1", "1-0": "Fix 2"}          # short: CI's Linux fonts are wider than macOS's
LEADS = {"0-3": "moonbase-app", "1-3": "pocket-synth"}
ASKS = [["0-3", "ask", "0-0"], ["1-3", "ask", "1-0"]]
CONTROLS = {"calls-visit": "visit", "calls-standing": "standing"}
MOVES = {"calls-visit": {"walking", "standing"}, "calls-standing": {"standing"}}   # samples each control must move
ACCESSOR = BUBBLE_ACCESSOR + "Object.assign(window.studioLayout, {render});\n"
# A control: narrows a visited call, either for the whole visit or only once the coordinator stands beside it.
NARROW = """
const narrowWhen = MODE, shippedLabels = labels;
labels = () => {
    shippedLabels();
    for (const [lead, visit] of visits) {
        const actor = actors.get(lead), call = document.querySelector(`.queue .call[data-for="${CSS.escape(visit.id)}"]`);
        if (call && visit.kind === 'ask' && (narrowWhen === 'visit' || (actor?.zone === 'lobby' && !actor.path.length)))
            call.style.width = `${parseFloat(call.style.width) - BESIDE * plan.scale}px`;
    }
};
"""
CALLS = r"""leads => {
    const {plan, actors, visits} = window.studioLayout;
    const box = r => [r.left, r.top, r.width, r.height];
    return {viewport: [innerWidth, innerHeight], phone: plan.phone, calls: plan.calls,
        visits: [...visits].map(([lead, visit]) => [lead, visit.kind, visit.id]),
        leads: leads.map(id => { const actor = actors.get(id); return [id, actor.zone, actor.path.length]; }),
        nodes: [...document.querySelectorAll('.queue .call')].map(call => {
            const name = call.querySelector('b'), clip = call.querySelector('.clip'), text = clip.firstChild;
            const match = /\S+/.exec(text?.data ?? ''), range = document.createRange();
            if (match) { range.setStart(text, match.index); range.setEnd(text, match.index + match[0].length); }
            return {id: call.dataset.for, box: box(call.getBoundingClientRect()), visibility: getComputedStyle(call).visibility,
                name: name.textContent, nameFits: name.scrollWidth <= name.clientWidth, nameBox: box(name.getBoundingClientRect()),
                word: match?.[0] ?? null, wordRects: match ? [...range.getClientRects()].map(box) : [],
                clipBox: box(clip.getBoundingClientRect())};
        })};
}"""


def call_fixture(base):
    asking = bubble_fixture(dict(rooms=2, desks=4, activity="short", mode="visits"), base)
    rows = {row["id"]: row for room in asking["rooms"] for row in room["agents"]}
    for aid, name in THREADS.items():
        rows[aid]["name"] = name
    if len(asking["rooms"]) != 2 or any(aid not in rows[lead].get("team", ()) for lead, aid in zip(LEADS, THREADS)):
        raise ValueError("malformed call fixture")
    waiting = deepcopy(asking)
    for room in waiting["rooms"]:
        for row in room["agents"]:
            if row["id"] in THREADS:
                row["state"] = "Waiting"
    return waiting, asking


def call_samples(browser, url, base, scene, refresh_fixture, mode=None):
    waiting, asking = call_fixture(base)
    narrow = NARROW.replace("MODE", json.dumps(mode)) if mode else ""
    case = dict(width=320, height=568, percent=100, accessor=ACCESSOR + narrow)
    samples = {}
    with scene(browser, url, case, waiting) as (page, current, errors):
        look = lambda: page.evaluate(CALLS, list(LEADS))
        refresh_fixture(page, current, errors, asking)
        page.evaluate("() => window.studioLayout.advance(0)")
        samples["walking"] = look()
        page.evaluate(SETTLE)
        refresh_fixture(page, current, errors, asking)   # same state: redraws the calls with the coordinators standing
        samples["standing"] = look()
        page.evaluate("() => { const s = window.studioLayout; s.visits.clear(); s.render(); }")
        samples["without"] = look()
    return samples


def moved(samples):
    reference = {node["id"]: node["box"] for node in samples["without"]["nodes"]}
    return {(sample, node["id"]) for sample, seen in samples.items() for node in seen["nodes"]
            if any(abs(a - b) > 0.25 for a, b in zip(node["box"], reference[node["id"]]))}


def check_sample(name, sample, require, coverage):
    ids = [node["id"] for node in sample["nodes"]]
    coverage(ids, list(THREADS), f"{name} calls")
    require(ids == list(THREADS), "identity", f"{name} call order {ids}")
    require(sample["viewport"] == [320, 568] and sample["phone"] is True and sample["calls"] == 2, "call-fixture",
            f"{name} viewport={sample['viewport']} phone={sample['phone']} calls={sample['calls']}")
    visits, leads = sample["visits"], sample["leads"]
    if name == "walking":
        ok = visits == ASKS and all(zone == LEADS[lead] and path > 0 for lead, zone, path in leads)
    elif name == "standing":
        ok = visits == ASKS and all(zone == "lobby" and path == 0 for _, zone, path in leads)
    else:
        ok = visits == []
    require(ok, "call-fixture", f"{name} visits={visits} leads={leads}")


def check_readable(name, sample, require):
    for node in sample["nodes"]:
        left, top, width, height = node["box"]
        name_left, name_top, name_width, name_height = node["nameBox"]
        clip_left, clip_top, clip_width, clip_height = node["clipBox"]
        ok = (node["visibility"] == "visible" and node["name"] == THREADS[node["id"]] and node["nameFits"]
              and name_left >= left - 0.5 and name_left + name_width <= left + width + 0.5
              and name_top >= top - 0.5 and name_top + name_height <= top + height + 0.5
              and node["word"] == "Keep" and len(node["wordRects"]) == 1)
        if ok:
            word_left, word_top, word_width, word_height = node["wordRects"][0]
            ok = (word_left >= max(clip_left, left) - 0.5
                  and word_left + word_width <= min(clip_left + clip_width, left + width) + 0.5
                  and clip_top <= word_top + word_height / 2 <= clip_top + clip_height)
        require(ok, "call-read", f"{name} {node}")


def check_calls(browser, url, base, scene, require, measure, coverage, refresh_fixture):
    measured = []
    for case in CASES:
        with measure(case):
            samples = call_samples(browser, url, base, scene, refresh_fixture, CONTROLS.get(case))
            for name, sample in samples.items():
                check_sample(name, sample, require, coverage)
            changed = moved(samples)
            boxes = {name: [node["box"] for node in sample["nodes"]] for name, sample in samples.items()}
            print(f"  {case} boxes={boxes['without']} moved={sorted(changed)}", flush=True)
            if case == "calls-steady":   # the box first, so a narrowed call reports call-box
                require(not changed, "call-box", f"moved={sorted(changed)} boxes={boxes}")
                for name in ("standing", "without"):   # a walking thread's call is hidden
                    check_readable(name, samples[name], require)
            else:
                expected = {(sample, aid) for sample in MOVES[case] for aid in THREADS}
                require(changed == expected, "call-control", f"moved={sorted(changed)} expected={sorted(expected)}")
        measured.append(case)
    coverage(measured, CASES, "call cases")
