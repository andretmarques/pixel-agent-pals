"""Measure tablet fit and the Home Screen band on the shipped Studio page."""
from copy import deepcopy
from itertools import combinations, product
from math import isfinite

from studio_bubbles import ACTS, Q, bubble_fixture

FOUR_BY_FIVE = (5,) * 4
FIVE_BY_FOUR = (4,) * 5
SEVEN_ROOMS = (3, 3, 3, 3, 3, 3, 2)
BAND_SIZES = ((834, 1178), (1194, 802), (1180, 788), (1180, 820))
BAND_SHAPES = (FOUR_BY_FIVE, FIVE_BY_FOUR, (7, 7, 6), (10, 10), SEVEN_ROOMS)
BOUNDARIES = ((1194, 713), (1194, 690), (1194, 688))
DUSK = (1194, 802), (6, 6)
CALL_CASES = (((1194, 802), FOUR_BY_FIVE), ((1180, 820), (7, 7, 6)))
Q190 = ("Should the export keep the old column order so existing spreadsheets still open, or switch to "
        "the new alphabetical order that the docs describe, and do you want the migration to run before or "
        "after the release?")
BOARD_SIZES = ((1210, 702), (834, 1078), (1194, 802), (834, 1178))
BOARD_SHAPES = (*BAND_SHAPES, (4, 4, 3, 3, 3, 3))
DROPPED_BAND_CASE = "band-1194x713-5x4"
DROPPED_BAND_BUBBLE = "0-0"
SCALE_TWO_CASE = "band-1194x802-4x5"
ROWS = {
    SCALE_TWO_CASE: ([10, 10], 46, 52),
    "band-1194x802-5x4": ([8, 8, 4], 46, 52),
    "band-1194x802-3-3-3-3-3-3-2": ([6, 6, 8], 46, 52),
    "band-834x1178-5x4": ([4, 4, 4, 4, 4], 40, 46),
    "board-1210x702-7-7-6": ([7, 7, 6], 40, 46),
}
ACCESSOR = """
Object.defineProperty(window.studioLayout, 'plan', {get: () => plan});
Object.assign(window.studioLayout, {hour, isEvening, isNight, render});
"""
MEASURE = """({evening, calls, bubbleId}) => {
    const studio = window.studioLayout;
    if (evening) studio.render();
    const {plan} = studio;
    const stage = document.querySelector('.studio'), canvas = stage.querySelector(':scope > canvas');
    const origin = stage.getBoundingClientRect();
    const box = ({left, top, width, height}) => {
        return [left - origin.left, top - origin.top, width, height];
    };
    const rect = node => box(node.getBoundingClientRect());
    const all = (node, selector) => [...node.querySelectorAll(selector)];
    if (bubbleId && typeof Element.prototype.checkVisibility !== "function") {
        throw new Error("fit requires Element.checkVisibility");
    }
    const visible = node => node.checkVisibility({opacityProperty: true, visibilityProperty: true});
    let activity = null;
    const rooms = all(stage, '.rooms > section').map(room => ({
        signs: all(room, '.sign').map(sign => [sign.textContent, rect(sign),
            sign.scrollWidth - sign.clientWidth]),
        plates: all(room, '.plate').map(plate => [plate.dataset.open, rect(plate)]),
        bubbles: all(room, '.bubble').map(bubble => {
            if (bubbleId && bubble.dataset.for === bubbleId && bubble.matches('.bubble:not(.ask)')) {
                const clip = bubble.querySelector('.clip');
                activity = {visible: visible(bubble), clip: clip && {
                    visible: visible(clip), text: clip.textContent, rect: rect(clip)
                }};
            }
            return [bubble.dataset.for, rect(bubble)];
        })
    }));
    return {viewport: [innerWidth, innerHeight], standalone: navigator.standalone, hour: studio.hour(),
        dusk: studio.isEvening(), night: studio.isNight(),
        canvas: [canvas.width, canvas.height], canvasRect: rect(canvas), rooms, activity,
        stage: rect(stage),
        counts: ['.sign', '.plate', '.bubble', '.tag'].map(selector => all(stage, selector).length),
        scale: plan.scale, band: plan.band, lobby: plan.lobby,
        zones: plan.zones.map(({project, x, y, w, h, cols}) => ({project, x, y, w, h, cols})),
        wall: plan.wall, front: plan.front, corner: rect(stage.querySelector('.corner')),
        scrolls: stage.classList.contains('scrolls'),
        overflow: document.documentElement.scrollHeight - innerHeight,
        calls: all(stage, '.call').map(call => calls ? question(call) : {id: call.dataset.open}),
        ink: evening ? [...canvas.getContext('2d').getImageData(32, 0, 1, 1).data] : null};

    function question(call) {
        const name = call.querySelector('b'), clip = call.querySelector('.clip');
        const result = {id: call.dataset.open, rect: rect(call), tiny: call.classList.contains('tiny'),
            name: name?.textContent, text: clip?.textContent};
        if (!name || !clip) return result;
        const style = getComputedStyle(clip), callStyle = getComputedStyle(call);
        const outer = call.getBoundingClientRect(), textBox = clip.getBoundingClientRect();
        const left = outer.left + parseFloat(callStyle.paddingLeft);
        const right = outer.right - parseFloat(callStyle.paddingRight);
        const top = outer.top + parseFloat(callStyle.paddingTop);
        const bottom = outer.bottom - parseFloat(callStyle.paddingBottom);
        const content = {left, top, width: right - left, height: bottom - top};
        const bounds = {
            left: Math.max(0, textBox.left, left),
            right: Math.min(innerWidth, textBox.right, right),
            top: Math.max(0, textBox.top, top),
            bottom: Math.min(innerHeight, textBox.bottom, bottom)
        };
        const range = document.createRange();
        range.selectNodeContents(clip);
        const fragments = [...range.getClientRects()].filter(r => r.width > 0 && r.height > 0);
        const visible = fragments.filter(r => r.right > bounds.left && r.left < bounds.right
            && r.top >= bounds.top - 1 && r.bottom <= bounds.bottom + 1);
        const lines = [];
        for (const fragment of visible) {
            if (!lines.some(top => Math.abs(fragment.top - top) <= 1)) lines.push(fragment.top);
        }
        // Measure the unclamped text at the same width, outside the call's flex flow.
        const natural = clip.cloneNode(true);
        natural.style.cssText = `position:absolute;visibility:hidden;display:block;
            width:${textBox.width}px;height:auto;overflow:visible`;
        call.append(natural);
        const naturalHeight = natural.getBoundingClientRect().height;
        natural.remove();
        return {...result, lines: lines.length, lineHeight: parseFloat(style.lineHeight),
            clientHeight: clip.clientHeight, naturalHeight, clamp: Number(style.webkitLineClamp),
            whole: fragments.length > 0 && fragments.every(r => visible.includes(r)
                && r.left >= bounds.left - 1 && r.right <= bounds.right + 1)
                && clip.scrollWidth <= clip.clientWidth + 1 && clip.scrollHeight <= clip.clientHeight + 1,
            visible: style.visibility === 'visible' && Number(style.opacity) > 0 && clip.getClientRects().length > 0,
            nameRect: rect(name), clipRect: rect(clip), content: box(content),
            wholeName: name.clientWidth > 0 && name.clientHeight > 0 && name.scrollWidth <= name.clientWidth + 1
                && name.scrollHeight <= name.clientHeight + 1};
    }
}"""


