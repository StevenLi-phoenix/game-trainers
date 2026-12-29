"""bosses.py -- one fight routine per boss, built on the shared core in bot/combat.py.

    fight_spider_crab(gc, **kw)              Island 1, 562 HP (Easy), 180 s   -> Spidercrab Shell
    fight_giant_piranha(gc, **kw)            Island 2, 1875 HP, 300 s          -> GiantPiranhaSkeleton
    fight_pufferfish(gc, **kw)               Island 3, 13500 HP, 300 s         -> Pufferfish Fin
    fight_albatross(gc, place_tuna=True)     Island 4, 5850 HP, 300 s          -> Albatross Head (places the dead Tuna first)
    fight_bowhead_whale(gc, **kw)            Island 5 mini boss, 15000 HP, 180 s (corpse = final-boss key)
    trigger_and_fight_mutated_whale(gc)      Island 5 final boss, 28500 HP, 300 s (carries the dead whale into the lava)
    fight_mini_boss(gc, tokens)              generic mini boss (Tuna, Blue Shark, Goblin Shark, ...)

All of them return a result dict: {boss, won, reason, time, hp_start, hp_max, hp_history[[t, hp]...], damage_taken,
min_health, died, teleports, shots, weapon, trophy, ...}.  The caller must hold the game lock ('bosses').
Mechanics used (all from the decompiled code, see docs/notes.md sec 5, docs/notes.md sec 6):
  * every boss targets the nearest/random alive player and trades damage by body contact (piranha/pufferfish/whale), arm
    snaps (crab), dives + poop (albatross), landing explosions / lava balls (mutated whale);
  * bosses are immortal during their phase-2 animations -> we stop shooting then (and shoot minions instead);
  * the first damage releases a hooked boss from the line;
  * movement is WASD only (strafe/sprint/jump); teleport only when stuck/swimming (see README, scope).
"""
from __future__ import annotations

import json
import logging
import math
import os
import random
import time
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from bot import economy, nav, paths, travel
from bot.client import GameClient, GameError
from bot.combat import Abort, Ctx, View, _norm_name, target_point, target_radius, v3
from bot.vec import add, dist, hdir, hdist, sub

log = logging.getLogger(__name__)
STOP_FILE = paths.control("stop_run.txt")      # same file as progression.STOP_FILE: checked every fight tick
Vec3 = Tuple[float, float, float]

ALBATROSS_ZONE = {"center": (-818.15, 1.4, -608.1), "size": (11.3, 4.0, 9.5)}      # AlbatrossSpawner box (state_map.md)
LAVA_BOX = {"pos": (-1514.2, 36.6, 288.8), "yaw": 332.0, "local_center": (-2.0, -8.7, 1.0), "size": (20.5, 21.9, 19.0)}
MUTATED_SPAWN = (-1514.2, 21.6, 288.8)
GRAVITY = 9.81


# ------------------------------------------------------------------------------------------------ geometry helpers
def closest_approach(me: Vec3, pos: Vec3, vel: Vec3, *, horizon: float = 0.8, step: float = 0.04,
                     gravity: float = 0.0) -> Tuple[float, float]:
    """(min 3-D distance to `me`, time of it) of a point moving ballistically over `horizon` seconds."""
    best_d, best_t = 1e9, 0.0
    n = int(horizon / step) + 1
    for i in range(n + 1):
        t = i * step
        p = (pos[0] + vel[0] * t, pos[1] + vel[1] * t - 0.5 * gravity * t * t, pos[2] + vel[2] * t)
        d = dist(p, me)
        if d < best_d:
            best_d, best_t = d, t
    return best_d, best_t


def rot_y(vec: Vec3, yaw_deg: float) -> Vec3:
    """Rotate a local vector by a Unity yaw (about +Y, left-handed: yaw 90 maps +Z to +X)."""
    a = math.radians(yaw_deg)
    c, s = math.cos(a), math.sin(a)
    return (vec[0] * c + vec[2] * s, vec[1], -vec[0] * s + vec[2] * c)


def point_in_box(p: Vec3, center: Vec3, size: Vec3, yaw: float = 0.0, margin: float = 0.0) -> bool:
    d = sub(p, center)
    loc = rot_y(d, -yaw)
    return (abs(loc[0]) <= size[0] / 2 + margin and abs(loc[1]) <= size[1] / 2 + margin
            and abs(loc[2]) <= size[2] / 2 + margin)


@dataclass
class Threat:
    pos: Vec3
    vel: Vec3
    r: float = 1.0                  # contact radius
    ballistic: bool = True
    kind: str = "body"


class Extras:
    """Rate-limited `inspect` of the boss class (private fields: CurState, _isStunned, _isFlying, _inSecondPhase...)."""

    def __init__(self, gc: GameClient, type_name: Optional[str], ttl: float = 0.12):
        self.gc, self.type_name, self.ttl = gc, type_name, ttl
        self.t = 0.0
        self.d: dict = {}
        self.boss_id: Optional[int] = None
        self.errors = 0

    def feed(self, boss: Optional[dict]) -> None:
        """Use the `extra{}` block that newer mods put into state.boss (no inspect round trip needed)."""
        if boss and isinstance(boss.get("extra"), dict) and boss["extra"]:
            self.d = boss["extra"]
            self.t = time.time()
            self.have_state_extra = True

    have_state_extra = False

    def get(self) -> dict:
        if self.have_state_extra:
            return self.d
        if not self.type_name or self.errors > 5:
            return {}
        now = time.time()
        if now - self.t < self.ttl:
            return self.d
        self.t = now
        try:
            r = self.gc.inspect(self.type_name, max=6)
        except GameError as e:
            self.errors += 1
            log.warning("inspect %s failed: %s", self.type_name, e)
            return self.d
        insts = r.get("instances") or []
        pick = None
        for i in insts:
            if self.boss_id is None or i.get("__id") == self.boss_id:
                pick = i
                break
        self.d = pick or (insts[0] if insts else {})
        return self.d

    @staticmethod
    def field(d: dict, *names: str, default=None):
        """Case-insensitive 'contains' lookup (handles '<CurState>k__BackingField')."""
        for want in names:
            w = want.lower()
            for k, val in d.items():
                if w in k.lower():
                    return val
        return default


def respawn_player(gc: GameClient, timeout: float = 20.0) -> dict:
    """After dying: the boss despawns when all players are dead; then hold LMB 1 s ("give up") to respawn at the
    island spawn (inventory stays on the corpse -> the caller must recover it).  Returns {ok, reason}."""
    end = time.time() + timeout
    while time.time() < end:
        s = gc.state(creatures=False, npcs=False, items=False)
        p = s.get("player") or {}
        if not p.get("dead"):
            return {"ok": True, "reason": "alive"}
        if s.get("boss") is None:
            gc.mouse_button("left", True)
            time.sleep(1.3)
            gc.mouse_button("left", False)
            time.sleep(1.0)
        else:
            time.sleep(0.5)
    return {"ok": False, "reason": "still dead"}


def grab_item(ctx: Ctx, thing: dict, *, settle: float = 0.5) -> dict:
    """Pick `thing` (state dict with id/pos) up and end up HOLDING it.  Uses economy.pick_up (teleport next to the item +
    interact); items floating in the sea are refused there, so for those: SWIM out next to the item (nav allow_swim,
    reach is ignored by `interact`), pick it up and swim back to the nearest dry waypoint with it in the hands (a logged,
    counted teleport only if swimming/walking fails).
    Trophies/meat float (Item buoyancy 3, they never sink), so this stays possible until the item is eaten/delivered."""
    gc = ctx.gc
    # 1. reach exception (see README, scope): `interact` picks an item up from where we stand (28 m verified with the Tuna).  Only for things that
    #    are not in the sea or are OUR drop / kill (economy.mark_own) - no walking, no swimming, no teleport.
    try:
        s0 = gc.state(creatures=False, npcs=False, items=False)
        if not economy.sea_forbidden(s0, thing):
            gc.interact(thing["id"], kind="item")
            end = time.time() + 1.2
            while time.time() < end:
                time.sleep(0.15)
                held = ctx.refresh(radius=30, max_creatures=5).held
                if held and held.get("id") == thing["id"]:
                    return {"ok": True, "reason": "ok", "item": held, "source": "interact"}
            log.info("grab_item: remote interact did not give the item (%s) -> walking", thing.get("name"))
    except GameError as e:
        log.info("grab_item: remote interact failed (%s) -> walking", e)
    r = economy.pick_up(gc, thing)
    if r.get("ok"):
        return r
    v = ctx.refresh(radius=120, max_creatures=10)
    wy = float(v.water_height) if v.water_height is not None else -1.0
    reason = str(r.get("reason", "")).lower()
    floating = bool(thing.get("pos")) and float(thing["pos"][1]) <= wy + 0.8           # floats at the surface: swim out, do not walk
    if not ("water" in reason or ("reach" in reason and floating)):
        return r
    p = v3(thing["pos"])
    dry = [s for s in ctx.safe.spots if not any(hdist(s, zp) < zr + 1.0 for zp, zr in ctx.hazards)]
    home = min(dry, key=lambda s: hdist(s, p)) if dry else v.pos
    dx, dz = hdir(p, home)
    near = (p[0] + dx * 1.2, wy + 0.3, p[2] + dz * 1.2)
    # swim out to the item (nav allow_swim); only if that fails is this a stuck situation -> logged teleport
    if not ctx.walk_to(near, swim=True, tol=1.8, timeout=45.0):
        gc.teleport((near[0], wy + 0.8, near[2]))
        ctx.teleports += 1
        log.warning("grab_item: STUCK-RECOVERY TELEPORT next to a floating %s", thing.get("name"))
    time.sleep(settle)
    try:
        gc.interact(thing["id"], kind="item")
    except GameError as e:
        ctx.walk_to(home, swim=True, timeout=45.0)
        return {"ok": False, "reason": "swim pickup: interact failed: %s" % e}
    got = None
    end = time.time() + 2.5
    while time.time() < end:
        time.sleep(0.15)
        s = ctx.refresh(radius=30, max_creatures=5)
        if s.held and s.held.get("id") == thing["id"]:
            got = s.held
            break
    if not ctx.walk_to(home, swim=True, tol=1.8, timeout=45.0):
        gc.teleport((home[0], home[1] + 0.15, home[2]))
        ctx.teleports += 1
        log.warning("grab_item: STUCK-RECOVERY TELEPORT back to the shore")
    time.sleep(0.4)
    if got is None:
        return {"ok": False, "reason": "swim pickup: item not in hands"}
    s = ctx.refresh(radius=30, max_creatures=5)
    still = bool(s.held and s.held.get("id") == thing["id"])
    return {"ok": still, "reason": "ok" if still else "swim pickup: dropped on the way back", "item": s.held, "source": "swim"}


