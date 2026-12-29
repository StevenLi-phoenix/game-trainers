"""Offline DK2 editor-map inspection. These grids are not actor observations."""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import json
import math
from pathlib import Path
import re
import xml.etree.ElementTree as ET
from zipfile import ZipFile

Point = tuple[float, float]
Cell = tuple[int, int]


@dataclass(frozen=True)
class Wall:
    start: Point
    end: Point
    width_m: float


@dataclass(frozen=True)
class Door:
    position: Point
    state: str


@dataclass(frozen=True)
class MissionPlan:
    name: str
    objective: str
    width_m: float
    height_m: float
    walls: tuple[Wall, ...]
    doors: tuple[Door, ...]
    windows: tuple[Point, ...]
    deployment_slots: tuple[Point, ...]

    def grid(self, cell_m: float = 0.25) -> dict:
        if not math.isfinite(cell_m) or cell_m <= 0:
            raise ValueError("cell_m must be finite and positive")
        columns = math.ceil(self.width_m / cell_m)
        rows = math.ceil(self.height_m / cell_m)
        if columns * rows > 2_000_000:
            raise ValueError("grid exceeds two million cells")
        origin = (-self.width_m / 2, -self.height_m / 2)

        def cell(point: Point) -> Cell:
            return (
                math.floor(round((point[0] - origin[0]) / cell_m, 8)),
                math.floor(round((point[1] - origin[1]) / cell_m, 8)),
            )

        def inside(index: Cell) -> bool:
            return 0 <= index[0] < columns and 0 <= index[1] < rows

        wall_cells = set()
        for wall in self.walls:
            radius = wall.width_m / 2
            x0, z0 = wall.start
            dx, dz = wall.end[0] - x0, wall.end[1] - z0
            distance_squared = dx * dx + dz * dz
            if distance_squared == 0:
                continue
            left, top = cell((min(x0, wall.end[0]) - radius, min(z0, wall.end[1]) - radius))
            right, bottom = cell((max(x0, wall.end[0]) + radius, max(z0, wall.end[1]) + radius))
            for row in range(max(0, top), min(rows, bottom + 1)):
                z = origin[1] + (row + 0.5) * cell_m
                for col in range(max(0, left), min(columns, right + 1)):
                    x = origin[0] + (col + 0.5) * cell_m
                    projection = ((x - x0) * dx + (z - z0) * dz) / distance_squared
                    projection = min(1.0, max(0.0, projection))
                    distance = math.hypot(x - x0 - projection * dx, z - z0 - projection * dz)
                    if distance <= max(radius, cell_m / math.sqrt(2)) + 1e-6:
                        wall_cells.add((col, row))

        return {
            "cell_m": cell_m,
            "origin_xz": origin,
            "columns": columns,
            "rows": rows,
            "walls": sorted(wall_cells),
            "doors": [
                {"cell": index, "state": door.state}
                for door in self.doors
                if inside(index := cell(door.position))
            ],
            "windows": sorted({index for p in self.windows if inside(index := cell(p))}),
            "deployment_slots": sorted(
                {index for p in self.deployment_slots if inside(index := cell(p))}
            ),
        }


def _templates(directory: Path) -> dict[str, ET.Element]:
    templates = {}
    for data_file in sorted(directory.glob("*.xml")):
        raw = data_file.read_bytes()
        # The shipped files contain these XML syntax defects near unrelated entities.
        if data_file.name == "backcompatibility.xml":
            raw = re.sub(rb"<!--.*?-->", b"", raw, flags=re.DOTALL)
        if data_file.name in ("pickups.xml", "various.xml"):
            raw = re.sub(rb'(?<=")(?=[A-Za-z_][\w:.-]*=")', b" ", raw)
        if data_file.name == "humans_goodguys_release.xml":
            raw = raw.replace(b"< Entity ", b"<Entity ")
        for entity in ET.fromstring(raw).findall("Entity"):
            if name := entity.get("name"):
                templates[name] = entity
            if alias := entity.get("oldName"):
                templates[alias] = entity
    if not templates:
        raise ValueError(f"no entity templates found in {directory}")
    return templates


def _position(entity: ET.Element) -> tuple[float, float, float]:
    x, y, z = map(float, entity.attrib["pos"].split())
    return x, y, z


