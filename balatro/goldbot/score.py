"""Scoring helpers on jackdaw objects: exact scores through jackdaw's pipeline (all jokers, the
boss, hand levels) and a fast approximate scorer for draws and lookahead.

Everything here reads only what a player can see: the hand, the deck's composition (never its
order), jokers, levels, the blind.
"""
from __future__ import annotations

import copy
import itertools
import random
from collections import Counter

from jackdaw.engine.rng import PseudoRandom
from jackdaw.engine.scoring import score_hand

SUITS = ("Spades", "Hearts", "Clubs", "Diamonds")
HANDS = ["Flush Five", "Flush House", "Five of a Kind", "Straight Flush", "Four of a Kind", "Full House",
         "Flush", "Straight", "Three of a Kind", "Two Pair", "Pair", "High Card"]


def val(x):
    return getattr(x, "value", x)


# --------------------------------------------------------------------------- card features

def feat(c, smeared: bool = False) -> tuple:
    """(rank, suit, chips, mult, xmult) of a playing card as it would score; rank 0 = Stone, suit 4 = Wild."""
    ck = c.center_key or "c_base"
    ab = c.ability if isinstance(c.ability, dict) else {}
    ed = c.edition if isinstance(c.edition, dict) else {}
    stone = ck == "m_stone"
    chips = (50 if stone else c.base.nominal) + (ab.get("perma_bonus") or 0) + 30 * (ck == "m_bonus") \
        + 50 * bool(ed.get("foil"))
    mult = 4 * (ck == "m_mult") + 10 * bool(ed.get("holo"))
    x = (2.0 if ck == "m_glass" else 1.0) * (1.5 if ed.get("polychrome") else 1.0)
    if ck == "m_lucky":
        mult += 4  # 1 in 5 for +20
    rep = 2 if c.seal == "Red" else 1
    if c.debuff:
        chips, mult, x = 0, 0, 1.0
    if stone:
        return 0, -1, chips * rep, mult * rep, x ** rep
    s = 4 if ck == "m_wild" else SUITS.index(val(c.base.suit))
    if smeared and s < 4:
        s = 0 if s in (0, 2) else 1
    return c.get_id(), s, chips * rep, mult * rep, x ** rep


def _run(ranks: set[int], need: int, shortcut: bool) -> list[int] | None:
    rs = sorted(ranks | ({1} if 14 in ranks else set()))
    best = None
    for i in range(len(rs)):
        run = [rs[i]]
        for r in rs[i + 1:]:
            if r - run[-1] == 1 or (shortcut and r - run[-1] == 2):
                run.append(r)
            elif r != run[-1]:
                break
        if len(run) >= need and (best is None or run[-1] > best[-1]):
            best = run
    return [14 if r == 1 else r for r in best][-need:] if best else None


def classify(cs: list[tuple], ff: bool, sc: bool) -> tuple[str, list[int]]:
    """Hand type and scoring positions of played feature tuples (Four Fingers / Shortcut aware)."""
    need = 4 if ff else 5
    pos = [i for i, c in enumerate(cs) if c[0]]
    cnt = Counter(cs[i][0] for i in pos)
    stones = [i for i, c in enumerate(cs) if not c[0]]
    flush = None
    if len(pos) >= need:
        for s in range(4):
            fc = [i for i in pos if cs[i][1] in (s, 4)]
            if len(fc) >= need:
                flush = fc
                break
    run = _run(set(cnt), need, sc) if len(cnt) >= need else None
    straight = None
    if run:
        straight, used = [], set()
        for i in pos:
            if cs[i][0] in run and cs[i][0] not in used:
                used.add(cs[i][0])
                straight.append(i)
    groups = sorted(cnt.values(), reverse=True) + [0, 0]
    by = lambda k: [i for i in pos if cnt[cs[i][0]] >= k]
    if groups[0] >= 5:
        ht, sco = ("Flush Five" if flush else "Five of a Kind"), pos
    elif groups[0] == 3 and groups[1] >= 2 and flush:
        ht, sco = "Flush House", pos
    elif flush and straight:
        ht, sco = "Straight Flush", sorted(set(flush) | set(straight))
    elif groups[0] == 4:
        ht, sco = "Four of a Kind", by(4)
    elif groups[0] == 3 and groups[1] >= 2:
        ht, sco = "Full House", pos
    elif flush:
        ht, sco = "Flush", flush
    elif straight:
        ht, sco = "Straight", straight
    elif groups[0] == 3:
        ht, sco = "Three of a Kind", by(3)
    elif groups[0] == 2 and groups[1] == 2:
        ht, sco = "Two Pair", by(2)
    elif groups[0] == 2:
        ht, sco = "Pair", by(2)
    else:
        ht = "High Card"
        sco = [max(pos, key=lambda i: cs[i][0])] if pos else []
    return ht, sco + stones


