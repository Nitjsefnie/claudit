"""compose.yaml hands the container every setting the setup docs tell a deploy to edit."""
from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
# What backend/.env.example sets, offers commented out, or lists as an operations toggle.
_NAMES = re.findall(r"^(?:#?|# - )(CLAUDIT_\w+)(?==| —)", (ROOT / "backend/.env.example").read_text(encoding="utf-8"), re.M)


@pytest.mark.parametrize("name", _NAMES)
def test_a_setting_in_dotenv_reaches_the_container(name):
    """CONTRIBUTING seeds the same .env for Compose, which passes on only what `environment` names."""
    app = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))["services"]["app"]
    assert name in app["environment"] or "env_file" in app
