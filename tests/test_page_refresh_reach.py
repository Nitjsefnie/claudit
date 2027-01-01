"""A live refresh reaches the Cache page and the model lists too."""
from __future__ import annotations

from tests.test_context_impact_panel import ROOT, _run
from tests.test_context_panels_selection import _APP, SRC, needs_node

_READY = _APP + """const SESSIONS = false; let go; window.TopBar = p => (go = p.setRoute, null); ON.add('cache'); ANS.traces = { models: [] }; ANS.dash = { hourly: hourly('m-1') };
  const asked = part => urls.filter(u => u.includes(part)).length;"""
_VIEWS = [str(ROOT / "src/views" / name) for name in ("cache-view.jsx", "context-growth-view-v2.jsx")]


@needs_node
def test_the_open_cache_page_asks_again_when_an_ingest_finishes():
    before, after = _run({}, """const answer = PAYLOAD; PAYLOAD = url => /api.(cache|context-growth.agg)/.test(url) ? new Promise(() => {}) : answer(url);
      await boot(); go('cache'); flush(); await settle(); const before = asked('/api/cache?'); await refresh(); return [before, asked('/api/cache?')];""",
                         loaded=[*SRC, *_VIEWS], ready=_READY)
    assert (before, after) == (1, 2)


@needs_node
def test_the_model_lists_are_asked_for_again_when_an_ingest_finishes():
    before, after = _run({}, "await boot(); const before = asked('/api/models'); await refresh(); return [before, asked('/api/models')];", loaded=SRC, ready=_READY)
    assert (before, after) == (1, 2)