def case_id(group, size, shape):
    rooms = f"{len(shape)}x{shape[0]}" if len(set(shape)) == 1 else "-".join(map(str, shape))
    width, height = size
    return f"{group}-{width}x{height}-{rooms}"


def fit_cases():
    bands = [(size, FIVE_BY_FOUR) for size in BOUNDARIES] + list(product(BAND_SIZES, BAND_SHAPES))
    boards = [(size, shape) for size, shape in product(BOARD_SIZES, BOARD_SHAPES)
              if (size, shape) not in bands]
    for group, configurations in (("band", bands), ("evening", (DUSK,)),
                                  ("board", boards), ("calls", CALL_CASES)):
        for size, shape in configurations:
            width, height = size
            yield dict(id=case_id(group, size, shape), width=width, height=height,
                       shape=shape, group=group, percent=100)


def fit_fixture(case: dict, base: dict) -> dict:
    shape = case["shape"]
    seed = bubble_fixture(dict(rooms=2, desks=6, activity="short", mode="ordinary"), base)
    if case["group"] == "evening":
        return seed
    template = seed["rooms"][0]["agents"][0]
    rooms = [dict(project=f"room-{i + 1}", agents=[
        dict(template, id=f"{i}-{j}", name=f"Desk {i + 1}.{j + 1}") for j in range(count)
    ]) for i, count in enumerate(shape)]
    if case["id"] == DROPPED_BAND_CASE:
        for room in rooms:
            for desk in room["agents"]:
                if desk["id"] != DROPPED_BAND_BUBBLE:
                    desk["activity"] = ""
    if case["group"] == "calls":
        questions = (Q, Q190, Q190) if shape == FOUR_BY_FIVE else (Q190,)
        for i, question in enumerate(questions):
            rooms[i]["agents"][0].update(state="Needs you", since=1000 + i, activity=question)
    return dict(seed, rooms=rooms)


def positive_box(box):
    return len(box) == 4 and all(isfinite(value) for value in box) and min(box[2:]) > 0


def geometry(actual, state, require):
    expected = [(room["project"], sorted(a["id"] for a in room["agents"])) for room in state["rooms"]]
    rooms = actual["rooms"]
    measured = [(room["signs"][0][0] if len(room["signs"]) == 1 else None,
                 sorted(aid for aid, _ in room["plates"])) for room in rooms]
    counts = [len(expected), sum(len(ids) for _, ids in expected),
              sum(len(room["bubbles"]) for room in rooms), 0]
    require(sorted(measured, key=str) == sorted(expected, key=str) and actual["counts"] == counts,
            "fit-identity", f"expected={expected} counts={counts}, "
            f"actual={measured} counts={actual['counts']}")
    projects = [room["signs"][0][0] for room in rooms]
    require(projects == [zone["project"] for zone in actual["zones"]],
            "fit-identity", f"signs={projects} zones={actual['zones']}")
    for room in rooms:
        bubbles = [row[0] for row in room["bubbles"]]
        plates = {row[0] for row in room["plates"]}
        require(len(bubbles) == len(set(bubbles)) and set(bubbles) <= plates, "fit-identity",
                f"expected unique bubble IDs from {sorted(plates)}, actual={bubbles}")
    boxes = [row[1] for room in rooms for kind in ("signs", "plates", "bubbles") for row in room[kind]]
    scale = actual["scale"]
    canvas = actual["canvasRect"]
    require(all(map(positive_box, [*boxes, actual["corner"], canvas, actual["stage"]]))
            and all(value > 0 and isfinite(value) for value in [scale, *actual["canvas"]])
            and all(abs(css - art * scale) <= .2 for css, art in zip(canvas[2:], actual["canvas"])),
            "band-geometry", f"expected positive finite sizes and a scaled canvas, actual={actual}")
    for zone in actual["zones"]:
        region = scaled(zone, scale)
        require(positive_box(region) and inside(region, canvas), "band-geometry",
                f"expected zone within canvas={canvas}, actual zone={zone} rect={region}")


def scroll(actual):
    return {field: actual[field] for field in ("standalone", "band", "scrolls", "overflow")}


def inside(box, bounds, tolerance=.2):
    x, y, w, h = box
    left, top, width, height = bounds
    return (x >= left - tolerance and y >= top - tolerance
            and x + w <= left + width + tolerance and y + h <= top + height + tolerance)


def scaled(zone, scale):
    return [zone[field] * scale for field in ("x", "y", "w", "h")]


def lobby_bounds(actual, require):
    lobby = actual["lobby"]
    bounds = scaled(lobby, actual["scale"])
    require(lobby["h"] >= 52 and positive_box(bounds) and inside(bounds, actual["canvasRect"])
            and inside(actual["corner"], bounds) and inside(actual["corner"], actual["stage"]),
            "band-geometry", f"expected lobby >=52 art px with corner inside, actual={lobby} "
            f"corner={actual['corner']} canvas={actual['canvasRect']} stage={actual['stage']}")
    return bounds


def check_activity(side, label, require):
    rows = [row for room in side["rooms"] for row in room["bubbles"]]
    activity = side.get("activity")
    clip = activity and activity.get("clip")
    detail = (f"expected visible bubble {DROPPED_BAND_BUBBLE} in {label}, rows={rows} "
              f"activity={activity} stage={side['stage']}")
    require(len(rows) == 1 and rows[0][0] == DROPPED_BAND_BUBBLE, "band-geometry", detail)
    box = rows[0][1]
    require(clip and activity.get("visible") is True and clip.get("visible") is True
            and clip.get("text") == ACTS["short"]
            and positive_box(box) and inside(box, side["stage"])
            and positive_box(clip.get("rect") or []) and inside(clip["rect"], box),
            "band-geometry", detail)
    return rows[0], activity


