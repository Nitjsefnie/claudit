"""The Overview must leave loading after success, empty data or an error.
An unchecked HTTP failure or a null empty-range aggregate must not render a
permanent loading placeholder. Drive plain dashboard-fetch.js logic through
node because the suite does not render React or parse JSX; source wiring
checks separately require app.jsx to call that logic."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from tests.node_run import run_node

ROOT = Path(__file__).resolve().parents[1]
FETCH_JS = ROOT / "src" / "dashboard-fetch.js"


def _node(body: str, gc: bool = False):
    script = f"""
      global.window = {{}};
      global.fetch = undefined;
      require({str(FETCH_JS)!r});
      {body}
    """
    # Over STDIN, not -e: the payload below embeds JSON, and Windows
    # refuses a CreateProcess command line over 32k (WinError 206).
    proc = run_node(["node", "--expose-gc"] if gc else ["node"], input=script, capture_output=True, text=True, timeout=60, check=False)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_states_are_tracked_apart_from_the_data():
    """A request in flight, a landed request and a failed request are three
    different things, and none of them is "the data is null"."""
    out = _node("""
      const F = window.dashboardFetch;
      console.log(JSON.stringify({ loading: F.start(), ready: F.loaded(), error: F.failed('HTTP 500'), }));
    """)
    assert out["loading"] == {"status": "loading", "detail": ""}
    assert out["ready"] == {"status": "ready", "detail": ""}
    assert out["error"] == {"status": "error", "detail": "HTTP 500"}


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_failed_without_a_message_still_names_itself():
    """A rejection with an empty message must not render a blank error."""
    out = _node("console.log(JSON.stringify(window.dashboardFetch.failed('')));")
    assert out["detail"], "an error state with no detail renders as nothing"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_loading_and_empty_and_error_summaries_differ():
    """The bug in one assertion: every unresolved case said loading…."""
    out = _node("""
      const F = window.dashboardFetch;
      const s = st => F.summary(st, false);
      console.log(JSON.stringify({ loading: s(F.start()), empty: s(F.loaded()), error: s(F.failed('HTTP 503')), }));
    """)
    texts = {k: v["text"] for k, v in out.items()}
    assert out["loading"]["kind"] == "loading"
    assert out["empty"]["kind"] == "empty"
    assert out["error"]["kind"] == "error"
    assert out["error"]["detail"] == "HTTP 503", "an error must show the status"
    assert len(set(texts.values())) == 3, f"states collide on text: {texts}"
    assert "loading" not in texts["empty"].lower(), "a landed-but-empty response still says loading"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_empty_summary_uses_the_other_panels_wording():
    """'no ... data in range' is what every other panel already says."""
    out = _node("""
      const F = window.dashboardFetch;
      console.log(JSON.stringify(F.summary(F.loaded(), false)));
    """)
    assert out["text"] == "no usage data in range"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_data_replaces_every_placeholder():
    """With a rendered shape the summary is the stat block, not a status."""
    out = _node("""
      const F = window.dashboardFetch;
      console.log(JSON.stringify({ ready: F.summary(F.loaded(), true),
        // An error on top of data the PREVIOUS response left on screen:
        // the stale numbers are still drawn, so the failure has to show.
        stale: F.summary(F.failed('HTTP 500'), true), loading: F.summary(F.start(), true), }));
    """)
    assert out["ready"] == {"kind": "data", "text": "", "detail": "", "error": False}
    assert out["stale"]["kind"] == "data", "a refetch failure must not blank the page"
    assert out["stale"]["error"] is True, "but it must still be announced"
    assert out["stale"]["detail"] == "HTTP 500"
    assert out["loading"] == {"kind": "data", "text": "", "detail": "", "error": False}


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_load_parses_a_successful_response():
    out = _node("""
      const F = window.dashboardFetch;
      const stub = () => Promise.resolve({ ok: true, status: 200, text: () => Promise.resolve('{"hourly": [{"hour": "2026-09-30T00:00:00Z"}]}'), });
      F.load('/api/dashboard?range=1d', {signal: 'S'}, stub)
        .then(b => console.log(JSON.stringify({rows: b.hourly.length})));
    """)
    assert out["rows"] == 1


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_load_carries_the_run_signal_and_credentials():
    """The supersede guard is the abort signal; dropping it
    lets a stale response overwrite a fresher one."""
    out = _node("""
      const F = window.dashboardFetch;
      let seen = null;
      const stub = (url, init) => { seen = init;
        return Promise.resolve({ok: true, status: 200, text: () => Promise.resolve('{}')}); };
      F.load('/api/dashboard?range=1d', {signal: 'SIG'}, stub)
        .then(() => console.log(JSON.stringify({ signal: seen.signal, creds: seen.credentials})));
    """)
    assert out["signal"] == "SIG"
    assert out.get("creds") == "same-origin"


@pytest.mark.parametrize("syntax_error", [pytest.param("Unexpected token < in JSON", id="html-body"), pytest.param("nope", id="invalid-json")])
@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_load_raises_naming_the_status_on_a_500_text_body(syntax_error):
    """A 500 is text/plain, so the body cannot be trusted to parse."""
    out = _node("const syntaxError = " + json.dumps(syntax_error) + ";" + """
      const F = window.dashboardFetch;
      const stub = () => Promise.resolve({ ok: false, status: 500, json: () => Promise.reject(new SyntaxError(syntaxError)), });
      F.load('/api/dashboard', {}, stub)
        .then(b => console.log(JSON.stringify({resolved: b})), e => console.log(JSON.stringify({rejected: e.message})));
    """)
    assert "rejected" in out, f"a 500 resolved instead of rejecting: {out}"
    assert "500" in out["rejected"], out


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_load_surfaces_a_json_detail_field():
    """A 503 body is JSON with a `detail` -- show it, as the transcript
    loader already does."""
    out = _node("""
      const F = window.dashboardFetch;
      const stub = () => Promise.resolve({ ok: false, status: 503, json: () => Promise.resolve({detail: 'database is down'}), });
      F.load('/api/dashboard', {}, stub)
        .then(() => console.log(JSON.stringify({msg: null})), e => console.log(JSON.stringify({msg: e.message})));
    """)
    assert out["msg"] == "HTTP 503: database is down", out


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_load_times_the_json_parse_and_hands_it_to_the_caller():
    out = _node("""
      const F = window.dashboardFetch;
      let clock = 100;
      Object.defineProperty(globalThis, 'performance', { value: {now: () => clock}, configurable: true, writable: true});
      const parse = JSON.parse;
      JSON.parse = text => { clock += 7; return parse(text); };
      const seen = [];
      const stub = (body, ok) => () => { clock += 50;
        return Promise.resolve({ok, status: ok ? 200 : 503, text: () => { clock += 50; return Promise.resolve(body); }, json: () => { clock += 50; return Promise.resolve(parse(body)); }});
      };
      const settle = p => p.then(b => ({body: b}), e => ({error: e.name + ': ' + e.message}));
      Promise.all([settle(F.load('/api/dashboard', {}, stub('{"rows": [1, 2]}', true), ms => seen.push(ms))),
        settle(F.load('/api/dashboard', {}, stub('{"detail": "down"}', false), ms => seen.push(ms))), settle(F.load('/api/dashboard', {}, stub('{"rows": [1, 2]}', true))),
        settle(F.load('/api/dashboard', {}, stub('nope', true), ms => seen.push(ms))),]).then(results => console.log(JSON.stringify({results, seen})));
    """)
    assert out["results"][:3] == [{"body": {"rows": [1, 2]}}, {"error": "Error: HTTP 503: down"}, {"body": {"rows": [1, 2]}}], out
    assert out["results"][3]["error"].startswith("SyntaxError: "), out
    assert out["seen"] == [7], out


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_a_settled_dashboard_payload_is_released():
    out = _node("""
      const F = window.dashboardFetch;
      let ref;
      F.load('/api/dashboard', {}, () => Promise.resolve({ok: true, status: 200, text: () => Promise.resolve('{"rows": [1, 2]}')})).then(b => { ref = new WeakRef(b); });
      setTimeout(() => setTimeout(() => { gc();
        setTimeout(() => console.log(JSON.stringify({held: ref.deref() !== undefined})), 0); }, 0), 0);
    """, gc=True)
    assert out == {"held": False}


_GATE = """
  const F = window.dashboardFetch;
  const seen = [];
  const request = () => { let settle;
    const ctrl = new AbortController();
    const stub = () => new Promise((resolve, reject) => { settle = { ok: () => resolve({ok: true, status: 200, text: () => Promise.resolve('{}')}),
        http: () => resolve({ok: false, status: 503, json: () => Promise.resolve({})}), network: () => reject(new TypeError('network')), abort: () => ctrl.abort(), };
      ctrl.signal.addEventListener('abort', () => reject(new Error('AbortError'))); });
    const p = F.load('/api/dashboard', {signal: ctrl.signal}, stub);
    p.then(() => seen.push('landed'), () => seen.push('rejected'));
    return outcome => { seen.push('settle'); settle[outcome](); }; };
  const later = fn => setTimeout(fn, 0);
  const report = () => later(() => console.log(JSON.stringify(seen)));
