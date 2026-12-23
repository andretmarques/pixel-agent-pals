// Pixel art for the studio. Everything is drawn in whole "art pixels" on a low-resolution canvas.

const INK = '#2a1c17', CREAM = '#fff6d8', LEAF = '#4f9450';

export const WALLS = [
  { base: '#8fb09a', dot: '#9dbca7', panel: '#6f9480', line: '#5b7d6b' }, // sage
  { base: '#86a6bd', dot: '#95b3c8', panel: '#66889f', line: '#527188' }, // blue
  { base: '#c99a8e', dot: '#d4a89d', panel: '#a9786d', line: '#8d6056' }, // rose
  { base: '#a79bbd', dot: '#b4a9c8', panel: '#877a9f', line: '#6f6387' }, // lilac
  { base: '#c3ae84', dot: '#cfbb94', panel: '#a18c63', line: '#86734e' }, // sand
  { base: '#79a8a6', dot: '#89b5b3', panel: '#5a8987', line: '#487170' }, // teal
];
const WOOD = { light: '#d59a62', mid: '#b97c48', dark: '#935d34', deep: '#6d4226' };
const FLOOR = ['#b98556', '#b17d4f', '#bf8c5d'];

const COATS = {
  fable: { body: '#7391e6', hi: '#93acf2', lo: '#5472c4', hat: '#2f4488', trim: '#f5c84f' },
  opus: { body: '#e08763', hi: '#f0a282', lo: '#bf6745', hat: '#f7cb55', trim: '#b3322b' },
  sonnet: { body: '#55b8ab', hi: '#7acfc3', lo: '#3b9589', hat: '#a63d5f', trim: '#c9587c' },
  haiku: { body: '#f0bf57', hi: '#fad583', lo: '#cf9932', hat: '#4f9a42', trim: '#7cc267' },
  lead: { body: '#a58fd8', hi: '#bdaae8', lo: '#8470bb', hat: '#cfd6da', trim: '#f5c84f' },
  'codex-astra': { body: '#31406a', hi: '#8aa3c8', lo: '#2a2f5e', hat: '#fff6d8', trim: '#8fe3ff' },
  'codex-sol': { body: '#ffa12e', hi: '#ffd984', lo: '#d19a2c', hat: '#ffd36b', trim: '#d9473a' },
  'codex-terra': { body: '#5fa85c', hi: '#8fd487', lo: '#3f7a41', hat: '#4a8c4b', trim: '#eef2f4' },
  'codex-luna': { body: '#c9587c', hi: '#f08aa0', lo: '#a63d5f', hat: '#f6efcf', trim: '#b9c7ff' },
  codex: { body: '#8fe3ff', hi: '#c9f3ff', lo: '#3f6f8f', hat: '#3f6f8f', trim: '#c9f3ff' },
  unknown: { body: '#a3afaa', hi: '#bac4c0', lo: '#818e88', hat: '#818e88', trim: '#818e88' },
};

const STANDARD = { w: 12, h: 7 };
const SMALL = { w: 8, h: 5 };
const ROBOT = { w: 8, h: 8 };
const BODIES = new Map([
  ['haiku', SMALL],
  ['codex-astra', ROBOT],
  ['codex-sol', ROBOT],
  ['codex-terra', ROBOT],
  ['codex-luna', ROBOT],
  ['codex', ROBOT],
]);
const bodyFor = (family) => BODIES.get(family) ?? STANDARD;

const HATS = {
  fable: ['........AA..', '.......AAA..', '......AAaA..', '.....AAAA...', '....AaAAAA..', '...AAAAAAA..', '.AAAAAAAAAA.'],
  opus: ['.A...AA...A.', '.AA.AAAA.AA.', '.AAAAAAAAAA.', '.AAaAAAAaAA.'],
  sonnet: ['......a.....', '..AAAAAAAAA.', '.AaAAAAAAAAA', 'AAAAAAAAAAAA'],
  haiku: ['.aa....aa...', '..aaA.Aaa...', '....AAA.....', '.....A......'],
  'codex-astra': ['.....A......', '....AAA.....', '..AAAaAAA...', '....AAA.....', '.....A......', '.....a......'],
  'codex-sol': ['..a..a..a...', '....AAA.....', '.a.AAAAA.a..', '....AAA.....', '..a..a..a...', '.....a......'],
  'codex-terra': ['.....a......', '....aaa.....', '...AAAAA....', '...AAAAA....', '..AAAAAAA...', '.....A......'],
  'codex-luna': ['....AAAA....', '...AAA......', '...AA.......', '...AAA......', '....aAAA....', '.....a......'],
  codex: ['.....AA.....', '.....AA.....', '.....A......'],
  lead: ['..AAAAAAAA..', 'AA........AA'],   // the band of a coordinator's headset
};
// Its ear cups and mic, from one column left of the body and its top row.
const HEADSET = ['A............A', 'AA..........AA', 'AA..........AA', '.A............', '..AAa.........'];

function rect(c, x, y, w, h, color) {
  c.fillStyle = color;
  c.fillRect(Math.round(x), Math.round(y), w, h);
}
const noise = (x, y) => { const n = Math.sin(x * 127.1 + y * 311.7) * 43758.5453; return n - Math.floor(n); };

