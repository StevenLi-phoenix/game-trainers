"""Pure-logic unit tests for bot/combat.py and bot/bosses.py helpers (no game, no sim)."""
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
from bot import aim, bosses, combat  # noqa: E402


class RecGC:
    def __init__(self):
        self.calls = []

    def key_down(self, k):
        self.calls.append(("down", k))

    def key_up(self, k):
        self.calls.append(("up", k))


def mkview(yaw=0.0, pitch=0.0, pos=(0, 0, 0), t=0.0, creatures=None, weapon=None, fire_forward=None):
    held = {"name": "SMG", "weapon": weapon} if weapon is not None else None
    s = {"time": t, "realtime": t, "player": {
        "pos": list(pos), "feet_pos": [pos[0], pos[1] - 0.85, pos[2]],
        "camera": {"yaw": yaw, "pitch": pitch, "pos": [pos[0], pos[1] + 0.7, pos[2]], "forward": list(aim.angles_to_dir(yaw, pitch))},
        "vitals": {"health": 80, "fullness": 70}, "held": held, "inventory": {"items": []}},
        "creatures": creatures or [], "boss": None}
    return combat.View(s)


def test_pilot_key_mapping():
    gc = RecGC()
    p = combat.Pilot(gc)
    v = mkview(yaw=90.0)          # facing +X, right = -Z
    p.go(v, 1, 0)
    assert p.down == {"W"}
    p.go(v, 0, 1)                 # +Z is to the left
    assert p.down == {"A"}
    p.go(v, -1, 0)
    assert p.down == {"S"}
    p.go(v, 1, -1)                # forward-right diagonal
    assert p.down == {"W", "D"}
    p.go(v, 1, 0, sprint=True)
    assert p.down == {"W", "shift"}
    p.stop()
    assert p.down == set()
    assert ("up", "W") in gc.calls


def test_tracks_fd_velocity_for_transform_moved_boss():
    tr = combat.Tracks()
    for i in range(10):
        c = {"id": 7, "pos": [i * 0.1 * 12.0, 24.0, 0.0], "vel": [0, 0, 0]}
        tr.update(mkview(t=i * 0.1, creatures=[c]))
    vel = tr.velocity(c)
    assert abs(vel[0] - 12.0) < 0.5 and abs(vel[1]) < 0.1


def test_tracks_prefers_reported_velocity():
    tr = combat.Tracks()
    c = {"id": 1, "pos": [0, 0, 0], "vel": [3, 0, 0]}
    tr.update(mkview(t=0.0, creatures=[c]))
    assert tr.velocity(c) == (3.0, 0.0, 0.0)


def test_closest_approach():
    d, t = bosses.closest_approach((0, 0, 0), (10, 0, 0), (-20, 0, 0), horizon=1.0)
    assert d < 0.9 and abs(t - 0.5) < 0.05
    d2, _ = bosses.closest_approach((0, 0, 0), (10, 0, 5), (-20, 0, 0), horizon=1.0)
    assert d2 > 4.9


def test_point_in_box_rotated():
    assert bosses.point_in_box((0, 0, 0), (0, 0, 0), (2, 2, 2))
    assert not bosses.point_in_box((5, 0, 0), (0, 0, 0), (2, 2, 2))
    # box 10 long in local z, yawed 90 deg -> long axis along world +X
    assert bosses.point_in_box((4.5, 0, 0), (0, 0, 0), (1, 1, 10), yaw=90.0)
    assert not bosses.point_in_box((0, 0, 4.5), (0, 0, 0), (1, 1, 10), yaw=90.0)


def test_profile_and_dps_order():
    smg = {"name": "SMG", "weapon": {"projectile_speed": 350, "projectile_gravity": 0, "time_between_shots": 0.05,
                                     "full_auto": True, "projectile_count": 1, "spread": 0, "damage": 30, "mag_size": 30, "ammo": 30}}
    pistol = {"name": "Pistol", "weapon": {"projectile_speed": 350, "projectile_gravity": 0, "time_between_shots": 0.15,
                                           "full_auto": False, "projectile_count": 1, "spread": 0, "damage": 30, "mag_size": 10, "ammo": 10}}
    shotgun = {"name": "Shotgun", "weapon": {"projectile_speed": 100, "time_between_shots": 0.22, "full_auto": False,
                                             "projectile_count": 25, "spread": 6.0, "damage": 9, "mag_size": 2}}
    ps = []
    for h in (smg, pistol, shotgun):
        v = mkview()
        v.held, v.weapon = h, h["weapon"]
        ps.append(combat.profile_held(v))
    assert ps[0].kind == "gun" and ps[0].auto
    assert ps[0].dps > ps[1].dps
    ctx = combat.Ctx.__new__(combat.Ctx)
    best = combat.Ctx.choose_weapon(ctx, ps, distance=40.0)
    assert best.name == "SMG"
    assert combat.Ctx.choose_weapon(ctx, ps[2:], distance=40.0) is None      # shotgun out of range
    kn = {"name": "Knife", "melee": {"damage": 22}}
    v = mkview()
    v.held, v.weapon, v.melee = kn, None, kn["melee"]
    k = combat.profile_held(v)
    assert k.kind == "melee" and 40 < k.dps < 80


def test_item_kind():
    assert combat.item_kind({"name": "Pistol", "is_weapon": True}) == "ranged"
    assert combat.item_kind({"name": "Knife"}) == "melee"
    assert combat.item_kind({"name": "Fishing Rod", "is_rod": True}) is None
    assert combat.item_kind({"name": "Cod", "is_creature": True}) is None


def test_camera_target_corrects_barrel_offset():
    ctx = combat.Ctx.__new__(combat.Ctx)
    # barrel points 2 deg right and 1 deg below the camera forward
    ff = aim.angles_to_dir(10.0 + 2.0, 5.0 + 1.0)
    w = {"fire_point": [0, 0, 0], "fire_forward": list(ff)}
    v = mkview(yaw=10.0, pitch=5.0, weapon=w)
    sol = aim.AimSolution(dir=(0, 0, 1), yaw=50.0, pitch=0.0, t_flight=0.1, t_total=0.1, impact=(0, 0, 0), muzzle=(0, 0, 0),
                          speed=350, gravity=0, hit_tolerance_deg=1.0)
    y, p = combat.Ctx.camera_target_for(ctx, v, sol)
    assert abs(y - 48.0) < 0.05 and abs(p - (-1.0)) < 0.05


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
