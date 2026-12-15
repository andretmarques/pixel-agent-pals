"""Invented fixtures and browser measurements for the optional Studio bubble checks."""
from itertools import product

SIZES = ((1210, 702), (834, 1078), (1194, 802), (834, 1178))
SHAPES = ((4, 5), (5, 4))
PROJ = ("moonbase-app", "pocket-synth", "recipe-box", "bike-route", "plant-diary")
FAMILIES = (("opus", "Opus 5.5", "Build"), ("sonnet", "Sonnet 5.5", "Fix"),
            ("fable", "Fable 5.2", "Design"), ("haiku", "Haiku 5.5", "Rename"),
            ("sonnet", "Sonnet 5.5", "Import"))
ACTS = {"short": "Run the tests", "long": "Rename the export columns in every report and spreadsheet"}
Q = "Keep the old column order?"
SHOWN = dict(zip(SIZES, ((14, 9), (16, 8), (20, 12), (16, 8))))


def bubble_cases():
    for (width, height), (rooms, desks), activity, mode in product(
        SIZES, SHAPES, ACTS, ("ordinary", "questions", "visits")
    ):
        yield dict(id=f"bubble-{width}x{height}-{rooms}x{desks}-{activity}-{mode}",
                   width=width, height=height, percent=100, rooms=rooms, desks=desks,
                   activity=activity, mode=mode)


def bubble_fixture(case, base, stop=0):
    rooms = []
    for i in range(case["rooms"]):
        rows = []
        lead = f"{i}-{case['desks'] - 1}"
        for j in range(case["desks"]):
            family, model, word = FAMILIES[(i * case["desks"] + j) % len(FAMILIES)]
            row = dict(id=f"{i}-{j}", name=f"{word} {i + 1}.{j + 1}", family=family, model=model,
                       effort=None, state="Working", since=base["now"] - 120, progress=None,
                       activity=ACTS[case["activity"]], done=False, subagents=[])
            if case["mode"] == "visits":
                if j == case["desks"] - 1:
                    row.update(name=f"Lead {i + 1}", model="Pixel Pals", state="Waiting",
                               team=[f"{i}-0", f"{i}-1"])
                if j in (0, 1):
                    row.update(lead=lead)
                if j == stop:
                    row.update(state="Needs you", activity=Q, since=1000 + (i if stop == 0 else -i))
            elif case["mode"] == "questions" and i < 3 and j == 0:
                row.update(state="Needs you", activity=Q, since=1000 + i)
            rows.append(row)
        rooms.append(dict(project=PROJ[i], agents=rows))
    return {**base, "rooms": rooms, "home": []}


def activity_expectations(state):
    return {a["id"]: (a["activity"].strip(), room["project"])
            for room in state["rooms"] for a in room["agents"]
            if not a.get("team") and a["state"] in ("Working", "Waiting") and a["activity"]}


WIDE = "bubble-1210x702-5x4-short-visits"
TALL = "bubble-834x1078-5x4-short-visits"
WALL40 = "wall40-1210x502"
EXTRA_COUNTS = {WALL40: 10, "cross-room": 5, "cutoff-1210x650": 5, "cutoff-recovered": 5}

BUBBLE_ACCESSOR = """
function drawSeat(room, id, context, x, y, family, pose, frame, blink) {
    art.drawMascot(context, x, y, family, pose, frame, blink);
    window.studioLayout?.seatDraws?.push({room, id, x, y, family, pose, frame, blink});
}
Object.assign(window.studioLayout, {art, actors, visits, advance, draw, walkSpeed: WALK});
Object.defineProperty(window.studioLayout, 'plan', {get: () => plan});
"""


def instrument_seat_draw(source):
    call = "art.drawMascot(ctx, s.x, s.y + 3, a.family, asleep"
    if source.count(call) != 1:
        raise ValueError("expected one seated mascot call in Studio renderer")
    return source.replace(call, "drawSeat(z.project, a.id, ctx, s.x, s.y + 3, a.family, asleep")


