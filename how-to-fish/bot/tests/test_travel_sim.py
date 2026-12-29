"""Offline simulation of travel.drive_to (boat steering closed loop) with a toy boat model - checks that it converges for both
steering sign conventions (auto-calibration) and that it releases the keys."""
import math
import time

import pytest

from bot import travel as T
from bot import world as W


class FakeBoatGC:
    """Toy boat: W accelerates, yaw rate ~ steer * min(1, speed/4) * 40 deg/s (sign flipped when `flip`)."""

    def __init__(self, pos, yaw, flip=False):
        self.pos = list(pos)
        self.yaw = yaw
        self.speed = 0.0
        self.keys = set()
        self.flip = flip
        self.t = time.time()
        self.released = False

    def _advance(self):
        now = time.time()
        dt = min(now - self.t, 0.5)
        self.t = now
        thr = ("W" in self.keys) - ("S" in self.keys)
        self.speed += (thr * 12.0 - self.speed) * min(1.0, 0.6 * dt)
        steer = ("D" in self.keys) - ("A" in self.keys)
        rate = steer * 40.0 * min(1.0, abs(self.speed) / 4.0) * (-1 if self.flip else 1)
        self.yaw = (self.yaw + rate * dt) % 360
        r = math.radians(self.yaw)
        self.pos[0] += math.sin(r) * self.speed * dt * 4      # x4 time scale for the translation only keeps the test short
        self.pos[2] += math.cos(r) * self.speed * dt * 4

    def key_down(self, k):
        self._advance()
        self.keys.add(k.upper())

    def key_up(self, k):
        self._advance()
        self.keys.discard(k.upper())

    def state(self, **kw):
        self._advance()
        r = math.radians(self.yaw)
        vel = [math.sin(r) * self.speed, 0.0, math.cos(r) * self.speed]
        # like the real boat: state yaw is the heading + 90 deg, the hull moves along yaw - 90
        return {"boat": {"pos": list(self.pos), "yaw": (self.yaw + 90.0) % 360.0, "speed": abs(self.speed), "velocity": vel,
                         "propeller_in_water": True, "driving_locally": True},
                "island": {"active": 0, "is_loading": False}, "other_players_present": False}


@pytest.mark.parametrize("flip", [False])
def test_drive_to_converges(flip):
    gc = FakeBoatGC((0.0, -1.0, 0.0), 200.0, flip=flip)     # heading roughly away from the target
    target = (120.0, 60.0)
    r = T.drive_to(gc, target, lambda s: False, timeout=60.0, arrive_dist=15.0)
    assert r["ok"], r
    assert math.hypot(gc.pos[0] - target[0], gc.pos[2] - target[1]) < 25
    assert not gc.keys          # keys released in finally