# ------------------------------------------------------------------------------------------------ base class
class BossFight:
    key = "boss"
    label = "Boss"
    tokens: Tuple[str, ...] = ()            # normalized substrings of creature `type`
    limit_s = 300.0
    aim_radius = 1.0
    aim_offset: Vec3 = (0.0, 0.0, 0.0)
    prefer = "ranged"
    allow_melee = True
    trophy_tokens: Tuple[str, ...] = ()
    band: Tuple[float, float] = (6.0, 25.0)  # preferred horizontal distance to the boss
    evade_horizon = 0.5          # seconds ahead a threat must be predicted to touch us
    evade_margin = 1.0           # extra metres on top of the threat radius
    strafe = True                # strafe-while-shooting: keeps the aim stable and the target (us) moving
    eat_below = 50.0             # eat pocket food below this hp ...
    eat_min_dist = 7.0           # ... while the boss is at least this far away
    use_track = True              # let the mod's aim_track (PD on the barrel ray + auto fire) aim and shoot
    aim_point = "head"            # headshot = x1.5 damage (Creature.LocalHit) and score bonuses
    shots_aimed = 0
    aligned_ticks = 0
    cone_range = 9.0                  # pellet weapons (spread > 1 deg) only fire at targets closer than this (m)
    eat_ground = False                # when hurt with no pocket food: pick a dead own kill / dropped Leech up in reach and eat it
    ground_meals = 0
    arena_cap = 12.0                  # find_arena usable radius cap / minimum clearance (m)
    arena_min = 6.0
    arena_search = 25.0               # find_arena max distance from where we stand when the fight starts
    arena_go = False                  # walk to the arena centre before the fight proper (flying bosses do not need our spot)
    use_kite = False                  # movement by nav.kite_step / nav.dodge_line on the island's nav grid (falls back to steer())
    kite_range: Tuple[float, float] = (3.5, 7.0)
    dodge_hops = False                # side-step telegraphed lunges (boss launches at 9+ m/s straight at us) with nav.dodge_line
    dodge_speed = 9.0                 # ... a lunge = horizontal boss speed above this, heading at us
    kite_wade_cost = 0.8              # kite_step score cost of a wading cell (shallow water: slow)
    kite_allow_leap = True            # kite_step may sprint-jump over hazards
    kite_lookahead = 0.0              # kite_step lookahead (s): roll each heading out this long vs a homing threat (dead-end pockets)
    chase_speed = 0.0                 # ... the threat's assumed homing speed during the rollout (max with its current speed)
    strafe_flip = True                # kite_step: reverse the circle-strafe every 1.2-2.5 s (False: one orbit direction, flipped only when stuck)
    vel_cap_frac = 0.0                # > 0: kite_step's predicted boss displacement is capped to this fraction of the distance
    grid = None
    arena: Optional[dict] = None
    dodges = 0
    hazard_escapes = 0                # ticks spent stepping out of a poison / lava / fire hazard
    use_projectiles = False
    use_items = False                 # also fetch loose items each tick (dynamite mines)
    extras_type: Optional[str] = None
    win_hp_frac = 0.04

    def __init__(self, gc: GameClient, *, ctx: Optional[Ctx] = None, timeout: Optional[float] = None,
                 wait_spawn: float = 12.0, pickup_trophy: bool = True, anchor_radius: float = 30.0,
                 top_up: bool = True, eat_meat: bool = True, respawn: bool = False, latency: float = 0.08,
                 seed: int = 0):
        self.rng = random.Random(seed)            # deterministic strafing (tests / reproducible fights)
        self.gc = gc
        self.ctx = ctx or Ctx(gc, name=self.key, latency=latency)
        self.timeout = timeout if timeout is not None else self.limit_s + 20.0
        self.wait_spawn = wait_spawn
        self.pickup_trophy_flag = pickup_trophy
        self.anchor_radius = anchor_radius
        self.top_up = top_up
        self.eat_meat = eat_meat
        self.respawn_flag = respawn
        self.extras = Extras(gc, self.extras_type)
        self.boss_id: Optional[int] = None
        self.max_hp = 0
        self.last_hp: Optional[int] = None
        self.last_boss: Optional[dict] = None
        self.t0_game = 0.0
        self.hist: List[List[float]] = []
        self.damage_taken = 0.0
        self.min_health = 100.0
        self._prev_health: Optional[float] = None
        self.last_damage_t = -99.0
        self._last_log = 0.0
        self._strafe_sign = 1
        self._strafe_until = 0.0
        self._stuck_ref: Tuple[float, Vec3] = (0.0, (0.0, 0.0, 0.0))
        self.notes: List[str] = []
        self.aim_reasons: Dict[str, int] = {}          # aim_track last_reason histogram (what the shot rate is spent on)
        self.dmg_src: Dict[str, float] = {}           # damage taken by source (nearest hostile within 3.5 m when hp dropped)
        self._last_dodge = -99.0
        self._kite_stuck: List[float] = []
        self.shots0 = 0
        self.died = False
        self.reason = ""
        self.trace: List[list] = []                  # 0.25 s samples when HTF_BOSS_TRACE_DIR is set (analysis only)
        self.ledger_done: set = set()                # shot recorder seqs already counted (state.shots[], plugin 1.6.0)
        self.ledger: Dict[str, float] = {"shots": 0, "hits": 0, "headshots": 0, "near_shots": 0, "near_hits": 0}
        self.ledger_outcomes: Dict[str, int] = {}
        self.ledger_sample: Optional[dict] = None
        self._trace_next = 0.0

    # ---- boss lookup ----------------------------------------------------------------------------------------------
    def matches(self, c: Optional[dict]) -> bool:
        if not c:
            return False
        if str(c.get("boss_type")) not in ("Boss", "Mini"):
            return False
        if not self.tokens:
            return True
        n = _norm_name(c.get("type"))
        return any(t in n for t in self.tokens)

    def find_boss(self, v: View) -> Optional[dict]:
        if self.boss_id is not None:
            c = v.creature(self.boss_id)
            if c is not None:
                return c if not c.get("dead") else None
        b = v.boss
        if b and self.matches(b):
            return b
        for c in v.creatures:
            if self.matches(c) and not c.get("dead"):
                return c
        return None

    # ---- setup ---------------------------------------------------------------------------------------------------
    weapon_distance: Optional[float] = None      # typical engagement distance used to rank weapons (None: band + 5 m)

    def prepare_weapons(self, v: View) -> None:
        ctx = self.ctx
        if ctx.prof is not None and ctx.prof.ranged and v.held and _norm_name(v.held_name) == _norm_name(ctx.prof.name):
            return                                    # already armed and measured (e.g. fight_albatross armed before placing the Tuna)
        d0 = self.weapon_distance if self.weapon_distance is not None else max(15.0, self.band[0] + 5.0)
        prof = ctx.ensure_weapon(v, prefer=self.prefer, distance=d0, allow_melee=self.allow_melee, reprobe=True)
        if prof is None:
            raise Abort("no weapon profile")
        log.info("%s weapon: %s kind=%s dps~%.0f", self.key, prof.name, prof.kind, prof.dps)

    def wait_for_boss(self) -> Optional[View]:
        ctx = self.ctx
        end = time.time() + self.wait_spawn
        prepared = False
        while True:
            v = ctx.refresh(radius=120, max_creatures=40, projectiles=self.use_projectiles)
            if self.find_boss(v) is not None:
                if not prepared:
                    self.prepare_weapons(v)
                    prepared = True
                    v = ctx.refresh(radius=120, max_creatures=40, projectiles=self.use_projectiles)
                return v
            if not prepared:
                self.prepare_weapons(v)
                prepared = True
            if time.time() > end:
                return None
            time.sleep(0.25)

    def start(self, v: View, boss: dict) -> None:
        ctx = self.ctx
        self.boss_id = boss.get("id")
        economy.mark_own(self.boss_id)                       # the boss corpse / drops are ours (swim pickup allowed)
        self.extras.boss_id = self.boss_id
        self.max_hp = int((v.boss or boss).get("boss_max_hp") or boss.get("max_hp") or boss.get("hp") or 1)
        self.t0_game = v.t
        self.shots0 = ctx.shots
        ctx.anchor = (v.pos, self.anchor_radius)
        try:
            ctx.seed_spots(v)
        except GameError as e:
            log.warning("seed_spots failed: %s", e)
        if self.use_kite:
            self.setup_kite(v)
        log.info("%s start: boss %s hp %s/%s dist %.1f", self.key, boss.get("type"), boss.get("hp"), self.max_hp,
                 dist(v.pos, v3(boss["pos"])))

    def track_tolerance(self, prof, tgt: dict, d_cam: float, point: str) -> float:
        """Barrel error (deg) auto_fire may fire at: the angle the target's collider subtends at this distance (0.7 x its radius, so
        a centre hit is certain), never below the weapon's floor (cone weapons 3.5, full auto 1, pistol 0.5) and never above 15 deg.
        A 'head' point on a big body keeps half of it (the head is a fraction of the body).  Recomputed on every call: a Pufferfish
        orbiting at 3 m subtends ~25 deg while a 0.3 m summon at 8 m subtends ~2."""
        rad = target_radius(tgt, self.aim_radius)
        dyn = math.degrees(math.atan(0.7 * rad / max(d_cam, 0.5)))
        if point == "head":
            dyn *= 0.5
        floor = 3.5 if prof.spread > 1.0 else (1.0 if prof.auto else 0.5)
        return min(15.0, max(floor, dyn))

    def track_max_err(self, prof) -> float:
        """Barrel error (deg) tolerated by auto_fire: a pellet cone tolerates more."""
        return 3.5 if prof.spread > 1.0 else 0.4         # measured: 1.2 deg left 95 % of the ticks 'not_settled' (a 6 deg cone covers a 2 m fish)

    def result_extra(self) -> dict:
        return {"dmg_src": {k: round(x) for k, x in self.dmg_src.items()}, "aim_reasons": self.aim_reasons, "dodges": self.dodges,
                "hazard_escapes": self.hazard_escapes, "ledger": self.ledger_result()}

    def refresh_extra(self) -> dict:
        return {"items": True, "item_radius": 45} if self.use_items else {}

    # ---- main loop -----------------------------------------------------------------------------------------------
    def run(self) -> dict:
        ctx = self.ctx
        wall0 = time.time()
        res = {"boss": self.key, "won": False, "reason": "", "time": 0.0}
        try:
            v = ctx.refresh(radius=120, max_creatures=40)
            if self.top_up and self.find_boss(v) is None:
                ctx.top_up_vitals()
            v = self.wait_for_boss()
            if v is None:
                self.reason = "no_boss"
                return self.finish(res, wall0, None)
            boss = self.find_boss(v)
            self.start(v, boss)
            while True:
                if time.time() - wall0 > self.timeout:
                    self.reason = "timeout"
                    break
                if os.path.exists(STOP_FILE):                    # seen live: the fight ignored the stop file for minutes
                    self.reason = "stop requested"
                    break
                v = ctx.refresh(radius=120, max_creatures=40, projectiles=self.use_projectiles, **self.refresh_extra())
                boss = self.find_boss(v)
                if boss is None:
                    self.reason = "boss_gone"
                    break
                self.record(v, boss)
                self.extras.feed(v.boss)
                self.step(v, boss)
        except Abort as e:
            self.reason = "abort: %s" % e
            self.died = "dead" in str(e)
        except GameError as e:
            self.reason = "game_error: %s" % e
        finally:
            try:
                ctx.stop_fire()
                ctx.pilot.stop()
                if self.grid is not None:
                    nav.kite_stop(self.gc)
            except (GameError, ConnectionError) as e:
                log.warning("cleanup: %s", e)
            ctx.release()
        return self.finish(res, wall0, self.last_boss)

    def record(self, v: View, boss: dict) -> None:
        self.last_boss = boss
        hp = boss.get("hp")
        self.last_hp = hp if hp is not None else self.last_hp
        t = v.t - self.t0_game
        if not self.hist or t - self.hist[-1][0] >= 0.5:
            self.hist.append([round(t, 2), hp])
        if self._prev_health is not None and v.health < self._prev_health:
            lost = self._prev_health - v.health
            self.damage_taken += lost
            self.last_damage_t = v.t
            near = [(dist(v.pos, target_point(c)), c) for c in v.creatures if not c.get("dead")]
            near = [(d_, c) for d_, c in near if d_ < 3.5]
            if near:
                c = min(near, key=lambda t: t[0])[1]
                src = "boss" if c.get("id") == self.boss_id else "summon"
            else:
                src = "other"
            self.dmg_src[src] = self.dmg_src.get(src, 0.0) + lost
        self._prev_health = v.health
        self.min_health = min(self.min_health, v.health)
        self.sample(v, boss)
        self.count_shots(v)
        if time.time() - self._last_log > 3.0:
            self._last_log = time.time()
            log.info("%s t=%.0f left=%s boss %s/%s d=%.1f me hp=%.0f food=%.0f shots=%d tp=%d", self.key, t,
                     (v.boss or {}).get("time_left_s"), hp, self.max_hp, dist(v.pos, v3(boss["pos"])), v.health,
                     v.fullness, self.ctx.shots - self.shots0, self.ctx.teleports)


    def count_shots(self, v: View) -> None:
        """Exact hit accounting from the in-game shot recorder (state.shots[]: one record per projectile with `hit` / `outcome`
        once it has landed): total shots, hits on anything, headshots, and the same for shots fired within 25 m of the target."""
        for e in (v.raw or {}).get("shots") or []:
            sq, oc = e.get("seq"), e.get("outcome")
            if sq is None or oc is None or sq in self.ledger_done:
                continue
            self.ledger_done.add(sq)
            self.ledger["shots"] += 1
            self.ledger_outcomes[str(oc)] = self.ledger_outcomes.get(str(oc), 0) + 1
            hit = bool(e.get("hit"))
            self.ledger["hits"] += int(hit)
            if hit and self.ledger_sample is None:
                self.ledger_sample = {k: e.get(k) for k in e if k not in ("origin", "dir", "cam_pos", "cam_forward")}
            hs = e.get("headshot")
            if hs is None and isinstance(e.get("creature"), dict):
                hs = e["creature"].get("headshot")
            self.ledger["headshots"] += int(bool(hs))

    def ledger_result(self) -> dict:
        n = self.ledger["shots"]
        return {"shots_recorded": int(n), "hits_recorded": int(self.ledger["hits"]), "headshots": int(self.ledger["headshots"]),
                "hit_rate": round(self.ledger["hits"] / n, 3) if n else None, "outcomes": self.ledger_outcomes,
                "hit_sample": self.ledger_sample}

    TRACE_COLS = ("t", "boss_hp", "bx", "by", "bz", "bvx", "bvy", "bvz", "px", "py", "pz", "hp", "food", "ammo", "reason", "d", "anim",
                  "target_player", "target_item", "find_t", "find_int", "poop_t", "n_proj", "shots")

    def sample(self, v: View, boss: dict) -> None:
        """Analysis trace (env HTF_BOSS_TRACE_DIR): one row every 0.25 s, written to <dir>/trace_<key>_<ts>.json by finish()."""
        if not os.environ.get("HTF_BOSS_TRACE_DIR") or v.t < self._trace_next:
            return
        self._trace_next = v.t + 0.25
        bp, bv = target_point(boss), self.ctx.velocity(boss)
        ex = self.extras.get() or {}
        w = v.weapon or {}
        self.trace.append([round(v.t - self.t0_game, 2), boss.get("hp"), round(bp[0], 1), round(bp[1], 1), round(bp[2], 1),
                           round(bv[0], 1), round(bv[1], 1), round(bv[2], 1), round(v.pos[0], 1), round(v.pos[1], 1), round(v.pos[2], 1),
                           v.health, v.fullness, w.get("ammo"), (v.aim or {}).get("last_reason"), round(dist(v.pos, bp), 1),
                           Extras.field(ex, "_animState"), bool(Extras.field(ex, "_targetPlayer", default=None)),
                           bool(Extras.field(ex, "_startingTargetItem", default=None)),
                           Extras.field(ex, "_curFindTargetTime"), Extras.field(ex, "_randomizedTargetInterval"),
                           Extras.field(ex, "_curPoopTimer"), len(v.projectiles or []), self.ctx.shots - self.shots0])

    def dump_trace(self) -> Optional[str]:
        d = os.environ.get("HTF_BOSS_TRACE_DIR")
        if not d or not self.trace:
            return None
        path = os.path.join(d, "trace_%s_%s.json" % (self.key, time.strftime("%Y%m%d_%H%M%S")))
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"cols": self.TRACE_COLS, "rows": self.trace, "notes": self.notes}, f)
            return path
        except OSError as e:
            log.warning("trace dump failed: %s", e)
            return None

    # ---- hooks --------------------------------------------------------------------------------------------------
    _last_eat = -99.0
    _last_jump = -99.0

    def step(self, v: View, boss: dict) -> None:
        if self.ctx.keep_in_arena(v):
            return
        if self._meal is not None:
            self.continue_meal(v, boss)
            return
        bd = hdist(v.pos, target_point(boss))
        recovering = self.ctx.velocity(boss) and math.hypot(*self.ctx.velocity(boss)) < 3.0 and bd > 3.0   # landed / stunned
        if (self.want_meal(v) and v.t - self._last_eat > 2.5 and not self.boss_immortal(v)
                and (bd > self.eat_min_dist or recovering) and self.begin_meal(v, boss)):
            return
        self.tactics(v, boss)

    def want_meal(self, v: View) -> bool:
        return v.health < self.eat_below

    # ---- meals: PlayerEating never checks movement or damage - hold LMB with a dead creature in the hand and keep moving; the only
    # stop condition is the held item changing (eaten / swapped).  Release instantly drops EatPercent to _stopEatPercent.
    _meal: Optional[dict] = None

    def find_ground_food(self, v: View) -> Optional[dict]:
        best = None
        for c in v.creatures:
            if not (c.get("dead") and c.get("can_pickup")) or c.get("held_by") or c.get("id") == self.boss_id:
                continue
            n = _norm_name(c.get("type"))
            if "giant" in n or not ("piranha" in n or "leech" in n):
                continue
            if c.get("id") not in economy.OWN_IDS and "leech" not in n:
                continue
            d_ = dist(v.pos, target_point(c))
            if d_ <= 14.0 and (best is None or d_ < best[0]):
                best = (d_, c)
        return best[1] if best else None

    def begin_meal(self, v: View, boss: dict) -> bool:
        """Switch to a food item (pocket slot first, else pick a dead own kill / dropped Leech up by `interact` - reach exception)
        and press LMB; the fight loop keeps kiting/dodging while it is eaten.  False when there is nothing to eat."""
        ctx = self.ctx
        foods = ctx.food_slots(v)
        ground = None if (foods or not self.eat_ground) else self.find_ground_food(v)
        if not foods and ground is None:
            return False
        weapon_slot = (v.inv or {}).get("cur_slot")
        ctx.stop_track()
        ctx.stop_fire()
        ctx.ads_hold(v, False)
        try:
            if foods:
                if not economy.select_slot(self.gc, foods[0]).get("ok"):
                    return False
                src = "pocket"
            else:
                self.gc.interact(ground["id"], kind="item")
                src = "ground"
            food_id = None
            for _ in range(8):
                time.sleep(0.05)
                v2 = ctx.refresh(radius=30, max_creatures=5)
                if v2.held and v2.held.get("is_creature"):
                    food_id = v2.held.get("id")
                    break
            if food_id is None:
                if isinstance(weapon_slot, int) and weapon_slot >= 0:
                    economy.select_slot(self.gc, weapon_slot)
                self._last_eat = v.t
                return False
            self.gc.mouse_button("left", True)
        except GameError as e:
            log.warning("begin_meal: %s", e)
            self._last_eat = v.t
            return False
        self._meal = dict(t0=v.t, wslot=weapon_slot, food=food_id, hp0=v.health, f0=v.fullness, src=src,
                          name=(ground or {}).get("type") or "pocket")
        self._last_eat = v.t
        return True

    def continue_meal(self, v: View, boss: dict) -> None:
        m = self._meal
        held_id = (v.held or {}).get("id")
        done = held_id != m["food"]
        if done or v.t - m["t0"] > 4.0 or v.dead:
            try:
                self.gc.mouse_button("left", False)
                if isinstance(m["wslot"], int) and m["wslot"] >= 0:
                    economy.select_slot(self.gc, m["wslot"])
                self.ctx.hold_off(v, 0.5)
            except GameError as e:
                log.warning("end_meal: %s", e)
            self._meal = None
            self._last_eat = v.t
            if m["src"] == "ground":
                self.ground_meals += 1
            self.notes.append("meal@%.0f:%s %s %.1fs %+.0fhp (%s)" % (m["t0"] - self.t0_game, m["src"], m["name"], v.t - m["t0"],
                                                                      v.health - m["hp0"], "eaten" if done else "timeout"))
            return
        self.meal_move(v, boss)

    def meal_move(self, v: View, boss: dict) -> None:
        if self.kiting():
            ms = self.minions(v) if hasattr(self, "minions") else []
            extra = [(target_point(c), 1.8) for c in ms[:10] if dist(v.pos, target_point(c)) < 12.0]
            self.kite(v, boss, extra=extra)
        else:
            self.steer(v, boss)

    def tactics(self, v: View, boss: dict) -> None:       # override
        self.steer(v, boss)
        self.shoot(v, boss)

    def threats(self, v: View, boss: dict) -> List[Threat]:     # override
        return [Threat(target_point(boss), self.ctx.velocity(boss), r=3.0)]

    # ---- building blocks ----------------------------------------------------------------------------------------
    def boss_immortal(self, v: View) -> bool:
        return bool(v.boss and v.boss.get("immortal"))

    def shoot(self, v: View, tgt: dict, *, fire: bool = True, radius: Optional[float] = None, point: Optional[str] = None,
              fire_range: Optional[float] = None, hold_fire: bool = False):
        """Aim the barrel at `tgt` (closed loop + verification, ADS) and fire when verified.  Never clicks while the gun is
        empty / reloading (service_weapon drives the reload).  Melee weapons swing when the sphere cast would hit."""
        ctx, prof = self.ctx, self.ctx.prof
        if prof is None:
            return None
        is_boss = tgt.get("id") == self.boss_id
        if not prof.ranged:
            return ctx.melee_step(v, tgt, prof, radius=radius or target_radius(tgt, 0.6), aim_offset=(0, 0, 0), approach=False)
        if ctx.service_weapon(v) or ctx.weapon_busy(v):
            ctx.eyes_on(v, tgt, point=(point or ("bounds_center" if prof.spread > 1.0 else self.aim_point)), ads=not self.hip_now)   # reload / draw: camera keeps following the target, no fire (the caller kites)
            return None
        if self.use_track and hold_fire and ctx._track_ok:     # keep the barrel on the target but do not pull the trigger (shots out of range / out of ammo plan)
            pt = point or ("bounds_center" if prof.spread > 1.0 else self.aim_point)
            d_cam = dist(v.cam_pos, target_point(tgt))
            if ctx.track(v, tgt, point=pt, fire=False, max_err=self.track_tolerance(prof, tgt, d_cam, pt), duration=5.0, settle_frames=1):
                return None
        if self.use_track and fire and not (is_boss and self.boss_immortal(v)):
            pellets = prof.spread > 1.0
            pt = point or ("bounds_center" if pellets else self.aim_point)
            d_cam = dist(v.cam_pos, target_point(tgt))
            go = not (pellets and d_cam > (fire_range or self.cone_range))
            me = self.track_tolerance(prof, tgt, d_cam, pt)
            if ctx.track(v, tgt, point=pt, fire=go, max_err=me, duration=5.0, ads=not self.hip_now,
                         settle_frames=(1 if prof.auto else (2 if pellets else 3))):
                self.shots_aimed += 1
                rs = (v.aim or {}).get("last_reason")
                self.aim_reasons[str(rs)] = self.aim_reasons.get(str(rs), 0) + 1
                if rs in ("fired", "settled"):
                    self.aligned_ticks += 1
                return None
        if self.use_track and ctx._track_ok and not fire:
            ctx.stop_track()
        if self.check_los(v, tgt):
            return None
        ar = ctx.aim_at(v, tgt, prof, radius=(radius if radius is not None else (None if tgt.get("bounds_size") else self.aim_radius)),
                        aim_offset=self.aim_offset if is_boss else (0, 0, 0))
        fv = ar.view or v
        can = fire and not (is_boss and self.boss_immortal(fv))
        ctx.fire(fv, prof, ar.aligned and can, ar.near and can)
        self.shots_aimed += 1
        if ar.aligned:
            self.aligned_ticks += 1
        if not ar.aligned:
            ctx.reload_if_idle(fv, 0.2)
        return ar

    hip_now = False                 # True: aim_track without ADS (sprint is impossible while aiming down sights: PlayerMovement.cs:391)
    _los_next = 0.0
    _los_blocked_since: Optional[float] = None
    goal: Optional[Vec3] = None
    goal_until = 0.0

    def check_los(self, v: View, tgt: dict) -> bool:
        """Every ~0.4 s raycast muzzle -> target on the Level layer.  Blocked for > 0.8 s -> WALK to the nearest breadcrumb
        with a clear line (the steer() goal), no teleport.  True while the line is blocked (skip shooting)."""
        ctx = self.ctx
        if v.t < self._los_next:
            return self._los_blocked_since is not None
        self._los_next = v.t + 0.4
        muzzle = ctx.barrel(v)[0]
        tp = add(target_point(tgt), self.aim_offset if tgt.get("id") == self.boss_id else (0, 0, 0))
        if ctx.los(muzzle, tp):
            self._los_blocked_since = None
            return False
        if self._los_blocked_since is None:
            self._los_blocked_since = v.t
        if v.t - self._los_blocked_since > 0.8 and self.goal is None:
            spot = ctx.spot_with_los(v, tp)
            if spot is not None:
                self.goal, self.goal_until = spot, v.t + 4.0
                self.notes.append("los_walk@%.0f" % (v.t - self.t0_game))
        return True

    # ---- movement: WASD only (strafe / sprint / jump) -----------------------------------------------------------
    def evasion(self, v: View, threats: Sequence[Threat]) -> Tuple[float, float, float]:
        """Unit side-step vector (x, z) + urgency for threats predicted to touch us soon.  The direction is
        perpendicular to the threat's motion, on the side we already are (so we do not cross its path)."""
        ex = ez = 0.0
        urgency = 0.0
        for th in threats:
            if hdist(th.pos, v.pos) > 40.0:
                continue
            dmin, tmin = closest_approach(v.pos, th.pos, th.vel, horizon=self.evade_horizon,
                                          gravity=GRAVITY if th.ballistic else 0.0)
            if dmin >= th.r + self.evade_margin:
                continue
            u = 1.0 / (0.15 + tmin)
            hv = (th.vel[0], th.vel[2])
            n = math.hypot(*hv)
            if n < 0.5:
                dx, dz = hdir(th.pos, v.pos)
            else:
                px, pz = -hv[1] / n, hv[0] / n
                side = (v.pos[0] - th.pos[0]) * px + (v.pos[2] - th.pos[2]) * pz
                sgn = 1.0 if side >= 0 else -1.0
                dx, dz = px * sgn, pz * sgn
            ex += dx * u
            ez += dz * u
            urgency = max(urgency, u)
        m = math.hypot(ex, ez)
        if m > 1e-6:
            ex, ez = ex / m, ez / m
        return ex, ez, urgency

    # ---- movement: nav.kite_step / nav.dodge_line (the nav module's closed-loop kiting on the island grid) -------------
    def kiting(self) -> bool:
        return bool(self.use_kite and self.grid is not None)

    def setup_kite(self, v: View, near: Optional[Vec3] = None) -> None:
        try:
            self.grid = nav.get_grid(self.gc)
            if getattr(self, "long_range", False):
                self.arena = None                            # the whole island (and the wadable shelf) is the arena
                log.info("%s long-range kiting on the whole island grid", self.key)
                return
            self.arena = nav.find_arena(self.grid, near or v.pos, radius_min=self.arena_min,
                                        max_dist=max(self.arena_search, self.arena_cap + 10.0), r_cap=self.arena_cap)
            a = self.arena
            log.info("%s arena ok=%s centre=%s r=%.1f r_eff=%.1f escapes=%d (%s)", self.key, a.get("ok"),
                     tuple(round(c, 1) for c in a["center"]), a["radius"], a["r_eff"], len(a.get("escapes") or ()), a.get("reason"))
            if not a.get("center"):
                self.arena = None
            elif self.arena_go and a.get("ok") and hdist(v.pos, a["center"]) > 5.0:
                w = nav.nav_go_to(self.gc, (a["center"][0], a["center"][1] + 0.9, a["center"][2]), tol=2.0, timeout=45.0)
                log.info("%s walked to the arena centre: ok=%s %s", self.key, w.get("ok"), w.get("reason"))
        except Exception as e:                                  # noqa: BLE001 - never lose the fight over the nav helper
            log.warning("%s kite setup failed (%s) -> legacy steering", self.key, e)
            self.grid = None
            self.arena = None

    def kite_release(self) -> None:
        if self.grid is not None:
            try:
                nav.kite_stop(self.gc)
            except (GameError, ConnectionError) as e:
                log.warning("kite_stop: %s", e)

    def kite(self, v: View, boss: dict, *, extra: Sequence[Tuple[Vec3, float]] = (), rng: Optional[Tuple[float, float]] = None,
             dodge: Optional[bool] = None, sprint=False) -> Optional[dict]:
        """One 20 Hz movement step.  A boss lunge already in flight straight at us is side-stepped with dodge_line (blocking
        ~0.35 s: the mod's aim_track keeps aiming and firing meanwhile); otherwise kite_step keeps the boss in the band.
        No teleports: kite_step's own stuck handling bans headings; only a long deadlock calls the logged rescue."""
        bp, bv = target_point(boss), self.ctx.velocity(boss)
        dodge = self.dodge_hops if dodge is None else dodge
        # traps first: poison smoke / lava pools / fire (state.poison_pools, lava_pools) are weighted far above the range band.
        # kite_step scores a hazard by -6 per metre inside its avoid radius, which the band term (-3 x metres^2) easily out-voted
        # (the fish orbits 6 m inside the 9 m band) - so hazards are passed several times, and with a neutral band while we stand
        # in or at the edge of one (feet within radius + 1.2 m): then the only goal is to get out, shooting continues in the mod.
        hextra: List[Tuple[Vec3, float]] = []
        inside = False
        for hp_, hr in (v.hazards or []):
            dh = hdist(v.feet, hp_)
            if dh < hr + 8.0:
                hextra.append((hp_, hr + 1.5))
            if dh < hr + 1.2:
                inside = True
        if inside:
            self.hazard_escapes += 1
            hextra = hextra * 6
            rng = (0.0, 1000.0)
            dodge = False
        elif hextra:
            hextra = hextra * 3
        extra = list(extra) + hextra
        hv = math.hypot(bv[0], bv[2])
        if dodge and hv > self.dodge_speed and v.t - self._last_dodge > 0.6:
            dx, dz = v.pos[0] - bp[0], v.pos[2] - bp[2]
            dn = math.hypot(dx, dz)
            if 2.0 < dn < 30.0 and (bv[0] * dx + bv[2] * dz) / (hv * dn) > 0.8:
                r = nav.dodge_line(self.gc, self.grid, bp, bv, safe_width=3.0, hold=0.35, state=v.raw, arena=self.arena, sprint=False)
                if r.get("ok") and r.get("reason") == "dodged":
                    self.dodges += 1
                    self._last_dodge = v.t
                    return r
        if self.vel_cap_frac:                           # a fast charge extrapolated 0.6 s ahead lands BEHIND us -> "away" pointed into the boss
            dn_ = hdist(v.pos, bp)
            reach = hv * 0.6
            if reach > self.vel_cap_frac * dn_ and reach > 1e-6:
                k_ = self.vel_cap_frac * dn_ / reach
                bv = (bv[0] * k_, bv[1], bv[2] * k_)
        r = nav.kite_step(self.gc, self.grid, bp, bv, desired_range=rng or self.kite_range, arena=self.arena, state=v.raw,
                          sprint=sprint, extra_threats=list(extra), strafe_flip=self.strafe_flip, lookahead=self.kite_lookahead,
                          threat_speed=(max(self.chase_speed, hv) if self.kite_lookahead else None),
                          wade_cost=self.kite_wade_cost, allow_leap=self.kite_allow_leap)
        if r.get("stuck"):
            self._kite_stuck = [t for t in self._kite_stuck if v.t - t < 8.0] + [v.t]
            self.notes.append("kstuck@%.0f" % (v.t - self.t0_game))
            if len(self._kite_stuck) >= 5:                         # five bans in 8 s: genuinely boxed in -> logged rescue
                self._kite_stuck.clear()
                self.kite_release()
                self.ctx.escape_teleport(v, [v.pos], max_d=30.0, min_move=5.0, reason="stuck")
        return r

    def steer(self, v: View, boss: dict, *, lo: Optional[float] = None, hi: Optional[float] = None,
              strafe: Optional[bool] = None, threats: Optional[Sequence[Threat]] = None,
              extra: Tuple[float, float] = (0.0, 0.0), allow_sprint: bool = True) -> bool:
        """One movement decision per tick: band keeping + strafing (keeps aim stable and makes us a moving target) +
        side-step evasion (sprint/jump) + pool repulsion + LOS goal, then the walkable direction (raycast) is applied via
        WASD.  Returns True when evading urgently."""
        ctx = self.ctx
        lo = self.band[0] if lo is None else lo
        hi = self.band[1] if hi is None else hi
        strafe = self.strafe if strafe is None else strafe
        bp = target_point(boss)
        d = hdist(v.pos, bp)
        ax, az = hdir(bp, v.pos)                       # unit vector pointing away from the boss
        mx = mz = 0.0
        if self.goal is not None:
            if v.t > self.goal_until or hdist(v.pos, self.goal) < 1.5:
                self.goal = None
            else:
                gx, gz = hdir(v.pos, self.goal)
                mx, mz = gx * 1.5, gz * 1.5
        if self.goal is None:
            if d < lo:
                mx, mz = ax, az
            elif d > hi:
                mx, mz = -ax, -az
            if strafe:
                if v.t > self._strafe_until:
                    self._strafe_sign = -self._strafe_sign if self.rng.random() < 0.7 else self._strafe_sign
                    self._strafe_until = v.t + self.rng.uniform(0.8, 1.8)
                w = 0.9 if (d >= lo or lo <= 0) else 0.5
                mx += -az * self._strafe_sign * w
                mz += ax * self._strafe_sign * w
        urgent = False
        u = 0.0
        ths = self.threats(v, boss) if threats is None else threats
        ex, ez, u = self.evasion(v, ths)
        if u > 0.0:
            mx += ex * 2.5
            mz += ez * 2.5
            urgent = u > 2.2                            # predicted contact within ~0.3 s
        for hp_, hr in v.hazards:                         # fire / poison pools: get out and stay out
            dd = hdist(hp_, v.pos)
            if dd < hr + 1.5:
                hx, hz = hdir(hp_, v.pos)
                mx += hx * 3.0
                mz += hz * 3.0
                urgent = urgent or dd < hr + 0.5
        mx += extra[0]
        mz += extra[1]
        moving = (abs(mx) + abs(mz)) > 1e-6
        if not moving:
            ctx.pilot.stop()
        else:
            sx, sz = ctx.safe_dir(v, mx, mz)
            sprint = bool(allow_sprint and urgent and not (self.use_track and ctx._track_ok))
            if sprint:
                ctx.ads_hold(v, False)                   # no sprint while aiming down sights
            ctx.pilot.go(v, sx, sz, sprint=sprint)
        self.unstick(v, moving and ctx.pilot.down != set())
        return urgent

    def hold_band(self, v: View, boss: dict, lo: Optional[float] = None, hi: Optional[float] = None,
                  strafe: Optional[bool] = None, sprint: bool = False) -> None:
        """Compatibility wrapper: band keeping (+ strafing) without threat evasion."""
        self.steer(v, boss, lo=lo, hi=hi, strafe=strafe, threats=(), allow_sprint=sprint)

    def unstick(self, v: View, moving: bool) -> None:
        """Jump when commanded to move but not moving (walls, rocks); a 'stuck' teleport only after 2.5 s of that."""
        t0, p0 = self._stuck_ref
        if t0 == 0.0:                                   # first call: just take the reference
            self._stuck_ref = (v.t, v.pos)
            return
        if not moving:
            self._stuck_ref = (v.t, v.pos)
            return
        if v.t - t0 < 1.0:
            return
        if hdist(v.pos, p0) < 0.5:
            self.notes.append("stuck@%.0f" % (v.t - self.t0_game))
            if v.t - self._last_jump > 3.0:                 # a genuine obstacle: one hop, never more than every 3 s
                self._last_jump = v.t
                self.gc.tap("space", ms=60, wait=False)
            self._strafe_sign = -self._strafe_sign
            if hdist(v.pos, p0) < 0.2 and v.t - t0 > 2.5:
                self.ctx.escape_teleport(v, [v.pos], max_d=30.0, min_move=5.0, reason="stuck")
        self._stuck_ref = (v.t, v.pos)

    def dodge_projectiles(self, v: View, types: Sequence[int] = (1, 2), horizon: float = 0.7, r: float = 0.9) -> bool:
        """Side-step hostile projectiles (albatross poop = type 1, lava ball = type 2) using state.projectiles: sprint
        perpendicular to the flight (+ jump when it is about to hit).  Returns True when dodging."""
        ctx = self.ctx
        best = None
        for p in v.projectiles:
            if int(p.get("type", -1)) not in types or not p.get("pos") or not p.get("vel"):
                continue
            pos, vel = v3(p["pos"]), v3(p["vel"])
            dmin, tmin = closest_approach(v.pos, pos, vel, horizon=horizon, step=0.03, gravity=float(p.get("gravity") or 0.0))
            if dmin < r and (best is None or tmin < best[0]):
                best = (tmin, pos, vel)
        if best is None:
            return False
        tmin, pos, vel = best
        if self.kiting():
            r = nav.dodge_line(self.gc, self.grid, pos, vel, safe_width=2.5, dist=3.0, hold=0.3, state=v.raw, arena=self.arena, sprint=False)
            if r.get("ok") and r.get("reason") == "dodged":
                self.dodges += 1
                return True
            return False
        hv = (vel[0], vel[2])
        n = math.hypot(*hv)
        if n < 1e-3:
            dx, dz = hdir(pos, v.pos)
        else:
            px, pz = -hv[1] / n, hv[0] / n                 # perpendicular to the flight direction
            rel = (v.pos[0] - pos[0]) * px + (v.pos[2] - pos[2]) * pz
            s_ = 1.0 if rel >= 0 else -1.0
            dx, dz = px * s_, pz * s_
        sx, sz = ctx.safe_dir(v, dx, dz)
        ctx.ads_hold(v, False)
        ctx.pilot.go(v, sx, sz, sprint=True)
        return True

    # ---- finish ----------------------------------------------------------------------------------------------------
    def trophy_items(self, v: View) -> List[dict]:
        out = []
        for it in v.items:
            n = _norm_name(it.get("name") or it.get("display_name"))
            if any(t in n for t in self.trophy_tokens):
                out.append(it)
        return out

    def confirm_win(self) -> Tuple[bool, Optional[View]]:
        """After the boss vanished: dead corpse in the creature list, trophy item on the ground, or hp ~0."""
        ctx = self.ctx
        end = time.time() + 9.0
        last_v = None
        while time.time() < end:
            try:
                v = ctx.refresh(radius=120, max_creatures=40, items=True, item_radius=80)
            except Abort:
                return False, None
            last_v = v
            c = v.creature(self.boss_id) if self.boss_id is not None else None
            if c is not None and c.get("dead"):
                return True, v
            if self.trophy_items(v):
                return True, v
            if self.last_hp is not None and self.last_hp <= 0:
                return True, v
            if self.last_hp is not None and self.max_hp and self.last_hp > self.win_hp_frac * self.max_hp \
                    and self.reason == "boss_gone" and time.time() > end - 5.0:
                break                                    # despawned at full health: timer ran out / we died
            time.sleep(0.3)
        won = bool(self.last_hp is not None and self.max_hp and self.last_hp <= self.win_hp_frac * self.max_hp)
        return won, last_v

    def finish(self, res: dict, wall0: float, last: Optional[dict]) -> dict:
        ctx = self.ctx
        won = False
        v: Optional[View] = None
        if self.boss_id is not None and not self.died and self.reason in ("boss_gone", ""):
            try:
                won, v = self.confirm_win()
            except (Abort, GameError) as e:
                log.warning("confirm_win: %s", e)
        trophy = None
        if won and self.pickup_trophy_flag and not self.died:
            try:
                trophy = self.collect_loot(v)
            except (Abort, GameError) as e:
                log.warning("trophy pickup failed: %s", e)
        ctx.release()
        tpath = self.dump_trace()
        if self.died and self.respawn_flag:
            try:
                res["respawn"] = respawn_player(self.gc)
            except GameError as e:
                res["respawn"] = {"ok": False, "reason": str(e)}
        res.update(
            won=won, reason=self.reason or ("won" if won else "unknown"), time=round(time.time() - wall0, 2),
            hp_start=(self.hist[0][1] if self.hist else None), hp_max=self.max_hp, hp_last=self.last_hp,
            hp_history=self.hist, damage_taken=round(self.damage_taken, 1), min_health=self.min_health,
            died=self.died, teleports=ctx.teleports, shots=ctx.shots - self.shots0, aim_ticks=self.shots_aimed,
            aligned_ticks=self.aligned_ticks, **self.result_extra(),
            weapon=(ctx.prof.name if ctx.prof else None), trophy=trophy, notes=self.notes[:20], trace_file=tpath)
        log.info("%s result: won=%s reason=%s t=%.1f hp_last=%s dmg_taken=%.0f min_health=%.0f", self.key, won, res["reason"],
                 res["time"], self.last_hp, self.damage_taken, self.min_health)
        return res

    def collect_loot(self, v: Optional[View]) -> Optional[dict]:
        """Eat the boss meat (100/100 restore) and end up HOLDING the trophy item (ready for the NPC turn-in)."""
        ctx = self.ctx
        end = time.time() + 14.0
        trophy = None
        meat_done: set = set()
        while time.time() < end:
            v = ctx.refresh(radius=100, max_creatures=40, items=True, item_radius=80)
            trophies = [t for t in self.trophy_items(v) if t.get("can_pickup", True)]
            for t_ in trophies:
                economy.mark_own(t_.get("id"))
            for c_ in v.creatures:
                if "meat" in _norm_name(c_.get("type")) and c_.get("dead"):
                    economy.mark_own(c_.get("id"))
            meats = [c for c in v.creatures if "meat" in _norm_name(c.get("type")) and c.get("dead") and not c.get("held_by")
                     and c.get("id") not in meat_done]
            if self.eat_meat and meats and (v.health < 95 or v.fullness < 90):
                m = meats[0]
                meat_done.add(m.get("id"))
                economy.mark_own(m.get("id"))
                r = grab_item(ctx, dict(m, name=m.get("type")))
                if r.get("ok"):
                    economy.eat_held(ctx.gc, allow_valuable=True)       # boss meat is meant to be eaten
                continue
            if trophies:
                t = trophies[0]
                economy.mark_own(t.get("id"))                      # the boss trophy is our kill's drop (may float in the sea)
                r = grab_item(ctx, t)
                if r.get("ok"):
                    trophy = {"name": t.get("name"), "id": t.get("id"), "held": True}
                    return trophy
                log.warning("trophy pickup: %s", r.get("reason"))
                time.sleep(0.5)
                continue
            if not meats and trophy is None:
                time.sleep(0.4)
        return trophy


