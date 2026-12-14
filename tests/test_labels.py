import importlib.util
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def test_labels():
    node = shutil.which("node")
    if not node:
        playwright = importlib.util.find_spec("playwright")
        if playwright and playwright.origin:
            bundled = Path(playwright.origin).parent / "driver" / "node"
            if bundled.is_file():
                node = str(bundled)
    if not node:
        print("test_labels skipped: Node is unavailable", file=sys.stderr)
        return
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
        print("test_labels skipped: Node does not support ??=", file=sys.stderr)
        return
    assert capability.returncode == 0, f"Node probe exited {capability.returncode}\n{capability.stdout}{capability.stderr}"

    browser = """
import assert from 'assert';
const noop = () => {};
const context = {
  save: noop, restore: noop, translate: noop, beginPath: noop,
  rect: noop, clip: noop, fillRect: noop, drawImage: noop,
};
const createElement = (tag) => ({
  tag, className: '', children: [], dataset: {}, style: {},
  append(...children) { this.children.push(...children); },
  replaceChildren(...children) { this.children = children; },
  addEventListener: noop,
  setAttribute: noop,
  classList: { toggle: noop },
  getContext: () => context,
});
globalThis.document = {
  createElement, hidden: true, documentElement: { clientWidth: 320 },
  querySelector: () => createElement(), querySelectorAll: () => [],
  addEventListener: noop,
};
const addEventListener = noop, setInterval = noop, requestAnimationFrame = noop;
const localStorage = { getItem: () => null, setItem: noop };
const location = { search: '' }, navigator = {};
const innerHeight = 640, getComputedStyle = () => ({ fontSize: '16px' });
const matchMedia = () => ({ matches: false });
const Date = class extends globalThis.Date { getHours() { return 12; } };
"""
    assertions = """
const ivy = { id: 'ivy', name: 'Ivy', state: 'Idle', model: 'Codex Astra 6.3', family: 'codex-astra', seconds: 60 };
const oak = { id: 'oak', name: 'Oak', state: 'Idle', model: 'Opus 5.5', family: 'opus', seconds: 60 };
for (const [model, expected, suffix, agent = { id: model, model, state: 'Idle' }] of [
  ['Unknown model', 'Unknown'], [oak.model, 'Opus', ' 5.5', oak],
  ['Codex Astra', 'Codex Astra'], [ivy.model, 'Codex Astra', ' 6.3', ivy],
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
  assert.strictEqual((head + tail).trim(), model);
  if (suffix !== undefined) assert.strictEqual(tail, suffix, model);
}
for (const [family, expected] of [['codex-astra', 'Codex Astra'], ['codex', 'Codex'], ['opus', 'Opus']]) {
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
assert.deepStrictEqual(todayLabels, ['Ivy · Codex Astra', 'Oak · Opus']);
console.log('ok');
"""
    web = Path(__file__).resolve().parents[1] / "web"
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        (root / "package.json").write_text('{"type":"module"}', encoding="utf-8")
        shutil.copyfile(web / "art.js", root / "art.js")
        source = (web / "studio.js").read_text(encoding="utf-8")
        (root / "check.mjs").write_text("\n".join((browser, source, assertions)), encoding="utf-8")
        result = subprocess.run([node, "check.mjs"], cwd=root, capture_output=True, text=True, timeout=10)
        assert result.returncode == 0, f"Node exited {result.returncode}\n{result.stdout}{result.stderr}"
        assert result.stdout.strip() == "ok", result.stdout
