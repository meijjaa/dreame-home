"""Vacuum entity for Dreame Home."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.components.vacuum import StateVacuumEntity, VacuumActivity, VacuumEntityFeature
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv, entity_platform
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import (
    CLEANING_STATES,
    DOCKED_STATES,
    PAUSED_STATES,
    RETURNING_STATES,
    ACTION_CHARGE,
    ACTION_LOCATE,
    ACTION_PAUSE,
    ACTION_START,
    ACTION_STOP,
    PROP_ERROR,
    PROP_STATE,
    PROP_STATUS,
    PROP_SUCTION_LEVEL,
    STATE_NAMES,
    SUCTION_LEVELS,
)
from .coordinator import DreameConfigEntry
from .entity import DreameEntity


SERVICE_CLEAN_ROOMS = "clean_rooms"
SERVICE_CLEAN_FLOOR = "clean_floor"
FAN_SPEED_BY_NAME = {name: value for value, name in SUCTION_LEVELS.items()}


async def async_setup_entry(
    hass: HomeAssistant, entry: DreameConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([DreameVacuum(entry.runtime_data)])

    platform = entity_platform.async_get_current_platform()
    platform.async_register_entity_service(
        SERVICE_CLEAN_ROOMS,
        {
            vol.Required("rooms"): vol.All(cv.ensure_list, [vol.Coerce(int)]),
            vol.Optional("repeats", default=1): vol.All(vol.Coerce(int), vol.Range(min=1, max=3)),
            vol.Optional("suction_level"): vol.In(list(FAN_SPEED_BY_NAME)),
            vol.Optional("water_volume"): vol.All(vol.Coerce(int), vol.Range(min=1, max=3)),
        },
        "async_clean_rooms",
    )
    platform.async_register_entity_service(
        SERVICE_CLEAN_FLOOR,
        {vol.Required("floor"): cv.string},
        "async_clean_floor",
    )


class DreameVacuum(DreameEntity, StateVacuumEntity):
    """Dreame robot vacuum."""

    _attr_name = None
    _attr_translation_key = "vacuum"
    _attr_fan_speed_list = list(SUCTION_LEVELS.values())
    _attr_supported_features = (
        VacuumEntityFeature.START
        | VacuumEntityFeature.PAUSE
        | VacuumEntityFeature.STOP
        | VacuumEntityFeature.RETURN_HOME
        | VacuumEntityFeature.LOCATE
        | VacuumEntityFeature.FAN_SPEED
        | VacuumEntityFeature.STATE
    )

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "vacuum")

    @property
    def activity(self) -> VacuumActivity | None:
        state = self.prop(PROP_STATE)
        if state is None:
            return None
        if state == 4:
            return VacuumActivity.ERROR
        if state in CLEANING_STATES:
            return VacuumActivity.CLEANING
        if state in PAUSED_STATES:
            return VacuumActivity.PAUSED
        if state in RETURNING_STATES:
            return VacuumActivity.RETURNING
        if state in DOCKED_STATES:
            return VacuumActivity.DOCKED
        return VacuumActivity.IDLE

    @property
    def fan_speed(self) -> str | None:
        return SUCTION_LEVELS.get(self.prop(PROP_SUCTION_LEVEL))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        state = self.prop(PROP_STATE)
        floor = self.coordinator.current_floor
        return {
            "raw_state": STATE_NAMES.get(state, state),
            "raw_status": self.prop(PROP_STATUS),
            "error_code": self.prop(PROP_ERROR),
            "floor": floor.name if floor else None,
            "floors": {f.map_id: f.name for f in self.coordinator.floors.values()},
            "rooms": floor.rooms if floor else {},
        }

    async def async_clean_floor(self, floor: str) -> None:
        """Switch to a floor and start its default cleaning."""
        target = self.coordinator.floor_by_name_or_id(floor)
        await self.coordinator.async_select_floor(target.map_id, start=True)

    async def async_start(self) -> None:
        await self.coordinator.async_action(ACTION_START)

    async def async_pause(self) -> None:
        await self.coordinator.async_action(ACTION_PAUSE)

    async def async_stop(self, **kwargs: Any) -> None:
        await self.coordinator.async_action(ACTION_STOP)

    async def async_return_to_base(self, **kwargs: Any) -> None:
        await self.coordinator.async_action(ACTION_CHARGE)

    async def async_locate(self, **kwargs: Any) -> None:
        await self.coordinator.async_action(ACTION_LOCATE)

    async def async_set_fan_speed(self, fan_speed: str, **kwargs: Any) -> None:
        await self.coordinator.async_set_property(PROP_SUCTION_LEVEL, FAN_SPEED_BY_NAME[fan_speed])

    async def async_clean_rooms(
        self,
        rooms: list[int],
        repeats: int = 1,
        suction_level: str | None = None,
        water_volume: int | None = None,
    ) -> None:
        """Clean specific rooms (segment ids from the Dreamehome map)."""
        await self.coordinator.async_clean_rooms(
            rooms, repeats, FAN_SPEED_BY_NAME[suction_level] if suction_level else None, water_volume
        )
