"""combat.py -- shared combat core for the How to Fish bot.

Public, stable entry points (other modules, e.g. fishing.py, may rely on these):

    kill_creature(gc, creature_id, *, timeout=15.0, weapon="auto", ...) -> {ok, killed, reason, shots, elapsed, ...}
    Ctx(gc)                      -- stateful combat helper: state refresh, weapons/reload, barrel-aim, melee, navigation
    View(state)                  -- parsed `state` snapshot

Design notes (see docs/notes.md, docs/notes.md, bot/aim.py):
  * Nothing is hit-scan, guns have no gravity, camera recoil kicks 1-6 deg per shot and never decays -> every loop
    iteration re-reads the camera from `state` and re-issues a closed-loop `look_at(yaw, pitch)`.
  * The bullet leaves `FirePoint` along `FirePoint.forward`, not along the camera ray.  When the mod reports
    `held.weapon.fire_point/fire_forward` we aim the *barrel* (camera angles corrected by the measured offset between
    fire_forward and the camera forward); otherwise we aim the camera.
  * Only input is produced (keys, mouse buttons, look_at deltas).  Fights move by WASD (strafe/sprint/jump); the only
    teleports left are last-resort `escape_teleport(reason="stuck"|"rescue")` (see README, scope).
  * Never `except: pass`; fatal conditions raise `Abort` (other players present, player dead, input blocked).
"""
from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from bot import aim
from bot.client import GameClient, GameError
from bot import economy   # inventory / eat helpers are owned by the economy module (docs/notes.md)
from bot import nav       # A* + WASD walking ; walking is always tried before any teleport
# vector helpers live in bot/vec.py (single source of truth).  NOTE: combat's historical `norm` is the vector
# MAGNITUDE (== vec.length), NOT vec.norm (the unit vector); other modules should import from bot.vec directly.
from bot.vec import add, dist, hdir, hdist  # noqa: F401  (re-exported for older importers)
from bot.vec import length as norm  # noqa: F401

log = logging.getLogger(__name__)
Vec3 = Tuple[float, float, float]

# ------------------------------------------------------------------------------------------------ small math helpers
def v3(a) -> Vec3:
    return (float(a[0]), float(a[1]), float(a[2]))


def target_point(c: dict) -> Vec3:
    """Best aim point of a creature dict: collider bounds centre (mod 1.3+), else rigidbody centre of mass, else transform."""
    for k in ("bounds_center", "com", "pos"):
        if c.get(k):
            return v3(c[k])
    return (0.0, 0.0, 0.0)


def target_radius(c: dict, fallback: float = 0.5) -> float:
    """Hit radius from the union-of-colliders AABB (bounds_size): ~half the median extent, clipped."""
    bs = c.get("bounds_size")
    if bs and len(bs) == 3:
        ext = sorted(abs(float(x)) for x in bs)
        return max(0.15, min(5.0, 0.5 * ext[1]))
    return fallback


def _in_box(p: Vec3, center: Vec3, size: Vec3, margin: float = 0.0) -> bool:
    """Axis-aligned box test (the mod reports world AABBs for trigger colliders)."""
    return (abs(p[0] - center[0]) <= size[0] / 2 + margin and abs(p[1] - center[1]) <= size[1] / 2 + margin + 6.0
            and abs(p[2] - center[2]) <= size[2] / 2 + margin)


class Abort(RuntimeError):
    """Fatal for the current routine (other players present, player dead, inputs blocked, game gone)."""


# ------------------------------------------------------------------------------------------------ view of `state`
class View:
    """Parsed snapshot of `state` (only what combat needs).  `raw` keeps the whole dict."""

    def __init__(self, s: dict):
        self.raw = s
        self.t = float(s.get("time") or 0.0)            # Time.time (game seconds)
        self.rt = float(s.get("realtime") or 0.0)
        self.others = bool(s.get("other_players_present"))
        p = s.get("player") or {}
        self.player = p
        self.ok = bool(p)
        cam = p.get("camera") or {}
        self.pos: Vec3 = v3(p["pos"]) if p.get("pos") else (0.0, 0.0, 0.0)
        self.feet: Vec3 = v3(p["feet_pos"]) if p.get("feet_pos") else self.pos
        self.cam_pos: Vec3 = v3(cam["pos"]) if cam.get("pos") else (self.pos[0], self.pos[1] + 0.7, self.pos[2])
        self.yaw = float(cam.get("yaw") or 0.0)
        self.pitch = float(cam.get("pitch") or 0.0)
        self.fwd: Vec3 = v3(cam["forward"]) if cam.get("forward") else aim.angles_to_dir(self.yaw, self.pitch)
        self.fov = cam.get("fov")
        self.dead = bool(p.get("dead"))
        self.blocked = bool(p.get("block_inputs"))
        self.grounded = bool(p.get("grounded", True))
        self.swimming = bool(p.get("swimming")) or bool(p.get("head_underwater"))
        self.on_boat = bool(p.get("on_boat"))
        vit = p.get("vitals") or {}
        self.health = float(vit.get("health") if vit.get("health") is not None else 100)
        self.fullness = float(vit.get("fullness") if vit.get("fullness") is not None else 100)
        self.fire = float(vit.get("fire") or 0)
        self.poison = float(vit.get("poison") or 0)
        self.held = p.get("held")
        self.weapon = (self.held or {}).get("weapon")
        self.melee = (self.held or {}).get("melee")
        self.inv = p.get("inventory") or {}
        self.creatures: List[dict] = s.get("creatures") or []
        self.items: List[dict] = s.get("items") or []
        self.projectiles: List[dict] = s.get("projectiles") or []
        self.aim: dict = s.get("aim") or {}                  # in-mod aim_track telemetry (plugin 1.6.0)
        # hostile ground hazards published by the mod: whale lava pools, pufferfish poison puddles -> (pos, radius)
        self.hazards: List[Tuple[Vec3, float]] = []
        for key in ("lava_pools", "poison_pools"):
            for h in s.get(key) or []:
                if h.get("pos"):
                    self.hazards.append((v3(h["pos"]), float(h.get("radius") or 1.0)))
        self.boss: Optional[dict] = s.get("boss")
        isl = s.get("island") or {}
        self.water_height = isl.get("water_height")

    # -- lookups
    def creature(self, cid) -> Optional[dict]:
        for c in self.creatures:
            if c.get("id") == cid:
                return c
        if self.boss and self.boss.get("id") == cid:
            return self.boss          # the boss block carries the creature fields too
        return None

    def item(self, iid) -> Optional[dict]:
        for it in self.items:
            if it.get("id") == iid:
                return it
        return None

    def inventory_slots(self) -> List[Tuple[int, dict]]:
        out = []
        for e in self.inv.get("items") or []:
            it = e.get("item")
            if it:
                out.append((int(e.get("slot", 0)), it))
        return out

    @property
    def held_name(self) -> str:
        return ((self.held or {}).get("name") or "") if self.held else ""

    def alive_hostiles(self, max_dist=60.0, *, exclude_ids=()) -> List[dict]:
        out = []
        for c in self.creatures:
            if c.get("dead") or c.get("held_by") or c.get("id") in exclude_ids:
                continue
            if (c.get("max_hp") or 0) <= 0 and (c.get("hp") or 0) <= 0:
                continue
            if (c.get("dist") if c.get("dist") is not None else dist(self.pos, v3(c["pos"]))) > max_dist:
                continue
            out.append(c)
        return out


def _norm_name(s: Optional[str]) -> str:
    return "".join(ch for ch in (s or "").lower() if ch.isalnum())


# ------------------------------------------------------------------------------------------------ target tracking
class Tracks:
    """Position history per creature id -> finite-difference velocity (transform-moved bosses report vel=0)."""

    def __init__(self, window: float = 0.30, keep: float = 2.0):
        self.window, self.keep = window, keep
        self.h: Dict[int, List[Tuple[float, Vec3]]] = {}

    def update(self, v: View) -> None:
        seen = set()
        for c in v.creatures:
            cid = c.get("id")
            if cid is None or not c.get("pos"):
                continue
            seen.add(cid)
            h = self.h.setdefault(cid, [])
            if not h or v.t > h[-1][0]:
                h.append((v.t, target_point(c)))
            while len(h) > 2 and v.t - h[0][0] > self.keep:
                h.pop(0)
        for cid in [k for k, h in self.h.items() if k not in seen and v.t - h[-1][0] > 3.0]:
            del self.h[cid]

    def fd_velocity(self, cid) -> Optional[Vec3]:
        h = self.h.get(cid)
        if not h or len(h) < 2:
            return None
        t1, p1 = h[-1]
        ref = None
        for t0, p0 in reversed(h[:-1]):
            if t1 - t0 >= 0.05:
                ref = (t0, p0)
                if t1 - t0 >= self.window:
                    break
        if ref is None:
            return None
        dt = t1 - ref[0]
        return ((p1[0] - ref[1][0]) / dt, (p1[1] - ref[1][1]) / dt, (p1[2] - ref[1][2]) / dt)

    def velocity(self, c: dict) -> Vec3:
        rep = v3(c["vel"]) if c.get("vel") else (0.0, 0.0, 0.0)
        fd = self.fd_velocity(c.get("id"))
        if fd is not None and norm(rep) < 0.05 and norm(fd) > 0.5:
            return fd
        return rep


