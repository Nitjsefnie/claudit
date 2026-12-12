import os
import sys
import time

_DEPLOYED = os.path.realpath(os.path.join(os.path.dirname(__file__), "..", "..", "src", "pricing.json"))


def _refuse(event, args):
    if event == "open" and str(args[0]).endswith("pricing.json") and os.path.realpath(args[0]) == _DEPLOYED:
        raise RuntimeError("a test child opened the deployed rate document: import tests.bounded_pricing in it")


sys.addaudithook(_refuse)
if _delay := os.environ.get("CLAUDIT_TEST_CHILD_DELAY_S"):  # set by scripts/ci/late_starts.py
    time.sleep(float(_delay))