# ------------------------------------------------------------------------------------------------ Spider Crab
class SpiderCrabFight(BossFight):
    """Slow crab (walk 1.25-2.5 s -> lunge 1.0 s -> STUNNED 2.5 s), arms (18 dmg, x0.5 Easy) only while not stunned and
    only when we stand in the snap box in front of it.  Gun available -> shoot from 4-12 m (it never catches us);
    knife only -> retreat to 3.5 m while Walking/Attacking and swing during the stun window (+0.5 s grace)."""
    key = "spider_crab"
    label = "Spider Crab"
    tokens = ("spidercrab", "spider")
    limit_s = 180.0
    aim_radius = 0.9
    prefer = "ranged"
    trophy_tokens = ("shell", "spidercrab")
    band = (4.5, 12.0)
    extras_type = "Spidercrab"

    _prev_state: Optional[str] = None

    def crab_state(self) -> Tuple[Optional[str], float, float]:
        """(CurState, seconds in state, seconds left in state) from boss.extra / inspect."""
        d = self.extras.get()
        st = Extras.field(d, "CurState")
        if isinstance(st, (int, float)):
            st = ("Walking", "Attacking", "Stunned")[int(st)] if 0 <= int(st) <= 2 else None
        cur = Extras.field(d, "_curTimeInState", default=None)
        tgt = Extras.field(d, "_targetTimeInState", default=None)
        cur_f = float(cur) if isinstance(cur, (int, float)) else 0.0
        left = float(tgt) - cur_f if isinstance(tgt, (int, float)) else 0.0
        if st is None and Extras.field(d, "_isStunned") is True:
            st = "Stunned"
        return (str(st) if st is not None else None), cur_f, left

    def tactics(self, v: View, boss: dict) -> None:
        ctx, prof = self.ctx, self.ctx.prof
        bp = v3(boss["pos"])
        d = hdist(v.pos, bp)
        hooked = bool(boss.get("hooked"))
        if prof.ranged:
            self.hold_band(v, boss, lo=self.band[0], hi=self.band[1], strafe=False)
            self.shoot(v, boss)
            return
        # ---- melee: arms only work while NOT stunned (+0.5 s grace after the stun ends) and a hooked crab is inert
        st, cur, left = self.crab_state()
        engage = False
        if hooked:
            engage = True
        elif st == "Stunned":
            engage = left > 0.25
        elif st == "Walking" and self._prev_state == "Stunned" and cur < 0.4:
            engage = True                 # CrabArms: no snap until TimeOfLastStun + 0.5 s
        elif st is None:
            engage = v.health > 45 and (v.t - self.last_damage_t) > 1.4   # state unknown: back off after every snap
        self._prev_state = st
        log.debug("crab st=%s cur=%.2f left=%.2f hooked=%s engage=%s d=%.1f hp=%.0f", st, cur, left, hooked, engage, d, v.health)
        if engage:
            ctx.melee_step(v, boss, prof, approach=True)
        else:
            ctx.stop_fire()
            ctx.gc.look_at(target=target_point(boss), tolerance=3.0, timeout=0.2, wait=False)
            if d < 4.0:
                dx, dz = hdir(bp, v.pos)
                ctx.pilot.go(v, dx, dz)
            else:
                ctx.pilot.stop()


