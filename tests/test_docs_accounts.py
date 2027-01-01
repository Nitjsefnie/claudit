"""README says enough to write a users.config row by hand."""
from __future__ import annotations

import re
from pathlib import Path

from backend import auth

README = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")


def test_the_salt_and_hash_encoding_is_documented():
    """The verifier decodes both as hex; pbkdf2_sha256$n$salt$hash elsewhere (Django) is a text salt and base64."""
    config: dict[str, str] = {}
    auth.set_web_password(config, "pw")
    *_, salt, digest = config[auth.WEB_PASSWORD_HASH_KEY].split("$")
    assert bytes.fromhex(salt) and bytes.fromhex(digest)
    section = README.split("\n## Auth\n")[1].split("\n## ")[0]
    assert re.search(r"hex[^.]*\bsalt|\bsalt[^.]*\bhex", section.split("versioned string")[1].split("Every login")[0])