def check_band(tab: dict, standalone: dict, require, case_id: str) -> None:
    size = tuple(tab["viewport"])
    details = f"actual tab={scroll(tab)} standalone={scroll(standalone)}"
    fitted = not tab["scrolls"] and tab["overflow"] <= 1
    if size == (1194, 688):
        require(all(side["scrolls"] and side["overflow"] > 0 and side["scale"] == 2
                    for side in (tab, standalone))
                and abs(standalone["overflow"] - tab["overflow"] - 24) <= 1,
                "band-count-scroll", f"expected both sides scrolling with 24 extra CSS px, {details}")
    else:
        require(fitted and not standalone["scrolls"] and standalone["overflow"] <= 1,
                "band-count-scroll", f"expected fitted tab and standalone, {details}")

    require(tab["band"] == 0, "band-geometry", f"expected zero tab band, {details}")
    band = standalone["band"]
    if size in BOUNDARIES:
        expected = 12 if size == (1194, 688) else 0
        require(band == expected and standalone["scale"] == tab["scale"] == 2,
                "band-geometry", f"expected scale 2 and standalone band={expected}, {details}")
    if size == (834, 1178) and len(tab["rooms"]) == 5:
        sign_top = min(room["signs"][0][1][1] for room in standalone["rooms"])
        require(band > 0 and abs(sign_top - 28) <= .2, "band-geometry",
                f"expected retained band and sign top=28 CSS px, {details} sign_top={sign_top}")

    if band:
        require(band * standalone["scale"] == 24, "band-geometry",
                f"expected standalone band=24 CSS px, {details} scale={standalone['scale']}")
    else:
        if case_id == DROPPED_BAND_CASE:
            tab_row = check_activity(tab, "tab", require)
            standalone_row = check_activity(standalone, "standalone", require)
        for kind in ("signs", "plates", "bubbles"):
            before, after = ({row[0]: row[1] for room in side["rooms"] for row in room[kind]}
                             for side in (tab, standalone))
            require(before.keys() == after.keys(), "band-geometry",
                    f"dropped band changed {kind} IDs, expected={sorted(before)} actual={sorted(after)}")
            for key, rect in before.items():
                require(all(abs(a - b) <= .2 for a, b in zip(rect, after[key])), "band-geometry",
                        f"dropped band moved {kind} {key}, expected={rect} actual={after[key]}")

        if case_id == DROPPED_BAND_CASE:
            print(f"  {case_id} tab={tab_row} standalone={standalone_row}", flush=True)

    for actual in (tab, standalone):
        lobby_bounds(actual, require)
        lobby, scale, zones = actual["lobby"], actual["scale"], actual["zones"]
        first = actual["band"] + (lobby["h"] if actual["scrolls"] else 0)
        require(min(z["y"] for z in zones) == first
                and (lobby["y"] == actual["band"] if actual["scrolls"]
                     else max(z["y"] + z["h"] for z in zones) <= lobby["y"]),
                "band-geometry", f"expected first zone={first} and lobby clear of rooms, "
                f"actual zones={zones} lobby={lobby} standalone={actual['standalone']}")
        for room, zone in zip(actual["rooms"], zones):
            for kind in ("signs", "plates", "bubbles"):
                for key, rect, *_ in room[kind]:
                    require(rect[1] >= first * scale - .2, "band-geometry",
                            f"expected {kind} {key} below {first * scale} CSS px, actual={rect}")


def check_evening(tab, standalone, require):
    for actual, band, expected in ((tab, 0, [90, 50, 34, 255]), (standalone, 8, [67, 35, 25, 255])):
        require((actual["scale"], actual["canvas"], actual["band"], actual["zones"][0]["y"])
                == (3, [398, 268], band, band), "band-geometry",
                f"expected scale=3 canvas=398x268 band and first zone={band}, "
                f"actual scale={actual['scale']} canvas={actual['canvas']} "
                f"band={actual['band']} zones={actual['zones']}")
        ink = actual.get("ink")
        require(isinstance(ink, list) and len(ink) == 4 and all(type(value) is int for value in ink)
                and ink[3] == expected[3]
                and all(abs(value - target) <= 1 for value, target in zip(ink[:3], expected)),
                "evening-band-ink",
                f"standalone={actual['standalone']} point=(32,0) expected={expected} actual={ink}")


def overlaps(a, b):
    return not (a[0] + a[2] <= b[0] + .2 or b[0] + b[2] <= a[0] + .2
                or a[1] + a[3] <= b[1] + .2 or b[1] + b[3] <= a[1] + .2)


def check_board(actual: dict, case_id: str, require) -> None:
    plates = [plate for room in actual["rooms"] for plate in room["plates"]]
    require(not actual["scrolls"] and actual["overflow"] <= 1, "fit-scroll",
            f"expected fitted tab with 20 plates, actual={scroll(actual)} plates={len(plates)}")
    require(len(plates) == 20, "fit-identity", f"expected 20 plates, actual={len(plates)}")

    expected = ROWS.get(case_id)
    if expected:
        rows = {}
        for zone in actual["zones"]:
            rows[zone["y"]] = rows.get(zone["y"], 0) + zone["cols"]
        shape = [rows[y] for y in sorted(rows)], actual["wall"], actual["front"]
        require(shape == expected, "fit-row", f"expected={expected} actual={shape}")
    if case_id == SCALE_TWO_CASE:
        min_width = min(rect[2] for _, rect in plates)
        detail = f"expected scale=2 minPlateWidth=102 CSS px, actual scale={actual['scale']} minPlateWidth={min_width}"
        require(actual["scale"] == 2 and min_width == 102, "scale-two", detail)
        print(f"  scale-two 1194x802 4x5 {detail}", flush=True)

    lobby = lobby_bounds(actual, require)
    for room, zone in zip(actual["rooms"], actual["zones"]):
        sign, box, clipped = room["signs"][0]
        require(clipped == 0 and inside(box, scaled(zone, actual["scale"]))
                and inside(box, actual["stage"]), "fit-sign",
                f"expected whole sign {sign}, actual={box} zone={zone} clipped={clipped}")
        require(box[1] + box[3] <= lobby[1] + .2, "fit-lobby",
                f"expected sign {sign} before lobby={lobby}, actual={box}")
    for aid, box in plates:
        require(box[1] + box[3] <= lobby[1] + .2 and inside(box, actual["stage"]),
                "fit-lobby", f"expected whole plate {aid} before lobby={lobby}, actual={box}")
    for (aid, a), (bid, b) in combinations(plates, 2):
        require(not overlaps(a, b), "fit-overlap", f"expected disjoint plates, actual={aid}:{a} {bid}:{b}")