"""


@pytest.mark.parametrize("outcome,first", [pytest.param("ok", "landed", id="success"), pytest.param("http", "rejected", id="http-failure"), pytest.param("network", "rejected", id="network-failure"), pytest.param("abort", "rejected", id="abort")])
@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_a_panel_request_waits_for_the_dashboard_request_to_settle(outcome, first):
    out = _node(_GATE + f"""
      const settle = request();
      F.whenSettled(() => seen.push('panel'));
      later(() => {{ settle({outcome!r}); report(); }});
    """)
    assert out == ["settle", first, "panel"], out


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_a_panel_request_issued_before_the_dashboard_request_in_the_same_tick_waits():
    out = _node(_GATE + """
      F.whenSettled(() => seen.push('panel'));
      const settle = request();
      later(() => { settle('ok'); report(); });
    """)
    assert out == ["settle", "landed", "panel"], out


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_a_panel_request_waits_for_the_request_that_superseded_the_first():
    out = _node(_GATE + """
      const stale = request();
      const fresh = request();
      F.whenSettled(() => seen.push('panel'));
      later(() => { stale('abort');
        later(() => { seen.push('stale settled'); fresh('ok'); report(); }); });
    """)
    assert out == ["settle", "rejected", "stale settled", "settle", "landed", "panel"], out


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_a_panel_request_waits_for_every_request_in_flight():
    out = _node(_GATE + """
      const older = request();
      const newer = request();
      F.whenSettled(() => seen.push('panel'));
      later(() => { newer('ok');
        later(() => { seen.push('newer settled'); older('http'); report(); }); });
    """)
    assert out == ["settle", "landed", "newer settled", "settle", "rejected", "panel"], out


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_a_panel_request_runs_at_once_when_no_dashboard_request_is_in_flight():
    out = _node(_GATE + """
      F.whenSettled(() => seen.push('panel'));
      seen.push('sync');
      later(() => { const settled = request();
        settled('ok');
        later(() => { F.whenSettled(() => seen.push('panel after')); seen.push('sync'); report(); }); });
    """)
    assert out == ["sync", "panel", "settle", "landed", "sync", "panel after"], out


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_a_cancelled_panel_request_never_starts():
    out = _node(_GATE + """
      F.whenSettled(() => seen.push('idle panel'))();
      const settle = request();
      const cancel = F.whenSettled(() => seen.push('held panel'));
      later(() => { cancel(); settle('ok'); report(); });
    """)
    assert out == ["settle", "landed"], out


@pytest.mark.parametrize("outcome,last", [pytest.param("ok", "landed", id="success"), pytest.param("network", "rejected", id="network-failure"), pytest.param("abort", "rejected", id="abort")])
@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_a_waiting_panel_request_also_waits_for_a_dashboard_request_started_later(outcome, last):
    out = _node(_GATE + f"""
      const open = request();
      F.whenSettled(() => seen.push('panel'));
      later(() => {{ open('abort');
        const change = request();
        later(() => {{ seen.push('change in flight'); change({outcome!r}); report(); }}); }});
    """)
    assert out == ["settle", "rejected", "change in flight", "settle", last, "panel"], out


_PANEL = """
  const F = window.dashboardFetch;
  const held = {}, log = [], errs = [], shown = {current: null};
  console.error = (...args) => errs.push(require('util').format(...args.slice(0, 2)));
  const get = url => new Promise((resolve, reject) => { held[url] = {resolve, reject}; });
  const apply = b => log.push(b);
  const tick = () => new Promise(done => setTimeout(done, 0));
  const draw = url => F.loadPanel(shown, url, apply, get);
  (async () => { %s
    await tick();
    console.log(JSON.stringify({log, errs, shown: shown.current})); })();