SEATED_FRAMES = """() => {
    const studio = window.studioLayout;
    try {
        // The seated animation alternates at 0.7 Hz with an index-dependent phase.
        const draws = [1.5, 0].map(time => {
            studio.seatDraws = [];
            studio.draw(time);
            return studio.seatDraws;
        });
        return {calls: studio.plan.calls, draws};
    } finally {
        delete studio.seatDraws;
    }
}"""


def waiting_rows(state):
    return sorted((a for room in state["rooms"] for a in room["agents"] if a["state"] == "Needs you"),
                  key=lambda a: a["since"])


def expected_seats(state, lobby):
    return {room["project"]: sorted(a["id"] for a in room["agents"] if not a.get("team") and a["id"] not in lobby)
            for room in state["rooms"]}


ROOM_GEOMETRY = r"""
    const { plan, art, actors, visits } = window.studioLayout;
    const canvas = document.querySelector('.studio > canvas').getBoundingClientRect();
    const scale = plan.scale;
    const screenX = x => canvas.left + x * scale;
    const screenY = y => canvas.top + y * scale;
    const rect = el => el.getBoundingClientRect().toJSON();
    const bounds = z => ({ left: screenX(z.x), right: screenX(z.x + z.w),
        top: screenY(z.y), bottom: screenY(z.y + z.h) });
    const overlap = (a, b) => [Math.min(a.right, b.right) - Math.max(a.left, b.left),
        Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top)];
    const hit = (a, b, tolerance) => overlap(a, b).every(depth => depth > tolerance);
    const signs = [...document.querySelectorAll('.rooms .sign')].map(sign => {
        const { left, right, top, bottom } = rect(sign);
        return { name: sign.textContent, left: left - 3, right: right + 3, top: top - 3,
            bottom: bottom + 7 };
    });
    const boxes = new Map();
    function sprite(family, pose, frame, blink) {
        const key = [family, pose, frame, blink].join('/');
        if (!boxes.has(key)) {
            const c = document.createElement('canvas');
            c.width = c.height = 120;
            const ctx = c.getContext('2d');
            art.drawMascot(ctx, 60, 100, family, pose, frame, blink);
            const pixels = ctx.getImageData(0, 0, c.width, c.height).data;
            let left = c.width, right = 0, top = c.height;
            for (let y = 0; y < 97; y++) {
                for (let x = 0; x < c.width; x++) {
                    if (pixels[(y * c.width + x) * 4 + 3]) {
                        left = Math.min(left, x);
                        right = Math.max(right, x + 1);
                        top = Math.min(top, y);
                    }
                }
            }
            if (right <= left) throw new Error('Empty seated sprite: ' + key);
            boxes.set(key, { left: left - 60, right: right - 60, top: top - 100 });
        }
        return boxes.get(key);
    }
    function heads(z) {
        return seats.filter(seat => seat.room === z.project).map(({id, x, y, family, pose, frame, blink}) => {
            const b = sprite(family, pose, frame, blink);
            return {id, frame, left: screenX(z.x + x + b.left), right: screenX(z.x + x + b.right),
                top: screenY(z.y + y + b.top), bottom: screenY(z.y + y - 3)};
        });
    }
    const shown = (el, box) => getComputedStyle(el).visibility === 'visible' &&
        getComputedStyle(el).display !== 'none' && getComputedStyle(el).opacity !== '0' &&
        box.width > 0 && box.height > 0;
    const clean = text => text.replace(/\s+/g, ' ').trim();
"""

