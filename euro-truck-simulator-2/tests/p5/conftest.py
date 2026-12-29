"""P5 fixtures (map data and the recorded snapshots, read-only). Helpers: p5util.py."""
from __future__ import annotations

import json

import pytest

from p5util import RIG_SNAPSHOT, TRAFFIC_SNAPSHOT


@pytest.fixture(scope="session")
def md():
    from ets2bot.mapdata import MapData
    return MapData.load()


@pytest.fixture(scope="session")
def traffic_snapshot():
    with open(TRAFFIC_SNAPSHOT, encoding="utf-8") as f:
        return json.load(f)


@pytest.fixture(scope="session")
def rig_snapshot():
    with open(RIG_SNAPSHOT, encoding="utf-8") as f:
        snap = json.load(f)
    from ets2bot.sim import rig
    snap.setdefault("telemetry", rig.template_telemetry(snap))      # snapshot_sim.py records raw_hex only
    return snap


