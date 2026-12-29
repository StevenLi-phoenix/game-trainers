"""Static world data for the How to Fish bot (single source of truth for coordinates / ids / quest table).

Everything here is extracted from the Unity scenes (UnityPy, `re/positions.txt`) and docs/notes.md.  Live code should
still resolve *instance ids* at run time through `gc.interactables()` / `state()` (ids change every load); this module
only says WHERE things are and WHAT they are called.

Conventions
  * Island index `idx` is 0-based everywhere (state["island"]["cur"], IslandSpawner._islandIndex); island *number* = idx+1
    (= scene `level<number>`).  `state["island"]["max_unlocked"]` is a 1-based COUNT: island idx is reachable iff
    `max_unlocked - 1 >= idx`.
  * Positions are world coordinates (x, y, z), y up.  Yaw = Unity euler degrees about +Y (0 = +Z, 90 = +X);
    forward vector of yaw `a` is (sin a, 0, cos a).
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from . import vec

Vec3 = Tuple[float, float, float]


# ------------------------------------------------------------------------------------------------------------ islands
@dataclass(frozen=True)
class Island:
    idx: int                 # 0-based index (state island.cur)
    number: int              # 1-based (scene levelN)
    name: str
    centre: Tuple[float, float]       # (x, z) of the placeholder in level0 == IslandSpawner position
    player_spawn: Vec3
    player_spawn_yaw: float
    boat_spawn: Vec3         # where the boat is parked / respawned (the dock)
    boat_spawn_yaw: float
    trigger_radius: float    # IslandSpawner sphere (the island loads when the boat enters it)

    @property
    def scene(self) -> str:
        return "level%d" % self.number


ISLANDS: Dict[int, Island] = {
    0: Island(0, 1, "Lighthouse", (-200.0, 600.0), (-193.1, 0.5, 593.4), 225, (-196.5, -1.0, 614.1), 90, 240.0),
    1: Island(1, 2, "Swamp", (500.0, -100.0), (508.8, 0.6, -104.3), 0, (500.7, 0.0, -117.8), 324, 240.0),
    2: Island(2, 3, "Desert/Kiosk", (125.0, -950.0), (138.6, 1.0, -953.9), 0, (128.2, 0.8, -969.1), 324, 240.0),
    3: Island(3, 4, "Casino/Rocks", (-825.0, -600.0), (-837.3, 10.1, -593.1), 0, (-812.4, 0.8, -616.7), 64, 240.0),
    4: Island(4, 5, "Volcano/Military", (-1500.0, 275.0), (-1468.1, 3.9, 244.5), 218, (-1465.5, 0.8, 228.1), 247, 260.0),
}
N_ISLANDS = 5


def island_of_point(x: float, z: float) -> int:
    """Index of the island whose centre is nearest to (x, z)."""
    return min(ISLANDS, key=lambda i: math.hypot(ISLANDS[i].centre[0] - x, ISLANDS[i].centre[1] - z))


dist2d = vec.hdist      # horizontal (x, z) distance between two 3-vectors
dist3 = vec.dist        # 3-D distance


def bearing_deg(frm, to) -> float:
    """Unity yaw (deg, 0=+Z, 90=+X) from point `frm` to point `to` (uses x and z of 3-vectors)."""
    return math.degrees(math.atan2(to[0] - frm[0], to[2] - frm[2])) % 360.0


def ang_diff(a: float, b: float) -> float:
    """Signed smallest difference a - b in degrees, in (-180, 180]."""
    d = (a - b) % 360.0
    return d - 360.0 if d > 180.0 else d


def forward(yaw_deg: float) -> Tuple[float, float]:
    r = math.radians(yaw_deg)
    return math.sin(r), math.cos(r)


# ------------------------------------------------------------------------------------------------------------ NPCs
@dataclass(frozen=True)
class Npc:
    id: int                   # NPC.ID (state["npcs"][i]["id"])
    name: str                 # GameObject name
    island: int               # island idx
    pos: Vec3                 # NPC transform position (feet)
    yaw: float                # facing
    money: bool = False       # has a "Money" quest => doubles as a sell point
    quest_pos: Optional[Vec3] = None   # QuestInteractable (reward hand) position

    def front(self, dist: float = 1.4) -> Vec3:
        """A standing point in front of the NPC (its face direction), just above its feet.  1.4 m / +0.3 m is the spot
        verified live by the fishing module for the Lighthouse NPC (sell_stand (-201.28, 1.5, 595.35))."""
        fx, fz = forward(self.yaw)
        return (self.pos[0] + fx * dist, self.pos[1] + 0.3, self.pos[2] + fz * dist)

    @property
    def mouth(self) -> Vec3:
        """Approximate ItemMouthPos (Lighthouse NPC verified: (-201.97, 2.66, 595.99) ~ pos + (0.33, 1.46, -0.31))."""
        return (self.pos[0], self.pos[1] + 1.46, self.pos[2])


NPCS: Dict[int, Npc] = {n.id: n for n in [
    Npc(1, "Lighthouse NPC", 0, (-202.3, 1.2, 596.3), 133, True, (-202.1, 1.8, 595.9)),
    Npc(2, "Swamp Daughter NPC", 1, (507.2, -0.9, -96.7), 132, False, (507.1, -0.3, -96.9)),
    # yaw 136 is CORRECT (screenshot: standing at bearing ~324 = behind the chair/NPC back). Do NOT derive the
    # facing from mouth_pos: for this seated NPC ItemMouthPos sits BEHIND the head (bearing 316 from the feet).
    Npc(3, "Swamp NPC", 1, (498.9, 0.0, -100.5), 136, True, (498.6, 0.7, -100.5)),
    Npc(4, "Grillmaster NPC", 2, (136.7, -0.6, -951.7), 249, False, (136.6, 0.0, -951.5)),
    Npc(5, "Kiosk NPC", 2, (118.1, -0.2, -946.0), 120, True, (118.0, 0.3, -946.2)),
    Npc(6, "Pufferfish NPC", 2, (119.5, -0.9, -959.1), 222, False, (119.2, -0.2, -958.9)),
    Npc(7, "Roulette NPC", 3, (-834.2, 8.4, -598.5), 345, False, (-834.0, 9.0, -598.5)),
    Npc(8, "Seagull NPC", 3, (-807.3, 1.0, -596.2), 360, False, (-807.1, 1.5, -596.2)),
    Npc(9, "Slots NPC", 3, (-839.8, 8.4, -593.9), 70, False, (-839.8, 9.0, -594.1)),
    Npc(10, "StoreClerc NPC", 3, (-805.8, 1.0, -590.9), 211, True, (-806.4, 2.1, -591.1)),
    Npc(11, "WeaponSeller NPC", 3, (-836.8, 1.0, -613.8), 321, True, (-836.7, 1.5, -613.7)),
    Npc(12, "Military NPC", 4, (-1475.0, 0.0, 228.1), 340, False, (-1475.5, 1.3, 228.4)),
    Npc(13, "Military NPC 2", 4, (-1474.7, 2.0, 235.8), 72, True, (-1474.3, 2.6, 235.8)),
    Npc(14, "Whale NPC", 4, (-1472.9, 2.1, 242.6), 127, False, (-1473.0, 2.6, 242.5)),
]}
# Grillmaster (id 4) also exists on island 4 at (-816.9, -0.2, -590.2) yaw 179, quest hand (-817.1, 0.3, -590.2).
GRILLMASTER_I4 = Npc(4, "Grillmaster NPC", 3, (-816.9, -0.2, -590.2), 179, False, (-817.1, 0.3, -590.2))

# Walkable approach chains to NPCs the nav grid cannot path to (the grid splits the Island 4 shop deck into tiny components).  Each chain starts on the island's MAIN walkable component (a normal
# nav_go_to target) and every following segment was WALKED LIVE with plain WASD straight lines (no jump needed, no teleport):
# beach (-817,-600) -> ShopDocks y1.0 -> shop deck y1.0 in front of the StoreClerc / Seagull NPC counters.  Remove once nav connects them.
APPROACH_CHAINS: Dict[str, Tuple[Vec3, ...]] = {
    "i4_shop_deck": ((-817.0, 1.4, -600.0), (-813.0, 1.0, -600.0), (-811.2, 1.0, -598.4), (-810.0, 1.0, -596.8), (-808.0, 1.0, -594.8)),
}
NPC_CHAIN: Dict[int, str] = {10: "i4_shop_deck", 8: "i4_shop_deck"}      # NPC id -> chain name

_NPC_ALIASES = {
    "lighthouse": 1, "swamp daughter": 2, "daughter": 2, "swamp": 3, "grillmaster": 4, "grill": 4, "kiosk": 5,
    "pufferfish": 6, "roulette": 7, "seagull": 8, "slots": 9, "storeclerc": 10, "clerk": 10, "store": 10,
    "weaponseller": 11, "weapon": 11, "military": 12, "military 2": 13, "whale": 14,
}


def npc_by(key, island: Optional[int] = None) -> Npc:
    """Look an NPC up by id (int), name substring or alias ('lighthouse', 'whale', ...)."""
    if isinstance(key, Npc):
        return key
    if isinstance(key, int) or (isinstance(key, str) and key.isdigit()):
        n = NPCS[int(key)]
    else:
        k = str(key).strip().lower().replace(" npc", "")
        if k in _NPC_ALIASES:
            n = NPCS[_NPC_ALIASES[k]]
        else:
            hits = [v for v in NPCS.values() if k in v.name.lower()]
            if not hits:
                raise KeyError("unknown NPC %r" % (key,))
            n = hits[0]
    if island is not None and n.id == 4 and island == 3:
        return GRILLMASTER_I4
    return n


# Money NPC to sell at, per island (first = preferred).
SELL_NPCS: Dict[int, List[int]] = {0: [1], 1: [3], 2: [5], 3: [10, 11], 4: [13]}


# ------------------------------------------------------------------------------------------------------------ quests
@dataclass(frozen=True)
class Quest:
    key: str
    npc: int                  # NPC id
    kind: str                 # GiveBait / UnlockBoat / UnlockIsland / UnlockGrill / FinalBoss
    items: Tuple[str, ...]    # accepted item names (compare with norm());  = any dead creature
    total: int                # items needed before the reward hand appears (0 = instant)
    reward: str               # human readable
    island: int               # island idx where it is done


QUESTS: Dict[str, Quest] = {q.key: q for q in [
    Quest("i1_bait", 1, "GiveBait", ("Beer",), 1, "bait EmptyBeerCan", 0),
    Quest("i1_boat", 1, "UnlockBoat", ("Spidercrab Shell",), 1, "boat keys", 0),
    Quest("i2_bait", 2, "GiveBait", ("Leech",), 3, "bait Leech Bait", 1),
    Quest("i2_island", 2, "UnlockIsland", ("Giant Piranha Skeleton",), 1, "MaxIsland=3", 1),
    Quest("i3_bait", 6, "GiveBait", ("Superdwarf Fish", "Seahorse", "Oarfish", "Needlefish", "Dripper", "Bowlfish", "BingBong"),
          1, "bait Carrot", 2),
    Quest("i3_island", 6, "UnlockIsland", ("Pufferfish Fin",), 1, "MaxIsland=4", 2),
    Quest("i3_grill", 4, "UnlockGrill", ("Blue Shark", "Goblin Shark"), 1, "grill (lighter)", 2),
    Quest("i4_island", 8, "UnlockIsland", ("Albatross Head",), 1, "MaxIsland=5", 3),
    Quest("i5_bait", 14, "GiveBait", (), 5, "bait FishBucket (any 5 dead creatures)", 4),
    Quest("i5_final", 14, "FinalBoss", ("Whale Fin",), 0, "FinalBossKilled", 4),
]}

# GameInfo.AllBaits order (sorted by cost; the first 8 entries verified with `inspect GameInfo`, the rest derived from
# BaitInfo._cost: 15, 40, 50, 100, 280, 350, 500, 1200, 5800, 10000).  Player state `inventory.owned_baits[j]` counts the
# bait at AllBaits index j+1; `inventory.cur_bait` is an AllBaits index.
BAIT_ORDER = ["Empty Bait", "Empty Bait", "FishBucket", "Testing", "HotDog", "Leech Bait", "Beginner Lure", "EmptyBeerCan",
              "Standard Lure", "Beginner Boss Lure", "Professional Lure", "Carrot", "Standard Boss Lure", "Coconut",
              "Scientific Lure", "Professional Boss Lure", "Scientific Boss Lure", "Crab Carcass"]


def norm(s: Optional[str]) -> str:
    """Normalise an item/object name for matching: lowercase, drop '(Clone)', '(Purchasable)', '(1)', spaces, punctuation."""
    if s is None:
        return ""
    s = re.sub(r"\(clone\)|\(purchasable\)|\(\d+\)", "", str(s), flags=re.I)
    return re.sub(r"[^a-z0-9]", "", s.lower())


def bait_index(name: str) -> Optional[int]:
    n = norm(name)
    for i, b in enumerate(BAIT_ORDER):
        if norm(b) == n:
            return i
    return None


# ------------------------------------------------------------------------------------------------------------ misc places
ALBATROSS_SPAWNER = (-818.8, 2.9, -607.9)         # island idx 3: leave the Tuna (NOT held) in this ~11x4x9.5 m box
MAIN_LAVA = (-1514.2, 36.6, 288.8)                # island idx 4: drop the dead Bowhead Whale into this trigger
MUTATED_WHALE_SPAWN = (-1514.2, 21.6, 288.8)
FINISH_INTERACTABLE = (-1475.0, 1.2, 223.5)       # EndGameInteractable on the military boat (island idx 4)
GRILLBOX = {2: (136.0, -0.2, -953.7), 3: (-816.3, 0.5, -592.0)}
LEECH_SPAWNERS = [(501.9, 0.8, -106.8), (493.3, 0.8, -98.7), (503.9, 0.5, -97.6)]   # island idx 1 ground spawners
CLAM_SPAWNERS = {0: [(-192.7, 3.0, 596.0), (-200.8, 3.0, 591.8), (-200.2, 3.0, 608.4), (-207.4, 3.0, 593.4)],
                 2: [(126.8, 2.6, -961.2), (115.1, 2.6, -942.4), (138.9, 2.6, -945.9), (114.0, 2.6, -955.7)],
                 3: [(-819.4, 2.6, -589.1), (-816.1, 2.6, -594.9)]}


# Fishing stands per island idx (island 0 = fishing.ISLAND1_SPOT): stand (rigidbody pos), yaw to cast towards open water.
# Chosen from raycast height maps (all four starter islands are tiny islets in a flat -4 m shelf); island 1 UNVERIFIED until fished.
FISH_SPOTS = {
    1: dict(stand=(505.0, 0.7, -101.0), yaw=90.0, pitch=-20.0, hold=0.9),
    2: dict(stand=(140.0, 0.7, -950.0), yaw=90.0, pitch=-22.0, hold=1.0),      # raycast map: flat land x 110..141, shelf to x~150, deep (-4) from x>=153
    # Island 5 (idx 4), from the nav grid + raycasts: SE shore next to the market (money NPC 13 is 7 m west).  Nearest lava cell 16.6 m (W (-1484.5,236) / N (-1463.5,250));
    # yaws 105..195 cast into water that is 2.4 m deep after 12 m and 5-9 m deep at 20-30 m with no lava within 12 m of the line; the shore falls to -1.0 m only 4 m from the stand,
    # so a released fish slides SSE into the sea (radial from the island centre (-1500,275)), away from every lava river.  The old guess (player spawn facing the boat) cast toward the lava coast at z 285 (death ).
    # The shore stand above gave dangerous biters (Anglerfish / Stonefish) 3.5 m of land: released at the rod tip they bit 3 x 20 hp.  The ARENA stand (bosses' Bowhead hook spot, cast yaw 90,
    # bait lands at x -1440) has 11 m of beach (nav-grid heights: 3.1 at the stand, 0.4 at 10 m, water line at ~11.5 m): a dangerous catch is released ON LAND 6+ m away (fishing.FAR_RELEASE_MIN) and shot as it comes.
    4: dict(stand=(-1464.0, 3.4, 265.5), yaw=90.0, pitch=-20.0, hold=0.9),
    # '4s': dict(stand=(-1468.0, 1.3, 234.0), yaw=150.0, pitch=-20.0, hold=0.9),   # the old SE-shore stand next to the market (money NPC 13 7 m west), nearest lava 16.6 m
}


# ------------------------------------------------------------------------------------------------------------ shops
# SHOPS[island_idx][purchasable GameObject name (without '(Purchasable)')] = (category, referenced asset name, position)
#   category: item | bait | slot | motor | radar | bullet | sharp | attach
# The shop shelves of every island are within a few metres of the Money NPC (see SELL_NPCS) -> stand in front of it.
SHOPS = {
    0: {
        'Crab Fishing Rod': ('item', 'Crab Fishing Rod', (-204.9, 4.6, 601.1)),
        'BrassKnuckles': ('item', 'Brass Knuckles', (-204.7, 4.5, 601.5)),
        'Map': ('item', 'Map', (-203.1, 1.8, 595.3)),
        'Radio': ('item', 'Radio', (-204.8, 3.6, 600.6)),
        'Beer': ('item', 'Beer', (-204.6, 4.2, 601.6)),
        'Knife': ('item', 'Knife', (-204.7, 4.3, 601.2)),
        'Hot Dog': ('bait', 'HotDog', (-204.7, 4.8, 601.4)),
        'Sharpness': ('sharp', None, (-204.0, 3.4, 602.4)),
    },
    1: {
        'Radio': ('item', 'Radio', (498.3, 0.0, -102.1)),
        'Brass Knuckles': ('item', 'Brass Knuckles', (498.0, 0.7, -103.6)),
        'Dynamite': ('item', 'Dynamite', (498.2, 0.7, -103.1)),
        'Crab Fishing Rod': ('item', 'Crab Fishing Rod', (498.1, 1.0, -103.0)),
        'Shotgun': ('item', 'Shotgun', (498.0, 0.8, -103.4)),
        'Pistol': ('item', 'Pistol', (498.0, 0.9, -103.6)),
        'Beer': ('item', 'Beer', (497.8, 0.5, -102.0)),
        'Knife': ('item', 'Knife', (498.1, 0.8, -103.2)),
        'Cast Fishing Rod': ('item', 'Fishing Rod', (498.1, 0.4, -104.0)),
        'Map': ('item', 'Map', (498.2, -0.1, -103.5)),
        'Hot Dog': ('bait', 'HotDog', (498.0, 1.1, -103.2)),
        'Amateur Lure': ('bait', 'Beginner Boss Lure', (498.0, 1.3, -103.2)),
        'Homemade Lure': ('bait', 'Beginner Lure', (498.0, 1.2, -103.4)),
        'Slot1': ('slot', None, (498.1, 0.3, -103.4)),
        'Big Motor': ('motor', None, (501.1, -0.1, -97.9)),
        'Better Ammo': ('bullet', None, (498.1, 0.4, -102.6)),
        'Sharpness': ('sharp', None, (498.9, -0.3, -104.6)),
        'Laser Sight': ('attach', 'Laser Sight', (498.0, 0.4, -102.2)),
    },
    2: {
        'Beer': ('item', 'Beer', (118.6, 0.7, -946.8)),
        'Shotgun': ('item', 'Shotgun', (118.4, 1.4, -947.4)),
        'BrassKnuckles': ('item', 'Brass Knuckles', (119.8, 1.5, -945.3)),
        'Pistol': ('item', 'Pistol', (118.3, 1.5, -947.6)),
        'Badball': ('item', 'Badball', (118.6, 0.1, -947.5)),
        'Radio': ('item', 'Radio', (119.7, -0.1, -944.7)),
        'Crab Fishing Rod': ('item', 'Crab Fishing Rod', (117.9, -0.2, -948.4)),
        'Dynamite': ('item', 'Dynamite', (119.6, 1.3, -945.4)),
        'Map': ('item', 'Map', (118.7, -0.1, -946.7)),
        'Disc': ('item', 'Disc', (118.4, 0.6, -947.2)),
        'Smg': ('item', 'Smg', (118.3, 1.1, -947.7)),
        'Knife': ('item', 'Knife', (119.8, 1.1, -945.3)),
        'Cast Fishing Rod': ('item', 'Fishing Rod', (118.5, 0.2, -948.3)),
        'Soap': ('bait', 'Standard Lure', (119.7, 0.5, -945.7)),
        'Homemade Lure': ('bait', 'Beginner Lure', (119.8, 0.1, -945.8)),
        'Hot Dog': ('bait', 'HotDog', (119.7, 0.0, -945.9)),
        'Coconut': ('bait', 'Coconut', (127.4, 5.6, -948.3)),
        'Amateur Lure': ('bait', 'Beginner Boss Lure', (119.9, 0.2, -945.6)),
        'Standard Lure': ('bait', 'Standard Boss Lure', (119.8, 0.5, -945.5)),
        'Slot2': ('slot', None, (119.4, 1.1, -945.6)),
        'Big Motor': ('motor', None, (117.4, 0.1, -951.2)),
        'Boat Radar': ('radar', None, (117.8, 0.1, -950.4)),
        'Better Ammo': ('bullet', None, (116.1, 0.0, -947.2)),
        'Sharpness': ('sharp', None, (115.8, -0.6, -947.6)),
        'RedDotSight': ('attach', 'Red Dot Sight', (117.2, 0.3, -947.8)),
        'Compensator': ('attach', 'Compensator', (117.6, 0.3, -948.0)),
        'Laser Sight': ('attach', 'Laser Sight', (116.9, 0.2, -947.6)),
        'DefaultSight': ('attach', 'Iron Sight', (116.9, -0.4, -948.2)),
        'Extended Mag': ('attach', 'Extended Mag', (116.5, 0.1, -947.4)),
    },
    3: {
        'BrassKnuckles': ('item', 'Brass Knuckles', (-839.4, 2.6, -613.6)),
        'Badball': ('item', 'Badball', (-809.3, 2.2, -592.5)),
        'Radio': ('item', 'Radio', (-807.3, 2.2, -590.7)),
        'Shotgun': ('item', 'Shotgun', (-839.1, 2.1, -614.1)),
        'Dynamite': ('item', 'Dynamite', (-839.8, 2.7, -613.4)),
        'Disc': ('item', 'Disc', (-808.8, 1.9, -592.3)),
        'Pistol': ('item', 'Pistol', (-838.5, 2.1, -615.0)),
        'Smg': ('item', 'Smg', (-838.8, 2.1, -614.6)),
        'Sniperrifle': ('item', 'Sniper Rifle', (-840.1, 2.1, -613.3)),
        'Map': ('item', 'Map', (-809.0, 2.0, -591.9)),
        'Crab Fishing Rod': ('item', 'Crab Fishing Rod', (-806.0, 2.0, -596.2)),
        'Knife': ('item', 'Knife', (-839.2, 2.7, -613.9)),
        'Cast Fishing Rod': ('item', 'Fishing Rod', (-805.0, 2.0, -595.5)),
        'Beer': ('item', 'Beer', (-807.7, 2.2, -590.9)),
        'Hot Dog': ('bait', 'HotDog', (-803.3, 2.0, -593.4)),
        'Soap': ('bait', 'Standard Lure', (-803.5, 2.0, -593.8)),
        'Professional Lure': ('bait', 'Professional Boss Lure', (-804.0, 1.9, -594.4)),
        'Quality Lure': ('bait', 'Professional Lure', (-803.8, 1.9, -594.2)),
        'Homemade Lure': ('bait', 'Beginner Lure', (-803.3, 1.9, -593.6)),
        'Amateur Lure': ('bait', 'Beginner Boss Lure', (-803.2, 1.9, -593.7)),
        'Standard Lure': ('bait', 'Standard Boss Lure', (-803.4, 1.9, -593.9)),
        'Slot3': ('slot', None, (-808.6, 1.9, -591.9)),
        'DualMotors': ('motor', None, (-829.5, 0.8, -586.0)),
        'BigMotor': ('motor', None, (-825.8, 0.7, -586.0)),
        'Boat Radar': ('radar', None, (-828.5, 0.7, -585.0)),
        'Better Ammo': ('bullet', None, (-840.6, 1.5, -611.9)),
        'Sharpness': ('sharp', None, (-837.6, 1.0, -609.7)),
        'Laser Sight': ('attach', 'Laser Sight', (-839.6, 1.5, -610.9)),
        'Extended Mag': ('attach', 'Extended Mag', (-840.3, 1.5, -611.6)),
        'SniperScope': ('attach', 'Sniper Scope', (-839.0, 1.5, -610.2)),
        'DefaultSight': ('attach', 'Iron Sight', (-839.9, 1.5, -611.2)),
        'Suppressor': ('attach', 'Suppressor', (-838.3, 1.5, -609.5)),
        'RedDotSight': ('attach', 'Red Dot Sight', (-839.2, 1.5, -610.5)),
        'Compensator': ('attach', 'Compensator', (-838.5, 1.5, -609.8)),
    },
    4: {
        'BrassKnuckles': ('item', 'Brass Knuckles', (-1470.2, 3.0, 238.0)),
        'Radio': ('item', 'Radio', (-1475.3, 1.9, 238.2)),
        'Dynamite': ('item', 'Dynamite', (-1469.4, 3.3, 239.7)),
        'AssaultRifle': ('item', 'Assault Rifle', (-1469.1, 3.2, 238.9)),
        'Badball': ('item', 'Badball', (-1475.1, 2.0, 239.0)),
        'Pistol': ('item', 'Pistol', (-1470.5, 2.9, 237.2)),
        'CrabFishingRod': ('item', 'Crab Fishing Rod', (-1474.5, 2.3, 239.7)),
        'Smg': ('item', 'Smg', (-1469.9, 3.0, 237.7)),
        'Beer': ('item', 'Beer', (-1475.6, 3.0, 238.7)),
        'Sniperrifle': ('item', 'Sniper Rifle', (-1469.6, 3.3, 238.9)),
        'Map': ('item', 'Map', (-1475.5, 3.5, 238.3)),
        'Knife': ('item', 'Knife', (-1469.9, 3.2, 238.1)),
        'Shotgun': ('item', 'Shotgun', (-1470.7, 2.9, 237.7)),
        'Cast Fishing Rod': ('item', 'Fishing Rod', (-1472.6, 2.2, 241.1)),
        'Rotten Shrimp Lure': ('bait', 'Scientific Lure', (-1473.8, 2.7, 240.4)),
        'Scientific Lure': ('bait', 'Scientific Boss Lure', (-1473.4, 2.7, 240.6)),
        'Soap': ('bait', 'Standard Lure', (-1474.0, 2.1, 239.9)),
        'Professional Lure': ('bait', 'Professional Boss Lure', (-1473.8, 2.1, 240.1)),
        'Hot Dog': ('bait', 'HotDog', (-1474.4, 1.8, 239.6)),
        'Quality Lure': ('bait', 'Professional Lure', (-1473.8, 1.9, 240.3)),
        'Homemade Lure': ('bait', 'Beginner Lure', (-1474.2, 1.9, 239.7)),
        'Amateur Lure': ('bait', 'Beginner Boss Lure', (-1474.3, 2.0, 239.6)),
        'Standard Lure': ('bait', 'Standard Boss Lure', (-1474.0, 1.8, 240.0)),
        'Slot4': ('slot', None, (-1475.5, 3.0, 238.2)),
        'DualMotors': ('motor', None, (-1477.6, 1.8, 234.4)),
        'BigMotor': ('motor', None, (-1476.0, 1.7, 234.2)),
        'Boat Radar': ('radar', None, (-1480.0, 1.7, 233.6)),
        'Better Ammo': ('bullet', None, (-1469.8, 2.1, 240.1)),
        'Sharpness': ('sharp', None, (-1470.4, 2.2, 236.7)),
        'Suppressor': ('attach', 'Suppressor', (-1471.2, 2.0, 237.3)),
        'RedDotSight': ('attach', 'Red Dot Sight', (-1470.7, 2.2, 238.8)),
        'SniperScope': ('attach', 'Sniper Scope', (-1470.9, 2.1, 238.3)),
        'Compensator': ('attach', 'Compensator', (-1471.2, 2.0, 237.9)),
        'Laser Sight': ('attach', 'Laser Sight', (-1470.5, 2.2, 239.2)),
        'DefaultSight': ('attach', 'Iron Sight', (-1469.0, 2.2, 239.8)),
        'Extended Mag': ('attach', 'Extended Mag', (-1470.3, 2.1, 239.7)),
    },
}

# Friendly names accepted by economy.buy() -> object-name fragments of the live Purchasable GameObject (compare with norm()).
# Bait names are the BaitInfo asset names; the shop signs call them differently (Homemade Lure = Beginner Lure ...).
BUY_ALIASES: Dict[str, Tuple[str, ...]] = {
    "fishing rod": ("Cast Fishing Rod",), "cast fishing rod": ("Cast Fishing Rod",), "rod": ("Cast Fishing Rod",),
    "crab fishing rod": ("Crab Fishing Rod", "CrabFishingRod"), "crab rod": ("Crab Fishing Rod", "CrabFishingRod"),
    "beer": ("Beer",), "knife": ("Knife",), "brass knuckles": ("BrassKnuckles", "Brass Knuckles"),
    "pistol": ("Pistol",), "shotgun": ("Shotgun",), "smg": ("Smg",), "sniper": ("Sniperrifle",), "sniper rifle": ("Sniperrifle",),
    "assault rifle": ("AssaultRifle",), "dynamite": ("Dynamite",), "radio": ("Radio",), "map": ("Map",), "badball": ("Badball",),
    "disc": ("Disc", "Frisbee"),
    "hot dog": ("Hot Dog",), "hotdog": ("Hot Dog",),
    "beginner lure": ("Homemade Lure",), "homemade lure": ("Homemade Lure",),
    "beginner boss lure": ("Amateur Lure",), "amateur lure": ("Amateur Lure",),
    "standard lure": ("Soap",), "soap": ("Soap",),
    "standard boss lure": ("Standard Lure",),
    "professional lure": ("Quality Lure",), "quality lure": ("Quality Lure",),
    "professional boss lure": ("Professional Lure",),
    "scientific lure": ("Rotten Shrimp Lure",), "rotten shrimp lure": ("Rotten Shrimp Lure",),
    "scientific boss lure": ("Scientific Lure",),
    "coconut": ("Coconut",),
    "big motor": ("Big Motor", "BigMotor"), "dual motors": ("DualMotors",), "motor": ("Big Motor", "BigMotor", "DualMotors"),
    "boat radar": ("Boat Radar",), "radar": ("Boat Radar",),
    "extra slot": ("Slot",), "slot": ("Slot",),
    "ammo": ("Better Ammo",), "better ammo": ("Better Ammo",), "bullet": ("Better Ammo",),
    "sharpness": ("Sharpness",),
    "extended mag": ("Extended Mag",), "laser sight": ("Laser Sight",), "red dot": ("RedDotSight",), "compensator": ("Compensator",),
    "sniper scope": ("SniperScope",), "suppressor": ("Suppressor",),
}

# Prices ($) from docs/notes.md (informational; live `interactables` carries the real `cost`).
PRICES: Dict[str, int] = {
    "crab fishing rod": 3, "fishing rod": 3, "beer": 12, "hot dog": 1, "beginner lure": 3, "beginner boss lure": 40,
    "standard lure": 15, "standard boss lure": 280, "professional lure": 50, "professional boss lure": 1200,
    "scientific lure": 500, "scientific boss lure": 5800, "coconut": 350, "map": 10, "radio": 10, "disc": 10, "badball": 3,
    "dynamite": 25, "brass knuckles": 24, "knife": 45, "pistol": 50, "shotgun": 150, "smg": 650, "sniper": 3800,
    "assault rifle": 20000, "boat radar": 200, "big motor": 230, "dual motors": 860,
}
SLOT_COSTS = (5, 10, 25, 50, 100)           # extra pockets 1..5
START_SLOTS = 3                              # inventory slots at start (state inventory.extra_slots adds to this)
MAX_BULLET_UPGRADE = {1: 3, 2: 6, 3: 9, 4: 12}   # per island idx (cap of Better Ammo tiers purchasable there)
MAX_SHARPNESS_UPGRADE = {0: 3, 1: 6, 2: 9, 3: 12, 4: 15}


def shop_items(island: int, category: Optional[str] = None) -> Dict[str, tuple]:
    return {k: v for k, v in SHOPS.get(island, {}).items() if category is None or v[0] == category}


def shop_stand(island: int) -> Vec3:
    """A standing point at the island's main shop (in front of its preferred Money NPC)."""
    return NPCS[SELL_NPCS[island][0]].front()
