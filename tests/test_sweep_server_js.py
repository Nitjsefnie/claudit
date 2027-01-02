"""The browser guards open the page through one context helper and serve it as the backend does."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import signal
import sys
from pathlib import Path

import pytest

from backend.js_min import minify_js
from tests.node_run import run_node

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "scripts" / "ci" / "sweep_context.mjs"


def test_every_sweep_creates_contexts_through_the_helper():
    """A context of its own would measure the page with the strip hidden."""
    opened = re.compile(r"(?:\.\s*(?:newContext|launchPersistentContext)|(?<!\bctx)(?<!\bcontext)\s*\.\s*newPage)\s*\(")
    bypasses = [f"{path.name}:{match[0]}" for path in sorted((ROOT / "scripts" / "ci").glob("*.mjs")) if path != MODULE
                for match in opened.finditer(path.read_text(encoding="utf-8"))]
    assert not bypasses, f"opened past the helper: {bypasses}"


def _node(body: str) -> dict:
    script = (
        "import assert from 'node:assert/strict';\n"
        "import testChildProcess from 'node:child_process';\n"
        "import {syncBuiltinESMExports as syncTestExports} from 'node:module';\n"
        "const nativeExecFile = testChildProcess.execFile;\n"
        "testChildProcess.execFile = (command, ...args) => nativeExecFile(\n"
        f"  command === 'python3' ? {json.dumps(sys.executable)} : command, ...args);\n"
        "syncTestExports();\n"
        f"const mod = await import({json.dumps(MODULE.as_uri())});\n"
        f"{body}\n"
    )
    proc = run_node(
        ["node", "--input-type=module"], input=script, capture_output=True,
        text=True, timeout=60, check=False, encoding="utf-8", errors="strict",
        cwd=ROOT,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    return json.loads(proc.stdout)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_sweep_server_serves_backend_bytes_and_cleans_up():
    expected = {}
    for path in sorted((ROOT / "src").rglob("*")):
        if path.suffix not in {".js", ".jsx", ".json"}:
            continue
        body = path.read_bytes()
        if path.suffix != ".json":
            body = minify_js(body.decode("utf-8")).encode("utf-8")
        expected["/" + path.relative_to(ROOT).as_posix()] = hashlib.sha256(body).hexdigest()
    for path in sorted(path for path in (ROOT / "public" / "vendor").iterdir() if path.suffix != ".txt"):
        expected["/vendor/" + path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
    out = _node(f"const expected = {json.dumps(expected)};\n" + """
      const fs = await import('node:fs/promises');
      const {default: childProcess} = await import('node:child_process');
      const {syncBuiltinESMExports} = await import('node:module');
      const {createHash} = await import('node:crypto');
      const {tmpdir} = await import('node:os');
      const {join, sep} = await import('node:path');
      let children = 0, output;
      const execOriginal = childProcess.execFile;
      childProcess.execFile = (...args) => { children++; output = args[1].at(-1); return execOriginal(...args); };
      syncBuiltinESMExports();
      const {serve, REPO} = await import('./scripts/ci/panel_server.mjs');
      process.chdir(tmpdir());
      const server = await serve();
      try {
        assert.equal(children, 1, 'transform all scripts in one child at startup');
        assert.ok(!output.startsWith(REPO + sep), 'transformed copies must be outside the repo');
        assert.ok(output.startsWith(join(tmpdir(), 'claudit-')));
        assert.ok((await fs.stat(output)).isDirectory());
        const base = `http://127.0.0.1:${server.address().port}`;
        for (const [path, digest] of Object.entries(expected)) {
          const response = await fetch(base + path + '?v=fixture');
          assert.equal(response.status, 200, path);
          const type = {jsx: 'text/babel', json: 'application/json', css: 'text/css', js: 'text/javascript'}[path.split('.').at(-1)];
          assert.equal(response.headers.get('content-type'), type ? type + '; charset=utf-8' : 'font/woff2', path);
          const bytes = Buffer.from(await response.arrayBuffer());
          assert.equal(createHash('sha256').update(bytes).digest('hex'), digest, path);
        }
        assert.equal(children, 1, 'requests must reuse the startup transform');
        assert.equal((await fetch(base + '/absent.js')).status, 404);
      } finally { await new Promise(resolve => server.close(resolve)); }
      await assert.rejects(() => fs.stat(output), {code: 'ENOENT'});
      const handled = ['SIGTERM', 'SIGINT', 'SIGHUP', 'SIGQUIT'].filter(name => process.listenerCount(name));
      assert.deepEqual(handled, [], 'a closed server must release its signal handlers');
      console.log(JSON.stringify({served: Object.keys(expected).length}));
    """)
    assert out["served"] == len(expected)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_a_sweep_drops_only_the_rules_that_hide_a_narrow_pickers_strip():
    out = _node("""
      const sheet = (href, ...rules) => ({href, cssRules: rules.map(selectorText => ({selectorText})), deleteRule(i) { this.cssRules.splice(i, 1); }});
      const own = sheet('http://sweep/app.css', '.pp-few > .pp-proj', '.pp-btn', undefined, '.a, .pp-few .b'), other = {href: 'https://fonts.example/css', get cssRules() { throw new Error('SecurityError'); }};
      Object.assign(globalThis, {location: {origin: 'http://sweep'}, document: {styleSheets: [other, own]}, addEventListener: (_, run) => run()});
      (await import('./scripts/ci/picker_probe.mjs')).showPickerStrip(); console.log(JSON.stringify(own.cssRules.map(rule => rule.selectorText ?? null)));""")
    assert out == [".pp-btn", None]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
@pytest.mark.parametrize("phase", ["startup", "ready"])
def test_sweep_server_cleans_up_on_exit(phase: str):
    out = _node(f"const phase = {json.dumps(phase)};\n" + """
      const {default: childProcess} = await import('node:child_process');
      const {syncBuiltinESMExports} = await import('node:module');
      const execOriginal = childProcess.execFile;
      childProcess.execFile = (...args) => {
        console.log(JSON.stringify({output: args[1].at(-1)}));
        if (phase === 'startup') process.exit(0);
        return execOriginal(...args);
      };
      syncBuiltinESMExports();
      const {serve} = await import('./scripts/ci/panel_server.mjs');
      const server = await serve();
      server.close();
      process.exit(0);
    """)
    output = Path(out["output"])
    assert not output.is_relative_to(ROOT)
    assert not output.exists()


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
@pytest.mark.skipif(os.name != "posix", reason="requires POSIX ps and real signal delivery")
@pytest.mark.parametrize("phase", ["startup", "ready"])
@pytest.mark.parametrize("name", ["SIGTERM", "SIGINT", "SIGHUP", "SIGQUIT"])
def test_sweep_server_cleans_up_on_signals(tmp_path: Path, name: str, phase: str):
    script = tmp_path / "sweep-server.mjs"
    script.write_text(
        f"const phase = {json.dumps(phase)}, name = {json.dumps(name)};\n"
        + "const python = " + json.dumps(sys.executable) + ";\n" + """
      import childProcess from 'node:child_process';
      import {syncBuiltinESMExports} from 'node:module';
      const execOriginal = childProcess.execFile;
      childProcess.execFile = (...args) => {
        if (phase === 'startup') args[1][1] = 'import time; time.sleep(30)\\n' + args[1][1];
        const child = execOriginal(python, ...args.slice(1));
        const kill = child.kill.bind(child);
        // Repeat the signal while the first one is still being handled.
        child.kill = (...sent) => { child.kill = kill; process.kill(process.pid, name); return kill(...sent); };
        console.log(JSON.stringify({phase: 'startup', output: args[1].at(-1), child: child.pid}));
        return child;
      };
      syncBuiltinESMExports();
    """ + f"const {{serve}} = await import({json.dumps((ROOT / 'scripts/ci/panel_server.mjs').as_uri())});\n"
        + "await serve(); console.log(JSON.stringify({phase: 'ready'}));\n",
        encoding="utf-8",
    )
    out = _node(f"const script = {json.dumps(str(script))}, phase = {json.dumps(phase)};\n"
                f"const name = {json.dumps(name)}, expected = {128 + signal.Signals[name]};\n" + """
      const {spawn, execFileSync} = await import('node:child_process');
      const {once} = await import('node:events');
      const {createInterface} = await import('node:readline');
      const {stat} = await import('node:fs/promises');
      const child = spawn(process.execPath, [script]);
      const closed = once(child, 'close');
      let output, transform, errors = '';
      child.stderr.on('data', data => { errors += data; });
      try {
        for await (const line of createInterface({input: child.stdout})) {
          const event = JSON.parse(line);
          if (event.output) { output = event.output; transform = event.child; }
          if (event.phase === phase) break;
        }
        assert.ok(output, errors);
        const command = execFileSync('ps', ['-ww', '-p', String(child.pid), '-o', 'args='],
          {encoding: 'utf8'});
        assert.ok(command.includes(script), command);
        child.kill(name);
        const [code, signal] = await closed;
        assert.equal(code, expected, errors);
        assert.equal(signal, null);
        assert.throws(() => process.kill(child.pid, 0), {code: 'ESRCH'});
        assert.throws(() => process.kill(transform, 0), {code: 'ESRCH'});
        transform = null;
        await assert.rejects(() => stat(output), {code: 'ENOENT'});
        console.log(JSON.stringify({terminated: true, output}));
      } finally {
        if (transform) {
          try { process.kill(transform, 'SIGKILL'); }
          catch (error) { if (error.code !== 'ESRCH') throw error; }
        }
        if (child.exitCode === null && child.signalCode === null) {
          child.kill('SIGKILL');
          await closed;
        }
      }
    """)
    assert out["terminated"] is True
    assert not Path(out["output"]).exists()


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_sweep_server_rejects_failed_transform():
    out = _node("""
      const {default: childProcess} = await import('node:child_process');
      const {syncBuiltinESMExports} = await import('node:module');
      const {stat} = await import('node:fs/promises');
      const execOriginal = childProcess.execFile;
      childProcess.execFile = (_command, args, options, callback) => execOriginal(
        process.execPath, ['-e', "process.stdout.write(process.argv[1]);"
          + "process.stderr.write('minify fixture failed\\\\n'); process.exit(42);", args.at(-1)],
        options, callback);
      syncBuiltinESMExports();
      let output;
      const {serve} = await import('./scripts/ci/panel_server.mjs');
      await assert.rejects(() => serve().then(server => { server.close(); }), error => {
        output = error.stdout;
        return error.code === 42 && error.stderr.includes('minify fixture failed');
      });
      assert.equal(typeof output, 'string');
      assert.ok(output.length > 0, 'the failing child must name its output directory');
      await assert.rejects(() => stat(output), {code: 'ENOENT'});
      console.log(JSON.stringify({rejected: true}));
    """)
    assert out["rejected"] is True