"""

_SUPERSEDED = "const a = draw('/a'); await tick(); a(); draw('/b'); await tick(); held['/b'].resolve('B'); await tick(); "
_DRAWN = "const a = draw('/a'); await tick(); held['/a'].resolve('A'); await tick(); a(); "


@pytest.mark.parametrize("steps,log,errs,shown", [
    pytest.param(_SUPERSEDED + "held['/a'].resolve('A');",
                 ["B"], [], "/b", id="older-answer-after-newer"),
    pytest.param(_SUPERSEDED + "held['/a'].reject(new Error('late'));",
                 ["B"], [], "/b", id="older-failure-after-newer"),
    pytest.param(_DRAWN + "draw('/b'); await tick(); held['/b'].reject(new Error('x'));",
                 ["A", {}], ["/b failed"], None, id="current-fails-over-an-earlier-drawing"),
    pytest.param(_DRAWN + "draw('/a'); await tick(); held['/a'].reject(new Error('x'));",
                 ["A"], ["/a failed"], "/a", id="refresh-fails-keeps-the-drawing"),
])
@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_a_panel_shows_only_the_answer_to_its_current_selection(steps, log, errs, shown):
    assert _node(_PANEL % steps) == {"log": log, "errs": errs, "shown": shown}


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_a_non_2xx_answer_with_a_json_body_is_a_failure():
    out = _node("""
      const log = [], errs = [], shown = {current: null};
      console.error = (...args) => errs.push(require('util').format(...args.slice(0, 2)));
      global.fetch = () => Promise.resolve({ok: false, status: 500, json: () => Promise.resolve({detail: 'boom', cells: [1]})});
      window.dashboardFetch.loadPanel(shown, '/a', b => log.push(b));
      setTimeout(() => console.log(JSON.stringify({log, errs, shown: shown.current})), 10);
    """)
    assert out == {"log": [{}], "errs": ["/a failed"], "shown": None}, out


@pytest.mark.parametrize("get", [pytest.param("undefined", id="default-get"), pytest.param("window.costByContext.fetch", id="cost-by-context-get")])
@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_panel_requests_wait_for_the_dashboard_request_and_not_for_each_other(get):
    """A waiting request starts only once the dashboard request settles, one superseded
    while waiting never starts, and panel requests never enter the in-flight set."""
    out = _node(f"""
      require({str(ROOT / "src" / "cost-by-context.js")!r});
      const F = window.dashboardFetch, seen = [], get = {get}, tick = () => new Promise(done => setTimeout(done, 0));
      global.fetch = url => {{ seen.push(url); return new Promise(() => {{}}); }};
      (async () => {{ let land;
        F.load('/d', {{}}, () => new Promise(r => {{ land = () => r({{ok: true, text: async () => '{{}}'}}); }})).then(() => seen.push('landed'));
        F.loadPanel({{}}, '/superseded', () => {{}}, get)();
        const stop = F.loadPanel({{}}, '/held', () => {{}}, get);
        F.loadPanel({{}}, '/p1', () => {{}}, get);
        await tick(); seen.push('waiting'); stop(); land(); await tick();
        F.loadPanel({{}}, '/p2', () => {{}}, get); await tick();
        console.log(JSON.stringify(seen)); }})();
    """)
    assert out == ["waiting", "landed", "/p1", "/p2"], out


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_apply_sees_the_selection_as_shown_and_a_throwing_apply_still_clears():
    out = _node("""
      const F = window.dashboardFetch, shown = {current: null}, at = [], tick = () => new Promise(done => setTimeout(done, 0));
      const get = url => Promise.resolve(url === '/bad' ? 'bad' : 'ok:' + url);
      const apply = b => { at.push([b, shown.current]); if (b === 'bad') throw new Error('x'); };
      console.error = () => {};
      (async () => { F.loadPanel(shown, '/a', apply, get); await tick();
        F.loadPanel(shown, '/bad', apply, get); await tick();
        console.log(JSON.stringify({at, shown: shown.current})); })();
    """)
    assert out == {"at": [["ok:/a", "/a"], ["bad", "/bad"], [{}, None]], "shown": None}, out


@pytest.mark.parametrize("steps,log", [
    pytest.param("held['/b'].resolve('B'); await tick(); held['/a'].resolve('A');", ["b:B"], id="older-answer-after-newer"),
    pytest.param("held['/b'].resolve('B'); await tick(); held['/a'].reject('late');", ["b:B"], id="older-failure-after-newer"),
    pytest.param("held['/b'].reject('x');", ["b!x"], id="current-failure"),
    pytest.param("held['/b'].resolve('boom');", ["b:boom", "b!Error: apply"], id="throwing-apply-fails"),
])
@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
def test_if_current_ignores_the_answer_and_the_failure_of_a_superseded_request(steps, log):
    out = _node("""
      const F = window.dashboardFetch, held = {}, log = [], tick = () => new Promise(done => setTimeout(done, 0));
      const req = url => new Promise((resolve, reject) => { held[url] = {resolve, reject}; });
      const draw = (url, tag) => F.ifCurrent(req(url), b => { log.push(tag + ':' + b); if (b === 'boom') throw new Error('apply'); }, e => log.push(tag + '!' + e));
      (async () => {
        const a = draw('/a', 'a'); a(); draw('/b', 'b');
        %s await tick();
        console.log(JSON.stringify(log));
      })();
    """ % steps)
    assert out == log, out
