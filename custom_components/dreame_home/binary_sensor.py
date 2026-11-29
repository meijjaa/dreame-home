"""Binary sensors for Dreame Home: live map availability and realtime (MQTT) connection."""

from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import DreameConfigEntry, DreameCoordinator
from .entity import DreameEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: DreameConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    async_add_entities([DreameLiveMapActive(coordinator), DreameRealtimeConnection(coordinator)])


class DreameLiveMapActive(DreameEntity, BinarySensorEntity):
    """On while the live map image has something to show: live data, or the saved map of the
    current floor after a floor switch. Off: show the last cleaning. Use it to switch map cards."""

    _attr_translation_key = "live_map_active"
    _attr_icon = "mdi:map-marker-path"

    def __init__(self, coordinator: DreameCoordinator) -> None:
        super().__init__(coordinator, "live_map_active")

    @property
    def is_on(self) -> bool:
        live = self.coordinator.live_map
        return bool((live and live.grid) or self.coordinator.floor_map)


class DreameRealtimeConnection(DreameEntity, BinarySensorEntity):
    """MQTT push connection to the Dreame cloud."""

    _attr_translation_key = "realtime"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: DreameCoordinator) -> None:
        super().__init__(coordinator, "realtime")

    @property
    def is_on(self) -> bool:
        return self.coordinator.push_connected

    @property
    def extra_state_attributes(self) -> dict:
        mqtt = self.coordinator.mqtt
        return {"error": mqtt.last_error if mqtt else "not started"}