function surface(w, h) {
  const el = document.createElement('canvas');
  el.width = w; el.height = h;
  return el;
}

export const AMBER = 80;   // percent where a dial's arc and its .high mark turn amber
const DIAL_W = 21, ROOT_PX = 16;   // a dial's art pixels across, and the default root size, where one art pixel is one CSS pixel
// face, arc, amber part, needle and marks, for a reading that is out of date: dimmer than the live dial, yet 1.5:1 or more against the board by day and evening, with the arc 3:1 or more against the face.
// The label beside it takes its own colour, --board-ink-old in studio.css.
const OLD_DIAL = ['#9aa6a1', '#2f3a36', '#54503f', '#1d2522'];
export function limitDial(used, old = false) {
  const dial = surface(DIAL_W, 11), c = dial.getContext('2d');
  const [face, arc, high, ink] = old ? OLD_DIAL : [CREAM, LEAF, LIGHT.bulb, INK];   // inside, because LIGHT is declared further down
  // px is a deliberate exception to the rem rule: each art pixel must be a whole number of CSS pixels, which no rem value can give.
  // The width steps with the text in whole pixels per art pixel (at least one), so pixelated art never splits unevenly.
  // A browser without CSS round() rejects the second value and keeps the plain rem width.
  // shortcut: a fractional device scale (dpr 1.5, 2.625) still splits art pixels; size from devicePixelRatio if that shows.
  dial.style.width = `${DIAL_W / ROOT_PX}rem`;
  dial.style.width = `max(${DIAL_W}px, round(${DIAL_W / ROOT_PX}rem, ${DIAL_W}px))`;
  for (let x = -10; x <= 10; x++) {
    const rise = Math.round(Math.sqrt(100 - x * x));
    rect(c, 10 + x, 10 - rise, 1, rise + 1, face);
  }
  const dot = (angle, radius, color) =>
    rect(c, 10 + radius * Math.cos(angle), 10 + radius * Math.sin(angle), 1, 1, color);
  for (let step = 0; step <= 180; step++) {
    dot(Math.PI * (1 + step / 180), 10, step < AMBER * 180 / 100 ? arc : high);
  }
  for (const radius of [9, 10]) dot(Math.PI * (1 + AMBER / 100), radius, ink);
  const angle = Math.PI * (1 + used / 100);
  for (let radius = 0; radius <= 8; radius++) dot(angle, radius, ink);
  return dial;
}

/* ---------- Mascots: painted on a 20x20 grid, then doubled with smoothed corners ---------- */

const sprites = new Map();

/** pose: sit | sleep | stand | walk | wave. frame: 0 or 1. */
export function mascot(family, pose, frame = 0, blink = false, mini = false) {
  const key = `${family}/${pose}/${frame}/${blink}/${mini}`;
  if (!sprites.has(key)) {
    const art = paintMascot(family, pose, frame, blink);
    sprites.set(key, outline(mini ? art : double(art)));
  }
  return sprites.get(key);
}

function paintMascot(family, pose, frame, blink) {
  const el = surface(20, 20), c = el.getContext('2d');
  const coat = COATS[family] ?? COATS.unknown;
  const body = bodyFor(family);
  const small = body === SMALL, robot = body === ROBOT;
  const asleep = pose === 'sleep';
  const bob = pose === 'walk' ? frame : 0;
  const w = body.w, h = body.h - asleep, x = (20 - w) / 2;
  const y = 17 - h - bob;

  if (pose !== 'sit' && !asleep) {
    const legs = small || robot ? [x + 1, x + w - 2] : [x + 1, x + 3, x + w - 4, x + w - 2];
    legs.forEach((lx, i) => rect(c, lx, y + h, 1, pose === 'walk' && i % 2 === frame ? 1 : 2, coat.lo));
  }
  rect(c, x, y, w, h, coat.body);
  rect(c, x, y, w, 1, coat.hi);
  rect(c, x, y + h - 1, w, 1, coat.lo);
  rect(c, x + w - 1, y + 1, 1, h - 1, coat.lo);

  const armY = y + (small ? 2 : 3);
  if (pose === 'wave') {
    rect(c, x - 2, armY, 2, 2, coat.body);
    rect(c, x + w, armY - 1, 1, 2, coat.body);
    rect(c, x + w + frame, armY - 4, 2, 3, coat.hi);
  } else if (pose === 'stand' || pose === 'walk') {
    rect(c, x - 2, armY + bob, 2, 2, coat.body);
    rect(c, x + w, armY + bob, 2, 2, coat.lo);
  } else {
    rect(c, x - 1, armY + 1, 1, 2, coat.body);
    rect(c, x + w, armY + 1, 1, 2, coat.lo);
  }

  if (family === 'lead') stamp(c, HEADSET, x - 1, y, coat);

  const eyeY = y + (small ? 1 : 2), left = x + (small ? 1 : 2), right = x + w - (small ? 2 : 3);
  if (robot) rect(c, x + 1, y + 1, 6, 4, INK);
  const eyes = robot ? '#c9f3ff' : INK;
  if (asleep || blink) {
    rect(c, left - 1, eyeY + 1, 2, 1, eyes);
    rect(c, right, eyeY + 1, 2, 1, eyes);
  } else {
    const look = pose === 'sit' ? frame : 0;
    rect(c, left + look, eyeY, 1, 2, eyes);
    rect(c, right + look - (pose === 'sit' ? 1 : 0), eyeY, 1, 2, eyes);
  }
  if (pose === 'wave') rect(c, x + w / 2 - 1, eyeY + (robot ? 3 : small ? 1 : 2), 2, 1, INK);

  const hat = HATS[family];
  if (hat) stamp(c, hat, 4, y - hat.length, coat);
  return el;
}

