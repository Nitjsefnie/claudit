"""The Token Breakdown panel draws what its model filter says, and its costs once the prices are there."""
from __future__ import annotations

from tests.test_context_impact_panel import ROOT, _run
from tests.test_context_panels_selection import _APP, SRC, needs_node

_READY = _APP + """const SESSIONS = false; ON.add('token_breakdown'); let prices; window.loadPricing = () => prices;
  ANS.traces = { models: [] };
  const box = () => all(TREE).find(n => n.type === 'select' && n.props['aria-label'] === 'Token Breakdown model filter');
  // A browser shows the first option of a select whose value none of them has.
  const chosen = () => { const names = box().kids.map(o => o.props.value); return names.includes(box().props.value) ? box().props.value : names[0]; };
  const bars = () => all(TREE).filter(n => n.type === 'svg' && n.props['data-panel'] === 'Token Breakdown — by tokens').flatMap(all).filter(n => n.type === 'g').length;"""


@needs_node
def test_a_model_that_leaves_the_range_does_not_leave_an_empty_panel_under_the_choice_all():
    picked, after = _run({}, """prices = new Promise(() => {}); ANS.dash = { hourly: [...hourly('m-1'), ...hourly('m-22')] }; await boot();
      box().props.onChange({ target: { value: 'm-22' } }); flush(); const picked = [chosen(), bars()];
      ANS.dash = { hourly: hourly('m-1') }; await pick('1d'); return [picked, [chosen(), bars()]];""",
                         loaded=[*SRC, str(ROOT / "src/token-breakdown.js")], ready=_READY)
    assert picked == ["m-22", 1]
    assert after == ["", 1]


@needs_node
def test_the_tokens_are_drawn_before_the_prices_arrive_and_the_costs_after():
    waiting, priced, refused = _run({}, """const drawn = () => [bars(), all(TREE).some(n => n.props['data-panel'] === 'Token Breakdown — by cost'), text(TREE).match(/loading prices…|no prices/g)];
      window.resolveModelRate = () => ({ rates: { fresh: 1, out: 1, c5: 1, c1h: 1, read: 1 } }); ANS.dash = { hourly: hourly('m-1') };
      const open = hold(); prices = open.promise; await boot(); const waiting = drawn(); open.release(); await settle(); const priced = drawn();
      for (const inst of live.values()) unmount(inst); live.clear(); (0, eval)('ratesLoaded = false'); window.loadPricing = () => Promise.reject(new Error('no prices')); await boot(); return [waiting, priced, drawn()];""",
                                    loaded=[*SRC, str(ROOT / "src/token-breakdown.js")], ready=_READY)
    assert waiting == [1, False, ["loading prices…"]]
    assert priced == [1, True, None]
    assert refused == [1, False, ["no prices"]]


@needs_node
def test_rows_the_server_priced_draw_their_costs_without_the_price_tables():
    asked, drawn = _run({}, """let asked = 0; window.loadPricing = () => { asked++; return new Promise(() => {}); };
      ANS.dash = { hourly: [{ ...hourly('m-1')[0], cost_split: [1, 0, 0, 0, 0] }] }; await boot();
      return [asked, all(TREE).some(n => n.props['data-panel'] === 'Token Breakdown — by cost')];""",
                        loaded=[*SRC, str(ROOT / "src/token-breakdown.js")], ready=_READY)
    assert (asked, drawn) == (0, True)
