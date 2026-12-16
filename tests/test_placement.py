"""Check that literal fixture replacements reach a production lookup."""
import ast
import symtable
from pathlib import Path


def module_imports(tree, modules):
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
    for name in globals_read(symtable.symtable(source, str(file), "exec")):
        yield owner, name
    # Real detail uses source = agents. Only substitute sources reach source.snapshot().
    real_source = next((module_at(node.value, imports, project_imports)
                        for node in tree.body if isinstance(node, ast.Assign)
                        and any(isinstance(t, ast.Name) and t.id == "source" for t in node.targets)), None)
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load):
            module = module_at(node.value, imports, project_imports)
            if owner == "server" and node.attr == "detail" and isinstance(node.value, ast.Name) and node.value.id == "source":
                module = real_source
            if module:
                yield module, node.attr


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
        if not isinstance(node, ast.Call) or not node.args:
            continue
        method = dotted(node.func)
        if method == "mock.patch":
            target = literal(node.args[0])
            if target:
                module, _, name = target.partition(".")
                if module in project_imports and name.isidentifier():
                    yield node.lineno, module, name
            continue
        if method not in ("mock.patch.object", "mock.patch.multiple", "hold"):
            continue
        module = module_at(node.args[0], imports, project_imports)
        if not module:
            continue
        if method == "mock.patch.multiple":
            for keyword in node.keywords:
                if keyword.arg not in (None, "spec", "create", "spec_set", "autospec", "new_callable"):
                    yield node.lineno, module, keyword.arg
        elif len(node.args) > 1 and (method == "mock.patch.object" or module == "places"):
            name = literal(node.args[1])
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