function stamp(c, rows, left, top, coat) {
  rows.forEach((row, r) => [...row].forEach((p, i) => { if (p !== '.') rect(c, left + i, top + r, 1, 1, p === 'A' ? coat.hat : coat.trim); }));
}

/** Scale2x: doubles the art and rounds its stair steps, so big mascots keep the room's pixel size. */
function double(src) {
  const { width: w, height: h } = src, from = new Uint32Array(src.getContext('2d').getImageData(0, 0, w, h).data.buffer);
  const el = surface(w * 2, h * 2), c = el.getContext('2d'), image = c.createImageData(w * 2, h * 2), to = new Uint32Array(image.data.buffer);
  const at = (x, y) => (x < 0 || y < 0 || x >= w || y >= h ? 0 : from[y * w + x]);
  for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) {
    const p = at(x, y), up = at(x, y - 1), right = at(x + 1, y), left = at(x - 1, y), down = at(x, y + 1), o = y * 4 * w + x * 2;
    to[o] = left === up && left !== down && up !== right ? up : p;
    to[o + 1] = up === right && up !== left && right !== down ? right : p;
    to[o + w * 2] = down === left && down !== right && left !== up ? left : p;
    to[o + w * 2 + 1] = right === down && right !== up && down !== left ? down : p;
  }
  c.putImageData(image, 0, 0);
  return el;
}

/** One dark pixel around the shape, so a mascot stands out on any wall. */
function outline(src) {
  const w = src.width + 2, h = src.height + 2, el = surface(w, h), c = el.getContext('2d');
  for (const [dx, dy] of [[0, 1], [2, 1], [1, 0], [1, 2]]) c.drawImage(src, dx, dy);
  c.globalCompositeOperation = 'source-in';
  rect(c, 0, 0, w, h, INK);
  c.globalCompositeOperation = 'source-over';
  c.drawImage(src, 1, 1);
  return el;
}

export const HALF = 21;   // half the width of a mascot, in art pixels
/** x is the middle of the mascot, y is the floor under its feet. */
export function drawMascot(c, x, y, family, pose, frame, blink) {
  c.drawImage(mascot(family, pose, frame, blink), Math.round(x - HALF), Math.round(y - 39));
}
/** The single-size version, for helpers where space is short. */
export function drawMini(c, x, y, family, pose, frame) {
  c.drawImage(mascot(family, pose, frame, false, true), Math.round(x - 11), Math.round(y - 20));
}
/** Height of a seated mascot, hat included. */
export const height = (family) => ((HATS[family]?.length ?? 0) + bodyFor(family).h) * 2;

/* ---------- The room shell ---------- */

export function shell(c, w, h, wallH, wall) {
  rect(c, 0, 0, w, wallH, wall.base);
  for (let y = 10; y < wallH - 20; y += 7)
    for (let x = (y % 2) * 5 + 4; x < w; x += 10) { rect(c, x, y, 1, 1, wall.dot); rect(c, x - 1, y + 1, 3, 1, wall.dot); rect(c, x, y + 2, 1, 1, wall.dot); }

  const top = wallH - 17;
  rect(c, 0, top, w, 17, wall.panel);
  rect(c, 0, top, w, 1, wall.dot);
  rect(c, 0, top + 1, w, 1, wall.line);
  for (let x = 4; x < w; x += 20) { rect(c, x, top + 4, 15, 8, wall.line); rect(c, x + 1, top + 5, 14, 7, wall.panel); }
  rect(c, 0, wallH - 3, w, 3, WOOD.dark);
  rect(c, 0, wallH - 3, w, 1, WOOD.mid);

  rect(c, 0, 0, w, 6, WOOD.dark);
  rect(c, 0, 5, w, 1, WOOD.deep);
  for (let x = 0; x < w; x++) if (noise(x, 3) > 0.8) rect(c, x, 1 + (x % 3), 3, 1, WOOD.mid);

  for (let y = wallH, row = 0; y < h; y += 8, row++) {
    rect(c, 0, y, w, 8, FLOOR[row % 3]);
    rect(c, 0, y, w, 1, '#9a6a42');
    for (let x = (row * 23) % 41; x < w; x += 41) rect(c, x, y, 1, 8, '#9a6a42');
    for (let x = 0; x < w; x += 3) if (noise(x, y) > 0.9) rect(c, x, y + 2 + Math.floor(noise(y, x) * 5), 5, 1, '#a87546');
  }
  for (let i = 0; i < 4; i++) { c.fillStyle = `rgba(60,30,15,${0.16 - i * 0.04})`; c.fillRect(0, wallH + i, w, 1); }
}