# ------------------------------------------------------------------------------------------------ Giant Piranha
class GiantPiranhaFight(BossFight):
    """Missile-like flopper: every 0.3-0.5 s it re-aims and launches itself (18 m/s horizontal, +9 up) when touching
    ground/water; bite 32 (x0.5) per 1.0 s.  Summons small piranhas (6 / 12).  Plan (WASD only, no teleports): strafe
    while shooting the BOSS (collider-bounds centre, barrel-verified ADS aim); side-step/jump when a body is predicted to
    touch us; shoot minions only while they are biting (within ~2 m) or while the boss is immortal."""
    key = "giant_piranha"
    label = "Giant Piranha"
    tokens = ("giantpiranha",)
    limit_s = 300.0
    aim_radius = 0.7
    prefer = "ranged"
    allow_melee = False
    trophy_tokens = ("skeleton", "piranha")
    band = (3.0, 30.0)
    weapon_distance = 4.0           # it comes to us: a shotgun (pellet cone) beats a pistol at this range
    evade_horizon = 0.45
    evade_margin = 0.8
    extras_type = "Piranha"
    use_kite = True
    dodge_hops = True
    eat_ground = True
    eat_below = 55.0
    SUMMON_RANGE = 3.0               # a live summon this close (3-D) is about to bite: shot BEFORE the boss (anything within 3 m first; was 2.0 for the shotgun)
    SUMMON_RANGE_P2 = 3.0            # same for phase 2 (<= 50 % hp): the swarm is re-summoned every 20 s - the boss must get the shells
    BOSS_FIRE_RANGE = 3.6            # full 25-pellet cone on a 2 m fish only up close (measured: 150 hp at 2.4 m, 30-70 at 5-6 m)
    FINISH_HP = 160                  # boss hp at which the final pellets take priority over the swarm
    MINE_RESERVE = 3                 # keep this many sticks for the phase change / a swarm (boss <= 52 % hp)

    def __init__(self, gc: GameClient, *, use_mines: bool = False, long_range: bool = False, **kw):
        super().__init__(gc, **kw)
        self.long_range = long_range
        if long_range:
            self.kite_range = (15.0, 30.0)               # ultra-long-range kiting: pistol (350 m/s, no drop) from 15-30 m
            self.cfg_close = 12.0                        # closer than this: stop aiming and sprint away
        self.run_ticks = 0
        self.dist_log: List[Tuple[float, float]] = []
        self.use_mines = use_mines
        self.use_items = use_mines
        self.mine_shots = 0
        self.mine_log: List[dict] = []
        self._mine_pending: Optional[dict] = None
        self._tgt_id: Optional[int] = None
        self.tgt_ticks: Dict[str, int] = {}
        self.trace: List[tuple] = []
        self._trace_t = -99.0
        self.summon_kills = 0
        self._seen_dead: set = set()

    def minions(self, v: View) -> List[dict]:
        out = []
        for c in v.creatures:
            n0 = _norm_name(c.get("type"))
            if c.get("dead") and "piranha" in n0 and "giant" not in n0:
                economy.mark_own(c.get("id"))                  # summons we killed are legit loot
                if c.get("id") not in self._seen_dead:
                    self._seen_dead.add(c.get("id"))
                    self.summon_kills += 1
            if c.get("dead") or c.get("id") == self.boss_id or c.get("held_by"):
                continue
            n = _norm_name(c.get("type"))
            if "piranha" in n and "giant" not in n:
                out.append(c)
        return sorted(out, key=lambda c: c.get("dist") or 0)

    def threats(self, v: View, boss: dict) -> List[Threat]:
        ths = [Threat(target_point(boss), self.ctx.velocity(boss), r=1.2)]
        for m in self.minions(v)[:6]:
            ths.append(Threat(target_point(m), self.ctx.velocity(m), r=0.7))
        return ths

    # ---- dynamite minefield (ExplosionInfo: 200 dmg + 5% of MaxHp vs creatures, radius 4.5 m, 0.2 s forced fuse) ----------
    MINE_RADIUS = 4.5
    MINE_FUSE = 0.30                 # shot decision -> detonation: aim + bullet + 0.2 s forced-explosion delay

    def mines(self, v: View) -> List[dict]:
        return [it for it in v.items if "dynamite" in _norm_name(it.get("name")) and not it.get("held_by")]

    def predicted(self, c: dict, lead: float) -> Vec3:
        p, vel = target_point(c), self.ctx.velocity(c)
        return (p[0] + vel[0] * lead, p[1] + vel[1] * lead - 0.5 * GRAVITY * lead * lead, p[2] + vel[2] * lead)

    def mine_value(self, v: View, boss: dict, m: dict, lead: float) -> Tuple[float, float]:
        """(horizontal distance of the predicted boss position to the mine, our distance to it)."""
        mp = v3(m["pos"])
        return dist(self.predicted(boss, lead), mp), dist(v.pos, mp)          # 3-D: the blast radius is spherical

    def try_mine(self, v: View, boss: dict) -> bool:
        """Shoot the dynamite stick the boss is about to run into.  True when this tick was used for a mine shot."""
        ctx, prof = self.ctx, self.ctx.prof
        if prof is None or not prof.ranged or self.boss_immortal(v):
            return False
        best = None
        sticks = self.mines(v)
        hp_frac = (boss.get("hp") or 0) / float(self.max_hp or 1)
        for m in sticks:
            dm, dme = self.mine_value(v, boss, m, self.MINE_FUSE)
            if dme < 6.2 or dm > 3.8:                  # never blast ourselves (r 4.5 + margin); boss must be inside r at detonation
                continue
            if len(sticks) <= self.MINE_RESERVE and hp_frac > 0.52:        # the last cluster is for phase 2 / a swarm around the boss
                swarm = sum(1 for s_ in self.minions(v) if dist(target_point(s_), v3(m["pos"])) < self.MINE_RADIUS - 0.3)
                if swarm < 3:
                    continue
            if best is None or dm < best[0]:
                best = (dm, m)
        if best is None:
            return False
        m = best[1]
        if ctx.service_weapon(v):
            return False
        if self.use_track and ctx._track_ok:
            if not ctx.track(v, m, point="transform", fire=False, static=True, duration=3.0):
                return False
            a = v.aim or {}
            fb = self.find_boss(v)
            mm = v.item(m.get("id"))
            if mm is None or fb is None:
                return True
            dm2, dme2 = self.mine_value(v, fb, mm, self.MINE_FUSE)
            if a.get("settled") and float(a.get("err_total") or 9.0) < 0.8 and dm2 <= 3.8 and dme2 >= 6.2:
                ctx.fire(v, prof, True, True)
                self.mine_shots += 1
                self._mine_pending = dict(t=v.t, hp0=fb.get("hp"), dm=round(dm2, 1), dme=round(dme2, 1))
                self.notes.append("mine@%.0f" % (v.t - self.t0_game))
            return True
        ar = ctx.aim_at(v, m, prof, radius=0.3)
        fv = ar.view or v
        mm = fv.item(m.get("id"))
        fb = self.find_boss(fv)
        if mm is None or fb is None:
            return True
        dm2, dme2 = self.mine_value(fv, fb, mm, self.MINE_FUSE)
        if ar.aligned and dm2 <= 3.8 and dme2 >= 6.2:
            hp0 = fb.get("hp")
            ctx.fire(fv, prof, True, True)
            self.mine_shots += 1
            self._mine_pending = dict(t=fv.t, hp0=hp0, dm=round(dm2, 1), dme=round(dme2, 1))
            self.notes.append("mine@%.0f" % (fv.t - self.t0_game))
        return True

    def mine_avoid(self, v: View) -> Tuple[float, float]:
        """Steer away from standing within the blast radius of any mine (the boss may detonate it)."""
        ex = ez = 0.0
        for m in self.mines(v):
            mp = v3(m["pos"])
            d = hdist(v.pos, mp)
            if d < 6.0:
                dx, dz = hdir(mp, v.pos)
                ex += dx * (6.0 - d)
                ez += dz * (6.0 - d)
        return ex, ez

    def result_extra(self) -> dict:
        out = {"run_ticks": self.run_ticks, "dist_log": self.dist_log[::5], "trace": self.trace, "aim_reasons": self.aim_reasons, "tgt_ticks": self.tgt_ticks, "dodges": self.dodges, "ground_meals": self.ground_meals, "summon_kills": self.summon_kills, "dmg_src": {k: round(x) for k, x in self.dmg_src.items()}}
        if self.use_mines:
            out.update(mine_shots=self.mine_shots, mine_log=self.mine_log)
        return out

    def resolve_mine(self, v: View, boss: dict) -> None:
        mp = self._mine_pending
        if mp and v.t - mp["t"] > 0.9:
            hp1 = boss.get("hp")
            self.mine_log.append(dict(mp, drop=(None if mp["hp0"] is None or hp1 is None else mp["hp0"] - hp1)))
            self._mine_pending = None

    def pick_target(self, v: View, boss: dict, ms: List[dict]) -> Tuple[dict, str, float]:
        """Who gets the next pellets -> (target, aim point, max fire distance).  Measured live: a Shotgun-t3 pull does 150 hp to the
        boss only when it is within ~3 m (25 pellets x 6 in a 6 deg cone; 30-70 hp at 5+ m) and the swarm is re-summoned (12 / 20 s)
        faster than it can be shot, so: (1) a summon that is about to bite (SUMMON_RANGE, 3-D; wider when we are hurt) first, sticky
        while it lives; (2) the boss while it is close enough for a full cone (BOSS_FIRE_RANGE) or nearly dead (FINISH_HP);
        (3) otherwise the nearest summon within 8 m (one pellet kills it), else keep the cross-hair on the boss without firing."""
        pellets = bool(self.ctx.prof and self.ctx.prof.spread > 1.0)
        brange = self.BOSS_FIRE_RANGE if pellets else 80.0
        phase2 = (boss.get("hp") or 0) <= 0.5 * float(self.max_hp or 1)
        reach = (self.SUMMON_RANGE_P2 if phase2 else self.SUMMON_RANGE) + (1.5 if v.health < 45 else 0.0)
        imm = self.boss_immortal(v)
        self.tgt_ticks["imm" if imm else "free"] = self.tgt_ticks.get("imm" if imm else "free", 0) + 1
        bhp = boss.get("hp") or 0
        bd = dist(v.pos, target_point(boss))
        finishing = (not imm) and 0 < bhp <= self.FINISH_HP and bd < 9.0
        if finishing:
            reach = min(reach, 1.2)                    # one or two pellets finish it: ignore the swarm unless it is on top of us
        close = [m for m in ms if dist(v.pos, target_point(m)) <= reach]
        if close:
            m = next((c for c in close if c.get("id") == self._tgt_id), None) or min(close, key=lambda c: dist(v.pos, target_point(c)))
            self._tgt_id = m.get("id")
            self.tgt_ticks["summon"] = self.tgt_ticks.get("summon", 0) + 1
            return m, "bounds_center", 8.0
        self._tgt_id = None
        if not imm and (bd <= brange or finishing):
            self.tgt_ticks["boss"] = self.tgt_ticks.get("boss", 0) + 1
            return boss, self.aim_point, (9.0 if finishing else brange)
        far = [m for m in ms if dist(v.pos, target_point(m)) <= 8.0]
        if far:
            m = min(far, key=lambda c: dist(v.pos, target_point(c)))
            self.tgt_ticks["summon_far"] = self.tgt_ticks.get("summon_far", 0) + 1
            return m, "bounds_center", 8.0
        self.tgt_ticks["boss_aim"] = self.tgt_ticks.get("boss_aim", 0) + 1
        return boss, self.aim_point, (brange if not imm else 0.1)

    def tactics(self, v: View, boss: dict) -> None:
        if self.use_mines:
            self.resolve_mine(v, boss)
        ms = self.minions(v)
        if self.long_range and self.kiting():
            bd = hdist(v.pos, target_point(boss))
            self.dist_log.append((round(v.t - self.t0_game, 2), round(bd, 1)))
            extra = [(target_point(m), 2.5) for m in ms[:12] if dist(v.pos, target_point(m)) < 14.0]
            if bd < self.cfg_close and not self.boss_immortal(v):
                self.run_ticks += 1
                self.ctx.ads_hold(v, False)
                self.hip_now = True                                     # sprint away AND keep shooting from the hip (sprint is impossible while ADS)
                self.kite(v, boss, extra=extra, sprint=True)
                tgt, point, frange = self.pick_target(v, boss, ms)
                self.shoot(v, tgt, point=point, fire_range=frange)
                return
            self.hip_now = False                                        # far: aim down sights
            self.kite(v, boss, extra=extra, sprint=False)
            tgt, point, frange = self.pick_target(v, boss, ms)
            self.shoot(v, tgt, point=point, fire_range=frange)
            return
        if self.kiting():
            extra = [(target_point(m), 1.8) for m in ms[:10] if dist(v.pos, target_point(m)) < 12.0]
            if self.use_mines:
                extra += [(v3(m["pos"]), self.MINE_RADIUS) for m in self.mines(v)]
            self.kite(v, boss, extra=extra)
        else:
            self.steer(v, boss, lo=self.band[0], hi=self.band[1], extra=self.mine_avoid(v) if self.use_mines else (0.0, 0.0))
        if self.use_mines and self.try_mine(v, boss):
            return
        tgt, point, frange = self.pick_target(v, boss, ms)
        if v.t - self._trace_t >= 0.5:
            self._trace_t = v.t
            nd = min((dist(v.pos, target_point(m)) for m in ms), default=-1.0)
            self.trace.append((round(v.t - self.t0_game, 1), boss.get("hp"), round(dist(v.pos, target_point(boss)), 1), len(ms),
                               round(nd, 1), "B" if tgt is boss else "s", (v.aim or {}).get("last_reason"),
                               int(self.boss_immortal(v)), round(v.health)))
        self.shoot(v, tgt, point=point, fire_range=frange)