BUBBLES = r"""seats => {
""" + ROOM_GEOMETRY + r"""
    function hitsPaper(el, box) {
        // Sample inside the paper, above the tail and away from the stepped corners.
        const x = box.left + box.width / 2, y = box.top + box.height / 3;
        const left = window.scrollX, top = window.scrollY, style = el.getAttribute('style');
        const offscreen = x < 0 || x >= innerWidth || y < 0 || y >= innerHeight;
        try {
            if (offscreen) window.scrollTo({left: left + x - innerWidth / 2,
                top: top + y - innerHeight / 2, behavior: 'instant'});
            el.style.setProperty('pointer-events', 'auto', 'important');
            return document.elementsFromPoint(x + left - window.scrollX, y + top - window.scrollY).includes(el);
        } finally {
            if (style === null) el.removeAttribute('style');
            else el.setAttribute('style', style);
            if (offscreen) window.scrollTo({left, top, behavior: 'instant'});
        }
    }
    const zones = [...document.querySelectorAll('.rooms > section')].map((section, i) => ({
        section, zone: plan.zones[i], heads: heads(plan.zones[i])
    }));
    const nodes = [], faults = [];
    for (const { section, zone, heads } of zones) {
        const room = bounds(zone);
        for (const p of section.querySelectorAll('p[data-for]:not(.ask)')) {
            const id = p.dataset.for, actor = actors.get(id), box = rect(p);
            const moving = !!actor?.path.length, walking = p.classList.contains('walking');
            const leftOut = p.classList.contains('hidden');
            const visible = shown(p, box) && (walking || leftOut || hitsPaper(p, box));
            const kind = walking ? 'walking' : leftOut ? 'left-out' : visible ? 'shown' : 'invisible';
            nodes.push({ id, kind, text: p.textContent.trim(), room: section.querySelector('.sign')?.textContent, box });
            const fail = (rule, measured) => faults.push({ rule, id, measured });
            if (moving !== walking || (walking && visible) || !actor) {
                fail('walking', { moving, walking, visible, actor });
            }
            if (!leftOut && !p.classList.contains('bubble')) fail('identity', { kind, box });
            if (walking) continue;
            if (leftOut) {
                const before = p.className;
                try {
                    p.className = 'bubble one';
                    const trial = rect(p);
                    if (trial.top >= room.top - 0.5 && !signs.some(g => hit(trial, g, 0.5))) {
                        fail('omission', { trial, room });
                    }
                } finally {
                    p.className = before;
                }
                continue;
            }
            if (!visible) continue;
            if (box.bottom > room.bottom + 0.5) fail('bottom', { box, room });
            if (box.top < room.top - 0.5) fail('top', { box, room });
            if (box.left < room.left - 0.5 || box.right > room.right + 0.5) fail('side', { box, room });
            for (const sign of signs) {
                if (hit(box, sign, 0.5)) fail('sign', { box, sign, overlap: overlap(box, sign) });
            }
            for (const head of heads) {
                if (hit(box, head, 1)) fail(head.frame ? 'head-frame1' : 'head',
                    { box, head, overlap: overlap(box, head) });
            }
        }
    }
    return { nodes, faults, scale, wall: plan.wall };
}"""


LEAD_POSITIONS = """expected => {
    const { actors, visits } = window.studioLayout;
    return Object.fromEntries(expected.map(({ lead }) => {
        const a = actors.get(lead);
        return [lead, { position: a ? [a.zone, a.x, a.y] : null, askId: visits.get(lead)?.id ?? null }];
    }));
}"""

