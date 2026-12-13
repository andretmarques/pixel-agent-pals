import importlib.util
import re
import shutil
import subprocess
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
        return

    source = (Path(__file__).resolve().parents[1] / "web/studio.js").read_text(encoding="utf-8")
    assert "${a.name} · ${familyLabel(a.family)}" in source, "The Today row must use familyLabel(a.family)"
    functions = []
    for name in ("el", "modelMark", "familyLabel"):
        match = re.search(rf"^function {name}\(.*?^\}}", source, re.MULTILINE | re.DOTALL)
        assert match, f"{name} must stay a function declaration in web/studio.js"
        functions.append(match[0])

    script = "\n".join(functions) + """
const assert = require('node:assert/strict');
const document = { createElement: () => ({
  className: '', children: [], append(...children) { this.children.push(...children); },
}) };
for (const [model, expected] of [
  ['Unknown model', 'Unknown'], ['Opus 5.5', 'Opus'],
  ['Codex Astra', 'Codex Astra'], ['Codex Astra 6.3', 'Codex Astra'],
  ['5.5 Opus', '5.5 Opus'], ['Opus', 'Opus'], ['', ''],
]) {
  const children = modelMark({ model }).children;
  const version = children.at(-1);
  assert.equal(version.className, 'version', model);
  const head = children.slice(0, -1).join('');
  assert.equal(head, expected, model);
  assert.equal((head + version.children.join('')).trim(), model);
}
for (const [family, expected] of [['codex-astra', 'Codex Astra'], ['codex', 'Codex'], ['opus', 'Opus']]) {
  assert.equal(familyLabel(family), expected, family);
}
console.log('ok');
"""
    result = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok", result.stdout
