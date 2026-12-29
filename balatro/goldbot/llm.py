"""DeepSeek advisor: takes over the strategic choices (shop, packs, skipping blinds). Hand play stays
with the exact-score search in policy.py: it is fast and an LLM adds nothing there.

Each call shows the model the run's state and the bot's options with the values the bot computed
(power gain, cost, money left); the model answers with one option number. Any error, timeout or
unparsable reply falls back to the rule choice, so a run never stalls on the API.

Env: DEEPSEEK_API_KEY (required), DEEPSEEK_MODEL (default deepseek-chat),
     DEEPSEEK_BASE_URL (default https://api.deepseek.com).
"""
from __future__ import annotations

import json
import os
import re
import time

import requests

from .score import val

SYSTEM = (
    "You are an expert Balatro player advising a bot on Gold Stake (the hardest stake: blinds scale fast, "
    "Small Blind pays nothing, one fewer discard, shop jokers can be Eternal/Perishable/Rental). "
    "Winning needs a scoring engine that reaches ~400,000 chips by Ante 8: prioritize xMult jokers and "
    "scaling jokers early, keep the economy healthy (interest up to $25), focus planets on one or two hand types. "
    "You will get the state and numbered options with the bot's computed values (value = estimated gain in "
    "log-power units; higher is better). Answer ONLY with JSON: {\"choice\": <number>, \"why\": \"<10 words\"}."
)


class Advisor:
    def __init__(self, provider: str = "deepseek", log=None, timeout: float = 30.0):
        if provider != "deepseek":
            raise ValueError("only deepseek is supported")
        self.key = os.environ.get("DEEPSEEK_API_KEY")
        if not self.key:
            raise RuntimeError("DEEPSEEK_API_KEY is not set")
        self.model = os.environ.get("DEEPSEEK_MODEL", "deepseek-chat")
        self.url = os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/") + "/chat/completions"
        self.log = log or (lambda *a: None)
        self.timeout = timeout
        self.calls = 0
        self.secs = 0.0
        self.tokens = [0, 0]

    # ------------------------------------------------------------------ transport
    def _ask(self, prompt: str, n: int) -> int | None:
        t = time.time()
        try:
            r = requests.post(self.url, timeout=self.timeout, headers={"Authorization": f"Bearer {self.key}"},
                              json={"model": self.model, "temperature": 0.2, "max_tokens": 200,
                                    "response_format": {"type": "json_object"},
                                    "messages": [{"role": "system", "content": SYSTEM},
                                                 {"role": "user", "content": prompt}]})
            r.raise_for_status()
            d = r.json()
            u = d.get("usage") or {}
            self.tokens[0] += u.get("prompt_tokens", 0)
            self.tokens[1] += u.get("completion_tokens", 0)
            txt = d["choices"][0]["message"]["content"]
        except Exception as e:  # noqa: BLE001
            self.log(f"deepseek error: {e}")
            return None
        finally:
            self.calls += 1
            self.secs += time.time() - t
        try:
            k = int(json.loads(txt)["choice"])
        except Exception:  # noqa: BLE001
            m = re.search(r"\d+", txt or "")
            k = int(m.group()) if m else None
        if k is None or not 0 <= k < n:
            return None
        self.log(f"deepseek -> {k}: {txt.strip()[:120]}")
        return k

    # ------------------------------------------------------------------ state text
    def _state(self, gs: dict, bot) -> str:
        rr = gs["round_resets"]
        js = ", ".join(f"{j.center_key}{'(' + next(iter(j.edition)) + ')' if isinstance(j.edition, dict) and j.edition else ''}"
                       f"{' eternal' if j.eternal else ''}{' rental' if j.rental else ''}"
                       for j in gs.get("jokers", [])) or "none"
        hl = gs["hand_levels"]
        lv = ", ".join(f"{h} L{hl.get_state(h).level}" for h in
                       ("Flush", "Straight", "Full House", "Three of a Kind", "Two Pair", "Pair", "High Card",
                        "Four of a Kind") if hl.get_state(h).level > 1) or "all level 1"
        cons = ", ".join(c.center_key for c in gs.get("consumables", [])) or "none"
        p = bot.power(gs)
        return (f"Ante {rr['ante']}, money ${gs.get('dollars', 0)}, jokers [{js}] "
                f"({len(gs.get('jokers', []))}/{gs.get('joker_slots', 5)} slots), consumables [{cons}], "
                f"hand levels: {lv}. Main hand types: {', '.join(bot.focus)}. "
                f"Estimated score per hand now: {p:.0f}; this ante's boss needs about {bot._boss_target(gs)}.")

    # ------------------------------------------------------------------ decisions
    def shop(self, gs: dict, bot, opts: list[dict], reserve: int):
        money = gs.get("dollars", 0)
        lines = [f"{i}: {o['desc']} - cost ${o['cost']}, value {o['value']:.2f}" for i, o in enumerate(opts)
                 if o["cost"] <= money]
        idx = [i for i, o in enumerate(opts) if o["cost"] <= money]
        if not idx:
            return None
        lines.append(f"{len(idx)}: buy nothing more (reroll/leave per the bot's rules)")
        prompt = (self._state(gs, bot) + f"\nShop (keeping ${reserve} for interest is the bot's default):\n"
                  + "\n".join(lines))
        k = self._ask(prompt, len(idx) + 1)
        if k is None:
            return None
        return "leave" if k == len(idx) else opts[idx[k]]

    def pack(self, gs: dict, bot, opts: list[dict]):
        lines = [f"{i}: {o['desc']} - value {o['value']:.2f}" for i, o in enumerate(opts)]
        lines.append(f"{len(opts)}: skip the pack")
        k = self._ask(self._state(gs, bot) + f"\nBooster pack ({gs.get('pack_type', '')}), pick one:\n" + "\n".join(lines),
                      len(opts) + 1)
        if k is None:
            return None
        return "skip" if k == len(opts) else opts[k]["action"]

    def blind(self, gs: dict, bot, info: dict):
        cur = gs.get("blind_on_deck")
        prompt = (self._state(gs, bot) + f"\nBlind select: {cur} blind. Skipping gives tag {info['tag']} "
                  f"(bot's tag value {info['skip']:.2f}) but loses the blind's reward and one shop. "
                  f"Estimated (score per hand x hands) / next blind target = {info['margin']:.2f}.\n"
                  "0: play the blind\n1: skip it for the tag")
        k = self._ask(prompt, 2)
        return None if k is None else ("skip" if k == 1 else "play")


__all__ = ["Advisor", "val"]