class Ctx:
    """Per-state constants for approximate scoring: levels, rule-changing jokers, joker factor per hand type."""

    def __init__(self, gs: dict, factor: dict[str, float] | None = None):
        names = {j.ability.get("name") for j in gs.get("jokers", []) if not j.debuff}
        self.ff, self.sc = "Four Fingers" in names, "Shortcut" in names
        self.smeared, self.splash = "Smeared Joker" in names, "Splash" in names
        hl = gs["hand_levels"]
        self.lv = {h: (hl.get_state(h).chips, hl.get_state(h).mult) for h in HANDS}
        self.factor = factor or {}
        b = gs.get("blind")
        self.psychic = b is not None and getattr(b, "name", "") == "The Psychic" and not getattr(b, "disabled", False)

    def approx(self, cs: list[tuple]) -> tuple[float, str]:
        ht, sco = classify(cs, self.ff, self.sc)
        if self.splash:
            sco = range(len(cs))
        ch, mu = self.lv[ht]
        x = 1.0
        for i in sco:
            ch += cs[i][2]
            mu += cs[i][3]
            x *= cs[i][4]
        return ch * mu * x * self.factor.get(ht, self.factor.get("*", 1.0)), ht


def subsets(n: int, forced: list[int], psychic: bool):
    sizes = (5,) if psychic and n >= 5 else range(1, 6)
    for k in sizes:
        for sub in itertools.combinations(range(n), k):
            if all(f in sub for f in forced):
                yield sub


def forced_idx(hand) -> list[int]:
    return [i for i, c in enumerate(hand) if isinstance(c.ability, dict) and c.ability.get("forced_selection")]


# --------------------------------------------------------------------------- exact

def score_ctx(gs: dict) -> dict:
    """The derived values jackdaw's play handler puts on game_state before score_hand."""
    cr = gs["current_round"]
    g = dict(gs)
    g.update(hands_left=max(0, cr.get("hands_left", 0) - 1), current_round_hands_played=cr.get("hands_played", 0),
             discards_left=cr.get("discards_left", 0), discards_used=cr.get("discards_used", 0),
             money=gs.get("dollars", 0), deck_cards_remaining=len(gs.get("deck", [])))
    allc = gs.get("deck", []) + gs.get("hand", []) + gs.get("discard_pile", [])
    g["playing_cards_count"] = len(allc)
    g["stone_tally"] = sum(1 for c in allc if c.center_key == "m_stone")
    g["steel_tally"] = sum(1 for c in allc if c.center_key == "m_steel")
    g["enhanced_card_count"] = sum(1 for c in allc if c.center_key not in ("", "c_base", None))
    g["mail_card_id"] = (cr.get("mail_card") or {}).get("id")
    g["idol_card"] = cr.get("idol_card")
    g["ancient_suit"] = (cr.get("ancient_card") or {}).get("suit")
    g["consumable_usage_tarot"] = (gs.get("consumable_usage_total") or {}).get("tarot", 0)
    return g


def exact(gs: dict, hand: list, sub: tuple[int, ...], sctx: dict, jokers=None, blind=None, seed: str = "x") -> tuple[int, str]:
    """Score of playing hand[sub] on copies: nothing in gs changes and no future luck is read."""
    J = copy.deepcopy(gs["jokers"] if jokers is None else jokers)
    H = copy.deepcopy(hand)
    L = copy.deepcopy(gs["hand_levels"])
    B = copy.deepcopy(gs["blind"] if blind is None else blind)
    s = set(sub)
    played = [H[i] for i in sub]
    held = [c for i, c in enumerate(H) if i not in s]
    r = score_hand(played, held, J, L, B, PseudoRandom(seed),
                   probabilities_normal=(gs.get("probabilities") or {}).get("normal", 1), game_state=dict(sctx),
                   back_key=gs.get("selected_back_key"), blind_chips=0)
    return int(r.total), r.hand_type


