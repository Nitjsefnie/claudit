from __future__ import annotations

from datetime import timedelta

from backend import pricing
from tests.test_pricing_vendor import BARE, CUT, DEFAULT_ROW, HOST, R_OLD, _doc, _install


def test_a_request_before_the_vendor_row_began_costs_the_rows_first_price(monkeypatch):
    """The row begins when a run first saw the listing, after the model's release."""
    start = CUT - timedelta(days=30)
    doc = _doc(prefixed=False)
    doc["openrouter"]["models"][BARE] = {"id": "acme/glm-acme.9", "vendor_host": HOST}
    doc["providers"][BARE] = {HOST: [{"from": start.isoformat().replace("+00:00", "Z"), **R_OLD}]}
    _install(monkeypatch, doc)
    assert pricing.resolve(BARE, start).rates == R_OLD
    launch_day = pricing.resolve(BARE, start - timedelta(hours=1)).rates
    assert R_OLD["fresh"] != DEFAULT_ROW["fresh"]
    assert launch_day == R_OLD