def check_calls(actual: dict, require) -> None:
    require(not actual["scrolls"] and actual["overflow"] <= 1, "call-scroll",
            f"expected fitted tab, actual={scroll(actual)}")
    calls = actual["calls"]
    expected = (Q, Q190, Q190) if actual["viewport"] == [1194, 802] else (Q190,)
    wanted = [(f"{i}-0", f"Desk {i + 1}.1", text) for i, text in enumerate(expected)]
    measured = [(call["id"], call.get("name"), call.get("text")) for call in calls]
    require(measured == wanted, "call-identity", f"expected={wanted} actual={measured}")

    lobby = lobby_bounds(actual, require)
    scale = actual["scale"]
    obstacles = [actual["corner"], *(scaled(zone, scale) for zone in actual["zones"])]
    for call in calls:
        key, rect = call["id"], call["rect"]
        long = call["text"] == Q190
        require(call.get("visible") and not call["tiny"] and positive_box(call["clipRect"]),
                "call-lines", f"expected visible clip and full-size call {key}, actual={call}")
        if long:
            height = 3 * call["lineHeight"]
            require(call["lines"] == call["clamp"] == 3 and abs(call["clientHeight"] - height) <= 1
                    and call["naturalHeight"] > height + 1, "call-lines",
                    f"expected three visible lines at {height:.2f} CSS px for {key}, "
                    f"actual width={rect[2]} lines={call['lines']} clamp={call['clamp']} "
                    f"clientHeight={call['clientHeight']} naturalHeight={call['naturalHeight']:.2f}")
        else:
            require(call["lines"] > 0 and call["whole"], "call-lines",
                    f"expected all short question words visible for {key}, actual={call}")
        require(call["wholeName"] and inside(call["nameRect"], call["content"], .5)
                and inside(call["clipRect"], call["content"], .5)
                and not overlaps(call["nameRect"], call["clipRect"]),
                "call-lines", f"expected whole name and clip inside call {key}, actual={call}")
        top_gap = rect[1] - lobby[1]
        bottom_gap = lobby[1] + lobby[3] - rect[1] - rect[3]
        require(inside(rect, lobby) and top_gap >= 11 * scale - .5 and abs(bottom_gap - 7 * scale) <= .5,
                "call-gaps", f"expected top >=11 and bottom=7 art px for {key}, "
                f"actual top={top_gap / scale} bottom={bottom_gap / scale}")
        for other in [*obstacles, *(neighbor["rect"] for neighbor in calls if neighbor is not call)]:
            require(not overlaps(rect, other), "call-overlap",
                    f"expected call {key} clear of neighbors, rooms and corner, actual={rect} obstacle={other}")


def check_warning(page, url, standalone, require, case, warnings):
    transport = "Can't reach your computer. This may be out of date, and will update when it's back."
    measure = """() => {
        const warning = document.querySelector('.lost'), stage = document.querySelector('.studio');
        const rect = node => node.getBoundingClientRect().toJSON();
        const origin = rect(stage), box = rect(warning);
        const relative = selector => [...stage.querySelectorAll(selector)].map(node => {
            const r = rect(node);
            return [r.left - origin.left, r.top - origin.top, r.width, r.height];
        });
        const range = document.createRange();
        range.selectNodeContents(warning);
        const lines = [...range.getClientRects()];
        const {phone, band} = window.studioLayout.plan;
        return {text: warning.textContent, role: warning.getAttribute('role'),
            visible: warning.checkVisibility({opacityProperty: true, visibilityProperty: true}),
            whole: lines.length > 0 && lines.every(r => r.left >= box.left && r.right <= box.right
                && r.top >= box.top && r.bottom <= box.bottom)
                && warning.scrollWidth <= warning.clientWidth && warning.scrollHeight <= warning.clientHeight,
            lines: new Set(lines.map(r => r.top)).size,
            warning: box, stage: origin, board: rect(stage.querySelector('.board')),
            signs: relative('.sign'), plates: relative('.plate'),
            mode: [navigator.standalone, phone, band, stage.classList.contains('scrolls')],
            viewport: [innerWidth, innerHeight], scrollY,
            scrollHeight: document.documentElement.scrollHeight};
    }"""
    healthy = page.evaluate(measure)

    def fail_state(route):
        route.fulfill(status=503, body="")

    refresh = "() => window.studioLayout.refresh()"
    page.route(url + "state.json", fail_state, times=2)
    try:
        failed = []
        for _ in range(2):
            page.evaluate(refresh)
            failed.append(page.evaluate(measure))
    finally:
        page.unroute(url + "state.json", fail_state)
        page.evaluate(refresh)
    restored = page.evaluate(measure)

    width, height = healthy["viewport"]
    phone = width == 390
    scrolls = phone or height == 688
    band = {688: 12, 802: 8, 844: 8}.get(height, 0) if standalone else 0
    mode = [standalone, phone, band, scrolls]
    require(healthy["mode"] == mode and healthy["stage"]["top"] == 0 and not healthy["text"],
            "warning-setup", f"expected mode={mode} and empty status at stage top=0, actual={healthy}")
    for frame in failed:
        box, stage, board = (frame[key] for key in ("warning", "stage", "board"))
        detail = f"mode={mode} warning={box} stageTop={stage['top']}"
        require(frame["text"] == transport and frame["role"] == "status"
                and frame["visible"] and frame["whole"] and frame["scrollY"] == 0
                and 0 <= box["left"] < box["right"] <= width
                and 0 <= box["top"] < box["bottom"] <= height,
                "warning-visible", detail)
        if standalone:
            require(box["top"] >= 24 and frame["signs"]
                    and box["bottom"] <= stage["top"]
                    <= min(stage["top"] + sign[1] for sign in frame["signs"]),
                    "warning-clearance", f"expected top >=24 and warning above stage and signs, {detail}")
        elif scrolls:
            require(box["top"] == 0 and box["bottom"] == stage["top"], "warning-tab", detail)
        else:
            require(box["top"] == 8 and stage == healthy["stage"], "warning-tab", detail)
        require(frame["mode"] == mode and frame["signs"] == healthy["signs"]
                and frame["plates"] == healthy["plates"] and stage["height"] == healthy["stage"]["height"],
                "warning-geometry", detail)
        if phone:
            require(frame["lines"] > 1 and box["bottom"] <= board["top"] < board["bottom"] <= height,
                    "warning-today", f"{detail} lines={frame['lines']} board={board}")
    require(failed[0] == failed[1] and restored == healthy, "warning-recovery",
            f"mode={mode} consecutive failures or recovered bounds differ")
    warnings.append((case_id(case["group"], healthy["viewport"], case["shape"]),
                     "standalone" if standalone else "tab"))