MOTION = """async ({ before, witness, timeout }) => {
    const { actors, visits, advance, walkSpeed } = window.studioLayout;
    const moving = () => [...actors].filter(([, actor]) => actor.path.length);
    const position = a => a ? [a.zone, a.x, a.y] : null;
    const same = (a, b) => a && b && a.every((value, i) => value === b[i]);
    const start = Object.keys(before).map(id => ({
        id, position: position(actors.get(id)), samples: []
    }));
    function sample() {
        const a = actors.get('4-3');
        const badges = document.querySelectorAll('.rooms p.ask[data-for="4-3"]');
        const badge = badges[0];
        return { position: position(a), path: a?.path.length, badges: badges.length,
            walking: badge?.classList.contains('walking'), visibility: badge && getComputedStyle(badge).visibility };
    }
    const hidden = s => s && s.path && s.badges === 1 && s.walking && s.visibility === 'hidden';
    const initial = witness ? sample() : null;
    let progress = null, steps = 0;
    const visibilityFaults = new Map();
    function checkWalking() {
        for (const badge of document.querySelectorAll('.rooms p[data-for]')) {
            const id = badge.dataset.for, path = actors.get(id)?.path.length;
            const walking = badge.classList.contains('walking'), visibility = getComputedStyle(badge).visibility;
            if (!!path !== walking || (path && visibility !== 'hidden')) {
                if (!visibilityFaults.has(id)) visibilityFaults.set(id, {id, path, walking, visibility});
            }
        }
    }
    checkWalking();
    while (moving().length && steps < 600) {
        let dt = 1 / 12;
        for (const {id, samples} of start) {
            const a = actors.get(id), next = a?.path[0];
            if (samples.length || !next || next.jump) continue;
            const distance = Math.hypot(next.x - a.x, next.y - a.y);
            // Give short walks a sample before one normal tick would finish them.
            if (distance > 0) dt = Math.min(dt, distance / (2 * walkSpeed));
        }
        advance(dt);
        steps++;
        checkWalking();
        for (const {id, position: point, samples} of start) {
            const a = actors.get(id), here = position(a);
            if (point && a?.path.length && !same(here, point) && !samples.some(s => same(s.position, here))) {
                samples.push({position: here, path: a.path.length});
            }
        }
        const a = witness ? actors.get('4-3') : null;
        if (!progress && initial?.position && a?.path.length && a.zone === 'plant-diary' &&
            (a.x !== initial.position[1] || a.y !== initial.position[2])) {
            let timer;
            try {
                await Promise.race([
                    new Promise(resolve => window.layoutFrame(resolve)),
                    new Promise((_, reject) => {
                        timer = setTimeout(() => reject(new Error('Studio walking frame timed out')), timeout);
                    })
                ]);
                progress = sample();
            } finally {
                clearTimeout(timer);
            }
        }
    }
    const leads = start.map(({id, position: started, samples}) => {
        const to = {position: position(actors.get(id)), askId: visits.get(id)?.id ?? null};
        const intermediate = samples.find(s => !same(s.position, to.position)) ?? null;
        return {id, from: before[id], started, walked: !!intermediate, intermediate, to};
    });
    const unproven = leads.filter(({ from, started, walked, to }) =>
        !same(from.position, started) || !to.position || (!same(from.position, to.position) && !walked)
    ).map(({ id }) => id);
    const passed = hidden(initial) && initial.position[0] === 'plant-diary' && hidden(progress) &&
        progress.position[0] === 'plant-diary' && !same(initial.position, progress.position);
    return { leads, unproven, steps, visibilityFaults: [...visibilityFaults.values()], remaining: moving().map(([id]) => id),
        witness: witness ? { initial, progress, passed: !!passed } : null };
}"""


