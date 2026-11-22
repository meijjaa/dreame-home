"""Selects for Dreame Home."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import (
    CLEANING_MODES,
    PROP_CLEANING_MODE,
    PROP_SUCTION_LEVEL,
    PROP_WATER_VOLUME,
    SUCTION_LEVELS,
    WATER_VOLUMES,
)
from .coordinator import DreameConfigEntry
from .entity import DreameEntity


@dataclass(frozen=True, kw_only=True)
class DreameSelectDescription(SelectEntityDescription):
    prop: tuple[int, int]
    values: dict[int, str]


SELECTS: tuple[DreameSelectDescription, ...] = (
    DreameSelectDescription(
        key="suction_level",
        translation_key="suction_level",
        prop=PROP_SUCTION_LEVEL,
        values=SUCTION_LEVELS,
        options=list(SUCTION_LEVELS.values()),
    ),
    DreameSelectDescription(
        key="water_volume",
        translation_key="water_volume",
        prop=PROP_WATER_VOLUME,
        values=WATER_VOLUMES,
        options=list(WATER_VOLUMES.values()),
    ),
    DreameSelectDescription(
        key="cleaning_mode",
        translation_key="cleaning_mode",
        prop=PROP_CLEANING_MODE,
        values=CLEANING_MODES,
        options=list(CLEANING_MODES.values()),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: DreameConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    entities: list[SelectEntity] = [
        DreameSelect(coordinator, desc) for desc in SELECTS if desc.prop in (coordinator.data or {})
    ]
    if coordinator.floors:
        entities += [DreameFloorSelect(coordinator), DreameRoomSelect(coordinator)]
    async_add_entities(entities)


class DreameFloorSelect(DreameEntity, SelectEntity):
    """Choose the active floor (saved map) without starting a cleaning."""

    _attr_translation_key = "floor"

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "floor")

    @property
    def options(self) -> list[str]:
        return [floor.name for floor in self.coordinator.floors.values()]

    @property
    def current_option(self) -> str | None:
        floor = self.coordinator.current_floor
        return floor.name if floor else None

    async def async_select_option(self, option: str) -> None:
        await self.coordinator.async_select_floor(self.coordinator.floor_by_name_or_id(option).map_id)


class DreameRoomSelect(DreameEntity, SelectEntity):
    """Choose a room on the current floor; the "clean room" button then cleans it."""

    _attr_translation_key = "room"
    _attr_icon = "mdi:door-open"

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "room")

    @property
    def options(self) -> list[str]:
        return list(self.coordinator.current_rooms.values())

    @property
    def current_option(self) -> str | None:
        return self.coordinator.current_rooms.get(self.coordinator.selected_room)

    @property
    def extra_state_attributes(self) -> dict:
        return {"room_id": self.coordinator.selected_room if self.current_option else None}

    async def async_select_option(self, option: str) -> None:
        self.coordinator.selected_room = next(
            (room for room, name in self.coordinator.current_rooms.items() if name == option), None
        )
        self.coordinator.async_update_listeners()  # button availability + this select


class DreameSelect(DreameEntity, SelectEntity):
    entity_description: DreameSelectDescription

    def __init__(self, coordinator, description: DreameSelectDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def current_option(self) -> str | None:
        return self.entity_description.values.get(self.prop(self.entity_description.prop))

    async def async_select_option(self, option: str) -> None:
        value = next(k for k, v in self.entity_description.values.items() if v == option)
        await self.coordinator.async_set_property(self.entity_description.prop, value)
