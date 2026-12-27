"""Settings for every test."""
import os

import pytest


@pytest.fixture(scope="session", autouse=True)
def no_test_touches_the_users_own_database(tmp_path_factory):
    """Commands without --db would otherwise use the state folder of the person who runs the tests."""
    before = os.environ.get("PLUMBLINE_DB")
    os.environ["PLUMBLINE_DB"] = str(tmp_path_factory.mktemp("state") / "default.sqlite3")
    yield
    os.environ.pop("PLUMBLINE_DB")
    if before is not None:
        os.environ["PLUMBLINE_DB"] = before