export function windowFrame(c, x, y, w, h, evening, t, curtain = CURTAINS[0]) {
  rect(c, x - 2, y - 2, w + 4, h + 4, WOOD.deep);
  rect(c, x - 1, y - 1, w + 2, h + 2, WOOD.light);
  const sky = evening ? ['#2a2f5e', '#3d3b74', '#6a4c82', '#a9637f'] : ['#8fcdec', '#a5d8f0', '#bde3f3', '#d6eef5'];
  sky.forEach((s, i) => rect(c, x, y + Math.floor(h * i / 4), w, Math.ceil(h / 4), s));
  c.save();
  c.beginPath(); c.rect(x, y, w, h); c.clip();
  if (evening) {
    for (let i = 0; i < 9; i++) if ((i + Math.floor(t / 2)) % 5) rect(c, x + noise(i, 1) * w, y + noise(i, 2) * h * 0.6, 1, 1, '#f6efcf');
    rect(c, x + w - 9, y + 3, 4, 4, '#f6e7b0'); rect(c, x + w - 10, y + 4, 1, 2, '#f6e7b0'); rect(c, x + w - 8, y + 3, 3, 3, sky[0]);
  } else {
    const drift = (t * 0.6) % (w + 24) - 14;
    for (const [dx, dy] of [[0, 4], [-26, 9]]) { rect(c, x + drift + dx, y + dy, 11, 2, '#fff'); rect(c, x + drift + dx + 3, y + dy - 2, 5, 2, '#fff'); }
  }
  const hill = evening ? ['#3b4a5c', '#2c3848'] : ['#86b779', '#6a9f62'];
  for (let i = 0; i < w; i++) {
    const a = Math.round(4 + 2 * Math.sin(i / 5)), b = Math.round(3 + 2 * Math.sin(i / 4 + 2));
    rect(c, x + i, y + h - a - 2, 1, a + 2, hill[0]); rect(c, x + i, y + h - b, 1, b, hill[1]);
  }
  c.restore();
  rect(c, x + Math.floor(w / 2), y, 1, h, WOOD.light);
  rect(c, x, y + Math.floor(h / 2), w, 1, WOOD.light);
  for (const side of [x - 5, x + w]) { rect(c, side, y - 3, 5, h + 5, curtain[0]); rect(c, side + 1, y - 3, 1, h + 5, curtain[1]); rect(c, side + 3, y - 3, 1, h + 5, curtain[1]); }
  rect(c, x - 7, y - 4, w + 14, 2, WOOD.deep);
  rect(c, x - 4, y + h + 2, w + 8, 2, WOOD.light); rect(c, x - 4, y + h + 4, w + 8, 1, WOOD.deep);
}

export function stringLights(c, w, t, evening) {
  const bulbs = ['#ffd36b', '#ff9d7a', '#9fe0c8', '#ffd36b', '#b9c7ff'];
  for (let x = 0; x < w; x++) rect(c, x, 7 + Math.round(3 * Math.sin(Math.PI * ((x % 32) / 32))), 1, 1, '#4a3227');
  for (let x = 8, i = 0; x < w; x += 8, i++) {
    if (x % 32 === 0) continue;
    const y = 8 + Math.round(3 * Math.sin(Math.PI * ((x % 32) / 32)));
    rect(c, x - 1, y, 2, 3, bulbs[i % 5]);
    if (evening && (i + Math.floor(t)) % 7) rect(c, x - 1, y, 1, 1, '#fff6d8');
  }
}
export const bulbSpots = (w) => Array.from({ length: Math.floor(w / 8) }, (_, i) => 8 + i * 8).filter((x) => x % 32);

/* ---------- Furniture ---------- */

/** A room's own decoration, picked from its name: two posters and what stands on its shelf. */
const POSTERS = ['crab', 'sunset', 'rocket', 'wave', 'cat', 'mountain'];
const CURTAINS = [['#f1e3c6', '#dcc8a2'], ['#e9a99a', '#cf8a7b'], ['#a9c8a0', '#8aae81'], ['#f2d27a', '#d9b75a'], ['#a9bfe0', '#8aa3c8']];
export function look(hash) {
  const first = hash % POSTERS.length, second = (first + 1 + (Math.floor(hash / 7) % (POSTERS.length - 1))) % POSTERS.length;
  return { posters: [POSTERS[first], POSTERS[second]], shelf: ['books', 'plants', 'records'][Math.floor(hash / 61) % 3], curtain: CURTAINS[Math.floor(hash / 13) % CURTAINS.length] };
}

