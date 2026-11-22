"""Live map tracking from MQTT pushes (and on-demand requests), independent of Home Assistant."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable
from typing import Any

from .api import DreameCloudClient, DreameDevice, DreameError
from .const import ACTION_REQUEST_MAP, PROP_FRAME_INFO, PROP_MAP_DATA, PROP_OBJECT_NAME
from .maps import LiveMap, MapDecodeError, MapFrame, RawMap, decode_raw

_LOGGER = logging.getLogger(__name__)

MAX_QUEUED_FRAMES = 30
RESYNC_INTERVAL = 20  # seconds between full-map requests


class LiveMapTracker:
    """Keeps the current map up to date from I and P frames."""

    def __init__(
        self,
        client: DreameCloudClient,
        device: DreameDevice,
        on_update: Callable[[], None] | None = None,
    ) -> None:
        self._client = client
        self._device = device
        self._on_update = on_update
        self._live: LiveMap | None = None
        self._queue: dict[int, RawMap] = {}
        self._last_request = float("-inf")
        self._lock = asyncio.Lock()
        self.frame: MapFrame | None = None
        self.updated: float | None = None  # monotonic time of the last applied frame
        self.error: str | None = None
        self.stats = {"I": 0, "P": 0, "queued": 0, "resyncs": 0}

    def age(self) -> float | None:
        return None if self.updated is None else time.monotonic() - self.updated

    def clear(self, reason: str) -> None:
        """Forget the live map (an empty map is better than stale data)."""
        if self.frame is not None or self._live is not None:
            self._live, self.frame, self._queue = None, None, {}
            self.error = reason
            self._notify()

    async def handle_properties(self, values: dict[tuple[int, int], Any]) -> None:
        """Handle pushed map properties (6.1 raw frame, 6.3 object name)."""
        object_name = values.get(PROP_OBJECT_NAME)
        raw_map = values.get(PROP_MAP_DATA)
        async with self._lock:
            try:
                if object_name:
                    await self._add_object(object_name)
                if raw_map:
                    await self._add(await self._decode(raw_map, None))
            except (DreameError, MapDecodeError, ValueError) as err:
                self.error = str(err)
                _LOGGER.debug("Live map update failed: %s", err)

    async def request_full_map(self, force: bool = False) -> bool:
        """Ask the robot for a full frame (rate limited). The answer arrives either directly
        or as a 6.3 push. Returns True when a frame was received directly."""
        if not force and time.monotonic() - self._last_request < RESYNC_INTERVAL:
            return False
        self._last_request = time.monotonic()
        try:
            result = await self._client.action(
                self._device,
                *ACTION_REQUEST_MAP,
                [{"piid": PROP_FRAME_INFO[1], "value": json.dumps(
                    {"req_type": 1, "frame_type": "I", "force_type": 1}, separators=(",", ":"))}],
            )
        except DreameError as err:
            self.error = f"map request failed: {err}"
            return False
        values = {}
        if isinstance(result, dict):
            values = {(PROP_MAP_DATA[0], p.get("piid")): p.get("value")
                      for p in result.get("out") or [] if p.get("value")}
        if not values:
            _LOGGER.debug("Map request answered without data, waiting for push: %s", str(result)[:200])
            return False
        before = self.stats["I"]
        await self.handle_properties(values)
        return self.stats["I"] > before

    # -------------------------------------------------------------- internals

    async def _decode(self, raw: str, key: str | None) -> RawMap:
        return await asyncio.get_running_loop().run_in_executor(None, decode_raw, raw, self._device.map_iv, key)

    async def _add_object(self, object_name: str) -> None:
        name, _, key = object_name.partition(",")
        content = (await self._client.get_file(self._device, name)).decode()
        await self._add(await self._decode(content, key or None))

    async def _add(self, raw: RawMap) -> None:
        if raw.frame_type != "P":
            self._live = LiveMap(raw)
            self.stats["I"] += 1
            _LOGGER.debug("Live map: full frame map %s frame %s", raw.map_id, raw.frame_id)
        elif self._live is not None and self._live.accepts(raw):
            self._live.apply(raw)
            self.stats["P"] += 1
        else:
            if self._live is None or raw.map_id != self._live.map_id or raw.frame_id > self._live.frame_id:
                self._queue[raw.frame_id] = raw
                self.stats["queued"] += 1
                if len(self._queue) > MAX_QUEUED_FRAMES:
                    self._queue.pop(min(self._queue))
                self._resync()
            return  # nothing new to show yet

        # Apply queued frames that now fit.
        for frame_id in sorted(self._queue):
            queued = self._queue.pop(frame_id)
            if self._live.accepts(queued):
                self._live.apply(queued)
                self.stats["P"] += 1
            elif queued.frame_id > self._live.frame_id and queued.map_id == self._live.map_id:
                self._queue[frame_id] = queued  # still a gap; keep
                break

        live = self._live
        self.frame = await asyncio.get_running_loop().run_in_executor(None, live.frame)
        self.updated = time.monotonic()
        self.error = None
        self._notify()

    def _resync(self) -> None:
        if time.monotonic() - self._last_request >= RESYNC_INTERVAL:
            self.stats["resyncs"] += 1
            asyncio.get_running_loop().create_task(self.request_full_map())

    def _notify(self) -> None:
        if self._on_update:
            self._on_update()
