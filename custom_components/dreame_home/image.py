"""Map images for Dreame Home."""

from __future__ import annotations

from homeassistant.components.image import ImageEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .coordinator import DreameConfigEntry, DreameCoordinator
from .entity import DreameEntity
from .maps import Floor, MapGrid
from .render import render_placeholder, render_svg

LIVE_PLACEHOLDER = "Geen live kaart beschikbaar"
LAST_CLEANING_PLACEHOLDER = "Nog geen schoonmaak gevonden"


async def async_setup_entry(
    hass: HomeAssistant, entry: DreameConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    entities: list[ImageEntity] = [DreameLiveMapImage(coordinator), DreameLastCleaningImage(coordinator)]
    entities.extend(DreameFloorMapImage(coordinator, f) for f in coordinator.floors.values() if f.grid)
    async_add_entities(entities)


class _DreameMapImage(DreameEntity, ImageEntity):
    """Renders a MapGrid as SVG; re-renders only when the source grid object changes."""

    _attr_content_type = "image/svg+xml"
    _placeholder: str | None = None  # shown when there is no grid; None = entity unavailable

    def __init__(self, coordinator: DreameCoordinator, key: str) -> None:
        DreameEntity.__init__(self, coordinator, key)
        ImageEntity.__init__(self, coordinator.hass)
        self._source: object | None = None
        self._cache: bytes | None = None

    def _current(self) -> tuple[MapGrid | None, dict[int, str], list[int]]:
        raise NotImplementedError

    @property
    def available(self) -> bool:
        return super().available and (self._placeholder is not None or self._current()[0] is not None)

    @callback
    def _handle_coordinator_update(self) -> None:
        grid = self._current()[0]
        if grid is not self._source:
            self._source = grid
            self._cache = None
            self._attr_image_last_updated = dt_util.utcnow()
        super()._handle_coordinator_update()

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._source = self._current()[0]
        self._attr_image_last_updated = dt_util.utcnow()

    async def async_image(self) -> bytes | None:
        if self._cache is None:
            grid, rooms, active = self._current()
            if grid is None:
                return render_placeholder(self._placeholder) if self._placeholder else None
            self._cache = await self.hass.async_add_executor_job(render_svg, grid, rooms, active)
        return self._cache

    def _room_names(self, rooms: dict[int, str]) -> dict[int, str]:
        floor = self.coordinator.current_floor
        return rooms or (floor.rooms if floor else {})


class DreameLiveMapImage(_DreameMapImage):
    """Live map with robot position and path. Without live data (never stale data) it shows the
    saved map of the current floor, but only after a floor switch (coordinator.floor_map)."""

    _attr_translation_key = "live_map"
    _placeholder = LIVE_PLACEHOLDER

    def __init__(self, coordinator: DreameCoordinator) -> None:
        super().__init__(coordinator, "live_map")

    def _current(self) -> tuple[MapGrid | None, dict[int, str], list[int]]:
        live = self.coordinator.live_map
        if live and live.grid:
            return live.grid, self._room_names(live.rooms), live.active_rooms
        floor = self.coordinator.floor_map
        if floor:
            return floor.grid, floor.rooms, []
        return None, {}, []

    @property
    def extra_state_attributes(self) -> dict:
        live = self.coordinator.live_map
        return {
            "source": "live" if live else ("floor" if self._current()[0] is not None else None),
            "updated": self.coordinator.live_map_updated if live else None,
            "error": self.coordinator.live_map_error,
            "realtime": self.coordinator.push_connected,
            "frames": dict(self.coordinator.tracker.stats),
            "robot_visible": bool(live and live.grid and live.grid.robot),
            "obstacles": _obstacle_counts(live.grid if live else None),
        }


class DreameLastCleaningImage(_DreameMapImage):
    """Map with the path of the last finished cleaning, to check afterwards."""

    _attr_translation_key = "last_cleaning_map"
    _placeholder = LAST_CLEANING_PLACEHOLDER

    def __init__(self, coordinator: DreameCoordinator) -> None:
        super().__init__(coordinator, "last_cleaning_map")

    def _current(self) -> tuple[MapGrid | None, dict[int, str], list[int]]:
        last = self.coordinator.last_cleaning
        if last and last.grid:
            return last.grid, self._room_names(last.rooms), last.active_rooms
        return None, {}, []

    @property
    def extra_state_attributes(self) -> dict:
        last = self.coordinator.last_cleaning
        return {
            "updated": self.coordinator.last_cleaning_updated if last else None,
            "rooms_cleaned": [self._room_names(last.rooms).get(r, r) for r in last.active_rooms] if last else [],
            "obstacles": _obstacle_counts(last.grid if last else None),
        }


class DreameFloorMapImage(_DreameMapImage):
    """Saved map of one floor with room names."""

    _attr_translation_key = "floor_map"

    def __init__(self, coordinator: DreameCoordinator, floor: Floor) -> None:
        super().__init__(coordinator, f"floor_map_{floor.map_id}")
        self._map_id = floor.map_id
        self._attr_translation_placeholders = {"floor": floor.name}

    def _current(self) -> tuple[MapGrid | None, dict[int, str], list[int]]:
        floor = self.coordinator.floors.get(self._map_id)
        return (floor.grid, floor.rooms, []) if floor else (None, {}, [])


def _obstacle_counts(grid: MapGrid | None) -> dict[str, int]:
    """Detected obstacles per type, e.g. {"wire": 2, "sock": 1}."""
    counts: dict[str, int] = {}
    for obstacle in grid.obstacles if grid else []:
        counts[obstacle.type] = counts.get(obstacle.type, 0) + 1
    return counts
