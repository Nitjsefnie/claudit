"""A dashboard cost that rests on a guessed price says so, and names the model."""
from __future__ import annotations

import pytest

from backend import pricing
from backend.api_dashboard import usage_source
from tests.test_api import _app_with_data_fixture  # pylint: disable=unused-import
from tests.test_context_impact_panel import ROOT, _run
from tests.test_context_panels_selection import _APP, SRC, needs_node

_GUESSED = "claude-sonnet-4-5"


@pytest.mark.parametrize("live", [False, True])
def test_the_answer_names_the_guessed_models_and_what_used_them(app_with_data, monkeypatch, live):
    """`live`: the source of the 24h range, over the same requests."""
    exact = app_with_data.get("/api/dashboard?range=3650d").json()
    resolve = pricing.resolve
    monkeypatch.setattr(pricing, "resolve", lambda model, ts=None, provider=None: (
        pricing.Resolution(pricing.DEFAULT_RATES, "default") if model == _GUESSED else resolve(model, ts, provider)))
    if live:
        monkeypatch.setattr("backend.api_dashboard.usage_source", lambda _, *rest: usage_source(False, *rest))
    body = app_with_data.get("/api/dashboard?range=3650d&fresh=1").json()
    guessed = {m["model"]: m["cost_usd"] for m in body["estimated_models"]}
    assert guessed[_GUESSED] == pytest.approx(next(m["cost_usd"] for m in exact["cost_by_model"] if m["model"] == _GUESSED))
    for key, name in (("sessions", "session_id"), ("cost_by_project", "project")):
        marked = {row[name] for row in body[key] if row.get("estimated")}
        assert marked and marked != {row[name] for row in body[key]}, key
    assert {s["session_id"] for s in body["sessions"] if s.get("estimated")} == {
        s["session_id"] for s in body["sessions"] if set(s["models_used"]) & set(guessed) and s["cost_usd"] > 0}


_PAGE = """const SESSIONS = false; let go; window.TopBar = p => (go = p.setRoute, null); ANS.traces = { traces: [] };
  ['summary', 'model_comparison', 'project_comparison', 'token_breakdown', 'sessions'].forEach(k => ON.add(k)); window.loadPricing = async () => {};
  window.resolveModelRate = () => ({ rates: { fresh: 1e6, out: 0, c5: 0, c1h: 0, read: 0 } });
  const part = (model, cost_usd) => ({ model, cost_usd, hour: '2026-01-02T00:00:00Z', input_tokens: cost_usd, total_tokens: cost_usd });
  const session = (session_id, more) => ({ session_id, model: 'm-1', start_ts: 1, end_ts: 2, requests: 1, cost_usd: 3, ...more });
  const costs = () => all(TREE).filter(n => text(n) !== '$0.00' && !n.props.role && /^~?[$][0-9.]+( [(][0-9.]+%[)])?$/.test(text(n)) && !(n.children || []).some(c => c && c.type)).map(text);
  const note = () => all(TREE).filter(n => n.props.className === 'muted').map(text).find(t => t.includes('guessed price')) || null;
  const answer = guess => ({ hourly: [part('m-1', 6), part('acme-9', 2)], cost_by_model_provider: [part('m-1', 6), part('acme-9', 2)], total_sessions: 2,
    cost_by_project: [{ project: 'one', cost_usd: 5, ...guess }, { project: 'two', cost_usd: 3 }], sessions: [session('a', guess), session('b')],
    ...(guess ? { estimated_models: [{ model: 'acme-9', provider: null, cost_usd: 2 }] } : {}) });"""


@needs_node
def test_the_page_marks_each_cost_with_a_guessed_part_and_says_which_model_it_is():
    marked, plain = _run({}, """const out = []; for (const guess of [{ estimated: true }, null]) { ANS.dash = answer(guess); await boot(); const overview = [costs(), note()];
        go('sessions'); flush(); await settle(); out.push([...overview, costs(), note()]); } return out;""",
                         loaded=[*SRC, str(ROOT / "src/token-breakdown.js"), str(ROOT / "src/sessions-list.jsx")], ready=_APP + _PAGE)
    drawn = [["~$8.00", "$6.00 (75.0%)", "~$2.00 (25.0%)", "~$8.00 (100.0%)", "~$5.00", "$3.00"], ["~$3.00", "$3.00"]]
    assert marked[0::2] == drawn and marked[1] == marked[3] and "$2.00 (25.0%)" in marked[1] and "(acme-9)" in marked[1]
    assert plain == [[cost.lstrip("~") for cost in drawn[0]], None, [cost.lstrip("~") for cost in drawn[1]], None]