# ------------------------------------------------------------------------------------------------ waypoints
class SafeSpots:
    """Waypoints: positions where the player stood on dry ground (or raycast-verified ground).  Used to walk to a spot with
    line of fire and as the destination of a last-resort stuck/rescue teleport."""

    def __init__(self, maxn: int = 80, spacing: float = 3.0):
        self.spots: List[Vec3] = []
        self.maxn, self.spacing = maxn, spacing

    def update(self, v: View) -> None:
        if not v.ok or v.dead or v.swimming or v.on_boat or not v.grounded:
            return
        if self.spots and hdist(self.spots[-1], v.pos) < self.spacing and abs(self.spots[-1][1] - v.pos[1]) < 1.0:
            return
        for s in self.spots:
            if hdist(s, v.pos) < self.spacing * 0.8 and abs(s[1] - v.pos[1]) < 1.0:
                return
        self.spots.append(v.pos)
        if len(self.spots) > self.maxn:
            self.spots.pop(0)

    def add(self, pos: Vec3) -> None:
        for s in self.spots:
            if hdist(s, pos) < self.spacing * 0.6 and abs(s[1] - pos[1]) < 1.0:
                return
        self.spots.append(pos)
        if len(self.spots) > self.maxn:
            self.spots.pop(0)

    def best(self, me: Vec3, avoid: Sequence[Vec3], *, min_d: float, max_d: float, min_move: float = 4.0,
             anchor: Optional[Tuple[Vec3, float]] = None,
             zones: Sequence[Tuple[Vec3, float]] = ()) -> Optional[Vec3]:
        best, best_score = None, -1e9
        for s in self.spots:
            if any(hdist(s, zp) < zr + 1.0 for zp, zr in zones):
                continue                      # fire / poison pool on that spot
            dm = hdist(s, me)
            if dm < min_move or dm > max_d:
                continue
            da = min((hdist(s, a) for a in avoid), default=1e9)
            if da < min_d:
                continue
            if anchor is not None and hdist(s, anchor[0]) > anchor[1]:
                continue
            score = min(da, 3 * min_d) - 0.15 * dm
            if score > best_score:
                best, best_score = s, score
        return best


# ------------------------------------------------------------------------------------------------ weapons
RANGED_TOKENS = ("pistol", "smg", "rifle", "shotgun", "sniper", "bow", "ak", "gun", "uzi")
MELEE_TOKENS = ("knife", "knuckle", "sword", "machete", "axe", "bat", "club", "fist", "hammer")
_SPEC_BY_NAME = (("assaultrifle", "assault_rifle"), ("ak", "assault_rifle"), ("sniper", "sniper_rifle"),
                 ("shotgun", "shotgun"), ("pistol", "pistol"), ("smg", "smg"), ("bow", "bow"),
                 ("rifle", "assault_rifle"))


def item_kind(item: Optional[dict]) -> Optional[str]:
    """'ranged' | 'melee' | None for an inventory/held item dict (ItemInfo)."""
    if not item:
        return None
    if item.get("weapon") is not None or item.get("is_weapon"):
        return "ranged"
    if item.get("melee") is not None:
        return "melee"
    n = _norm_name(item.get("name")) + " " + _norm_name(item.get("display_name"))
    if any(t in n for t in MELEE_TOKENS):
        return "melee"
    if any(t in n for t in RANGED_TOKENS) and not item.get("is_rod") and not item.get("is_creature"):
        return "ranged"
    return None


def spec_key_for(name: str) -> Optional[str]:
    n = _norm_name(name)
    for tok, key in _SPEC_BY_NAME:
        if tok in n:
            return key
    return None


@dataclass
class WProf:
    """Measured / derived profile of the currently held weapon."""
    slot: int
    name: str
    kind: str                       # 'gun' | 'bow' | 'melee' | 'fist'
    speed: float = 350.0
    gravity: float = 0.0
    interval: float = 0.15
    auto: bool = False
    pellets: int = 1
    spread: float = 0.0
    damage: float = 25.0
    mag: int = 10
    reload_s: float = 1.6
    reach: float = 1.5              # melee
    cast_r: float = 0.5
    melee_spec: str = "knife"
    dps: float = 0.0
    effective_range: float = 120.0

    @property
    def ranged(self) -> bool:
        return self.kind in ("gun", "bow")


def estimate_dps(p: WProf, hit_frac: float = 0.75) -> float:
    if p.kind == "melee":
        return p.damage / aim.melee_cycle_time(aim.MELEE.get(p.melee_spec, aim.MELEE["knife"])) * 0.85
    if p.kind == "fist":
        return p.damage / 0.3
    if p.kind == "bow":
        return p.damage / max(1.0, p.interval) * 0.5
    cyc = p.interval if p.auto else max(p.interval, 0.13)     # semi-auto: click latency floor
    shots = max(1, p.mag)
    t_mag = shots * cyc + p.reload_s
    pellets_eff = p.pellets * (0.25 if p.spread > 1.0 else 1.0)   # shotgun cone: most pellets miss beyond ~10 m
    return p.damage * pellets_eff * shots / t_mag * hit_frac


def dps_at(p: WProf, distance: float) -> float:
    """Estimated dps against a target `distance` m away: a pellet cone (spread > 1 deg) is only effective up close."""
    if p.spread > 1.0:
        full = estimate_dps(p, 0.75) / 0.25             # undo the generic 0.25 pellet factor
        eff = 0.95 if distance <= 4.0 else max(0.08, 0.95 - (distance - 4.0) * 0.075)
        return full * eff
    return p.dps


def profile_held(v: View, slot: int = -1) -> Optional[WProf]:
    """Build a WProf from `state.player.held` (needs the mod's held.weapon / held.melee blocks)."""
    h = v.held
    if not h:
        f = WProf(slot=-1, name="fist", kind="fist", damage=3.0, effective_range=2.0)   # PlayerPunching: 3 dmg, 1.5 m
        f.dps = estimate_dps(f)
        return f
    w, m = v.weapon, v.melee
    name = h.get("name") or ""
    if w:
        key = spec_key_for(name)
        spec = aim.WEAPONS.get(key) if key else None
        is_bow = (w.get("uses_arrows") is True) or key == "bow" or w.get("class") == "Bow"
        speed = float(w.get("projectile_speed") or (spec.speed if spec else 350.0))
        grav = w.get("projectile_gravity")
        grav = float(grav) if grav is not None else (spec.gravity if spec else 0.0)
        interval = float(w.get("time_between_shots") or (spec.interval if spec else 0.15))
        mag = int(w.get("mag_size") or (spec.mag if spec else 10))
        p = WProf(slot=slot, name=name, kind="bow" if is_bow else "gun", speed=speed, gravity=grav, interval=interval,
                  auto=bool(w.get("full_auto")), pellets=int(w.get("projectile_count") or 1),
                  spread=float(w.get("spread") or 0.0), damage=float(w.get("damage") or (spec.damage[0] if spec else 25)),
                  mag=mag, reload_s=(spec.reload_s if spec else 1.6))
        p.dps = estimate_dps(p)
        p.effective_range = 20.0 if (p.spread > 1.0) else 300.0
        return p
    if m or item_kind(h) == "melee":
        key = "brass_knuckles" if "knuckle" in _norm_name(name) else "knife"
        spec = aim.MELEE[key]
        dmg = float((m or {}).get("damage") or spec.damage[0])
        p = WProf(slot=slot, name=name, kind="melee", damage=dmg, reach=spec.reach, cast_r=spec.cast_radius, melee_spec=key)
        p.dps = estimate_dps(p)
        p.effective_range = spec.reach + spec.cast_radius
        return p
    return None


_WCACHE: Dict[str, WProf] = {}      # normalized item name -> last measured profile (shared by all Ctx instances)


def static_profile(name: str, kind: str, slot: int) -> WProf:
    """Profile from the aim.py tables (damage level 0) -- used to rank weapons without equipping them."""
    key = spec_key_for(name)
    if kind == "ranged" and key and key in aim.WEAPONS:
        sp = aim.WEAPONS[key]
        p = WProf(slot=slot, name=name, kind="bow" if sp.kind == "bow" else "gun", speed=sp.speed, gravity=sp.gravity,
                  interval=sp.interval, auto=sp.full_auto, pellets=sp.pellets, spread=sp.spread_deg, damage=float(sp.damage[0]),
                  mag=sp.mag, reload_s=sp.reload_s)
        p.effective_range = 20.0 if sp.spread_deg > 1.0 else 300.0
    elif kind == "melee":
        mk = "brass_knuckles" if "knuckle" in _norm_name(name) else "knife"
        sp = aim.MELEE[mk]
        p = WProf(slot=slot, name=name, kind="melee", damage=float(sp.damage[0]), reach=sp.reach, cast_r=sp.cast_radius,
                  melee_spec=mk, effective_range=sp.reach + sp.cast_radius)
    else:
        p = WProf(slot=slot, name=name, kind="gun")
    p.dps = estimate_dps(p)
    return p