def check_fit(browser, url: str, case: dict, base: dict, scene, require, observations: list, warnings: list) -> None:
    expected_id = case_id(case["group"], (case["width"], case["height"]), case["shape"])
    if case["id"] != expected_id:
        raise ValueError(f"malformed fit case ID {case['id']}, expected {expected_id}")
    state = fit_fixture(case, base)
    evening = case["group"] == "evening"
    calls = case["group"] == "calls"
    hour = 20 if evening else 12
    options = dict(evening=evening, calls=calls)
    if case["id"] == DROPPED_BAND_CASE:
        options["bubbleId"] = DROPPED_BAND_BUBBLE
    sides = []
    for standalone in ((False, True) if case["group"] in ("band", "evening") else (False,)):
        inputs = (f"Object.defineProperty(navigator, 'standalone', {{value: {str(standalone).lower()}}});\n"
                  f"Date.prototype.getHours = () => {hour};\n")
        with scene(browser, url, dict(case, accessor=ACCESSOR, input=inputs), state) as (page, _, _):
            actual = page.evaluate(MEASURE, options)
            if evening or case["id"] in (DROPPED_BAND_CASE, "band-1194x688-5x4"):
                check_warning(page, url, standalone, require, case, warnings)
        if evening:
            phone = dict(case, width=390, height=844, accessor=ACCESSOR, input=inputs)
            with scene(browser, url, phone, state) as (page, _, _):
                check_warning(page, url, standalone, require, phone, warnings)
        require(actual["viewport"] == [case["width"], case["height"]]
                and actual["standalone"] is standalone
                and (actual["hour"], actual["dusk"], actual["night"]) == (hour, evening, False),
                "fit-identity", f"expected viewport, flag and clock, actual={actual}")
        sides.append(actual)
    for side in sides:
        geometry(side, state, require)
        if not calls:
            require(not side["calls"], "fit-identity", f"expected zero calls, actual={side['calls']}")
    if calls:
        check_calls(sides[0], require)
    elif (case["width"], case["height"]) in BOARD_SIZES and case["shape"] in BOARD_SHAPES:
        check_board(sides[0], case["id"], require)
    if len(sides) == 2:
        check_band(*sides, require, case["id"])
    if evening:
        check_evening(*sides, require)
    observations.extend((case["id"], side["standalone"]) for side in sides)


def check_matrix(observations, warnings, coverage):
    pairs = {case_id("band", size, shape) for size, shape in product(BAND_SIZES, BAND_SHAPES)}
    pairs.update((DROPPED_BAND_CASE, "band-1194x690-5x4", "band-1194x688-5x4"))
    pairs.add(case_id("evening", *DUSK))
    boards = {case_id("band", size, shape) if case_id("band", size, shape) in pairs
              else case_id("board", size, shape) for size, shape in product(BOARD_SIZES, BOARD_SHAPES)}
    coverage(boards & ROWS.keys(), ROWS, "required fit boards")
    calls = {case_id("calls", size, shape) for size, shape in CALL_CASES}
    tabs = (boards - pairs) | calls
    coverage(observations, list(product(pairs, (False, True))) + [(case, False) for case in tabs],
             "fit observations")
    ids = ("band-1194x688-5x4", "band-1194x713-5x4",
           "evening-1194x802-2x6", "evening-390x844-2x6")
    expected = list(product(ids, ("tab", "standalone")))
    missing = sorted(set(expected) - set(warnings))
    coverage(warnings, expected, f"warning scenarios missing={missing}")
    return f"pairs={len(pairs)} boards={len(boards)} calls={len(calls)} observations={len(observations)}"


COORDINATOR_INPUT = """
const packedTiers = new WeakMap(), originalPack = pack;
pack = (...args) => {
    const fit = originalPack(...args);
    packedTiers.set(fit, args[1]);
    return fit;
};
Date.prototype.getHours = () => 12;
"""

COORDINATOR_ACCESS = """
const leadImages = new Set();
for (const pose of ['stand', 'walk', 'wave'])
    for (const frame of [0, 1])
        for (const blink of [true, false]) leadImages.add(art.mascot('lead', pose, frame, blink));

const leadInk = new Map([...leadImages].map(source => {
    const {width: w, height: h} = source;
    const rgba = source.getContext('2d').getImageData(0, 0, w, h).data;
    let left = w, top = h, right = 0, bottom = 0;
    for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) {
        if (!rgba[4 * (y * w + x) + 3]) continue;
        left = Math.min(left, x); top = Math.min(top, y);
        right = Math.max(right, x + 1); bottom = Math.max(bottom, y + 1);
    }
    return [source, [left, top, right - left, bottom - top]];
}));

window.coordinatorLayout = {
    advance,
    get reducedMotion() { return still.matches; },
    motion(id) {
        const actor = actors.get(id);
        if (!actor) return null;
        const {zone, x, y, path, visit, leaving} = actor;
        return {zone, x, y, path, visit, leaving: Boolean(leaving)};
    },
    geometry() {
        const root = parseFloat(getComputedStyle(document.documentElement).fontSize);
        const stageBox = stage.getBoundingClientRect();
        const zones = plan.zones.map(z => {
            const plates = [], tags = [], pitches = [];
            z.agents.forEach((a, i) => {
                const r = nodes.get(a.id).getBoundingClientRect();
                const box = [(r.left - stageBox.left) / plan.scale, (r.top - stageBox.top) / plan.scale,
                    r.width / plan.scale, r.height / plan.scale];
                (a.team ? tags : plates).push({id: a.id, box, width: r.width, seat: z.seats[i]});
                if (!a.team && i % z.cols && !z.agents[i - 1].team)
                    pitches.push(box[0] - plates.at(-2).box[0]);
            });
            return {room: [z.x, z.y, z.w, z.h], plates, tags, pitches, slot: z.slot, cols: z.cols};
        });
        return {zones, scale: plan.scale, minimum: Math.ceil(packedTiers.get(plan)[0] * root / plan.scale)};
    },
    frame(t) {
        const draws = [], expected = [], desks = [], original = ctx.drawImage;
        for (const z of plan.zones) z.agents.forEach((a, i) => {
            const s = z.seats[i], actor = actors.get(a.id);
            if (a.team) {
                const y = actor.path.length ? actor.y : s.y + 3;
                expected.push({id: a.id, origin: [z.x, z.y],
                    room: [z.x, z.y, z.w, z.h], left: Math.round(actor.x - art.HALF),
                    top: Math.round(y - 39)});
            } else {
                const left = Math.round(s.x - z.deskW / 2 - 1);
                desks.push([z.x + left, z.y + s.y - 1, z.deskW + 2, plan.front + 7]);
            }
        });
        ctx.drawImage = function (source, x, y, ...rest) {
            if (leadImages.has(source)) {
                const {e, f} = this.getTransform();
                const index = expected.findIndex(a => a.origin[0] === e && a.origin[1] === f
                    && a.left === x && a.top === y);
                const match = index < 0 ? null : expected.splice(index, 1)[0];
                const [ix, iy, iw, ih] = leadInk.get(source);
                draws.push({id: match?.id, room: match?.room, box: [e + x, f + y, source.width, source.height],
                    ink: [e + x + ix, f + y + iy, iw, ih]});
            }
            return original.call(this, source, x, y, ...rest);
        };
        try { draw(t); } finally { ctx.drawImage = original; }
        return {draws, desks};
    }
};
"""

