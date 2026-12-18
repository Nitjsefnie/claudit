"""A member a line decoder leaves unbuilt is one no other backend module names."""
from __future__ import annotations

import ast
import io
from pathlib import Path
import tokenize

from backend import line_decoders


def _left_out(shape: object):
    if isinstance(shape, dict):
        for key, sub in shape.items():
            yield from [key] if sub is False else _left_out(sub)
    elif isinstance(shape, list):
        yield from _left_out(shape[0])


def test_no_backend_module_names_a_member_its_decoder_leaves_out():
    left_out = {key for shape in line_decoders.SHAPES for key in _left_out(shape)}
    named = set()
    for path in Path(line_decoders.__file__).parent.glob("*.py"):
        if path.name != "line_decoders.py":
            tokens = tokenize.generate_tokens(io.StringIO(path.read_text(encoding="utf-8")).readline)
            named |= {ast.literal_eval(t.string) for t in tokens if t.type == tokenize.STRING}
    decoders = [value for value in vars(line_decoders).values() if isinstance(getattr(value, "__self__", value), line_decoders.Decoder)]
    assert len(decoders) == len(line_decoders.SHAPES), decoders
    assert left_out and {"message", "payload"} <= named and not left_out & named, sorted(left_out & named)


def test_claude_builds_only_the_structured_patch_of_a_tool_use_result():
    assert line_decoders.claude_loads(b'{"toolUseResult":{"structuredPatch":[],"originalFile":"x"}}') == {"toolUseResult": {"structuredPatch": []}}
    assert line_decoders.claude_loads(b'{"toolUseResult":"Error: no match"}') == {"toolUseResult": "Error: no match"}
