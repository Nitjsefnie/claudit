#!/usr/bin/env python3
"""Refuse a parser bump that leaves behind the floor of a format it can alter.

A bump's entry ends PARSER_VERSION_HISTORY.md (SV-PARSER-VERSION).

- A top-level definition of a `backend/` module leads to the names it
  references and to its module's other top-level statements. A format is
  reached when one of its FORMAT_ROOTS, or code every format runs through,
  leads to a changed definition.
- What cannot be followed widens (a module used as a value, an undefined
  attribute) or fails (a missing root, an unreadable module, a star or
  relative import, `import_module`).
- `if TYPE_CHECKING:` bodies never run, and what only a reprice runs or
  refreshes (REPRICED) changes prices in place (SV-REPRICE): neither reaches
  a format.

  reparse_scope.py --base-rev BASE --head-rev HEAD [--pr N]
"""
from __future__ import annotations

import argparse
import ast
import io
import re
import subprocess
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VERSION_PATH = 'backend/parser_version.py'
HISTORY_PATH = 'PARSER_VERSION_HISTORY.md'

_TO_CLAUDIT = ('backend.parse_lanes', 'to_claudit')
FORMAT_ROOTS = {
    # Only claude sets teammate_name.
    'claude': {('backend.parse', '_parse_claude'),
               ('backend.ingest_rollup_state', 'resolve_teammate_agent_types')},
    # Only codex_fork marks replays.
    'codex': {('backend.parse_codex', 'parse'), _TO_CLAUDIT,
              ('backend.ingest_model_adoption', 'adopt_original_models')},
    'kimi-code': {('backend.parse_kimi', 'parse_kimi_code'), _TO_CLAUDIT},
    'legacy': {('backend.parse_kimi', 'parse_legacy'), _TO_CLAUDIT},
}
SHARED_ROOTS = {
    ('backend.parse', 'parse_file'),
    # Runs in fetch_and_parse's fetch argument.
    ('backend.r2', 'maybe_inflate'),
    ('backend.ingest_fetch', 'fetch_and_parse'),
    ('backend.ingest_walk', '_track_walked_project'),
    ('backend.ingest_persist', '_persist'),
}
REPRICED = {('backend.constants', 'PRICING_VERSION'),
            ('backend.rate_fingerprint', 'pair_fingerprint'),
            ('backend.ingest_rate_state', 'RateRow'),
            ('backend.ingest_rate_state', 'reprice_adopted')}
# claudit_shell calls back what bash_churn binds into it.
SHELL_CALLBACK = ('backend.bash_churn', '_python_scan')
CODEX_SOURCES = ('native/src/sh_codex.c', 'native/src/sh_js.c')
_ENTRY = re.compile(r'^- \*\*(\d+)\*\*(?: \(#(\d+)\))?', re.MULTILINE)
REMEDY = ('Raise PARSER_VERSION, set the floor of every format the change can alter to it and end '
          f'{HISTORY_PATH} with `- **<version>** (#<pull request>) — what changed` '
          f'({VERSION_PATH}, SV-PARSER-VERSION); after a rebase, re-number both the entry and '
          'the floors the branch moved.')