# ------------------------------------------------------------------------------------------------ movement
class Pilot:
    """Holds WASD(+shift) keys so the player moves along a world-space direction, with minimal key traffic."""

    def __init__(self, gc: GameClient):
        self.gc = gc
        self.down: set = set()

    def set_keys(self, want: set) -> None:
        for k in sorted(self.down - want):
            self.gc.key_up(k)
        for k in sorted(want - self.down):
            self.gc.key_down(k)
        self.down = set(want)

    def go(self, v: View, dx: float, dz: float, sprint: bool = False, deadzone: float = 0.38) -> None:
        n = math.hypot(dx, dz)
        if n < 1e-6:
            self.set_keys(set())
            return
        dx, dz = dx / n, dz / n
        yaw = math.radians(v.yaw)
        fwd = (math.sin(yaw), math.cos(yaw))
        right = (math.cos(yaw), -math.sin(yaw))
        f = dx * fwd[0] + dz * fwd[1]
        r = dx * right[0] + dz * right[1]
        want = set()
        if f > deadzone:
            want.add("W")
        elif f < -deadzone:
            want.add("S")
        if r > deadzone:
            want.add("D")
        elif r < -deadzone:
            want.add("A")
        if sprint and want:
            want.add("shift")
        self.set_keys(want)

    def stop(self) -> None:
        self.set_keys(set())


# ------------------------------------------------------------------------------------------------ hit accounting
def wilson_ci(hits: int, n: int, z: float = 1.96) -> Tuple[float, float]:
    """95% Wilson score interval for a hit rate (lo, hi)."""
    if n <= 0:
        return 0.0, 1.0
    p = hits / n
    den = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return max(0.0, centre - half), min(1.0, centre + half)


class AimStats:
    """Hit/miss accounting per (weapon, target type): a shot (burst for full-auto) is a HIT when the target's hp dropped
    within 0.5 s of it.  Exposed as `combat.STATS`; `summary()` gives {key: {shots, hits, rate, ci95}}."""

    def __init__(self):
        self.rows: Dict[Tuple[str, str], List[int]] = {}
        self.log: List[dict] = []

    def reset(self) -> None:
        self.rows.clear()
        self.log.clear()

    def add(self, weapon: str, ttype: str, shots: int, hits: int, dist_m: float = 0.0, **extra) -> None:
        r = self.rows.setdefault((weapon, ttype), [0, 0])
        r[0] += shots
        r[1] += hits
        self.log.append(dict(weapon=weapon, target=ttype, shots=shots, hits=hits, dist=round(dist_m, 1), **extra))

    def summary(self) -> Dict[str, dict]:
        out = {}
        for (w, t), (n, h) in self.rows.items():
            lo, hi = wilson_ci(h, n)
            out["%s/%s" % (w, t)] = {"shots": n, "hits": h, "rate": round(h / n, 3) if n else None,
                                     "ci95": (round(lo, 3), round(hi, 3))}
        return out


STATS = AimStats()


def ray_box(o: Sequence[float], d: Sequence[float], c: Sequence[float], half: Sequence[float]) -> bool:
    """Does the ray o + t*d (t >= 0) pass through the axis-aligned box (centre c, half extents `half`)?  Slab test."""
    tmin, tmax = 0.0, 1e9
    for i in range(3):
        if abs(d[i]) < 1e-9:
            if abs(o[i] - c[i]) > half[i]:
                return False
            continue
        t1, t2 = (c[i] - half[i] - o[i]) / d[i], (c[i] + half[i] - o[i]) / d[i]
        if t1 > t2:
            t1, t2 = t2, t1
        tmin, tmax = max(tmin, t1), min(tmax, t2)
        if tmin > tmax:
            return False
    return True


# ------------------------------------------------------------------------------------------------ the context
@dataclass
class AimResult:
    ok: bool                         # look_at executed
    err_deg: float = 99.0            # residual angular error of the barrel vs the solved direction after look_at
    tol_deg: float = 1.0
    aligned: bool = False
    near: bool = False               # within 2x tolerance (hysteresis for releasing an auto trigger)
    dist: float = 0.0
    t_flight: float = 0.0
    note: str = ""
    view: Optional["View"] = None    # fresh state taken after the aim (verification); use it for the trigger decision
    sure: bool = False               # all gates passed: ray through the shrunk hitbox, barrel settled, ADS ready, clear line
    gates: str = ""                  # which gate failed (debug)

