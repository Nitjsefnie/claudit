from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
# Set, commented out, or listed as a toggle.
_NAMES = re.findall(r"^(?:#?|# - )(CLAUDIT_\w+)(?==| —)", (ROOT / "backend/.env.example").read_text(encoding="utf-8"), re.M)


@pytest.mark.parametrize("name", _NAMES)
def test_a_setting_in_dotenv_reaches_the_container(name):
    app = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))["services"]["app"]
    assert name in app["environment"] or "env_file" in app