COORDINATOR_FRAMES = """() => Array.from({length: 121}, (_, i) => {
    const layout = window.coordinatorLayout;
    if (i) layout.advance(.1);
    return layout.frame(i / 10);
})"""


def coordinator_fixture(base, shape):
    state = bubble_fixture(dict(rooms=3, desks=8, activity="short", mode="ordinary"), base)
    for room, (desks, leads) in zip(state["rooms"], shape):
        rows = room["agents"]
        del rows[desks:]
        for index in range(leads):
            thread = rows[desks - 1 if index == 0 else index]
            lead_id = f"{thread['id'].split('-')[0]}-{8 + index}"
            rows.append(dict(thread, id=lead_id, name=f"Coordinator {index + 1}", state="Waiting",
                             model="Export migration coordinator" if index == 0 else "Pixel Pals",
                             activity="", team=[thread["id"]]))
            thread["lead"] = lead_id
    return state


def check_coordinator_geometry(actual, size, shape, ids, require, coverage):
    scale, minimum = actual["scale"], actual["minimum"]
    zones = actual["zones"]
    plates = [p for zone in zones for p in zone["plates"]]
    coverage([p["id"] for p in plates], ids[0], "coordinator fixture plates")
    coverage([t["id"] for zone in zones for t in zone["tags"]], ids[1], "coordinator fixture tags")
    if shape == ((1, 1), (8, 2), (7, 2)):
        width = min(p["width"] for p in plates)
        require(width >= 101.5, "coordinator-plate", f"minimum width {width:g} CSS px, expected 101.5")
    if size == (390, 844):
        require((scale, minimum) == (3, 63), "coordinator-tier", f"scale={scale} minimum={minimum}")
    for zone in zones:
        if len(zone["tags"]) < 2:
            continue
        x, y, width, _ = zone["room"]
        slot, cols = zone["slot"], zone["cols"]
        require(slot >= minimum, "coordinator-pitch", f"pitch {slot:.3f}, expected at least {minimum}")
        require(all(abs(pitch - slot) <= 1.01 for pitch in zone["pitches"]),
                "coordinator-pitch", f"pitch={slot} pitches={zone['pitches']}")
        first = zone["tags"][0]["box"]
        below = first[1] > zone["plates"][0]["box"][1]
        if size == (360, 800):
            require(below, "coordinator-stack", f"expected tags below desks, measured {zone}")
        available = width if below else first[0] - x - 1
        require(abs(available / cols - slot) <= .02, "coordinator-grid",
                f"zone=({x},{y}) width={available} columns={cols} pitch={slot}")


def check_coordinator_motion(frames, ids, geometry, require, coverage):
    tags = {tag["id"]: tag["box"] for zone in geometry["zones"] for tag in zone["tags"]}
    positions = {aid: [] for aid in ids}
    require(len(frames) == 121, "coordinator-frames", f"measured {len(frames)} frames")
    for number, frame in enumerate(frames):
        draws = frame["draws"]
        require(all(d.get("id") for d in draws), "coordinator-draw", f"unmatched draw in frame {number}")
        coverage([d["id"] for d in draws], ids, f"coordinators drawn in frame {number}")
        for d in draws:
            box = d["box"]
            require(all(isinstance(value, (int, float)) and isfinite(value) for value in box)
                    and box[2:] == [42, 42], "coordinator-box", f"frame {number}: {d}")
            positions[d["id"]].append(box[0])
        for first, second in combinations(draws, 2):
            require(not overlaps(first["box"], second["box"]), "coordinator-overlap",
                    f"frame {number}: {first['id']} {first['box']} and {second['id']} {second['box']}")
        for d in draws:
            require(inside(d["box"], d["room"], 0), "coordinator-containment", f"frame {number}: {d}")
            require(not any(overlaps(d["box"], desk) for desk in frame["desks"]),
                    "coordinator-desk", f"frame {number}: {d}")
            tag_x, _, tag_w, _ = tags[d["id"]]
            center = d["box"][0] + d["box"][2] / 2
            require(tag_x <= center <= tag_x + tag_w, "coordinator-tag",
                    f"frame {number}: {d['id']} center={center} tag={tags[d['id']]}")
            require(not any(overlaps(d["ink"], tag) for aid, tag in tags.items() if aid != d["id"]),
                    "coordinator-ink", f"frame {number}: {d['id']} ink={d['ink']}")
    for aid, xs in positions.items():
        steps = [b - a for a, b in zip(xs, xs[1:])]
        require(min(steps) < 0 < max(steps), "coordinator-pacing", f"{aid}: x={min(xs)} to {max(xs)}")


def check_coordinators(browser, url, base, scene, require, measure, coverage):
    sizes = ((1180, 820), (820, 1180), (390, 844))
    cases = [(size, ((5, count), (5, 0), (5, 0))) for size, count in product(sizes, (2, 4))]
    cases += [((1180, 820), ((1, 1), (8, 2), (7, 2))), ((360, 800), ((5, 4), (5, 0), (5, 0)))]
    measured = []
    for size, shape in cases:
        w, h = size
        label = f"coordinators-{w}x{h}-" + "-".join(f"{desks}+{leads}" for desks, leads in shape)
        state = coordinator_fixture(base, shape)
        rows = [a for room in state["rooms"] for a in room["agents"]]
        ids = [[a["id"] for a in rows if bool(a.get("team")) is lead] for lead in (False, True)]
        case = dict(width=w, height=h, percent=100, accessor=COORDINATOR_ACCESS, input=COORDINATOR_INPUT)
        if size == (390, 844) and shape[0] == (5, 4):
            with measure(f"{label}-phone-return"), scene(browser, url, case, state) as (page, current, _):
                check_coordinator_return(page, current, state, require, phone=True)
        with scene(browser, url, case, state) as (page, current, _):
            actual = page.evaluate("window.coordinatorLayout.geometry()")
            with measure(f"{label}-geometry"):
                check_coordinator_geometry(actual, size, shape, ids, require, coverage)
            if size in sizes and shape[1] == (5, 0):
                with measure(f"{label}-motion"):
                    frames = page.evaluate(COORDINATOR_FRAMES)
                    check_coordinator_motion(frames, ids[1], actual, require, coverage)
            if size == (390, 844) and shape[0] == (5, 4):
                with measure(f"{label}-resize"):
                    check_coordinator_resize(page, require)
                with measure(f"{label}-return"):
                    check_coordinator_return(page, current, state, require)
                with measure(f"{label}-buttons"):
                    check_coordinator_buttons(page, rows, require)
        measured.append((size, shape))
    with measure("coordinator-cases"):
        coverage(measured, cases, "coordinator cases")
        print(f"  coordinator cases={len(measured)} motion=6 frames_per_motion=121", flush=True)