# ------------------------------------------------------------------------------------------------ Pufferfish
class PufferfishFight(BossFight):
    """Rolls toward a random player (force 7.5, damping 3.5 -> slow), contact 34 (x0.5) per 0.5 s + knockback; phase 2:
    poison puddles under its path (state.poison_pools).  Kite at 9-25 m by WASD (strafe/sprint), shoot with ADS, stay out
    of the puddles."""
    key = "pufferfish"
    label = "Pufferfish"
    tokens = ("pufferfish",)
    limit_s = 300.0
    aim_radius = 0.9
    prefer = "ranged"
    allow_melee = False
    trophy_tokens = ("fin", "pufferfish")
    band = (9.0, 25.0)
    strafe = True
    evade_horizon = 0.7
    evade_margin = 1.5
    extras_type = "Pufferfish"

    def threats(self, v: View, boss: dict) -> List[Threat]:
        frac = 1.0 - (boss.get("hp") or 0) / max(1.0, float(self.max_hp))
        r = 0.9 + 3.0 * max(0.0, min(1.0, frac))          # the body grows 1 -> 5x as it loses health
        return [Threat(target_point(boss), self.ctx.velocity(boss), r=r)]

    use_kite = True                 # nav.kite_step on the island grid; poison puddles are extra threats (radius + 1.5 m)
    arena_cap = 30.0
    arena_min = 10.0
    # three losses with the kiting confined to the r=7 m hook arena (distance stuck at 3-6 m).
    # long_range: the whole island grid is the arena (setup_kite), keep 40-70 m and shoot the (x1-x4) ball with the SMG (350 m/s, no spread).
    # (4th loss, 8760 hp left): Island 3 is only ~35 x 35 m - a 40-70 m band just ran laps and into the north reef. Whole island (minus the
    # NO_KITE reef zone) as the arena, a band that fits: 10-20 m (+ the body growth), hip fire + sprint below 10 m.
    long_range = True
    kite_range = (10.0, 20.0)
    HIP_CLOSE = 10.0                # closer than this -> sprint away + hip fire, farther -> ADS

    def setup_kite(self, v: View, near: Optional[Vec3] = None) -> None:
        nav.NO_KITE_ACTIVE = True                       # the Island 3 reef tip (nav.NO_KITE_ZONES[3]) is never a kite target
        super().setup_kite(v, near)
    # Pufferfish.cs: the body scales Lerp(4, 1, hp%) (x4 at the end) and contact (25 dmg / 0.5 s) is measured from the SURFACE; below 50 % hp
    # (phase 2, 3 s immortal animation first) it leaves poison and its lateral damping drops 3 -> 1.75 (it overshoots -> side-steps work).
    # seen live: lost twice at 345 and 435 hp left - 93 -> 9 hp in the last 12 s while the centre distance stayed ~5 m
    # (= touching the x3.5 body) and fullness was < 50 (no regen).  So: band and hip range grow with the body, side-step in phase 2,
    # use the immortal animation to run, eat to keep fullness >= 52 (pocket food from prep_albatross(min_food=2)).
    eat_below = 80.0                # was 70 (meals heal +16..32)
    eat_fullness = 52.0
    dodge_speed = 4.5
    # the boss's motion is a line
    # bp + bv t; t* = time of the closest approach, |lat| = our perpendicular distance from that line.  On a collision course
    # (0 < t* < DODGE_T and |lat| < body radius + DODGE_MARGIN) side-step perpendicular to the line, away from it (nav.dodge_line).
    # The boss HOMES (dir = toward us every tick, lateral velocity damped 3 / 1.75 per s): a side-step 1.5 s early is simply re-aimed
    # (sim: 9 dodges, |lat| stayed 0.1-0.2 m).  Matador timing: dodge when the SURFACE contact is < DODGE_T s away, so the lateral
    # correction (time constant 0.33-0.57 s) cannot follow and the ball overshoots.
    # seen live: two deaths with the ball at 1-3 m 18-24 % of the time (boss median 3-4 m/s, bursts 8-9): the
    # same rollout as the whales (kite_lookahead) + one orbit direction; offline sim survived 35-54 s vs 13-31 s without it.
    kite_lookahead = 2.0
    chase_speed = 5.0
    strafe_flip = False
    # (4th loss, 1590 hp left, no hit for 32 s): a leap over a poison pool (5 hp/tick) landed in the west-shore shallows (108, -1, -946),
    # stuck there, killed - the 3rd loss died in the same shallows.  Island 3 is ~25 x 25 m of dry land ringed by wading cells.
    kite_wade_cost = 6.0
    kite_allow_leap = False
    # (5th loss): one meal in 5 losses' worth of hits - the base eat_min_dist 7 m never held (ball at 1-6 m), so the 5 pocket foods
    # stayed in the pocket.  A meal does not stop movement (PlayerEating): eat at any range, sprint-kiting meanwhile.
    eat_min_dist = 0.0

    def meal_move(self, v: View, boss: dict) -> None:
        if self.kiting():
            ext = self.body_extra(boss)
            self.kite(v, boss, rng=(self.kite_range[0] + 1.5 * ext, 1000.0), dodge=False, sprint=True)
        else:
            self.steer(v, boss, allow_sprint=True)
    DODGE_T = 0.5
    DODGE_HOLD = 0.45
    DODGE_MARGIN = 1.5
    DODGE_MIN_SPEED = 3.0

    def collision_course(self, v: View, boss: dict) -> Optional[Tuple[float, float, float]]:
        """(t*, |lat|, strip half-width) when the boss's straight-line motion passes within its radius + margin of us soon, else None."""
        bp, bv = target_point(boss), self.ctx.velocity(boss)
        hv = math.hypot(bv[0], bv[2])
        if hv < self.DODGE_MIN_SPEED:
            return None
        ux, uz = bv[0] / hv, bv[2] / hv
        dx, dz = v.pos[0] - bp[0], v.pos[2] - bp[2]
        t_star = (dx * ux + dz * uz) / hv
        lat = abs(dx * uz - dz * ux)
        width = 0.9 + self.body_extra(boss) + self.DODGE_MARGIN
        along = dx * ux + dz * uz
        t_contact = (along - (0.9 + self.body_extra(boss) + 0.4)) / hv           # body radius + player capsule
        if t_star > 0.0 and t_contact < self.DODGE_T and lat < width:
            return t_contact, lat, width
        return None

    def want_meal(self, v: View) -> bool:
        return v.health < self.eat_below or v.fullness < self.eat_fullness

    def body_extra(self, boss: dict) -> float:
        frac = 1.0 - (boss.get("hp") or 0) / max(1.0, float(self.max_hp))
        return 3.0 * max(0.0, min(1.0, frac))           # radius on top of the phase-1 0.9 m (same model as threats())

    def tactics(self, v: View, boss: dict) -> None:
        bd = hdist(v.pos, target_point(boss))
        ext = self.body_extra(boss)
        phase2 = (boss.get("hp") or 0) <= 0.5 * float(self.max_hp)
        imm = self.boss_immortal(v)
        #  - above the band's upper edge kite_step walks back TOWARD the boss.  Only a lower
        # edge: beyond it kite_step strafes (in band), it never closes the distance on purpose.
        rng = (self.kite_range[0] + 1.5 * ext, 1000.0)
        if self.kiting():
            close = bd < self.HIP_CLOSE + 1.5 * ext or imm
            self.hip_now = close                        # seen live: ADS-kiting held the boss at 3-6 m; lost at 345/13500 hp
            if close:
                self.ctx.ads_hold(v, False)
            cc = None if imm else self.collision_course(v, boss)
            if cc is not None and v.t - self._last_dodge > 0.4:
                r = nav.dodge_line(self.gc, self.grid, target_point(boss), self.ctx.velocity(boss), safe_width=cc[2], hold=self.DODGE_HOLD,
                                   state=v.raw, arena=self.arena, sprint=True)
                if r.get("ok") and r.get("reason") == "dodged":
                    self.dodges += 1
                    self._last_dodge = v.t
                    self.notes.append("dodge@%.1f tc=%.2f lat=%.1f/%.1f" % (v.t - self.t0_game, cc[0], cc[1], cc[2]))
                else:
                    self.kite(v, boss, rng=rng, dodge=False, sprint=True)
            else:
                self.kite(v, boss, rng=rng, dodge=False, sprint=(True if close else False))
            if close and not self.ctx._track_ok:
                return                                  # hip fire needs the mod's aim_track (the Python aim fallback never aligns while sprinting: sim )
        else:
            self.steer(v, boss, lo=rng[0], hi=rng[1], allow_sprint=True)
        self.shoot(v, boss)


# ------------------------------------------------------------------------------------------------ Albatross
class AlbatrossFight(BossFight):
    """Flies at 24 m above us (moves by transform: state vel == 0 -> finite-difference velocity), dives every 8-12 s
    (36 m/s, 45 dmg x0.5 within 2 m) and poops 5-shot volleys (12 dmg, 35 m/s).  Plan (WASD only): stand/strafe in the
    open, shoot it constantly with lead (ADS), sidestep poop (state.projectiles) and sprint/jump sideways out of dives."""
    key = "albatross"
    label = "Albatross"
    tokens = ("albatross",)
    limit_s = 300.0
    aim_radius = 1.0
    prefer = "ranged"
    allow_melee = False
    trophy_tokens = ("head", "albatross")
    band = (0.0, 1000.0)
    use_projectiles = True
    evade_horizon = 0.8
    evade_margin = 1.6
    extras_type = "Albatross"
    win_hp_frac = 0.05

    use_kite = True                 # circle-strafe on the island grid (kite_step, band 0-1000 = always 'in band'); dodge_line for dives / poop
    arena_cap = 20.0
    arena_min = 6.0
    arena_search = 80.0             # the Tuna box sits in a cramped dock corner (0 m clearance): fight where there is room to dodge
    arena_go = True
    eat_below = 60.0
    eat_fullness = 52.0             # hp regenerates (+10 / 2 s after 5 s without damage) only while fullness >= 50: eat BEFORE it drops under
    eat_min_dist = 0.0
    kite_range = (0.0, 1000.0)
    aim_point = "bounds_center"     # a 24 m-high bird: centre of its collider union (head point on a moving wing-span is a gamble)
    # Live measurement (rehearsal #2, 484 shots): implied hit rate by 3-D distance < 12 m 85 %, 12-25 m 57 %, 25-40 m 21 %, > 40 m 11 %
    # (the bird circles at 24 m height and turns; its dive is a straight line).  62 % of the shots were fired beyond 25 m and gave 29 % of the
    # damage while emptying the magazine: at 8 of 9 dives the gun was empty / reloading.  So: fire only when it is close or diving, and
    # top the magazine up before each dive (the dive timer is public: Albatross._curFindTargetTime / _randomizedTargetInterval).
    fire_range = 28.0               # idle: fire only inside this 3-D distance
    dive_fire_range = 46.0          # while it dives at us (straight, constant-velocity approach)
    reload_lead = 4.6               # s before the next dive: reload when the magazine is below `reload_below`
    reload_below = 0.8

    def want_meal(self, v: View) -> bool:
        return v.health < self.eat_below or v.fullness < self.eat_fullness

    def dive_state(self) -> Tuple[bool, Optional[float]]:
        """(diving at the player, seconds until the next dive attempt) from the boss class fields (state.boss.extra)."""
        ex = self.extras.get() or {}
        tp = Extras.field(ex, "_targetPlayer", default=None)
        ti = Extras.field(ex, "_startingTargetItem", default=None)
        ft = Extras.field(ex, "_curFindTargetTime", default=None)
        fi = Extras.field(ex, "_randomizedTargetInterval", default=None)
        diving = bool(tp) and not ti
        t_dive = (max(0.0, float(fi) - float(ft)) if (ft is not None and fi is not None) else None)
        return diving, (None if diving else t_dive)

    def tactics(self, v: View, boss: dict) -> None:
        ctx = self.ctx
        bp, bv = target_point(boss), ctx.velocity(boss)
        diving, t_dive = self.dive_state()
        near_item = bool(Extras.field(self.extras.get() or {}, "_startingTargetItem", default=None))
        d3 = dist(v.cam_pos, bp)
        w = v.weapon or {}
        ammo, mag = w.get("ammo"), int(w.get("mag_size") or 0)
        if (not diving and not near_item and t_dive is not None and t_dive < self.reload_lead and mag and ammo is not None
                and int(ammo) < mag * self.reload_below and not w.get("reloading") and not ctx.weapon_busy(v)):
            self.gc.tap("r")                                  # top the magazine up before the dive (reload ~1.9 s)
            ctx.hold_off(v, 2.0)
            self.notes.append("prereload@%.0f ammo %s t_dive %.1f" % (v.t - self.t0_game, ammo, t_dive))
        hold = not (near_item or (diving and d3 < self.dive_fire_range) or d3 <= self.fire_range)
        if self.kiting():
            if diving and v.t - self._last_dodge > 1.2 and hdist(bp, v.pos) < 30.0:
                r = nav.dodge_line(self.gc, self.grid, bp, bv, safe_width=4.0, hold=0.5, state=v.raw, arena=self.arena, sprint=False)
                if r.get("ok") and r.get("reason") == "dodged":
                    self.dodges += 1
                    self._last_dodge = v.t
            elif not self.dodge_projectiles(v):
                self.kite(v, boss, rng=(0.0, 1000.0), dodge=False)
            self.shoot(v, boss, hold_fire=hold)
            return
        if self.dodge_projectiles(v):
            ctx.stop_fire()
            return
        threats = [Threat(bp, bv, r=2.2, ballistic=False, kind="dive")] if diving else []
        self.steer(v, boss, lo=0.0, hi=1000.0, strafe=True, threats=threats)
        self.shoot(v, boss, hold_fire=hold)


