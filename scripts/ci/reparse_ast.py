#!/usr/bin/env python3
"""Which functions a reparse pass can reach, read off the source AST.

From ROOTS the walk follows every call it can resolve into
PARSE_SURFACE_MODULES. Its unit is the function: one the corpus never reaches is
the finding, and a nested ``def`` belongs to the function around it.

It fails closed: an unreadable module, a missing root or a call it cannot
resolve raises (``reparse_bindings.unresolved``: an unbound bare name, a
parameter, a call of a call's result, a subscript of neither a Name nor an
Attribute). The known hole: a method call on a receiver other than ``self`` or an
imported module is not seen, since that needs types.
"""
from __future__ import annotations

import ast
import importlib
import sys
from pathlib import Path
from typing import TypeGuard

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
# pylint: disable-next=wrong-import-position
from reparse_bindings import unresolved  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# The walk stops at this set. The helpers the pass calls (pricing, turn_flags,
# tool_errors, prompt_gate, json_shape) are left out on purpose: they are not parse paths.
PARSE_SURFACE_MODULES = (
    'agent_sidecar',
    'bash_churn',
    'kimi_content',
    'key_layout',
    'parse',
    'parse_collection',
    'parse_tool_rows',
    'codex_tool_rows',
    'kimi_tool_rows',
    'parse_codex',
    'parse_common',
    'parse_kimi',
    'parse_lanes',
)

# The first three make up the pass (reparse_phases' partition); claudit_shell calls
# the last. Each is named in the module that defines it, whose code object the pass runs.
ROOTS = (
    ('parse', 'parse_file'),
    ('parse_lanes', 'sniff_format'),
    ('agent_sidecar', 'apply_agent_sidecar'),
    ('bash_churn', '_python_scan'),
)


def _qualname(prefix: str, name: str) -> str:
    return f'{prefix}.{name}' if prefix else name


def _is_def(node: ast.AST) -> TypeGuard[ast.FunctionDef | ast.AsyncFunctionDef]:
    return isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))


def _trees(root: Path) -> dict:
    if not PARSE_SURFACE_MODULES:
        raise ValueError('the surface module list is empty')
    trees = {}
    for name in PARSE_SURFACE_MODULES:
        path = root / 'backend' / f'{name}.py'
        if not path.exists():
            raise ValueError(f'the surface module is missing: {path}')
        trees[name] = ast.parse(path.read_text(encoding='utf-8'),
                                filename=str(path))
    return trees


def _defines(tree: ast.Module) -> set:
    """Functions, classes and `Class.method`: a class never instantiated is a parse path the corpus never exercises."""
    names = set()
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            names.add(node.name)
            names.update(_qualname(node.name, item.name)
                         for item in node.body if _is_def(item))
        elif _is_def(node):
            names.add(node.name)
    return names


def _methods(tree: ast.Module) -> dict:
    """Class name -> the qualnames of its methods."""
    return {node.name: [_qualname(node.name, item.name)
                        for item in node.body if _is_def(item)]
            for node in tree.body if isinstance(node, ast.ClassDef)}


def _module_aliases(tree: ast.Module) -> dict:
    """Local name -> surface module, for the imports that bind a module."""
    aliases = {}
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module == 'backend':
            for alias in node.names:
                if alias.name in PARSE_SURFACE_MODULES:
                    aliases[alias.asname or alias.name] = alias.name
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith('backend.'):
                    target = alias.name.split('.', 1)[1]
                    if target in PARSE_SURFACE_MODULES:
                        aliases[alias.asname or alias.name] = target
    return aliases


def _reference(node: ast.AST, aliases: dict):
    """(module, qualname) for a bare `mod.func` reference, else None."""
    if not isinstance(node, ast.Attribute):
        return None
    if not isinstance(node.value, ast.Name):
        return None
    target = aliases.get(node.value.id)
    return None if target is None else (target, node.attr)


def _item_reference(item: ast.AST, aliases: dict, module: str,
                    defined: set):
    """(module, qualname) for one entry of a function table: `other.mod.func` or this module's own `func`."""
    if isinstance(item, ast.Name) and item.id in defined:
        return (module, item.id)
    return _reference(item, aliases)


def _containers(tree: ast.Module, aliases: dict, module: str,
                defined: dict) -> dict:
    """Local name -> the functions a table of them holds: ``parse.LANE_PARSERS[fmt](...)`` calls all three lane parsers.

    Tables built inside a function count too, and two of one name are merged: that
    can add a function to the surface, never drop one.
    """
    found = {}
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Assign, ast.AnnAssign)):
            continue
        value = node.value
        if not isinstance(value, (ast.Dict, ast.List, ast.Tuple, ast.Set)):
            continue
        items = (list(value.values) if isinstance(value, ast.Dict)
                 else list(value.elts))
        refs = {ref for item in items
                if (ref := _item_reference(item, aliases, module,
                                           defined[module])) is not None}
        targets = (node.targets if isinstance(node, ast.Assign)
                   else [node.target])
        for target in targets:
            if isinstance(target, ast.Name) and refs:
                found[target.id] = refs
    return found


def _imports(tree: ast.Module) -> dict:
    """Local name -> (surface module, qualname) for names imported out of another surface module, functions and tables alike."""
    imported = {}
    for node in tree.body:
        if not isinstance(node, ast.ImportFrom):
            continue
        if not node.module or not node.module.startswith('backend.'):
            continue
        target = node.module.split('.', 1)[1]
        if target not in PARSE_SURFACE_MODULES:
            continue
        for alias in node.names:
            imported[alias.asname or alias.name] = (target, alias.name)
    return imported


