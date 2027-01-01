"""What the suite's conftest sets up: a non-production DSN, a short collection."""
import importlib
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests import conftest

_REPO_ROOT = Path(__file__).resolve().parents[1]

# The database backend/../.env names. Hardcoded so the check still means
# something in a checkout that has no .env at all (CI).
PRODUCTION_DB = "claudit"


def _dbname(dsn: str) -> str:
    """Database name out of a postgresql:// DSN, sans query string."""
    return dsn.rsplit("/", 1)[-1].split("?", 1)[0]


def _dotenv_value(path: Path, key: str) -> str | None:
    if not path.is_file():
        return None
    for line in path.read_text().splitlines():
        line = line.strip()
        if line.startswith(f"{key}="):
            return line.split("=", 1)[1].strip()
    return None


def test_conftest_default_wins_the_race_against_production_dotenv():
    """Importing backend.app loads the deployment's .env: the DSN in effect
    afterwards, whoever set it, must not be production's."""
    importlib.import_module("backend.app")  # triggers db.load_dotenv(".env")

    dsn = os.environ["CLAUDIT_DATABASE_URL_VIZ"]
    assert _dbname(dsn) != PRODUCTION_DB, f"the suite is pointed at the production database: {dsn}"

    configured = _dotenv_value(_REPO_ROOT / ".env", "CLAUDIT_DATABASE_URL_VIZ")
    if configured is not None:
        assert dsn != configured, f"the suite is pointed at the DSN .env deploys against: {dsn}"


@pytest.mark.parametrize("args, skipped", [
    (["tests/test_a.py::test_x", "tests/test_b.py"], True), (["tests"], None), (["tests/test_a.py", "tests/ci"], None),
])
def test_a_run_of_named_files_skips_only_the_other_test_files(args, skipped):
    config = SimpleNamespace(args=args)
    assert conftest.pytest_ignore_collect(Path("/r/tests/test_c.py"), config) is skipped
    for kept in ("test_a.py", "test_b.py", "ci"):
        assert conftest.pytest_ignore_collect(Path("/r/tests", kept), config) is None
