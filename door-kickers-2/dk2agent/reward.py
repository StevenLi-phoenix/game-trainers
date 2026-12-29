"""Potential-based reward and the two-stage time-cost schedule."""

from collections import deque
from collections.abc import Set
from dataclasses import dataclass
from math import isfinite

Cell = tuple[int, int]
_NEIGHBORS = ((-1, 0), (1, 0), (0, -1), (0, 1))
_WARMUP_SUCCESS_RATE = 0.80
_RAMP_DECISIONS = 2_000_000


def bfs_distance(walkable: Set[Cell], squad: Set[Cell], targets: Set[Cell]) -> int:
    """Return the shortest grid distance, or len(walkable) if unreachable."""
    starts = squad & walkable
    if not starts:
        raise ValueError("at least one squad cell must be walkable")
    seen = set(starts)
    queue = deque((cell, 0) for cell in starts)
    while queue:
        (x, y), distance = queue.popleft()
        if (x, y) in targets:
            return distance
        for dx, dy in _NEIGHBORS:
            neighbor = (x + dx, y + dy)
            if neighbor in walkable and neighbor not in seen:
                seen.add(neighbor)
                queue.append((neighbor, distance + 1))
    return len(walkable)


@dataclass(frozen=True, slots=True)
class RewardConfig:
    gamma: float
    alpha: float
    win_bonus: float
    fail_penalty: float
    max_time_s: float
    max_time_cost: float

    def __post_init__(self) -> None:
        values = (
            self.gamma,
            self.alpha,
            self.win_bonus,
            self.fail_penalty,
            self.max_time_s,
            self.max_time_cost,
        )
        if any(not isfinite(value) for value in values):
            raise ValueError("reward parameters must be finite")
        if not 0 <= self.gamma <= 1 or self.alpha < 0 or self.max_time_cost < 0:
            raise ValueError("invalid discount, shaping scale, or time cost")
        if min(self.win_bonus, self.fail_penalty, self.max_time_s) <= 0:
            raise ValueError("terminal rewards and time limit must be positive")
        if self.win_bonus + self.fail_penalty <= self.max_time_cost * self.max_time_s:
            raise ValueError("win_bonus + fail_penalty must exceed max_time_cost * max_time_s")

    def step(
        self,
        *,
        distance_before: int,
        distance_after: int | None,
        delta_game_s: float,
        time_cost: float,
        won: bool = False,
        damage: bool = False,
        timed_out: bool = False,
    ) -> tuple[float, bool]:
        """Return (reward, terminated), with zero potential in terminal states."""
        if not isfinite(delta_game_s) or delta_game_s < 0:
            raise ValueError("delta_game_s must be finite and nonnegative")
        if not 0 <= time_cost <= self.max_time_cost:
            raise ValueError("time_cost must be within the configured range")
        failed = damage or timed_out
        terminated = failed or won
        potential_before = self._potential(distance_before)
        potential_after = 0.0 if terminated else self._potential(distance_after)
        reward = -time_cost * delta_game_s + self.gamma * potential_after - potential_before
        if failed:
            reward -= self.fail_penalty
        elif won:
            reward += self.win_bonus
        return reward, terminated

    def _potential(self, distance: int | None) -> float:
        if type(distance) is not int or distance < 0:
            raise ValueError("nonterminal potential requires a nonnegative grid distance")
        return -self.alpha * distance


class TimeCostCurriculum:
    def __init__(self, reward: RewardConfig) -> None:
        self._max_time_cost = reward.max_time_cost
        self._last_decisions = 0
        self._ramp_start: int | None = None

    def update(self, decisions: int, *, verified_success_rate: float | None = None) -> float:
        """Use confirmed evaluation outcomes, and count decisions across the run."""
        if type(decisions) is not int or decisions < self._last_decisions:
            raise ValueError("decisions must be a nondecreasing integer count")
        if verified_success_rate is not None and not 0 <= verified_success_rate <= 1:
            raise ValueError("verified_success_rate must be between zero and one")
        self._last_decisions = decisions
        if self._ramp_start is None:
            if verified_success_rate is not None and verified_success_rate > _WARMUP_SUCCESS_RATE:
                self._ramp_start = decisions
            return 0.0
        progress = min(1.0, (decisions - self._ramp_start) / _RAMP_DECISIONS)
        return self._max_time_cost * progress
