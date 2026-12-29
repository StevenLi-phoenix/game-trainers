"""Real Balatro: the mod's payload -> a jackdaw game state for the policy; jackdaw actions -> RPC calls.

  python -m goldbot.live --runs 5 [--stake 8] [--deck b_red] [--seed X] [--llm deepseek]

Needs Balatro running with balatro-agent (named-pipe JSON-RPC) and the Turbo mod. One client only.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import traceback
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jackdaw.engine.actions import (  # noqa: E402
    BuyCard, CashOut, Discard, NextRound, OpenBooster, PickPackCard, PlayHand, RedeemVoucher, Reroll,
    SelectBlind, SellCard, SkipBlind, SkipPack, SwapJokersLeft, SwapJokersRight, UseConsumable,
    get_legal_actions,
)
from jackdaw.engine.blind import BLINDS, Blind  # noqa: E402
from jackdaw.engine.card import Card  # noqa: E402
from jackdaw.engine.card_factory import create_consumable, create_joker, create_playing_card  # noqa: E402
from jackdaw.engine.data.enums import Rank, Suit  # noqa: E402
from jackdaw.engine.hand_levels import HandLevels  # noqa: E402

from laya_player.bridge import Bridge, BridgeError  # noqa: E402

from .policy import Bot  # noqa: E402

PACK_PHASES = {"TAROT_PACK", "PLANET_PACK", "SPECTRAL_PACK", "STANDARD_PACK", "BUFFOON_PACK", "SMODS_BOOSTER_OPENED"}
TRANSIENT = {"HAND_PLAYED", "DRAW_TO_HAND", "NEW_ROUND", "PLAY_TAROT", "SMODS_REDEEM_VOUCHER", "SPLASH"}
PHASE = {"BLIND_SELECT": "blind_select", "SELECTING_HAND": "selecting_hand", "SHOP": "shop",
         "ROUND_EVAL": "round_eval", "GAME_OVER": "game_over"}
BLIND_BY_NAME = {v.name: k for k, v in BLINDS.items()}
ENH = {"bonus", "mult", "wild", "glass", "steel", "stone", "gold", "lucky"}


def _edition(e) -> dict | None:
    return {e: True} if isinstance(e, str) and e else None


def _enh(c: dict) -> str:
    e = c.get("enhancement")
    if isinstance(e, list):
        e = e[0] if e else None
    if isinstance(e, str) and e:
        e = e.lower().removeprefix("m_")
        if e in ENH:
            return "m_" + e
    return "c_base"


def playing_card(c: dict) -> Card:
    if c.get("faced_down") or not c.get("rank"):
        # unknown face-down card (The Wheel / House / Mark / Fish): the player can't see it, so neither
        # does the bot. A debuffed Stone card: no rank or suit, so it never completes a hand, scores nothing.
        card = create_playing_card(Suit("Spades"), Rank("2"), "m_stone")
        card.facing = "back"
        card.debuff = True
        card._id = c.get("card_id")
        return card
    card = create_playing_card(Suit(c["suit"]), Rank(str(c["rank"])), _enh(c), _edition(c.get("edition")),
                               c.get("seal") or None)
    card.debuff = bool(c.get("debuffed"))
    if c.get("played_this_ante"):
        card.ability["played_this_ante"] = True
    if c.get("forced_selection"):
        card.ability["forced_selection"] = True
    pb = (c.get("ability") or {}).get("perma_bonus") if isinstance(c.get("ability"), dict) else None
    if pb:
        card.ability["perma_bonus"] = pb
    card._id = c.get("card_id")
    return card


def _merge(dst: dict, src: dict) -> None:
    for k, v in src.items():
        if isinstance(v, dict) and isinstance(dst.get(k), dict):
            _merge(dst[k], v)
        elif not isinstance(v, (dict, list)) or k not in dst or isinstance(dst.get(k), (dict, list)) or dst.get(k) is None:
            dst[k] = v
        else:
            dst[k] = v


def joker_card(j: dict) -> Card:
    st = set(j.get("stickers") or [])
    key = j.get("entity_id") or "j_joker"
    try:
        card = create_joker(key, _edition(j.get("edition")), eternal="eternal" in st,
                            perishable="perishable" in st, rental="rental" in st)
    except Exception:  # noqa: BLE001  unknown (modded) joker
        card = create_joker("j_joker", _edition(j.get("edition")))
        card.ability["mult"] = 0
    ab = j.get("ability")
    if isinstance(ab, dict):
        _merge(card.ability, ab)
    card.sell_cost = j.get("sell_value") or card.sell_cost
    card.cost = j.get("cost") or card.cost
    card.debuff = bool(j.get("debuffed"))
    card._id = j.get("card_id")
    return card


def item_card(x: dict) -> Card:
    kind = x.get("kind")
    if kind == "joker":
        c = joker_card(x)
    elif kind == "playing_card":
        c = playing_card(x)
    else:
        c = Card()
        try:
            c.set_ability(x.get("entity_id"))
        except Exception:  # noqa: BLE001
            c.set_ability("c_fool")
            c.ability["set"] = "Unknown"
        c.edition = _edition(x.get("edition"))
    c.cost = x.get("cost") if x.get("cost") is not None else c.cost
    if x.get("sell_value") is not None:
        c.sell_cost = x["sell_value"]
    c._id = x.get("card_id")
    c._usable = x.get("usable", True)
    return c


def build_gs(p: dict, mem: dict) -> dict | None:
    """jackdaw-shaped game state from a payload. `mem` carries what the payload lacks (round counter)."""
    ph = p.get("phase")
    phase = PHASE.get(ph) or ("pack_opening" if ph in PACK_PHASES else None)
    if phase is None:
        return None
    rnd = p.get("round") or {}
    ante = p.get("ante") or 1
    stake = (p.get("stake") or {}).get("index", 1)
    gs: dict = {"phase": phase, "stake": stake, "dollars": p.get("money") or 0, "hand_size": p.get("hand_size") or 8,
                "joker_slots": p.get("joker_slots") or 5, "consumable_slots": p.get("consumable_slots") or 2,
                "round": mem.get("round", 0), "interest_cap": 25, "selected_back_key": (p.get("deck") or {}).get("key"),
                "probabilities": {"normal": 1}, "skips": mem.get("skips", 0)}
    hand = [playing_card(c) for c in (p.get("hand") or [])]
    gs["hand"] = hand
    full = ((p.get("deck_summary") or {}).get("full_deck") or {}).get("cards") or []
    remaining = ((p.get("deck_summary") or {}).get("remaining") or {}).get("cards") or []
    gs["deck"] = [playing_card(c) for c in remaining if c.get("remaining") and not c.get("faced_down")]
    # discard pile = full deck minus remaining minus hand, as a multiset of visible card signatures
    sig = lambda c: (c.get("rank"), c.get("suit"), _enh(c), c.get("edition"), c.get("seal"))
    left = Counter(sig(c) for c in full if not c.get("faced_down"))
    left.subtract(sig(c) for c in remaining if c.get("remaining") and not c.get("faced_down"))
    left.subtract(sig(c) for c in (p.get("hand") or []) if not c.get("faced_down"))
    gs["discard_pile"] = []
    for c in full:
        k = sig(c)
        if not c.get("faced_down") and left[k] > 0:
            left[k] -= 1
            gs["discard_pile"].append(playing_card(c))
    gs["jokers"] = [joker_card(j) for j in (p.get("jokers") or []) if not j.get("faced_down")]
    oops = sum(1 for j in gs["jokers"] if j.center_key == "j_oops")
    gs["probabilities"]["normal"] = 2 ** oops
    gs["consumables"] = [item_card(c) for c in (p.get("consumables") or [])]
    hl = HandLevels()
    for h in p.get("hand_levels") or []:
        try:
            st = hl.get_state(h["name"])
        except Exception:  # noqa: BLE001
            continue
        st.level, st.chips, st.mult = h.get("level", 1), h.get("chips", st.chips), h.get("mult", st.mult)
        st.played = h.get("played", 0)
        st.visible = bool(h.get("visible", True))
    eng = p.get("engine") or {}
    for name, h in (eng.get("hands") or {}).items():
        try:
            st = hl.get_state(name)
        except Exception:  # noqa: BLE001
            continue
        st.played = h.get("played") or 0
        st.played_this_round = h.get("played_this_round") or 0
    gs["hand_levels"] = hl
    gs["played_hand_types"] = {n for n, h in (eng.get("hands") or {}).items() if (h.get("played") or 0) > 0}
    # run-level counters the game tracks itself
    for k in ("round", "skips", "interest_cap", "unused_discards", "starting_deck_size", "last_tarot_planet",
              "discount_percent", "inflation", "hands_played"):
        if eng.get(k) is not None:
            gs[k] = eng[k]
    if eng.get("probabilities_normal") is not None:
        gs["probabilities"]["normal"] = eng["probabilities_normal"]
    if eng.get("consumable_usage_total"):
        gs["consumable_usage_total"] = {k: v or 0 for k, v in eng["consumable_usage_total"].items()}
    gs["pool_flags"] = {k: True for k in eng.get("pool_flags") or []}
    used_v = {k: True for k in eng.get("used_vouchers") or []}
    bs = p.get("blind_select") or {}
    choices, tags = {}, {}
    for b in bs.get("blinds") or []:
        choices[b.get("slot")] = b.get("blind_id") or BLIND_BY_NAME.get(b.get("name"), "bl_small")
        tag = (b.get("skip_reward") or {}).get("entity_id")
        if tag:
            tags[b.get("slot")] = tag
    if choices:
        mem["choices"], mem["tags"] = dict(choices), dict(tags)
    choices = choices or dict(mem.get("choices") or {})
    tags = tags or dict(mem.get("tags") or {})
    for slot, key in (("Small", "bl_small"), ("Big", "bl_big"), ("Boss", "bl_hook")):
        choices.setdefault(slot, key)
    if bs.get("current"):
        mem["on_deck"] = bs["current"]
    gs["blind_on_deck"] = bs.get("current") or mem.get("on_deck") or "Small"
    hands_base = mem.get("hands_base", 4)
    disc_base = mem.get("discards_base", 3)
    gs["round_resets"] = {"ante": ante, "blind_ante": ante, "hands": hands_base, "discards": disc_base,
                          "blind_choices": choices, "blind_tags": tags, "blind_states": {}}
    sh = p.get("shop") or p.get("decision_surface") if ph == "SHOP" else {}
    sh = sh or {}
    gs["current_round"] = {"hands_left": rnd.get("hands_left", 0), "discards_left": rnd.get("discards_left", 0),
                           "hands_played": rnd.get("hands_played", 0), "discards_used": rnd.get("discards_used", 0),
                           "reroll_cost": sh.get("reroll_cost", 5), "free_rerolls": sh.get("free_rerolls", 0),
                           "idol_card": None, "mail_card": {}, "ancient_card": {}, "castle_card": {}}
    for k, v in ((eng.get("current_round") or {})).items():
        if v is not None:
            gs["current_round"][k] = v
    b = rnd.get("blind") or {}
    if phase == "selecting_hand" and b:
        eb = eng.get("blind") or {}
        key = eb.get("key") or BLIND_BY_NAME.get(b.get("name")) or choices.get(gs["blind_on_deck"], "bl_small")
        scaling = 3 if stake >= 6 else 2 if stake >= 3 else 1
        blind = Blind.create(key, ante, scaling)
        blind.chips = b.get("chips") or blind.chips
        # the blind's runtime state as the game holds it (The Mouth's locked hand, The Eye's used hands,
        # disabled by Chicot / Luchador, hand/discard changes of The Water / The Needle ...)
        blind.disabled = bool(eb.get("disabled", blind.disabled))
        blind.triggered = bool(eb.get("triggered", blind.triggered))
        blind.only_hand = eb.get("only_hand") or None
        blind.hands_used = {h: True for h in eb.get("hands_used") or []}
        for k in ("discards_sub", "hands_sub"):
            if eb.get(k) is not None:
                setattr(blind, k, eb[k])
        gs["blind"] = blind
        gs["chips"] = rnd.get("chips_scored") or 0
    else:
        gs["blind"] = Blind.create("bl_small", ante)
        gs["chips"] = 0
    gs["shop_cards"] = [item_card(x) for x in sh.get("cards") or []]
    gs["shop_vouchers"] = [item_card(x) for x in sh.get("vouchers") or []]
    gs["shop_boosters"] = [item_card(x) for x in sh.get("boosters") or []]
    pk = p.get("pack") or {}
    gs["pack_cards"] = [item_card(x) for x in pk.get("options") or []]
    gs["pack_choices_remaining"] = pk.get("picks_remaining", 1)
    gs["pack_type"] = pk.get("kind") or ""
    gs["used_vouchers"] = used_v
    gs["has_telescope"] = "v_telescope" in used_v
    return gs


def legal_for(gs: dict, p: dict) -> list:
    """jackdaw's legal actions on the built state, filtered by what the live game offers."""
    la = set(p.get("legal_actions") or [])
    ph = gs["phase"]
    if ph == "blind_select":
        out = [SelectBlind()]
        if "skip_blind" in la:
            out.append(SkipBlind())
        return out
    if ph == "round_eval":
        return [CashOut()]
    try:
        legal = get_legal_actions(gs)
    except Exception:  # noqa: BLE001
        legal = []
    if ph == "selecting_hand":
        n = len(gs["hand"])
        if not any(isinstance(a, PlayHand) for a in legal):
            legal.append(PlayHand((0,)))
        if gs["current_round"]["discards_left"] > 0 and not any(isinstance(a, Discard) for a in legal):
            legal.append(Discard((0,)))
        if gs["current_round"]["discards_left"] <= 0:
            legal = [a for a in legal if not isinstance(a, Discard)]
        # consumables the game says it can use right now (targets aside)
        for i, c in enumerate(gs["consumables"]):
            if getattr(c, "_usable", True) and not any(isinstance(a, UseConsumable) and a.card_index == i for a in legal):
                legal.append(UseConsumable(i))
        _ = n
    if ph == "pack_opening":
        # live pack: Spectral picks are allowed in the real game
        if not any(isinstance(a, PickPackCard) for a in legal):
            full = len(gs["jokers"]) >= gs["joker_slots"]
            for i, c in enumerate(gs["pack_cards"]):
                if full and c.ability.get("set") == "Joker" and not (c.edition or {}).get("negative"):
                    continue
                legal.append(PickPackCard(i))
        if not any(isinstance(a, SkipPack) for a in legal):
            legal.append(SkipPack())
    return legal


