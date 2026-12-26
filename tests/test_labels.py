import contextlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from pathlib import Path
from unittest import mock

WEB = Path(__file__).resolve().parents[1] / "web"


def skipped(reason):
    assert os.environ.get("CI") != "true", f"test_labels needs {reason} in CI"
    print(f"test_labels skipped: {reason}", file=sys.stderr)


def test_labels():
    node = shutil.which("node")
    if not node:
        playwright = importlib.util.find_spec("playwright")
        if playwright and playwright.origin:
            bundled = Path(playwright.origin).parent / "driver" / "node"
            if bundled.is_file():
                node = str(bundled)
    if not node:
        return skipped("Node")
    node = str(Path(node).absolute())

    probe = """
try {
  new Function("let x; x ??= 1");
} catch (error) {
  if (!(error instanceof SyntaxError)) throw error;
  console.log('unsupported ??=');
  process.exit(77);
}
"""
    capability = subprocess.run([node, "-e", probe], capture_output=True, text=True, timeout=10)
    if capability.returncode == 77 and capability.stdout.splitlines() == ["unsupported ??="]:
        return skipped("Node with ??=")
    assert capability.returncode == 0, f"Node probe exited {capability.returncode}\n{capability.stdout}{capability.stderr}"

    browser = """
import assert from 'assert';
import { readFileSync, statSync } from 'fs';
import { inflateSync } from 'zlib';
Array.prototype.at ??= function (i) { assert.strictEqual(i, -1); return this[this.length - 1]; };
const noop = () => {};
const imageData = (w, h) => ({ data: new Uint8ClampedArray(w * h * 4) });
const context = {
  createImageData: imageData, getImageData: (x, y, w, h) => imageData(w, h), putImageData: noop,
  save: noop, restore: noop, translate: noop, beginPath: noop,
  rect: noop, clip: noop, fillRect: noop, drawImage: noop,
};
const createElement = (tag) => ({
  tag, className: '', children: [], dataset: {}, style: {},
  append(...children) { this.children.push(...children); },
  replaceChildren(...children) { this.children = children; },
  contains(node) { return this.children.some((child) => child === node || child?.contains?.(node)); },
  addEventListener: noop,
  setAttribute: noop,
  classList: { toggle: noop },
  getContext: () => context,
});
const roomLabels = createElement('div');
globalThis.document = {
  createElement, hidden: true, documentElement: { clientWidth: 320 },
  querySelector: (selector) => selector === '.rooms' ? roomLabels : createElement(), querySelectorAll: () => [],
  addEventListener: noop,
};
const addEventListener = noop, setInterval = noop, requestAnimationFrame = noop;
const localStorage = { getItem: () => null, setItem: noop };
const location = { search: '' }, navigator = {};
let innerHeight = 640;
const getComputedStyle = () => ({ fontSize: '16px' });
const matchMedia = () => ({ matches: false });
const Date = class extends globalThis.Date { getHours() { return 12; } };
"""
    assertions = """
import { usageRows } from './today.js';
const containmentParent = createElement('div'), containmentChild = createElement('button');
containmentParent.append(containmentChild);
assert.strictEqual(containmentParent.contains(containmentChild), true, 'contains direct child');
assert.strictEqual(containmentParent.contains(createElement('button')), false, 'contains excludes unrelated element');
const ivy = { id: 'ivy', name: 'Ivy', state: 'Idle', model: 'Codex Astra 6.3', family: 'codex-astra', effort: 'max', seconds: 60 };
const oak = { id: 'oak', name: 'Oak', state: 'Idle', model: 'Opus 5.5', family: 'opus', seconds: 60 };
for (const [model, expected, suffix, agent = { id: model, model, state: 'Idle' }, full = model] of [
  ['Unknown model', 'Unknown'], [oak.model, 'Opus', ' 5.5', oak],
  ['Codex Astra', 'Codex Astra'], [ivy.model, 'Astra', ' 6.3', ivy, 'Astra 6.3'],
  ['Codex Luna 6', 'Luna', ' 6', { ...ivy, id: 'luna', family: 'codex-luna', model: 'Codex Luna 6' }, 'Luna 6'],
  ['Codex Sol', 'Sol', ' ', { ...ivy, id: 'sol', family: 'codex-sol', model: 'Codex Sol' }, 'Sol'],
  ['Codex Terra', 'Terra', ' ', { ...ivy, id: 'terra', family: 'codex-terra', model: 'Codex Terra' }, 'Terra'],
  ['Codex', 'Codex', ' ', { ...ivy, id: 'codex', family: 'codex', model: 'Codex' }],
  ['5.5 Opus', '5.5 Opus'], ['Opus', 'Opus'], ['', ''],
]) {
  const plate = plateFor(agent);
  assert.strictEqual(plate.tag, 'button', model);
  const line = plate.children.find((child) => child.tag === 'span' && child.className === 'line');
  const mark = line.children[0];
  assert.strictEqual(mark.tag, 'span', model);
  const children = mark.children, version = children[children.length - 1];
  assert.strictEqual(version.tag, 'span', model);
  assert.strictEqual(version.className, 'version', model);
  const head = children.slice(0, -1).join(''), tail = version.children.join('');
  assert.strictEqual(head, expected, model);
  assert.strictEqual((head + tail).trim(), full);
  if (suffix !== undefined) assert.strictEqual(tail, suffix, model);
  if (agent === ivy) {
    const effort = line.children[1];
    assert.strictEqual(effort.children[0], 'Max');
    assert.strictEqual(effort.children[1].className, 'hidden');
    assert.deepStrictEqual(effort.children[1].children, [' effort']);
  }
}
for (const [family, expected] of [
  ['codex-astra', 'Astra'], ['codex-sol', 'Sol'], ['codex-terra', 'Terra'], ['codex-luna', 'Luna'],
  ['codex', 'Codex'], ['opus', 'Opus'],
]) {
  assert.strictEqual(familyLabel(family), expected, family);
}
data.now = 7200;
data.today = { seconds: 120, projects: [{ project: 'Garden', seconds: 120, agents: [ivy, oak] }] };
const todayLabels = LISTS['#today']().filter((part) => part.tag === 'section')
  .flatMap((section) => section.children.filter((child) => child.tag === 'ul'))
  .flatMap((list) => list.children.filter((child) => child.tag === 'li' && child.className === 'day'))
  .map((row) => {
    const line = row.children.find((child) => child.tag === 'span' && child.className === 'line');
    return line.children.find((child) => child.tag === 'span' && child.className === 'to').children.join('');
  });
assert.deepStrictEqual(todayLabels, ['Ivy · Astra', 'Oak · Opus']);
data.home = [{ ...ivy, project: 'Garden' }];
assert.strictEqual(LISTS['#home']()[1].children[0].children[0].children[2].children.join(''), 'Garden · Astra 6.3');

const desks = Array.from({ length: 14 }, (_, i) => ({
  id: `w${i}`, name: `Worker ${i}`, state: 'Working', activity: 'Reading',
  family: 'unknown', model: 'Unknown model', subagents: [],
}));
const boss = { ...desks[0], id: 'boss', name: 'Coordinator', model: 'Codex Garden', team: ['w0'] };
desks[0].lead = boss.id;
const families = [spriteLook(boss), spriteLook(desks[0])];
assert.deepStrictEqual(families, ['lead', 'unknown'], 'coordinator mascot selection');

const coat = '#a58fd8', headset = '#cfd6da';
function spriteCells(family, pose, frame = 0, blink = false) {
  const cells = new Map();
  context.fillRect = function (x, y, w, h) {
    if (w === 22 && h === 22) return;
    for (let row = y; row < y + h; row++) {
      for (let col = x; col < x + w; col++) cells.set(`${col},${row}`, this.fillStyle);
    }
  };
  art.mascot(family, pose, frame, blink, true);
  context.fillRect = noop;
  return cells;
}

for (const [family, expected] of [
  [families[0], [coat, headset, '#8470bb', '#8470bb']],
  [families[1], ['#a3afaa', undefined, '#818e88', '#818e88']],
  ['unlisted', ['#a3afaa', undefined, '#818e88', '#818e88']],
]) {
  const cells = spriteCells(family, 'stand');
  const painted = ['9,12', '3,11', '5,18', '7,18'].map((cell) => cells.get(cell));
  assert.deepStrictEqual(painted, expected, `${family} standing sprite paint`);
}
const cups = [
  ['3,10', '3,11', '4,11', '3,12', '4,12'],
  ['16,10', '15,11', '16,11', '15,12', '16,12'],
];
const waveCups = [false, true].flatMap((blink) => [0, 1].map((frame) => {
  const cells = spriteCells(families[0], 'wave', frame, blink);
  return cups.map((cup) => cup.filter((cell) => cells.get(cell) === headset).length);
}));
assert.deepStrictEqual(waveCups, [[5, 5], [5, 5], [5, 5], [5, 5]],
  'coordinator wave ear cups in both frames, eyes open and blinking');

data.rooms = [
  { project: 'Library', agents: [boss, ...desks.slice(0, 4)] },
  { project: 'Garden', agents: desks.slice(4, 9) },
  { project: 'Press', agents: desks.slice(9) },
];
assert.deepStrictEqual([boss.id, desks[0].id, ivy.id].map(spriteLookById),
  ['lead', 'unknown', undefined], 'drawing lookup uses room actors only');
function roomLabel(id, where) {
  const rows = roomLabels.children.filter((child) => child.tag === 'section')
    .flatMap((section) => section.children.filter((child) => child.tag === 'ul'))
    .flatMap((list) => list.children.filter((child) => child.tag === 'li'));
  const buttons = rows.flatMap((row) => row.children
    .filter((child) => child.tag === 'button' && child.dataset.open === id)
    .map((button) => ({ row, button })));
  assert.strictEqual(buttons.length, 1, `${where} ${id} label count`);
  const { row, button } = buttons[0];
  const paragraphs = row.children.filter((child) => child.tag === 'p');
  return { button, paragraphs };
}
for (const [width, height] of [[1180, 840], [1194, 834]]) {
  document.documentElement.clientWidth = width;
  innerHeight = height;
  const size = `${width}x${height}`;
  layout();
  labels();
  assert.ok(plan.wall < FITS[0][1], `${size} wall should be lowered`);
  const { button, paragraphs } = roomLabel(boss.id, size);
  assert.strictEqual(button.className, 'tag', `${size} boss coordinator tag`);
  assert.deepStrictEqual(button.children[1].children, ['Codex Garden']);
  assert.strictEqual(button.children[0].className, 'hidden');
  assert.strictEqual(button.children[2].className, 'hidden');
  assert.strictEqual(paragraphs.length, 0, `${size} boss has extra coordinator activity`);
  for (const desk of desks) {
    const { paragraphs } = roomLabel(desk.id, size);
    const label = `${size} ${desk.id} activity bubble`;
    assert.strictEqual(paragraphs.length, 1, label);
    const [bubble] = paragraphs;
    const classes = bubble.className.split(' ');
    assert.ok(classes.includes('bubble') && !classes.includes('ask'), label);
    assert.strictEqual(bubble.dataset.for, desk.id, label);
    assert.strictEqual(bubble.children[0]?.children?.join(''), desk.activity, label);
  }
}

desks[0].state = 'Needs you';
direct();
layout();
cast();
labels();
const { button: visitTag, paragraphs: visitBubbles } = roomLabel(boss.id, '1194x834 visit');
assert.strictEqual(visitTag.className, 'tag', '1194x834 visit boss coordinator tag');
assert.strictEqual(visitBubbles.length, 1, '1194x834 visit boss question bubble count');
const [ask] = visitBubbles;
const askClasses = ask.className.split(' ');
assert.ok(askClasses.includes('bubble') && askClasses.includes('ask'), '1194x834 visit boss question classes');
assert.strictEqual(ask.dataset.for, boss.id, '1194x834 visit boss question target');
assert.strictEqual(ask.children[0], '?', '1194x834 visit boss question text');

const threadId = '019abcd0-1234-7123-89ab-0123456789ab';
const native = 'codex://threads/' + threadId;
const localDesk = { ...oak, id: threadId, name: 'Recipe import', action: 'codex', link: null, subagents: [] };
const bridge = 'https://claude.ai/code/session_01Test';
const claudeDesk = { ...ivy, id: threadId, action: 'claude', link: bridge, subagents: [] };
for (const [a, label, target, rel] of [
  [{ ...localDesk, link: native }, 'Open in Codex', undefined, 'noreferrer noopener'],
  [claudeDesk, 'Open in Claude', '_blank', 'noopener'],
  [{ ...claudeDesk, team: [], link: 'https://claude.ai/code/project/chan_Demo' }, 'Open in Claude', '_blank', 'noopener'],
  [{ ...claudeDesk, team: [], link: 'https://claude.ai/code/session_01Bare' }, 'Open in Claude', '_blank', 'noopener'],
  [{ ...claudeDesk, link: 'https://claude.ai/code' }, 'Open in Claude', '_blank', 'noopener'],
]) {
  const [link, note] = panelAction(el, a);
  assert.strictEqual(link.tag, 'a');
  assert.strictEqual(link.href, a.link);
  assert.strictEqual(link.target, target);
  assert.strictEqual(link.rel, rel);
  assert.deepStrictEqual(link.children, [label]);
  assert.strictEqual(note?.children[0], a.action === 'codex'
    ? 'Opens in ChatGPT desktop on this device. If nothing opens, find this thread in Codex on the original computer.'
    : undefined);
}

const remoteOff = { ...claudeDesk, link: null };
assert.deepStrictEqual(panelAction(el, remoteOff).map((part) => part.children[0]), [
  'Remote Control is off for this session, so it can only be opened on your computer.',
]);
for (const [a, note] of [
  [localDesk], [{ ...remoteOff, team: [] }], [remoteOff, 'This agent has closed.'],
  [{ ...localDesk, link: native, action: undefined }], [{ ...localDesk, link: native, action: 'unknown' }],
  [{ ...claudeDesk, link: native }], [{ ...localDesk, link: bridge }],
  [{ ...claudeDesk, link: 'https://claude.ai.example/code/session_01Test' }],
  [{ ...claudeDesk, link: 'https://claude.ai/code/../session_01Test' }],
  ...['abc', threadId.toUpperCase(), threadId.replace('-7123-', '-0123-'),
      threadId.replace('-89ab-', '-09ab-'), threadId + '?x', threadId + '#x',
      threadId + '/x', threadId + String.fromCharCode(10)].map((id) =>
    [{ ...localDesk, id, link: 'codex://threads/' + id }]),
  ...['CODEX://threads/' + threadId, native + '/', native + String.fromCharCode(10),
      'codex://threads/019abcd0-1234-7123-89ab-0123456789ac'].map((link) => [{ ...localDesk, link }]),
]) {
  assert.deepStrictEqual(panelAction(el, a, note), [], JSON.stringify(a));
}

panel.showModal = () => { panel.open = true; };
panel.contains = () => false;
const requests = [];
globalThis.fetch = () => new Promise((resolve, reject) => requests.push({ resolve, reject }));
const desk = (...agents) => { data.rooms = [{ project: 'Kitchen', agents }]; };
const parts = () => panel.children[0].children;
const links = () => parts().filter((part) => part.tag === 'a').map((part) => part.href);
const href = (expected) => assert.deepStrictEqual(links(), expected ? [expected] : []);
const body = (json) => requests.shift().resolve({ ok: true, json });
const send = (detail) => body(async () => detail);
const localDetail = { ...localDesk, link: native, message: 'Previous reply' };
async function openLocal() {
  desk(localDesk);
  const showing = showPanel(threadId);
  send(localDetail);
  await showing;
  href(native);
  assert.deepStrictEqual(parts()[1].children[1].children[0].children, ['Recipe import']);
}
await openLocal();

function delayedDetail(id = threadId) {
  let finish;
  const pending = new Promise((resolve) => { finish = resolve; });
  const rendering = showPanel(id);
  body(() => pending);
  return async (detail) => { finish(detail); await rendering; };
}
let complete = delayedDetail();
await Promise.resolve();
desk(claudeDesk);
let showing = showPanel(threadId);
href(bridge);
await complete(localDetail);
href(bridge);
send({ ...localDetail, link: native }); // same ID, wrong kind even on the latest request
await showing;
href(bridge);
complete = delayedDetail();
await Promise.resolve();
desk(localDesk);
showing = showPanel(threadId);
href();
await complete(claudeDesk);
href();
send({ ...localDetail, id: 'wrong', link: 'codex://threads/wrong' });
await showing;
href();
assert.strictEqual(shown.id, threadId);

const otherId = '019abcd0-1234-7123-89ab-0123456789ac';
const invalidLinks = {};
for (const [mismatch, detail] of [
  ['provider', claudeDesk],
  ['ID', { ...localDetail, id: otherId, link: 'codex://threads/' + otherId }],
]) {
  await openLocal();
  complete = delayedDetail();
  await Promise.resolve();
  showing = showPanel(threadId);
  send(detail);
  await showing;
  const afterMismatch = links();
  const publishedName = parts()[1].children[1].children[0].children[0];
  const showsOldReply = JSON.stringify(parts()).includes('Previous reply');
  await complete(localDetail);
  invalidLinks[mismatch] = { afterMismatch, afterOlderBody: links(), publishedName, showsOldReply };
}
assert.deepStrictEqual(invalidLinks, {
  provider: { afterMismatch: [], afterOlderBody: [], publishedName: 'Recipe import', showsOldReply: false },
  ID: { afterMismatch: [], afterOlderBody: [], publishedName: 'Recipe import', showsOldReply: false },
}, 'An invalid detail must clear the panel and bar the held older success');

for (const failure of [404, 500, 'network']) {
  await openLocal();
  complete = delayedDetail();
  await Promise.resolve();
  showing = showPanel(threadId);
  const request = requests.shift();
  if (failure === 'network') request.reject(new Error('offline'));
  else request.resolve({ status: failure, ok: false });
  await showing;
  href();
  assert.ok(!JSON.stringify(parts()).includes('Remote Control'));
  await complete(localDetail);
  href();
}

await openLocal();
complete = delayedDetail();
await Promise.resolve();
missed.set(threadId, 1);
await showPanel(threadId);
href();
await complete(localDetail);
href();
missed.delete(threadId);

await openLocal();
complete = delayedDetail();
await Promise.resolve();
showing = showPanel(threadId);
body(async () => ({ ...localDetail, message: 'Newer reply' }));
await showing;
await complete(localDetail);
assert.ok(JSON.stringify(parts()).includes('Newer reply'));

complete = delayedDetail();
await Promise.resolve();
showing = showPanel(threadId);
await complete(localDetail);
href(native);
send(localDetail);
await showing;
href(native);

for (const [child, family] of [[localDesk, 'opus'], [claudeDesk, 'codex-luna']]) {
  const parent = { ...oak, id: 'parent', name: 'Parent', family, action: child.action === 'codex' ? 'claude' : 'codex', subagents: [
    { id: threadId, family: family === 'opus' ? 'codex-luna' : 'opus', crossHost: true },
  ] };
  desk({ ...child, family: parent.subagents[0].family });
  showing = showPanel(threadId);
  send(child.action === 'codex' ? { ...localDetail, family: 'codex-luna' } : { ...child, family: 'opus' });
  await showing;
  href(child.action === 'codex' ? native : bridge);
  complete = delayedDetail();
  await Promise.resolve();
  desk(parent);
  await showPanel(threadId);
  href();
  assert.ok(JSON.stringify(parts()).includes('This agent is helping Parent.'));
  await complete(child.action === 'codex' ? localDetail : claudeDesk);
  href();
}

desk({ ...claudeDesk, team: [], link: 'https://claude.ai/code/project/chan_Demo' });
await showPanel(threadId);
href('https://claude.ai/code/project/chan_Demo');
desk();
await showPanel(threadId);
href('https://claude.ai/code/project/chan_Demo');
desk(localDesk);
showing = showPanel(threadId);
href();
send(localDetail);
await showing;
href(native);

function resetScene(reduced) {
  for (const map of [actors, missed, fades, nodes, visits]) map.clear();
  still.matches = reduced;
  seen = 'yes';
  panel.open = false;
  openId = shown = null;
  desk();
}

const kitchen = (...agents) => ({ rooms: [{ project: 'Kitchen', agents }], home: [] });
function poll(...agents) {
  data = withLeavers(kitchen(...agents));
  layout();
  cast();
  labels();
}

const nodesWith = (node, className) => [
  ...(node?.className === className ? [node] : []),
  ...(node?.children ?? []).flatMap((child) => typeof child === 'object' ? nodesWith(child, className) : []),
];
const helperLabels = () => nodesWith(roomLabels, 'helper').map((node) => node.dataset.for);
const panelText = () => JSON.stringify(parts());

for (const reduced of [false, true]) for (const child of [localDesk, claudeDesk]) {
  resetScene(reduced);
  const c = { ...child, id: 'c', state: 'Working' };
  const n = { ...oak, id: 'n', state: 'Working',
    family: c.family === 'opus' ? 'codex-luna' : 'opus' };
  const p = { ...c, id: 'p', name: 'Parent', action: c.action === 'codex' ? 'claude' : 'codex', subagents: [n] };
  const attached = { ...p, subagents: [{ ...c, crossHost: true }, n] };
  poll(p, c);
  roomLabel('c', 'before attachment');
  showing = showPanel('c');
  const before = { ...c, message: 'Previous reply' };
  send(before);
  await showing;
  complete = delayedDetail('c');
  await Promise.resolve();

  poll(attached);
  assert.deepStrictEqual(everyone().map((a) => a.id), ['p'], 'equal-art child leaves its desk on the first poll');
  assert.ok(!actors.has('c') && !missed.has('c'), 'attachment clears the desk actor and misses');
  assert.deepStrictEqual(helperLabels(), ['p/c', 'p/n']);
  assert.ok(actors.has('p/c'));
  await showPanel('c');
  assert.ok(panelText().includes('This agent is helping Parent.'));
  await complete(before);
  href();
  assert.ok(panelText().includes('This agent is helping Parent.'));
  assert.ok(!panelText().includes('Previous reply'));

  missed.set('p', 1);
  await showPanel('c');
  assert.ok(!panelText().includes('helping Parent'), 'missed parent cannot own the notice');
  missed.delete('p');
  attached.leaving = true;
  await showPanel('c');
  assert.ok(!panelText().includes('helping Parent'), 'leaving parent cannot own the notice');
  delete attached.leaving;
  await showPanel('c');
  assert.ok(panelText().includes('This agent is helping Parent.'));

  poll(c);
  roomLabel('c', 'first parent miss');
  assert.deepStrictEqual(everyone().find((a) => a.id === 'p')?.subagents, reduced ? undefined : [n], 'parent ghost keeps only native helpers');
  assert.ok(!actors.has('p/c') && !helperLabels().includes('p/c'), 'released child loses the helper actor immediately');
  showing = showPanel('c');
  send({ ...c, message: 'Back at the desk' });
  await showing;
  assert.ok(panelText().includes('Back at the desk') && !panelText().includes('helping Parent'));
  poll(c);
  assert.strictEqual(everyone().find((a) => a.id === 'p')?.leaving, reduced ? undefined : true);
  assert.strictEqual(!!actors.get('p/n')?.path.length, !reduced, 'native helper walks out on the second miss');
  poll(attached);
  assert.deepStrictEqual(everyone().map((a) => a.id), ['p']);
  assert.deepStrictEqual(helperLabels(), ['p/c', 'p/n']);
  assert.ok(actors.has('p/c') && !actors.has('c') && !actors.get('p').leaving);
  await showPanel('c');
  assert.ok(panelText().includes('This agent is helping Parent.') && !panelText().includes('Back at the desk'));
}

for (const reduced of [false, true]) for (const marker of [{}, {crossHost: false}, {crossHost: 1}, {crossHost: 'true'}]) {
  resetScene(reduced);
  const c = { ...localDesk, id: 'c', family: 'codex-luna', state: 'Working' };
  const p = { ...oak, id: 'p', name: 'Parent', action: 'claude', subagents: [] };
  poll(p, c);
  showing = showPanel('c');
  send(c);
  await showing;

  poll({ ...p, subagents: [{ ...c, ...marker }] });
  assert.strictEqual(missed.get('c'), reduced ? undefined : 1, 'native helper must not cancel the first desk miss');
  assert.deepStrictEqual(helperLabels(), ['p/c']);
  await showPanel('c');
  assert.ok(panelText().includes('This agent has closed.') && !panelText().includes('helping Parent'));
  poll(p);
  assert.strictEqual(everyone().find((a) => a.id === 'c')?.leaving, reduced ? undefined : true);
  const nativeHelper = actors.get('p/c');
  if (reduced) assert.strictEqual(nativeHelper, undefined);
  else assert.ok(nativeHelper?.leaving && nativeHelper.path.length === 1, 'native helper walks out while its room stays');

  resetScene(reduced);
  const unmarked = { ...c, ...marker };
  poll({ ...p, subagents: [unmarked] });
  poll();
  assert.deepStrictEqual(everyone().find((a) => a.id === 'p')?.subagents, reduced ? undefined : [unmarked], 'parent ghost keeps a helper without a true marker');
}

resetScene(false);
const iris = { ...ivy, id: 'iris', name: 'Weave', family: 'codex-iris', model: 'Codex Iris 6.2', action: 'codex', subagents: [] };
const irisParent = { ...oak, subagents: [iris] };
poll(irisParent, iris);
const irisPlate = roomLabel('iris', 'unpainted model').button;
assert.deepStrictEqual(nodesWith(irisPlate, 'line')[0].children[0].children[0], 'Iris');
assert.deepStrictEqual(nodesWith(nodesWith(roomLabels, 'helper')[0], 'line')[0].children[0], 'Iris');
showing = showPanel('iris');
send(iris);
await showing;
assert.ok(panelText().includes('Iris 6.2') && !panelText().includes('Codex Iris'));
data.today = { seconds: 60, projects: [{ project: 'Kitchen', seconds: 60, agents: [iris] }] };
assert.ok(JSON.stringify(LISTS['#today']()).includes('Weave · Iris'));

function paeth(left, above, upperLeft) {
  const prediction = left + above - upperLeft;
  const dl = Math.abs(prediction - left), da = Math.abs(prediction - above);
  const du = Math.abs(prediction - upperLeft);
  if (dl <= da && dl <= du) return left;
  return da <= du ? above : upperLeft;
}

function checkTeamPicture(path) {
  const width = 2360, height = 1640, stride = width * 3 + 1;
  assert.ok(statSync(path).size <= 16 * 1024 * 1024, 'team PNG exceeds 16 MiB');
  const png = readFileSync(path);
  assert.strictEqual(png.subarray(0, 8).toString('hex'), '89504e470d0a1a0a', 'team PNG signature');
  assert.ok(png.length >= 33 && png.readUInt32BE(8) === 13 &&
    png.toString('ascii', 12, 16) === 'IHDR', 'team PNG first chunk must be a complete IHDR');
  assert.strictEqual(png.readUInt32BE(16), width, 'team PNG width');
  assert.strictEqual(png.readUInt32BE(20), height, 'team PNG height');
  assert.deepStrictEqual([...png.subarray(24, 29)], [8, 2, 0, 0, 0], 'team PNG must be non-interlaced RGB8');

  const chunks = [];
  let offset = 8, ended = false;
  while (offset < png.length) {
    assert.ok(offset + 12 <= png.length, 'team PNG truncated chunk header or CRC');
    const size = png.readUInt32BE(offset), type = png.toString('ascii', offset + 4, offset + 8);
    const start = offset + 8, end = start + size;
    assert.ok(end + 4 <= png.length, `team PNG truncated ${type} chunk`);
    // Node 16.0.0 lacks zlib.crc32. PNG covers the chunk type and payload.
    let crc = 0xffffffff;
    for (let i = offset + 4; i < end; i++) {
      crc ^= png[i];
      for (let bit = 0; bit < 8; bit++) {
        crc = (crc >>> 1) ^ ((crc & 1) ? 0xedb88320 : 0);
      }
    }
    assert.strictEqual((~crc) >>> 0, png.readUInt32BE(end), `team PNG ${type} CRC mismatch`);
    if (type === 'IHDR') assert.strictEqual(offset, 8, 'team PNG duplicate IHDR');
    offset = end + 4;
    if (type === 'IDAT') chunks.push(png.subarray(start, end));
    if (type === 'IEND') {
      assert.strictEqual(size, 0, 'team PNG IEND must be empty');
      ended = true;
      break;
    }
  }
  assert.ok(ended && offset === png.length, 'team PNG must end at IEND');
  const compressed = Buffer.concat(chunks);
  assert.ok(compressed.length > 0, 'team PNG missing image data');
  const pixels = inflateSync(compressed, { maxOutputLength: height * stride });
  assert.strictEqual(pixels.length, height * stride, 'team PNG inflated row length');

  const coatRGB = parseInt(coat.slice(1), 16), headsetRGB = parseInt(headset.slice(1), 16);
  let hasCoat = false, hasHeadset = false;
  for (let y = 0; y < height; y++) {
    const row = y * stride, filter = pixels[row];
    assert.ok(filter <= 4, `team PNG invalid filter ${filter} on row ${y}`);
    if (filter !== 0) {
      for (let i = 1; i < stride; i++) {
        const at = row + i, left = i > 3 ? pixels[at - 3] : 0;
        const above = y > 0 ? pixels[at - stride] : 0;
        const upperLeft = y > 0 && i > 3 ? pixels[at - stride - 3] : 0;
        switch (filter) {
          case 1: pixels[at] += left; break;
          case 2: pixels[at] += above; break;
          case 3: pixels[at] += Math.floor((left + above) / 2); break;
          case 4: pixels[at] += paeth(left, above, upperLeft); break;
        }
      }
    }
    if (y < 206 || y > 301) continue;
    for (let x = 1594; x <= 1773; x++) {
      const color = pixels.readUIntBE(row + 1 + x * 3, 3);
      if (color === headsetRGB) hasHeadset = true;
      if (color === coatRGB) hasCoat = true;
    }
  }
  assert.ok(hasHeadset, 'team portrait coordinator headset is missing');
  assert.ok(hasCoat, 'team portrait coordinator violet coat is missing');
}

const lobbyRooms = ['Library', 'Garden'].map((project, i) => {
  const workers = desks.slice(1, 4).map((a) => ({ ...a, id: project + a.id }));
  const lead = { ...boss, id: project + boss.id, team: [workers[0].id] };
  Object.assign(workers[0], { state: 'Needs you', since: i + 1, lead: lead.id });
  return { project, agents: [...workers, lead] };
});
data.rooms = lobbyRooms;
document.documentElement.clientWidth = 320;
innerHeight = 568;
direct();
layout();
assert.strictEqual(plan.calls, 2, 'both questions fit on the phone');
assert.deepStrictEqual([...visits.values()].map(({ kind }) => kind), ['ask', 'ask']);
const before = callSpots();
visits.clear();
layout();
assert.deepStrictEqual(callSpots(), before, 'linked calls keep their rectangles without active visits');
for (const { agents } of lobbyRooms) agents[3].team = [agents[1].id];
layout();
const unlinked = callSpots();
for (const [k, spot] of before.entries()) {
  assert.strictEqual(unlinked[k].width, 61, 'an unlinked phone call uses the full row');
  assert.strictEqual(spot.width, unlinked[k].width - BESIDE, 'a linked phone call leaves room beside the caller');
  assert.strictEqual(spot.x, unlinked[k].x + BESIDE);
  assert.strictEqual(spot.left, unlinked[k].left + BESIDE);
}

document.documentElement.clientWidth = 820;
innerHeight = 1180;
lobbyRooms[1].agents[0].state = 'Working';
layout();
assert.strictEqual(plan.scale, 4, 'one unlinked portrait call keeps large pixels');
lobbyRooms[1].agents[0].state = 'Needs you';
layout();
assert.strictEqual(plan.scale, 4, 'two unlinked portrait calls keep large pixels');
assert.strictEqual(plan.calls, 1, 'the second unlinked portrait caller waits at its desk');

for (const room of lobbyRooms) {
  room.agents[3].team = [room.agents[0].id];
  layout();
  assert.strictEqual(plan.scale, 4, 'mixed and linked portrait pairs keep large pixels');
  assert.strictEqual(plan.calls, 1, 'linked portrait overflow stays at its desk');
}

const [first, second, third] = lobbyRooms.map(({ agents }) => agents[0]).concat(lobbyRooms[1].agents[1]);
const [firstLead, secondLead] = lobbyRooms.map(({ agents }) => agents[3]);
third.state = 'Needs you';
third.since = 3;
secondLead.team = [third.id];
const originalPack = pack;
let trial;
pack = (...args) => {
  const packed = originalPack(...args);
  if (args[0] === 5 && !trial) trial = [args[3], packed.calls];
  return packed;
};
function scaleFive(width, allowances, calls) {
  document.documentElement.clientWidth = width;
  innerHeight = 820;
  trial = null;
  layout();
  assert.deepStrictEqual(trial, [allowances, calls], `scale-5 prefix at ${width}px`);
}
scaleFive(1180, [BESIDE, 0, BESIDE], 2);
scaleFive(1130, [BESIDE, 0, BESIDE], 2);
scaleFive(1125, [BESIDE, 0, BESIDE], 1);
secondLead.team = ['stale'];
scaleFive(1180, [BESIDE, 0, 0], 2);
firstLead.leaving = true;
scaleFive(1180, [0, 0, 0], 2);
delete firstLead.leaving;
firstLead.team = ['stale', second.id, first.id];
second.since = first.since;
scaleFive(1180, [0, BESIDE, 0], 2);
direct();
assert.strictEqual(visits.get(firstLead.id).id, second.id, 'tied visit follows team order');
delete first.since;
scaleFive(1180, [BESIDE, 0, 0], 2);
direct();
assert.strictEqual(visits.get(firstLead.id).id, first.id, 'a missing timestamp counts as zero');
for (const caller of [first, second, third]) caller.state = 'Working';
scaleFive(1180, [], 0);
pack = originalPack;

const win = (used, resets, seen) => ({ used, resets, seen });
const rowsOf = (usage, now = 100) => usageRows({ usage }, now);
const claudeWith = (extra) => rowsOf([{ provider: 'claude', limits: { hours: win(0, 101), ...extra } }]);
const kept = claudeWith({ week: win(50, 200) })[0].windows;
assert.deepStrictEqual(kept.map(({ key, short, used, wording, old, asOf }) => [key, short, used, wording, old, asOf]),
  [['hours', '5h', 0, 'used', true, 'as of an unknown time'], ['week', '7d', 50, 'used', true, 'as of an unknown time']], 'a reported 0% stays, and a reading with no time is old');
for (const bad of [null, NaN, -1, 101, '5', undefined]) {
  assert.deepStrictEqual(claudeWith({ week: win(bad, 200) })[0].windows.map((w) => w.key), ['hours'], `used ${bad} is dropped alone`);
}
for (const resets of [undefined, 100, 99, NaN, 1e13, 1e16]) {
  assert.deepStrictEqual(claudeWith({ week: win(50, resets) })[0].windows.map((w) => w.key), ['hours'], `resets ${resets} is dropped alone`);
}
assert.deepStrictEqual(claudeWith({ week: win(50, 253402300799) })[0].windows.map((w) => w.key), ['hours', 'week'], 'the last second of 9999 stays');
assert.deepStrictEqual(claudeWith({ week: win(50, 253402300800) })[0].windows.map((w) => w.key), ['hours'], 'the first second of 10000 drops');
assert.deepStrictEqual(rowsOf([]), []);
// A Claude reading is old at 3600 seconds, and an unknown or impossible time counts as old without throwing. Codex is never old.
const seenAt = (seen, provider = 'claude') => rowsOf([{ provider, limits: { week: win(50, 1e6, seen) } }], 100000)[0].windows[0];
for (const [seen, old] of [[100000 - 3540, false], [100000 - 3600, true], [100000 - 3660, true], [100005, false]]) {
  assert.strictEqual(seenAt(seen).old, old, `seen ${seen - 100000}`);
}
for (const [seen, old] of [[100299, false], [100301, true]]) {
  assert.deepStrictEqual([seenAt(seen).old, seenAt(seen).asOf === 'as of an unknown time'], [old, old], `seen ${seen - 100000}`);
}
assert.match(seenAt(100005).asOf, /^as of (?!an unknown time)\\S/, 'a time just after the snapshot shows itself');
for (const seen of [null, '5', NaN, -1, 1e300, undefined]) {
  assert.deepStrictEqual([seenAt(seen).old, seenAt(seen).asOf], [true, 'as of an unknown time'], `seen ${seen}`);
}
assert.deepStrictEqual(rowsOf([{ provider: 'claude', limits: { week: win(50, 253402300799, 253402300800) } }], 253402300700)[0].windows[0].asOf, 'as of an unknown time', 'a reading time past 9999 is unknown');
assert.deepStrictEqual([seenAt(100000 - 172800, 'codex').old, seenAt(100000 - 172800, 'codex').asOf], [false, ''], 'Codex never dims');
const codex = rowsOf([{ provider: 'codex', limits: { week: win(0, 300) } }])[0];
assert.deepStrictEqual([codex.name, codex.windows[0].wording, codex.announcesLimits], ['Codex', 'reported', true]);
assert.strictEqual(usageRows({ now: 150, usage: [{ provider: 'claude', limits: { hours: win(1, 120), week: win(1, 160) } }] })[0].windows.length, 1,
  'without a time, the snapshot clock decides');

// Every Unicode comma goes from the reset text, not only the ASCII one.
const formatDescriptor = Object.getOwnPropertyDescriptor(Intl.DateTimeFormat.prototype, 'format');
for (const comma of commas) {
  Object.defineProperty(Intl.DateTimeFormat.prototype, 'format', { configurable: true, get: () => () => `Tue${comma} 11:00` });
  assert.strictEqual(claudeWith({})[0].windows[0].when, 'Tue 11:00', `U+${comma.codePointAt(0).toString(16)}`);
}
Object.defineProperty(Intl.DateTimeFormat.prototype, 'format', formatDescriptor);

// limitClock: page time is the snapshot's clock aged by the browser, never backward, re-anchored by a new snapshot.
const realNow = globalThis.Date.now;
const at = (seconds) => { globalThis.Date.now = () => seconds * 1000; };
const clock = limitClock(), soon = { now: 100, usage: [{ provider: 'claude', limits: { hours: win(10, 130) } }] };
at(1000);
clock.arm(clock.rows(soon));
assert.strictEqual(clock.expired(soon), false, 'a window before its reset');
at(1029);
assert.strictEqual(clock.expired(soon), false, 'one second before the reset');
at(1030);
clock.rows(soon);
assert.strictEqual(clock.expired(soon), true, 'a panel reading the rows does not move the expiry');
at(1010);
assert.strictEqual(clock.expired(soon), true, 'the browser clock moving back does not bring a window back');
const renewed = { now: 50, usage: soon.usage };
clock.arm(clock.rows(renewed));
assert.strictEqual(clock.expired(renewed), false, 'a new snapshot re-anchors the clock');
const fresh = { now: 100, usage: [{ provider: 'claude', limits: { hours: win(10, 100000, 40) } }] };
const turn = limitClock();
at(1000);
turn.arm(turn.rows(fresh));
at(1000 + 3539);
assert.strictEqual(turn.expired(fresh), false, 'a fresh reading, one second before it turns old');
at(1000 + 3540);
assert.strictEqual(turn.expired(fresh), true, 'a reading turns old without a new snapshot');
globalThis.Date.now = realNow;

// A real locale whose date format holds a comma that is not ASCII: Tigrinya, in a fresh copy of today.js.
const Format = Intl.DateTimeFormat;
let ti;
try {
  Intl.DateTimeFormat = function (locales, options) { return new Format(locales?.length ? locales : 'ti', options); };
  ti = await import('./today.js?ti');
} finally { Intl.DateTimeFormat = Format; }
const raw = new Format('ti', { weekday: 'short', hour: '2-digit', minute: '2-digit' }).format(471600e3);
assert.ok(raw.includes('\u1363'), raw);
assert.strictEqual(ti.usageRows({ usage: [{ provider: 'claude', limits: { hours: win(1, 471600) } }] }, 0)[0].windows[0].when, raw.replace('\u1363', ''));

checkTeamPicture(process.argv[2]);
console.log('ok');
"""
    web = Path(__file__).resolve().parents[1] / "web"
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        (root / "package.json").write_text('{"type":"module"}', encoding="utf-8")
        for name in ("art.js", "bubbles.js", "panel-action.js", "spotlight.js", "today.js"):
            shutil.copyfile(web / name, root / name)
        source = (web / "studio.js").read_text(encoding="utf-8")
        commas = "".join(chr(c) for c in range(sys.maxunicode + 1) if unicodedata.category(chr(c)) == "Po" and "COMMA" in unicodedata.name(chr(c), ""))
        assert len(commas) == 26, commas
        (root / "check.mjs").write_text("\n".join((browser, source, f"const commas = {json.dumps(commas)};", assertions)), encoding="utf-8")
        result = subprocess.run(
            [node, "check.mjs", str(web.parent / "docs" / "team.png")],
            cwd=root, capture_output=True, text=True, timeout=10,
        )
        assert result.returncode == 0, f"Node exited {result.returncode}\n{result.stdout}{result.stderr}"
        assert result.stdout.strip() == "ok", result.stdout