class _WeaponMixin:
    """WEAPONS: inventory -> profiles (measured from held.weapon / aim.py tables), selection, RELOAD handling and the trigger.

    Reload facts (live): a gun can sit at ammo 0 with reload_queued=True, reloading=False for ever; service_weapon() drives it (R, then re-draw) and nothing ever clicks while the gun is busy.  Guns are fired aimed-down-sights (RMB) so the barrel lines up with the screen centre."""

    def weapons_in_inventory(self, v: Optional[View] = None) -> List[Tuple[int, dict, str]]:
        v = v or self.v
        out = []
        for slot, it in v.inventory_slots():
            k = item_kind(it)
            if k:
                out.append((slot, it, k))
        return out

    def equip_slot(self, slot: int, expect_name: Optional[str] = None, timeout: float = 1.5) -> View:
        """Select inventory slot (0-based) through economy.select_slot and return a fresh View."""
        r = economy.select_slot(self.gc, slot)
        if not r.get("ok"):
            log.warning("%s equip_slot(%s) failed: %s", self.name, slot, r.get("reason"))
        return self.refresh()

    def unequip(self) -> None:
        r = economy.unequip(self.gc)
        if not r.get("ok"):
            log.warning("%s unequip failed: %s", self.name, r.get("reason"))

    def probe_weapons(self, v: Optional[View] = None) -> List[WProf]:
        """Equip every weapon slot once and measure its profile (damage/interval/mag from the live state)."""
        v = v or self.refresh()
        profs = []
        for slot, it, kind in self.weapons_in_inventory(v):
            v = self.equip_slot(slot, it.get("name"))
            p = profile_held(v, slot)
            t_end = time.time() + 1.2
            while kind == "ranged" and (p is None or p.kind == "fist") and time.time() < t_end:
                time.sleep(0.15)                 # the gun's weapon block is not in the state yet right after the swap (seen live: Pistol skipped -> knife-only fight)
                v = self.refresh()
                p = profile_held(v, slot)
            if p and p.kind != "fist":
                p.slot = slot
                profs.append(p)
                _WCACHE[_norm_name(p.name)] = p
        self._probed = profs
        log.info("%s probed weapons: %s", self.name, [(p.name, p.kind, round(p.dps)) for p in profs])
        return profs

    def choose_weapon(self, profs: Sequence[WProf], *, distance: float = 20.0, prefer: str = "best",
                      allow_melee: bool = True) -> Optional[WProf]:
        cands = []
        for p in profs:
            if p.kind == "melee" and not allow_melee:
                continue
            if p.ranged and distance > p.effective_range:
                continue
            cands.append(p)
        if not cands:
            return None
        if prefer == "melee":
            m = [p for p in cands if p.kind == "melee"]
            if m:
                return max(m, key=lambda p: p.dps)
        if prefer == "ranged":
            r = [p for p in cands if p.ranged]
            if r:
                return max(r, key=lambda p: dps_at(p, distance))
        return max(cands, key=lambda p: dps_at(p, distance))

    def ensure_weapon(self, v: Optional[View] = None, *, prefer: str = "best", distance: float = 20.0,
                      allow_melee: bool = True, reprobe: bool = False, fast: bool = False) -> Optional[WProf]:
        """Make the best available weapon the held item.  None/fist -> bare hands.
        fast=True: rank by cached measurements / the static aim.py tables instead of equipping every weapon first."""
        v = v or self.refresh()
        if fast and not reprobe:
            profs = []
            for slot, it, kind in self.weapons_in_inventory(v):
                c = _WCACHE.get(_norm_name(it.get("name")))
                if c is not None:
                    c = WProf(**{**c.__dict__, "slot": slot})
                else:
                    c = static_profile(it.get("name") or "", kind, slot)
                profs.append(c)
        else:
            profs = self._probed
            if reprobe or not profs:
                profs = self.probe_weapons(v)
        best = self.choose_weapon(profs, distance=distance, prefer=prefer, allow_melee=allow_melee)
        v = self.refresh()
        if best is None:
            if v.held and not (v.weapon or v.melee):
                self.unequip()
                v = self.refresh()
            self.prof = profile_held(v)
            return self.prof
        if not v.held or _norm_name(v.held_name) != _norm_name(best.name):
            v = self.equip_slot(best.slot, best.name)
        p = profile_held(v, best.slot)
        if p is not None and p.kind != "fist":
            _WCACHE[_norm_name(p.name)] = p
        self.prof = p or best
        return self.prof

    def reload_if_idle(self, v: View, frac: float = 0.25) -> bool:
        w = v.weapon
        if not w or w.get("reloading") or w.get("ammo") is None:
            return False
        mag = int(w.get("mag_size") or 0)
        if mag and int(w["ammo"]) <= max(1, int(mag * frac)) and int(w["ammo"]) < mag:
            self.gc.tap("r")
            return True
        return False

    def weapon_busy(self, v: View) -> bool:
        """True while the held gun cannot fire: empty, reload queued/running, or `can_shoot` false after a reload request, or inside the
        hold_off() window after a reload tap / re-draw / weapon switch.  The caller sends aim_stop and injects nothing (the camera stays
        where it is: the barrel swings with the animation) but keeps MOVING; aiming restarts when this turns False."""
        if v.t < self._busy_until:
            return True
        w = v.weapon
        if not w or w.get("ammo") is None:
            return False
        return (int(w["ammo"]) <= 0 or bool(w.get("reloading")) or bool(w.get("reload_queued")))

    def weapon_ready(self, v: View) -> bool:
        w = v.weapon
        if not w:
            return True
        if w.get("reloading") or w.get("reload_queued"):
            return False
        if w.get("ammo") is not None and int(w["ammo"]) <= 0:
            return False
        return True

    def hold_off(self, v: View, secs: float) -> None:
        """No aim input for `secs` game seconds (the barrel swings with the reload / draw animation; chasing it shakes the camera)."""
        self._busy_until = max(self._busy_until, v.t + secs)

    def service_weapon(self, v: View) -> bool:
        """Get an empty / stuck gun reloading (live finding: ammo 0, reload_queued true, reloading false = never started).
        Ladder: release the trigger -> tap R (0.3 s) -> re-draw the weapon (1.2 s: OnDrop clears the cooldown flag) ->
        tap R again.  Returns True while the weapon is unusable (caller must not click)."""
        w = v.weapon
        if not w or w.get("ammo") is None:
            self._dry_since = None
            return False
        empty = int(w["ammo"]) <= 0
        stuck = bool(w.get("reload_queued")) and not w.get("reloading")
        if not (empty or stuck):
            self._dry_since = None
            self._reload_stage = 0
            return bool(w.get("reloading"))
        self.stop_fire()
        if w.get("reloading"):
            return True
        if self._dry_since is None:
            self._dry_since, self._reload_stage = v.t, 0
        dt = v.t - self._dry_since
        if self._reload_stage == 0 and dt > 0.3:
            self.gc.tap("r")
            self.hold_off(v, 0.5)
            self._reload_stage = 1
        elif self._reload_stage == 1 and dt > 1.2:
            log.warning("%s reload never started (ammo=%s queued=%s) -> re-drawing the weapon", self.name, w.get("ammo"),
                        w.get("reload_queued"))
            slot = (v.inv or {}).get("cur_slot")
            self.unequip()
            if isinstance(slot, int) and slot >= 0:
                economy.select_slot(self.gc, slot)
            self.hold_off(v, 1.0)
            self._reload_stage = 2
        elif self._reload_stage == 2 and dt > 2.5:
            self.gc.tap("r")
            self._reload_stage = 3
        elif self._reload_stage == 3 and dt > 5.0:
            self._dry_since = v.t
            self._reload_stage = 0
        return True

    # ---- in-mod aimbot (plugin 1.6.0 `aim_track`): per-frame barrel PD loop + auto fire inside the game -------------
    def track(self, v: View, tgt: dict, *, point: str = "auto", fire: bool = True, max_err: float = 0.6,
              duration: float = 6.0, ads: bool = True, settle_frames: int = 4, static: bool = False) -> bool:
        """Start (or keep) the mod's aim_track on `tgt` (creature id, or a static world point when `static`).  Returns
        False when the mod has no aim_track (older plugin) -> callers fall back to the Python loop (aim_at)."""
        if not self._track_ok:
            return False
        a = v.aim or {}
        tol = round(max_err * 2) / 2.0 if max_err < 4.0 else float(round(max_err))        # re-issue only when the tolerance bucket changes
        key = (tgt.get("id") if not static else tuple(round(x, 2) for x in target_point(tgt)), point, fire, tol, ads)
        if a.get("active") and self._track_key == key and v.t - self._track_t < duration * 0.6:
            return True
        spec = {"cmd": "aim_track", "aim_point": point, "ads": ads, "duration_s": duration, "wait": False, "use_barrel": True,
                "target": ({"pos": list(target_point(tgt))} if static else {"creature_id": tgt.get("id")})}
        if fire:
            spec["auto_fire"] = {"button": "left", "require_ads": ads, "settle_frames": settle_frames, "max_err_deg": max_err,
                                 "los_check": True, "min_interval_s": 0}
        try:
            cmd = spec.pop("cmd")
            self.gc.call(cmd, **spec)
        except GameError as e:
            log.warning("%s aim_track unavailable (%s) -> Python aim loop", self.name, e)
            self._track_ok = False
            return False
        self._track_key, self._track_t = key, v.t
        self._aim_ctx = dict(tid=tgt.get("id"), ttype=str(tgt.get("type") or tgt.get("name")),
                             dist=dist(v.cam_pos, target_point(tgt)), weapon=(self.prof.name if self.prof else "?"))
        return True

    def _barrel_unsettled(self, v: View, settle: float = 0.4) -> bool:
        """True while the gun model is in a reload / draw / switch animation and for `settle` s after it ended."""
        if self.weapon_busy(v):
            self._unsettled_t = v.t
            return True
        return v.t - getattr(self, "_unsettled_t", -1e9) < settle

    def eyes_on(self, v: View, tgt: dict, *, point: str = "bounds_center", ads: bool = True) -> None:
        """Reload / draw / weapon switch: keep the CAMERA on the target without firing (seen live: the view must follow
        the target while reloading).  Mod >= 1.7.1 tracks along the camera ray while the gun is paused; older mods: plain aim_stop."""
        if not self._track_ok or tgt is None or not tgt.get("id"):
            self.stop_track()
            return
        if not self.track(v, tgt, point=point, fire=False, max_err=2.0, duration=5.0, ads=ads, settle_frames=1):
            self.stop_track()

    def stop_track(self) -> None:
        if self._track_key is not None:
            self._track_key = None
            try:
                self.gc.call("aim_stop")
            except GameError as e:
                log.warning("%s aim_stop: %s", self.name, e)

    def ads_hold(self, v: View, want: bool = True) -> None:
        """Hold RMB (aim down sights) for guns that can ADS: pulls the barrel onto the screen centre and damps the model
        recoil (Weapon.AddModelRecoil x AdsRecoil*Multi).  Sprint is impossible while ADS -> evasion releases it."""
        w = v.weapon
        can = bool(w and w.get("can_ads"))
        if want and can and not self.ads_down:
            self.gc.mouse_button("right", True)
            self.ads_down = True
        elif (not want or not can) and self.ads_down:
            self.gc.mouse_button("right", False)
            self.ads_down = False

    def ads_ready(self, v: View) -> bool:
        w = v.weapon
        if not self.use_ads or not w or not w.get("can_ads"):
            return True
        return float(w.get("aim_percent") or 0.0) >= 0.9

    def fire(self, v: View, prof: WProf, aligned: bool, near: Optional[bool] = None) -> None:
        """Pull the trigger according to the weapon type.  Auto weapons: hold LMB while aligned (released only when no
        longer `near`, to avoid trigger churn); semi-auto: click once per ready weapon."""
        if prof.kind in ("melee", "fist"):
            if aligned:
                self.gc.click("left", ms=30, wait=False)
                self._last_fire_t = v.t
            return
        self._decision_t = v.t
        auto = prof.auto and self.fire_mode != "tap"
        ready = self.weapon_ready(v) and not self.weapon_busy(v) and self.ads_ready(v)
        if not auto and v.t - self._last_fire_t < min(0.35, 1.6 * prof.interval + 0.05):
            ready = False                     # let the model recoil rig settle before the next aimed shot
        if auto:
            want_down = (near if (self.mouse_down and near is not None) else aligned) and ready
            if want_down and not self.mouse_down:
                self.gc.mouse_button("left", True)
                self.mouse_down = True
            elif (not want_down) and self.mouse_down:
                self.gc.mouse_button("left", False)
                self.mouse_down = False
        else:
            if self.mouse_down:
                self.gc.mouse_button("left", False)
                self.mouse_down = False
            w = v.weapon or {}
            cd = float(w.get("cooldown_remaining") or 0.0)
            if aligned and ready and cd <= 0.02 and not w.get("on_cooldown", False):
                self.gc.click("left", ms=35, wait=False)
                self._last_fire_t = v.t

    def stop_fire(self) -> None:
        if self.mouse_down:
            self.gc.mouse_button("left", False)
            self.mouse_down = False