START_PACING = """id => {
    const layout = window.coordinatorLayout;
    for (let frame = 0; frame < 60 && !layout.motion(id).path.length; frame++) layout.advance(.1);
    return layout.motion(id);
}"""
ADVANCE_COORDINATORS = """frames => {
    for (let frame = 0; frame < frames; frame++) window.coordinatorLayout.advance(.1);
}"""
HOME_GEOMETRY = """() => window.coordinatorLayout.geometry().zones.map(z => [z.plates, z.tags])"""
SETTLE_COORDINATOR = """visit => {
    const layout = window.coordinatorLayout;
    for (let frame = 0; frame < 200; frame++) {
        const motion = layout.motion('0-8');
        if (motion.visit === visit && !motion.path.length) return motion;
        layout.advance(.1);
    }
    return layout.motion('0-8');
}"""


def check_coordinator_resize(page, require):
    move = "() => window.coordinatorLayout.motion('0-8')"
    walking = page.evaluate(START_PACING, "0-8")
    require(walking["path"], "coordinator-resize", "expected an in-flight pace before resize")
    page.set_viewport_size(dict(width=360, height=800))
    page.evaluate("window.dispatchEvent(new Event('resize'))")
    resized = page.evaluate(move)
    require(resized["y"] != walking["y"] and not resized["path"],
            "coordinator-resize", f"old={walking}, resized={resized}")
    require(page.evaluate(START_PACING, "0-8")["path"], "coordinator-refresh",
            "expected an in-flight pace before refresh")
    page.evaluate("window.studioLayout.refresh()")
    page.evaluate(ADVANCE_COORDINATORS, 20)
    refreshed = page.evaluate(move)
    require(refreshed["y"] == resized["y"] and not refreshed["path"],
            "coordinator-refresh", f"resized={resized}, refreshed={refreshed}")


def check_coordinator_return(page, current, state, require, *, phone=False):
    before = page.evaluate(HOME_GEOMETRY)
    if phone:
        plates, tags = before[0]
        require(len(plates) == 5 and len(tags) == 4, "coordinator-visit", "expected five desks and four tags")
        seat = next(p["seat"] for p in plates if p["id"] == "0-4")
        require((seat["x"], seat["y"]) == (33, 452), "coordinator-visit", f"bottom desk: {seat}")
    move = "() => window.coordinatorLayout.motion('0-8')"
    prior = page.evaluate(move)
    changed = deepcopy(state)
    changed["rooms"][0]["agents"][4]["state"] = "Waiting"
    current[0] = changed
    page.evaluate("window.studioLayout.refresh()")
    started = page.evaluate(move)
    require(started["visit"] == "check", "coordinator-visit", f"after refresh: {started}")
    away = page.evaluate(SETTLE_COORDINATOR, "check")
    project = state["rooms"][0]["project"]
    require(away["visit"] == "check" and not away["path"] and away["zone"] == project,
            "coordinator-visit", f"measured {away}")
    if phone:
        require((away["x"], away["y"]) == (57, 453), "coordinator-visit", f"bottom desk visit: {away}")
    require(page.evaluate(HOME_GEOMETRY) == before, "coordinator-home", "home geometry moved during the visit")
    home = page.evaluate(SETTLE_COORDINATOR, None)
    tag = next(t["box"] for t in before[0][1] if t["id"] == "0-8")
    require(not home["visit"] and not home["path"] and home["zone"] == project
            and tag[0] <= home["x"] <= tag[0] + tag[2] and home["y"] == prior["y"],
            "coordinator-return", f"measured {home}, tag={tag}, expected y={prior['y']}")
    require(page.evaluate(HOME_GEOMETRY) == before, "coordinator-home", "home geometry moved on return")
    motion_mode = "reduced => window.coordinatorLayout.reducedMotion === reduced"
    page.emulate_media(reduced_motion="reduce")
    page.wait_for_function(motion_mode, arg=True, polling=50)
    page.evaluate("window.studioLayout.refresh()")
    still = page.evaluate(move)
    page.evaluate(ADVANCE_COORDINATORS, 100)
    require(page.evaluate(move) == still, "coordinator-reduced-motion", f"home moved from {still}")
    page.emulate_media(reduced_motion="no-preference")
    page.wait_for_function(motion_mode, arg=False, polling=50)
    departed = deepcopy(changed)
    del departed["rooms"][0]["agents"][5]
    tag_button = page.locator('.rooms [data-open="0-8"]')
    try:
        current[0] = departed
        page.evaluate("window.studioLayout.refresh()")
        first = page.evaluate(move)
        require(first and not first["leaving"] and tag_button.count() == 1, "coordinator-departure",
                f"first miss: {first}")
        page.evaluate("window.studioLayout.refresh()")
        second = page.evaluate(move)
        require(second and second["leaving"], "coordinator-departure", f"second miss: {second}")
        page.evaluate(ADVANCE_COORDINATORS, 100)
        require(page.evaluate(move) is None and not tag_button.count(),
                "coordinator-departure", "departed coordinator kept an actor or a tag")
    finally:
        current[0] = state
        page.evaluate("window.studioLayout.refresh()")
        page.evaluate(ADVANCE_COORDINATORS, 50)


def check_coordinator_buttons(page, rows, require):
    geometry = page.evaluate("window.coordinatorLayout.geometry()")
    tags = [t for z in geometry["zones"] for t in z["tags"]]
    plates = [p for z in geometry["zones"] for p in z["plates"]]
    for first, second in combinations(tags + plates, 2):
        if first in tags or second in tags:
            require(not overlaps(first["box"], second["box"]), "coordinator-target",
                    f"{first['id']} overlaps {second['id']}")
    for row in rows:
        aid = row["id"]
        button = page.locator(f'.rooms [data-open="{aid}"]')
        button.scroll_into_view_if_needed()
        hit = button.evaluate("""node => {
            const r = node.getBoundingClientRect();
            return document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2)?.closest('button') === node;
        }""")
        require(hit, "coordinator-target", f"{aid}: center hit another target")
        button.click()
        require(page.locator("#panel-name").text_content() == row["name"],
                "coordinator-panel", f"{aid}: wrong panel heading")
        if row.get("team"):
            coverage_ids = page.locator(".panel .pick").evaluate_all("nodes => nodes.map(n => n.dataset.open)")
            require(coverage_ids == row["team"], "coordinator-panel", f"{aid}: wrong thread list {coverage_ids}")
        page.keyboard.press("Escape")
        button.wait_for(state="visible")
        page.locator(".panel").wait_for(state="hidden")
        require(button.evaluate("node => node === document.activeElement"),
                "coordinator-focus", f"{aid}: Escape did not restore focus")
    today = page.locator('.studio [data-open="#today"]')
    today.click()
    require(page.locator("#panel-name").text_content() == "Today", "coordinator-today", "Today did not open")
    page.keyboard.press("Escape")

