from dataclasses import replace
import unittest

from dk2agent.metrics import (
    DamageEvidence,
    EpisodeOutcome,
    EpisodeResult,
    TimeSource,
    summarize,
)
from dk2agent.obs import EntityKind, Phase, ScreenEntity, ScreenFrame, VisibleStateBuilder


class ScreenObservationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.builder = VisibleStateBuilder(max_age_s=2)
        self.enemy = ScreenEntity("screen-track-1", EntityKind.ENEMY, 5, 7)
        self.first = ScreenFrame(1, (20, 20), "frame-1", (self.enemy,), Phase.RUNNING)

    def test_rejects_raw_snapshots_offscreen_points_and_enemy_hp(self) -> None:
        with self.assertRaises(TypeError):
            self.builder.observe({"hidden_entities": (self.enemy,)})
        with self.assertRaises(TypeError):
            replace(self.first, entities=({"visible": False, "entity": self.enemy},))
        with self.assertRaises(ValueError):
            replace(self.first, entities=(replace(self.enemy, x=20),))
        with self.assertRaises(ValueError):
            replace(self.enemy, hp_display=90)

    def test_lost_sighting_contains_only_the_previous_screen_location(self) -> None:
        first = self.builder.observe(self.first)
        second = replace(self.first, captured_at_s=2, screenshot_id="frame-2", entities=())
        self.assertEqual(first.last_seen, ())
        lost = self.builder.observe(second)
        self.assertEqual(lost.frame.entities, ())
        self.assertEqual(lost.last_seen[0].entity, self.enemy)
        self.assertEqual(lost.last_seen[0].age_s, 1)

        expired = self.builder.observe(replace(second, captured_at_s=3.1, screenshot_id="frame-3"))
        self.assertEqual(expired.last_seen, ())

    def test_reappearance_replaces_history_and_reset_removes_it(self) -> None:
        self.builder.observe(self.first)
        moved = replace(self.enemy, x=11, y=12)
        second = replace(self.first, captured_at_s=2, screenshot_id="frame-2", entities=(moved,))
        self.assertEqual(self.builder.observe(second).last_seen, ())
        third = replace(second, captured_at_s=3, screenshot_id="frame-3", entities=())
        self.assertEqual(self.builder.observe(third).last_seen[0].entity, moved)
        self.builder.reset()
        self.assertEqual(self.builder.observe(third).last_seen, ())

    def test_mission_boundary_and_viewport_change_drop_history(self) -> None:
        self.builder.observe(self.first)
        ready = ScreenFrame(2, (20, 20), "ready", phase=Phase.READY)
        self.assertEqual(self.builder.observe(ready).last_seen, ())
        running = replace(ready, captured_at_s=3, screenshot_id="start", phase=Phase.RUNNING)
        self.assertEqual(self.builder.observe(running).last_seen, ())
        next_sighting = replace(self.first, captured_at_s=4, screenshot_id="frame-4")
        self.builder.observe(next_sighting)
        resized = replace(running, captured_at_s=5, viewport=(25, 25), screenshot_id="resize")
        self.assertEqual(self.builder.observe(resized).last_seen, ())


class EpisodeMetricsTests(unittest.TestCase):
    def test_a_screen_only_win_cannot_contribute_to_exact_scoring(self) -> None:
        result = EpisodeResult(
            "screen-1", EpisodeOutcome.WON, DamageEvidence.NO_VISIBLE_DAMAGE,
            True, 8, TimeSource.DISPLAYED_GAME_CLOCK, ("frame-1",), no_pause=True,
        )
        summary = summarize([result])
        self.assertEqual(summary.attempted, 1)
        self.assertEqual(summary.verified_episodes, 0)
        self.assertEqual(summary.unknown, 1)
        self.assertEqual(summary.wins_without_visible_damage, 1)
        self.assertIsNone(summary.success_rate)
        self.assertIsNone(summary.exact_median_s)
        self.assertIsNone(summary.exact_best_s)

    def test_verified_evidence_requires_a_source_reference(self) -> None:
        with self.assertRaises(ValueError):
            EpisodeResult("no-proof", damage=DamageEvidence.VERIFIED_ZERO_DAMAGE)
        with self.assertRaises(ValueError):
            EpisodeResult("no-proof", duration_s=8, time_source=TimeSource.EXACT_GAME_CLOCK)

    def test_exact_evaluation_threshold_and_timings(self) -> None:
        wins = [
            EpisodeResult(
                f"win-{index}", EpisodeOutcome.WON, DamageEvidence.VERIFIED_ZERO_DAMAGE,
                True, 10 + index, TimeSource.EXACT_GAME_CLOCK, (f"evidence-{index}",),
                no_pause=True,
            )
            for index in range(45)
        ]
        failures = [
            EpisodeResult(
                f"timeout-{index}", EpisodeOutcome.TIMEOUT, realtime_1x=True,
                evidence=(f"timeout-log-{index}",), no_pause=True,
            )
            for index in range(5)
        ]
        summary = summarize([*wins, *failures])
        self.assertEqual(summary.verified_episodes, 50)
        self.assertAlmostEqual(summary.success_rate, 0.9)
        self.assertEqual(summary.exact_best_s, 10)
        self.assertEqual(summary.exact_median_s, 32)
        self.assertTrue(summary.gate_passed)

        wins[0] = replace(wins[0], time_source=TimeSource.WALL_CLOCK)
        incomplete = summarize([*wins, *failures])
        self.assertIsNone(incomplete.exact_median_s)
        self.assertIsNone(incomplete.exact_best_s)
        self.assertFalse(incomplete.gate_passed)

    def test_ambiguous_speed_cannot_contribute_to_verified_count(self) -> None:
        result = EpisodeResult(
            "timeout-1", EpisodeOutcome.TIMEOUT, evidence=("timeout-log",), no_pause=True,
        )
        self.assertEqual(summarize([result]).unknown, 1)

    def test_pause_evidence_is_required_even_for_timeout(self) -> None:
        timeout = EpisodeResult(
            "timeout", EpisodeOutcome.TIMEOUT, realtime_1x=True, evidence=("timeout-log",),
        )
        self.assertEqual(summarize([timeout]).unknown, 1)
        self.assertEqual(summarize([replace(timeout, no_pause=False)]).unknown, 1)
        self.assertEqual(summarize([replace(timeout, no_pause=True, evidence=())]).unknown, 1)
        self.assertEqual(summarize([replace(timeout, no_pause=True)]).verified_failures, 1)

    def test_duplicate_episode_is_rejected(self) -> None:
        result = EpisodeResult("episode-1")
        with self.assertRaises(ValueError):
            summarize([result, result])
