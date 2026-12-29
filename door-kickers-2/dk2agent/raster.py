"""Encode admitted screen detections into friendly-centered observation planes."""

from dataclasses import dataclass
from math import exp2, floor, isfinite

from dk2agent.obs import EntityKind, ScreenEntity, VisibleState

RASTER_CHANNELS = (
    "self",
    "teammate",
    "enemy",
    "enemy_last_seen",
    "hostage",
    "door",
    "window",
    "object",
    "in_viewport",
)

_CHANNEL_INDEX = {label: index for index, label in enumerate(RASTER_CHANNELS)}
_VISIBLE_CHANNEL = {
    EntityKind.TROOPER: _CHANNEL_INDEX["teammate"],
    EntityKind.ENEMY: _CHANNEL_INDEX["enemy"],
    EntityKind.HOSTAGE: _CHANNEL_INDEX["hostage"],
    EntityKind.DOOR: _CHANNEL_INDEX["door"],
    EntityKind.WINDOW: _CHANNEL_INDEX["window"],
    EntityKind.OBJECT: _CHANNEL_INDEX["object"],
}


@dataclass(frozen=True, slots=True)
class TrooperRaster:
    """One flat row-major plane per entry in RASTER_CHANNELS."""

    trooper_id: str
    size: int
    channels: tuple[tuple[float, ...], ...]
    hp_display: float | None
    displayed_game_time_s: float | None


def build_rasters(
    state: VisibleState,
    *,
    size: int = 64,
    pixels_per_cell: float = 8.0,
    history_half_life_s: float = 1.0,
) -> tuple[TrooperRaster, ...]:
    """Build one screen-aligned raster per visible trooper, in detection order.

    Rows point down the screen and columns point right. The viewport plane marks
    cell centers inside the captured frame. The caller must reset observation
    history when the camera moves or the zoom changes.
    """
    if type(state) is not VisibleState:
        raise TypeError("build_rasters requires a validated VisibleState")
    if type(size) is not int or size <= 0:
        raise ValueError("size must be a positive integer")
    if not isfinite(pixels_per_cell) or pixels_per_cell <= 0:
        raise ValueError("pixels_per_cell must be finite and positive")
    if not isfinite(history_half_life_s) or history_half_life_s <= 0:
        raise ValueError("history_half_life_s must be finite and positive")

    frame = state.frame
    center = size // 2
    width, height = frame.viewport
    history = tuple(
        (sighting.entity, exp2(-sighting.age_s / history_half_life_s))
        for sighting in state.last_seen
        if sighting.entity.kind is EntityKind.ENEMY
    )
    rasters = []
    for trooper in frame.entities:
        if trooper.kind is not EntityKind.TROOPER:
            continue
        planes = [[0.0] * (size * size) for _ in RASTER_CHANNELS]
        planes[_CHANNEL_INDEX["self"]][center * size + center] = 1.0

        def mark(entity: ScreenEntity, channel: int, value: float) -> None:
            column = (entity.x - trooper.x) / pixels_per_cell + center + 0.5
            row = (entity.y - trooper.y) / pixels_per_cell + center + 0.5
            if 0 <= column < size and 0 <= row < size:
                index = floor(row) * size + floor(column)
                plane = planes[channel]
                plane[index] = max(plane[index], value)

        for entity in frame.entities:
            if entity is not trooper:
                mark(entity, _VISIBLE_CHANNEL[entity.kind], 1.0)
        for entity, confidence in history:
            mark(entity, _CHANNEL_INDEX["enemy_last_seen"], confidence)

        viewport_columns = [
            float(0 <= trooper.x + (column - center) * pixels_per_cell < width)
            for column in range(size)
        ]
        viewport_plane = planes[_CHANNEL_INDEX["in_viewport"]]
        for row in range(size):
            if 0 <= trooper.y + (row - center) * pixels_per_cell < height:
                viewport_plane[row * size : (row + 1) * size] = viewport_columns

        rasters.append(
            TrooperRaster(
                trooper.entity_id,
                size,
                tuple(tuple(plane) for plane in planes),
                trooper.hp_display,
                frame.displayed_game_time_s,
            )
        )
    return tuple(rasters)