class _AimMixin:
    """AIMING: the BARREL closed loop.  Bullets leave FirePoint along FirePoint.forward (the hand-held model, which lags and kicks - up to ~25 deg off the camera ray), so every round re-solves the launch direction, turns the camera by the measured camera<->barrel offset and verifies with a fresh state before the trigger is pulled."""

    def barrel(self, v: View) -> Tuple[Vec3, Optional[Vec3]]:
        """(muzzle position, fire direction) from the mod, falling back to the camera."""
        w = v.weapon or {}
        if w.get("fire_point") and w.get("fire_forward"):
            return v3(w["fire_point"]), v3(w["fire_forward"])
        return v.cam_pos, None

    def solve(self, v: View, pos: Vec3, vel: Vec3, prof: WProf, *, radius: float = 0.5, aim_offset: Vec3 = (0, 0, 0),
              ) -> Optional[aim.AimSolution]:
        muzzle, _ = self.barrel(v)
        d = dist(muzzle, pos)
        speed = prof.speed
        t_max = min(6.0, 2.0 * d / max(speed, 1.0) + 0.4)
        tgt = aim.Target(pos=pos, vel=vel, mode="linear", radius=radius, aim_offset=aim_offset)
        sol = aim.solve_intercept(muzzle, tgt, speed, prof.gravity, latency=self.latency, t_max=t_max,
                                  owner_pos=v.cam_pos, yaw_hint=v.yaw, prefer="low", scan_step=0.004,
                                  water_y=(float(v.water_height) if v.water_height is not None else None))
        return sol

    def camera_target_for(self, v: View, sol: aim.AimSolution) -> Tuple[float, float]:
        """Camera yaw/pitch that makes the *barrel* point along sol.dir (corrects the fire_forward/camera offset)."""
        _, ff = self.barrel(v)
        if ff is None:
            return sol.yaw, sol.pitch
        fy, fp = aim.dir_to_angles(ff, v.yaw)
        dy = aim.angle_diff(v.yaw, fy)
        dp = fp - v.pitch
        return sol.yaw - dy, max(-89.5, min(89.5, sol.pitch - dp))

    def _barrel_rate(self) -> float:
        """Angular speed of the barrel (deg/s) from the last two fire_forward samples (0 if unknown)."""
        h = self._ff_hist
        if len(h) < 2:
            return 0.0
        (t1, f1), (t0, f0) = h[-1], h[-2]
        k = len(h) - 3
        while t1 - t0 < 0.006 and k >= 0:
            t0, f0 = h[k]
            k -= 1
        if t1 - t0 < 0.002:
            return 0.0
        return aim.angular_separation(f0, f1) / (t1 - t0)

    def _sure_hit(self, v: View, tgt: dict, prof: WProf, sol: aim.AimSolution, muzzle: Vec3, ff: Vec3, rad: float
                  ) -> Tuple[bool, str]:
        """All gates must pass before the trigger is pulled (docs/notes.md "barrel aim"):
        1. ADS settled (aim_percent >= 0.95), 2. the barrel (fire_point + fire_forward, advanced by the measured barrel
        angular rate x latency) passes through the target's collider box SHRUNK by 20% at the predicted impact point,
        3. the barrel is not swinging wildly (< 60 deg/s; slower motion is extrapolated), 4. nothing of the level is in the line of fire."""
        w = v.weapon or {}
        if self.use_ads and w.get("can_ads") and float(w.get("aim_percent") or 0.0) < 0.95:
            return False, "ads"
        rate = self._barrel_rate()
        if rate > 60.0:
            return False, "settle(%.0f deg/s)" % rate
        # barrel direction at the moment the bullet leaves (the model may still be drifting)
        h = self._ff_hist
        d = ff
        if len(h) >= 2 and h[-1][0] > h[-2][0]:
            (t1, f1), (t0, f0) = h[-1], h[-2]
            k = (self.latency) / max(1e-3, t1 - t0)
            d = (f1[0] + (f1[0] - f0[0]) * k, f1[1] + (f1[1] - f0[1]) * k, f1[2] + (f1[2] - f0[2]) * k)
            n = norm(d)
            d = (d[0] / n, d[1] / n, d[2] / n) if n > 1e-9 else ff
        bs = tgt.get("bounds_size")
        if bs and len(bs) == 3:
            half = tuple(max(0.06, 0.5 * abs(float(x)) * 0.8) for x in bs)
        else:
            half = (max(0.06, rad * 0.8),) * 3
        if prof.spread > 1.0:                           # pellet cone: the centre ray may miss by ~0.35 x the cone radius
            infl = 0.35 * dist(muzzle, sol.impact) * math.tan(math.radians(prof.spread))
            half = tuple(x + infl for x in half)
        if not ray_box(muzzle, d, sol.impact, half):
            return False, "box"
        if v.t - self._los_cache[0] > 0.3:
            self._los_cache = (v.t, self.los(muzzle, sol.impact, slack=0.5))
        if not self._los_cache[1]:
            return False, "los"
        return True, "ok"

    def aim_at(self, v: View, tgt: dict, prof: WProf, *, radius: Optional[float] = None, aim_offset: Vec3 = (0, 0, 0),
               tol_min: float = 0.3, tol_max: float = 8.0, verify: bool = True, wait: bool = True,
               max_iter: int = 3) -> AimResult:
        """Close the loop on the BARREL (bullets fly along held.weapon.fire_forward from fire_point, NOT along the camera
        ray; the hand-held model sways/kicks, up to ~25 deg off the camera).  Each round: solve the launch direction from
        the freshest state, turn the camera by the measured camera<->barrel offset, then re-read the state and measure the
        remaining angle between fire_forward and the re-solved direction.  `aligned` = that angle is within 0.8 x the hit
        tolerance (clipped to [tol_min, tol_max] deg); up to `max_iter` rounds.  radius=None -> collider bounds."""
        if prof.ranged and self.use_ads:
            self.ads_hold(v, True)
        if prof.ranged and self._barrel_unsettled(v):
            # reload / draw / switch (and ~0.4 s after it): the gun model swings, so fire_forward is meaningless - chasing it makes the
            # view wander for seconds (seen live).  Keep the CAMERA ray on the target instead; no shot this tick.
            pos = add(target_point(tgt), aim_offset)
            vel = self.velocity(tgt)
            pos = add(pos, tuple(c * 0.1 for c in vel))
            self.gc.look_at(target=pos, tolerance=1.0, timeout=0.3, wait=False)
            return AimResult(ok=True, dist=dist(v.cam_pos, pos), note="busy_camera_ray")
        cur, cur_t = v, tgt
        res = AimResult(ok=False, note="no_iteration")
        for it in range(max_iter if (wait and verify) else 1):
            pos = target_point(cur_t)
            rad = target_radius(cur_t, 0.5) if radius is None else radius
            sol = self.solve(cur, pos, self.velocity(cur_t), prof, radius=rad, aim_offset=aim_offset)
            d = dist(self.barrel(cur)[0], pos)
            if sol is None:                      # out of range / underwater / no intercept: just face it
                r = self.gc.look_at(target=add(pos, aim_offset), tolerance=1.0, timeout=0.3, wait=wait)
                return AimResult(ok=bool(r.get("ok")), dist=d, note="no_solution", view=(cur if it else None))
            yaw, pitch = self.camera_target_for(cur, sol)
            tol = max(tol_min, min(tol_max, 0.7 * sol.hit_tolerance_deg))
            r = self.gc.look_at(yaw=yaw, pitch=pitch, tolerance=max(0.08, min(0.5, tol * 0.4)), timeout=0.35, wait=wait)
            status = str(r.get("status", ""))
            if status.startswith("failed"):
                raise Abort("look_at failed: " + status)
            ok = bool(r.get("ok")) or status == "timeout"
            if not (wait and verify):
                ey, ep = float(r.get("err_yaw") or 0.0), float(r.get("err_pitch") or 0.0)
                err = math.hypot(ey * math.cos(math.radians(pitch)), ep)
                return AimResult(ok=ok, err_deg=err, tol_deg=tol, aligned=(wait and err <= tol),
                                 near=(wait and err <= 2.0 * tol), dist=d, t_flight=sol.t_flight, note=status)
            v2 = self.refresh(**self._opts)
            t2 = (v2.creature(tgt.get("id")) or v2.item(tgt.get("id"))) if tgt.get("id") is not None else tgt
            if t2 is None or t2.get("dead"):
                return AimResult(ok=ok, tol_deg=tol, dist=d, note="target_gone", view=v2)
            sol2 = self.solve(v2, target_point(t2), self.velocity(t2), prof, radius=rad, aim_offset=aim_offset)
            if sol2 is None:
                return AimResult(ok=ok, tol_deg=tol, dist=d, note="no_solution", view=v2)
            muzzle, ff = self.barrel(v2)
            cur_dir = ff if ff is not None else v2.fwd
            err = aim.angular_separation(cur_dir, sol2.dir)
            tol2 = max(tol_min, min(tol_max, 0.7 * sol2.hit_tolerance_deg))
            sure, why = self._sure_hit(v2, t2, prof, sol2, muzzle, cur_dir, rad)
            self._aim_ctx = dict(tid=t2.get("id"), ttype=str(t2.get("type")), dist=d, weapon=prof.name)
            res = AimResult(ok=ok, err_deg=err, tol_deg=tol2, aligned=sure, near=err <= 2.0 * tol2, dist=d,
                            t_flight=sol2.t_flight, note="%s it%d" % (status, it), view=v2, sure=sure, gates=why)
            if res.aligned:
                return res
            cur, cur_t = v2, t2
        return res

    def melee_step(self, v: View, tgt: dict, prof: WProf, *, radius: float = 0.4, aim_offset: Vec3 = (0, 0, 0),
                   approach: bool = True, sprint: bool = False, stop_dist: float = 0.0) -> dict:
        """One tick of melee: face the target, walk into reach, swing when the cast would hit.  Returns info dict."""
        pos = add(target_point(tgt), aim_offset)
        spec = aim.MELEE.get(prof.melee_spec if prof.kind == "melee" else "fist", aim.MELEE["fist"])
        res = aim.melee_check(v.cam_pos, pos, radius, spec, yaw_hint=v.yaw)
        info = {"hittable": res.hittable, "dist": res.distance, "swung": False}
        if res.hittable:
            self.pilot.stop()
            r = self.gc.look_at(target=pos, tolerance=max(0.5, res.tolerance_deg * 0.4), timeout=0.3, wait=True)
            if str(r.get("status", "")).startswith("failed"):
                raise Abort("look_at failed: " + str(r.get("status")))
            err = math.hypot(float(r.get("err_yaw") or 0), float(r.get("err_pitch") or 0))
            if err <= max(0.5, res.tolerance_deg * 0.8):
                self.fire(v, prof, True)
                info["swung"] = True
        else:
            self.gc.look_at(target=pos, tolerance=2.0, timeout=0.25, wait=False)
            if approach:
                dx, dz = hdir(v.pos, pos)
                self.pilot.go(v, dx, dz, sprint=sprint or res.distance > 8.0)
        return info