export function shelf(c, x, y, w, kind = 'books') {
  if (kind === 'plants') {
    for (let px = x + 3, i = 0; px < x + w - 5; px += 9, i++) {
      rect(c, px, y - 4, 6, 4, ['#d98a5b', '#e9ddc8', '#c07247'][i % 3]); rect(c, px, y - 4, 6, 1, '#eaa67b');
      rect(c, px + 1, y - 8 - (i % 2), 2, 4 + (i % 2), '#4f9450'); rect(c, px + 3, y - 9, 2, 5, '#6cb868'); rect(c, px - 1, y - 6, 2, 2, '#5fa85c'); rect(c, px + 5, y - 7, 2, 2, '#7cc574');
    }
    rect(c, x, y, w, 2, WOOD.light); rect(c, x, y + 2, w, 1, WOOD.deep);
    rect(c, x + 3, y + 3, 1, 2, WOOD.deep); rect(c, x + w - 4, y + 3, 1, 2, WOOD.deep);
    return;
  }
  if (kind === 'records') {
    for (let px = x + 2, i = 0; px < x + w - 12; px += 2, i++) rect(c, px, y - 9, 1, 9, ['#2a1c17', '#b8483c', '#3f6f8f', '#e0b04c'][i % 4]);
    rect(c, x + w - 11, y - 9, 9, 9, INK); rect(c, x + w - 10, y - 8, 7, 7, '#3d4f78'); rect(c, x + w - 7, y - 5, 1, 1, '#f5c84f');
    rect(c, x, y, w, 2, WOOD.light); rect(c, x, y + 2, w, 1, WOOD.deep);
    rect(c, x + 3, y + 3, 1, 2, WOOD.deep); rect(c, x + w - 4, y + 3, 1, 2, WOOD.deep);
    return;
  }
  const books = ['#b8483c', '#3f6f8f', '#e0b04c', '#5b8a5a', '#8a5a86', '#d98a5b', '#3d4f78'];
  let bx = x + 1;
  for (let i = 0; bx < x + w - 9; i++) {
    const bw = 2 + Math.floor(noise(i, x) * 2), bh = 6 + Math.floor(noise(x, i) * 4);
    rect(c, bx, y - bh, bw, bh, books[i % 7]); rect(c, bx, y - bh + 2, bw, 1, '#f3e4c0');
    bx += bw;
  }
  rect(c, x + w - 7, y - 4, 5, 4, '#e9ddc8'); rect(c, x + w - 8, y - 8, 3, 4, '#5b9a58'); rect(c, x + w - 5, y - 9, 3, 5, '#74b56c');
  rect(c, x, y, w, 2, WOOD.light); rect(c, x, y + 2, w, 1, WOOD.deep);
  rect(c, x + 3, y + 3, 1, 2, WOOD.deep); rect(c, x + w - 4, y + 3, 1, 2, WOOD.deep);
}

export function poster(c, x, y, kind) {
  rect(c, x - 1, y - 1, 18, 22, WOOD.deep);
  if (kind === 'crab') {
    rect(c, x, y, 16, 20, '#f3e4c0');
    rect(c, x + 3, y + 7, 10, 6, '#d06f4d'); rect(c, x + 1, y + 9, 2, 2, '#d06f4d'); rect(c, x + 13, y + 9, 2, 2, '#d06f4d');
    rect(c, x + 5, y + 9, 1, 2, INK); rect(c, x + 10, y + 9, 1, 2, INK);
    for (const l of [4, 6, 9, 11]) rect(c, x + l, y + 13, 1, 2, '#b05637');
    rect(c, x + 3, y + 17, 10, 1, '#b9a27a'); rect(c, x + 6, y + 3, 4, 1, '#b3322b');
  } else if (kind === 'rocket') {
    rect(c, x, y, 16, 20, '#2a2f5e');
    for (const [sx, sy] of [[2, 3], [12, 2], [3, 14], [13, 11], [9, 6]]) rect(c, x + sx, y + sy, 1, 1, '#f6efcf');
    rect(c, x + 6, y + 4, 4, 10, '#eef2f4'); rect(c, x + 7, y + 2, 2, 2, '#eef2f4'); rect(c, x + 7, y + 7, 2, 2, '#86a6bd');
    rect(c, x + 4, y + 11, 2, 4, '#b8483c'); rect(c, x + 10, y + 11, 2, 4, '#b8483c'); rect(c, x + 7, y + 14, 2, 3, '#ffb55a'); rect(c, x + 7, y + 17, 2, 1, '#f5c84f');
  } else if (kind === 'wave') {
    rect(c, x, y, 16, 20, '#d6eef5'); rect(c, x, y + 12, 16, 8, '#3f6f8f');
    for (let i = 0; i < 16; i++) rect(c, x + i, y + 10 + Math.round(2 * Math.sin(i / 2.5)), 1, 3, '#86a6bd');
    rect(c, x + 3, y + 9, 3, 1, '#fff'); rect(c, x + 10, y + 3, 4, 4, '#f5c84f');
  } else if (kind === 'cat') {
    rect(c, x, y, 16, 20, '#f3e4c0');
    rect(c, x + 4, y + 8, 8, 7, '#e0b04c'); rect(c, x + 4, y + 6, 2, 2, '#e0b04c'); rect(c, x + 10, y + 6, 2, 2, '#e0b04c');
    rect(c, x + 6, y + 10, 1, 1, INK); rect(c, x + 9, y + 10, 1, 1, INK); rect(c, x + 7, y + 12, 2, 1, '#d06f4d');
    rect(c, x + 12, y + 13, 3, 1, '#e0b04c'); rect(c, x + 3, y + 17, 10, 1, '#b9a27a');
  } else if (kind === 'mountain') {
    rect(c, x, y, 16, 20, '#bde3f3');
    for (let i = 0; i < 9; i++) { rect(c, x + i, y + 16 - i, 1, 4 + i, '#6a9f62'); rect(c, x + 15 - i, y + 17 - i, 1, 3 + i, '#86b779'); }
    rect(c, x + 7, y + 8, 3, 2, '#fff'); rect(c, x, y + 18, 16, 2, '#4f9450'); rect(c, x + 2, y + 3, 3, 1, '#fff'); rect(c, x + 3, y + 2, 2, 1, '#fff');
  } else {
    rect(c, x, y, 16, 20, '#f0a35e'); rect(c, x, y + 8, 16, 12, '#d9705a'); rect(c, x + 5, y + 4, 6, 6, '#ffe2a0');
    for (let i = 0; i < 8; i++) { rect(c, x + i, y + 17 - i, 1, 3 + i, '#3d4f78'); rect(c, x + 15 - i, y + 18 - i, 1, 2 + i, '#31406a'); }
  }
}