# ------------------------------------------------------------------------------------------------ Bowhead whales
class WhaleFight(BossFight):
    """Bowhead Whale (mini) / Mutated Bowhead Whale (final).  Ground hops + constant pull toward us, 40% fly attacks
    (jump ~24 m, home on us at 24 m/s, landing explosion 60/80 dmg r 3.0/4.5), 1.5 s landed cooldown = free shots.
    WASD only: keep 10-40 m away (sprint when it is close), side-step the predicted landing point, shoot between
    attacks.  Mutated: lava balls (state.projectiles type 2) are side-stepped, fire pools avoided (state.lava_pools)."""
    key = "bowhead_whale"
    label = "Bowhead Whale"
    tokens = ("bowheadwhale",)
    limit_s = 180.0
    aim_radius = 2.0
    prefer = "ranged"
    allow_melee = False
    trophy_tokens = ()          # the mini whale leaves its corpse (handled by trigger_and_fight_mutated_whale)
    band = (10.0, 40.0)
    use_projectiles = False
    evade_horizon = 0.8
    evade_margin = 2.0
    extras_type = "BowheadWhale"
    win_hp_frac = 0.03
    explosion_r = 3.0
    mutated = False
    use_kite = True                 # nav.kite_step on the island grid (hazard / lava aware); falls back to steer()
    arena_cap = 20.0
    arena_min = 6.0
    arena_search = 40.0
    kite_range = (12.0, 40.0)       # room for it now (wide arena r 27); was 8 inside the r 9 disc
    eat_below = 62.0                # live (run #1): ~10 hp/s while it touches us -> eat early; eating never blocks walking
    eat_min_dist = 0.0
    phase2_range = (12.0, 45.0)
    flight_dodge = False
    # (watching the Bowhead): .  Live traces (5 Bowhead + Mutated fights): the whale centre was
    # < 7 m from us 30-47 % of the time and in 87-100 % of those ticks we WALKED (5 m/s): with the mod's aim_track the kite ran with
    # sprint=False and ADS held (ADS forbids sprint), and the circle-strafe reversed every 1.2-2.5 s (back across the whale's path).
    # The boss-kite rule (memory boss-kite-tactics): close -> sprint away + hip fire, far -> ADS; one orbit direction on the small plain.
    HIP_CLOSE = 16.0                # whale centre closer than this -> sprint + hip fire (offline Island 5 chase: 16 beat 11; it walks at 5-6.5 m/s avg)
    strafe_flip = False
    kite_wade_cost = 6.0            # (2nd Bowhead, min hp 6): knocked into the north shallows / lava-river mouth (-1467, -1, 283) and stuck 75 % of the fight
    kite_lookahead = 2.0            # offline chase on the real Island 5 grid: without it the retreat ends in the lava-stream / ridge corner
    chase_speed = 6.0
    vel_cap_frac = 0.5              # the 0.6 s prediction of a 12-24 m/s hop lands BEHIND us -> 'away' flipped every tick once it touched us
    # (Island 5 map, green circle): fight on the whole south-east lowland, not in the r 9 find_arena disc of the north plain
    # (the bot was pinned against the east reef = red X = nav.NO_KITE_ZONES[5]).  The SE lava stream crosses it: kite_step treats lava as an
    # hp cost and may sprint-leap it (allow_leap), it is not a wall.
    WIDE_ARENA = (-1475.0, 3.0, 254.0)
    WIDE_ARENA_R = 27.0

    def setup_kite(self, v: View, near: Optional[Vec3] = None) -> None:
        nav.NO_KITE_ACTIVE = True                       # the east reef / shore (red X) is never a kite target
        try:
            g = nav.get_grid(self.gc)
        except Exception as e:                          # noqa: BLE001
            log.warning("%s grid: %s", self.key, e)
            g = None
        if g is not None and getattr(g, "island", None) == 5 and hdist(v.pos, self.WIDE_ARENA) < self.WIDE_ARENA_R + 15.0:
            self.grid = g
            self.arena = {"ok": True, "reason": "wide arena (Island 5 SE lowland)", "center": self.WIDE_ARENA, "radius": self.WIDE_ARENA_R,
                          "r_eff": self.WIDE_ARENA_R, "escapes": []}
            log.info("%s arena: wide disc centre=%s r=%.0f + no-kite east reef", self.key, self.WIDE_ARENA, self.WIDE_ARENA_R)
            return
        super().setup_kite(v, near)

    def whale_state(self) -> dict:
        d = self.extras.get()
        return {"flying": bool(Extras.field(d, "_isFlying", default=False)),
                "anim": bool(Extras.field(d, "_isAnimating", default=False)),
                "phase2": bool(Extras.field(d, "_inSecondPhase", default=False))}

    def landing_threat(self, v: View, bp: Vec3, bv: Vec3, ws: dict) -> Optional[Threat]:
        """Predicted landing point of a flying whale as a static threat (radius = explosion + margin)."""
        airborne = ws["flying"] or (bp[1] - v.feet[1] > 3.0 and bv[1] < 1.0)
        if not airborne or hdist(bp, v.pos) > 30.0:
            return None
        g = GRAVITY + 28.0                                   # BowheadWhale._addedFlyingGravity
        h = max(0.0, bp[1] - v.feet[1])
        disc = bv[1] * bv[1] + 2 * g * h
        t_land = (bv[1] + math.sqrt(disc)) / g if disc >= 0 else 0.0
        t_land = max(0.0, min(2.0, t_land))
        homing = hdist(bp, v.pos) / max(24.0, math.hypot(bv[0], bv[2]))      # it keeps homing on us at ~24 m/s
        t = min(t_land, homing)
        land = (bp[0] + bv[0] * t, v.feet[1], bp[2] + bv[2] * t)
        return Threat(land, (0.0, 0.0, 0.0), r=self.explosion_r + 1.0, ballistic=False, kind="landing")

    def threats(self, v: View, boss: dict) -> List[Threat]:
        bp, bv = target_point(boss), self.ctx.velocity(boss)
        ths = [Threat(bp, bv, r=2.5, ballistic=True, kind="body")]
        lt = self.landing_threat(v, bp, bv, self.whale_state())
        if lt is not None:
            ths.append(lt)
        return ths

    def tactics(self, v: View, boss: dict) -> None:
        ws = self.whale_state()
        self.whale_move(v, boss, ws)                         # movement and aim_track are independent inputs: move every tick, shoot every tick
        self.shoot(v, boss, fire=not ws["anim"])

    def meal_move(self, v: View, boss: dict) -> None:
        self.whale_move(v, boss, self.whale_state())

    def flight_step(self, v: View, boss: dict) -> bool:
        """Whale airborne: run along the heading with the longest dry run-out that is still roughly AWAY from its xz position (camera never turned: camera-relative
        WASD + Shift; ADS is released by hip_now).  Picks among 16 headings: run-out length (grid, clearance >= 0.9, capped 18 m) + 10*cos(angle to 'directly away'),
        minus a penalty for ending east of x -1458 (shore).  False when the grid is not available (caller falls back to the kite)."""
        if self.grid is None:
            return False
        try:
            D = nav.clearance_map(self.grid)
            bp = target_point(boss)
            away = math.degrees(math.atan2(v.pos[0] - bp[0], v.pos[2] - bp[2])) % 360.0
            best = None
            bounded = hdist(v.pos, EAST_ARENA) <= PLAIN_R + 4.0 and v.pos[2] <= PLAIN_MAX_Z + 3.0
            for k in range(16):
                h = k * 22.5
                run = nav._march(self.grid, D, v.pos[0], v.pos[2], h, 18.0, min_clear=0.9)
                if bounded:                                   # never run out of the plain: N = lava river with PHANTOM grid cells (x -1480..-1465, z 280..290), SE river, east shore
                    for m_ in range(1, int(run) + 1):
                        px_, pz_ = v.pos[0] + math.sin(math.radians(h)) * m_, v.pos[2] + math.cos(math.radians(h)) * m_
                        if pz_ > PLAIN_MAX_Z or hdist((px_, 0.0, pz_), EAST_ARENA) > PLAIN_R:
                            run = float(m_ - 1)
                            break
                diff = abs((h - away + 180.0) % 360.0 - 180.0)
                ex = v.pos[0] + math.sin(math.radians(h)) * run
                sc = min(run, 16.0) + 10.0 * math.cos(math.radians(diff)) - (14.0 if run < 5.0 else 0.0) - 0.8 * max(0.0, ex + 1458.0)
                if best is None or sc > best[0]:
                    best = (sc, h, run)
            if best is None or best[2] < 1.5:
                return False
            keys = nav.keys_for_heading(best[1], v.yaw, True, t=time.time())
            nav._kite_state(self.gc).keys.set(keys)
            self.notes_flight = (round(best[1]), round(best[2], 1))
            return True
        except Exception as e:                       # noqa: BLE001
            log.warning("flight_step: %s", e)
            return False

    _pit_ref: Optional[Tuple[float, float, float]] = None
    pit_escapes = 0

    def pit_escape(self, v: View) -> bool:
        """East of x PIT_X on the base plain is the rough rock pit / reef (b1: stood still there 4 times, hp 16): walk back west toward the plain centre
        (camera-relative WASD, camera never turned) and jump when no progress for 0.5 s.  True while it takes over the movement."""
        if v.pos[0] <= PIT_X or hdist(v.pos, EAST_ARENA) > 30.0 or not (240.0 < v.pos[2] < 285.0):
            self._pit_ref = None
            return False
        h = math.degrees(math.atan2(EAST_ARENA[0] - v.pos[0], EAST_ARENA[2] - v.pos[2])) % 360.0
        keys = nav.keys_for_heading(h, v.yaw, not (v.weapon or {}).get("is_ads"), t=time.time())
        ref = self._pit_ref
        if ref is None or hdist(v.pos, (ref[1], 0.0, ref[2])) > 0.4:
            self._pit_ref = (v.t, v.pos[0], v.pos[2])
        elif v.t - ref[0] > 0.5:
            keys = set(keys) | {"space"}                  # low rock / hole edge: hop
            self.notes.append("pit_stuck@%.0f" % (v.t - self.t0_game))
        nav._kite_state(self.gc).keys.set(keys)
        self.pit_escapes += 1
        return True

    def whale_move(self, v: View, boss: dict, ws: dict) -> None:
        ctx = self.ctx
        bp0 = target_point(boss)
        in_flight = ws["flying"] or (bp0[1] - v.feet[1] > 3.5 and ctx.velocity(boss)[1] > -2.0 and not self.boss_immortal(v))
        if self.mutated and self.pit_escape(v):
            return
        if self.mutated and v.projectiles and not in_flight and self.dodge_projectiles(v, types=(2,), horizon=0.9, r=2.2):
            return
        if self.kiting():
            lt = self.landing_threat(v, target_point(boss), ctx.velocity(boss), ws)
            bp_ = target_point(boss)
            close = hdist(v.pos, bp_) < self.HIP_CLOSE or self.boss_immortal(v)
            rng, spr = None, (True if close else False)
            self.hip_now = close
            if close:
                ctx.ads_hold(v, False)
            airborne = ws["flying"] or (bp_[1] - v.feet[1] > 3.5 and ctx.velocity(boss)[1] > -2.0 and not self.boss_immortal(v))
            if self.flight_dodge and airborne and not ws["anim"] and self.flight_step(v, boss):
                self.hip_now = True
                self.flight_runs = getattr(self, "flight_runs", 0) + 1
                return
            if self.flight_dodge and airborne and not ws["anim"]:
                # FLIGHT DODGE (whale_flight_sim.py): in flight its horizontal speed is 28 m/s * cos(elevation) = SLOW while it is high (apex 56 m
                # phase 1 / 12 m phase 2) and it only re-targets the player's CURRENT position, so sprinting away for the WHOLE flight
                # (2.4 s phase 1 / 1.2 s phase 2) ends 6-11 m from the landing point (> explosion r 4.5).  A last-moment sidestep does not work.
                rng, spr = (30.0, 60.0), True
                self.hip_now = True
                self.flight_runs = getattr(self, "flight_runs", 0) + 1
            elif self.mutated and ws["phase2"]:
                # PHASE 2 (live a4: 3 chained fly attacks = 3 x 40 hp in 3.4 s killed us): the whale homes at 18 m/s for only ~0.8 s of fall
                # (reach ~14 m, vs 48 m in phase 1), so a landing is dodged by being >= ~11 m away at take-off and sprinting away.
                bd_ = hdist(v.pos, target_point(boss))
                rng = self.phase2_range
                if ws["flying"] or bd_ < self.phase2_range[0] + 3.0:
                    spr = True
                    self.hip_now = True
            extra = ([(lt.pos, lt.r)] if lt is not None else [])
            if self.mutated and hdist(v.pos, EAST_ARENA) < 40.0:
                extra += EAST_SHORE_WALL                              # a5/a6 died pinned against the east shore (x > -1452): keep west of it
            if hdist(v.pos, EAST_ARENA) < 45.0:
                extra += NORTH_SHORE_WALL                             # the north shallows / lava-river mouth (z > 280) is a trap too
            self.kite(v, boss, extra=extra, rng=rng, sprint=spr, dodge=(False if airborne else None))
        else:
            # a landing point nearby: static threat -> evasion has no direction from velocity, so it pushes straight away
            self.steer(v, boss, lo=self.band[0], hi=self.band[1], strafe=True)


class MutatedWhaleFight(WhaleFight):
    def start(self, v: View, boss: dict) -> None:
        super().start(v, boss)
        c, sz, src = locate_box(self.gc, "MainLavaCollider", lava_box_center(), LAVA_BOX["size"])
        self.ctx.forbidden.append((c, sz))              # never walk into the crater lava
        log.info("mutated whale: lava box (%s) %s", src, tuple(round(x) for x in c))

    key = "mutated_whale"
    label = "Mutated Bowhead Whale"
    tokens = ("mutatedbowheadwhale", "mutated")
    limit_s = 300.0
    aim_radius = 2.6
    trophy_tokens = ("fin", "whale")
    band = (13.0, 45.0)
    use_projectiles = True
    explosion_r = 4.5
    mutated = True
    win_hp_frac = 0.02
    dodge_hops = False              # (tested a7: no clear gain)
    flight_dodge = False            # EXPERIMENTAL (a6-a10: run-away-from-the-whale flight_step + hip-fire sprint): not better than the plain kite + phase-2 band (a5) on the 12 m wide plain, a9/a10 died
    # Island 5 geometry (nav 0.25 m grid): the volcano rim / ledges have NO arena larger than r ~2.8 m and the whale reaches us within ~6-9 s of the
    # drop wherever we are (initial flight homes at 28 m/s) -> fight where we stand, kiting on the whole connected grid (lava = cost) instead of
    # inside a find_arena disc.  (Untested live: needs the crater route.)
    long_range = False
    kite_range = (13.0, 40.0)       # was 6: the Mutated body is bigger than the mini's (collider r 2.4-3.2 m); wide arena r 27
    HIP_CLOSE = 16.0
    arena_min = 4.5
    arena_cap = 12.0
    arena_search = 30.0
    phase2_range = (12.0, 45.0)


class MiniBossFight(BossFight):
    """Generic mini boss (Tuna, Blue/Goblin Shark, Old Pike, Sunfish...): AttackingFish lunges -> range + dodge."""
    key = "mini_boss"
    label = "Mini boss"
    limit_s = 180.0
    aim_radius = 0.8
    prefer = "ranged"
    allow_melee = True
    band = (5.0, 30.0)
    evade_horizon = 0.5
    evade_margin = 1.0
    trophy_tokens = ()

    def __init__(self, gc, tokens: Sequence[str] = (), **kw):
        super().__init__(gc, **kw)
        self.tokens = tuple(_norm_name(t) for t in tokens)

    def matches(self, c: Optional[dict]) -> bool:
        if not c or str(c.get("boss_type")) not in ("Mini", "Boss"):
            return False
        return (not self.tokens) or any(t in _norm_name(c.get("type")) for t in self.tokens)

    def threats(self, v: View, boss: dict) -> List[Threat]:
        return [Threat(target_point(boss), self.ctx.velocity(boss), r=1.2)]

    def tactics(self, v: View, boss: dict) -> None:
        if self.ctx.prof.kind in ("melee", "fist"):
            self.ctx.melee_step(v, boss, self.ctx.prof, radius=0.8, approach=True)
            return
        if self.kiting():
            self.kite(v, boss)
        else:
            self.steer(v, boss, lo=4.0, hi=self.band[1])
        self.shoot(v, boss)

    use_kite = True                 # AttackingFish lunges (Tuna, sharks): nav.kite_step band + nav.dodge_line on every launch
    dodge_hops = True
    kite_range = (6.0, 14.0)
    arena_cap = 20.0
    arena_min = 8.0

    def confirm_win(self):
        # mini bosses leave a corpse (creature, dead) -> same check as the base class; trophy tokens empty
        return super().confirm_win()

    def collect_loot(self, v):
        """The corpse is handled by the caller (Tuna -> Albatross zone, Whale -> lava).  Only the MEAT chunks it drops are taken:
        one is eaten when hurt (boss meat restores far more than fish), the others stay in the pockets as food for the next fight."""
        ctx = self.ctx
        try:
            v = ctx.refresh(radius=60, max_creatures=40)
            meats = [c for c in v.creatures if "meat" in _norm_name(c.get("type")) and c.get("dead") and c.get("can_pickup")
                     and not c.get("held_by")]
            meats.sort(key=lambda c: dist(v.pos, target_point(c)))
            weapon_slot = (v.inv or {}).get("cur_slot")
            took = ate = 0
            for m in meats[:3]:
                economy.mark_own(m.get("id"))
                try:
                    self.gc.interact(m["id"], kind="item")
                except GameError:
                    continue
                time.sleep(0.3)
                v = ctx.refresh(radius=30, max_creatures=5)
                if not (v.held and v.held.get("id") == m["id"]):
                    continue
                took += 1
                if v.health < 90 and ate == 0:
                    if economy.eat_held(self.gc, timeout=4.0).get("ok"):
                        ate += 1
                else:
                    pass                                       # stays in the inventory when the next item is picked up / weapon drawn
            if isinstance(weapon_slot, int) and weapon_slot >= 0:
                economy.select_slot(self.gc, weapon_slot)
            ctx.hold_off(ctx.refresh(radius=30, max_creatures=5), 0.5)
            log.info("%s meat: picked %d, ate %d", self.key, took, ate)
        except (GameError, Abort) as e:
            log.warning("%s meat pickup: %s", self.key, e)
        return None


# ------------------------------------------------------------------------------------------------ public routines
def fight_spider_crab(gc: GameClient, **kw) -> dict:
    return SpiderCrabFight(gc, **kw).run()


def fight_giant_piranha(gc: GameClient, **kw) -> dict:
    return GiantPiranhaFight(gc, **kw).run()


def _drop_held_inland(gc: GameClient, *, back: bool = True) -> dict:
    """Drop the held item on flat dry ground (centre of the nearest open arena, found with nav.find_arena) instead of at the
    water's edge (a dropped pistol sank at the stand), mark it as ours (economy.mark_own: the sea guard must allow the pickup)
    and walk back.  Returns {ok, item_id, pos}."""
    s0 = gc.state(creatures=False, npcs=False, items=False)
    here = s0["player"]["pos"]
    spot = None
    try:
        grid = nav.get_grid(gc)
        a = nav.find_arena(grid, here, radius_min=3.0, max_dist=14.0)
        if a.get("center"):
            spot = a["center"]
    except Exception as e:                                  # noqa: BLE001
        log.warning("drop inland: no arena (%s) -> dropping here", e)
    if spot is not None and math.hypot(spot[0] - here[0], spot[2] - here[2]) > 1.5:
        nav.nav_go_to(gc, (spot[0], spot[1] + 0.9, spot[2]), tol=1.5, timeout=25.0)
    held_name = ((gc.state(creatures=False, npcs=False, items=False)["player"].get("held") or {}).get("name"))
    r = economy.drop_held(gc)
    out = {"ok": bool(r.get("ok")), "item_id": None, "pos": None}
    time.sleep(0.4)
    p = gc.state(creatures=False, npcs=False, items=False)["player"]["pos"]
    st = gc.state(radius=6, max_creatures=1, npcs=False, items=True, item_radius=6)
    cands = [it for it in st.get("items", []) if held_name and _norm_name(it.get("name")) == _norm_name(held_name)]
    if cands:
        it = min(cands, key=lambda i: dist(p, v3(i["pos"])))
        economy.mark_own(it.get("id"))
        out.update(item_id=it.get("id"), pos=it.get("pos"))
    if back and spot is not None:
        nav.nav_go_to(gc, (here[0], here[1] + 0.2, here[2]), tol=1.5, timeout=25.0)
    return out