class _NavMixin:
    """MOVEMENT / NAVIGATION helpers (read-only `raycast` queries + the only teleports the rules allow).

    Scope: fights are fought with WASD (strafe / sprint / jump) only.  Teleport is a last resort when walking
    is stuck (`escape_teleport(reason="stuck")`) or the player fell into the sea (`reason="rescue"`)."""

    def escape_teleport(self, v: View, avoid: Sequence[Vec3], *, min_d: float = 0.0, max_d: float = 40.0,
                        min_move: float = 4.0, reason: str = "stuck") -> Optional[Vec3]:
        """LAST-RESORT teleport to a recorded dry waypoint (see README, scope).
        Only reason 'stuck' (>= 3 s apart) and 'rescue' (fell into the sea, >= 1 s apart) are honoured; anything else is
        refused - fights are fought with WASD.  Returns the waypoint or None (refused / none available)."""
        if reason not in ("stuck", "rescue"):
            log.warning("%s escape_teleport refused (reason=%r): fights use WASD only", self.name, reason)
            return None
        if v.t - self._last_tp_t < (3.0 if reason == "stuck" else 1.0):
            return None
        spot = self.safe.best(v.pos, avoid, min_d=min_d, max_d=max_d, min_move=min_move, anchor=self.anchor,
                              zones=self.hazards)
        if spot is None:
            return None
        self.pilot.stop()
        self._last_tp_t = v.t
        if self.walk_to(spot, swim=(reason == "rescue"), timeout=8.0):
            log.info("%s unstuck by walking to %s", self.name, tuple(round(c, 1) for c in spot))
            return spot
        self.gc.teleport((spot[0], spot[1] + 0.15, spot[2]))      # genuine stuck recovery: walking failed -> logged + counted
        self.teleports += 1
        log.warning("%s STUCK-RECOVERY TELEPORT[%s] %.1f m -> %s", self.name, reason, hdist(spot, v.pos),
                    tuple(round(c, 1) for c in spot))
        return spot

    def walk_to(self, pos: Vec3, *, swim: bool = False, tol: float = 1.5, timeout: float = 30.0) -> bool:
        """Walk (nav A* + WASD, optionally swimming) to `pos`.  Never teleports.  True on arrival."""
        try:
            r = nav.nav_go_to(self.gc, (pos[0], pos[1] + 0.5, pos[2]), tol=tol, timeout=timeout, teleport_fallback=False,
                              allow_swim=swim)
        except Exception as e:                      # noqa: BLE001 - nav failure must not kill the fight; logged
            log.warning("%s nav_go_to failed: %r", self.name, e)
            return False
        return bool(r.get("ok"))

    def keep_in_arena(self, v: View) -> bool:
        """Swimming -> 'rescue' teleport back to the last dry breadcrumb (allowed); outside the anchor disc -> WALK back.
        True if it acted (the caller skips the tactics this tick)."""
        if v.swimming and v.t - self._last_tp_t > 1.0:
            spot = self.safe.spots[-1] if self.safe.spots else None
            if spot:
                self.pilot.stop()
                self._last_tp_t = v.t
                if self.walk_to(spot, swim=True, timeout=12.0):
                    return True
                self.gc.teleport((spot[0], spot[1] + 0.15, spot[2]))      # swimming and walking failed: stuck recovery
                self.teleports += 1
                log.warning("%s STUCK-RECOVERY TELEPORT out of the water -> %s", self.name, tuple(round(c, 1) for c in spot))
                return True
        if self.anchor is None:
            return False
        c, r = self.anchor
        if hdist(v.pos, c) > r:
            dx, dz = hdir(v.pos, c)
            sx, sz = self.safe_dir(v, dx, dz)
            self.pilot.go(v, sx, sz, sprint=hdist(v.pos, c) > r * 1.3)
            return True
        return False

    def rays(self, rays: List[dict]) -> List[dict]:
        """Batch of raycasts: each {from, to|dir, max, mask}.  Returns the result list (empty on mod error)."""
        if not rays or not self._rays_ok:
            return []
        try:
            r = self.gc.call("raycast", rays=rays)
        except GameError as e:
            log.warning("raycast unavailable (%s) -> geometry queries disabled for this Ctx", e)
            self._rays_ok = False
            return []
        return r.get("results") or []

    def los(self, frm: Vec3, to: Vec3, mask: str = "level", slack: float = 0.7) -> bool:
        """True when no level geometry blocks the straight line frm -> to (projectiles collide with Level)."""
        d = dist(frm, to)
        res = self.rays([{"from": list(frm), "to": list(to), "max": d, "mask": mask}])
        if not res:
            return True               # unknown -> do not block the fight
        h = res[0]
        return not (h.get("hit") and float(h.get("dist") or 0.0) < d - slack)

    def seed_spots(self, v: View, center: Optional[Vec3] = None, radii: Sequence[float] = (6.0, 11.0, 17.0, 24.0),
                   per_ring: int = 16, max_dy: float = 3.5) -> int:
        """Pre-fill the waypoints (stuck/rescue teleports, LOS walking) with walkable ground around `center` (default: the player) using downward rays:
        upward-facing surface (normal.y >= 0.85), height within max_dy of the reference, above water, free head room."""
        c = center or v.pos
        ref_y = v.feet[1]
        rays = []
        pts = []
        for r in radii:
            for i in range(per_ring):
                a = 2 * math.pi * (i + 0.5 * (r > radii[0])) / per_ring
                x, z = c[0] + r * math.sin(a), c[2] + r * math.cos(a)
                pts.append((x, z))
                rays.append({"from": [x, ref_y + 12.0, z], "dir": [0, -1, 0], "max": 40.0, "mask": "can_jump_on"})
        res = self.rays(rays)
        if not res:
            return 0
        water = v.water_height if v.water_height is not None else -1e9
        cands = []
        for (x, z), h in zip(pts, res):
            if not h.get("hit") or h.get("is_trigger"):
                continue
            pt, nrm = h.get("point"), h.get("normal") or [0, 1, 0]
            if not pt or nrm[1] < 0.75 or abs(pt[1] - ref_y) > max_dy or pt[1] < float(water) + 0.4:
                continue
            cands.append((x, pt[1], z))
        if not cands:
            return 0
        up = self.rays([{"from": [x, y + 0.2, z], "dir": [0, 1, 0], "max": 2.6, "mask": "level"} for x, y, z in cands])
        n = 0
        for (x, y, z), h in zip(cands, up if up else [{}] * len(cands)):
            if h.get("hit") and not h.get("is_trigger"):
                continue
            self.safe.add((x, y + 0.9, z))
            n += 1
        log.info("%s seeded %d safe spots around %s", self.name, n, tuple(round(q) for q in c))
        return n

    def spot_with_los(self, v: View, target: Vec3, *, max_d: float = 35.0, min_d: float = 3.0,
                      max_range: float = 60.0) -> Optional[Vec3]:
        """Nearest breadcrumb (to walk to) from which the line to `target` is free of level geometry."""
        cands = [s for s in self.safe.spots if min_d <= hdist(s, v.pos) <= max_d and dist(s, target) <= max_range
                 and not any(hdist(s, zp) < zr + 1.0 for zp, zr in self.hazards)
                 and (self.anchor is None or hdist(s, self.anchor[0]) <= self.anchor[1])]
        if not cands:
            return None
        cands.sort(key=lambda s: hdist(s, v.pos))
        cands = cands[:24]
        res = self.rays([{"from": [s[0], s[1] + 0.5, s[2]], "to": list(target), "max": dist((s[0], s[1] + 0.5, s[2]), target),
                          "mask": "level"} for s in cands])
        for s, h in zip(cands, res):
            d = dist((s[0], s[1] + 0.5, s[2]), target)
            if not (h.get("hit") and float(h.get("dist") or 0.0) < d - 0.7):
                return s
        return None

    def safe_dir(self, v: View, dx: float, dz: float, reach: float = 3.5) -> Tuple[float, float]:
        """Pick the walkable direction closest to (dx, dz): ground ahead (upward surface, +-1.6 m of our height, above
        water, not in a forbidden box / pool) and no wall within reach.  (0, 0) = nowhere safe -> stand still.
        Uses one batched `raycast` call; falls back to the wish direction when the mod has no raycast."""
        n = math.hypot(dx, dz)
        if n < 1e-6:
            return 0.0, 0.0
        ux, uz = dx / n, dz / n
        if not self._rays_ok:
            return ux, uz
        t, wish, res_dir = self._safe_cache
        if v.t - t < 0.12 and math.hypot(wish[0] - ux, wish[1] - uz) < 0.2:
            return res_dir
        angs = (0, 30, -30, 60, -60, 90, -90, 135, -135, 180)
        dirs = []
        for a in angs:
            r = math.radians(a)
            c, s_ = math.cos(r), math.sin(r)
            dirs.append((ux * c - uz * s_, ux * s_ + uz * c))
        rays = []
        for (ex, ez) in dirs:
            rays.append({"from": [v.pos[0] + ex * reach, v.feet[1] + 2.0, v.pos[2] + ez * reach], "dir": [0, -1, 0],
                         "max": 5.0, "mask": "can_jump_on"})
            rays.append({"from": [v.pos[0], v.feet[1] + 0.7, v.pos[2]], "dir": [ex, 0, ez], "max": reach * 0.7, "mask": "level"})
        res = self.rays(rays)
        if len(res) != len(rays):
            return ux, uz
        water = float(v.water_height) if v.water_height is not None else -1e9
        choice = (0.0, 0.0)
        for i, (ex, ez) in enumerate(dirs):
            g, w = res[2 * i], res[2 * i + 1]
            if not g.get("hit") or g.get("is_trigger"):
                continue
            pt, nrm = g.get("point"), g.get("normal") or [0, 1, 0]
            if not pt or nrm[1] < 0.6 or abs(pt[1] - v.feet[1]) > 1.6 or pt[1] < water + 0.2:
                continue
            if w.get("hit") and not w.get("is_trigger"):
                continue
            spot = (v.pos[0] + ex * reach, pt[1], v.pos[2] + ez * reach)
            if any(hdist(spot, zp) < zr + 0.8 for zp, zr in self.hazards):
                continue
            if any(_in_box(spot, c, sz, 3.0) for c, sz in self.forbidden):
                continue
            choice = (ex, ez)
            break
        self._safe_cache = (v.t, (ux, uz), choice)
        return choice