export function clock(c, x, y, date) {
  rect(c, x - 5, y - 4, 11, 9, WOOD.deep); rect(c, x - 4, y - 5, 9, 11, WOOD.deep); rect(c, x - 4, y - 4, 9, 9, '#fbf2dc');
  const hand = (turn, len, color) => { for (let i = 0; i <= len; i++) rect(c, x + Math.sin(turn * 2 * Math.PI) * i, y - Math.cos(turn * 2 * Math.PI) * i, 1, 1, color); };
  hand(((date.getHours() % 12) + date.getMinutes() / 60) / 12, 2, INK);
  hand(date.getMinutes() / 60, 3, '#b3322b');
}

export function plant(c, x, y, t) {
  const sway = Math.round(Math.sin(t * 0.8) * 0.6);
  const leaf = (dx, dy, w, h, col) => rect(c, x + dx + (dy < -20 ? sway : 0), y + dy, w, h, col);
  leaf(-1, -22, 2, 14, '#3f7a41');
  for (const [dx, dy, w, h, col] of [[-9, -20, 7, 4, '#4f9450'], [-11, -18, 4, 4, '#4f9450'], [2, -23, 7, 4, '#5fa85c'], [6, -21, 5, 5, '#5fa85c'], [-6, -27, 5, 6, '#6cb868'], [1, -30, 4, 7, '#7cc574'], [-10, -13, 8, 3, '#3f7f45'], [3, -14, 8, 4, '#4a8c4b']]) leaf(dx, dy, w, h, col);
  leaf(-7, -19, 4, 1, '#7cc574'); leaf(4, -22, 4, 1, '#8fd487'); leaf(5, -13, 4, 1, '#6cb868');
  rect(c, x - 7, y - 9, 14, 3, '#d98a5b'); rect(c, x - 6, y - 6, 12, 6, '#c07247'); rect(c, x + 3, y - 6, 3, 6, '#a35c36'); rect(c, x - 7, y - 9, 14, 1, '#eaa67b');
}

export function floorLamp(c, x, y, on) {
  rect(c, x, y - 34, 1, 33, INK); rect(c, x - 4, y - 2, 9, 2, INK);
  rect(c, x - 4, y - 43, 9, 2, on ? '#ffe7a8' : '#ead7ae'); rect(c, x - 6, y - 41, 13, 4, on ? '#ffd984' : '#dfc898'); rect(c, x - 7, y - 37, 15, 3, on ? '#ffc861' : '#cdb282');
}

export function rug(c, x, y, w, h) {
  rect(c, x + 2, y, w - 4, h, '#8c3f3a'); rect(c, x, y + 2, w, h - 4, '#8c3f3a');
  rect(c, x + 4, y + 3, w - 8, h - 6, '#e3c08a'); rect(c, x + 6, y + 5, w - 12, h - 10, '#b5564a');
  for (let i = x + 12; i < x + w - 10; i += 10) { rect(c, i, y + h / 2 - 2, 3, 3, '#e3c08a'); rect(c, i + 1, y + h / 2 - 3, 1, 5, '#e3c08a'); }
}

export function chair(c, x, y) {
  rect(c, x - 10, y - 20, 20, 20, INK); rect(c, x - 9, y - 19, 18, 18, '#7a4a3a'); rect(c, x - 9, y - 19, 18, 2, '#99604c'); rect(c, x - 6, y - 14, 12, 10, '#663b2e'); rect(c, x - 6, y - 14, 12, 1, '#54301f');
}

/** y is the back edge of the desk top. The front panel carries the HTML name plate. */
export function desk(c, x, y, w, front) {
  c.fillStyle = 'rgba(50,25,12,.28)'; c.fillRect(x - 1, y + front + 5, w + 2, 3);
  rect(c, x - 1, y - 1, w + 2, front + 7, INK);
  rect(c, x, y, w, 5, WOOD.light); rect(c, x, y, w, 1, '#e8b47e'); rect(c, x, y + 4, w, 1, WOOD.mid);
  rect(c, x, y + 5, w, front, WOOD.mid); rect(c, x, y + 5, w, 1, WOOD.deep);
  rect(c, x, y + 5, 2, front, WOOD.dark); rect(c, x + w - 2, y + 5, 2, front, WOOD.dark);
}