VISITS = r"""({expected, waiting, seats}) => {
""" + ROOM_GEOMETRY + r"""

    function standingInk(zone, actor) {
        const sprite = document.createElement('canvas');
        sprite.width = sprite.height = 120;
        const ctx = sprite.getContext('2d');
        art.drawMascot(ctx, 60, 100, 'lead', 'stand', 0);
        const pixels = ctx.getImageData(0, 0, 120, 120).data;
        let left = 120, right = 0, top = 120, bottom = 0;
        for (let y = 0; y < 120; y++) for (let x = 0; x < 120; x++) {
            if (!pixels[(y * 120 + x) * 4 + 3]) continue;
            left = Math.min(left, x); right = Math.max(right, x + 1);
            top = Math.min(top, y); bottom = Math.max(bottom, y + 1);
        }
        if (right <= left) throw new Error('Empty standing leader sprite');
        return {left: screenX(zone.x + Math.round(actor.x) + left - 60), right: screenX(zone.x + Math.round(actor.x) + right - 60),
            top: screenY(zone.y + Math.round(actor.y) + top - 100), bottom: screenY(zone.y + Math.round(actor.y) + bottom - 100)};
    }
    function badgeMetrics(badge, box, zone, actor, region) {
        if (!badge || !actor) return {};
        const style = getComputedStyle(badge);
        const fallback = badge.classList.contains('hidden');
        const roomVisit = zone !== plan.lobby;
        const head = standingInk(zone, actor);
        const destSign = roomVisit ? signs.find(sign => sign.name === zone.project) : null;
        const source = badge.closest('section')?.querySelector('.sign')?.textContent;
        const sourceSign = signs.find(sign => sign.name === source);
        const sourceOverlap = sourceSign && head && overlap(head, sourceSign);
        const headSign = destSign && head && overlap(head, destSign);
        let glyph = null;
        if (badge.firstChild?.nodeType === Node.TEXT_NODE && badge.firstChild.nodeValue === '?') {
            const range = document.createRange();
            range.setStart(badge.firstChild, 0); range.setEnd(badge.firstChild, 1);
            glyph = rect(range);
        }
        let compact = null;
        if (fallback && roomVisit) {
            // Measure a separate invisible box at the same center, without changing the app's badge.
            const trial = badge.cloneNode(true);
            trial.className = 'bubble ask one';
            trial.style.visibility = 'hidden';
            trial.setAttribute('aria-hidden', 'true');
            badge.parentNode.append(trial);
            try {
                const paper = rect(trial);
                const overSign = destSign && paper.left < destSign.right && paper.right > destSign.left;
                const ceiling = Math.max(region.top, overSign ? destSign.bottom : region.top);
                const bottom = Math.min(region.bottom, head.top);
                compact = {paper, ceiling, bottom, available: bottom - ceiling, needed: paper.height,
                           centered: Math.abs((paper.left + paper.right) / 2 - screenX(zone.x + actor.x)) <= .5,
                           tooLittle: paper.left < region.left || paper.right > region.right ||
                                      paper.height > bottom - ceiling};
            } finally { trial.remove(); }
        }
        return {fallback, roomVisit, glyph, head, destSign, sourceSign, sourceOverlap, headSign, compact,
                tailGap: head ? head.top - box.bottom : null,
                boxInStage: {left: box.left - canvas.left, right: box.right - canvas.left,
                             top: box.top - canvas.top, bottom: box.bottom - canvas.top},
                wallH: zone.wallH ?? null, visibility: style.visibility, display: style.display,
                ink: style.color, paper: style.backgroundColor, font: style.fontSize,
                clipping: style.clipPath};
    }
    const badges = [...document.querySelectorAll('.rooms p.ask')];
    const calls = [...document.querySelectorAll('.queue .call')];
    const observations = [], faults = [];
    const lobby = waiting.slice(0, plan.calls);
    for (const { lead, thread, name, project, source } of expected) {
        const visit = visits.get(lead), actor = actors.get(lead), target = actors.get(thread);
        const matching = badges.filter(badge => badge.dataset.for === lead);
        const matchingCalls = calls.filter(call => call.dataset.for === thread);
        const [badge] = matching, [call] = matchingCalls;
        const box = badge && rect(badge), owner = plan.zones.find(z => z.project === project);
        const called = lobby.includes(thread);
        const z = called ? plan.lobby : owner, seat = owner?.seats[owner.agents.findIndex(a => a.id === thread)];
        const destination = called ? 'lobby' : project;
        if (!z || !seat) {
            faults.push({ id: lead, measured: { reason: 'thread-seat', lead, thread, destination } });
            continue;
        }
        const goal = called ? { x: target?.x - 24, y: target?.y } : {
            x: Math.max(art.HALF, Math.min(z.w - art.HALF, seat.x + (seat.x < z.w / 2 ? 24 : -24))),
            y: seat.y + 1
        };
        const wantCenter = screenX(z.x + actor?.x);
        const center = box && (box.left + box.right) / 2;
        const region = bounds(z);
        const measured = { lead, thread, askId: visit?.id ?? null, visit, actor, target, center, wantCenter,
            goal, destination, box, region, text: badge?.textContent, marks: matching.length, calls: matchingCalls.length,
            ...badgeMetrics(badge, box, z, actor, region) };
        observations.push(measured);
        const fail = (reason, detail) => faults.push({ id: lead, measured: { reason, ...measured, ...detail } });
        if (visit?.id !== thread || visit.kind !== 'ask' || actor?.visit !== 'ask' ||
            actor.path.length || actor.zone !== destination || actor.x !== goal.x || actor.y !== goal.y ||
            target?.zone !== destination || target.path.length || matchingCalls.length !== Number(called) ||
            (!called && (target.x !== seat.x || target.y !== seat.y + 4)) ||
            (call && (!shown(call, rect(call)) || call.querySelector('b')?.textContent !== name))) {
            fail('target');
        }
        if (matching.length !== 1 || badge.classList.contains('walking') ||
            badge.firstChild?.nodeValue !== '?' || clean(badge.textContent) !== '? ' + name + ' needs you') {
            fail('badge');
        }
        if (!box || !actor) continue;
        if (measured.roomVisit && (measured.destSign?.name !== project || measured.sourceSign?.name !== source)) {
            fail('room-signs');
        }
        if (measured.fallback) {
            if (!measured.roomVisit || box.width !== 1 || box.height !== 1 ||
                box.left < region.left || box.right > region.right || box.top < region.top || box.bottom > region.bottom ||
                measured.clipping !== 'inset(50%)' ||
                measured.visibility !== 'visible' || measured.display === 'none' ||
                !measured.compact?.centered || !measured.compact?.tooLittle) fail('hidden-fit-or-accessibility');
            continue;
        }
        const glyph = measured.glyph;
        if (!shown(badge, box) || !badge.classList.contains('bubble') ||
            !measured.clipping.startsWith('polygon(') || box.height < parseFloat(measured.font) ||
            !glyph || glyph.width <= 1 || glyph.height <= 1 || glyph.left < box.left || glyph.right > box.right ||
            glyph.top < box.top || glyph.bottom > box.bottom) fail('unclipped-glyph-box');
        if (box.bottom > measured.head.top)
            fail('tail', {tailPastStandingInk: box.bottom - measured.head.top});
        if (Math.abs(center - wantCenter) > 0.5 || box.left < region.left ||
            box.right > region.right || box.top < region.top || box.bottom > region.bottom) {
            fail('position');
        }
        for (const sign of signs) {
            if (hit(box, sign, 0.5)) fail('sign', { sign, overlap: overlap(box, sign) });
        }
        for (const head of heads(z)) {
            if (hit(box, head, 1)) fail('head', { seatedHead: head, overlap: overlap(box, head) });
        }
    }
    const layout = { wall: plan.wall, low: plan.low, scale, rows: plan.rows.length, calls: plan.calls,
        scrolls: document.querySelector('.studio').classList.contains('scrolls'),
        clientWidth: document.documentElement.clientWidth, innerWidth, innerHeight,
        walls: plan.zones.map(z => [z.project, z.wallH]) };
    return { ids: badges.map(badge => badge.dataset.for), observations, faults, layout };
}"""