def test_old_dial_stays_visible():
    """The old dial is dimmer than the live one, but its face and arc stay distinct on both boards."""
    def lum(hex_):
        rgb = [int(hex_[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        r, g, b = [v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4 for v in rgb]
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    def ratio(a, b):
        hi, lo = sorted((lum(a), lum(b)), reverse=True)
        return (hi + 0.05) / (lo + 0.05)

    face, arc, high, ink = re.search(r"OLD_DIAL = \[('#\w+'), ('#\w+'), ('#\w+'), ('#\w+')\]", (WEB / "art.js").read_text()).groups()
    face, arc, high, ink = (c.strip("'") for c in (face, arc, high, ink))
    css = (WEB / "studio.css").read_text()
    day, evening = (re.search(rf"--board: (#\w+)", part).group(1) for part in css.split(".evening {"))
    assert min(ratio(face, day), ratio(face, evening)) >= 1.5
    assert min(ratio(arc, face), ratio(high, face), ratio(ink, face)) >= 3
    cream = re.search(r"CREAM = '(#\w+)'", (WEB / "art.js").read_text()).group(1)
    assert ratio(face, cream) > 1.5   # dimmer than the live face
    old_text = re.findall(r"--board-ink-old: (#\w+)", css)
    assert ratio(old_text[0], day) >= 4.5 and ratio(old_text[1], evening) >= 4.5


def test_labels_need_node_in_ci():
    no_node = (mock.patch("shutil.which", return_value=None), mock.patch("importlib.util.find_spec", return_value=None))
    old_node = (mock.patch("shutil.which", return_value="/bin/node"), mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 77, "unsupported ??=\n", "")))
    for patches in (no_node, old_node):
        with contextlib.ExitStack() as stack:
            [stack.enter_context(p) for p in patches]
            with mock.patch.dict(os.environ, {"CI": "true"}):
                try:
                    test_labels()
                except AssertionError as error:
                    assert "in CI" in str(error), error
                else:
                    raise AssertionError("test_labels passed in CI without a usable Node")
            environ = {k: v for k, v in os.environ.items() if k != "CI"}
            with mock.patch.dict(os.environ, environ, clear=True), contextlib.redirect_stderr(io.StringIO()) as err:
                assert test_labels() is None
            assert err.getvalue().startswith("test_labels skipped"), err.getvalue()
