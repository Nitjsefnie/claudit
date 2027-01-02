"""The default long-context meter. Read it through pricing, which re-exports it, so that
a patched threshold reaches every reader. Imports no backend module.
"""
from __future__ import annotations

# A request with a longer prompt bills all its tokens at these multiples. A model's
# bands in pricing.json override them.
LONG_CONTEXT_THRESHOLD = 272_000
LONG_CONTEXT_INPUT_MULT = 2.0
LONG_CONTEXT_OUTPUT_MULT = 1.5

# Which models have a meter is data: pricing.json's long_context_meters, bound as
# pricing.LONG_CONTEXT_MODELS.
