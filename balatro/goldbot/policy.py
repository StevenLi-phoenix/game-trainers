"""goldbot's rule policy: Bot.act(gs, legal) -> one jackdaw Action.

Works on a jackdaw game state, so the same code plays the simulator and the real game (live.py
builds a jackdaw state from the mod's payload). It reads only what a player can see.

Hand play: exact scores (jackdaw's pipeline, all jokers and the boss) for the best candidate plays;
when no play clears and discards remain, a one-step Monte Carlo over the deck's composition decides
what to keep. Shop and packs: every joker is valued by how much it raises a "power" estimate (mean
best exact score over fixed random 8-card draws of the current deck), plus a bonus for future value
(scaling, economy) the power estimate cannot see. An optional advisor (llm.py) may take over shop,
pack and blind choices; it receives the computed option values.
"""
from __future__ import annotations

import copy
import math
import random
from collections import Counter

from jackdaw.engine.actions import (
    CashOut, Discard, NextRound, OpenBooster, PickPackCard, PlayHand, RedeemVoucher, Reroll, SelectBlind,
    SellCard, SkipBlind, SkipPack, SwapJokersLeft, SwapJokersRight, UseConsumable, BuyCard,
)
from jackdaw.engine.blind import Blind
from jackdaw.engine.card_factory import create_joker

from . import score as S
from .score import val

# ----------------------------------------------------------------------------------------- tables

# Future value of a joker beyond what it adds right now (in "power log" units ~ how many x2's it is worth).
SCALING = {
    "j_hologram": 1.2, "j_constellation": 1.3, "j_campfire": 1.2, "j_vampire": 1.0, "j_madness": 1.0,
    "j_lucky_cat": 0.9, "j_obelisk": 1.0, "j_glass": 0.6, "j_throwback": 0.8, "j_hit_the_road": 0.8,
    "j_caino": 1.5, "j_yorick": 1.5, "j_ride_the_bus": 0.7, "j_green_joker": 0.7, "j_supernova": 0.8,
    "j_spare_trousers": 0.8, "j_runner": 0.6, "j_square": 0.6, "j_wee": 0.7, "j_castle": 0.6,
    "j_flash": 0.7, "j_red_card": 0.6, "j_ceremonial": 0.5, "j_fortune_teller": 0.5, "j_trousers": 0.8,
    "j_lucky": 0.0, "j_steel_joker": 0.3, "j_stone": 0.3, "j_erosion": 0.3, "j_hiker": 0.6,
    "j_ramen": 0.4, "j_card_sharp": 0.5, "j_mime": 0.4, "j_dusk": 0.3, "j_hack": 0.3, "j_sock_and_buskin": 0.3,
    "j_blueprint": 1.0, "j_brainstorm": 1.0, "j_dna": 0.6, "j_baron": 0.5, "j_cavendish": 0.3,
    "j_triboulet": 1.0, "j_perkeo": 0.5, "j_chicot": 1.5, "j_canio": 1.2, "j_invisible": 0.6,
    "j_midas_mask": 0.4, "j_vagabond": 0.4, "j_burnt": 0.6, "j_space": 0.5, "j_satellite": 0.2,
    "j_astronomer": 0.3, "j_cartomancer": 0.3, "j_seance": 0.2, "j_riff_raff": 0.3, "j_certificate": 0.2,
    "j_idol": 0.3, "j_ancient": 0.3, "j_bloodstone": 0.3, "j_stencil": 0.3, "j_drivers_license": 0.2,
    "j_mr_bones": 0.6, "j_chaos": 0.2, "j_juggler": 0.2, "j_troubadour": 0.1, "j_merry_andy": 0.2,
    "j_turtle_bean": 0.1, "j_oops": 0.3, "j_8_ball": 0.1, "j_superposition": 0.1, "j_sixth_sense": 0.1,
    "j_shoot_the_moon": 0.2, "j_baseball": 0.4, "j_photograph": 0.0, "j_smiley": 0.0, "j_madness_": 0.0,
}
# Money per round (economy jokers); valued only while there are rounds ahead.
ECONOMY = {
    "j_golden": 4, "j_rocket": 4, "j_cloud_9": 3, "j_to_the_moon": 2, "j_egg": 1, "j_gift": 1.5,
    "j_delayed_grat": 2, "j_business": 2, "j_reserved_parking": 2, "j_faceless": 1.5, "j_mail": 2,
    "j_todo_list": 1.5, "j_trading": 2, "j_ticket": 2, "j_matador": 2, "j_rough_gem": 2.5,
    "j_satellite": 2.5, "j_bull": 0, "j_bootstraps": 0, "j_credit_card": 0, "j_golden_ticket": 2,
}
# Jokers whose whole value is a one-off or a risk the power estimate misjudges.
AVOID = {"j_credit_card", "j_chaos", "j_mr_bones_"}