/** failed: the last test or build broke, so the logo turns red. */
export function laptop(c, x, y, on, frame, failed = false) {
  rect(c, x - 8, y - 5, 16, 8, INK); rect(c, x - 7, y - 4, 14, 6, '#cfd6da'); rect(c, x - 7, y - 4, 14, 1, '#eef2f4');
  rect(c, x - 1, y - 2, 2, 2, failed ? (frame ? '#d9473a' : '#ff8a70') : on ? (frame ? '#8fe3ff' : '#c9f3ff') : '#97a1a6');
}

/** Grey puffs rising from a laptop whose last test or build failed. */
export function smoke(c, x, y, t) {
  for (let i = 0; i < 3; i++) {
    const p = (t * 0.5 + i / 3) % 1, px = Math.round(x + Math.sin((t + i) * 2) + p * 3), py = Math.round(y - p * 10), s = p > 0.5 ? 3 : 2;
    c.globalAlpha = 0.85 - p * 0.6;
    rect(c, px, py, s, s, '#6f6a70'); rect(c, px, py, 1, 1, '#a9a4aa');
    c.globalAlpha = 1;
  }
}

/** A small green flag on the desk: this agent finished its turn and has a result for you. */
export function flag(c, x, y, frame) {
  rect(c, x - 1, y - 1, 4, 2, INK); rect(c, x, y - 13, 1, 13, INK);
  rect(c, x + 1, y - 13, 6, 5, INK); rect(c, x + 1, y - 12, 5 + frame, 3, '#5fa85c'); rect(c, x + 1, y - 12, 5 + frame, 1, '#8fd487');
}

/** A trophy for the pull requests the agent opened; a second cup stands behind it for more than one. */
export function trophy(c, x, y, count) {
  if (count > 1) { rect(c, x + 3, y - 7, 5, 7, INK); rect(c, x + 4, y - 6, 3, 3, '#cf9932'); }
  rect(c, x - 1, y - 2, 7, 3, INK); rect(c, x, y - 1, 5, 1, WOOD.mid);
  rect(c, x + 1, y - 4, 3, 2, INK); rect(c, x + 2, y - 4, 1, 2, '#f5c84f');
  rect(c, x - 1, y - 9, 7, 5, INK); rect(c, x, y - 8, 5, 3, '#f5c84f'); rect(c, x, y - 8, 1, 2, '#fff0b8');
  rect(c, x - 2, y - 8, 1, 2, INK); rect(c, x + 6, y - 8, 1, 2, INK);
}

/** A mug that empties as the context window fills: full is 1, empty is 0. Steam rises while the agent works. */
export function mug(c, x, y, full, t) {
  rect(c, x, y - 6, 6, 7, INK); rect(c, x + 1, y - 5, 4, 5, '#f3e9d4'); rect(c, x + 6, y - 4, 1, 3, INK);
  const level = Math.round(Math.max(0, Math.min(1, full)) * 5);
  if (level) rect(c, x + 1, y - level, 4, level, full < 0.25 ? '#b8483c' : '#7a4a3a');
  if (t != null && level) for (let i = 0; i < 2; i++) rect(c, x + 2 + Math.round(Math.sin(t * 2 + i)), y - 8 - i * 2, 1, 1, 'rgba(255,255,255,.55)');
}

export function hands(c, x, y, family, frame) {
  const coat = COATS[family] ?? COATS.unknown;
  for (const [dx, up] of [[-13, frame], [9, !frame]]) { rect(c, x + dx - 1, y - 2 - up, 5, 5, INK); rect(c, x + dx, y - 1 - up, 3, 3, coat.hi); }
}

export function deskThing(c, x, y, kind, t) {
  if (kind === 0) { // mug with steam
    rect(c, x, y - 4, 5, 5, INK); rect(c, x + 1, y - 3, 3, 3, '#f3e9d4'); rect(c, x + 5, y - 2, 1, 2, INK);
    for (let i = 0; i < 3; i++) rect(c, x + 2 + Math.round(Math.sin(t * 2 + i)), y - 6 - i * 2, 1, 1, 'rgba(255,255,255,.55)');
  } else if (kind === 1) { // cactus
    rect(c, x, y - 3, 6, 4, INK); rect(c, x + 1, y - 2, 4, 2, '#d98a5b'); rect(c, x + 1, y - 9, 4, 6, INK); rect(c, x + 2, y - 8, 2, 5, '#5fa85c'); rect(c, x + 2, y - 10, 2, 1, '#f08aa0');
  } else if (kind === 2) { // papers
    rect(c, x - 1, y - 2, 8, 4, INK); rect(c, x, y - 1, 6, 2, '#fbf2dc'); rect(c, x + 1, y - 1, 4, 1, '#c9b68f');
  } else { // books
    rect(c, x - 1, y - 5, 8, 6, INK); rect(c, x, y - 4, 6, 2, '#b8483c'); rect(c, x, y - 2, 6, 2, '#3f6f8f');
  }
}

/** A coordinator's ticket for a new thread: a slip of paper with a stub. x, y is its top left corner. */
export function ticket(c, x, y) {
  rect(c, x - 1, y - 1, 10, 7, INK); rect(c, x, y, 8, 5, '#f5c84f'); rect(c, x, y, 8, 1, '#fff0b8'); rect(c, x + 5, y, 1, 5, '#d19a2c');
  rect(c, x + 1, y + 2, 3, 1, '#b3322b');
}

