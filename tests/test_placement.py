"""Check that literal fixture replacements reach a production lookup."""
import ast
import symtable
from pathlib import Path


def module_imports(tree, modules):
    # Shortcut: file-level aliases, with shadowed names reviewed at the call site.
    return {entry.asname or entry.name: entry.name
            for node in ast.walk(tree) if isinstance(node, ast.Import)
            for entry in node.names if entry.name in modules}


def module_at(node, imports, project_imports):
    if isinstance(node, ast.Name):
        return imports.get(node.id)
    if isinstance(node, ast.Attribute):
        owner = module_at(node.value, imports, project_imports)
        return project_imports.get(owner, {}).get(node.attr)


def globals_read(table):
    yield from (symbol.get_name() for symbol in table.get_symbols()
                if symbol.is_global() and symbol.is_referenced())
    for child in table.get_children():
        yield from globals_read(child)


def production_reads(file, source, tree, project_imports):
    owner = file.stem
    imports = project_imports[owner]
    if any(isinstance(node, ast.ImportFrom) and node.module == "__future__"
           and any(entry.name == "annotations" for entry in node.names) for node in tree.body):
        # Keep annotated bindings for symtable, dropping expressions postponed by the future import.
        tree = ast.parse(source, filename=str(file))
        for node in ast.walk(tree):
            if isinstance(node, (ast.AnnAssign, ast.arg)) and node.annotation is not None:
                node.annotation = ast.Constant(None)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.returns is not None:
                node.returns = ast.Constant(None)
        source = ast.unparse(tree)
    for name in globals_read(symtable.symtable(source, str(file), "exec")):
        yield owner, name
    # Real detail uses source = agents. Only substitute sources reach source.snapshot().
    real_source = next((module_at(node.value, imports, project_imports)
                        for node in tree.body if isinstance(node, ast.Assign)
                        and any(isinstance(t, ast.Name) and t.id == "source" for t in node.targets)), None)
    for node in ast.walk(tree):
        if isinstance(node, ast.AugAssign):
            attribute = node.target
        elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load):
            attribute = node
        else:
            continue
        if not isinstance(attribute, ast.Attribute):
            continue
        value = attribute.value
        module = module_at(value, imports, project_imports)
        if (owner == "server" and attribute.attr == "detail"
                and isinstance(value, ast.Name) and value.id == "source"):
            module = real_source
        if module:
            yield module, attribute.attr


def dotted(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{dotted(node.value)}.{node.attr}"


def literal(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value


def replacements(tree, imports, project_imports):
    # Shortcut: literal replacements only. Review computed targets and shared-object mutations at their call sites.
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store):
            module = module_at(node.value, imports, project_imports)
            if module:
                yield node.lineno, module, node.attr
        if not isinstance(node, ast.Call):
            continue
        method = dotted(node.func)
        if method not in ("mock.patch", "mock.patch.object", "mock.patch.multiple", "hold"):
            continue
        keywords = {keyword.arg: keyword.value for keyword in node.keywords}
        target_key, name_key = ("module", "name") if method == "hold" else ("target", "attribute")
        target = node.args[0] if node.args else keywords.get(target_key)
        if method == "mock.patch":
            path = literal(target)
            if path:
                module, _, name = path.partition(".")
                if module in project_imports and name.isidentifier():
                    yield node.lineno, module, name
            continue
        module = module_at(target, imports, project_imports)
        if method == "mock.patch.multiple" and module is None:
            module = literal(target)
        if module not in project_imports:
            continue
        if method == "mock.patch.multiple":
            for name in keywords:
                if name not in (None, "target", "spec", "create", "spec_set", "autospec", "new_callable"):
                    yield node.lineno, module, name
        elif method == "mock.patch.object" or module == "places":
            attribute = node.args[1] if len(node.args) > 1 else keywords.get(name_key)
            name = literal(attribute)
            if name is not None:
                yield node.lineno, module, name


def test_fixture_placement():
    root = Path(__file__).resolve().parents[1]
    sources = {p: p.read_text() for p in root.glob("*.py")}
    trees = {p: ast.parse(source, filename=str(p)) for p, source in sources.items()}
    modules = {p.stem for p in trees}
    project_imports = {p.stem: module_imports(tree, modules) for p, tree in trees.items()}
    reads = {read for p, tree in trees.items() for read in production_reads(p, sources[p], tree, project_imports)}

    sites, missing = set(), []
    for p in [*(root / "tests").glob("test_*.py"), root / "_tools/pictures.py"]:
        tree = ast.parse(p.read_text(), filename=str(p))
        for line, module, name in replacements(tree, module_imports(tree, modules), project_imports):
            sites.add((module, name))
            if (module, name) not in reads:
                missing.append(f"{p.relative_to(root)}:{line}: {module}.{name}")
    assert {("places", "HISTORY"), ("agents", "recap")} <= sites, sites
    assert not missing, "\n".join(sorted(missing))


def test_placement_literal_module_patches():
    project_imports = {"agents": {}}
    tree = ast.parse('mock.patch.multiple("agents", snapshot=None, create=True)\n'
                     'mock.patch.multiple("unittest.mock", sentinel=None)\n')
    assert list(replacements(tree, {}, project_imports)) == [(1, "agents", "snapshot")]


def test_placement_keyword_patches():
    project_imports = {"agents": {}}
    cases = (
        'mock.patch(target="agents.snapshot")',
        'mock.patch.object(agents, attribute="snapshot")',
        'mock.patch.object(target=agents, attribute="snapshot")',
        'mock.patch.multiple(target=agents, snapshot=None, create=True)',
        'mock.patch.multiple(target="agents", snapshot=None, spec=True)',
    )
    missed = []
    for call in cases:
        sites = list(replacements(ast.parse(call), {"agents": "agents"}, project_imports))
        if sites != [(1, "agents", "snapshot")]:
            missed.append((call, sites))
    assert not missed, missed


def test_placement_hold_arguments():
    project_imports = {"places": {}, "agents": {}}
    tree = ast.parse(
        'import places, agents\n'
        'hold(places, "room", "sid")\n'
        'hold(places, name="room", at="sid")\n'
        'hold(module=places, name="room", at="sid")\n'
        'hold(at="sid", name="room", module=places)\n'
        'hold(module=agents, name="room", at="sid")\n'
        'hold(places, name=selected, at="sid")\n'
    )
    imports = module_imports(tree, project_imports)
    sites = list(replacements(tree, imports, project_imports))
    assert sites == [(line, "places", "room") for line in range(2, 6)], sites


def test_placement_postponed_annotations():
    source = (
        "from __future__ import annotations\n"
        "import agents as reader\n"
        "value: reader.variable_hint = reader.value\n"
        "def build(item: reader.parameter_hint = reader.default) -> reader.return_hint:\n"
        "    other: local_hint = item\n"
        "    return reader.live, other\n"
    )
    project_imports = {"agents": {}, "example": {"reader": "agents"}}
    reads = set(production_reads(Path("example.py"), source, ast.parse(source), project_imports))
    assert {name for module, name in reads if module == "agents"} == {"value", "default", "live"}, reads
    assert ("example", "local_hint") not in reads, reads


def test_placement_augmented_assignment():
    source = "import agents as reader\nreader.counter += reader.delta\nreader.write_only = 0\n"
    project_imports = {"agents": {}, "example": {"reader": "agents"}}
    reads = set(production_reads(Path("example.py"), source, ast.parse(source), project_imports))
    assert {name for module, name in reads if module == "agents"} == {"counter", "delta"}, reads