VOUCHERS = {  # base value (power-log units) of a voucher
    "v_hieroglyph": 1.6, "v_petroglyph": 1.0, "v_grabber": 0.9, "v_nacho_tong": 0.8, "v_wasteful": 0.4,
    "v_recyclomancy": 0.3, "v_overstock_norm": 0.6, "v_overstock_plus": 0.5, "v_clearance_sale": 0.6,
    "v_liquidation": 0.4, "v_reroll_surplus": 0.4, "v_reroll_glut": 0.3, "v_seed_money": 0.5,
    "v_money_tree": 0.4, "v_planet_merchant": 0.3, "v_planet_tycoon": 0.2, "v_telescope": 0.4,
    "v_observatory": 1.0, "v_crystal_ball": 0.2, "v_omen_globe": 0.1, "v_tarot_merchant": 0.1,
    "v_tarot_tycoon": 0.1, "v_paint_brush": 0.6, "v_palette": 0.5, "v_blank": 0.0, "v_antimatter": 1.2,
    "v_magic_trick": 0.0, "v_illusion": 0.1, "v_hone": 0.3, "v_glow_up": 0.4, "v_directors_cut": 0.2,
    "v_retcon": 0.2,
}
PLANET_HAND = {
    "c_pluto": "High Card", "c_mercury": "Pair", "c_uranus": "Two Pair", "c_venus": "Three of a Kind",
    "c_saturn": "Straight", "c_jupiter": "Flush", "c_earth": "Full House", "c_mars": "Four of a Kind",
    "c_neptune": "Straight Flush", "c_planet_x": "Five of a Kind", "c_ceres": "Flush House", "c_eris": "Flush Five",
}
ENHANCE = {"c_magician": "m_lucky", "c_empress": "m_mult", "c_hierophant": "m_bonus", "c_lovers": "m_wild",
           "c_chariot": "m_steel", "c_justice": "m_glass", "c_devil": "m_gold", "c_tower": "m_stone"}
SUIT_TAROT = {"c_star": "Diamonds", "c_moon": "Clubs", "c_sun": "Hearts", "c_world": "Spades"}
TAROT_VALUE = {  # base value when the tarot can be used well
    "c_hermit": 0.5, "c_temperance": 0.3, "c_high_priestess": 0.4, "c_emperor": 0.2, "c_judgement": 0.5,
    "c_wheel_of_fortune": 0.25, "c_hanged_man": 0.35, "c_strength": 0.25, "c_death": 0.3, "c_fool": 0.15,
    "c_magician": 0.2, "c_empress": 0.3, "c_hierophant": 0.25, "c_lovers": 0.2, "c_chariot": 0.35,
    "c_justice": 0.35, "c_devil": 0.25, "c_tower": 0.05, "c_star": 0.2, "c_moon": 0.2, "c_sun": 0.2,
    "c_world": 0.2,
}
SPECTRAL_VALUE = {
    "c_soul": 2.5, "c_black_hole": 1.0, "c_wraith": 0.6, "c_ectoplasm": 0.7, "c_cryptid": 0.3,
    "c_talisman": 0.2, "c_aura": 0.4, "c_deja_vu": 0.25, "c_trance": 0.1, "c_medium": 0.1,
    "c_familiar": 0.2, "c_grim": 0.15, "c_incantation": 0.15, "c_sigil": 0.3, "c_ouija": 0.0,
    "c_immolate": 0.3, "c_ankh": 0.0, "c_hex": 0.0,
}
GOOD_TAGS = {  # value of skipping for this tag (power-log units)
    "tag_negative": 1.3, "tag_polychrome": 0.9, "tag_holo": 0.4, "tag_foil": 0.3, "tag_rare": 1.0,
    "tag_uncommon": 0.5, "tag_investment": 0.8, "tag_economy": 0.5, "tag_double": 0.4, "tag_voucher": 0.6,
    "tag_buffoon": 0.6, "tag_meteor": 0.4, "tag_ethereal": 0.4, "tag_charm": 0.3, "tag_coupon": 0.4,
    "tag_juggle": 0.2, "tag_d_six": 0.2, "tag_top_up": 0.3, "tag_skip": 0.3, "tag_orbital": 0.5,
    "tag_garbage": 0.2, "tag_handy": 0.4, "tag_standard": 0.1, "tag_boss": 0.1,
}
XMULT_KEYS = {
    "j_cavendish", "j_card_sharp", "j_baron", "j_duo", "j_trio", "j_family", "j_order", "j_tribe",
    "j_blackboard", "j_acrobat", "j_loyalty_card", "j_photograph", "j_ancient", "j_triboulet", "j_yorick",
    "j_caino", "j_campfire", "j_hologram", "j_constellation", "j_madness", "j_vampire", "j_lucky_cat",
    "j_obelisk", "j_glass", "j_steel_joker", "j_throwback", "j_ramen", "j_hit_the_road", "j_idol",
    "j_drivers_license", "j_stencil", "j_seeing_double", "j_flower_pot", "j_bloodstone", "j_gros_michel",
    "j_cavendish", "j_polychrome", "j_bloodstone", "j_baseball", "j_dusk", "j_stone",
}


def joker_key(c) -> str:
    return c.center_key or ""


def is_neg(c) -> bool:
    return isinstance(c.edition, dict) and bool(c.edition.get("negative"))


# ----------------------------------------------------------------------------------------- the bot

