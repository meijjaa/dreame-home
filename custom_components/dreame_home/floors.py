"""Floor (saved map) handling, independent of Home Assistant."""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import time
from pathlib import Path

from .api import DreameCloudClient, DreameDevice, DreameError
from .const import (
    ACTION_REQUEST_MAP,
    ACTION_START,
    ACTION_UPDATE_MAP_DATA,
    FLOOR_SWITCH_POLL,
    FLOOR_SWITCH_TIMEOUT,
    PROP_FRAME_INFO,
    PROP_MAP_DATA,
    PROP_MAP_EXTEND_DATA,
    PROP_MAP_LIST,
    PROP_OBJECT_NAME,
)
from .maps import MapDecodeError, MapFrame, MapList, decode_map_frame, parse_map_list, parse_map_list_property

_LOGGER = logging.getLogger(__name__)


class FloorSwitchError(DreameError):
    """The robot did not switch to the requested floor."""


async def fetch_map_list(
    client: DreameCloudClient, device: DreameDevice, map_list_value: str | None = None
) -> MapList | None:
    """Download and parse the saved map list. Returns None if the device has none."""
    if map_list_value is None:
        values = await client.get_properties(device, [PROP_MAP_LIST])
        map_list_value = values.get(PROP_MAP_LIST)
    object_name, _ = parse_map_list_property(map_list_value)
    if not object_name:
        _LOGGER.debug("No map list object (value=%r)", map_list_value)
        return None
    content = await client.get_file(device, object_name)
    return await asyncio.get_running_loop().run_in_executor(None, parse_map_list, content, device.map_iv)


def _short(value: object, limit: int = 300) -> str:
    text = str(value)
    return text if len(text) <= limit else text[:limit] + "..."


async def _decode(device: DreameDevice, raw_map: str, key: str | None) -> MapFrame:
    return await asyncio.get_running_loop().run_in_executor(None, decode_map_frame, raw_map, device.map_iv, key)


async def frame_from_object(client: DreameCloudClient, device: DreameDevice, object_name: str) -> MapFrame:
    name, _, key = object_name.partition(",")
    content = (await client.get_file(device, name)).decode()
    return await _decode(device, content, key or None)


async def fetch_live_map(client: DreameCloudClient, device: DreameDevice) -> MapFrame:
    """Ask the robot for a fresh full (I) frame: current map, robot position and path.

    Works when idle; while cleaning the Dreame cloud tends to answer without map data
    (updates then go out as MQTT P frames). Raises MapDecodeError with the raw answer.
    """
    result = await client.action(
        device,
        *ACTION_REQUEST_MAP,
        [{"piid": PROP_FRAME_INFO[1], "value": json.dumps(
            {"req_type": 1, "frame_type": "I", "force_type": 1}, separators=(",", ":"))}],
    )
    values = {}
    if isinstance(result, dict):
        values = {p.get("piid"): p.get("value") for p in result.get("out") or [] if p.get("value")}
    if values.get(PROP_OBJECT_NAME[1]):
        frame = await frame_from_object(client, device, values[PROP_OBJECT_NAME[1]])
    elif values.get(PROP_MAP_DATA[1]):
        frame = await _decode(device, values[PROP_MAP_DATA[1]], None)
    else:
        raise MapDecodeError(f"Robot returned no map data: {_short(result)}")
    if not (frame.full and frame.grid):
        raise MapDecodeError(f"Robot returned frame type {frame.frame_type!r}, not a full map")
    return frame


async def fetch_last_map_object(client: DreameCloudClient, device: DreameDevice) -> str | None:
    """Object name of the last map file the robot uploaded (the result of the last cleaning).

    Cloud-stored property 6.3, so this does not wake or bother the robot."""
    stored = await client.get_cloud_properties(device, [PROP_OBJECT_NAME])
    object_name = stored.get(PROP_OBJECT_NAME)
    if isinstance(object_name, str) and object_name.startswith("["):
        object_name = json.loads(object_name)
    if isinstance(object_name, list):
        object_name = object_name[0] if object_name else None
    return object_name or None


@functools.cache
def _map_keys() -> dict[str, str]:
    return json.loads((Path(__file__).parent / "map_keys.json").read_text())


def load_map_iv(model: str) -> str | None:
    """Look up the map IV for a model (blocking file read on first call)."""
    return _map_keys().get(model.rsplit(".", 1)[-1])


async def switch_floor(
    client: DreameCloudClient,
    device: DreameDevice,
    map_id: int,
    timeout: float = FLOOR_SWITCH_TIMEOUT,
) -> MapList:
    """Select a saved map and wait until the robot reports it as current."""
    await client.action(
        device,
        *ACTION_UPDATE_MAP_DATA,
        [{"piid": PROP_MAP_EXTEND_DATA[1], "value": json.dumps({"sm": {}, "mapid": map_id}, separators=(",", ":"))}],
    )
    deadline = time.monotonic() + timeout
    last: MapList | None = None
    while time.monotonic() < deadline:
        await asyncio.sleep(FLOOR_SWITCH_POLL)
        try:
            last = await fetch_map_list(client, device)
        except (DreameError, ValueError) as err:
            _LOGGER.debug("Map list fetch during floor switch failed: %s", err)
            continue
        if last and last.current_id == map_id:
            return last
    current = last.current_id if last else None
    raise FloorSwitchError(f"Robot did not switch to map {map_id} within {timeout:.0f}s (current: {current})")


async def clean_floor(client: DreameCloudClient, device: DreameDevice, map_id: int, current_id: int | None) -> None:
    """Switch to the floor if needed, then start the default cleaning for it."""
    if current_id != map_id:
        await switch_floor(client, device, map_id)
    await client.action(device, *ACTION_START)
