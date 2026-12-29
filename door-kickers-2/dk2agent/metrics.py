"""Aggregate episode results without promoting visual estimates to exact evidence."""

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from math import isfinite
from statistics import median


class EpisodeOutcome(StrEnum):
    UNKNOWN = "unknown"
    WON = "won"
    LOST = "lost"
    TIMEOUT = "timeout"


class DamageEvidence(StrEnum):
    UNKNOWN = "unknown"
    NO_VISIBLE_DAMAGE = "no_visible_damage"
    VISIBLE_DAMAGE = "visible_damage"
    VERIFIED_ZERO_DAMAGE = "verified_zero_damage"
    VERIFIED_DAMAGE = "verified_damage"


class TimeSource(StrEnum):
    WALL_CLOCK = "wall_clock"
    DISPLAYED_GAME_CLOCK = "displayed_game_clock"
    EXACT_GAME_CLOCK = "exact_game_clock"


@dataclass(frozen=True, slots=True)
class EpisodeResult:
    """A recorded outcome and references supporting all asserted run conditions."""

    episode_id: str
    outcome: EpisodeOutcome = EpisodeOutcome.UNKNOWN
    damage: DamageEvidence = DamageEvidence.UNKNOWN
    realtime_1x: bool | None = None
    duration_s: float | None = None
    time_source: TimeSource | None = None
    evidence: tuple[str, ...] = ()
    no_pause: bool | None = None

    def __post_init__(self) -> None:
        if type(self.episode_id) is not str or not self.episode_id.strip():
            raise ValueError("episode_id must be a nonempty string")
        if type(self.outcome) is not EpisodeOutcome:
            raise TypeError("outcome must be an EpisodeOutcome")
        if type(self.damage) is not DamageEvidence:
            raise TypeError("damage must be a DamageEvidence")
        if self.realtime_1x is not None and type(self.realtime_1x) is not bool:
            raise TypeError("realtime_1x must be a bool or None")
        if self.no_pause is not None and type(self.no_pause) is not bool:
            raise TypeError("no_pause must be a bool or None")
        if (self.duration_s is None) != (self.time_source is None):
            raise ValueError("duration and its source must be provided together")
        if self.duration_s is not None:
            if type(self.time_source) is not TimeSource:
                raise TypeError("time_source must be a TimeSource")
            if not isfinite(self.duration_s) or self.duration_s < 0:
                raise ValueError("duration must be finite and nonnegative")
        if type(self.evidence) is not tuple or any(
            type(reference) is not str or not reference.strip() for reference in self.evidence
        ):
            raise ValueError("evidence must be a tuple of nonempty references")
        if not self.evidence and (
            self.damage in {DamageEvidence.VERIFIED_ZERO_DAMAGE, DamageEvidence.VERIFIED_DAMAGE}
            or self.time_source is TimeSource.EXACT_GAME_CLOCK
        ):
            raise ValueError("verified damage or exact time requires an evidence reference")


@dataclass(frozen=True, slots=True)
class EvaluationSummary:
    attempted: int
    verified_successes: int
    verified_failures: int
    unknown: int
    wins_without_visible_damage: int
    exact_timed_successes: int
    exact_median_s: float | None
    exact_best_s: float | None

    @property
    def verified_episodes(self) -> int:
        return self.verified_successes + self.verified_failures

    @property
    def success_rate(self) -> float | None:
        if self.attempted == 0 or self.unknown:
            return None
        return self.verified_successes / self.attempted

    @property
    def gate_passed(self) -> bool:
        return (
            self.attempted == 50
            and self.unknown == 0
            and self.verified_successes >= 45
            and self.exact_timed_successes == self.verified_successes
        )


def summarize(results: Iterable[EpisodeResult]) -> EvaluationSummary:
    """Score evidenced 1× outcomes with no pauses, and retain unknown attempts."""

    seen = set()
    verified_successes = verified_failures = unknown = wins_without_visible_damage = 0
    exact_times: list[float] = []
    for result in results:
        if result.episode_id in seen:
            raise ValueError(f"duplicate episode: {result.episode_id}")
        seen.add(result.episode_id)

        if (
            result.outcome is EpisodeOutcome.WON
            and result.damage is DamageEvidence.NO_VISIBLE_DAMAGE
        ):
            wins_without_visible_damage += 1
        if result.realtime_1x is not True or result.no_pause is not True or not result.evidence:
            unknown += 1
        elif (
            result.outcome in {EpisodeOutcome.LOST, EpisodeOutcome.TIMEOUT}
            or result.damage is DamageEvidence.VERIFIED_DAMAGE
        ):
            verified_failures += 1
        elif (
            result.outcome is EpisodeOutcome.WON
            and result.damage is DamageEvidence.VERIFIED_ZERO_DAMAGE
        ):
            verified_successes += 1
            if result.time_source is TimeSource.EXACT_GAME_CLOCK and result.duration_s is not None:
                exact_times.append(result.duration_s)
        else:
            unknown += 1

    timings_complete = bool(exact_times) and len(exact_times) == verified_successes and unknown == 0
    return EvaluationSummary(
        attempted=len(seen),
        verified_successes=verified_successes,
        verified_failures=verified_failures,
        unknown=unknown,
        wins_without_visible_damage=wins_without_visible_damage,
        exact_timed_successes=len(exact_times),
        exact_median_s=median(exact_times) if timings_complete else None,
        exact_best_s=min(exact_times) if timings_complete else None,
    )
