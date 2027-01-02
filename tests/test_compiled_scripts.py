"""Compiled scripts outlive the visit: an unchanged page neither compiles nor loads Babel."""
from __future__ import annotations

import json

import pytest

from tests.node_run import run_node
from tests.test_context_panels_selection import ROOT, needs_node

_VISITS = r"""
const fs = require('fs'), vm = require('vm');
const loader = fs.readFileSync(process.argv[1], 'utf8'), visits = JSON.parse(process.argv[2]), kept = new Map();
const store = {
  match: async (key) => kept.has(key) ? {text: async () => kept.get(key)} : undefined,
  put: async (key, response) => { kept.set(key, response.body); },
  keys: async () => [...kept.keys()].map(key => ({url: 'https://x.test' + key})),
  delete: async (request) => kept.delete(request.url.slice('https://x.test'.length)),
};
async function visit({sources, babel = '/vendor/babel.js?v=1', storage = true, unreadable = []}) {
  const seen = {compiled: [], ran: [], babel: 0};
  let ready;
  const context = vm.createContext({
    ran: seen.ran, URL, setTimeout, MessageChannel, location: {href: 'https://x.test/'}, encodeURIComponent,
    Response: class { constructor(body) { this.body = body; } },
    fetch: async (url) => { if (unreadable.includes(url)) throw TypeError('offline'); return {status: 200, text: async () => sources[url]}; },
    addEventListener(type, fn) { if (type === 'DOMContentLoaded') ready = fn; },
  });
  if (storage) context.caches = {open: async () => store};
  context.window = context;
  context.document = {
    currentScript: {src: '/src/babel-loader.js?v=1', dataset: {babel, integrity: 'sha384-x'}},
    querySelectorAll: () => Object.keys(sources).map(src => ({src, innerHTML: ''})),
    createElement: () => ({}),
    head: {appendChild(script) {
      if (!script.src) { vm.runInContext(script.text, context); return; }
      if (script.src !== babel || script.integrity !== 'sha384-x') throw Error('not Babel: ' + script.src);
      seen.babel++;
      context.Babel = {disableScriptTags() {}, transform(source, {filename}) { seen.compiled.push(filename); return {code: source}; }};
      setImmediate(script.onload);
    }},
  };
  vm.runInContext(loader, context);
  ready();
  await new Promise(resolve => setTimeout(resolve, 60));
  return {...seen, kept: kept.size};
}
(async () => {
  const out = [];
  for (const each of visits) out.push(await visit(each));
  console.log(JSON.stringify(out));
  process.exit(0);
})();
"""

_A, _B, _A2 = "/src/a.jsx?v=1", "/src/b.jsx?v=1", "/src/a.jsx?v=2"
_PAGE = {"sources": {_A: "ran.push('a')", _B: "ran.push('b')"}}
_FIRST = {"compiled": [_A, _B], "ran": ["a", "b"], "babel": 1, "kept": 2}


@needs_node
@pytest.mark.parametrize(("second", "expected"), [
    (_PAGE, {"compiled": [], "ran": ["a", "b"], "babel": 0, "kept": 2}),
    ({"sources": {_A2: "ran.push('a2')", _B: "ran.push('b')"}}, {"compiled": [_A2], "ran": ["a2", "b"], "babel": 1, "kept": 2}),
    (_PAGE | {"babel": "/vendor/babel.js?v=2"}, _FIRST),
    (_PAGE | {"storage": False}, _FIRST),
], ids=["unchanged", "one-source-changed", "another-babel", "no-storage"])
def test_a_second_visit_compiles_only_what_changed(second, expected):
    assert _visit(_PAGE, second) == [_FIRST, expected]


@needs_node
def test_a_source_that_could_not_be_read_or_has_no_version_is_not_kept():
    page = {"sources": {_A: "ran.push('a')", "/src/c.jsx": "ran.push('c')"}}
    assert [visit["kept"] for visit in _visit(page | {"unreadable": [_A]}, page, page)] == [0, 1, 1]


def _visit(*visits: dict) -> list[dict]:
    done = run_node(["node", "-e", _VISITS, str(ROOT / "src" / "babel-loader.js"), json.dumps(visits)], capture_output=True, text=True, timeout=60, check=True)
    return json.loads(done.stdout)
