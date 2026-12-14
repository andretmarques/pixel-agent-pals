import * as art from './art.js';

const REFRESH = 10000, FPS = 12, WALK = 46, WAVE = 1.6, DARK = 0.8, VISIT = 6, STROLL = 4;   // seconds: the goodbye wave, the lights going out, a coordinator's stop at a desk, and its pause between steps in its spot
const LOBBY = 52, HIGH_WALL = 100, BOARD_INSET = 4;      // art pixels
const PLATE = 6.5, BOARD = 19.5, SOUND = 5.5, CALL = 8, ASK = 5.6;   // rem: name plate height, whiteboard with its button, button alone, narrowest question, a call's name and three lines of its question with its padding
// Roomy first. When a screen such as a tablet can't hold every room, desks narrow and walls drop until it does,
// so the rooms never scroll away from the front desk: [narrowest desk in rem, lowest wall in art pixels, pixel sizes, air under each row, name plate height in rem (PLATE when left out)].
// At the smallest pixels, desks first close up (8.75rem keeps the 124 px plate), then narrow, then the walls and plates drop.
const FITS = [[11.75, 66, [5, 4, 3], 20], [10.5, 56, [4, 3], 8], [10.5, 46, [3, 2], 6], [8.75, 46, [2], 6], [7.375, 46, [2], 6], [7.375, 40, [2], 6, 5.75]];
const HELPER = { big: 34, mini: 17 }, BESIDE = 24, PACE = 12;   // floor each helper needs, room for a coordinator beside a thread in line, and how far it paces from its spot, in art pixels
const EFFORTS = { low: 'Low', medium: 'Medium', high: 'High', xhigh: 'Extra high', max: 'Max' };

const $ = (selector) => document.querySelector(selector);
const still = matchMedia('(prefers-reduced-motion: reduce)');
const standalone = navigator.standalone === true;   // a home-screen app on an iPad or iPhone, where the system's gradient covers the top of the page
const stage = $('.studio'), canvas = $('.studio > canvas'), ctx = canvas.getContext('2d'), panel = $('.panel'), lost = $('.lost');

let data = { rooms: [], home: [], today: null }, clockSkew = 0, seen = '';
let plan = null, last = 0;
const backdrop = document.createElement('canvas');
const actors = new Map();   // agent or helper id -> { x, y, zone, path, spot, leaving, wave }
const fades = new Map();    // project -> how dark the room has gone, 0 to 1, while its last agent leaves
const missed = new Map();   // agent id -> refreshes in a row that did not list it
const nodes = new Map();    // agent id -> its name plate, kept between refreshes so a tap or focus survives
const visits = new Map();   // coordinator id -> { id: the thread it walks to, kind: ask | ticket | check, left: seconds still to stand there }
let teamSeen = null;        // thread id -> its state at the last refresh, to see which thread just changed

const hour = () => new Date().getHours();
const isEvening = () => hour() >= 19 || hour() < 7;
const isNight = () => hour() >= 21 || hour() < 7;
const everyone = () => data.rooms.flatMap((r) => r.agents);
/** The sprite a mascot wears: a coordinator has a look of its own, whatever model it runs on. */
const look = (a) => (a?.team ? 'lead' : a?.family);
const projectOf = (id) => data.rooms.find((r) => r.agents.some((a) => a.id === id))?.project ?? data.home.find((a) => a.id === id)?.project;
/** fetch that gives up after 15 seconds, also on older iPads. */
function get(url) {
  const stop = new AbortController(), timer = setTimeout(() => stop.abort(), 15000);
  return fetch(url, { signal: stop.signal }).finally(() => clearTimeout(timer));
}
const queue = () => everyone().filter((a) => a.state === 'Needs you').sort((a, b) => (a.since ?? 0) - (b.since ?? 0));

/* ---------- Small pieces of HTML ---------- */