def execute(b: Bridge, gs: dict, a) -> None:
    hid = lambda idxs: [gs["hand"][i]._id for i in idxs]
    if isinstance(a, SelectBlind):
        b.call("select_blind")
    elif isinstance(a, SkipBlind):
        b.call("skip_blind")
    elif isinstance(a, (PlayHand, Discard)):
        b.call("select_hand_cards", {"card_ids": hid(a.card_indices)})
        b.call("play_hand" if isinstance(a, PlayHand) else "discard_hand")
    elif isinstance(a, UseConsumable):
        params = {"card_id": gs["consumables"][a.card_index]._id}
        if a.target_indices:
            params["targets"] = hid(a.target_indices)
        b.call("use_consumable", params)
    elif isinstance(a, BuyCard):
        c = gs["shop_cards"][a.shop_index]
        setn = c.ability.get("set", "") if isinstance(c.ability, dict) else ""
        b.call("buy_card" if setn in ("Joker", "Default", "Enhanced") else "buy_consumable", {"card_id": c._id})
    elif isinstance(a, RedeemVoucher):
        b.call("buy_voucher", {"card_id": gs["shop_vouchers"][a.card_index]._id})
    elif isinstance(a, OpenBooster):
        b.call("buy_booster", {"card_id": gs["shop_boosters"][a.card_index]._id})
    elif isinstance(a, Reroll):
        b.call("reroll_shop")
    elif isinstance(a, NextRound):
        b.call("leave_shop")
    elif isinstance(a, SellCard):
        area = gs["jokers"] if a.area == "jokers" else gs["consumables"]
        b.call("sell_card", {"card_id": area[a.card_index]._id})
    elif isinstance(a, PickPackCard):
        params = {"card_id": gs["pack_cards"][a.card_index]._id}
        if a.target_indices:
            params["targets"] = hid(a.target_indices)
        b.call("select_booster_card", params)
    elif isinstance(a, SkipPack):
        b.call("skip_booster")
    elif isinstance(a, CashOut):
        b.call("cash_out")
    elif isinstance(a, (SwapJokersLeft, SwapJokersRight)):
        ids = [j._id for j in gs["jokers"]]
        i = a.idx
        jdx = i - 1 if isinstance(a, SwapJokersLeft) else i + 1
        ids[i], ids[jdx] = ids[jdx], ids[i]
        b.call("reorder_jokers", {"card_ids": ids})
    else:
        raise ValueError(f"cannot execute {a!r}")


