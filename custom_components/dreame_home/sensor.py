"""Sensors for Dreame Home."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfArea, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import (
    PROP_BATTERY,
    PROP_CLEANED_AREA,
    PROP_CLEANING_TIME,
    PROP_ERROR,
    PROP_FILTER_LEFT,
    PROP_MAIN_BRUSH_LEFT,
    PROP_SIDE_BRUSH_LEFT,
    PROP_STATE,
    STATE_NAMES,
)
from .coordinator import DreameConfigEntry
from .entity import DreameEntity


@dataclass(frozen=True, kw_only=True)
class DreameSensorDescription(SensorEntityDescription):
    prop: tuple[int, int]
    value_fn: Callable[[Any], Any] = lambda v: v


SENSORS: tuple[DreameSensorDescription, ...] = (
    DreameSensorDescription(
        key="battery",
        prop=PROP_BATTERY,
        device_class=SensorDeviceClass.BATTERY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    DreameSensorDescription(
        key="state",
        translation_key="state",
        prop=PROP_STATE,
        device_class=SensorDeviceClass.ENUM,
        options=list(STATE_NAMES.values()),
        value_fn=lambda v: STATE_NAMES.get(v),
    ),
    DreameSensorDescription(
        key="error",
        translation_key="error",
        prop=PROP_ERROR,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DreameSensorDescription(
        key="cleaning_time",
        translation_key="cleaning_time",
        prop=PROP_CLEANING_TIME,
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
    ),
    DreameSensorDescription(
        key="cleaned_area",
        translation_key="cleaned_area",
        prop=PROP_CLEANED_AREA,
        device_class=SensorDeviceClass.AREA,
        native_unit_of_measurement=UnitOfArea.SQUARE_METERS,
    ),
    DreameSensorDescription(
        key="main_brush_left",
        translation_key="main_brush_left",
        prop=PROP_MAIN_BRUSH_LEFT,
        native_unit_of_measurement=PERCENTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DreameSensorDescription(
        key="side_brush_left",
        translation_key="side_brush_left",
        prop=PROP_SIDE_BRUSH_LEFT,
        native_unit_of_measurement=PERCENTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    DreameSensorDescription(
        key="filter_left",
        translation_key="filter_left",
        prop=PROP_FILTER_LEFT,
        native_unit_of_measurement=PERCENTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: DreameConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(
        DreameSensor(coordinator, desc) for desc in SENSORS if desc.prop in (coordinator.data or {})
    )


class DreameSensor(DreameEntity, SensorEntity):
    entity_description: DreameSensorDescription

    def __init__(self, coordinator, description: DreameSensorDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> Any:
        value = self.prop(self.entity_description.prop)
        return None if value is None else self.entity_description.value_fn(value)