PANEL_ACCESSOR = """
const panels = window.panelFixture = {
    closes: [], shows: [],
    plate: id => document.querySelector(`.plate[data-open="${id}"]`),
    state: () => [openId, panelRequest, panelFloor, panel.open, opener && opener === panels.plate(openId)],
    view: () => [panels.detail(), document.activeElement === panel.querySelector('.close')],
    detail() {
        const section = name => [...panel.querySelectorAll('section')].find(s => s.firstChild.textContent === name);
        const said = name => section(name)?.querySelector('.said')?.textContent ?? null;
        return [panel.querySelector('#panel-name')?.textContent ?? null, said('Working on'), said('Last message'),
            [...(section('Recent steps')?.querySelectorAll('ol li') ?? [])].map(li => li.textContent)];
    },
    reopen(id) {
        panel.querySelector('.close').click();
        const closed = !panel.open, target = panels.plate(id);
        target.focus();
        target.click();
        return [closed, panels.closes.length, panels.state(), panels.detail()];
    },
    hook(path, handle) {
        const original = get;
        get = async url => {
            if (url !== path) return original(url);
            get = original;
            const response = await original(url), json = response.json.bind(response);
            response.json = async () => handle(await json());
            return response;
        };
    }
};
const showDesk = showPanel;
showPanel = id => {
    const pending = showDesk(id);
    panels.shows.push(pending);
    return pending;
};
panel.addEventListener('close', event => panels.closes.push([event.isTrusted, panels.state()]));
"""


def panel_response(page, url, detail, action, require, *, parked=False):
    address = f"{url}agent/{detail['id']}.json"
    def deliver(route):
        try:
            if parked:
                page.wait_for_function("() => panelFixture.closes.length === 1", polling=25)
        finally:
            route.fulfill(json=detail)

    page.route(address, deliver, times=1)
    with page.expect_response(address) as receipt:
        result = action()
    response = receipt.value
    require(response.url == address and response.request.method == "GET"
            and response.request.resource_type == "fetch" and response.status == 200 and response.json() == detail,
            "panel-receipt", f"{detail['id']}: {detail['title']} receipt mismatch")
    return result


def check_panel_refresh(page, require):
    before, during, count = page.evaluate("""async () => {
        let closed;
        panelFixture.hook('state.json', body => {
            document.querySelector('.panel .close').click();
            closed = panelFixture.state();
            return body;
        });
        await studioLayout.refresh();
        const refreshed = panelFixture.state();
        await Promise.all(panelFixture.shows);
        return [closed, refreshed, panelFixture.shows.length];
    }""")
    page.wait_for_function("() => panelFixture.closes.length === 1", polling=25)
    after = page.evaluate("() => panelFixture.closes[0]")
    require(before == during == ["0-0", 2, 2, False, True]
            and after == [True, [None, 3, 3, False, None]] and count == 2,
            "panel-refresh", f"0-0 dismissed refresh: closed={before}, refreshed={during}, close={after}, details={count}")


def check_panel_reopen(browser, url, base, scene, require, measure, coverage):
    modes = ("same", "different", "same-stale", "different-stale", "dismissed-refresh")
    cases, measured = list(product(((820, 900), (390, 844)), modes)), []
    state = bubble_fixture(dict(rooms=1, desks=2, activity="short", mode="questions"), base)
    first, second = state["rooms"][0]["agents"]
    for (width, height), mode in cases:
        case = dict(width=width, height=height, percent=200, accessor=PANEL_ACCESSOR)
        with measure(f"panel-{mode}-{width}x{height}"), scene(browser, url, case, state) as (page, _, _errors):
            target = second if mode.startswith("different") else first
            aid, stale, refresh = target["id"], mode.endswith("-stale"), mode == "dismissed-refresh"
            old, new = (dict(row, title=f"Title {label}", request=f"Request {label}", message=f"Reply {label}",
                             steps=[f"First {label}", f"Second {label}"])
                        for row, label in ((first, "0-0 old"), (target, f"{aid} new")))
            fields = ("title", "request", "message", "steps")
            requests = []
            page.on("request", lambda request: requests.append(request.url) if "/agent/" in request.url else None)
            try:
                if stale:
                    page.evaluate("""() => {
                        const gate = new Promise(resolve => { panelFixture.release = resolve; });
                        panelFixture.hook('agent/0-0.json', body => {
                            panelFixture.parked = true;
                            return gate.then(() => body);
                        });
                    }""")
                panel_response(page, url, old, page.locator('.plate[data-open="0-0"]').click, require)
                if stale:
                    page.wait_for_function("() => panelFixture.parked", polling=25)
                else:
                    require(page.evaluate("async () => { await panelFixture.shows[0]; return panelFixture.detail(); }")
                            == [old[field] for field in fields], "panel-initial", "0-0 first detail did not paint")
                action = "() => studioLayout.refresh()" if refresh else "id => panelFixture.reopen(id)"
                summary = panel_response(page, url, new, lambda: page.evaluate(action, aid), require, parked=not refresh)
                detail = page.evaluate("async () => { await panelFixture.shows[1]; return panelFixture.view(); }")
            finally:
                page.evaluate("async () => { panelFixture.release?.(); await panelFixture.shows[0]; }")
            expected = [new[field] for field in fields]
            if refresh:
                require(detail[0] == expected, "panel-refresh-open", "0-0 open refresh did not paint")
                page.route(f"{url}agent/0-0.json", lambda route: route.fulfill(json=new))
                check_panel_refresh(page, require)
            else:
                active, after = [aid, 2, 2, True, True], page.evaluate("() => panelFixture.closes[0]")
                require(summary == [True, 0, active, [target["name"], None, None, []]] and after == [True, active],
                        "panel-reopen", f"{aid}: summary state={summary[:3]}, native close={after}")
                require(detail == [expected, True] == page.evaluate("() => panelFixture.view()"),
                        "panel-detail", f"{aid}: current detail or focus changed")
                page.locator(".panel .close").press("Escape" if aid == "0-1" else "Enter")
                page.wait_for_function("() => panelFixture.closes.length === 2", polling=25)
                require(page.evaluate("id => panelFixture.closes[1][0] && document.activeElement === panelFixture.plate(id)", aid),
                        "panel-focus", f"{aid}: dismissal did not focus the plate")
            require(requests == [f"{url}agent/0-0.json", f"{url}agent/{aid}.json"],
                    "panel-requests", f"{aid}: expected two detail GETs, saw {len(requests)}")
        measured.append(((width, height), mode))
    coverage(measured, cases, "panel race cases")
