"""P7 fixtures: the real map (session scope; the place index is built once) and a guard that the tests
never create or remove the run's graceful-stop file data/STOP."""
from __future__ import annotations

import os

import pytest

from ets2bot.mission import observe as O


@pytest.fixture(scope="session", autouse=True)
def _stop_file_untouched():
    before = os.path.exists(O.STOP_FILE)
    yield
    assert os.path.exists(O.STOP_FILE) == before, "a P7 test changed data/STOP"


@pytest.fixture(scope="session")
def md():
    if not os.path.exists(os.path.join(O.MAP_DIR, "europe-roads.json")):
        pytest.skip("map export data/map not present")
    from ets2bot.mapdata import MapData
    return MapData.load()


@pytest.fixture(scope="session")
def pm(md):
    return O.place_map(md)
