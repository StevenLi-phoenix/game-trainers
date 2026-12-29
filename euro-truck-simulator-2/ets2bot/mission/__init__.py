"""Mission layer (docs/architecture.md §2.6, §3.8).

Modules:
  * observe.py  - StateEstimator: the observable facets of §2.6.1, recomputed every tick (P7);
  * screens.py  - RealScreen / FakeScreen (§3.1 ScreenLike) and the screen signature table (P7);
  * machine.py, table.py, goals.py - the state machine, its transition table and the goals (P8).

This package init imports nothing, so each module can be imported on its own.
"""