def prep_piranha_gear(gc: GameClient, *, leeches: int = 1) -> dict:
    """Gear for the Giant Piranha (Island 2 inventory = 4 slots): hold the Shotgun, DROP the Pistol on dry ground nearby (marked
    as ours so the sea guard lets restore_piranha_gear pick it up even if it rolls into the water) so that a slot is free for
    pocket food, and stash `leeches` dead Leeches from the spawner pool nearby by out-of-reach interact.
    Returns {ok, shotgun, pistol_dropped, pistol_id, leeches}."""
    out = {"ok": False, "shotgun": False, "pistol_dropped": False, "pistol_id": None, "leeches": 0}
    out["shotgun"] = bool(economy.hold_item(gc, "Shotgun").get("ok"))
    if not out["shotgun"]:                                  # no Shotgun: never drop the Pistol (it was the only gun left, seen live)
        economy.hold_item(gc, "Pistol")
        return out
    try:
        if economy.hold_item(gc, "Pistol").get("ok"):
            d = _drop_held_inland(gc)
            out["pistol_dropped"] = bool(d.get("ok"))
            out["pistol_id"] = d.get("item_id")
    except GameError as e:
        log.warning("prep_piranha_gear: pistol drop: %s", e)
    out["shotgun"] = bool(economy.hold_item(gc, "Shotgun").get("ok")) or out["shotgun"]
    for _ in range(leeches):
        s = gc.state(radius=40, max_creatures=30, npcs=False, items=False)
        lee = [c for c in s.get("creatures", []) if c.get("type") == "Leech" and c.get("dead") and c.get("can_pickup") and not c.get("held_by")]
        if not lee:
            break
        try:
            gc.interact(lee[0]["id"], kind="item")              # out-of-reach interact (RULES movement/reach exception): no walking
            time.sleep(0.4)
            h = (gc.state(creatures=False, npcs=False, items=False).get("player") or {}).get("held") or {}
            if h.get("id") == lee[0]["id"]:
                out["leeches"] += 1
        except GameError as e:
            log.warning("prep_piranha_gear: leech: %s", e)
    if out["pistol_dropped"] or out["leeches"]:
        economy.hold_item(gc, "Shotgun")
    out["ok"] = out["shotgun"]
    return out


def restore_piranha_gear(gc: GameClient) -> dict:
    """After the fight: pick the dropped Pistol up again (hold_item searches the ground within 60 m)."""
    r = economy.hold_item(gc, "Pistol")
    return {"ok": bool(r.get("ok")), "reason": r.get("reason")}


def fight_pufferfish(gc: GameClient, **kw) -> dict:
    return PufferfishFight(gc, **kw).run()


def fight_mini_boss(gc: GameClient, tokens: Sequence[str] = (), **kw) -> dict:
    return MiniBossFight(gc, tokens, **kw).run()


def fight_bowhead_whale(gc: GameClient, **kw) -> dict:
    """Mini whale (Fish Bucket).  The corpse is NOT consumed: afterwards call trigger_and_fight_mutated_whale()."""
    kw.setdefault("pickup_trophy", False)
    return WhaleFight(gc, **kw).run()


def find_creature_by_type(v: View, tokens: Sequence[str], *, dead: Optional[bool] = None) -> Optional[dict]:
    toks = [_norm_name(t) for t in tokens]
    best = None
    for c in v.creatures:
        n = _norm_name(c.get("type"))
        if not any(t in n for t in toks):
            continue
        if dead is not None and bool(c.get("dead")) != dead:
            continue
        if best is None or (c.get("dist") or 0) < (best.get("dist") or 0):
            best = c
    return best


# ------------------------------------------------------------------------------------------------ Albatross: place the Tuna
def locate_box(gc: GameClient, name: str, default_center: Vec3, default_size: Vec3) -> Tuple[Vec3, Vec3, str]:
    """World AABB (center, size) of the trigger collider of the GameObject called `name` (mod `find colliders:true`);
    falls back to the constants from the asset dump.  Returns (center, size, 'live'|'default')."""
    try:
        r = gc.find(name=name, max=5, colliders=True)
        for o in r.get("results") or []:
            for c in o.get("colliders") or []:
                if c.get("is_trigger") and c.get("bounds_center") and c.get("bounds_size"):
                    return v3(c["bounds_center"]), v3(c["bounds_size"]), "live"
    except GameError as e:
        log.warning("find %s failed: %s", name, e)
    return default_center, default_size, "default"


def place_tuna_in_albatross_zone(gc: GameClient, ctx: Optional[Ctx] = None, *, tries: int = 3, spawn_wait: float = 9.0) -> dict:
    """Carry the dead Tuna into the AlbatrossSpawner box and drop it (NOT held) until the Albatross spawns
    (zone counter: > 100 server ticks with the item inside, AlbatrossSpawner.cs).  Returns {ok, reason, boss_spawned}."""
    ctx = ctx or Ctx(gc, name="albatross-bait")
    center, zsize, src = locate_box(gc, "AlbatrossSpawner", ALBATROSS_ZONE["center"], ALBATROSS_ZONE["size"])
    log.info("albatross zone (%s): center %s size %s", src, tuple(round(c, 1) for c in center), tuple(round(c, 1) for c in zsize))
    last = "no attempt"
    for attempt in range(tries):
        v = ctx.refresh(radius=300, max_creatures=60)
        if v.boss:
            return {"ok": True, "reason": "boss already present", "boss_spawned": True}
        held_tuna = bool(v.held and "tuna" in _norm_name(v.held.get("name") or v.held.get("type")))
        if not held_tuna:                                          # stowed in a pocket slot (birds cannot take it from there)?
            pocket = [sl for sl, it in v.inventory_slots() if "tuna" in _norm_name(it.get("name") or it.get("type"))]
            if pocket and economy.select_slot(gc, pocket[0]).get("ok"):
                held_tuna = True
                log.info("albatross: took the Tuna out of pocket slot %s", pocket[0])
        if not held_tuna:
            tuna = find_creature_by_type(v, ("tuna",), dead=True)
            if tuna is None:
                return {"ok": False, "reason": "no dead Tuna found (kill the Tuna first)", "boss_spawned": False}
            economy.mark_own(tuna.get("id"))                       # our catch: the sea guard must not refuse it
            r = grab_item(ctx, dict(tuna, name=tuna.get("type")))
            if not r.get("ok"):
                last = "pickup failed: %s" % r.get("reason")
                continue
        # stand inside the box (falls to the ground), drop gently
        r = travel.go_to(gc, (center[0], center[1] + zsize[1] / 2 + 0.5, center[2]), tol=3.0)
        if not r.get("ok"):
            last = "cannot reach zone: %s" % r.get("reason")
            continue
        time.sleep(0.2)
        economy.mark_own((gc.state(creatures=False, npcs=False, items=False)["player"].get("held") or {}).get("id"))   # may sink: ours
        d = economy.drop_held(gc)
        if not d.get("ok"):
            last = "drop failed: %s" % d.get("reason")
            continue
        # never hold it again (holding resets the counter); the hands are empty now: draw the gun before the bird arrives
        v = ctx.refresh(radius=300, max_creatures=60)
        try:
            ctx.ensure_weapon(v, prefer="ranged", distance=20.0, allow_melee=False, fast=True)
        except (GameError, Abort) as e:
            log.warning("albatross: re-equip after the drop failed: %s", e)
        end = time.time() + spawn_wait
        while time.time() < end:
            v = ctx.refresh(radius=300, max_creatures=60)
            if v.boss:
                return {"ok": True, "reason": "albatross spawned", "boss_spawned": True, "attempt": attempt + 1}
            time.sleep(0.4)
        # not spawned: is the Tuna still in the box?
        t = find_creature_by_type(v, ("tuna",), dead=True)
        last = "no spawn; tuna at %s" % (t.get("pos") if t else None)
        log.warning("albatross did not spawn (attempt %d): %s", attempt + 1, last)
    return {"ok": False, "reason": last, "boss_spawned": False}


def recover_tuna(gc: GameClient, ctx: Optional[Ctx] = None, *, timeout: float = 60.0, stow: bool = True) -> dict:
    """Get the dead Tuna (Albatross food) into our own hands / pocket, wherever it is.  Seagulls (BirdManager.LookForFood: any dead,
    interactable item with a clear line, about every 20 s) pick a Tuna lying around up and CARRY it at ~20 m height until the bird dies;
    a carried item is not saved, so a clone / reload loses it.  Cases:
      * already held / in a pocket            -> ok (stowed in a pocket slot when `stow`: held or pocketed items are never stolen)
      * lying around                          -> out-of-reach `interact` (reach exception; the Tuna is our kill: mark_own)
      * carried by a Seagull (Tuna y > 8 m above the water and an alive Seagull within 3 m of it)
                                              -> shoot the carrier with the held gun (aim_track, centre of its collider, 1 SMG t6 hit kills
                                                 a 22 hp gull; ~12 shots / 2.5 s measured) until the Tuna falls, then pick it up.
    Returns {ok, reason, where, shots}."""
    ctx = ctx or Ctx(gc, name="tuna-recover")
    t_end = time.time() + timeout
    shots0 = ctx.shots
    where = "?"
    gulls_shot = 0
    try:
        while time.time() < t_end:
            v = ctx.refresh(radius=140, max_creatures=80)
            if v.held and "tuna" in _norm_name(v.held.get("name") or v.held.get("type")):
                where = "hand"
                break
            if any("tuna" in _norm_name(it.get("name") or it.get("type")) for _, it in v.inventory_slots()):
                return {"ok": True, "reason": "ok", "where": "pocket", "shots": ctx.shots - shots0}
            tuna = find_creature_by_type(v, ("tuna",), dead=True)
            if tuna is None:
                return {"ok": False, "reason": "no dead Tuna in range (killed it? seagull flew off?)", "where": "none", "shots": ctx.shots - shots0}
            economy.mark_own(tuna.get("id"))
            wy = float(v.water_height) if v.water_height is not None else -1.0
            tp = target_point(tuna)
            carriers = [c for c in v.creatures if "seagull" in _norm_name(c.get("type")) and not c.get("dead") and dist(target_point(c), tp) < 3.0]
            if tp[1] > wy + 8.0 and carriers:
                carrier = min(carriers, key=lambda c: dist(target_point(c), tp))
                if ctx.prof is None or not ctx.prof.ranged or not (v.held and v.weapon):
                    ctx.ensure_weapon(v, prefer="ranged", distance=20.0, allow_melee=False, fast=True)
                    continue
                if ctx.service_weapon(v) or ctx.weapon_busy(v):
                    ctx.eyes_on(v, carrier)
                    time.sleep(0.05)
                    continue
                if ctx.track(v, carrier, point="bounds_center", fire=True, max_err=1.0, duration=3.0, settle_frames=1):
                    gulls_shot += 1
                time.sleep(0.03)
                continue
            ctx.stop_track()
            ctx.release()
            try:
                gc.interact(tuna["id"], kind="item")           # reach exception: pick up from where we stand
            except GameError as e:
                log.warning("recover_tuna: interact failed: %s", e)
                time.sleep(0.3)
                continue
            time.sleep(0.5)
            v = ctx.refresh(radius=40, max_creatures=10)
            if v.held and "tuna" in _norm_name(v.held.get("name") or v.held.get("type")):
                where = "hand"
                break
        else:
            return {"ok": False, "reason": "timeout", "where": where, "shots": ctx.shots - shots0}
        if stow:                                              # select the weapon slot: the held creature moves into a free pocket slot
            v = ctx.refresh(radius=40, max_creatures=10)
            slot = next((sl for sl, it in v.inventory_slots() if it.get("is_weapon") or (it.get("name") or "") in ("Smg", "Pistol", "Shotgun")), None)
            if slot is not None and economy.select_slot(gc, slot).get("ok"):
                v = ctx.refresh(radius=40, max_creatures=10)
                if any("tuna" in _norm_name(it.get("name") or it.get("type")) for _, it in v.inventory_slots()):
                    where = "pocket"
        return {"ok": True, "reason": "ok", "where": where, "shots": ctx.shots - shots0, "gull_ticks": gulls_shot}
    finally:
        try:
            ctx.stop_track()
        except GameError as e:
            log.warning("recover_tuna: aim_stop: %s", e)
        ctx.release()


def fight_albatross(gc: GameClient, *, place_tuna: bool = True, **kw) -> dict:
    """Albatross boss.  Preconditions: Professional Boss Lure used, Tuna caught + killed (fight_mini_boss(['tuna']))
    and lying around / in the hands.  Places the Tuna in the spawner box (unless the boss already exists), then fights."""
    fight = AlbatrossFight(gc, **kw)
    ctx = fight.ctx
    if place_tuna:
        v = ctx.refresh(radius=300, max_creatures=60)
        if not v.boss:
            fight.prepare_weapons(v)         # equip first: the bird arrives within seconds of the spawn
            rt = recover_tuna(gc, ctx, stow=False)
            if not rt.get("ok"):
                return {"boss": fight.key, "won": False, "reason": "recover_tuna: %s" % rt.get("reason"), "time": 0.0}
            p = place_tuna_in_albatross_zone(gc, ctx)
            if not p.get("ok"):
                return {"boss": fight.key, "won": False, "reason": "place_tuna: %s" % p.get("reason"), "time": 0.0}
            fight.top_up = False
    return fight.run()


# ------------------------------------------------------------------------------------------------ Mutated whale: carry to lava
def lava_box_center() -> Vec3:
    c = rot_y(LAVA_BOX["local_center"], LAVA_BOX["yaw"])
    p = LAVA_BOX["pos"]
    return (p[0] + c[0], p[1] + c[1], p[2] + c[2])


def walk_toward(ctx: Ctx, target: Vec3, stop_dist: float, timeout: float = 40.0, sprint: bool = False) -> bool:
    """Greedy walk (jump when stuck) toward `target` on foot.  True when within stop_dist (horizontal)."""
    end = time.time() + timeout
    ref_t, ref_p = time.time(), None
    while time.time() < end:
        v = ctx.refresh(radius=40, max_creatures=8)
        if hdist(v.pos, target) <= stop_dist:
            ctx.pilot.stop()
            return True
        yaw = math.degrees(math.atan2(target[0] - v.pos[0], target[2] - v.pos[2]))
        ctx.gc.look_at(yaw=yaw, pitch=8.0, tolerance=4.0, timeout=0.3, wait=True)
        v = ctx.refresh(radius=40, max_creatures=8)
        ctx.pilot.go(v, target[0] - v.pos[0], target[2] - v.pos[2], sprint=sprint)
        now = time.time()
        if ref_p is None or now - ref_t > 1.0:
            if ref_p is not None and hdist(v.pos, ref_p) < 0.6:
                ctx.gc.tap("space", ms=60, wait=False)
            ref_t, ref_p = now, v.pos
        time.sleep(0.05)
    ctx.pilot.stop()
    return False


def carry_whale_to_lava(gc: GameClient, ctx: Optional[Ctx] = None, *, tries: int = 3, spawn_wait: float = 10.0) -> dict:
    """Pick the dead (mini) Bowhead Whale up, walk to the crater lava box, throw/drop it in (released, not held) so that
    MainLava.OnTriggerEnter fires; success = a Mutated Bowhead Whale boss appears (3 s eruption delay).  UNVERIFIED live."""
    ctx = ctx or Ctx(gc, name="whale-carry")
    center, size, src = locate_box(gc, "MainLavaCollider", lava_box_center(), LAVA_BOX["size"])
    log.info("lava box (%s): center %s size %s", src, tuple(round(c, 1) for c in center), tuple(round(c, 1) for c in size))
    last = "no attempt"
    for attempt in range(tries):
        v = ctx.refresh(radius=400, max_creatures=80)
        if v.boss:
            return {"ok": True, "reason": "boss present", "boss_spawned": True}
        held_whale = bool(v.held and "bowhead" in _norm_name(v.held.get("name") or v.held.get("type")))
        if not held_whale:
            w = find_creature_by_type(v, ("bowheadwhale",), dead=True)
            if w is None:
                return {"ok": False, "reason": "no dead Bowhead Whale found", "boss_spawned": False}
            economy.mark_own(w.get("id"))                          # our kill
            r = grab_item(ctx, dict(w, name=w.get("type")))
            if not r.get("ok"):
                last = "pickup failed: %s" % r.get("reason")
                continue
        # approach the crater on foot: stop ~6 m outside the box edge (the box is the lava trigger: touching it burns)
        route = getattr(nav, "walk_to_crater_rim", None)           # nav v3: sprint+jump route up the volcano (hand-recorded), holding the whale
        if route is not None:
            rr = route(gc)
            ok = bool(rr.get("ok"))
            log.info("walk_to_crater_rim: %s", {k: rr.get(k) for k in ("ok", "reason", "pos", "secs", "hazard_dmg")})
        else:
            ok = walk_toward(ctx, center, stop_dist=max(size[0], size[2]) / 2 + 5.5 - attempt * 1.5, timeout=60.0)
        v = ctx.refresh(radius=60, max_creatures=8)
        if not ok:
            last = "could not walk to the crater (at %s)" % (tuple(round(c) for c in v.pos),)
            continue
        # throw (held whale = heavy: only ~7 m): from the rim (feet above the box top) look at the box centre (downwards), from a ledge slightly above it
        up = 0.0 if v.feet[1] > center[1] + size[1] / 2 - 2.0 else 4.0
        ctx.gc.look_at(target=(center[0], center[1] + up, center[2]), tolerance=1.0, timeout=1.0, wait=True)
        ctx.gc.key_down("q")
        time.sleep(0.6)
        ctx.gc.key_up("q")
        time.sleep(0.4)
        end = time.time() + spawn_wait
        while time.time() < end:
            v = ctx.refresh(radius=400, max_creatures=80)
            if v.boss:
                return {"ok": True, "reason": "mutated whale spawned", "boss_spawned": True, "attempt": attempt + 1}
            time.sleep(0.4)
        w = find_creature_by_type(v, ("bowheadwhale",), dead=True)
        last = "no spawn; whale corpse at %s" % (w.get("pos") if w else None)
        log.warning("mutated whale did not spawn (attempt %d): %s", attempt + 1, last)
    return {"ok": False, "reason": last, "boss_spawned": False}


