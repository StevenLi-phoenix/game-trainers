"""Validated detections and short-lived history from the game screen."""

from dataclasses import dataclass
from enum import StrEnum
from math import isfinite


class EntityKind(StrEnum):
    TROOPER = "trooper"
    ENEMY = "enemy"
    HOSTAGE = "hostage"
    DOOR = "door"
    WINDOW = "window"
    OBJECT = "object"


class Phase(StrEnum):
    UNKNOWN = "unknown"
    READY = "ready"
    RUNNING = "running"
    WON = "won"
    LOST = "lost"


@dataclass(frozen=True, slots=True)
class ScreenEntity:
    """A screen-confirmed entity with a detector-assigned tracking ID."""

    entity_id: str
    kind: EntityKind
    x: float
    y: float
    hp_display: float | None = None

    def __post_init__(self) -> None:
        if type(self.entity_id) is not str or not self.entity_id.strip():
            raise ValueError("entity_id must be a nonempty string")
        if type(self.kind) is not EntityKind:
            raise TypeError("kind must be an EntityKind")
        if not isfinite(self.x) or not isfinite(self.y):
            raise ValueError("screen coordinates must be finite")
        if self.hp_display is not None:
            if self.kind is not EntityKind.TROOPER:
                raise ValueError("only a trooper may have a displayed HP value")
            if not isfinite(self.hp_display) or self.hp_display < 0:
                raise ValueError("displayed HP must be finite and nonnegative")


@dataclass(frozen=True, slots=True)
class ScreenFrame:
    """Screen detections in window-relative pixels, with a monotonic capture time."""

    captured_at_s: float
    viewport: tuple[int, int]
    screenshot_id: str
    entities: tuple[ScreenEntity, ...] = ()
    phase: Phase = Phase.UNKNOWN
    displayed_game_time_s: float | None = None

    def __post_init__(self) -> None:
        if not isfinite(self.captured_at_s):
            raise ValueError("capture time must be finite")
        if (
            type(self.viewport) is not tuple
            or len(self.viewport) != 2
            or any(type(size) is not int or size <= 0 for size in self.viewport)
        ):
            raise ValueError("viewport must contain the positive pixel width and height")
        if type(self.screenshot_id) is not str or not self.screenshot_id.strip():
            raise ValueError("screenshot_id must be a nonempty string")
        if type(self.phase) is not Phase:
            raise TypeError("phase must be a Phase")
        if self.displayed_game_time_s is not None and (
            not isfinite(self.displayed_game_time_s) or self.displayed_game_time_s < 0
        ):
            raise ValueError("displayed game time must be finite and nonnegative")
        if type(self.entities) is not tuple:
            raise TypeError("entities must be a tuple of ScreenEntity values")

        width, height = self.viewport
        keys = set()
        for entity in self.entities:
            if type(entity) is not ScreenEntity:
                raise TypeError("entities must be ScreenEntity values")
            if not (0 <= entity.x < width and 0 <= entity.y < height):
                raise ValueError(f"off-screen detection: {entity.entity_id}")
            key = (entity.kind, entity.entity_id)
            if key in keys:
                raise ValueError(f"duplicate detection: {entity.entity_id}")
            keys.add(key)


@dataclass(frozen=True, slots=True)
class LastSighting:
    entity: ScreenEntity
    age_s: float

    def __post_init__(self) -> None:
        if type(self.entity) is not ScreenEntity or self.entity.kind is EntityKind.TROOPER:
            raise TypeError("history requires a previously visible non-trooper entity")
        if not isfinite(self.age_s) or self.age_s < 0:
            raise ValueError("sighting age must be finite and nonnegative")


@dataclass(frozen=True, slots=True)
class VisibleState:
    frame: ScreenFrame
    last_seen: tuple[LastSighting, ...]

    def __post_init__(self) -> None:
        if type(self.frame) is not ScreenFrame:
            raise TypeError("visible state requires a validated ScreenFrame")
        if type(self.last_seen) is not tuple:
            raise TypeError("last_seen must be a tuple of LastSighting values")
        if self.frame.phase is not Phase.RUNNING and self.last_seen:
            raise ValueError("history requires a running episode")
        width, height = self.frame.viewport
        keys = {(entity.kind, entity.entity_id) for entity in self.frame.entities}
        for sighting in self.last_seen:
            if type(sighting) is not LastSighting:
                raise TypeError("last_seen must contain LastSighting values")
            entity = sighting.entity
            key = entity.kind, entity.entity_id
            if key in keys:
                raise ValueError("history must contain only distinct, currently absent tracks")
            if not (0 <= entity.x < width and 0 <= entity.y < height):
                raise ValueError("history must use coordinates in the same viewport")
            keys.add(key)


class VisibleStateBuilder:
    """Track only entities admitted by the screen detector.

    Reset at episode boundaries and when the camera moves. Historical coordinates
    are pixels from prior screenshots and are valid only for a stationary camera.
    """

    def __init__(self, max_age_s: float = 3.0) -> None:
        if not isfinite(max_age_s) or max_age_s < 0:
            raise ValueError("history lifetime must be finite and nonnegative")
        self._max_age_s = max_age_s
        self.reset()

    def reset(self) -> None:
        self._sightings: dict[tuple[EntityKind, str], tuple[float, ScreenEntity]] = {}
        self._previous: ScreenFrame | None = None

    def observe(self, frame: ScreenFrame) -> VisibleState:
        if type(frame) is not ScreenFrame:
            raise TypeError("observe requires a validated ScreenFrame")
        if self._previous is not None:
            if frame.captured_at_s < self._previous.captured_at_s:
                raise ValueError("frames must be observed in capture order")
            if (
                frame.viewport != self._previous.viewport
                or frame.phase is not Phase.RUNNING
                or self._previous.phase is not Phase.RUNNING
            ):
                self._sightings.clear()

        if frame.phase is not Phase.RUNNING:
            self._previous = frame
            return VisibleState(frame, ())

        now = frame.captured_at_s
        visible = {
            (entity.kind, entity.entity_id): (now, entity)
            for entity in frame.entities
            if entity.kind is not EntityKind.TROOPER
        }
        self._sightings = {
            key: sighting
            for key, sighting in self._sightings.items()
            if now - sighting[0] <= self._max_age_s
        }
        last_seen = tuple(
            LastSighting(entity, now - observed_at)
            for key, (observed_at, entity) in self._sightings.items()
            if key not in visible
        )
        self._sightings.update(visible)
        self._previous = frame
        return VisibleState(frame, last_seen)