function el(tag, className, ...children) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  node.append(...children.filter((c) => c !== null && c !== ''));
  return node;
}
function effortMark(effort) {
  if (!EFFORTS[effort]) return '';
  const level = Object.keys(EFFORTS).indexOf(effort), mark = el('span', 'effort brief');
  mark.innerHTML = `<svg viewBox="0 0 14 10" shape-rendering="crispEdges" aria-hidden="true">${[0, 1, 2, 3, 4].map((i) => `<path class="${i <= level ? 'on' : 'off'}" d="M${i * 3} ${8 - 2 * i}h2v${2 + 2 * i}h-2z"/>`).join('')}</svg>`;
  mark.append(EFFORTS[effort], el('span', 'hidden', ' effort'));
  return mark;
}
function displayModel(family, model) {
  return art.isRobot(family) && family !== 'codex' ? model.replace(/^Codex /, '') : model;
}
function modelMark({ family, model }) {
  const label = displayModel(family, model);
  const words = label.split(' '), at = words.findIndex((w) => /^\d/.test(w));
  const keep = at > 0 ? at : at === 0 || label.startsWith('Codex') ? words.length : 1;   // a leading number and a Codex tier stay visible on narrow desks
  return el('span', '', words.slice(0, keep).join(' '), el('span', 'version', ` ${words.slice(keep).join(' ')}`));
}
function familyLabel(family) {
  return displayModel(family, family.replace(/(^|-)(.)/g, (_, dash, c) => (dash && ' ') + c.toUpperCase()));
}
const JUST_NOW = 'just\u00a0now';   // the space never breaks, so a narrow plate shows a time whole or not at all
const minutes = (m) => m < 60 ? `${m}\u00a0min` : m < 1440 ? `${Math.floor(m / 60)}h ${m % 60}m` : `${Math.floor(m / 1440)}d ${Math.floor((m % 1440) / 60)}h`;
const worked = (seconds) => seconds < 60 ? '<1 min' : seconds < 3600 ? minutes(Math.floor(seconds / 60)) : `${Math.floor(seconds / 3600)}h ${Math.floor(seconds / 60) % 60}m`;  // never days: a day's work is hours
function ago(since) {
  if (!since) return '';
  const m = Math.max(0, Math.floor((Date.now() / 1000 + clockSkew - since) / 60));
  return m < 1 ? JUST_NOW : minutes(m);
}
const shownState = (a) => (a.done ? 'Done' : a.state);   // an idle agent whose last word was a result
const stateLine = (a) => el('span', 'state brief', `${shownState(a).replace(' ', '\u00a0')} ${ago(a.since)}`.trim());
function stepsMark(progress) {
  if (!progress) return '';
  const [done, total] = progress, mark = el('span', 'steps');
  if (total <= 8) for (let i = 0; i < total; i++) mark.append(el('i', i < done ? 'done' : ''));
  mark.append(el('span', '', `${done}/${total}`), el('span', 'hidden', ' steps done'));
  return mark;
}
const stateClass = (a) => shownState(a).split(' ')[0].toLowerCase();
const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;
const percent = (part) => `${Math.round(part * 100)}%`;
function count(n) {
  if (n < 1000) return `${n}`;
  const [size, unit] = n < 1e6 ? [1e3, 'K'] : n < 1e9 ? [1e6, 'M'] : [1e9, 'B'];
  return `${(n / size).toFixed(n / size < 10 ? 1 : 0).replace(/\.0$/, '')}${unit}`;
}
const clockTime = (at) => new Date(at * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
function resets(at) {
  const when = new Date(at * 1000), days = Math.floor((at - Date.now() / 1000 - clockSkew) / 86400);
  return days >= 1 ? `resets ${when.toLocaleDateString([], { weekday: 'long' })} ${clockTime(at)}` : `resets at ${clockTime(at)}`;
}
const PLAN = { hours: '5-hour limit', week: 'Weekly limit' };
const prName = (link) => { const [, repo, n] = link.match(/github\.com\/[^/]+\/([^/]+)\/pull\/(\d+)/) ?? []; return repo ? `${repo} #${n}` : link; };

/** Places a node in art pixels, measured from the corner of a room or the lobby. */
function put(node, zone, x, y, w, h) {
  const s = plan.scale;
  node.style.left = `${(zone.x + x) * s}px`; node.style.top = `${(zone.y + y) * s}px`;
  if (w) node.style.width = `${w * s}px`;
  if (h) node.style.height = `${h * s}px`;
  return node;
}

/* ---------- Layout: rooms share rows, every row is as tall as the screen allows ---------- */

function pack(scale, [desk, wall, , , plate = PLATE] = FITS[0], counted) {
  const css = getComputedStyle(document.documentElement), rem = parseFloat(css.fontSize);
  const band = standalone ? Math.ceil(parseFloat(css.getPropertyValue('--s6')) / scale) : 0;   // art pixels kept free above everything
  const w = Math.ceil(document.documentElement.clientWidth / scale), phone = w < 180;
  // Rooms are packed in thirds of a desk: a thread's desk is 3, a coordinator's strip is 1.
  const thirds = Math.max(3, Math.floor((3 * w) / Math.ceil((desk * rem) / scale))), front = Math.ceil((plate * rem) / scale);
  const rooms = data.rooms.map((room) => {
    const leads = room.agents.filter((a) => a.team).length, desks = room.agents.length - leads;
    const cols = Math.max(1, Math.min(desks, Math.floor((thirds - leads) / 3)));   // a room left with only its coordinator keeps one empty desk column
    return { ...room, cols, lines: Math.max(1, Math.ceil(desks / cols)), units: 3 * cols + leads };
  });
  let rows = [];
  for (const room of rooms) {
    if (!rows.length || phone || rows.at(-1).units + room.units > thirds) rows.push({ units: 0, rooms: [] });
    rows.at(-1).units += room.units;
    rows.at(-1).rooms.push(room);
  }
  // Rooms stay in name order unless putting the biggest first saves a row.
  const tighter = [];
  for (const room of phone ? [] : [...rooms].sort((a, b) => b.units - a.units)) {
    let row = tighter.find((r) => r.units + room.units <= thirds);
    if (!row) tighter.push(row = { units: 0, rooms: [] });
    row.units += room.units;
    row.rooms.push(room);
  }
  if (!phone && tighter.length < rows.length) {
    for (const row of tighter) row.rooms.sort((a, b) => rooms.indexOf(a) - rooms.indexOf(b));
    rows = tighter.sort((a, b) => rooms.indexOf(a.rooms[0]) - rooms.indexOf(b.rooms[0]));
  }
  const lineH = front + 58;
  for (const row of rows) row.min = wall + front + 8 + lineH * (Math.max(...row.rooms.map((r) => r.lines)) - 1);
  const waiting = queue().length;
  // Questions come before decoration: with a line at the desk, the plant and then the whiteboard make room.
  // Whoever still doesn't fit waits at their own desk.
  let board = Math.ceil((BOARD * rem) / scale);
  const beside = BESIDE * Math.min(waiting, everyone().filter((a) => a.team).length);   // a coordinator may stand with a thread in the line, so the room is kept whether or not one does now
  const from = waiting > 1 || w * scale < 900 ? 44 : 84, call = 40 + Math.ceil((CALL * rem) / scale), free = () => w - board - 8 - from - beside;
  const compactDesk = !phone && waiting > 0 && free() / waiting < call;
  if (compactDesk) board = Math.ceil((SOUND * rem) / scale);
  const calls = phone ? waiting : Math.min(waiting, Math.max(1, Math.floor(free() / call)));
  const note = phone && data.home.length ? Math.ceil((3 * rem) / scale) : 0;   // the "gone home" sign takes a line of its own on a phone
  const callH = phone ? 32 : Math.max(34, Math.ceil((ASK * rem) / scale));   // the front desk grows with the call, waiting or not, so the rooms don't jump
  const lobbyH = phone ? 20 + note + 36 * Math.max(1, waiting) + Math.ceil((7 * rem) / scale) : LOBBY + callH - 34;
  return { scale, w, wall, phone, callH, front, lineH, rows, board, compact: compactDesk, from, calls, note, lobbyH, band, min: (counted ? band : 0) + lobbyH + rows.reduce((sum, r) => sum + r.min, 0) };
}

const phoneBoardOverflows = () => stage.offsetTop + (plan.band + plan.lobbyH - BOARD_INSET) * plan.scale > innerHeight;
function layout() {
  // The roomiest fit, with the largest pixels that leave each row some air, or else its smallest pixels if they fit at all.
  // Nothing fits: the tightest, and the page scrolls. A phone always scrolls, at the smallest roomy pixels.
  const full = () => Math.floor(innerHeight / plan.scale);
  // A home-screen app's band counts first. When it would cost the fit, the fit is chosen as in a browser tab and the band goes, unless the page scrolls anyway.
  let counted;
  for (counted of [true, false]) {
    fit: for (const tier of FITS) {
      let aside = null;   // a fit that leaves a waiting thread without its call: kept while smaller pixels of the tier are tried
      for (const scale of tier[2]) {
        plan = pack(scale, tier, counted);
        if (!(plan.phone ? scale === 3 : plan.min + plan.rows.length * tier[3] <= full())) continue;
        if (plan.phone || plan.calls >= Math.min(2, queue().length)) break fit;
        aside ??= plan;
      }
      if (aside) { plan = aside; break fit; }
      if (plan.phone || plan.min <= full()) break;
    }
    if (!plan.band || plan.phone || plan.min <= full()) break;
  }
  if (!counted && plan.min <= full()) plan.band = 0;
  const { scale, w, front, lineH, rows, lobbyH, phone, band } = plan;
  const scrolls = phone || plan.min > full();
  stage.classList.toggle('scrolls', scrolls);
  if (phone) plan.compact = phoneBoardOverflows();
  const spare = scrolls ? (phone ? 44 : 20) : Math.floor((full() - plan.min) / Math.max(1, rows.length));
  let y = band + (scrolls ? lobbyH : 0);
  const zones = [];
  rows.forEach((row) => {
    const floor = Math.min(Math.round(spare * 0.65), 2 * HELPER.big), wallH = Math.min(HIGH_WALL, plan.wall + spare - floor), h = row.min + spare;
    let x = 0, used = 0;
    for (const room of row.rooms) {
      used += room.units;
      const right = Math.round((w * used) / row.units), width = right - x, slot = (3 * width) / room.units, third = width / room.units;   // not 3 * third: a room without a coordinator keeps the exact desk width
      const deskW = Math.min(Math.floor(slot) - 4, 66), lines = room.lines;
      let d = 0, k = 0;
      // Threads fill the desk grid in order. Each coordinator stands in a strip a third of a desk wide at the right end of the first line.
      const seats = room.agents.map((a) => {
        if (!a.team) { const at = d++; return { x: Math.round(slot * ((at % room.cols) + 0.5)), y: wallH - 1 + Math.floor(at / room.cols) * lineH }; }
        const strip = slot * room.cols + third * k++;
        return { x: keep({ w: width }, Math.round(strip + third / 2)), y: wallH - 1, strip };
      });
      const ground = wallH + front + 7 + (lines - 1) * lineH, most = Math.max(0, ...room.agents.map((a) => a.subagents.length));
      const big = deskW * scale >= 215 && most * HELPER.big <= h - ground;
      const pitch = big ? HELPER.big : HELPER.mini;
      // Only the last line of desks has open floor in front of it.
      const places = seats.map((s) => (s.y === wallH - 1 + (lines - 1) * lineH ? Math.max(0, Math.floor((h - ground) / pitch)) : 0));
      zones.push({ ...room, x, y, w: width, h, wallH, slot, third, deskW, seats, ground, big, pitch, places });
      x = right;
    }
    y += h;
  });
  const last = art.WALLS.length;
  zones.forEach((z, i) => {
    const hash = [...z.project].reduce((sum, c) => (sum * 31 + c.charCodeAt(0)) >>> 0, 7);
    z.wall = hash % last;
    if (i && zones[i - 1].wall === z.wall) z.wall = (z.wall + 1) % last;
    z.look = art.look(hash);   // its own posters and shelf, so rooms are told apart at a glance
  });
  const bottom = scrolls ? y : Math.ceil(innerHeight / scale);
  plan.h = bottom;
  plan.lobby = { x: 0, y: scrolls ? band : y, w, h: scrolls ? lobbyH : bottom - y, wallH: phone ? 12 : zones.length ? 22 : bottom - 60, lobby: true };
  plan.zones = zones;
  plan.low = spare < 34;

  canvas.width = w; canvas.height = plan.h;
  stage.style.height = scrolls ? '' : `${innerHeight}px`;   // the last art pixel may hang over the edge
  canvas.style.width = `${w * scale}px`; canvas.style.height = `${plan.h * scale}px`;
  backdrop.width = w; backdrop.height = plan.h;
  const b = backdrop.getContext('2d');
  art.beam(b, w, band);
  for (const z of [...zones, plan.lobby]) {
    b.save(); b.translate(z.x, z.y); b.beginPath(); b.rect(0, 0, z.w, z.h); b.clip();
    art.shell(b, z.w, z.h, z.wallH, z.lobby ? art.WALLS[4] : art.WALLS[z.wall]);
    if (!z.lobby && z.x) art.post(b, z.h);
    b.restore();
  }
}

/* ---------- The line at the front desk ---------- */

function callSpots() {
  const { lobby, phone, board, from } = plan, line = queue().slice(0, plan.calls), visited = new Set([...visits.values()].map((v) => v.id));
  // A thread its coordinator stands with moves over, so the coordinator fits in front of it.
  const room = (a, spot) => (visited.has(a.id) ? { ...spot, x: spot.x + BESIDE, left: spot.left + BESIDE, width: spot.width - BESIDE } : spot);
  if (phone) return line.map((a, k) => room(a, { x: art.HALF, y: 18 + plan.note + 36 * (k + 1), left: art.HALF * 2, width: lobby.w - art.HALF * 2 - 4 }));
  // The space left after each coordinator's place is shared equally, so a visited thread's call is as wide as the others.
  const slot = Math.min(150, (lobby.w - board - 8 - from - BESIDE * line.filter((a) => visited.has(a.id)).length) / Math.max(1, line.length));
  let at = from;
  return line.map((a) => {
    const start = at + (visited.has(a.id) ? BESIDE : 0);
    at = start + slot;
    return { x: Math.round(start + 17), y: lobby.h - 5, left: Math.round(start + 36), width: Math.floor(slot - 40) };
  });
}

/* ---------- Where a coordinator walks ---------- */

/**
 * A coordinator stands at the thread of its own that has waited longest for you, holding up a question mark.
 * Otherwise it hands a ticket to a thread that just started, or looks in on one whose state just changed, and goes back to its spot.
 */
function direct() {
  const here = new Map(everyone().filter((a) => !a.leaving).map((a) => [a.id, a]));
  for (const lead of here.values()) {
    if (!lead.team) continue;
    const team = lead.team.map((id) => here.get(id)).filter(Boolean), asking = team.filter((t) => t.state === 'Needs you').sort((p, q) => (p.since ?? 0) - (q.since ?? 0))[0];
    const fresh = teamSeen ? team.filter((t) => !teamSeen.has(t.id)) : [];
    const changed = teamSeen ? team.filter((t) => teamSeen.has(t.id) && teamSeen.get(t.id) !== t.state) : [];
    let visit = visits.get(lead.id);
    if (visit && (!here.has(visit.id) || visit.kind === 'ask')) visit = null;   // an answered question ends the wait
    if (asking) visit = { id: asking.id, kind: 'ask' };
    else if (fresh.length) visit = { id: fresh.at(-1).id, kind: 'ticket', left: VISIT };
    else if (changed.length) visit = { id: changed.at(-1).id, kind: 'check', left: VISIT };
    if (visit) visits.set(lead.id, visit); else visits.delete(lead.id);
  }
  for (const id of visits.keys()) if (!here.get(id)?.team) visits.delete(id);
  teamSeen = new Map([...here.values()].filter((a) => a.lead).map((a) => [a.id, a.state]));
}

/** Where a coordinator stands for its visit: beside the thread's chair, on the side toward the middle of the room, or just ahead of it in the line. No spot, in a room too narrow to show both whole. */
function visitSpot(lead, line, spots) {
  const visit = visits.get(lead.id);
  if (!visit) return null;
  for (const z of plan.zones) {
    const i = z.agents.findIndex((a) => a.id === visit.id), k = line.indexOf(z.agents[i]);
    if (i < 0) continue;
    if (k >= 0) return { zone: 'lobby', x: spots[k].x - BESIDE, y: spots[k].y };
    const { x, y } = z.seats[i], beside = keep(z, x + (x < z.w / 2 ? BESIDE : -BESIDE));
    return Math.abs(beside - x) < art.HALF ? null : { zone: z.project, x: beside, y: y + 1 };
  }
  return null;
}

/* ---------- Where everybody belongs, and how they get there ---------- */

function place(id, zone, spot, kind) {
  const goal = { zone, ...spot }, key = `${zone}:${kind}`, actor = actors.get(id);
  if (!actor) return actors.set(id, { ...goal, key, path: [] }).get(id);
  const moved = actor.key !== key;
  actor.key = key;
  if (still.matches || (!moved && kind !== 'call' && !actor.path.length)) Object.assign(actor, goal, { path: [] });
  else if (moved) actor.path = actor.zone !== zone ? [...exit(actor), ...entrance(zone, goal), goal] : [goal];
  else if (actor.path.length) actor.path.splice(-1, 1, goal);   // a refresh or resize keeps the trip going, to the new place
  else if (actor.x !== goal.x || actor.y !== goal.y) actor.path = [goal];
  return actor;
}
/** People leave a room behind the desks through the nearest side, and come in to the lobby from the left. */
function side(zone, x) {
  const z = zone === 'lobby' ? plan.lobby : plan.zones.find((r) => r.project === zone);
  return zone !== 'lobby' && z && x > z.w / 2 ? z.w + 22 : -22;
}
const exit = (actor) => [{ zone: actor.zone, x: side(actor.zone, actor.x), y: actor.y }];
const entrance = (zone, goal) => [{ zone, x: side(zone, goal.x), y: goal.y, jump: true }];

/** A main agent without an actor walks in from the near side, once the page has shown something. */
function arrive(actor, zone, spot) {
  if (!seen || still.matches) return;
  actor.x = side(zone, spot.x); actor.y = spot.y; actor.path = [{ zone, ...spot }];
}

function leave(actor, z, seat) {
  const done = actor.leaving && !actor.path.length;
  if (!actor.leaving) Object.assign(actor, { leaving: true, wave: WAVE, stay: !actor.path.length && actor.zone === z.project, out: side(actor.zone, actor.x) < 0 ? -1 : 1 });
  const out = actor.zone === z.project && actor.out > 0 ? z.w + 22 : -22;
  if (actor.wave > 0 && actor.stay) Object.assign(actor, { x: seat.x, y: seat.y + 4 });   // a resize moves the desk
  actor.path = [{ zone: actor.zone, x: out, y: actor.y }];
  if (done) Object.assign(actor, actor.path.pop());   // already out of sight: a new layout must not bring it back
}

function cast() {
  const alive = new Set(), line = queue().slice(0, plan.calls), spots = callSpots();
  for (const z of plan.zones) z.agents.forEach((a, i) => {
    const k = line.indexOf(a), seat = z.seats[i], before = actors.get(a.id);
    alive.add(a.id);
    if (a.leaving && before) return leave(before, z, seat);
    if (before?.leaving) { Object.assign(before, { leaving: false, wave: 0, key: null }); fades.delete(z.project); }   // it started again: walk back to the seat
    const away = a.team && visitSpot(a, line, spots);
    if (a.team && !away) visits.delete(a.id);   // a thread in a room too narrow for both stays unvisited
    const spot = away ? { x: away.x, y: away.y } : k >= 0 ? { x: spots[k].x, y: spots[k].y } : { x: a.team ? keep(z, seat.x + (before?.stroll ?? 0)) : seat.x, y: seat.y + 4 };
    const kind = away ? `visit:${visits.get(a.id).id}` : k >= 0 ? 'call' : 'seat';
    const actor = place(a.id, away ? away.zone : k >= 0 ? 'lobby' : z.project, spot, kind);
    actor.visit = away ? visits.get(a.id).kind : null;
    if (a.team) actor.pace ??= STROLL;
    if (!before) arrive(actor, actor.zone, spot);
    a.subagents.slice(0, z.places[i]).forEach((h, n) => {
      const id = `${a.id}/${h.id}`, spot = helperSpot(z, i, n), fresh = !actors.has(id) && seen && !still.matches;
      alive.add(id);
      if (actors.get(id)?.leaving) Object.assign(actors.get(id), { leaving: false, key: null });   // listed again: walk back from where it is
      const actor = place(id, z.project, spot, 'help');
      Object.assign(actor, { helper: h, foreign: art.isRobot(a.family) !== art.isRobot(h.family), big: z.big });
      if (fresh) { actor.x = side(z.project, spot.x); actor.path = [{ zone: z.project, ...spot }]; }
    });
  });
  for (const [id, actor] of actors) {
    if (alive.has(id)) continue;
    if (actor.foreign) actors.delete(id);
    else if (!actor.leaving) {
      if (actor.helper && !still.matches && plan.zones.some((z) => z.project === actor.zone)) Object.assign(actor, { leaving: true, path: exit(actor) });
      else actors.delete(id);
    }
  }
}
const helperSpot = (z, i, n) => ({ x: Math.round(z.seats[i].x - z.deskW / 2 + (z.big ? 14 : 8)), y: z.ground + (n + 1) * z.pitch - 2 });

/** True when the leaver is gone, out of its room and out of the page when it was the last one. The last agent of a room waits while the lights go out. */
function goneNow(id, dt) {
  const room = data.rooms.find((r) => r.agents.some((a) => a.id === id)), dark = (fades.get(room?.project) ?? 0) + dt / DARK;
  if (room?.agents.length === 1 && dark < 1 && !still.matches) { fades.set(room.project, dark); return false; }
  actors.delete(id);
  if (!room) return true;
  room.agents = room.agents.filter((a) => a.id !== id);
  fades.delete(room.project);
  if (!room.agents.length) data.rooms = data.rooms.filter((r) => r !== room);
  if (panel.open && openId === id && shown?.team) showPanel(id);
  return true;
}

function advance(dt) {
  let changed = false, back = false;
  for (const [id, actor] of actors) {
    if (still.matches && actor.leaving && !actor.helper) Object.assign(actor, { wave: 0, path: [] });   // Reduce Motion: no wave, no walk, no dark
    if (actor.wave > 0) { actor.wave -= dt; continue; }
    let left = WALK * dt;
    while (actor.path.length && left > 0) {
      const to = actor.path[0], dx = to.x - actor.x, dy = to.y - actor.y, d = Math.hypot(dx, dy);
      if (to.jump || d <= left) { actor.x = to.x; actor.y = to.y; actor.zone = to.zone; actor.path.shift(); if (!to.jump) left -= d; }
      else { actor.x += (dx / d) * left; actor.y += (dy / d) * left; left = 0; }
    }
    if (actor.leaving && !actor.path.length) { if (actor.helper) actors.delete(id); else changed = goneNow(id, dt) || changed; }
    if (actor.pace !== undefined && !actor.visit && !actor.leaving && !actor.path.length && (actor.pace -= dt) <= 0) stroll(id, actor);
    const visit = actor.visit && !actor.path.length && visits.get(id);
    if (visit?.left !== undefined && (visit.left -= dt) <= 0) { visits.delete(id); back = true; }   // its stay is over: back to its spot
  }
  if (changed) render();
  else if (back) { cast(); labels(); }
  for (const node of stage.querySelectorAll('[data-for]')) node.classList.toggle('walking', !!actors.get(node.dataset.for)?.path.length);
}

/* ---------- Labels over the drawing ---------- */

function plateFor(a) {
  if (!nodes.has(a.id)) { const b = el('button', 'plate'); b.type = 'button'; b.dataset.open = a.id; nodes.set(a.id, b); }
  const node = nodes.get(a.id);
  node.className = a.team ? 'tag' : `plate ${stateClass(a)}`;
  if (a.team) node.replaceChildren(el('span', 'hidden', `${a.name}, `), el('span', 'clip', a.model), el('span', 'hidden', `, ${a.state}, ${plural(a.team.length, 'thread')}`));
  else node.replaceChildren(el('span', 'name', a.name), el('span', 'line', modelMark(a), effortMark(a.effort)), el('span', 'line brief', stateLine(a), stepsMark(a.progress)));
  return node;
}

function labels() {
  const { scale: s, low } = plan, focused = document.activeElement?.dataset?.open, here = new Set(everyone().map((a) => a.id));
  for (const id of nodes.keys()) if (!here.has(id)) nodes.delete(id);
  $('.rooms').replaceChildren(...plan.zones.map((z) => {
    const tight = plan.wall < FITS[0][1];   // a lowered wall: the name goes up to the lights and bubbles keep to one line
    const sign = put(el('h2', tight || z.w * s < 260 ? 'sign tight' : 'sign', z.project), z, z.w / 2, tight ? 2 : low ? 6 : 13);
    sign.style.maxWidth = `${z.w * s - 24}px`;
    const list = el('ul');
    z.agents.forEach((a, i) => {
      const seat = z.seats[i], edge = seat.x - z.deskW / 2, item = el('li', '', a.team ? put(plateFor(a), z, seat.strip + 1, seat.y + 5, z.third - 2) : put(plateFor(a), z, edge + 2, seat.y + 5, z.deskW - 4, plan.front));
      const visit = visits.get(a.id), thread = visit && everyone().find((t) => t.id === visit.id), stand = thread && actors.get(a.id);
      if (visit?.kind === 'ask' && stand?.visit) {   // the coordinator holds up a question mark beside the thread that waits for you
        const where = stand.path.at(-1) ?? stand, zone = where.zone === 'lobby' ? plan.lobby : plan.zones.find((r) => r.project === where.zone);
        const ask = put(el('p', stand.path.length ? 'bubble ask walking' : 'bubble ask', '?', el('span', 'hidden', ` ${thread.name} needs you`)), zone, where.x, where.y - art.height(look(a)) - (low ? 8 : 10));
        ask.dataset.for = a.id;
        item.append(ask);
      } else if (!a.team && (a.state === 'Working' || a.state === 'Waiting') && a.activity && !stand?.visit) {
        const bubble = put(el('p', tight ? 'bubble one' : 'bubble', el('span', 'clip', a.activity)), z, seat.x, seat.y - art.height(look(a)) - (low ? 2 : 4));
        bubble.style.maxWidth = `${z.slot * s - 12}px`;
        bubble.dataset.for = a.id;
        item.append(bubble);
      }
      a.subagents.slice(0, z.places[i]).forEach((h, n) => {
        const spot = helperSpot(z, i, n), gap = z.big ? 17 : 9;
        const label = art.isRobot(h.family) ? familyLabel(h.family) : h.model.split(' ')[0];
        const card = put(el('div', 'helper', el('b', '', h.name), el('span', 'line', label, effortMark(h.effort))), z, spot.x + gap, spot.y - (z.big ? 18 : 13));
        card.style.maxWidth = `${(edge + z.deskW - spot.x - gap) * s}px`;
        card.dataset.for = `${a.id}/${h.id}`;
        item.append(card);
      });
      const hidden = a.subagents.length - z.places[i];
      if (hidden > 0) item.append(put(el('span', 'more', z.places[i] ? `+${hidden} more` : plural(hidden, 'helper')), z, edge + z.deskW, seat.y));
      list.append(item);
    });
    return el('section', '', sign, list);
  }));
  // A helper's card too narrow for its model and effort drops the small bars, and then puts the effort under the model.
  for (const card of document.querySelectorAll('.rooms .helper')) {
    const line = card.querySelector('.line'), cut = () => line.scrollWidth > line.clientWidth;
    if (cut()) card.classList.add('slim');
    if (cut()) card.classList.add('stack');
  }
  // A bubble that would reach above its room, or up to its room's sign with the sign's ring and shadow, keeps to one line, and is left out when that is not enough; its words stay for screen readers.
  // Offsets leave out the transforms: a bubble hangs above its point, a sign is centered on it.
  document.querySelectorAll('.rooms > section').forEach((room, i) => {
    const sign = room.querySelector('.sign'), left = sign.offsetLeft - sign.offsetWidth / 2 - 3, right = left + sign.offsetWidth + 6, bottom = sign.offsetTop + sign.offsetHeight + 7;
    for (const bubble of room.querySelectorAll('.bubble:not(.ask)')) {
      const meets = () => bubble.offsetTop - bubble.offsetHeight < (bubble.offsetLeft - bubble.offsetWidth / 2 < right && bubble.offsetLeft + bubble.offsetWidth / 2 > left ? bottom : plan.zones[i].y * s);
      if (meets()) bubble.classList.add('one');
      if (meets()) bubble.className = 'hidden';
    }
  });

  const line = queue().slice(0, plan.calls), more = queue().length - line.length, spots = callSpots(), { lobby, phone, board, from, compact } = plan;
  if (line.length) $('.queue').replaceChildren(...line.map((a, k) => {
    const { left, width } = spots[k], h = plan.callH;
    const call = put(el('button', 'call', el('b', '', a.name), el('span', 'clip', a.activity)), lobby, left, phone ? spots[k].y - 31 : lobby.h - 7 - h, width, h);
    call.type = 'button'; call.dataset.open = a.id; call.dataset.for = a.id;
    return call;
  }), more ? put(el('span', 'more', `+${more} waiting at their desks`), lobby, lobby.w - board - 8, 9) : '');
  else {
    const staying = everyone().filter((a) => !a.leaving && !a.team);   // someone on the way out is already gone from the front desk, and a coordinator is no agent
    const tally = (state) => staying.filter((a) => a.state === state).length, helpers = staying.reduce((n, a) => n + a.subagents.length, 0);
    const done = staying.filter((a) => a.done).length;
    const words = [`${tally('Working')} working`, tally('Waiting') ? `${tally('Waiting')} waiting` : '', done ? `${done} done` : '', tally('Idle') - done || !done ? `${tally('Idle') - done} idle` : '', helpers ? plural(helpers, 'helper') : ''].filter(Boolean).join(', ');
    const [title, body] = staying.length ? ['Nobody needs you', words]
      : data.home.length ? ['Everyone went home', 'They walk back in when they start working.']
      : [seen ? 'The studio is empty' : 'Opening the studio…', seen ? 'Start Claude Code on your computer and its room opens here.' : ''];
    $('.queue').replaceChildren(put(el('div', 'quiet', el('b', '', title), body), lobby, phone ? 6 : from + 4, (phone ? 16 : lobby.h - 36) + plan.note));
    $('.quiet').style.maxWidth = `${(phone ? lobby.w - 12 : lobby.w - board - from - 8) * s}px`;
  }
  const note = $('.gone');
  note.hidden = !data.home.length;
  note.textContent = `${data.home.length} gone home`;
  put(note, lobby, 4, 4);
  note.style.maxWidth = `${(phone ? lobby.w - 8 : from - 8) * s}px`;
  if (phone && compact) note.style.maxWidth = `calc(${note.style.maxWidth} - var(--sound-width) - var(--s3))`;
  const corner = $('.corner');
  corner.classList.toggle('compact', compact);
  if (compact) put(corner, lobby, phone ? BOARD_INSET : lobby.w - board, BOARD_INSET,
    phone ? lobby.w - 2 * BOARD_INSET : board - BOARD_INSET, lobby.h - 2 * BOARD_INSET);
  else if (phone) put(corner, lobby, 4, lobby.h - BOARD_INSET - 30, lobby.w - 8, 30);
  else put(corner, lobby, lobby.w - board, lobby.h - 42, board - 4, 36);
  if (focused && document.activeElement?.dataset?.open !== focused) stage.querySelector(`[data-open="${CSS.escape(focused)}"]`)?.focus({ preventScroll: true });
}

function meter(label, used) {
  const row = el('span', `row bar${used >= 80 ? ' high' : ''}`, el('span', 'to', label), el('span', 'time', `${used}%`));
  row.style.setProperty('--fill', `${Math.max(2, used)}%`);
  return row;
}

function whiteboard() {
  const t = data.today, board = $('.board'), top = t?.projects?.[0]?.seconds, tokens = data.tokens?.total, limits = data.plan ?? {};
  const said = [t?.seconds ? `${worked(t.seconds)} worked` : 'no work yet', tokens ? `${count(tokens)} tokens` : '',
    ...Object.entries(limits).map(([k, v]) => `${v.used}% of the ${PLAN[k].toLowerCase()} used`)].filter(Boolean).join(', ');
  board.setAttribute('aria-label', `Today, ${said}. Opens the list for the day.`);
  if (plan.compact) {
    board.replaceChildren(el('b', '', 'Today'));
    return;
  }
  board.replaceChildren(el('span', 'row head', el('b', '', 'Today'), t?.seconds ? el('b', 'time', worked(t.seconds)) : ''),
    tokens ? el('span', 'row', el('span', 'to', 'Tokens'), el('span', 'time', count(tokens))) : '',
    ...Object.entries(limits).map(([k, v]) => meter(k === 'hours' ? 'Plan, 5 hours' : 'Plan, week', v.used)),
    ...(t?.seconds ? t.projects.map((p) => {
      const row = el('span', 'row bar', el('span', 'to', p.project), el('span', 'time', worked(p.seconds)));
      row.style.setProperty('--fill', `${Math.max(4, Math.round((100 * p.seconds) / top))}%`);
      return row;
    }) : [el('span', 'row', 'No work yet')]));
  // Only whole rows: the ones that do not fit are left out.
  while (board.lastChild !== board.firstChild && board.scrollHeight > board.clientHeight) board.lastChild.remove();
}

/* ---------- Drawing ---------- */

function furnish(z, t, evening) {
  const { w, wallH } = z, high = wallH >= 84, y = high ? 17 : 13, h = high ? 27 : 18, at = (f) => Math.round(w * f);
  const look = z.look ?? art.look(0);
  if (w > 250) {
    art.poster(ctx, at(0.035), y + 2, look.posters[0]); art.windowFrame(ctx, at(0.13), y, 36, h, evening, t, look.curtain);
    if (high) art.shelf(ctx, at(0.3), 36, 30, look.shelf);
    art.clock(ctx, at(0.655), y + 7, new Date()); art.windowFrame(ctx, at(0.73), y, 36, h, evening, t + 20, look.curtain); art.poster(ctx, at(0.91), y + 2, look.posters[1]);
  } else if (w > 150) { art.windowFrame(ctx, at(0.06), y, 28, h, evening, t, look.curtain); art.windowFrame(ctx, at(0.94) - 28, y, 28, h, evening, t + 20, look.curtain); }
  else if (w > 85) { art.windowFrame(ctx, 8, y, 18, h, evening, t, look.curtain); art.clock(ctx, w - 12, y + 8, new Date()); }
  else if (high) art.windowFrame(ctx, Math.round(w / 2) - 10, 30, 20, 18, evening, t, look.curtain);
  art.stringLights(ctx, w, t, evening);
}

function drawRoom(z, t, flip, evening, lights) {
  const from = lights.length;
  furnish(z, t, evening);
  const inside = [...actors].filter(([, actor]) => actor.zone === z.project);
  // Anyone walking at desk height passes behind the desks.
  for (const [id, actor] of inside) {
    if (actor.path.length && !actor.helper && !atDesk(actor)) walker(actor, look(everyone().find((a) => a.id === id)), flip);
    else if (actor.visit && !actor.path.length) visitor(actor, look(everyone().find((a) => a.id === id)));
  }
  const order = z.agents.map((_, i) => i).sort((p, q) => !z.agents[p].team - !z.agents[q].team);   // a coordinator first, so a thread is drawn over it
  order.forEach((i) => {
    const a = z.agents[i], s = z.seats[i], actor = actors.get(a.id), seated = !a.leaving && !actor.visit && actor.zone === z.project && !actor.path.length, busy = seated && a.state === 'Working';
    if (a.team) {   // a coordinator has no desk: it stands in its strip, its name tag at its feet
      if (seated) { art.drawMascot(ctx, actor.x, s.y + 3, look(a), 'stand', 0, (t + i * 1.7) % 4.3 < 0.15); art.clipboard(ctx, actor.x - 17, s.y - 14); }
      else if (atDesk(actor)) art.drawMascot(ctx, s.x, s.y + 3, look(a), 'wave', flip(3));
      return;
    }
    const laptop = !(a.leaving && actor.wave <= 0);   // it takes the laptop when it starts walking
    art.chair(ctx, s.x, s.y + 2);
    const asleep = a.state === 'Idle' && !a.done;
    if (seated) art.drawMascot(ctx, s.x, s.y + 3, a.family, asleep ? 'sleep' : 'sit', flip(0.7, i), (t + i * 1.7) % 4.3 < 0.15);
    else if (atDesk(actor)) art.drawMascot(ctx, s.x, s.y + 3, a.family, 'wave', flip(3));   // in front of its chair, not behind it
    art.desk(ctx, s.x - z.deskW / 2, s.y, z.deskW, plan.front);
    if (laptop) art.laptop(ctx, s.x, s.y + 1, busy, flip(2, i), seated && a.trouble);
    if (laptop && seated && a.trouble) art.smoke(ctx, s.x + 6, s.y - 5, t + i);
    if (seated && a.done) art.flag(ctx, s.x + 11, s.y + 1, flip(1.5, i));
    if (busy) art.hands(ctx, s.x, s.y + 1, a.family, flip(5, i));
    const extra = a.subagents[z.places[i]];
    if (extra) art.drawMini(ctx, s.x - z.deskW / 2 + 7, s.y + 3, extra.family, 'stand', flip(2));
    else if (a.pulls?.length && z.deskW > 44) art.trophy(ctx, Math.round(s.x - z.deskW / 2 + 5), s.y + 1, a.pulls.length);
    if (z.deskW > 50) {
      if (a.context != null) art.mug(ctx, Math.round(s.x + z.deskW / 2 - 9), s.y + 1, 1 - a.context, busy ? t : null);
      else art.deskThing(ctx, Math.round(s.x + z.deskW / 2 - 9), s.y + 1, 1 + (i % 3), t);
    }
    if (seated && asleep) art.sleepZ(ctx, s.x + 14, s.y - 18, t);
    if (laptop) lights.push([z.x + s.x, z.y + s.y - 4, 34, art.LIGHT.screen, busy ? 1 : 0.45]);
    if (a.state === 'Needs you') lights.push([z.x + s.x, z.y + s.y - 8, 26, art.LIGHT.call, 0.8]);
  });
  for (const [, actor] of inside.filter(([, p]) => p.helper).sort((p, q) => p[1].y - q[1].y)) {
    const { x, y, helper, big } = actor, walking = actor.path.length > 0;
    if (!big) art.drawMini(ctx, x, y, helper.family, walking ? 'walk' : 'stand', flip(walking ? 6 : 2));
    else if (walking) art.drawMascot(ctx, x, y, helper.family, 'walk', flip(6));
    else {
      art.drawMascot(ctx, x, y - 6, helper.family, 'sit', flip(0.9));
      art.stool(ctx, x, y); art.laptop(ctx, x, y - 8, true, flip(3)); art.hands(ctx, x, y - 8, helper.family, flip(6));
    }
    lights.push([z.x + x, z.y + y - 8, big ? 28 : 16, art.LIGHT.screen, 1]);
  }
  if (!evening && z.wallH >= 84) for (const f of z.w > 150 ? [0.1, 0.72] : [0.15]) art.sunbeam(ctx, Math.round(z.w * f), Math.min(34, z.w * 0.2), z.wallH, z.h - z.wallH);
  const dark = fades.get(z.project) ?? 0;
  if (dark) art.lightsOff(ctx, z.w, z.h, dark);
  for (let i = from; i < lights.length; i++) lights[i][4] *= 1 - dark;   // every light of the room dims with it
}

const atDesk = (actor) => actor.leaving && actor.stay && actor.wave > 0;

/** Between visits a coordinator paces to one side of its spot and back while its threads work. */
function stroll(id, actor) {
  actor.pace = STROLL;
  const z = plan.zones.find((r) => r.project === actor.zone), i = z?.agents.findIndex((a) => a.id === id) ?? -1;
  if (i < 0 || z.agents[i].state !== 'Waiting' || still.matches) return;
  const reach = PACE, seat = z.seats[i].x;
  actor.side = actor.side === 1 ? -1 : 1;   // the side it walks to next; the offset from the seat can be 0 at an end of the room
  const x = keep(z, seat + actor.side * reach);
  if (Math.round(x) === Math.round(actor.x)) return;
  actor.stroll = x - seat;
  actor.path = [{ zone: z.project, x, y: actor.y }];
}

/** Keeps a mascot, with its clipboard, inside its room. */
const keep = (z, x) => Math.max(art.HALF, Math.min(z.w - art.HALF, x));

/** A coordinator on a visit: it holds up a ticket for a new thread, and its clipboard otherwise. */
function visitor(actor, family) {
  const { x, y } = actor;
  if (actor.visit === 'ticket') { art.drawMascot(ctx, x, y, family, 'wave', 0); art.ticket(ctx, x + 10, y - 27); }
  else { art.drawMascot(ctx, x, y, family, 'stand', 0); art.clipboard(ctx, x - 17, y - 17); }
}

/** Someone who waves goodbye stands still; everyone else on the move walks. */
function walker(actor, family, flip) {
  const waving = actor.wave > 0;
  art.drawMascot(ctx, actor.x, actor.y, family, waving ? 'wave' : 'walk', flip(waving ? 3 : 6));
}

function drawLobby(t, flip, evening, lights) {
  const z = plan.lobby, visiting = [...actors].filter(([, a]) => a.zone === 'lobby' && a.visit), waiting = [...actors].filter(([, a]) => a.zone === 'lobby' && !a.visit), ringing = waiting.some(([, a]) => !a.path.length && !a.leaving);
  const bell = plan.from - 36;
  if (!plan.phone) {
    if (!plan.zones.length) furnish(z, t, evening);
    art.rug(ctx, plan.from - 4, z.h - 15, Math.max(60, z.w - plan.board - plan.from - 8), 14);
    if (bell > 30) art.plant(ctx, 13, z.h - 5, t);
    art.frontDesk(ctx, Math.max(19, bell), z.h - 6, ringing && t % 2 < 0.5 && flip(8));
  }
  for (const [id, actor] of visiting) {
    const family = look(everyone().find((a) => a.id === id));
    if (actor.path.length) walker(actor, family, flip); else visitor(actor, family);
  }
  for (const [id, actor] of waiting) {
    const family = look(everyone().find((a) => a.id === id));
    if (actor.path.length) walker(actor, family, flip); else art.drawMascot(ctx, actor.x, actor.y, family, 'wave', flip(3));
  }
  lights.push([z.x + (plan.phone ? 20 : bell), z.y + z.h - 20, 50, ringing ? art.LIGHT.call : art.LIGHT.lamp, 1]);
  if (ringing) {
    const r = 40 + 2 * flip(1);
    for (const [, a] of waiting) if (!a.path.length && !a.leaving) { lights.push([a.x, z.y + a.y - 14, r, art.LIGHT.call, 1]); if (!evening) art.glow(ctx, a.x, a.y - 14, r, art.LIGHT.amber, 0.28, 'screen'); }
  }
}

function draw(now) {
  const t = still.matches ? 0 : now, flip = (speed, shift = 0) => Math.floor(t * speed + shift) % 2, evening = isEvening(), lights = [];
  ctx.drawImage(backdrop, 0, 0);
  for (const z of [...plan.zones, plan.lobby]) {
    ctx.save(); ctx.translate(z.x, z.y); ctx.beginPath(); ctx.rect(0, 0, z.w, z.h); ctx.clip();
    if (z.lobby) drawLobby(t, flip, evening, lights); else drawRoom(z, t, flip, evening, lights);
    ctx.restore();
  }
  if (!evening) return;
  const lit = (z) => 1 - (fades.get(z.project) ?? 0);
  for (const z of plan.zones) for (let x = 16; x < z.w; x += 32) lights.push([z.x + x, z.y + 12, 26, art.LIGHT.string, 0.8 * lit(z)]);
  art.dusk(ctx, plan.w, plan.h, lights, isNight() ? art.LIGHT.night : art.LIGHT.evening);
  for (const z of plan.zones) for (const x of art.bulbSpots(z.w)) art.glow(ctx, z.x + x, z.y + 11, 5, art.LIGHT.bulb, 0.4 * lit(z), 'screen');
}

function loop(now) {
  if (now - last >= 1000 / FPS) {
    const dt = Math.min((now - last) / 1000, 0.25);
    last = now;
    document.documentElement.classList.toggle('evening', isEvening());
    if (plan) { advance(dt); draw(now / 1000); }
  }
  requestAnimationFrame(loop);   // browsers pause this while the page is hidden
}

/* ---------- Sound ---------- */

const ICONS = { on: 'M2 5h3v6H2zM5 4h2v8H5zM7 2h2v12H7zM11 6h1v4h-1zM13 4h1v8h-1z', off: 'M2 5h3v6H2zM5 4h2v8H5zM7 2h2v12H7zM11 6h1v1h1v1h1v1h-1v1h-1v-1h1V8h-1zM11 9h1v1h-1zM13 6h1v1h-1zM13 9h1v1h-1z' };
let audio = null, muted = localStorage.getItem('muted') === 'yes', waitingBefore = null, doneBefore = null;
const FINISHED = [[783.99, 0], [659.25, 0.12], [523.25, 0.24]];

function soundButton() {
  const ready = audio?.state === 'running', [icon, words] = muted ? ['off', 'Muted'] : ready ? ['on', 'Sound on'] : ['off', 'Tap for sound'];
  const button = $('.sound');
  button.innerHTML = `<svg viewBox="0 0 16 16" shape-rendering="crispEdges" aria-hidden="true"><path d="${ICONS[icon]}"/></svg>`;
  button.append(words);
  button.classList.toggle('ask', !muted && !ready);
}
/** Browsers only allow sound after a tap, so the first tap anywhere wakes it up. */
async function wakeSound() {
  if (muted || audio?.state === 'running') return;
  audio ??= new AudioContext();
  audio.onstatechange = soundButton;
  await audio.resume().catch(() => {});
  soundButton();
}
/** Two notes up for a question, three down for an agent that finished. */
function chime(notes = [[659.25, 0], [987.77, 0.14]]) {
  if (muted || audio?.state !== 'running') return;
  notes.forEach(([pitch, delay]) => {
    const note = audio.createOscillator(), volume = audio.createGain(), at = audio.currentTime + delay;
    note.type = 'square'; note.frequency.value = pitch;
    volume.gain.setValueAtTime(0.07, at); volume.gain.exponentialRampToValueAtTime(0.0001, at + 0.32);
    note.connect(volume).connect(audio.destination); note.start(at); note.stop(at + 0.34);
  });
}
$('.sound').onclick = async () => {
  if (audio?.state === 'running' || muted) { muted = !muted; localStorage.setItem('muted', muted ? 'yes' : 'no'); }
  await wakeSound();
  soundButton();
  chime();
};
addEventListener('pointerup', (e) => { if (!e.target.closest?.('.sound')) wakeSound(); });

/* ---------- TV mode: on a big screen far away, the studio leans in to whoever just asked or finished ---------- */

const TV = new URLSearchParams(location.search).has('tv'), CLOSE_UP = 1.8, HOLD = 8000;
let backOut = 0;
function spotlight(id) {
  const node = stage.querySelector(`.call[data-for="${CSS.escape(id)}"]`) ?? nodes.get(id);
  if (!node?.isConnected || panel.open) return;
  const box = node.getBoundingClientRect(), area = stage.getBoundingClientRect();
  stage.style.transformOrigin = `${box.left + box.width / 2 - area.left}px ${box.top + box.height / 2 - area.top}px`;
  stage.classList.add('close-up');
  stage.style.setProperty('--close-up', CLOSE_UP);
  clearTimeout(backOut);
  backOut = setTimeout(() => stage.classList.remove('close-up'), HOLD);
}

/* ---------- Details panel ---------- */

let openId = null, shown = null, opener = null, panelRequest = 0, panelFloor = 0;

async function showPanel(id) {
  const request = ++panelRequest;
  const current = () => request >= panelFloor && openId === id && panel.open;
  if (id.startsWith('#')) {
    panelFloor = request;
    openId = id;
    frame(...LISTS[id]());
    if (!panel.open) panel.showModal();
    return;
  }
  const accepted = (a) => !a.leaving && !missed.has(a.id);
  const row = () => everyone().find((a) => a.id === id && accepted(a)) ?? data.home.find((a) => a.id === id);
  const again = panel.open && openId === id, known = row();
  const retained = known ?? everyone().find((a) => a.id === id);
  const lead = retained?.team ? retained : null;
  openId = id;
  if (lead || (again && !known && shown?.team)) {   // keep the coordinator's link while its tag is still on screen
    panelFloor = request;
    fillLead(shown = lead ?? shown, lead ? '' : 'Its local desks are empty.');
    if (!panel.open) panel.showModal();
    return;
  }
  const repaint = !again || (known && (known.action !== shown?.action || shown?.team));
  if (repaint || !known) panelFloor = request;
  if (!again) shown = retained;
  if (!known) {
    const parent = everyone().find((a) => accepted(a) && a.subagents.some((h) => h.id === id && art.isRobot(a.family) !== art.isRobot(h.family)));
    fillPanel(shown = { name: shown.name, family: shown.family }, parent ? `This agent is helping ${parent.name}.` : 'This agent has closed.');
  } else if (repaint) fillPanel(shown = known);
  if (!panel.open) panel.showModal();
  if (!known) return;
  try {
    const reply = await get(`agent/${encodeURIComponent(id)}.json`);
    if (!current()) return;
    if (reply.status === 404 || (!reply.ok && known.action === 'codex')) {
      panelFloor = request;
      const desk = row();
      if (desk) fillPanel(shown = desk);
      else fillPanel(shown = { name: shown.name, family: shown.family }, 'This agent has closed.');
    } else if (reply.ok) {
      const full = await reply.json();
      if (!current()) return;
      // A newer room refresh may have moved helpers while the body was loading.
      const latest = row();
      if (!latest || latest.action !== known.action || full.id !== id || full.action !== latest.action) return;
      panelFloor = request;
      full.subagents = latest.subagents;
      fillPanel(shown = full);
    }
  } catch {
    if (current() && (repaint || known.action === 'codex')) {
      panelFloor = request;
      fillPanel(shown = row() ?? known, repaint ? "Can't reach your computer, so the details are missing." : '');
    }
  }
}

/** The dialog's one frame: a close button, then whatever the list or the agent puts in it. */
function frame(...parts) {
  const close = el('button', 'close', 'Close');
  close.type = 'button'; close.onclick = () => panel.close();
  swap(el('div', 'inside', close, ...parts), close);
}
const heading = (text) => Object.assign(el('h2', '', text), { id: 'panel-name' });

function panelAction(a, note) {
  if (a.action === 'claude') {
    if (a.link === null && !a.team && !note) {
      return [el('p', 'note', 'Remote Control is off for this session, so it can only be opened on your computer.')];
    }
    const route = /^https:\/\/claude\.ai\/code(?:\/(?:session_[A-Za-z0-9_-]+|project\/chan_[A-Za-z0-9_-]+))?$/;
    if (typeof a.link !== 'string' || a.link !== a.link.trim() || !route.test(a.link)) return [];
    const open = el('a', 'open', 'Open in Claude');
    open.href = a.link;
    open.target = '_blank';
    open.rel = 'noopener';
    return [open];
  }
  const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
  if (a.action !== 'codex' || typeof a.id !== 'string' || a.id.length !== 36 ||
      !uuid.test(a.id) || a.link !== `codex://threads/${a.id}`) return [];
  const open = el('a', 'open', 'Open in Codex');
  open.href = a.link;
  open.rel = 'noreferrer noopener';
  return [open, el('p', 'note', 'Opens in ChatGPT desktop on this device. If nothing opens, find this thread in Codex on the original computer.')];
}

function fillPanel(a, note) {
  const portrait = art.mascot(a.family ?? 'unknown', a.state === 'Needs you' ? 'wave' : a.state === 'Idle' ? 'sleep' : 'stand'), face = document.createElement('canvas');
  face.width = portrait.width; face.height = portrait.height; face.getContext('2d').drawImage(portrait, 0, 0); face.setAttribute('aria-hidden', 'true');
  const project = projectOf(a.id), parts = [el('div', 'who', face, el('div', '', heading(a.name), project ? el('p', '', project) : ''))];
  if (note) parts.push(el('p', 'asking', note));
  if (a.state) {
    const said = a.message?.replace(/\*\*|`|^#+ /gm, '').trim();
    parts.push(el('div', `facts ${stateClass(a)}`, stateLine(a), el('span', '', displayModel(a.family, a.model)), effortMark(a.effort), stepsMark(a.progress),
      a.context != null ? el('span', '', `Context ${percent(a.context)} full`) : ''));
    if (a.state === 'Needs you') parts.push(el('p', 'asking', a.activity));
    if (a.done) parts.push(el('p', 'note', said ? 'It finished its turn. Its last message is below.' : 'It finished its turn.'));
    if (a.trouble) parts.push(el('p', 'asking', 'The last test or build it ran failed.'));
    parts.push(...panelAction(a, note));
    const lead = a.lead && everyone().find((x) => x.id === a.lead);
    if (lead) parts.push(el('section', '', el('h3', '', 'Started by'), el('ul', '', pick(lead, 'Runs in the cloud'))));
    if (a.pulls?.length) parts.push(el('section', '', el('h3', '', 'Pull requests it opened'), el('ul', '', ...a.pulls.map((link) => {
      const to = el('a', 'to', prName(link));
      to.href = link; to.target = '_blank'; to.rel = 'noopener noreferrer';
      return el('li', '', to);
    }))));
    if (a.subagents?.length) parts.push(el('section', '', el('h3', '', 'Helpers'), el('ul', '', ...a.subagents.map((h) => el('li', '', el('div', '', h.name), el('span', 'line', displayModel(h.family, h.model), effortMark(h.effort)))))));
    if (said) {
      parts.push(el('section', '', el('h3', '', 'Last message'), el('p', 'said', a.message.length >= 600 ? `${said}…` : said)));
    }
    if (a.steps?.length) parts.push(el('section', '', el('h3', '', 'Recent steps'), el('ol', '', ...a.steps.map((step) => el('li', '', step)))));
  }
  frame(...parts);
}

/** A row in the dialog that opens another agent's details. */
function pick(a, sub) {
  const row = el('button', 'pick', el('b', 'to', a.name), el('span', 'sub', sub));
  row.type = 'button'; row.dataset.open = a.id;
  return el('li', '', row);
}

/** A Claude project's coordinator: where it runs, and the threads it started on this computer. */
function fillLead(a, note) {
  const portrait = art.mascot(look(a), 'stand'), face = document.createElement('canvas');
  face.width = portrait.width; face.height = portrait.height; face.getContext('2d').drawImage(portrait, 0, 0); face.setAttribute('aria-hidden', 'true');
  const project = projectOf(a.id), parts = [el('div', 'who', face, el('div', '', heading(a.name), el('p', '', [a.model, project].filter(Boolean).join(' · '))))];
  if (note) parts.push(el('p', 'asking', note));
  if (!note) parts.push(el('div', `facts ${stateClass(a)}`, el('span', 'state', a.activity || a.state)));
  const visit = visits.get(a.id), thread = visit && everyone().find((t) => t.id === visit.id);
  if (thread && !note) parts.push(el('p', 'asking', `${visit.kind === 'ask' ? 'Standing with' : visit.kind === 'ticket' ? 'Handing a ticket to' : 'Looking in on'} ${thread.name}${visit.kind === 'ask' ? ', which needs you' : ''}`));
  parts.push(el('p', 'note', 'It runs in the cloud, so this computer only sees the threads it started here. When there\'s room, it walks over to them, and waits beside one that needs you.'));
  parts.push(...panelAction(a, note));
  const team = a.team.map((id) => everyone().find((x) => x.id === id && !x.leaving) ?? data.home.find((x) => x.id === id)).filter(Boolean);
  if (team.length) parts.push(el('section', '', el('h3', '', 'Its threads'), el('ul', '', ...team.map((t) => pick(t, `${data.home.includes(t) ? 'Gone home' : t.state} · ${projectOf(t.id) ?? ''}`)))));
  frame(...parts);
}

/** Puts new content in the dialog, keeping the scroll place and the focused control. */
function swap(inside, close) {
  const scroll = panel.scrollTop, had = panel.open && panel.contains(document.activeElement) ? document.activeElement : null;
  panel.replaceChildren(inside);
  panel.scrollTop = scroll;
  if (had) (panel.querySelector(`[data-open="${CSS.escape(had.dataset.open ?? '')}"]`) ?? panel.querySelector(`.${had.className.split(' ')[0]}`) ?? close).focus({ preventScroll: true });
}

/** Each list in the dialog: the id of the button that opens it, and its title and rows. */
const LISTS = {
  '#today': () => {
    const t = data.today, parts = [heading('Today')], tokens = data.tokens, limits = Object.entries(data.plan ?? {});
    parts.push(limits.length
      ? el('section', '', el('h3', '', 'Your plan'), el('ul', '', ...limits.map(([k, v]) => el('li', 'line', el('span', 'to', `${PLAN[k]}, ${resets(v.resets)}`), el('span', 'time', `${v.used}% used`)))))
      : el('p', 'note', 'To see how much of your Claude plan is used, turn on the status line. The README says how.'));
    if (tokens?.total) parts.push(el('p', 'note', `${count(tokens.total)} tokens sent and received today, not counting what was reread from the cache.`));
    if (!t?.seconds) return [...parts, el('p', 'note', 'No work yet.')];
    const all = t.projects.flatMap((p) => p.agents.flatMap((a) => a.spans ?? [])), now = data.now ?? Date.now() / 1000;
    const from = Math.min(now - 3600, ...all.map(([start]) => start)), span = Math.max(1, now - from);
    const strip = (spans) => {
      const bar = el('span', 'strip');
      bar.setAttribute('aria-hidden', 'true');
      for (const [start, end] of spans ?? []) {
        const piece = el('i');
        piece.style.left = `${(100 * (start - from)) / span}%`; piece.style.width = `${Math.max(0.6, (100 * (end - start)) / span)}%`;
        bar.append(piece);
      }
      return bar;
    };
    parts.push(el('p', 'total', worked(t.seconds)), el('p', 'note', 'All agents added together'),
      el('p', 'line note', el('span', '', `From ${clockTime(from)}`), el('span', '', 'to now')));
    for (const p of t.projects) {
      const used = tokens?.projects?.find((x) => x.project === p.project)?.tokens;
      parts.push(el('section', '', el('h3', 'line', el('span', 'to', p.project), el('span', 'time', used ? `${count(used)} tokens · ${worked(p.seconds)}` : worked(p.seconds))),
        el('ul', '', ...p.agents.map((a) => el('li', 'day', el('span', 'line', el('span', 'to', `${a.name} · ${familyLabel(a.family)}`), el('span', 'time', worked(a.seconds))), strip(a.spans))))));
    }
    return parts;
  },
  '#home': () => [heading('Gone home'), data.home.length
    ? el('ul', '', ...data.home.map((a) => {
      const row = el('button', 'pick', el('b', 'to', a.name), el('span', 'time', `idle ${ago(a.since)}`), el('span', 'sub', `${a.project} · ${displayModel(a.family, a.model)}`));
      row.type = 'button'; row.dataset.open = a.id;
      return el('li', '', row);
    }))
    : el('p', 'note', 'Everyone is back.')],
};

document.addEventListener('click', (e) => {
  const target = e.target.closest('[data-open]');
  if (!target) return;
  if (!panel.open) opener = target.dataset.open;   // focus goes back here, even after the list led to an agent
  showPanel(target.dataset.open);
});
panel.addEventListener('click', (e) => { if (e.target === panel) panel.close(); });
panel.addEventListener('close', () => {
  panelFloor = ++panelRequest;
  openId = null;
  if (opener) stage.querySelector(`[data-open="${CSS.escape(opener)}"]`)?.focus({ preventScroll: true });
  opener = null;
});

/* ---------- Refresh ---------- */

function render() {
  layout();
  cast();
  labels();
  whiteboard();
  draw(last / 1000);   // resizing a canvas clears it, so repaint before the browser shows it
}

/**
 * The next listing, plus a ghost for every agent that just left, kept in its place until its walk ends.
 * A listing can miss a live agent, so one that is in neither list waits for a second miss.
 */
function withLeavers(next) {
  const home = new Set(next.home.map((a) => a.id));
  const rooms = next.rooms.map((r) => ({ ...r, agents: [...r.agents] }));
  const attached = new Set(rooms.flatMap((r) => r.agents.flatMap((a) =>
    a.subagents.filter((h) => art.isRobot(a.family) !== art.isRobot(h.family)).map((h) => h.id))));
  for (const old of data.rooms) for (const a of old.agents) {
    if (attached.has(a.id)) {
      missed.delete(a.id); actors.delete(a.id); fades.delete(old.project);
      continue;
    }
    const inNext = next.rooms.some((r) => r.agents.some((x) => x.id === a.id));
    if (inNext) { missed.delete(a.id); continue; }
    if (still.matches || !actors.has(a.id)) { missed.delete(a.id); continue; }   // nothing to watch: it is simply gone
    const gone = a.leaving || home.has(a.id) || (missed.set(a.id, (missed.get(a.id) ?? 0) + 1).get(a.id) >= 2);
    if (gone) missed.delete(a.id);
    let room = rooms.find((r) => r.project === old.project);
    if (!room) { rooms.push(room = { project: old.project, agents: [] }); rooms.sort((p, q) => (p.project.toLowerCase() < q.project.toLowerCase() ? -1 : 1)); }
    const ghost = a.leaving || !gone
      ? { ...a, subagents: a.subagents.filter((h) => art.isRobot(a.family) === art.isRobot(h.family)) }
      : { ...a, leaving: true, state: home.has(a.id) ? 'Going home' : 'Leaving', activity: '', subagents: [], since: null, progress: null };
    room.agents.splice(Math.min(old.agents.indexOf(a), room.agents.length), 0, ghost);   // its old seat, so a team stays beside its coordinator
  }
  next.rooms = rooms;
  return next;
}

let busy = false, claudeReturning = false;
async function refresh() {
  if (document.hidden || busy) return;
  busy = true;
  try {
    const reply = await get('state.json');
    if (!reply.ok) throw new Error(reply.status);
    const next = await reply.json();
    lost.textContent = next.error ?? '';
    if (next.now) {
      clockSkew = next.now - Date.now() / 1000;
      const pending = next.claudePending === true;
      if (pending) claudeReturning = true;
      const suppressedClaude = new Set(claudeReturning
        ? next.rooms.flatMap((r) => r.agents.filter((a) => !a.team && !art.isRobot(a.family)).map((a) => a.id))
        : []);
      if (!pending && suppressedClaude.size) claudeReturning = false;
      data = withLeavers(next);
      direct();
      const waiting = new Set(queue().map((a) => a.id)), done = new Set(everyone().filter((a) => a.done).map((a) => a.id));
      const asked = waitingBefore ? [...waiting].filter((id) => !waitingBefore.has(id) && !suppressedClaude.has(id)) : [];
      const ended = doneBefore ? [...done].filter((id) => !doneBefore.has(id) && !suppressedClaude.has(id)) : [];
      if (asked.length) chime(); else if (ended.length) chime(FINISHED);
      waitingBefore = waiting; doneBefore = done;
      render();
      if (TV && (asked.length || ended.length)) spotlight(asked[0] ?? ended[0]);
      seen = 'yes';
      labels();
      if (openId) showPanel(openId);
    } else if (plan.phone && plan.compact !== phoneBoardOverflows()) render();
  } catch {
    lost.textContent = "Can't reach your computer. This may be out of date, and will update when it's back.";
    if (plan.phone && plan.compact !== phoneBoardOverflows()) render();
  } finally {
    busy = false;
  }
}

addEventListener('resize', render);
document.addEventListener('visibilitychange', refresh);
setInterval(refresh, REFRESH);
soundButton();
render();
refresh();
requestAnimationFrame(loop);
