"""Lobby calls on a phone: readable, and in the same place before and during a coordinator's visit."""

from copy import deepcopy
import json

from studio_bubbles import BUBBLE_ACCESSOR, SETTLE, bubble_fixture
from studio_fit import inside
from studio_scene import refresh_fixture, require, scene


# thread -> its name, the lead it asks and the lead's room; short names, because CI's Linux fonts are wider than macOS's
THREADS = {"0-0": ("Fix 1", "0-3", "moonbase-app"), "1-0": ("Fix 2", "1-3", "pocket-synth")}
# case -> the control that narrows a visited call (None: as shipped), the samples whose calls must move,
# and the samples whose calls must read whole (a walking thread's call is hidden)
CASES = {"calls-steady": (None, set(), ("standing", "without")),
         "calls-visit": ("visit", {"walking", "standing"}, ()),
         "calls-standing": ("standing", {"standing"}, ())}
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
        leads: leads.map(id => { const actor = actors.get(id); return [id, actor.zone, actor.path.length > 0]; }),
        nodes: [...document.querySelectorAll('.queue .call')].map(call => {
            const name = call.querySelector('b'), clip = call.querySelector('.clip'), text = clip.firstChild;
            const match = /\S+/.exec(text?.data ?? ''), range = document.createRange();
            if (match) { range.setStart(text, match.index); range.setEnd(text, match.index + match[0].length); }
            return {id: call.dataset.for, box: box(call.getBoundingClientRect()),
                visibility: [call, name, clip].map(node => getComputedStyle(node).visibility),
                // 1px: browsers round the two widths apart, as in studio_fit's wholeName
                name: name.textContent, nameFits: name.scrollWidth <= name.clientWidth + 1, nameBox: box(name.getBoundingClientRect()),
                word: match?.[0] ?? null, wordRects: match ? [...range.getClientRects()].map(box) : [],
                clipBox: box(clip.getBoundingClientRect())};
        })};
}"""


def call_fixture(base):
    asking = bubble_fixture(dict(rooms=2, desks=4, activity="short", mode="visits"), base)
    rows = {row["id"]: row for room in asking["rooms"] for row in room["agents"]}
    for aid, (name, _, _) in THREADS.items():
        rows[aid]["name"] = name
    waiting = deepcopy(asking)
    for room in waiting["rooms"]:
        for row in room["agents"]:
            if row["id"] in THREADS:
                row["state"] = "Waiting"
    return waiting, asking


def call_samples(browser, url, base, mode=None):
    waiting, asking = call_fixture(base)
    narrow = NARROW.replace("MODE", json.dumps(mode)) if mode else ""
    case = dict(width=320, height=568, percent=100, accessor=ACCESSOR + narrow)
    samples = {}
    with scene(browser, url, case, waiting) as (page, current, errors):
        look = lambda: page.evaluate(CALLS, [lead for _, lead, _ in THREADS.values()])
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


def check_sample(name, sample):
    ids = [node["id"] for node in sample["nodes"]]
    require(ids == list(THREADS), "identity", f"{name} call order {ids}")
    require(sample["viewport"] == [320, 568] and sample["phone"] is True and sample["calls"] == 2, "call-fixture",
            f"{name} viewport={sample['viewport']} phone={sample['phone']} calls={sample['calls']}")
    asks = [[lead, "ask", aid] for aid, (_, lead, _) in THREADS.items()]
    places = {"walking": [[lead, room, True] for _, lead, room in THREADS.values()],   # [lead, zone, walking]
              "standing": [[lead, "lobby", False] for _, lead, _ in THREADS.values()]}
    # without visits the leads walk home, so only the visits are checked
    ok = (sample["visits"], sample["leads"]) == (asks, places[name]) if name in places else sample["visits"] == []
    require(ok, "call-fixture",
            f"{name} visits={sample['visits']} leads={sample['leads']}")


def check_readable(name, sample):
    for node in sample["nodes"]:
        ok = (node["visibility"] == ["visible"] * 3 and node["name"] == THREADS[node["id"]][0] and node["nameFits"]
              and inside(node["nameBox"], node["box"], .5) and node["word"] == "Keep" and len(node["wordRects"]) == 1)
        if ok:   # the word's centre line: whole across, its middle inside both the call and the clip
            left, top, width, height = node["wordRects"][0]
            middle = [left, top + height / 2, width, 0]
            ok = inside(middle, node["box"], .5) and inside(middle, node["clipBox"], .5)
        require(ok, "call-read", f"{name} {node}")


def check_phone_calls(browser, url, base, measure):
    for case, (control, moving, readable) in CASES.items():
        with measure(case):
            samples = call_samples(browser, url, base, control)
            for name, sample in samples.items():
                check_sample(name, sample)
            changed = moved(samples)
            boxes = {name: [node["box"] for node in sample["nodes"]] for name, sample in samples.items()}
            print(f"  {case} boxes={boxes['without']} moved={sorted(changed)}", flush=True)
            expected = {(sample, aid) for sample in moving for aid in THREADS}
            # the box before readability, so a narrowed call reports call-box
            require(changed == expected, "call-box", f"moved={sorted(changed)} expected={sorted(expected)} boxes={boxes}")
            for name in readable:
                check_readable(name, samples[name])
