import unittest

from dk2agent.reward import RewardConfig, TimeCostCurriculum, bfs_distance


class RewardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.config = RewardConfig(0.9, 0.5, 12, 5, 10, 1)

    def test_distance_uses_shortest_walkable_route_from_any_squad_cell(self) -> None:
        walkable = {(0, 0), (0, 1), (1, 1), (2, 1), (2, 0), (8, 8)}
        self.assertEqual(bfs_distance(walkable, {(0, 0), (0, 1)}, {(2, 0)}), 3)
        self.assertEqual(bfs_distance(walkable, {(0, 0)}, {(8, 8)}), len(walkable))

    def test_running_reward_follows_the_potential_difference(self) -> None:
        reward, terminal = self.config.step(
            distance_before=4, distance_after=2, delta_game_s=0.25, time_cost=0.8,
        )
        self.assertAlmostEqual(reward, -0.2 + 0.9 * -1 - -2)
        self.assertFalse(terminal)

    def test_damage_or_timeout_overrides_a_simultaneous_win(self) -> None:
        step = dict(distance_before=4, distance_after=None, delta_game_s=0.25, time_cost=0.8)
        self.assertEqual(self.config.step(**step, won=True), (13.8, True))
        self.assertEqual(self.config.step(**step, won=True, damage=True), (-3.2, True))
        self.assertEqual(self.config.step(**step, won=True, timed_out=True), (-3.2, True))

    def test_terminal_gap_must_exceed_maximum_time_cost(self) -> None:
        with self.assertRaisesRegex(ValueError, "must exceed"):
            RewardConfig(0.9, 0.5, 5, 5, 10, 1)

    def test_curriculum_waits_for_above_eighty_percent_then_ramps(self) -> None:
        curriculum = TimeCostCurriculum(self.config)
        self.assertEqual(curriculum.update(100, verified_success_rate=0.80), 0)
        self.assertEqual(curriculum.update(200), 0)
        self.assertEqual(curriculum.update(250, verified_success_rate=0.81), 0)
        self.assertEqual(curriculum.update(1_000_250, verified_success_rate=0.79), 0.5)
        self.assertEqual(curriculum.update(2_000_250), self.config.max_time_cost)
        self.assertEqual(curriculum.update(2_100_250), self.config.max_time_cost)
        with self.assertRaisesRegex(ValueError, "nondecreasing"):
            curriculum.update(2_000_250)