class Ctx(_WeaponMixin, _AimMixin, _NavMixin):
    """Stateful combat helper bound to one GameClient (not thread safe): state refresh + tracking live here; weapons, aiming and
    navigation are the mixins above."""

    def __init__(self, gc: GameClient, *, latency: float = 0.05, name: str = "combat", fire_mode: str = "auto"):
        self.gc = gc
        self.name = name
        self.latency = latency
        self.fire_mode = fire_mode           # 'auto' (follow weapon), 'tap' (force single shots)
        self.tracks = Tracks()
        self.safe = SafeSpots()
        self.pilot = Pilot(gc)
        self.v: Optional[View] = None
        self.prof: Optional[WProf] = None
        self.mouse_down = False
        self.shots = 0
        self.teleports = 0                     # escape teleports used (stuck / rescue only)
        self.anchor: Optional[Tuple[Vec3, float]] = None   # (center, radius): stay inside this disc (walk back)
        self._last_ammo: Optional[int] = None
        self._probed: List[WProf] = []
        self._rays_ok = True
        self._track_ok = True
        self._busy_until = 0.0                    # weapon animation window (reload tap / re-draw / weapon switch): no aim input
        self._track_key = None
        self._track_t = -99.0
        self._ff_hist: List[Tuple[float, Vec3]] = []
        self._hp_hist: Dict[int, List[Tuple[float, float]]] = {}
        self._pending: List[dict] = []
        self._last_shot_seen: Optional[float] = None
        self._decision_t: Optional[float] = None
        self._aim_ctx: Optional[dict] = None
        self._los_cache: Tuple[float, bool] = (-99.0, True)
        self.use_ads = True
        self.ads_down = False
        self._opts: dict = {}
        self._last_tp_t = -99.0
        self._dry_since: Optional[float] = None
        self._reload_stage = 0
        self.forbidden: List[Tuple[Vec3, Vec3]] = []     # (center, size) boxes never to walk into (lava crater)
        self._safe_cache: Tuple[float, Tuple[float, float], Tuple[float, float]] = (-99.0, (0.0, 0.0), (0.0, 0.0))
        self.hazards: List[Tuple[Vec3, float]] = []
        self._last_fire_t = 0.0
        self._t_start = time.time()

    def refresh(self, radius: float = 80.0, max_creatures: int = 24, items: bool = False, npcs: bool = False,
                projectiles: bool = False, **extra) -> View:
        opts = dict(radius=radius, max_creatures=max_creatures, npcs=npcs, items=items)
        if projectiles:
            opts["projectiles"] = True
        opts.update(extra)
        self._opts = dict(opts)
        s = self.gc.state(**opts)
        v = View(s)
        if v.others:
            self.release()
            raise Abort("other players present")
        if not v.ok:
            raise Abort("no local player in state")
        if v.dead:
            self.release()
            raise Abort("player dead")
        self.tracks.update(v)
        self.safe.update(v)
        self.hazards = v.hazards
        self.v = v
        self._observe(v)
        w = v.weapon
        if w is not None and w.get("ammo") is not None:
            a = int(w["ammo"])
            if self._last_ammo is not None and a < self._last_ammo:
                self.shots += self._last_ammo - a
            self._last_ammo = a
        else:
            self._last_ammo = None
        return v

    def velocity(self, c: dict) -> Vec3:
        return self.tracks.velocity(c)

    # ---- observation: barrel motion, hp history, shot detection (latency calibration + hit accounting) -------------
    def _observe(self, v: View) -> None:
        w = v.weapon or {}
        if w.get("fire_forward"):
            self._ff_hist.append((v.t, v3(w["fire_forward"])))
            if len(self._ff_hist) > 6:
                self._ff_hist.pop(0)
        for c in v.creatures:
            if c.get("id") is None or c.get("hp") is None:
                continue
            h = self._hp_hist.setdefault(c["id"], [])
            if not h or v.t > h[-1][0]:
                h.append((v.t, float(c["hp"])))
                if len(h) > 80:
                    h.pop(0)
        lst = w.get("last_shot_time")
        if lst is not None and (self._last_shot_seen is None or lst > self._last_shot_seen + 1e-4):
            first = self._last_shot_seen is None
            self._last_shot_seen = float(lst)
            if not first:
                if self._decision_t is not None and lst >= self._decision_t - 0.002 and lst - self._decision_t < 0.5:
                    meas = lst - self._decision_t            # decision (state time) -> bullet leaves the barrel
                    self.latency = min(0.15, max(0.015, 0.7 * self.latency + 0.3 * meas))
                ctxd = self._aim_ctx or {}
                self._pending.append(dict(t=float(lst), tid=ctxd.get("tid"), ttype=ctxd.get("ttype", "?"),
                                          dist=ctxd.get("dist", 0.0), weapon=ctxd.get("weapon", "?"),
                                          dmg=float(w.get("damage") or 0.0)))
        self._resolve_shots(v)

    def _hp_at(self, tid: int, t: float, after: bool = False) -> Optional[float]:
        h = self._hp_hist.get(tid) or []
        best = None
        for ts, hp in h:
            if ts <= t:
                best = hp
        if best is None and h:
            best = h[0][1]
        return best

    def _resolve_shots(self, v: View) -> None:
        """Group shots (gap < 0.3 s = one burst) and score a burst once 0.5 s have passed since its last shot."""
        if not self._pending:
            return
        groups: List[List[dict]] = []
        for sh in self._pending:
            if groups and sh["t"] - groups[-1][-1]["t"] < 0.3 and sh["tid"] == groups[-1][-1]["tid"]:
                groups[-1].append(sh)
            else:
                groups.append([sh])
        keep: List[dict] = []
        for g_ in groups:
            last = g_[-1]["t"]
            if v.t < last + 0.5:
                keep.extend(g_)
                continue
            tid = g_[0]["tid"]
            hp0 = self._hp_at(tid, g_[0]["t"]) if tid is not None else None
            h = self._hp_hist.get(tid) or []
            hp1 = min([hp for ts, hp in h if g_[0]["t"] <= ts <= last + 0.5] or [hp0 if hp0 is not None else 0.0])
            if hp0 is None:
                continue
            drop = max(0.0, hp0 - hp1)
            dmg = g_[0]["dmg"] or 1.0
            n = len(g_)
            hits = min(n, max(1 if drop >= 1 else 0, int(round(drop / dmg)))) if drop >= 1 else 0
            STATS.add(g_[0]["weapon"], g_[0]["ttype"], n, hits, g_[0]["dist"], drop=round(drop, 1))
        self._pending = keep


    def release(self) -> None:
        """Release every input we may hold (safe to call repeatedly)."""
        try:
            self.gc.release_all()
        except (GameError, ConnectionError) as e:   # logged, not swallowed silently
            log.warning("release_all failed: %s", e)
        self.pilot.down = set()
        self.mouse_down = False
        self.ads_down = False
        self._track_key = None

    def top_up_vitals(self, *, min_fullness: float = 70, min_health_pct: float = 0.9, target_fullness: float = 95,
                      max_worth: float = 150) -> dict:
        """Eat cheap dead creatures until fullness/health are comfortable (pre-fight, no enemies around).
        Restores the previously held item afterwards."""
        self.release()
        r = economy.ensure_vitals(self.gc, min_fullness=min_fullness, min_health_pct=min_health_pct,
                                  target_fullness=target_fullness, max_worth=max_worth)
        if not r.get("ok"):
            log.info("%s top_up_vitals: %s", self.name, r.get("reason"))
        return r

    def food_slots(self, v: View) -> List[int]:
        """Inventory slots holding something edible (dead creature)."""
        return [slot for slot, it in v.inventory_slots() if it.get("is_creature") and it.get("dead") is not False]

    def eat_from_inventory(self, v: View) -> bool:
        """Select a food slot, eat (hold LMB ~1 s), re-equip the weapon.  Blocks ~2 s: call it only when nothing is close."""
        foods = self.food_slots(v)
        if not foods:
            return False
        weapon_slot = (v.inv or {}).get("cur_slot")
        self.stop_fire()
        self.ads_hold(v, False)
        self.pilot.stop()
        r = economy.select_slot(self.gc, foods[0])
        ok = False
        if r.get("ok"):
            ok = bool(economy.eat_held(self.gc, timeout=3.0).get("ok"))
        if isinstance(weapon_slot, int) and weapon_slot >= 0:
            economy.select_slot(self.gc, weapon_slot)
        return ok

    def eat_held(self, timeout: float = 4.0) -> bool:
        r = economy.eat_held(self.gc, timeout=timeout)
        return bool(r.get("ok"))