def best_exact(gs: dict, top: int = 6, seed: str = "x") -> list[tuple[int, tuple[int, ...], str]]:
    """Best plays of the current hand: approx-ranked subsets, the top ones scored exactly. Best first."""
    hand = gs["hand"]
    ctx = Ctx(gs)
    fs = [feat(c, ctx.smeared) for c in hand]
    ranked = []
    seen_types = {}
    for sub in subsets(len(hand), forced_idx(hand), ctx.psychic):
        a, ht = ctx.approx([fs[i] for i in sub])
        ranked.append((a, ht, sub))
    ranked.sort(key=lambda t: -t[0])
    # keep the best few overall plus the best of every hand type (jokers may favour another type)
    pick = ranked[:top]
    for a, ht, sub in ranked:
        if ht not in seen_types:
            seen_types[ht] = sub
            if (a, ht, sub) not in pick:
                pick.append((a, ht, sub))
    sctx = score_ctx(gs)
    out = []
    for a, ht, sub in pick:
        tot, eht = exact(gs, hand, sub, sctx, seed=seed)
        out.append((tot, sub, eht))
    out.sort(key=lambda t: -t[0])
    if out and out[0][0] == 0:  # The Eye / Mouth / Psychic blocked the obvious plays
        for a, ht, sub in ranked[top:top + 30]:
            tot, eht = exact(gs, hand, sub, sctx, seed=seed)
            out.append((tot, sub, eht))
        out.sort(key=lambda t: -t[0])
    return out


def factors(gs: dict, plays: list[tuple[int, tuple, str]]) -> dict[str, float]:
    """exact / approx per hand type from scored plays of the current hand: the jokers' share."""
    ctx = Ctx(gs)
    fs = [feat(c, ctx.smeared) for c in gs["hand"]]
    f: dict[str, float] = {}
    for tot, sub, ht in plays:
        ap, aht = ctx.approx([fs[i] for i in sub])
        if aht == ht and ap > 0 and tot > 0 and ht not in f:
            f[ht] = tot / ap
    vals = sorted(f.values())
    f["*"] = vals[len(vals) // 2] if vals else 1.0
    return f


# --------------------------------------------------------------------------- fast best hand of a card set

def best_approx(fs: list[tuple], ctx: Ctx) -> float:
    """Best approximate score over 1-5 card subsets of up to ~10 cards; brute force on small hands."""
    n = len(fs)
    best = 0.0
    if n <= 8:
        for k in range(1, min(5, n) + 1):
            for sub in itertools.combinations(range(n), k):
                a, _ = ctx.approx([fs[i] for i in sub])
                if a > best:
                    best = a
        return best
    # larger hands: candidate subsets by structure (flush suit, kinds, straights, top cards)
    return best_approx(sorted(fs, key=lambda c: -c[2])[:8], ctx)


def best_approx_fast(fs: list[tuple], ctx: Ctx) -> float:
    """Structured candidates only (much faster than brute force): flush per suit, kinds, straight, top-5."""
    cands = []
    for s in range(4):
        suited = sorted([c for c in fs if c[0] and c[1] in (s, 4)], key=lambda c: -c[2])
        if len(suited) >= (4 if ctx.ff else 5):
            cands.append(suited[:5])
    cnt = Counter(c[0] for c in fs if c[0])
    groups = sorted(((n, r) for r, n in cnt.items() if n >= 2), reverse=True)
    if groups:
        cards = [c for c in fs if c[0] in {r for _, r in groups[:2]}]
        cards.sort(key=lambda c: (-cnt[c[0]], -c[2]))
        cands.append(cards[:5])
        cands.append([c for c in fs if c[0] == groups[0][1]][:5])
    run = _run(set(cnt), 4 if ctx.ff else 5, ctx.sc)
    if run:
        used, st = set(), []
        for c in sorted(fs, key=lambda c: -c[2]):
            if c[0] in run and c[0] not in used:
                used.add(c[0])
                st.append(c)
        cands.append(st)
    top = sorted(fs, key=lambda c: -c[2])
    cands.append(top[:1])
    best = 0.0
    for cs in cands:
        a, _ = ctx.approx(cs)
        best = max(best, a)
    return best


def sample_draws(pool: list[tuple], keep: list[tuple], n_draw: int, k: int, rng: random.Random) -> list[list[tuple]]:
    out = []
    for _ in range(k):
        out.append(keep + (rng.sample(pool, n_draw) if n_draw <= len(pool) else list(pool)))
    return out
