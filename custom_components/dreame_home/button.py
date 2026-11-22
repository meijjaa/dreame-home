"""Buttons for Dreame Home."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import ACTION_CLEAR_WARNING
from .coordinator import DreameConfigEntry
from .entity import DreameEntity
from .maps import Floor


async def async_setup_entry(
    hass: HomeAssistant, entry: DreameConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    entities: list[ButtonEntity] = [DreameClearWarningButton(coordinator)]
    entities.extend(DreameCleanFloorButton(coordinator, floor) for floor in coordinator.floors.values())
    if coordinator.floors:
        entities.append(DreameCleanRoomButton(coordinator))
    async_add_entities(entities)


class DreameClearWarningButton(DreameEntity, ButtonEntity):
    _attr_translation_key = "clear_warning"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "clear_warning")

    async def async_press(self) -> None:
        await self.coordinator.async_action(ACTION_CLEAR_WARNING)


class DreameCleanRoomButton(DreameEntity, ButtonEntity):
    """Clean the room chosen in the room select, with the current suction/water settings."""

    _attr_translation_key = "clean_room"
    _attr_icon = "mdi:broom"

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "clean_room")

    def _room(self) -> int | None:
        room = self.coordinator.selected_room
        return room if room in self.coordinator.current_rooms else None

    @property
    def available(self) -> bool:
        return super().available and self._room() is not None

    @property
    def extra_state_attributes(self) -> dict:
        room = self._room()
        return {"room": self.coordinator.current_rooms.get(room) if room is not None else None}

    async def async_press(self) -> None:
        room = self._room()
        if room is None:
            raise ServiceValidationError("Kies eerst een kamer")
        await self.coordinator.async_clean_rooms([room])


class DreameCleanFloorButton(DreameEntity, ButtonEntity):
    """Switch to a floor and immediately start its default cleaning."""

    _attr_translation_key = "clean_floor"
    _attr_icon = "mdi:floor-plan"

    def __init__(self, coordinator, floor: Floor) -> None:
        super().__init__(coordinator, f"clean_floor_{floor.map_id}")
        self._map_id = floor.map_id
        self._attr_translation_placeholders = {"floor": floor.name}
        # Stable attributes so dashboards can find all floor buttons (e.g. with auto-entities).
        self._attr_extra_state_attributes = {
            "dreame_action": "clean_floor",
            "floor": floor.name,
            "floor_id": floor.map_id,
            "rooms": list(floor.rooms.values()),
        }

    async def async_press(self) -> None:
        await self.coordinator.async_select_floor(self._map_id, start=True)
