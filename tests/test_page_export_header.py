from __future__ import annotations

import importlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace


def test_times_labelled_utc_are_utc_whatever_the_database_session_answers_in(monkeypatch):
    """psycopg returns a timestamptz in the server's TimeZone, here an hour ahead."""
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts/plots"))
    timeline = importlib.import_module("ccusage_plot_timeline")
    prague = timezone(timedelta(hours=1))
    events = [{"timestamp": datetime(2026, 12, 30, 16, 39, tzinfo=prague), "costUSD": 1.0},
              {"timestamp": datetime(2026, 12, 31, 15, 44, tzinfo=prague), "costUSD": 1.0}]
    monkeypatch.setattr(timeline, "get_claude_info", lambda: (None, None))
    drawn: list[str] = []
    fig = SimpleNamespace(suptitle=lambda *a, **k: None, text=lambda _x, _y, text, **k: drawn.append(text))
    timeline._timeline_header(fig, events, timeline._timeline_ctx(events, None), None, None)  # pylint: disable=protected-access
    assert "Dec 30 15:39 – Dec 31, 2026 14:44 UTC" in drawn[0]


def test_a_range_over_new_year_shows_both_years(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts/plots"))
    render = importlib.import_module("ccusage_plot_render")
    titles: list[str] = []
    visible = [{"start": datetime(2026, 1, 18, tzinfo=timezone.utc), "end": datetime(2027, 1, 18, tzinfo=timezone.utc), "reqs": 1}]
    ctx = {"visible": visible, "xlim_start": visible[0]["start"], "xlim_end": visible[0]["end"], "tz": timezone.utc}
    render._burn_title(SimpleNamespace(set_title=lambda text, **k: titles.append(text)), ctx, [])  # pylint: disable=protected-access
    assert "Jan 18, 2026 – Jan 18, 2027 UTC" in titles[0]