INK_TOPOLOGY = r"""({rgba, reference, width, height, top, foreground, background}) => {
    const delta = foreground.map((value, i) => value - background[i]);
    const norm = delta.reduce((n, value) => n + value * value, 0);
    if (!norm || width <= 0 || height <= 0 ||
        rgba?.length !== width * height * 4 || reference?.length !== rgba.length) {
        return {painted: false, foreground, background};
    }
    function strengthAt(pixels, at) {
        if (pixels[at+3] !== 255) return 0;
        const actual = background.map((value, i) => pixels[at+i] - value);
        const strength = actual.reduce((n, value, i) => n + value * delta[i], 0) / norm;
        return strength >= .35 && strength <= 1.15 &&
            actual.every((value, i) => Math.abs(value - strength * delta[i]) <= 18) ? strength : 0;
    }
    const coverage = [], solid = [], referenceCore = [], paperCounts = new Map();
    let missingCore = 0, paperSamples = 0;
    for (let row = 0; row < height; row++) {
        let ink = 0, core = 0;
        const coordinates = [];
        for (let col = 0; col < width; col++) {
            const at = (row * width + col) * 4;
            const strength = strengthAt(rgba, at);
            if (strength) ink++;
            // Weak edge pixels can bridge a dot to its hook under WebKit antialiasing.
            if (strength >= .75) core++;
            if (strengthAt(reference, at) >= .75) {
                coordinates.push(at);
                if (!strength) missingCore++;
            } else if (reference[at+3] === 255 && background.every((value, i) => reference[at+i] === value)) {
                paperSamples++;
                if (rgba[at+3] === 255) {
                    const rgb = rgba.slice(at, at+3).join(',');
                    paperCounts.set(rgb, (paperCounts.get(rgb) ?? 0) + 1);
                }
            }
        }
        coverage.push(ink); solid.push(core); referenceCore.push(coordinates);
    }
    function bands(rows) {
        const result = [];
        let current = null;
        for (const [row, count] of rows.entries()) {
            if (!count) { current = null; continue; }
            if (!current) result.push(current = {top: top + row, bottom: top + row + 1, pixels: 0});
            current.bottom = top + row + 1; current.pixels += count;
        }
        return result;
    }
    const complete = ([hook, dot, extra]) => hook && dot && !extra &&
        hook.bottom - hook.top >= 3 && hook.pixels >= 5 && dot.pixels >= 1;
    const coreBands = bands(solid), referenceBands = bands(referenceCore.map(row => row.length));
    // Reference paper is exact RGB, so antialiased edges cannot vote.
    const majority = [...paperCounts].find(([, count]) => count > paperSamples / 2);
    const sampledPaper = majority ? majority[0].split(',').map(Number) : null;
    const painted = !!(complete(coreBands) && complete(referenceBands) && !missingCore && sampledPaper);
    const luminance = rgb => rgb.map(value => value / 255)
        .map(value => value <= .04045 ? value / 12.92 : ((value + .055) / 1.055) ** 2.4)
        .reduce((sum, value, i) => sum + value * [.2126, .7152, .0722][i], 0);
    const bandContrasts = sampledPaper && complete(referenceBands) ? referenceBands.map(band => {
        const paper = luminance(sampledPaper) + .05;
        const ratios = referenceCore.slice(band.top - top, band.bottom - top).flat().map(at => {
            const ink = luminance([rgba[at], rgba[at+1], rgba[at+2]]) + .05;
            return Math.max(paper, ink) / Math.min(paper, ink);
        }).sort((a, b) => b - a);
        // The lower median requires a strict majority of core pixels to meet the threshold.
        return ratios[Math.floor(ratios.length / 2)];
    }) : [];
    const contrast = bandContrasts.length ? Math.min(...bandContrasts) : null;
    return {painted, bands: bands(coverage), coreBands, referenceBands, missingCore,
        foreground, background, sampledPaper, bandContrasts, contrast};
}"""