class Bot:
    def __init__(self, advisor=None, seed: int = 0, log=None, cfg: dict | None = None):
        self.advisor = advisor  # optional: llm.Advisor
        self.log = log or (lambda *a: None)
        self.cfg = {"rerolls_per_shop": 3, "skip_small": True, "power_draws": 10,
                    "reserve": [0, 0, 10, 25, 20, 12, 8, 5, 0], "danger": 1.3, "danger_rerolls": 8, "buy_thresh": 0.3, "deficit_pen": 0.08,
                    "rental_pen": 1.5, "reserve_mode": "sched", "power_extra": 0, "planet_mode": "power",
                    "hand": "mc"}
        self.cfg.update(cfg or {})
        self.rng = random.Random(seed)
        self._power_cache: dict = {}
        self._shop_key = None
        self._rerolls = 0
        self.focus: list[str] = ["Pair"]

    # ------------------------------------------------------------------ dispatch
    def act(self, gs: dict, legal: list):
        ph = val(gs["phase"])
        if ph == "blind_select":
            return self.blind(gs, legal)
        if ph == "selecting_hand":
            return self.hand(gs, legal)
        if ph == "round_eval":
            return next((a for a in legal if isinstance(a, CashOut)), legal[0])
        if ph == "shop":
            return self.shop(gs, legal)
        if ph == "pack_opening":
            return self.pack(gs, legal)
        return legal[0]

    # ------------------------------------------------------------------ power estimate
    def _deck_cards(self, gs: dict) -> list:
        return list(gs.get("deck", [])) + list(gs.get("hand", [])) + list(gs.get("discard_pile", []))

    def _neutral_blind(self, gs: dict) -> Blind:
        ante = gs["round_resets"]["ante"]
        return Blind.create("bl_small", max(1, ante))

    def power(self, gs: dict, jokers=None, levels=None, draws: int | None = None) -> float:
        """Mean best exact score over fixed random hand-size draws of the whole deck."""
        jokers = gs.get("jokers", []) if jokers is None else jokers
        draws = draws or self.cfg["power_draws"]
        cards = [c for c in self._deck_cards(gs)]
        if not cards:
            return 1.0
        hs = max(1, gs.get("hand_size", 8)) + self.cfg["power_extra"]
        key = (tuple(sorted(id(c) for c in cards)), tuple(id(j) for j in jokers), id(levels),
               gs["round_resets"]["ante"], gs.get("round"))
        if key in self._power_cache:
            return self._power_cache[key]
        rng = random.Random(gs.get("round", 0) * 7919 + len(cards))
        g = dict(gs)
        g["jokers"] = jokers
        if levels is not None:
            g["hand_levels"] = levels
        g["blind"] = self._neutral_blind(gs)
        ctx = S.Ctx(g)
        tot = 0.0
        hand_types: Counter = Counter()
        for d in range(draws):
            hand = rng.sample(cards, min(hs, len(cards)))
            hand = [copy.copy(c) for c in hand]
            for c in hand:
                c.debuff = False
            g["hand"] = hand
            g["current_round"] = dict(gs["current_round"], hands_left=gs["round_resets"].get("hands", 4),
                                      discards_left=gs["round_resets"].get("discards", 3), hands_played=0)
            fs = [S.feat(c, ctx.smeared) for c in hand]
            subs = self._struct_subsets(fs, ctx)
            sctx = S.score_ctx(g)
            best, bht = 0, "High Card"
            for sub in subs:
                sc, ht = S.exact(g, hand, sub, sctx, jokers=jokers, seed=f"p{d}")
                if sc > best:
                    best, bht = sc, ht
            tot += best
            hand_types[bht] += best
        p = tot / draws
        if jokers is gs.get("jokers") and levels is None:
            self.focus = [h for h, _ in hand_types.most_common(2)]
        self._power_cache[key] = p
        if len(self._power_cache) > 4000:
            self._power_cache.clear()
        return max(p, 1.0)

    def _struct_subsets(self, fs: list[tuple], ctx: S.Ctx) -> list[tuple[int, ...]]:
        """Candidate plays by structure: best flush, kinds, straight, high card, and approx top-3."""
        n = len(fs)
        cands = set()
        idx = range(n)
        need = 4 if ctx.ff else 5
        for s in range(4):
            suited = sorted([i for i in idx if fs[i][0] and fs[i][1] in (s, 4)], key=lambda i: -fs[i][2])
            if len(suited) >= need:
                cands.add(tuple(sorted(suited[:5])))
        cnt = Counter(fs[i][0] for i in idx if fs[i][0])
        groups = sorted(((c, r) for r, c in cnt.items() if c >= 2), reverse=True)
        if groups:
            top = {r for _, r in groups[:2]}
            ks = sorted([i for i in idx if fs[i][0] in top], key=lambda i: (-cnt[fs[i][0]], -fs[i][2]))[:5]
            cands.add(tuple(sorted(ks)))
            k1 = [i for i in idx if fs[i][0] == groups[0][1]][:5]
            cands.add(tuple(sorted(k1)))
        run = S._run(set(cnt), need, ctx.sc)
        if run:
            used, st = set(), []
            for i in sorted(idx, key=lambda i: -fs[i][2]):
                if fs[i][0] in run and fs[i][0] not in used:
                    used.add(fs[i][0])
                    st.append(i)
            cands.add(tuple(sorted(st)))
        hi = max(idx, key=lambda i: fs[i][2])
        cands.add((hi,))
        # approx top-3 over brute force is too slow here; structured is enough for a power estimate
        return list(cands)

    # ------------------------------------------------------------------ blind select
    def blind_target(self, gs: dict, slot: str) -> int:
        rr = gs["round_resets"]
        key = rr["blind_choices"][slot]
        stake = gs.get("stake", 1)
        scaling = 3 if stake >= 6 else 2 if stake >= 3 else 1
        return Blind.create(key, rr["ante"], scaling).chips

    def blind(self, gs: dict, legal: list):
        cur = gs.get("blind_on_deck") or "Small"
        skip = next((a for a in legal if isinstance(a, SkipBlind)), None)
        sel = next((a for a in legal if isinstance(a, SelectBlind)), legal[0])
        if skip is None or cur == "Boss":
            return sel
        tag = (gs["round_resets"].get("blind_tags") or {}).get(cur)
        tv = GOOD_TAGS.get(tag, 0.0)
        p = self.power(gs)
        hands = gs["round_resets"].get("hands", 4)
        nxt = "Big" if cur == "Small" else "Boss"
        tnext = self.blind_target(gs, nxt)
        margin = p * hands / max(1, tnext)
        # skipping loses the blind's money and a shop; worth it for a good tag when the next blind is easy
        do_skip = False
        if cur == "Small" and self.cfg["skip_small"] and tv >= 0.5 and margin >= self.cfg.get("skip_margin", 2.5):
            do_skip = True
        if cur == "Big" and tv >= 0.9 and margin >= self.cfg.get("skip_margin", 2.5) + 0.5:
            do_skip = True
        if self.advisor:
            choice = self.advisor.blind(gs, self, {"play": 0.0, "skip": tv, "margin": margin, "tag": tag})
            if choice is not None:
                do_skip = choice == "skip"
        self.log(f"blind {cur} tag={tag} power={p:.0f} next={tnext} margin={margin:.2f} -> {'skip' if do_skip else 'play'}")
        return skip if do_skip else sel

    # ------------------------------------------------------------------ hand
    def hand(self, gs: dict, legal: list):
        a = self.use_in_hand(gs, legal)
        if a is not None:
            return a
        if self.cfg["hand"] == "search":
            from laya_player.search import search
            r = search(gs)
            if r and r["targets"]:
                kind, sub = r["targets"][0]
                return PlayHand(tuple(sorted(sub))) if kind == "play" else Discard(tuple(sorted(sub)))
        hand = gs["hand"]
        cr = gs["current_round"]
        need = int(gs["blind"].chips) - int(gs.get("chips", 0))
        hl, dl = cr.get("hands_left", 0), cr.get("discards_left", 0)
        plays = S.best_exact(gs, top=6, seed=f"r{gs.get('round')}")
        self.last_plays = {tuple(sorted(p[1])): p[0] for p in plays}
        best, sub, ht = plays[0] if plays else (0, (0,), "High Card")
        if best >= need or hl <= 1 or dl <= 0 or not any(isinstance(x, Discard) for x in legal):
            if best >= need:
                # any clearing play: prefer the one with the fewest cards (keeps nothing, but cheaper luck for
                # The Hook etc. is irrelevant); use the highest-scoring for Dagger/scaling safety
                sub = min((p for p in plays if p[0] >= need), key=lambda p: (len(p[1]), -p[0]))[1]
            return PlayHand(tuple(sorted(sub)))
        pace = need / max(1, hl)
        fac = S.factors(gs, plays)
        ctx = S.Ctx(gs, fac)
        fs = [S.feat(c, ctx.smeared) for c in hand]
        pool = [S.feat(c, ctx.smeared) for c in gs.get("deck", [])]
        forced = S.forced_idx(hand)
        options = self._discard_options(fs, ctx, plays, forced)
        rng = random.Random(hash((gs.get("round"), hl, dl, len(pool))) & 0xffffffff)
        k = 24
        draws = [rng.sample(pool, min(len(pool), 5)) for _ in range(k)] if pool else [[] for _ in range(k)]
        best_opt, best_ev = None, -1.0
        for d in options:
            kept = [fs[i] for i in range(len(fs)) if i not in d]
            n = len(d)
            ev = 0.0
            for dr in draws:
                v = S.best_approx_fast(kept + dr[:n], ctx)
                ev += min(v, need) / need
            ev /= k
            if ev > best_ev:
                best_opt, best_ev = d, ev
        now = min(best, need) / need
        # play now when it keeps pace, or when no discard looks better than the current best
        if best >= pace and best_ev < now * 1.6:
            return PlayHand(tuple(sorted(sub)))
        if best_opt is None or best_ev <= now * 1.05:
            return PlayHand(tuple(sorted(sub)))
        return Discard(tuple(sorted(best_opt)))

    def _discard_options(self, fs, ctx, plays, forced) -> list[tuple[int, ...]]:
        n = len(fs)
        opts = set()
        keeps = []
        need = 4 if ctx.ff else 5
        nsuits = 2 if ctx.smeared else 4
        for s in range(nsuits):
            k = {i for i in range(n) if fs[i][0] and fs[i][1] in (s, 4)}
            if len(k) >= 2:
                keeps.append(k)
        ranks = {fs[i][0] for i in range(n) if fs[i][0]}
        span = need + (need - 1 if ctx.sc else 0)
        for lo in range(1, 15 - need + 1):
            win = {r for r in range(lo, lo + span) if (r if r > 1 else 14) in ranks}
            if len(win) >= 3:
                want = {(r if r > 1 else 14) for r in win}
                k, used = set(), set()
                for i in range(n):
                    if fs[i][0] in want and fs[i][0] not in used:
                        used.add(fs[i][0])
                        k.add(i)
                keeps.append(k)
        cnt = Counter(fs[i][0] for i in range(n) if fs[i][0])
        kinds = {i for i in range(n) if fs[i][0] and cnt[fs[i][0]] >= 2}
        if kinds:
            keeps.append(kinds)
            top = max(cnt, key=lambda r: (cnt[r], r))
            keeps.append({i for i in range(n) if fs[i][0] == top})
        for tot, sub, ht in plays[:3]:
            keeps.append(set(sub))
        hi = sorted(range(n), key=lambda i: -fs[i][2])
        keeps.append(set(hi[:2]))
        for k in keeps:
            rest = sorted((i for i in range(n) if i not in k and i not in forced), key=lambda i: fs[i][2])
            d = tuple(sorted((list(forced) + rest)[:5]))
            if d:
                opts.add(d)
        return list(opts)

    # ------------------------------------------------------------------ consumables
    def _hand_targets(self, gs: dict, c) -> tuple[int, ...] | None:
        """Targets in gs['hand'] for a targeted tarot/spectral, or None when not worth using now."""
        key = c.center_key
        hand = gs.get("hand", [])
        if not hand:
            return None
        fs = [S.feat(x) for x in hand]
        plain = [i for i, x in enumerate(hand) if (x.center_key in (None, "", "c_base")) and not x.debuff]
        by_val = sorted(range(len(hand)), key=lambda i: -fs[i][2])
        suits = Counter(val(x.base.suit) for x in hand)
        deck_suits = Counter(val(x.base.suit) for x in self._deck_cards(gs))
        if key in ENHANCE:
            m = 1 if key in ("c_lovers", "c_chariot", "c_justice", "c_devil", "c_tower") else 2
            cand = [i for i in by_val if i in plain]
            if key in ("c_devil", "c_tower"):  # gold / stone on the worst cards
                cand = [i for i in reversed(by_val) if i in plain]
            if key == "c_tower":
                return None
            return tuple(sorted(cand[:m])) if cand else None
        if key in SUIT_TAROT:
            suit = SUIT_TAROT[key]
            if self.cfg.get("shape_suit"):
                if deck_suits.most_common(1)[0][0] != suit:
                    return None
            elif "Flush" not in self.focus and deck_suits.most_common(1)[0][0] != suit:
                return None
            cand = [i for i in by_val if val(hand[i].base.suit) != suit][:3]
            return tuple(sorted(cand)) if cand else None
        if key == "c_strength":
            cand = [i for i in by_val if hand[i].get_id() < 14][:2]
            return tuple(sorted(cand)) if cand else None
        if key == "c_hanged_man":
            if self.cfg.get("shape_suit"):
                top = deck_suits.most_common(1)[0][0]
                off = sorted((i for i in plain if val(hand[i].base.suit) != top), key=lambda i: fs[i][2])
                worst = (off + sorted((i for i in plain if i not in off), key=lambda i: fs[i][2]))[:2]
                return tuple(sorted(worst)) if len(worst) == 2 else None
            worst = sorted(plain, key=lambda i: fs[i][2])[:2]
            return tuple(sorted(worst)) if len(worst) == 2 else None
        if key == "c_death":
            if len(hand) < 2:
                return None
            best = by_val[0]
            worst = min((i for i in range(len(hand)) if i != best), key=lambda i: fs[i][2])
            return tuple(sorted((best, worst)))  # left becomes right: jackdaw/vanilla copies the rightmost
        if key in ("c_talisman", "c_deja_vu", "c_trance", "c_medium"):
            return (by_val[0],)
        if key == "c_aura":
            cand = [i for i in by_val if not hand[i].edition]
            return (cand[0],) if cand else None
        if key in ("c_familiar", "c_grim", "c_incantation", "c_immolate", "c_cryptid", "c_sigil", "c_ouija"):
            if key == "c_cryptid":
                return (by_val[0],)
            return ()
        return None

    def _free_use_ok(self, gs: dict, c) -> bool:
        """No-target consumables worth using now."""
        key = c.center_key
        if key in PLANET_HAND or key == "c_black_hole":
            return True
        jokers = gs.get("jokers", [])
        free_j = len(jokers) < gs.get("joker_slots", 5)
        if key in ("c_hermit",):
            return True
        if key == "c_temperance":
            return sum(j.sell_cost for j in jokers) >= 4
        if key in ("c_judgement", "c_soul", "c_wraith"):
            return free_j and (key != "c_wraith" or gs.get("dollars", 0) < 10)
        if key == "c_ectoplasm":
            return any(not j.edition for j in jokers) and gs.get("hand_size", 8) >= 7
        if key in ("c_high_priestess", "c_emperor", "c_fool"):
            return len(gs.get("consumables", [])) <= gs.get("consumable_slots", 2)
        if key == "c_wheel_of_fortune":
            return any(not j.edition for j in jokers)
        return False

    def use_in_hand(self, gs: dict, legal: list):
        uses = {a.card_index: a for a in legal if isinstance(a, UseConsumable)}
        for i, c in enumerate(gs.get("consumables", [])):
            if self._free_use_ok(gs, c) and i in uses:
                return UseConsumable(i)
            t = self._hand_targets(gs, c)
            if t:
                return UseConsumable(i, t)
            if t == () and c.center_key in ("c_familiar", "c_grim", "c_incantation", "c_immolate", "c_sigil"):
                return UseConsumable(i)
        return None

    # ------------------------------------------------------------------ valuations
    def rounds_left(self, gs: dict) -> int:
        ante = gs["round_resets"]["ante"]
        return max(0, (8 - ante) * 3 + 3)

    def joker_value(self, gs: dict, card, without=None) -> float:
        """Value (power-log units) of adding `card` (replacing `without` if given)."""
        cur = list(gs.get("jokers", []))
        if without is not None:
            cur = [j for j in cur if j is not without]
        p0 = self.power(gs, jokers=cur)
        new = cur + [card]
        p1 = self.power(gs, jokers=new)
        key = joker_key(card)
        v = math.log(max(p1, 1) / max(p0, 1)) * 2.0
        ante = gs["round_resets"]["ante"]
        v += SCALING.get(key, 0.0) * (1.0 if ante <= 5 else 0.5)
        if key in ECONOMY:
            v += self.cfg.get("econ_mult", 1.0) * ECONOMY[key] * min(self.rounds_left(gs), 15) / 40.0 * (1.0 if ante <= 4 else 0.4)
        if key in AVOID:
            v -= 1.0
        if getattr(card, "rental", False):
            v -= self.cfg["rental_pen"]
        if getattr(card, "perishable", False):
            v -= 0.4 if ante <= 6 else 0.1
        if is_neg(card):
            v += 0.3
        return v

    def owned_value(self, gs: dict, j) -> float:
        rest = [x for x in gs.get("jokers", []) if x is not j]
        p = self.power(gs)
        p0 = self.power(gs, jokers=rest)
        key = joker_key(j)
        v = math.log(max(p, 1) / max(p0, 1)) * 2.0
        ante = gs["round_resets"]["ante"]
        v += SCALING.get(key, 0.0) * (1.0 if ante <= 5 else 0.5)
        if key in ECONOMY:
            v += self.cfg.get("econ_mult", 1.0) * ECONOMY[key] * min(self.rounds_left(gs), 15) / 40.0 * (1.0 if ante <= 4 else 0.4)
        if getattr(j, "rental", False):
            v -= 0.6
        if getattr(j, "perishable", False) and getattr(j, "perish_tally", 5) <= 0:
            v -= 2.0
        if key in ("j_gros_michel", "j_ice_cream", "j_popcorn", "j_seltzer", "j_ramen"):
            v -= 0.1
        return v

    def level_gain(self, gs: dict, hands: list[str]) -> float:
        L = copy.deepcopy(gs["hand_levels"])
        for h in hands:
            L.level_up(h)
        return 2.0 * math.log(self.power(gs, levels=L) / self.power(gs))

    def planet_value(self, gs: dict, key: str) -> float:
        if self.cfg["planet_mode"] == "power":
            if key == "c_black_hole":
                return self.level_gain(gs, S.HANDS)
            h = PLANET_HAND.get(key)
            return self.level_gain(gs, [h]) if h else 0.0
        h = PLANET_HAND.get(key)
        if key == "c_black_hole":
            return 1.0
        if h is None:
            return 0.0
        if h == self.focus[0]:
            return 0.6
        if len(self.focus) > 1 and h == self.focus[1]:
            return 0.3
        return 0.02

    def consumable_value(self, gs: dict, c) -> float:
        key = c.center_key
        if key in PLANET_HAND or key == "c_black_hole":
            return self.planet_value(gs, key)
        if key in TAROT_VALUE:
            return TAROT_VALUE[key]
        return SPECTRAL_VALUE.get(key, 0.0)

    def booster_value(self, gs: dict, c) -> float:
        key = c.center_key or ""
        size = 1.6 if "mega" in key else 1.3 if "jumbo" in key else 1.0
        free_j = len(gs.get("jokers", [])) < gs.get("joker_slots", 5)
        ante = gs["round_resets"]["ante"]
        if "buffoon" in key:
            return (0.9 if free_j else 0.4) * size
        if "celestial" in key:
            return self.cfg.get("celestial_value", 0.45) * size
        if "arcana" in key:
            return 0.3 * size
        if "spectral" in key:
            return 0.3 * size
        if "standard" in key:
            return 0.05 * size
        return 0.0

    # ------------------------------------------------------------------ shop
    def reserve(self, gs: dict) -> int:
        """Money to keep for interest: a per-ante schedule (cfg reserve), or 'ahead' mode."""
        ante = gs["round_resets"]["ante"]
        if self.cfg.get("danger", 0) and self.danger(gs) < self.cfg["danger"]:
            return 0
        if self.cfg["reserve_mode"] == "sched":
            sch = self.cfg["reserve"]
            return min(gs.get("interest_cap", 25), sch[min(ante, len(sch) - 1)])
        if ante <= 1:
            return 0
        p = self.power(gs)
        boss = self._boss_target(gs)
        hands = gs["round_resets"].get("hands", 4)
        ahead = p * hands / max(1, boss)
        if ahead < 1.2:
            return 0
        cap = gs.get("interest_cap", 25)
        return min(cap, 10 if ahead < 2 else cap)

    def danger(self, gs: dict) -> float:
        """(power x hands) / the next boss target: below 1 the build is behind."""
        return self.power(gs) * gs["round_resets"].get("hands", 4) / max(1, self._boss_target(gs))

    def _boss_target(self, gs: dict) -> int:
        rr = gs["round_resets"]
        stake = gs.get("stake", 1)
        scaling = 3 if stake >= 6 else 2 if stake >= 3 else 1
        return Blind.create("bl_big", rr["ante"], scaling).chips * 4 // 3  # boss = 2x base, big = 1.5x

    def shop(self, gs: dict, legal: list):
        skey = (gs.get("round"), gs["round_resets"]["ante"])
        if skey != self._shop_key:
            self._shop_key, self._rerolls = skey, 0
        money = gs.get("dollars", 0)
        # 1) use planets and other free consumables
        for a in legal:
            if isinstance(a, UseConsumable):
                c = gs["consumables"][a.card_index]
                if self._free_use_ok(gs, c):
                    return UseConsumable(a.card_index)
        # 2) value every option
        opts = self.shop_options(gs, legal)
        reserve = self.reserve(gs)
        best = None
        for o in opts:
            if o["cost"] > money:
                continue
            slack = money - o["cost"] - reserve
            thresh = self.cfg["buy_thresh"] if slack >= 0 else self.cfg["buy_thresh"] + (-slack) * self.cfg["deficit_pen"]
            if o["value"] >= thresh and (best is None or o["score"] > best["score"]):
                best = o
        if self.advisor and opts:
            pick = self.advisor.shop(gs, self, opts, reserve)
            if pick is not None:
                best = pick if pick != "leave" else None
                if best is None:
                    return self._order_or_leave(gs, legal)
        if best is not None:
            self.log(f"shop {best['desc']} value={best['value']:.2f} cost={best['cost']} money={money}")
            if best.get("sell") is not None:
                return SellCard("jokers", best["sell"])
            return best["action"]
        # 3) reroll for jokers when slots are open or the board is weak
        rr = next((a for a in legal if isinstance(a, Reroll)), None)
        cost = gs["current_round"].get("reroll_cost", 5)
        free = gs["current_round"].get("free_rerolls", 0) > 0
        want = len(gs.get("jokers", [])) < gs.get("joker_slots", 5) or gs["round_resets"]["ante"] <= 6
        max_rr = self.cfg["rerolls_per_shop"]
        if self.cfg.get("rich_reroll"):
            max_rr += max(0, money - reserve) // self.cfg["rich_reroll"]
            want = True
        if self.cfg.get("danger", 0) and self.danger(gs) < self.cfg["danger"]:
            max_rr = self.cfg.get("danger_rerolls", 6)
            want = True
        if rr and want and self._rerolls < max_rr and (free or money - cost >= reserve + 4):
            self._rerolls += 1
            self.log(f"reroll cost={0 if free else cost} money={money}")
            return rr
        return self._order_or_leave(gs, legal)

    def _order_or_leave(self, gs: dict, legal: list):
        a = self._joker_order(gs, legal)
        return a or next(a for a in legal if isinstance(a, NextRound))

    def _joker_order(self, gs: dict, legal: list):
        """One swap toward: chips/mult jokers left, xMult right, Blueprint left of the best, Brainstorm first."""
        js = gs.get("jokers", [])
        if len(js) < 2:
            return None

        def rank(j):
            k = joker_key(j)
            if k == "j_brainstorm":
                return -1
            if k in XMULT_KEYS or (isinstance(j.edition, dict) and j.edition.get("polychrome")):
                return 2
            if k == "j_blueprint":
                return 1.5
            return 0
        want = sorted(range(len(js)), key=lambda i: (rank(js[i]), i))
        for pos, i in enumerate(want):
            if i != pos:
                # move joker i one step left
                a = SwapJokersLeft(i)
                if any(isinstance(x, SwapJokersLeft) and x.idx == i for x in legal):
                    return a
                return None
        return None

    def shop_options(self, gs: dict, legal: list) -> list[dict]:
        opts = []
        jokers = gs.get("jokers", [])
        full = len(jokers) >= gs.get("joker_slots", 5)
        weakest = None
        if full:
            sellable = [j for j in jokers if not j.eternal]
            if sellable:
                weakest = min(sellable, key=lambda j: self.owned_value(gs, j))
        for i, c in enumerate(gs.get("shop_cards", [])):
            setn = c.ability.get("set", "") if isinstance(c.ability, dict) else ""
            if setn == "Joker":
                if full and not is_neg(c):
                    if weakest is None:
                        continue
                    v = self.joker_value(gs, c, without=weakest) - self.owned_value(gs, weakest) * 0 - 0.15
                    # value relative to keeping the weakest: compare against its own contribution
                    v = self.joker_value(gs, c, without=weakest) - max(0.0, self.owned_value(gs, weakest))
                    if v <= 0.25:
                        continue
                    opts.append({"kind": "joker", "desc": f"sell {joker_key(weakest)} buy {joker_key(c)}",
                                 "cost": c.cost - weakest.sell_cost, "value": v, "score": v,
                                 "sell": jokers.index(weakest), "action": None, "key": joker_key(c)})
                    continue
                v = self.joker_value(gs, c)
                opts.append({"kind": "joker", "desc": f"buy joker {joker_key(c)}", "cost": c.cost, "value": v,
                             "score": v / max(1, c.cost) ** 0.3, "action": BuyCard(i), "key": joker_key(c)})
            elif setn in ("Tarot", "Planet", "Spectral"):
                if len(gs.get("consumables", [])) >= gs.get("consumable_slots", 2):
                    continue
                v = self.consumable_value(gs, c)
                opts.append({"kind": setn.lower(), "desc": f"buy {c.center_key}", "cost": c.cost, "value": v,
                             "score": v / max(1, c.cost) ** 0.3, "action": BuyCard(i), "key": c.center_key})
            elif setn in ("Default", "Enhanced"):
                pass  # playing cards: skip
        for i, c in enumerate(gs.get("shop_vouchers", [])):
            v = (self.cfg.get("voucher_over") or {}).get(c.center_key, VOUCHERS.get(c.center_key, 0.1))
            if c.center_key == "v_hieroglyph" and gs["round_resets"]["ante"] >= 7:
                v = 0.3
            opts.append({"kind": "voucher", "desc": f"voucher {c.center_key}", "cost": c.cost, "value": v,
                         "score": v / max(1, c.cost) ** 0.3, "action": RedeemVoucher(i), "key": c.center_key})
        for i, c in enumerate(gs.get("shop_boosters", [])):
            v = self.booster_value(gs, c)
            opts.append({"kind": "booster", "desc": f"open {c.center_key}", "cost": c.cost, "value": v,
                         "score": v / max(1, c.cost) ** 0.3, "action": OpenBooster(i), "key": c.center_key})
        legal_set = set(map(repr, legal))
        out = []
        for o in opts:
            if o.get("sell") is not None:
                if any(isinstance(a, SellCard) and a.area == "jokers" and a.card_index == o["sell"] for a in legal):
                    out.append(o)
            elif repr(o["action"]) in legal_set:
                out.append(o)
        return out

    # ------------------------------------------------------------------ packs
    def pack(self, gs: dict, legal: list):
        picks = [a for a in legal if isinstance(a, PickPackCard)]
        skip = next((a for a in legal if isinstance(a, SkipPack)), legal[0])
        cards = gs.get("pack_cards", [])
        best, bv = None, 0.05
        opts = []
        for a in picks:
            c = cards[a.card_index]
            setn = c.ability.get("set", "") if isinstance(c.ability, dict) else ""
            if setn == "Joker":
                v = self.joker_value(gs, c)
                act = a
            elif c.center_key in PLANET_HAND or c.center_key == "c_black_hole":
                v = self.planet_value(gs, c.center_key) + 0.01
                act = a
            elif setn in ("Tarot", "Spectral"):
                if c.center_key in ENHANCE or c.center_key in SUIT_TAROT or c.center_key in (
                        "c_strength", "c_hanged_man", "c_death", "c_talisman", "c_deja_vu", "c_trance", "c_medium",
                        "c_aura", "c_cryptid"):
                    t = self._hand_targets(gs, c)
                    if not t:
                        continue
                    act = PickPackCard(a.card_index, t)
                    v = self.consumable_value(gs, c)
                elif self._free_use_ok(gs, c) or c.center_key in ("c_familiar", "c_grim", "c_incantation", "c_sigil",
                                                                  "c_immolate"):
                    act = a
                    v = self.consumable_value(gs, c)
                else:
                    continue
            elif setn in ("Default", "Enhanced"):
                ed = c.edition if isinstance(c.edition, dict) else {}
                v = 0.04 * (c.center_key not in ("c_base", None)) + 0.08 * bool(ed) + 0.05 * bool(c.seal)
                act = a
            else:
                continue
            opts.append({"desc": f"pick {c.center_key}", "value": v, "action": act})
            if v > bv:
                best, bv = act, v
        if self.advisor and opts:
            pick = self.advisor.pack(gs, self, opts)
            if pick is not None:
                return pick if pick != "skip" else skip
        return best or skip
