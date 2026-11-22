"""Base entity for Dreame Home."""

from __future__ import annotations

from typing import Any

from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import DreameCoordinator


class DreameEntity(CoordinatorEntity[DreameCoordinator]):
    """Common device info and helpers."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: DreameCoordinator, key: str) -> None:
        super().__init__(coordinator)
        device = coordinator.device
        self._attr_unique_id = f"{device.did}_{key}"
        info = device.raw.get("deviceInfo") or {}
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device.did)},
            connections={(CONNECTION_NETWORK_MAC, device.mac)} if device.mac else set(),
            manufacturer="Dreame",
            model=info.get("displayName") or device.model,
            model_id=device.model,
            name=device.name,
            sw_version=device.raw.get("ver"),
        )

    def prop(self, key: tuple[int, int]) -> Any:
        return (self.coordinator.data or {}).get(key)