def _wall_segments(
    entity: ET.Element, layout: ET.Element, default_width: float
) -> list[Wall]:
    width = float(layout.get("widthMeters", default_width))
    x, _, z = _position(entity)
    rotation = tuple(map(float, entity.get("rot", "1 0 0 0 1 0 0 0 1").split()))
    if len(rotation) != 9:
        raise ValueError(f"invalid rotation matrix on wall entity {entity.get('id')}")
    points = {}
    segments = []
    for branch in layout.findall("Branch"):
        previous = int(branch.attrib["parent"])
        entries = sorted(
            (int(key[1:]), value)
            for key, value in branch.attrib.items()
            if re.fullmatch(r"p\d+", key)
        )
        for index, coordinates in entries:
            local_x, local_z = map(float, coordinates.split())
            point = (
                x + rotation[0] * local_x + rotation[2] * local_z,
                z + rotation[6] * local_x + rotation[8] * local_z,
            )
            if index != previous:
                if previous not in points:
                    raise ValueError(f"wall {entity.get('id')} has missing node p{previous}")
                segments.append(Wall(points[previous], point, width))
            points[index] = point
            previous = index
    return segments


def read_mission(
    source: Path, entity_directory: Path, *, member: str | None = None
) -> MissionPlan:
    """Read one XML map or a named member of the game's map ZIP without extracting it."""
    if member is None:
        root = ET.parse(source).getroot()
    else:
        with ZipFile(source) as archive:
            root = ET.fromstring(archive.read(member))
    terrain, scenario = root.find("Terrain"), root.find("Scenario")
    if root.tag != "Map" or terrain is None or scenario is None:
        raise ValueError("map requires Map/Terrain and Map/Scenario")
    width_m = float(terrain.attrib["widthMeters"])
    height_m = float(terrain.attrib["heightMeters"])
    if any(not math.isfinite(s) or s <= 0 for s in (width_m, height_m)):
        raise ValueError("terrain dimensions must be finite and positive")

    templates = _templates(entity_directory)
    walls, doors, frames, windows, deployment_slots = [], [], [], [], []
    for entity in root.findall("./Entities/Entity"):
        template_name = entity.get("template", "")
        template = templates.get(template_name)
        if template is None or template.get("hideInGame") == "true":
            continue
        kind = template.get("type")
        layout = entity.find("Wall")
        if kind == "Wall" and layout is not None:
            material = template.find("Wall")
            default_width = 0.25 if material is None else float(material.attrib["widthMeters"])
            walls.extend(_wall_segments(entity, layout, default_width))
        physical = template.find("PhysicalParams")
        fixed_door = (
            kind == "BasicEntity"
            and "_imobile" in template_name
            and template_name.startswith("door_")
            and physical is not None
            and physical.get("blocksMovement") == "true"
        )
        if kind in ("Window", "DeploySlot", "Door") or fixed_door or template_name.startswith("door_frame_"):
            x, _, z = _position(entity)
            position = (x, z)
            if kind == "Window":
                windows.append(position)
            elif kind == "DeploySlot":
                deployment_slots.append(position)
            elif fixed_door:
                doors.append(Door(position, "fixed_leaf"))
            elif kind == "Door":
                fields = template.find("Door")
                override = entity.find("Door")
                locked = fields is not None and fields.get("locked") == "true"
                if override is not None and "locked" in override.attrib:
                    locked = override.get("locked") == "true"
                doors.append(Door(position, "locked" if locked else "unknown_leaf_state"))
            else:
                frames.append(position)
    for position in frames:
        if not any(math.dist(position, d.position) < 0.025 for d in doors):
            doors.append(Door(position, "frame_without_leaf"))

    return MissionPlan(
        root.attrib["name"], scenario.attrib["type"], width_m, height_m, tuple(walls),
        tuple(doors), tuple(windows), tuple(deployment_slots)
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="single map XML or maps ZIP")
    parser.add_argument("--member", help="exact XML path inside the maps ZIP")
    parser.add_argument("--entities", type=Path, required=True, help="game data/entities directory")
    parser.add_argument("--cell-m", type=float, default=0.25)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    plan = read_mission(args.source, args.entities, member=args.member)
    payload = {"plan": asdict(plan), "grid": plan.grid(args.cell_m)}
    args.output.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
