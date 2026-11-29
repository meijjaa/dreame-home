"""Polling coordinator for a single Dreame device."""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError, ServiceValidationError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import DreameAuthError, DreameCloudClient, DreameDevice, DreameError
from .const import (
    ACTION_START_CUSTOM,
    CLEANING_STATES,
    CONF_REFRESH_TOKEN,
    DOMAIN,
    LAST_CLEANING_CHECK_INTERVAL,
    LIVE_MAP_IDLE_INTERVAL,
    LIVE_MAP_STALE_AFTER,
    POLLED_PROPERTIES,
    PROP_MAP_DATA,
    PROP_MAP_LIST,
    PROP_CLEANING_PROPERTIES,
    PROP_OBJECT_NAME,
    PROP_STATE,
    PROP_STATUS,
    PROP_SUCTION_LEVEL,
    PROP_WATER_VOLUME,
    RETURNING_STATES,
    SCAN_INTERVAL,
    STATUS_SEGMENT_CLEANING,
)
from .floors import (
    clean_floor,
    fetch_last_map_object,
    fetch_map_list,
    frame_from_object,
    switch_floor,
)
from .live import LiveMapTracker
from .maps import Floor, MapDecodeError, MapFrame, MapList
from .mqtt import DreameMqtt, map_properties

_LOGGER = logging.getLogger(__name__)

type DreameConfigEntry = ConfigEntry[DreameCoordinator]