/** The clipboard a coordinator carries on its rounds. */
export function clipboard(c, x, y) {
  rect(c, x - 1, y - 1, 8, 10, INK); rect(c, x, y, 6, 8, '#b97c48'); rect(c, x + 1, y + 1, 4, 6, '#fbf2dc');
  rect(c, x + 2, y - 1, 2, 2, '#97a1a6'); rect(c, x + 1, y + 3, 4, 1, '#c9b68f'); rect(c, x + 1, y + 5, 3, 1, '#c9b68f');
}

export function stool(c, x, y) {
  rect(c, x - 14, y - 9, 28, 9, INK); rect(c, x - 13, y - 8, 26, 3, WOOD.light); rect(c, x - 13, y - 5, 26, 4, WOOD.dark);
}

/** The front desk: a small counter with a bell, where a mascot waits for you. */
export function frontDesk(c, x, y, ringing) {
  c.fillStyle = 'rgba(50,25,12,.28)'; c.fillRect(x - 17, y, 34, 2);
  rect(c, x - 17, y - 19, 34, 19, INK); rect(c, x - 16, y - 18, 32, 4, WOOD.light); rect(c, x - 16, y - 18, 32, 1, '#e8b47e'); rect(c, x - 16, y - 14, 32, 13, WOOD.mid); rect(c, x - 12, y - 11, 24, 7, WOOD.dark); rect(c, x - 11, y - 10, 22, 5, WOOD.mid);
  const b = ringing ? 1 : 0;
  rect(c, x - 6 + b, y - 24, 12, 8, INK); rect(c, x - 4 + b, y - 25, 8, 2, INK); rect(c, x - 5 + b, y - 22, 10, 4, '#f5c84f'); rect(c, x - 3 + b, y - 24, 6, 2, '#f5c84f'); rect(c, x - 3 + b, y - 24, 2, 4, '#fff0b8'); rect(c, x - 6 + b, y - 18, 12, 1, '#d19a2c'); rect(c, x - 1 + b, y - 27, 2, 2, INK);
}

export function sleepZ(c, x, y, t) {
  for (let i = 0; i < 2; i++) {
    const p = (t * 0.35 + i * 0.5) % 1, zx = Math.round(x + p * 6), zy = Math.round(y - p * 12), s = p > 0.5 ? 4 : 3;
    c.globalAlpha = 1 - p * 0.8;
    rect(c, zx, zy, s, 1, '#fff'); rect(c, zx, zy + s - 1, s, 1, '#fff');
    for (let k = 1; k < s - 1; k++) rect(c, zx + s - 1 - k, zy + k, 1, 1, '#fff');
    c.globalAlpha = 1;
  }
}

/* ---------- Light ---------- */

export const LIGHT = { screen: '#7d8a6c', call: '#a8843c', lamp: '#8a7448', string: '#8a6a38', bulb: '#ffb55a', amber: '#ffa12e', evening: '#645f93', night: '#4b4678' };

/** Stepped discs instead of a smooth gradient, so light stays pixelated too. */
export function glow(c, x, y, r, color, strength, mode = 'lighter') {
  c.save();
  c.globalCompositeOperation = mode;
  c.fillStyle = color; c.globalAlpha = strength / 4;
  for (let ring = 1; ring <= 4; ring++) {
    const rr = (r * ring) / 4;
    for (let dy = -Math.floor(rr); dy <= rr; dy += 2) {
      const half = Math.round(Math.sqrt(rr * rr - dy * dy));
      c.fillRect(Math.round(x - half), Math.round(y + dy), half * 2, 2);
    }
  }
  c.restore();
}

/** Evening: the room is tinted by a map of its lights, so lit things keep their true colors. */
let map;
export function dusk(c, w, h, lights, tint) {
  if (map?.width !== w || map.height !== h) map = surface(w, h);
  const m = map.getContext('2d');
  rect(m, 0, 0, w, h, tint);
  for (const [x, y, r, color, strength] of lights) glow(m, x, y, r, color, strength);
  c.save(); c.globalCompositeOperation = 'multiply'; c.drawImage(map, 0, 0); c.restore();
}

/** The room's lights going out: amount 0 is as it was, 1 is dark. */
export function lightsOff(c, w, h, amount) {
  c.save(); c.globalAlpha = 0.62 * Math.min(1, amount); rect(c, 0, 0, w, h, '#150f24'); c.restore();
}

/** The wood above everything in a home-screen app. */
export function beam(c, w, h) { rect(c, 0, 0, w, h, WOOD.deep); }

/** The post between two rooms. */
export function post(c, h) { rect(c, 0, 0, 2, h, '#6d4226'); rect(c, 0, 0, 1, h, '#d59a62'); }

export function sunbeam(c, x, w, top, h) {
  c.save(); c.globalCompositeOperation = 'screen';
  for (let y = 0; y < h; y++) { c.fillStyle = `rgba(255,214,140,${0.2 * (1 - y / h)})`; c.fillRect(Math.round(x + y * 0.55), top + y, w + Math.round(y * 0.15), 1); }
  c.restore();
}
