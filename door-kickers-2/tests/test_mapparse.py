from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from dk2agent.mapparse import Door, Wall, read_mission


TEMPLATES = """<Entities>
    <Entity name="Wall" type="Wall"><Wall widthMeters="0.25"/></Entity>
    <Entity name="FOV Blocker" type="Wall" hideInGame="true"/>
    <Entity name="door_frame_wood_01" type="BasicEntity"/>
    <Entity name="door_wood_01_locked" type="Door"><Door locked="true"/></Entity>
    <Entity name="window_frame" type="Window"/>
    <Entity name="window_glass" type="BasicEntity"/>
    <Entity name="Deploy Slot" type="DeploySlot"/>
    <Entity name="Alt. Spawn Point" type="AltSpawnPoint" hideInGame="true"/>
    <Entity name="Opponent" type="Human"/>
</Entities>"""

MAP = """<Map name="test_map">
    <Terrain widthMeters="6" heightMeters="6"/>
    <Scenario type="ClearHostiles"/>
    <Entities>
        <Entity template="Wall" pos="1 0 1" rot="0 0 1 0 1 0 -1 0 0">
            <Wall>
                <Branch parent="0" p0="0 0" p1="1 0" p2="2 0"/>
                <Branch parent="1" p3="1 1"/>
            </Wall>
        </Entity>
        <Entity template="FOV Blocker" pos="0 0 0">
            <Wall><Branch parent="0" p0="0 0" p1="1 0"/></Wall>
        </Entity>
        <Entity template="door_frame_wood_01" pos="0 0 0"/>
        <Entity template="door_wood_01_locked" pos="0.0001 0 0"/>
        <Entity template="door_frame_wood_01" pos="2 0 1"/>
        <Entity template="window_frame" pos="-1 0 -1"/>
        <Entity template="window_glass" pos="-1 0 -1"/>
        <Entity template="Deploy Slot" pos="-2 0 -2"/>
        <Entity template="Alt. Spawn Point" pos="1 0 -2"/>
        <Entity template="Opponent"/>
    </Entities>
</Map>"""


class MapParseTests(unittest.TestCase):
    def test_groups_wall_branches_and_omits_hidden_layout(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "entities.xml").write_text(TEMPLATES, encoding="utf-8")
            source = root / "one.zip"
            with ZipFile(source, "w") as archive:
                archive.writestr("location/map.xml", MAP)
            plan = read_mission(source, root, member="location/map.xml")

        self.assertEqual(
            plan.walls,
            (
                Wall((1, 1), (1, 0), 0.25),
                Wall((1, 0), (1, -1), 0.25),
                Wall((1, 0), (2, 0), 0.25),
            ),
        )
        self.assertEqual(
            plan.doors,
            (Door((0.0001, 0), "locked"), Door((2, 1), "frame_without_leaf")),
        )
        self.assertEqual(plan.windows, ((-1, -1),))
        self.assertEqual(plan.deployment_slots, ((-2, -2),))
        grid = plan.grid(0.25)
        self.assertEqual((grid["columns"], grid["rows"]), (24, 24))
        self.assertEqual(grid["windows"], [(8, 8)])
        self.assertEqual(grid["deployment_slots"], [(4, 4)])
        self.assertIn((16, 11), grid["walls"])
        self.assertNotIn((12, 12), grid["walls"])

    def test_loads_xml_without_archive(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "entities.xml").write_text(TEMPLATES, encoding="utf-8")
            source = root / "map.xml"
            source.write_text(MAP, encoding="utf-8")
            plan = read_mission(source, root)
        self.assertEqual(plan.objective, "ClearHostiles")
        with self.assertRaises(ValueError):
            plan.grid(0.0)


if __name__ == "__main__":
    unittest.main()
