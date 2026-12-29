# goldbot — a Balatro Gold Stake bot (rules + optional DeepSeek)

A standalone bot for real Balatro, no MCP: it talks to the balatro-agent mod over its named pipe
(`laya_player/bridge.py`). The same policy runs in the [jackdaw](https://github.com/TylerFlar/jackdaw-balatro)
simulator for tuning (about 1-2 s of CPU per run) and in the real game (see "Speed" below).

```
goldbot/
  mod/turbo/   SMODS mod: fast-forward (N game updates per frame, high game speed, no sound), F6 toggles;
  policy.py    Bot.act(gs, legal) -> jackdaw Action  (hand play, shop, packs, blinds)
  score.py     exact scoring through jackdaw's pipeline + a fast approximate scorer
  live.py      real game: payload -> jackdaw state, action -> RPC; run loop
  llm.py       DeepSeek advisor for shop / pack / skip choices (hand play stays exact)
  simrun.py    many simulated runs in parallel;  analyze.py  where runs die
```

## Setup

1. Balatro with Steamodded + Lovely and [balatro-agent](https://github.com/Arcadi4/balatro-agent) v0.2.6, patched first with
   `mod/balatro-agent.patch` from [laya-balatro](https://github.com/StevenLi-phoenix/laya-balatro), then with
   `goldbot/mod/balatro-agent-engine-state.patch` from here.
2. Copy `goldbot/mod/turbo` to `%APPDATA%\Balatro\Mods\turbo`. Edit `turbo.cfg`:
   `on=1` / `steps=40` (updates per frame) / `speed=64` (GAMESPEED while on).
   F6 in game toggles turbo (play normally with it off).
3. Python env (from `balatro/`, the parent of this folder):
   `uv venv .venv --python 3.12 && uv pip install --python .venv/Scripts/python.exe pywin32 numpy requests "jackdaw @ git+https://github.com/TylerFlar/jackdaw-balatro@e66de78"`

## Run

```
.venv/Scripts/python.exe -m goldbot.simrun --n 256 --stake 8 --out runs.jsonl   # simulator
.venv/Scripts/python.exe goldbot/analyze.py runs.jsonl
.venv/Scripts/python.exe -m goldbot.live --runs 10 --stake 8                       # real game, rules only
$env:DEEPSEEK_API_KEY="..."; .venv/Scripts/python.exe -m goldbot.live --runs 1 --llm deepseek
```

Live results append to `goldbot/runs/live.jsonl` (seed, won, ante, rounds, seconds, actions).

## How it decides

- **Hand**: the best plays are scored exactly (all jokers, boss, levels, enhancements). If one clears the
  blind it is played. Otherwise each discard option (keep a flush draw, a straight window, the kinds, the
  best play's core, ...) is valued by 24 random draws from the deck's composition (never its order); the bot
  discards when that beats playing now and it is not keeping pace.
- **Power**: mean best exact score over 10 fixed random 8-card draws of the whole deck with the current
  jokers and levels. A joker's value = 2·ln(power with / power without) + a future bonus (scaling and
  economy jokers) − sticker penalties. Replacement compares against the weakest owned joker.
- **Shop**: use planets; buy the best-scoring option over a threshold while keeping a per-ante money
  reserve for interest (breaking it costs a higher threshold); reroll a few times while jokers are wanted;
  order jokers (+mult left, xMult right).
- **DeepSeek** (`--llm deepseek`): sees the state and the bot's valued options at shop, pack and blind-skip
  decisions and picks one; errors fall back to the rule choice. Hand plays never call the API.

## Results (Gold Stake, simulator)

Mean round reached (Ante 8 boss = round 24); 96 or 192 runs per line; jackdaw's own `smart_agent` reaches 5.2.

| deck / config | runs | wins | mean round |
|---|---|---|---|
| Red, default | 96 | 0 | 7.8 |
| Red, laya rollout search for hand play (125 s/run; needs `laya_player/search.py` from laya-balatro) | 48 | 0 | 8.5 |
| Painted | 96 / 192 | 1 / 0 | 9.5 / 9.3 |
| **Checkered** (default deck) | 192 | 0 | 9.8 |
| Checkered + late spending (default cfg) | 192 | 0 | 10.0 |
| Checkered + rich_reroll 8 | 192 | 1 | 9.8 |
| Checkered, power_draws 20 / rerolls 6 / skip_margin 1.5 | 192 | 0 | 9.9 / 9.8 / 9.3 |
| Checkered, high Telescope + Celestial value | 192 | 0 | 9.2 / 8.9 |

Other decks (96 runs): Blue 7.9, Plasma 8.2, Abandoned 8.3, Yellow 7.9, Magic 6.7, Nebula 6.5, Zodiac 6.9,
Anaglyph 6.6, Ghost 6.7, Green 6.6, Black 5.4. Most runs die in Ante 3-5: the bot's power grows about 3x per
ante while Gold blinds grow 3-4x, and it rarely finds the xMult jokers it needs. Gold Stake wins are rare
(about 1 in 200 simulated runs).

Simulator win rate by stake, Checkered (96 runs each): White 11.5%, Red 7.3%, Green and above 0%.
Painted, Red stake (192 runs): 2.6%.

## Results (real game, unseeded runs, 2026-12-12)

| deck / stake | runs | wins | mean s/run |
|---|---|---|---|
| Checkered / Black | 9 | 0 | 48 |
| Painted / Red | 70 | 0 | 28 |

Two Painted runs reached the Ante 8 boss and were first logged as wins; they were losses. `end_round`
sets `G.GAME.won` after the Ante 8 boss hand whether or not the blind was cleared, and a loss then goes
to GAME_OVER (the profile shows 70 Red-stake losses for these 70 runs). `live.py` now counts a win only
when the deck's win count for the stake goes up in the profile, and GAME_OVER as a loss.

892 of 1062 hand scores were predicted exactly; the rest involve Misprint (random) or face-down cards
(The Wheel, Amber Acorn), which the bot is not allowed to see.

Optional cfg keys (`--cfg '{...}'`): `rich_reroll`, `shape_suit`, `skip_margin`, `celestial_value`,
`voucher_over`, `hand: "search"`, plus the defaults in `Bot.__init__`.
