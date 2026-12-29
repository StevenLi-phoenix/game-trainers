import unittest

from dk2agent.obs import (
    EntityKind,
    LastSighting,
    Phase,
    ScreenEntity,
    ScreenFrame,
    VisibleState,
    VisibleStateBuilder,
)
from dk2agent.raster import RASTER_CHANNELS, build_rasters


class RasterTests(unittest.TestCase):
    def test_uses_friendly_centered_screen_coordinates(self) -> None:
        entities = (
            ScreenEntity("friend-1", EntityKind.TROOPER, 6, 6, hp_display=70),
            ScreenEntity("friend-2", EntityKind.TROOPER, 8, 6),
            ScreenEntity("opponent", EntityKind.ENEMY, 10, 4),
            ScreenEntity("outside-crop", EntityKind.WINDOW, 19, 6),
        )
        frame = ScreenFrame(1, (20, 20), "f1", entities, Phase.RUNNING, 0.25)

        first, second = build_rasters(
            VisibleStateBuilder().observe(frame), size=5, pixels_per_cell=2
        )
        first_planes = dict(zip(RASTER_CHANNELS, first.channels, strict=True))
        second_planes = dict(zip(RASTER_CHANNELS, second.channels, strict=True))

        self.assertEqual((first.trooper_id, second.trooper_id), ("friend-1", "friend-2"))
        self.assertEqual(first_planes["self"][2 * 5 + 2], 1)
        self.assertEqual(first_planes["teammate"][2 * 5 + 3], 1)
        self.assertEqual(first_planes["enemy"][1 * 5 + 4], 1)
        self.assertEqual(second_planes["teammate"][2 * 5 + 1], 1)
        self.assertEqual(second_planes["enemy"][1 * 5 + 3], 1)
        self.assertFalse(any(first_planes["window"]))
        self.assertEqual(first.hp_display, 70)
        self.assertIsNone(second.hp_display)
        self.assertEqual(first.displayed_game_time_s, 0.25)

    def test_keeps_history_distinct_and_decays_last_visible_enemy_point(self) -> None:
        builder = VisibleStateBuilder()
        friendly = ScreenEntity("friend", EntityKind.TROOPER, 0, 0)
        opponent = ScreenEntity("opponent", EntityKind.ENEMY, 1, 0)
        door = ScreenEntity("door", EntityKind.DOOR, 1, 1)
        seen = ScreenFrame(1, (4, 4), "seen", (friendly, opponent, door), Phase.RUNNING)
        unseen = ScreenFrame(2, (4, 4), "unseen", (friendly,), Phase.RUNNING)
        expired = ScreenFrame(5, (4, 4), "expired", (friendly,), Phase.RUNNING)
        builder.observe(seen)

        (lost,) = build_rasters(
            builder.observe(unseen), size=3, pixels_per_cell=1, history_half_life_s=1
        )
        planes = dict(zip(RASTER_CHANNELS, lost.channels, strict=True))
        self.assertEqual(planes["enemy"], (0,) * 9)
        self.assertEqual(planes["enemy_last_seen"], (0, 0, 0, 0, 0, 0.5, 0, 0, 0))
        self.assertEqual(planes["door"], (0,) * 9)
        self.assertEqual(planes["in_viewport"], (0, 0, 0, 0, 1, 1, 0, 1, 1))
        (stale,) = build_rasters(builder.observe(expired), size=3, pixels_per_cell=1)
        self.assertFalse(any(stale.channels[RASTER_CHANNELS.index("enemy_last_seen")]))

    def test_rejects_raw_snapshots_and_inconsistent_history(self) -> None:
        enemy = ScreenEntity("opponent", EntityKind.ENEMY, 1, 1)
        frame = ScreenFrame(1, (5, 5), "one", (enemy,), Phase.RUNNING)
        with self.assertRaises(TypeError):
            build_rasters({"frame": frame, "hidden_entities": (enemy,)})
        with self.assertRaises(TypeError):
            VisibleState(frame, ({"entity": enemy, "age_s": 1},))
        with self.assertRaises(ValueError):
            VisibleState(frame, (LastSighting(enemy, 1),))
        with self.assertRaises(ValueError):
            LastSighting(enemy, -1)
        self.assertEqual(build_rasters(VisibleState(frame, ())), ())


if __name__ == "__main__":
    unittest.main()