RIM_EAST = (-1503.75, 41.6, 284.5)       # east rim: 0.1 m outside the lava box, clearance 1.8, front side above the big plain
EAST_ARENA = (-1464.0, 3.1, 265.5)       # base arena r 11.4 (find_arena), reached by the east slope + plain
PIT_X = -1455.5                          # east of this the base plain turns into rough rocks / reef (pit): walk back west
PLAIN_R, PLAIN_MAX_Z = 17.0, 279.0       # flight_step / kite bounds on the base plain (centre EAST_ARENA)
NORTH_SHORE_WALL = [((-1478.0, 0.0, 292.0), 10.0), ((-1468.0, 0.0, 291.0), 10.0), ((-1458.0, 0.0, 290.0), 10.0)] * 2   # repel discs over the N shallows / river mouth (edge ~z 281)
EAST_SHORE_WALL = [((-1438.0, 0.0, 248.0), 16.0), ((-1438.0, 0.0, 258.0), 16.0), ((-1438.0, 0.0, 268.0), 16.0), ((-1438.0, 0.0, 278.0), 16.0)] * 2   # repel discs over the east shore / sea of the base plain
MUT_ARENA = (-1522.75, 2.0, 323.75)     # NW foot of the volcano: arena r 5.7, 28 m / 0 lava from the slide bottom (the slide bottom itself is a < 3 m pocket)
RIM_FLEE_YAW = 295.0
EAST_FLEE_YAW = 105.0            # from RIM_EAST: off the east edge toward (-1490, 17, 281), slides down to the plain (z 278-281 has no lava)            # from the rim stand (-1523.1, 41.9, 296.2): off the west edge, slides to (-1540, 9, 300) in ~4 s (0 damage live)


def pocket_item(gc: GameClient, item_id: int, keep_slot: int) -> bool:
    """Put a HELD item away into a free pocket by selecting another slot (the game stores a held creature in the next free slot)."""
    r = economy.select_slot(gc, keep_slot)
    time.sleep(0.2)
    return bool(r.get("ok"))


def slot_of(v: View, tokens: Sequence[str]) -> Optional[int]:
    for slot, it in v.inventory_slots():
        n = _norm_name(it.get("name") or it.get("type"))
        if any(t in n for t in tokens):
            return slot
    return None


RIM_EAST_WAYPOINTS = [(-1521.0, 40.6, 300.0), (-1517.5, 40.9, 300.75), (-1510.5, 40.4, 301.0), (-1504.0, 41.6, 294.75),
                      (-1503.0, 41.2, 291.75), (-1502.75, 41.4, 285.75), RIM_EAST]      # OUTER rim ring (clearance 2-3 m, outside the lava trigger: the direct A* path burned 20-45 hp)


def walk_rim_east(gc: GameClient, *, timeout: float = 40.0) -> dict:
    """West rim stand -> east rim throw spot RIM_EAST along the OUTER rim ring (7 waypoints, ~34 m, ~8 s).  No whale around yet."""
    t_end = time.time() + timeout
    last = {}
    for i, wp in enumerate(RIM_EAST_WAYPOINTS):
        last = nav.nav_go_to(gc, wp, tol=(0.7 if i == len(RIM_EAST_WAYPOINTS) - 1 else 1.1), timeout=max(5.0, t_end - time.time()), sprint=False,
                             max_hazard_dmg=10, teleport_fallback=False, precise=(i == len(RIM_EAST_WAYPOINTS) - 1))
        if not last.get("ok"):
            break
    gc.release_all()
    return {"ok": bool(last.get("ok")), "reason": last.get("reason"), "pos": last.get("pos")}


def throw_corpse_and_flee(gc: GameClient, ctx: Optional[Ctx] = None, *, weapon_tokens: Sequence[str] = ("smg",), flee_yaw: float = EAST_FLEE_YAW,
                          flee: bool = True, flee_max_s: float = 8.0, flee_y: float = 14.0, spawn_wait: float = 8.0,
                          goto: Optional[Vec3] = EAST_ARENA) -> dict:
    """At the crater rim with the whale corpse in a POCKET and the SMG in the hands: select the corpse, look at the lava box centre, hold Q
    (0.6 s: it lands in MainLava, boss spawns 3 s later), re-select the SMG, then (flee=True) run off the west edge and slide down to
    the foot of the slope before the whale lands on us (it homes at 28 m/s, ~6-9 s after the drop).  Returns timings."""
    ctx = ctx or Ctx(gc, name="whale-throw")
    t0 = time.time()
    v = ctx.refresh(radius=60, max_creatures=8)
    wslot = slot_of(v, ("bowhead",))
    gun = slot_of(v, weapon_tokens)
    res = {"ok": False, "reason": "", "spawned": False}
    if wslot is None and not (v.held and "bowhead" in _norm_name(v.held.get("name") or v.held.get("type"))):
        res["reason"] = "no corpse in the pockets / hands"
        return res
    if wslot is not None:
        economy.select_slot(gc, wslot)
    center = lava_box_center()
    gc.look_at(target=(center[0], center[1], center[2]), tolerance=1.0, timeout=1.5, wait=True)
    gc.key_down("q")
    time.sleep(0.6)
    gc.key_up("q")
    t_throw = time.time()
    res["t_throw"] = round(t_throw - t0, 2)
    try:
        if gun is not None:
            gc.tap(str(gun + 1))
        if flee:
            gc.look_at(yaw=flee_yaw, pitch=12.0, tolerance=3.0, timeout=0.6, wait=True)
            gc.key_down("w")
            gc.key_down("shift")
            end = time.time() + flee_max_s
            while time.time() < end:
                s = gc.state(creatures=False, npcs=False, items=False)
                p = s["player"]
                res["pos"] = [round(x, 1) for x in p["pos"]]
                if p["pos"][1] < flee_y and p.get("grounded"):
                    break
                time.sleep(0.1)
    finally:
        gc.key_up("w")
        gc.key_up("shift")
    res["t_flee_end"] = round(time.time() - t_throw, 2)
    if flee and goto is not None:
        try:
            g = nav.nav_go_to(gc, goto, tol=2.0, timeout=9.0, sprint=True, max_hazard_dmg=60, teleport_fallback=False)
            res["goto"] = {k: g.get(k) for k in ("ok", "reason", "pos")}
        finally:
            gc.release_all()
        res["t_goto_end"] = round(time.time() - t_throw, 2)
    res["ok"] = True
    return res


def run_mutated_whale(gc: GameClient, ctx: Optional[Ctx] = None, *, regen_wait: float = 25.0, arena: Optional[Vec3] = EAST_ARENA, **fight_kw) -> dict:
    """THE final-boss recipe, end to end (live rehearsals a1-a10, see docs/notes.md 'Mutated recipe').
    Preconditions: Island 5, hp 100 / fullness >= 90, SMG in the inventory, the dead Bowhead Whale somewhere reachable (ground / pocket / hands), foods in the pockets.
    1. corpse -> POCKET, SMG in the hands (grab_item + select the SMG slot);  2. crater_route.run (spawn -> west rim stand, ~25 s, skipped when already on the mountain);
    3. walk_rim_east (-> RIM_EAST, ~6 s);  4. regen to hp >= 95 + full SMG magazine;  5. throw_corpse_and_flee (east slope slide + walk to the base arena, ~7 s);
    6. MutatedWhaleFight on the base plain (kite, phase-2 band).  Returns the fight result dict (+ 'prep' with the step results)."""
    from bot import crater_route
    ctx = ctx or Ctx(gc, name="mut-run")
    prep: Dict[str, object] = {}
    v = ctx.refresh(radius=400, max_creatures=80)
    if v.boss:                                                     # already fighting
        return MutatedWhaleFight(gc, top_up=False, ctx=ctx, **fight_kw).run()
    gun = slot_of(v, ("smg", "rifle", "pistol"))
    if slot_of(v, ("bowhead",)) is None:
        held_w = bool(v.held and "bowhead" in _norm_name(v.held.get("name") or v.held.get("type")))
        if not held_w:
            w = find_creature_by_type(v, ("bowheadwhale",), dead=True)
            if w is None:
                return {"boss": "mutated_whale", "won": False, "reason": "no Bowhead corpse", "time": 0.0}
            economy.mark_own(w.get("id"))
            r = grab_item(ctx, dict(w, name=w.get("type")))
            prep["grab"] = bool(r.get("ok"))
            if not r.get("ok"):
                return {"boss": "mutated_whale", "won": False, "reason": "corpse pickup failed: %s" % r.get("reason"), "time": 0.0, "prep": prep}
    if gun is not None:
        economy.select_slot(gc, gun)                               # a held corpse goes into the next free pocket
        time.sleep(0.4)
    v = ctx.refresh()
    prep["slots"] = [(sl, it.get("name")) for sl, it in v.inventory_slots()]
    if v.feet[1] < 30.0:
        r = crater_route.run(gc)
        gc.release_all()
        prep["route"] = {k: r.get(k) for k in ("ok", "reason", "stage", "pos", "secs")}
        if not r.get("ok"):
            return {"boss": "mutated_whale", "won": False, "reason": "crater route: %s" % r.get("reason"), "time": 0.0, "prep": prep}
    v = ctx.refresh()
    if hdist(v.pos, RIM_EAST) > 2.0:
        r = walk_rim_east(gc)
        prep["rim_east"] = r
        if not r.get("ok"):
            return {"boss": "mutated_whale", "won": False, "reason": "rim walk: %s" % r.get("reason"), "time": 0.0, "prep": prep}
    v = ctx.refresh()
    end = time.time() + regen_wait
    while v.health < 95 and time.time() < end and v.fullness >= 50:
        time.sleep(1.0)
        v = ctx.refresh()
    w_ = v.weapon or {}
    if w_.get("ammo") is not None and w_.get("mag_size") and w_["ammo"] < w_["mag_size"]:
        gc.tap("r")
        time.sleep(2.5)
    prep["pre_throw_hp"] = v.health
    th = throw_corpse_and_flee(gc, ctx, goto=arena)
    prep["throw"] = th
    fight = MutatedWhaleFight(gc, top_up=False, ctx=ctx, **fight_kw)
    res = fight.run()
    res["prep"] = prep
    return res


def trigger_and_fight_mutated_whale(gc: GameClient, *, carry: bool = True, **kw) -> dict:
    """Final boss: carry the dead Bowhead Whale into the lava trigger (unless the boss already exists) and fight."""
    fight = MutatedWhaleFight(gc, **kw)
    ctx = fight.ctx
    if carry:
        v = ctx.refresh(radius=400, max_creatures=80)
        if not v.boss:
            fight.prepare_weapons(v)
            ctx.top_up_vitals()
            c = carry_whale_to_lava(gc, ctx)
            if not c.get("ok"):
                return {"boss": fight.key, "won": False, "reason": "carry: %s" % c.get("reason"), "time": 0.0}
            fight.top_up = False
            # the whale erupts from the crater: fight from where we throw is dangerous -> retreat to open ground first
            v = ctx.refresh(radius=100, max_creatures=20)
            ctx.safe.update(v)
    return fight.run()


# ------------------------------------------------------------------------------------------------ hook + fight
BOSS_BAITS = {"spider_crab": "Empty Beer Can", "giant_piranha": "Leech Bait", "pufferfish": "Carrot",
              "tuna": "Professional Boss Lure", "bowhead_whale": "Fish Bucket"}


def _reel_in_watching_boss(gc: GameClient, timeout: float = 20.0) -> bool:
    """Reel the line in (hold LMB) but poll state.boss every ~0.1 s.  False = a boss appeared (stop reeling at once)."""
    t0 = time.time()
    try:
        gc.mouse_button("left", True)
        while time.time() - t0 < timeout:
            time.sleep(0.07)
            s = gc.state(creatures=False, npcs=False, items=False)
            if s.get("boss"):
                return False
            pl = s.get("player") or {}
            rod = pl.get("rod") or {}
            b = rod.get("bait") or {}
            if pl.get("dead") or not rod or float(b.get("line_length") or 99.0) <= 1.3:
                break
    finally:
        gc.mouse_button("left", False)
    return True


ISLAND5_BUCKET_SPOT = ((-1464.0, 3.4, 265.5), 90.0)          # (stand, cast yaw)


def hook_boss(gc: GameClient, bait: str, *, spot=None, tries: int = 4, bite_timeout: float = 45.0) -> dict:
    """Cast with a boss lure until a boss EXISTS (state.boss) and return at once - never reels while a boss is alive.

    (progression.Hooks.hook_boss only looked for the boss after wait_for_bite/reel_in returned: a boss that spawned during
    reel_in escaped the line and killed an unarmed player.)  The state is polled every ~0.1 s, also between casts.  Baits
    that need reeling (state.player.rod.bait.require_reeling) are reeled by click-spamming while submerged.  The caller
    then starts the fight (bosses.fight_*), which equips the weapon itself.  Returns {ok, reason, hooked, casts}."""
    from bot import fishing
    s = gc.state(creatures=False, npcs=False, items=False)
    if s.get("boss"):
        return {"ok": True, "reason": "boss already present", "hooked": True, "casts": 0}
    p = s.get("player") or {}
    if p.get("dead"):
        return {"ok": False, "reason": "player dead", "hooked": False, "casts": 0}
    isl = int((s.get("island") or {}).get("cur") or 0)
    spot = spot or fishing.SPOTS.get(isl)
    if isl == 4 and "bucket" in str(bait).lower().replace(" ", ""):
        # Island 5 Fish Bucket: live 5/5 hooks (two saves) came from THIS stand casting due east (yaw 90, bait lands at (-1440,-1.7,265));
        # the same bait cast SE (yaw 45 from (-1463.5,3,262.8), bait at (-1443,-1.7,283) = lava-river mouth) failed 8 casts in a row.
        spot = fishing.Spot(stand=ISLAND5_BUCKET_SPOT[0], yaw=ISLAND5_BUCKET_SPOT[1], pitch=-20.0, hold=0.9)
    if spot is not None and hdist(v3(p["pos"]), v3(spot.stand)) > 1.5:
        w = nav.nav_go_to(gc, (spot.stand[0], spot.stand[1] + 0.2, spot.stand[2]), tol=1.2, timeout=60.0)       # walk first (RULES)
        if not w.get("ok"):
            log.warning("hook_boss: walking to the spot failed (%s) -> logged stuck-recovery teleport", w.get("reason"))
            r = fishing.teleport_to(gc, spot.stand, spot.yaw)
            if not r.get("ok"):
                return {"ok": False, "reason": "teleport to spot: %s" % r.get("reason"), "hooked": False, "casts": 0}
    r = fishing.ensure_rod(gc)
    if not r.get("ok"):
        return {"ok": False, "reason": "no rod: %s" % r.get("reason"), "hooked": False, "casts": 0}
    r = fishing.ensure_bait(gc, bait)
    if not r.get("ok"):
        return {"ok": False, "reason": "cannot select bait %s: %s" % (bait, r.get("reason")), "hooked": False, "casts": 0}
    pitch = spot.pitch if spot is not None else -20.0
    hold = spot.hold if spot is not None else 0.9
    if spot is not None:
        gc.look_at(yaw=spot.yaw, pitch=pitch, timeout=2.0)
    last = "no cast"
    casts = 0
    for attempt in range(tries):
        c = fishing.cast(gc, pitch=pitch - 6.0 * attempt, hold=hold)
        casts += 1
        s = gc.state(creatures=False, npcs=False, items=False)
        if s.get("boss"):
            return {"ok": True, "reason": "boss hooked", "hooked": True, "casts": casts}
        if not c.get("ok"):
            last = "cast: %s" % c.get("reason")
            if c.get("reason") in ("dead", "paused", "in_menu", "other_players_present", "no_rod_held", "rod_lost"):
                break
            continue
        # fishing.wait_for_bite knows the sink/reel rules of every lure and returns the moment something is hooked; a boss
        # is a hooked item, so this returns at once.  (state.boss is checked right after as well.)
        w = fishing.wait_for_bite(gc, timeout=bite_timeout, reel_mode=None)
        s = gc.state(creatures=False, npcs=False, items=False)
        if s.get("boss") or w.get("ok"):
            return {"ok": True, "reason": "boss hooked", "hooked": True, "casts": casts}
        last = "bite: %s" % w.get("reason")
        if w.get("reason") in ("dead", "paused", "in_menu", "other_players_present", "player_in_water", "rod_lost"):
            break
        if not _reel_in_watching_boss(gc, timeout=20.0):     # a boss appeared while reeling in: stop, fight
            return {"ok": True, "reason": "boss hooked while reeling", "hooked": True, "casts": casts}
    return {"ok": False, "reason": "could not hook with %s (%s)" % (bait, last), "hooked": False, "casts": casts}


def hook_and_fight(gc: GameClient, boss: str, bait: Optional[str] = None, **kw) -> dict:
    """hook_boss() with the boss's lure, then the matching fight routine - no gap in between."""
    key = boss.lower().replace(" ", "_")
    bait = bait or BOSS_BAITS.get(key)
    if bait is None or key not in FIGHTS:
        return {"boss": key, "won": False, "reason": "unknown boss/bait: %s / %s" % (boss, bait)}
    h = hook_boss(gc, bait)
    if not h.get("ok"):
        return {"boss": key, "won": False, "reason": "hook: %s" % h.get("reason"), "hook": h}
    res = FIGHTS[key](gc, **kw)
    res["hook"] = h
    return res


FIGHTS: Dict[str, Callable[..., dict]] = {
    "spider_crab": fight_spider_crab,
    "giant_piranha": fight_giant_piranha,
    "pufferfish": fight_pufferfish,
    "albatross": fight_albatross,
    "bowhead_whale": fight_bowhead_whale,
    "mutated_whale": trigger_and_fight_mutated_whale,
    "tuna": lambda gc, **kw: fight_mini_boss(gc, ("tuna",), **kw),
}


def fight_mutated_whale(gc: GameClient, **kw) -> dict:
    """Fight the (already spawned) Mutated Bowhead Whale from where we stand (use `run_mutated_whale` for the whole sequence)."""
    return MutatedWhaleFight(gc, **kw).run()