class DreameCoordinator(DataUpdateCoordinator[dict[tuple[int, int], Any]]):
    """Fetches MIoT properties from the cloud."""

    config_entry: DreameConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: DreameConfigEntry,
        client: DreameCloudClient,
        device: DreameDevice,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_{device.did}",
            update_interval=SCAN_INTERVAL,
        )
        self.client = client
        self.device = device
        self.map_list: MapList | None = None
        self.floors_at_setup: set[int] | None = None  # floors the entities were built from; set by setup
        self._map_list_value: Any = None
        self._floor_busy = False
        self.tracker = LiveMapTracker(client, device, self._async_live_map_changed)
        self.live_map_updated: datetime | None = None
        self.mqtt: DreameMqtt | None = None
        self._live_map_time = float("-inf")
        self._was_moving = False
        self.last_cleaning: MapFrame | None = None
        self.last_cleaning_updated: datetime | None = None
        self.selected_room: int | None = None  # room chosen in the room select (current floor)
        # Set by a floor switch without cleaning; the next cleaning result clears it again.
        self.floor_switched = False
        self._last_cleaning_object: str | None = None
        self._last_cleaning_check = float("-inf")

    # ------------------------------------------------------------------ MQTT push

    async def async_start_push(self) -> None:
        """Connect to the MQTT push channel. Polling keeps working if this fails."""
        try:
            self.mqtt = DreameMqtt(
                self.hass.loop, self.client, self.device, self._handle_push, self._handle_push_connection
            )
            await self.mqtt.async_start()
        except DreameError as err:
            _LOGGER.warning("Realtime updates (MQTT) unavailable, using polling only: %s", err)
            self.mqtt = None

    async def async_stop_push(self) -> None:
        if self.mqtt:
            await self.mqtt.async_stop()
            self.mqtt = None

    @property
    def push_connected(self) -> bool:
        return bool(self.mqtt and self.mqtt.connected)

    @callback
    def _handle_push_connection(self, connected: bool) -> None:
        _LOGGER.debug("MQTT %s", "connected" if connected else "disconnected")
        if connected and self._was_moving:
            self.hass.async_create_task(self.tracker.request_full_map(force=True))
        if self.data is not None:
            self.async_update_listeners()  # realtime sensor / image attributes

    @callback
    def _handle_push(self, data: dict[str, Any]) -> None:
        if data.get("method") != "properties_changed":
            return
        values = map_properties(data.get("params"))
        if PROP_MAP_DATA in values or PROP_OBJECT_NAME in values:
            self.config_entry.async_create_background_task(
                self.hass, self.tracker.handle_properties(values), "dreame_home_live_map"
            )
        status = {k: v for k, v in values.items() if k in POLLED_PROPERTIES}
        if status and self.data is not None:
            # Not async_set_updated_data: that would postpone polling on every push.
            self.data = {**self.data, **status}
            self.async_update_listeners()

    @callback
    def _async_live_map_changed(self) -> None:
        self.live_map_updated = dt_util.utcnow() if self.tracker.frame else None
        if self.data is not None:
            self.async_update_listeners()

    @property
    def live_map(self) -> MapFrame | None:
        """The live frame, or None while it has no map content: right after a floor switch the
        robot answers with an empty grid until it has loaded the new floor."""
        frame = self.tracker.frame
        if frame and frame.grid and any(frame.grid.pixels):
            return frame
        return None

    @property
    def floor_map(self) -> Floor | None:
        """Saved map to show instead of an empty live map: only after a floor switch without
        cleaning, until the next cleaning result (until then the last cleaning is shown)."""
        floor = self.current_floor
        return floor if self.floor_switched and floor and floor.grid else None

    @property
    def live_map_error(self) -> str | None:
        return self.tracker.error

    # ------------------------------------------------------------------ floors

    @property
    def floors(self) -> dict[int, Floor]:
        return self.map_list.floors if self.map_list else {}

    @property
    def current_floor(self) -> Floor | None:
        if self.map_list and self.map_list.current_id is not None:
            return self.map_list.floors.get(self.map_list.current_id)
        return None

    async def _async_update_data(self) -> dict[tuple[int, int], Any]:
        try:
            values = await self.client.get_properties(self.device, POLLED_PROPERTIES)
        except DreameAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except DreameError as err:
            raise UpdateFailed(str(err)) from err

        self._persist_refresh_token()
        await self._async_update_map_list(values.get(PROP_MAP_LIST))
        state = values.get(PROP_STATE)
        moving = state in CLEANING_STATES or state in RETURNING_STATES
        was_moving, self._was_moving = self._was_moving, moving
        await self._async_update_live_map(moving, was_moving)
        if not moving:
            await self._async_update_last_cleaning(force=was_moving)
        # Keep last known values for properties that this model does not report.
        return {**(self.data or {}), **values}

    async def _async_update_live_map(self, moving: bool, was_moving: bool) -> None:
        """Keep the live map going; with MQTT the frames arrive as pushes.

        - robot starts moving: request a full frame right away
        - while moving: if no frame arrived for a while, request one (rate limited), and clear the
          map when nothing usable comes in (an empty map is better than stale data)
        - idle: refresh occasionally"""
        tracker = self.tracker
        if moving:
            age = tracker.age()
            if not was_moving:
                await tracker.request_full_map(force=True)
            elif age is None or age > LIVE_MAP_STALE_AFTER / 2:
                await tracker.request_full_map()
            age = tracker.age()
            if tracker.frame is not None and (age is None or age > LIVE_MAP_STALE_AFTER):
                tracker.clear("no live map updates received")
        elif was_moving or time.monotonic() - self._live_map_time > LIVE_MAP_IDLE_INTERVAL:
            self._live_map_time = time.monotonic()
            await tracker.request_full_map(force=True)

    async def _async_update_last_cleaning(self, force: bool = False) -> None:
        """Track the last map the robot uploaded (result of the last cleaning).

        Checks the cloud-stored object name at most once a minute (and right after a run);
        downloads only when it changed."""
        if not force and time.monotonic() - self._last_cleaning_check < LAST_CLEANING_CHECK_INTERVAL:
            return
        self._last_cleaning_check = time.monotonic()
        try:
            object_name = await fetch_last_map_object(self.client, self.device)
            if not object_name or object_name == self._last_cleaning_object:
                return
            frame = await frame_from_object(self.client, self.device, object_name)
        except (DreameError, MapDecodeError, ValueError) as err:
            _LOGGER.debug("Last cleaning map unavailable: %s", err)
            return
        self._last_cleaning_object = object_name
        if frame.full and frame.grid:
            frame.grid.robot = None  # robot is back at the dock; the path is what matters
            self.last_cleaning = frame
            self.last_cleaning_updated = dt_util.utcnow()
            self.floor_switched = False  # a new cleaning result beats the saved floor map

    async def _async_update_map_list(self, value: Any, force: bool = False) -> None:
        """Re-download the floor list only when the MAP_LIST property changed."""
        if value is None or (value == self._map_list_value and not force):
            return
        try:
            map_list = await fetch_map_list(self.client, self.device, value)
        except (DreameError, ValueError) as err:
            _LOGGER.warning("Could not load floor list: %s", err)
            return
        self._map_list_value = value
        self.map_list = map_list
        # Floor entities are only created at platform setup, so compare with the floors they were
        # built from. That also covers a floor list that failed to load at startup (e.g. a DNS
        # timeout): the entities were then skipped and need a reload once the list arrives.
        built_from = self.floors_at_setup
        if built_from is not None and set(self.floors) != built_from:
            _LOGGER.info("Floors changed (%s -> %s), reloading", sorted(built_from), sorted(self.floors))
            self.floors_at_setup = set(self.floors)  # schedule the reload only once
            self.hass.config_entries.async_schedule_reload(self.config_entry.entry_id)

    def floor_by_name_or_id(self, floor: str | int) -> Floor:
        for item in self.floors.values():
            if str(item.map_id) == str(floor) or item.name.casefold() == str(floor).casefold():
                return item
        raise ServiceValidationError(f"Unknown floor '{floor}', known: {[f.name for f in self.floors.values()]}")

    async def async_select_floor(self, map_id: int, start: bool = False) -> None:
        """Switch floor (and optionally start the default cleaning for that floor)."""
        if self._floor_busy:
            raise HomeAssistantError("A floor switch is already in progress")
        self._floor_busy = True
        try:
            if start:
                current = self.map_list.current_id if self.map_list else None
                await clean_floor(self.client, self.device, map_id, current)
                if current != map_id:
                    self._map_list_value = None  # force refresh of the floor list
            else:
                self.map_list = await switch_floor(self.client, self.device, map_id)
            self.floor_switched = not start
        except DreameError as err:
            raise HomeAssistantError(f"Floor switch failed: {err}") from err
        finally:
            self._floor_busy = False
        # Room ids are per floor: a selection from the previous floor could point at another room.
        if self.selected_room not in self.current_rooms:
            self.selected_room = None
        self.async_update_listeners()  # room select shows the new floor's rooms right away
        await self.async_request_refresh()

    def _persist_refresh_token(self) -> None:
        token = self.client.refresh_token
        if token and token != self.config_entry.data.get(CONF_REFRESH_TOKEN):
            self.hass.config_entries.async_update_entry(
                self.config_entry, data={**self.config_entry.data, CONF_REFRESH_TOKEN: token}
            )

    @property
    def current_rooms(self) -> dict[int, str]:
        """Rooms (segment id -> name) of the floor the robot is on."""
        floor = self.current_floor
        return dict(floor.rooms) if floor else {}

    async def async_clean_rooms(
        self, rooms: list[int], repeats: int = 1, suction: int | None = None, water: int | None = None
    ) -> None:
        """Clean specific rooms (segment ids) with the current or given suction/water settings."""
        data = self.data or {}
        fan = suction or data.get(PROP_SUCTION_LEVEL) or 1
        water = water or data.get(PROP_WATER_VOLUME) or 2
        # Entry: [segment_id, repeats, suction, water, order]. Newer models expect order=1 for every room.
        selects = [[room, repeats, fan, water, 1] for room in rooms]
        await self.async_action(
            ACTION_START_CUSTOM,
            [
                {"piid": PROP_STATUS[1], "value": STATUS_SEGMENT_CLEANING},
                {"piid": PROP_CLEANING_PROPERTIES[1], "value": json.dumps({"selects": selects}, separators=(",", ":"))},
            ],
        )

    async def async_action(self, siid_aiid: tuple[int, int], params: list | None = None) -> None:
        """Run an action and refresh state shortly after."""
        try:
            await self.client.action(self.device, *siid_aiid, params)
        except DreameError as err:
            raise HomeAssistantError(f"Command failed: {err}") from err
        await self.async_request_refresh()

    async def async_set_property(self, siid_piid: tuple[int, int], value: Any) -> None:
        try:
            await self.client.set_property(self.device, *siid_piid, value)
        except DreameError as err:
            raise HomeAssistantError(f"Command failed: {err}") from err
        self.async_set_updated_data({**(self.data or {}), siid_piid: value})