def wait_decision(b: Bridge, timeout: float = 20.0) -> dict:
    deadline = time.time() + timeout
    p = b.state()["payload"]
    while time.time() < deadline:
        ph = p.get("phase")
        if p.get("won") and p.get("overlay_open"):
            return p
        hidden = ph == "SELECTING_HAND" and any(c.get("faced_down") for c in p.get("hand") or [])
        if ph not in TRANSIENT and not (ph == "SELECTING_HAND" and not p.get("hand")):
            decision = ph in ("SELECTING_HAND", "SHOP", "BLIND_SELECT") or ph in PACK_PHASES
            if (not decision or p.get("decision_surface")) and not (hidden and time.time() < deadline - timeout + 1.0):
                return p
        time.sleep(0.01)
        p = b.state()["payload"]
    return p


def play_run(b: Bridge, bot: Bot, args, log) -> dict:
    params = {"deck": args.deck, "stake": args.stake}
    if args.seed:
        params["seed"] = args.seed
    b.call("new_game", params, timeout=30)
    p0 = b.state()["payload"]
    wins_before = ((p0.get("engine") or {}).get("deck_wins") or {}).get(str(args.stake), 0)
    mem = {"round": 1, "skips": 0, "hands_base": 4, "discards_base": 3 if args.stake >= 5 else 4}
    if args.deck != "b_red":
        mem["discards_base"] -= 1
    t0 = time.time()
    n = errors = 0
    last_ante, max_ante, rounds_won = 1, 1, 0
    p = wait_decision(b)
    seed = p.get("seed")
    fid = []
    while n < 3000:
        ph = p.get("phase")
        if p.get("won") and ph != "GAME_OVER":
            # end_round sets G.GAME.won after the Ante-8 boss hand whether or not it cleared the
            # blind; a loss then goes to GAME_OVER. A real win is win_game() writing it to the
            # profile a moment later. So: won only when this deck's win count for the stake goes
            # up; GAME_OVER means lost. Never start the next run before one of the two.
            key = str(args.stake)
            wait_until = time.time() + 30
            recorded = False
            while time.time() < wait_until:
                if ((p.get("engine") or {}).get("deck_wins") or {}).get(key, 0) > wins_before:
                    recorded = True
                    break
                if p.get("phase") == "GAME_OVER":
                    break
                time.sleep(0.05)
                p = b.state()["payload"]
            if not recorded:
                if p.get("phase") != "GAME_OVER":
                    log(f"warning: run flagged won but neither recorded nor game over after 30s")
                ph = p.get("phase")
                max_ante = max(max_ante, p.get("ante") or 0)
                break
            log(f"WON seed={seed} ante={p.get('ante')} rounds={rounds_won} {time.time() - t0:.1f}s")
            return {"seed": seed, "won": True, "ante": p.get("ante"), "rounds": rounds_won,
                    "secs": round(time.time() - t0, 1), "actions": n, "errors": errors}
        if ph in ("GAME_OVER", "MENU"):
            break
        if ph == "ROUND_EVAL":
            r_now = (p.get("engine") or {}).get("round")
            if r_now is None or r_now != mem.get("evaluated_round"):
                rounds_won += 1
                mem["round"] += 1
                mem["evaluated_round"] = r_now
            try:
                b.call("cash_out")
            except BridgeError as e:
                log(f"cash_out: {e}")
                time.sleep(0.05)
            p = wait_decision(b)
            continue
        gs = build_gs(p, mem)
        if gs is None:
            time.sleep(0.02)
            p = wait_decision(b)
            continue
        if gs["phase"] == "selecting_hand" and gs.get("round_resets"):
            if gs["current_round"]["hands_played"] == 0 and gs["current_round"]["discards_used"] == 0 \
                    and gs["blind"].key in ("bl_small", "bl_big"):
                mem["hands_base"] = gs["current_round"]["hands_left"]
                mem["discards_base"] = gs["current_round"]["discards_left"]
        legal = legal_for(gs, p)
        try:
            a = bot.act(gs, legal)
        except Exception:  # noqa: BLE001
            log("policy error: " + traceback.format_exc(limit=4))
            a = next((x for x in legal if isinstance(x, (PlayHand, NextRound, SelectBlind, SkipPack))), legal[0])
        pred = None
        if isinstance(a, PlayHand):
            pred = getattr(bot, "last_plays", {}).get(tuple(sorted(a.card_indices)))
            before = gs.get("chips", 0)
        try:
            execute(b, gs, a)
            if isinstance(a, SkipBlind):
                mem["skips"] += 1
        except BridgeError as e:
            errors += 1
            log(f"refused {a!r}: {e}")
            fb = next((x for x in legal if isinstance(x, (NextRound, SelectBlind, SkipPack))), None)
            if fb is None and gs["phase"] == "selecting_hand":
                fb = PlayHand(tuple(range(min(5, len(gs["hand"])))))
            if fb is not None and errors < 200:
                try:
                    execute(b, gs, fb)
                except BridgeError as e2:
                    log(f"fallback refused {fb!r}: {e2}")
        n += 1
        p = wait_decision(b)
        if pred is not None:
            r2 = p.get("round") or {}
            got = r2.get("chips_scored")
            if p.get("phase") == "SELECTING_HAND" and isinstance(got, (int, float)):
                fid.append((pred, got - before))
                if abs(pred - (got - before)) > max(2, 0.02 * pred):
                    log(f"score mismatch: predicted {pred}, real {got - before} ({[j.center_key for j in gs['jokers']]}, blind {gs['blind'].key})")
        max_ante = max(max_ante, p.get("ante") or 1)
    ok = sum(1 for x, y in fid if abs(x - y) <= max(2, 0.02 * x))
    log(f"score predictions exact {ok}/{len(fid)}")
    log(f"LOST seed={seed} ante={max_ante} rounds={rounds_won} {time.time() - t0:.1f}s actions={n}")
    return {"seed": seed, "won": False, "ante": max_ante, "rounds": rounds_won, "secs": round(time.time() - t0, 1),
            "actions": n, "errors": errors}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--stake", type=int, default=8)
    ap.add_argument("--deck", default="b_checkered")
    ap.add_argument("--seed", default=None)
    ap.add_argument("--llm", default=None, help="deepseek: let DeepSeek make shop/pack/blind choices")
    ap.add_argument("--out", default=os.path.join(os.path.dirname(__file__), "runs", "live.jsonl"))
    ap.add_argument("--verbose", action="store_true")
    a = ap.parse_args()
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    log = lambda s: print(time.strftime("%H:%M:%S"), s, flush=True)
    advisor = None
    if a.llm:
        from .llm import Advisor
        advisor = Advisor(a.llm, log=log)
    b = Bridge(timeout=60)
    for i in range(a.runs):
        bot = Bot(advisor=advisor, seed=i, log=(log if a.verbose else None))
        r = play_run(b, bot, a, log)
        r["stake"], r["deck"], r["llm"] = a.stake, a.deck, a.llm
        if advisor:
            r["llm_calls"], r["llm_secs"] = advisor.calls, round(advisor.secs, 1)
            advisor.calls, advisor.secs = 0, 0.0
        with open(a.out, "a", encoding="utf8") as f:
            f.write(json.dumps(r) + "\n")
        if r["won"]:
            try:
                b.call("go_to_menu", timeout=30)
            except BridgeError:
                pass


if __name__ == "__main__":
    main()