class _Facts:
    def __init__(self, module: str, tree: ast.Module, defined: dict,
                 containers: dict):
        self.module = module
        self.functions = defined[module]
        self.methods: dict = {}
        self.classes: set = set()
        self.modules = _module_aliases(tree)
        self.all_containers = containers
        self.containers = dict(containers[module])
        self.imported = _imports(tree)
        for name, (owner, qualname) in self.imported.items():
            if qualname in containers[owner]:
                self.containers[name] = containers[owner][qualname]
        self.edges = self._calls(tree)
        self.unresolved = unresolved(tree, module)

    def _calls(self, tree: ast.Module) -> dict:
        edges: dict = {}
        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                for item in node.body:
                    if _is_def(item):
                        self._body(edges, node.name, item.name, item)
            elif _is_def(node):
                self._body(edges, '', node.name, node)
        return edges

    def _body(self, edges: dict, owner: str, name: str,
              node: ast.AST) -> None:
        for child in ast.walk(node):
            if not isinstance(child, ast.Call):
                continue
            for target in self._resolve(child.func, owner):
                edges.setdefault(_qualname(owner, name), set()).add(target)

    def _resolve_table(self, func: ast.Subscript):
        base = func.value
        if isinstance(base, ast.Name):
            yield from self.containers.get(base.id, ())
        elif isinstance(base, ast.Attribute):
            target = _reference(base, self.modules)
            if target is not None:
                yield from self.all_containers.get(target[0], {}).get(
                    target[1], ())

    def _resolve(self, func: ast.AST, owner: str):
        """The surface (module, qualname) pairs one call expression names."""
        if isinstance(func, ast.Subscript):
            yield from self._resolve_table(func)
            return
        if isinstance(func, ast.Name):
            name = func.id
            if name in self.functions:
                yield (self.module, name)
            elif name in self.imported:
                owner, qualname = self.imported[name]
                if qualname in self.all_containers.get(owner, {}):
                    yield from self.all_containers[owner][qualname]
                else:
                    yield (owner, qualname)
            else:
                yield from self.containers.get(name, ())
            return
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            target = _reference(func, self.modules)
            if target is not None:
                yield target
                return
            if func.value.id in ('self', 'cls') and owner:
                yield (self.module, _qualname(owner, func.attr))


def _facts(root: Path) -> dict:
    trees = _trees(root)
    defined = {name: _defines(tree) for name, tree in trees.items()}
    aliases = {name: _module_aliases(tree) for name, tree in trees.items()}
    containers = {name: _containers(tree, aliases[name], name, defined)
                  for name, tree in trees.items()}
    facts = {}
    for name, tree in trees.items():
        facts[name] = _Facts(name, tree, defined, containers)
        facts[name].methods = _methods(tree)
        facts[name].classes = set(facts[name].methods)
    return facts


def _defined(facts: dict, module: str, qualname: str) -> bool:
    """False for a re-export, a class attribute or anything else the pass cannot fail to exercise."""
    facts_for = facts.get(module)
    return facts_for is not None and qualname in facts_for.functions


def reachable_surface(root: Path = ROOT) -> dict:
    """`{"module.qualname": "module"}` for every function the walk reaches; raises rather than return a partial surface."""
    facts = _facts(root)
    missed = [item for one in facts.values() for item in one.unresolved]
    if missed:
        raise ValueError('the walk cannot resolve these calls: '
                         + '; '.join(sorted(set(missed))))
    roots = []
    for module, qualname in ROOTS:
        if not _defined(facts, module, qualname):
            raise ValueError(f'the walk has no root {module}.{qualname}')
        roots.append((module, qualname))
    seen = set(roots)
    queue = list(roots)
    while queue:
        module, qualname = queue.pop()
        for target in sorted(facts[module].edges.get(qualname, ())):
            if not _defined(facts, *target) or target in seen:
                continue
            seen.add(target)
            queue.append(target)
            # A reached class is reached in every method it defines, read from the module
            # that defines it, not from the one whose function instantiates it.
            owner, klass = target
            for name in facts[owner].methods.get(klass, ()):
                if (owner, name) not in seen:
                    seen.add((owner, name))
                    queue.append((owner, name))
    # A class has no code object of its own, so it could never be exercised.
    return {f'{module}.{name}': module for module, name in sorted(seen)
            if name not in facts[module].classes}


def _code_of(target):
    """The code object a module attribute executes, or None; unwraps `functools.lru_cache` and `cached_property`."""
    for candidate in (target, getattr(target, 'func', None),
                      getattr(target, '__wrapped__', None)):
        code = getattr(candidate, '__code__', None)
        if code is not None:
            return code
    return None


def code_objects(surface: dict) -> dict:
    """`{code object: "module.qualname"}` for the live parse surface.

    Keyed by code object rather than by name so the INSTRUCTION callback
    resolves what it was told about in one dict lookup and records the rest
    as nothing. A surface entry with no code object at all is a walk that
    named something the import cannot resolve, and the caller reports it
    rather than treating it as never run.
    """
    table = {}
    for dotted in surface:
        module, _, qualname = dotted.partition('.')
        target = importlib.import_module(f'backend.{module}')
        for part in qualname.split('.'):
            target = getattr(target, part, None)
            if target is None:
                break
        code = _code_of(target)
        if code is not None:
            table[code] = dotted
    return table