INK_STYLE = r"""observations => {
    const canvas = document.createElement('canvas');
    canvas.width = canvas.height = 1;
    const ctx = canvas.getContext('2d');
    ctx.globalCompositeOperation = 'copy';
    function opaqueRgb(css) {
        // The reference is opaque. Live screenshot pixels retain any transparency.
        ctx.fillStyle = 'transparent';
        ctx.fillStyle = `color(from ${css} srgb r g b / 1)`;
        ctx.fillRect(0, 0, 1, 1);
        const [r, g, b, alpha] = ctx.getImageData(0, 0, 1, 1).data;
        if (alpha !== 255) throw new Error('Could not normalize computed question color: ' + css);
        return [r, g, b];
    }
    return observations.map(({lead, glyph}) => {
        const badge = document.querySelector(`.rooms p.ask[data-for="${lead}"]`);
        const {fontFamily, fontSize, fontWeight, fontStyle, fontStretch, lineHeight, letterSpacing,
            color, backgroundColor} = getComputedStyle(badge);
        return {lead, glyph, fontFamily, fontSize, fontWeight, fontStyle, fontStretch, lineHeight, letterSpacing,
            ink: opaqueRgb(color), paper: opaqueRgb(backgroundColor)};
    });
}"""

INK_REFERENCE = r"""records => {
    for (const {lead, glyph, ink, paper, fontFamily, fontSize, fontWeight, fontStyle,
                fontStretch, lineHeight, letterSpacing} of records) {
        const box = document.createElement('div');
        box.textContent = '?';
        Object.assign(box.style, {position: 'fixed', left: Math.floor(glyph.left) + 'px',
            top: Math.floor(glyph.top) + 'px', padding: '2px', color: `rgb(${ink.join(',')})`,
            backgroundColor: `rgb(${paper.join(',')})`, fontFamily, fontSize, fontWeight, fontStyle,
            fontStretch, lineHeight, letterSpacing});
        document.body.append(box);
        const range = document.createRange();
        range.selectNodeContents(box);
        const rect = range.getBoundingClientRect();
        box.style.transform = `translate(${glyph.left - rect.left}px, ${glyph.top - rect.top}px)`;
        const aligned = range.getBoundingClientRect();
        for (const [edge, round] of [['left', Math.floor], ['top', Math.floor],
                                     ['right', Math.ceil], ['bottom', Math.ceil]]) {
            if (!(Math.abs(aligned[edge] - glyph[edge]) <= 1/60) || round(aligned[edge]) !== round(glyph[edge])) {
                throw new Error(`Question reference alignment for ${lead}: ${edge} ${aligned[edge]} vs ${glyph[edge]}`);
            }
        }
    }
}"""