_DEFINITIONS = (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
_READS_OWN_MODULE = {'globals', 'vars', 'eval', 'exec'}


def _statements(path, text):
    """Top-level statements, without docstrings and type-only code."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError) as error:
        raise ValueError(f'{path}: cannot be parsed: {error}') from error
    for node in ast.walk(tree):
        if (isinstance(node, (ast.Module, *_DEFINITIONS))
                and ast.get_docstring(node, clean=False) is not None):
            node.body = node.body[1:] or [ast.Pass()]
    for node in tree.body:
        if isinstance(node, ast.If) and ast.unparse(node.test) == 'TYPE_CHECKING':
            yield from node.orelse
        else:
            yield node


def _names(statement):
    """The names a top-level statement defines, or '' for none."""
    if isinstance(statement, _DEFINITIONS):
        return {statement.name}
    targets = (statement.targets if isinstance(statement, ast.Assign)
               else [statement.target]
               if isinstance(statement, (ast.AnnAssign, ast.AugAssign)) else [])
    return {node.id for target in targets for node in ast.walk(target)
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)} or {''}


def _imports(module, statement):
    """Local name -> its (module, name)s; None is the module, '*' all of it."""
    found: dict = {}
    for node in ast.walk(statement):
        if isinstance(node, ast.Import):
            for alias in node.names:
                name = '*' if '.' in alias.name and not alias.asname else None
                found.setdefault(alias.asname or alias.name.split('.')[0],
                                 set()).add((alias.name, name))
        elif isinstance(node, ast.ImportFrom):
            if node.level or node.names[0].name == '*':
                raise ValueError(f'{module}: a star or relative import cannot be followed')
            for alias in node.names:
                found.setdefault(alias.asname or alias.name, set()).add(
                    (node.module, alias.name))
    return found


class _Tree:
    """One revision's `backend/` definitions, as (module, name) nodes."""

    def __init__(self, files):
        self.definitions: dict = {}
        self.imports: dict = {}
        self._facts: dict = {}
        for path, text in files.items():
            if not (path.startswith('backend/') and path.endswith('.py')):
                continue
            module = path.removesuffix('.py').replace('/', '.')
            names = self.definitions[module] = {'': []}
            imports = self.imports[module] = {}
            for statement in _statements(path, text):
                if not isinstance(statement, _DEFINITIONS):
                    for name, targets in _imports(module, statement).items():
                        imports.setdefault(name, set()).update(targets)
                if not isinstance(statement, (ast.Import, ast.ImportFrom)):
                    for name in _names(statement):
                        names.setdefault(name, []).append(statement)

    def defines(self, node):
        return node[1] in self.definitions.get(node[0], ())

    def _resolve(self, module, name, attribute='*'):
        """What `module.name` stands for, or `attribute` of it when it is a module."""
        if name is None:
            return self._resolve(module, attribute)
        if f'{module}.{name}' in self.definitions:
            return self._resolve(f'{module}.{name}', attribute)
        if module not in self.definitions:
            if module.split('.')[0] == 'backend':
                raise ValueError(f'{module}.{name}: imported, but not a readable module')
            return {(module, name)} | ({SHELL_CALLBACK} if module == 'claudit_shell' else set())
        found = {(module, name)} if self.defines((module, name)) else set()
        for source, imported in self.imports[module].get(name, ()):
            found |= self._resolve(source, imported, attribute)
        return found or {(module, each) for each in self.definitions[module]}

    def facts(self, node):
        """(what the definition says, where it leads)."""
        if node not in self._facts:
            self._facts[node] = self._read(*node) if self.defines(node) else (None, set())
        return self._facts[node]

    def _read(self, module, name):
        edges = {(module, '')}
        statements = self.definitions[module][name]
        for statement in statements:
            local = _imports(module, statement)
            nodes = list(ast.walk(statement))
            attributes = {id(node.value): node.attr for node in nodes
                          if isinstance(node, ast.Attribute)}
            for node in nodes:
                if not isinstance(node, ast.Name):
                    continue
                attribute = attributes.get(id(node), '*')
                for source, imported in local.get(node.id, ()):
                    edges |= self._resolve(source, imported, attribute)
                if node.id in self.imports[module] or self.defines((module, node.id)):
                    edges |= self._resolve(module, node.id, attribute)
                elif node.id in _READS_OWN_MODULE:
                    edges |= self._resolve(module, '*')
        if ('importlib', 'import_module') in edges:
            raise ValueError(f'{module}.{name}: import_module cannot be followed')
        if ('sys', 'modules') in edges:
            edges |= self._resolve(module, '*')
        return [ast.dump(statement) for statement in statements], edges

    def closure(self, roots, stop):
        seen: set = set()
        queue = list(roots)
        while queue:
            node = queue.pop()
            if node not in seen:
                seen.add(node)
                queue.extend(self.facts(node)[1] - stop)
        return seen


def _content(path, text):
    """What a file says, Python and SQL comments aside."""
    if path.endswith('.py'):
        return [ast.dump(statement) for statement in _statements(path, text)]
    if path.endswith('.sql'):
        return [line for line in text.splitlines() if not line.lstrip().startswith('--')]
    return text


def reach(base, head):
    """Format -> what it runs through that differs between two {path: text} trees."""
    before, after = _Tree(base), _Tree(head)
    parsers = frozenset().union(*FORMAT_ROOTS.values())
    for root in sorted(parsers | SHARED_ROOTS):
        # One only the base lacks is an added definition.
        if not after.defines(root):
            raise ValueError(f'{".".join(root)}: a root of the graph is not defined')

    def changed(roots, stop):
        nodes = before.closure(roots, stop) | after.closure(roots, stop)
        return {'.'.join(filter(None, node)) for node in nodes
                if before.facts(node) != after.facts(node)}

    shared = changed(SHARED_ROOTS, parsers | REPRICED)
    reached = {fmt: shared | changed(roots, REPRICED) for fmt, roots in FORMAT_ROOTS.items()}
    for path in base.keys() | head.keys():
        if (path.startswith(('native/', 'backend/schema'))
                and _content(path, base.get(path, '')) != _content(path, head.get(path, ''))):
            for fmt in ('codex',) if path in CODEX_SOURCES else FORMAT_ROOTS:
                reached[fmt].add(path)
    return reached


def _versions(files):
    """(PARSER_VERSION, REPARSE_FLOORS); a tree older than the floors has none."""
    found = {name: ast.literal_eval(statement.value)
             for statement in _statements(VERSION_PATH, files.get(VERSION_PATH, ''))
             if isinstance(statement, ast.Assign) for name in _names(statement)}
    if 'PARSER_VERSION' not in found:
        raise ValueError(f'{VERSION_PATH}: no PARSER_VERSION')
    return int(found['PARSER_VERSION']), found.get('REPARSE_FLOORS', {})


def _entries(files):
    """The history's (version, pull request or '') pairs."""
    return [(int(version), number)
            for version, number in _ENTRY.findall(files.get(HISTORY_PATH, ''))]


def _ends_with(entries, new, pr):
    """The last entry is the only one for `new`, naming the pull request."""
    version, number = entries[-1] if entries else (None, '')
    return ([each for each, _ in entries].count(new) == 1 and version == new
            and bool(number) and (not pr or number == pr))


def refusals(base, head, pr=None):
    """Why the head's floors or history entry cannot stand, one line each."""
    (old, old_floors), (new, floors) = _versions(base), _versions(head)
    if floors.keys() != FORMAT_ROOTS.keys():
        raise ValueError(f'{VERSION_PATH}: REPARSE_FLOORS names {sorted(floors)}, '
                         f'this guard knows {sorted(FORMAT_ROOTS)}')
    before = {fmt: old_floors.get(fmt, old) for fmt in floors}
    if new < old:
        return [f'PARSER_VERSION goes down: {old} -> {new}']
    if new == old:
        found = [f'{fmt}: floor {before[fmt]} -> {floor}, but PARSER_VERSION stays {new}'
                 for fmt, floor in floors.items() if floor != before[fmt]]
        kept, entries = ([entry for entry in _entries(tree) if entry[0] >= new]
                         for tree in (base, head))
        if entries != kept:
            found.append(f'{HISTORY_PATH}: PARSER_VERSION stays {new}, so the entries from {new} '
                         "on and their pull requests must stay the base's")
        return found
    found = [] if new in floors.values() else [f'no floor is at the new PARSER_VERSION {new}']
    reached = reach(base, head)
    for fmt, floor in floors.items():
        if floor > new:
            found.append(f'{fmt}: floor {floor} is above PARSER_VERSION {new}')
        elif reached[fmt] and floor <= old:
            found.append(f'{fmt}: floor {floor} is not above the base version {old}, '
                         f'but the diff reaches it through {", ".join(sorted(reached[fmt]))}')
        elif floor < before[fmt]:
            found.append(f'{fmt}: floor goes down: {before[fmt]} -> {floor}')
    if not _ends_with(_entries(head), new, pr):
        found.append(f'{HISTORY_PATH}: the last entry, and the only one for {new}, must be '
                     f'`- **{new}** (#{pr or "<pull request>"}) — what changed`')
    return found


def _files(rev):
    """{path: text} of the revision's `backend/`, `native/` and version history."""
    proc = subprocess.run(
        ['git', '-C', str(ROOT), 'archive', '--format=tar', rev, 'backend', 'native', HISTORY_PATH],
        capture_output=True, check=False, timeout=30)
    if proc.returncode:
        raise ValueError(f'{rev}: {proc.stderr.decode("utf-8", "replace").strip()}')
    with tarfile.open(fileobj=io.BytesIO(proc.stdout)) as archive:
        return {member.name: content.read().decode('utf-8', 'surrogateescape')
                for member in archive if (content := archive.extractfile(member))}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-rev', required=True, help='the revision the diff starts at')
    parser.add_argument('--head-rev', default='HEAD', help='the judged revision')
    parser.add_argument('--pr', help="the pull request's number; empty on a push")
    args = parser.parse_args(argv)
    try:
        found = refusals(_files(args.base_rev), _files(args.head_rev), args.pr)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        found = [str(error)]
    for line in found:
        print(f'refused: {line}', file=sys.stderr)
    if found:
        print(REMEDY, file=sys.stderr)
        return 1
    print('the reparse floors and version history match the diff')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