# ------------------------------------------------------------------------------------------------ simple target picking
def pick_target(v: View, *, prefer_boss: bool = True, max_dist: float = 60.0, ids: Optional[Iterable[int]] = None
                ) -> Optional[dict]:
    cs = v.alive_hostiles(max_dist)
    if ids is not None:
        idset = set(ids)
        cs = [c for c in cs if c.get("id") in idset]
    if not cs:
        return None
    if prefer_boss:
        bosses = [c for c in cs if str(c.get("boss_type")) in ("Boss", "Mini")]
        if bosses:
            return min(bosses, key=lambda c: c.get("dist") or 0)
    return min(cs, key=lambda c: c.get("dist") or 0)


# ------------------------------------------------------------------------------------------------ kill_creature (stable API)
def kill_creature(gc: GameClient, creature_id: int, *, timeout: float = 15.0, weapon: str = "auto",
                  approach: bool = True, max_range: float = 70.0, radius: float = 0.35, ctx: Optional[Ctx] = None,
                  probe: bool = False, hp_stall_shots: int = 14) -> dict:
    """Kill one creature (ordinary fish/crab/launched fish).  weapon: 'auto' (best equipped/available), 'ranged',
    'melee', 'held' (use whatever is in hand, no switching), 'fist'.

    Returns {ok, killed, reason, shots, elapsed, hp_start, hp_end, weapon}.  ok == the routine ran without
    error (killed False with reason 'timeout'/'lost' is still ok=True).  Never leaves inputs held."""
    c = ctx or Ctx(gc, name="kill")
    t0 = time.time()
    res = {"ok": False, "killed": False, "reason": "", "shots": 0, "elapsed": 0.0, "hp_start": None, "hp_end": None,
           "weapon": None}
    shots0 = c.shots
    last_hp = None
    stall_ref = (None, c.shots)
    try:
        v = c.refresh(radius=max_range + 10, max_creatures=32)
        tgt = v.creature(creature_id)
        if tgt is None:
            res.update(ok=True, reason="not_found")
            return res
        res["hp_start"] = last_hp = tgt.get("hp")
        if tgt.get("dead"):
            res.update(ok=True, killed=True, reason="already_dead", hp_end=tgt.get("hp"))
            return res
        # --- weapon
        prof: Optional[WProf]
        if weapon == "held":
            prof = profile_held(v)
        elif weapon == "fist":
            if v.held:
                c.unequip()
                time.sleep(0.15)
            prof = profile_held(c.refresh())
        else:
            d0 = dist(v.cam_pos, v3(tgt["pos"]))
            prefer = {"auto": "best", "ranged": "ranged", "melee": "melee"}.get(weapon, "best")
            prof = c.ensure_weapon(v, prefer=prefer, distance=d0, reprobe=probe, fast=not probe)
        if prof is None:
            res.update(ok=False, reason="no_weapon_profile")
            return res
        c.prof = prof
        res["weapon"] = prof.name
        # holding a dead creature would make LMB eat it
        v = c.refresh()
        if v.held and v.held.get("is_creature") and prof.kind in ("fist",):
            c.unequip()
        while True:
            now = time.time()
            if now - t0 > timeout:
                res.update(ok=True, reason="timeout")
                break
            v = c.refresh(radius=max_range + 10, max_creatures=32)
            tgt = v.creature(creature_id)
            if tgt is None:
                if last_hp is not None and last_hp <= 1:
                    economy.mark_own(creature_id)
                res.update(ok=True, reason="killed_gone" if (last_hp is not None and last_hp <= 1) else "lost")
                res["killed"] = res["reason"] == "killed_gone"
                break
            last_hp = tgt.get("hp")
            if tgt.get("dead") or (last_hp is not None and last_hp <= 0 and (tgt.get("max_hp") or 0) > 0):
                economy.mark_own(creature_id)                  # our kill: allowed to fetch it from the sea
                res.update(ok=True, killed=True, reason="dead")
                break
            if tgt.get("held_by_local"):
                res.update(ok=True, reason="held_by_us")
                break
            tpos = v3(tgt["pos"])
            d = dist(v.cam_pos, tpos)
            if d > max_range:
                res.update(ok=True, reason="out_of_range")
                break
            if prof.ranged:
                if c.service_weapon(v):                    # empty / reload stuck: never click, let it reload
                    time.sleep(0.05)
                    continue
                ar = c.aim_at(v, tgt, prof)
                c.fire(ar.view or v, prof, ar.aligned, ar.near)
                # stall detector: many shots without hp change -> blocked line of sight; walk to a spot with a clear line
                if stall_ref[0] is None or last_hp != stall_ref[0]:
                    stall_ref = (last_hp, c.shots)
                elif c.shots - stall_ref[1] >= hp_stall_shots:
                    log.warning("kill_creature: %d shots without damage, repositioning", hp_stall_shots)
                    c.stop_fire()
                    spot = None if c.los(c.barrel(v)[0], tpos) else c.spot_with_los(v, tpos)
                    gx, gz = hdir(v.pos, spot if spot is not None else tpos)
                    c.pilot.go(v, gx, gz)
                    time.sleep(0.5)
                    c.pilot.stop()
                    stall_ref = (last_hp, c.shots)
                if approach and d > min(prof.effective_range, 45.0):
                    dx, dz = hdir(v.pos, tpos)
                    c.pilot.go(v, dx, dz, sprint=d > 60)
                else:
                    c.pilot.stop()
                if not ar.aligned:
                    c.reload_if_idle(ar.view or v)
            else:
                wh = v.water_height
                if wh is not None and tpos[1] < float(wh) - 0.1 and d > 3.0 and not v.swimming:
                    res.update(ok=True, reason="unreachable_in_water")
                    break
                c.melee_step(v, tgt, prof, radius=radius, approach=approach)
    except Abort as e:
        res.update(ok=False, reason="abort: %s" % e)
    except GameError as e:
        res.update(ok=False, reason="game_error: %s" % e)
    finally:
        c.stop_fire()
        c.pilot.stop()
        c.release()
        res["shots"] = c.shots - shots0
        res["elapsed"] = time.time() - t0
        res["hp_end"] = last_hp
    return res