INK = r"""async ({png, reference, observations}) => {
    const measureInk = """ + INK_TOPOLOGY + r""";
    async function screenshot(data) {
        const image = new Image();
        image.src = 'data:image/png;base64,' + data;
        await image.decode();
        const c = document.createElement('canvas');
        c.width = image.naturalWidth; c.height = image.naturalHeight;
        const ctx = c.getContext('2d');
        ctx.drawImage(image, 0, 0);
        return ctx;
    }
    const [ctx, control] = await Promise.all([screenshot(png), screenshot(reference)]);
    if (!ctx.canvas.width || !ctx.canvas.height ||
        ctx.canvas.width !== control.canvas.width || ctx.canvas.height !== control.canvas.height) {
        throw new Error('Question screenshot dimensions differ or are empty');
    }
    return observations.map(({lead, glyph, ink, paper}) => {
        const x = Math.floor(glyph.left), y = Math.floor(glyph.top);
        const width = Math.ceil(glyph.right) - x, height = Math.ceil(glyph.bottom) - y;
        if (x < 0 || y < 0 || x + width > ctx.canvas.width || y + height > ctx.canvas.height) return {lead, offscreen: true};
        return {lead, ...measureInk({rgba: ctx.getImageData(x, y, width, height).data, width, height, top: y,
                                    reference: control.getImageData(x, y, width, height).data,
                                    foreground: ink, background: paper})};
    });
}"""

INVENTORY = r"""() => {
    const stage = document.querySelector('.studio > canvas').getBoundingClientRect();
    return [...document.querySelectorAll('.rooms .sign, .rooms .plate, .rooms .tag, .rooms .helper, .rooms p[data-for]:not(.ask), .queue .call')]
        .map(n => { const r = n.getBoundingClientRect(); return {id: n.dataset.open ?? n.dataset.for ?? n.textContent,
            room: n.closest('section')?.querySelector('.sign')?.textContent ?? 'lobby', class: n.className,
            text: n.textContent.replace(/\s+/g,' ').trim(), bounds: [r.left - stage.left, r.top - stage.top, r.width, r.height]}; });
}"""

SETTLE = """() => {
    const {actors, advance, draw, sameVisit} = window.studioLayout;
    let steps = 0, broken = null;
    while ([...actors.values()].some(a => a.path.length) && steps++ < 600) {
        advance(1/12);
        const identity = sameVisit?.();
        if (identity && (!identity.same || identity.kind !== 'ask' || identity.id !== '0-1')) broken ??= identity;
    }
    if ([...actors.values()].some(a => a.path.length)) throw new Error('Visit did not settle');
    draw(0);
    return broken;
}"""

CAPTURE_VISIT = """() => {
    const {visits} = window.studioLayout;
    const original = visits.get('0-3');
    window.studioLayout.sameVisit = () => {
        const current = visits.get('0-3');
        return {same: current === original, kind: current?.kind, id: current?.id};
    };
}"""


def expected_visits(state):
    rows = {a["id"]: (a, room["project"]) for room in state["rooms"] for a in room["agents"]}
    result = []
    for lead, (row, source) in rows.items():
        if not row.get("team"):
            continue
        questions = [(rows[aid][0], rows[aid][1]) for aid in row["team"] if rows[aid][0]["state"] == "Needs you"]
        thread, project = min(questions, key=lambda pair: pair[0]["since"])
        result.append(dict(lead=lead, thread=thread["id"], name=thread["name"], project=project, source=source))
    return result


def cross_room(state):
    people = {a["id"]: a for room in state["rooms"] for a in room["agents"]}
    left, right = people["0-3"]["team"], people["1-3"]["team"]
    left[1], right[1] = right[1], left[1]
    people[left[1]]["lead"], people[right[1]]["lead"] = "0-3", "1-3"
    return state
