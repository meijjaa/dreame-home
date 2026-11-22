"""Async client for the Dreamehome cloud API.

Protocol notes (learned from Tasshack/dreame-vacuum):
- Login: OAuth2 password grant on https://{region}.iot.dreame.tech:13267/dreame-auth/oauth/token
  with password = md5(password + salt).
- API calls: JSON POST, body signed with md5(spliced_params + timestamp_ms + client_id).
- Device commands go through dreame-iot-com-{host}/device/sendCommand using MIoT
  style methods (get_properties / set_properties / action).
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import secrets
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import aiohttp
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

_LOGGER = logging.getLogger(__name__)

API_HOST = ".iot.dreame.tech"
API_PORT = 13267
PASSWORD_SALT = "RAylYC%fmSKp7%Tq"
BASIC_AUTH = "ZHJlYW1lX2FwcHYxOkFQXmR2QHpAU1FZVnhOODg="
CLIENT_ID = b"EETjszu*XI5znHsI"
APP_VERSION = "102060300"
USER_AGENT = "Dart/3.9 (dart:io)"
DEFAULT_TENANT = "000000"

LOGIN_PATH = "/dreame-auth/oauth/token"
DEVICE_LIST_PATH = "dreame-user-iot/iotuserbind/device/listV2"
DEVICE_INFO_PATH = "dreame-user-iot/iotuserbind/device/info"
SEND_COMMAND_PATH = "device/sendCommand"
CLOUD_PROPS_PATH = "dreame-user-iot/iotstatus/props"
FILE_URL_PATH ="dreame-user-iot/iotfile/getDownloadUrl"
FILE_USER_AGENT = "okhttp/4.12.0"

REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=15)


class DreameError(Exception):
    """Generic API error."""


class DreameAuthError(DreameError):
    """Credentials rejected."""


class DreameConnectionError(DreameError):
    """Cloud unreachable or device offline."""


@dataclass
class DreameDevice:
    """A device bound to the account."""

    did: str
    model: str
    name: str
    mac: str | None
    bind_domain: str | None
    online: bool | None
    raw: dict[str, Any]
    map_iv: str | None = None  # per-model AES IV for encrypted maps, see maps.load_map_iv

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> DreameDevice:
        info = data.get("deviceInfo") or {}
        return cls(
            did=str(data["did"]),
            model=data.get("model", ""),
            name=data.get("customName") or info.get("displayName") or data.get("model", "Dreame"),
            mac=data.get("mac"),
            bind_domain=data.get("bindDomain"),
            online=data.get("online"),
            raw=data,
        )


def _md5(value: str) -> str:
    return hashlib.md5(value.encode("utf-8")).hexdigest()


def _splice(obj: dict[str, Any], top: bool) -> str:
    """Build the canonical string the server uses to verify the request signature."""
    parts: list[str] = []
    for key in sorted(obj):
        value = obj[key]
        if isinstance(value, dict):
            inner = _splice(value, False)
            parts.append(f"{key}=[{inner}]" if inner else f"{key}=]")
        elif isinstance(value, list):
            if top:
                dumped = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
                parts.append(f"{key}={dumped}")
        elif isinstance(value, bool):
            parts.append(f"{key}={'true' if value else 'false'}")
        elif value is None:
            parts.append(f"{key}=null")
        elif top:
            parts.append(f"{key}={value}")
        else:
            parts.append(f"{key}={json.dumps(value, ensure_ascii=False)}")
    return "&".join(parts)


class DreameCloudClient:
    """Minimal async Dreamehome cloud client."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        username: str,
        password: str,
        region: str = "eu",
        refresh_token: str | None = None,
    ) -> None:
        self._session = session
        self._username = username
        self._password = password
        self._region = region
        self._refresh_token = refresh_token
        self.uid: str | None = None  # account id, MQTT username
        self._access_token: str | None = None
        self._expires_at = 0.0
        self._tenant_id = DEFAULT_TENANT
        self._rlc: str | None = None
        self._visitor = secrets.token_hex(16)
        self._msg_id = secrets.randbelow(100)
        self._lock = asyncio.Lock()

    @property
    def base_url(self) -> str:
        return f"https://{self._region}{API_HOST}:{API_PORT}"

    @property
    def refresh_token(self) -> str | None:
        return self._refresh_token

    @property
    def region(self) -> str:
        return self._region

    @property
    def visitor_id(self) -> str:
        return self._visitor

    @property
    def access_token(self) -> str | None:
        return self._access_token

    async def async_valid_token(self) -> str:
        """Current access token, refreshed when it is about to expire (MQTT password)."""
        await self._ensure_token()
        if not self._access_token:
            raise DreameAuthError("No access token")
        return self._access_token

    # ------------------------------------------------------------------ auth

    def _headers(self, content_type: str) -> dict[str, str]:
        meta = (
            f"cv=a_{APP_VERSION}"
            f";canvasHash={_md5(self._username + 'c')[:8]}"
            f";webglHash={_md5(self._username + 'w')[:8]}"
            f";visitorIdHash={self._visitor}"
        )
        headers = {
            "user-agent": USER_AGENT,
            "dreame-meta": meta,
            "accept-encoding": "gzip",
            "tenant-id": self._tenant_id,
            "authorization": f"Basic {BASIC_AUTH}",
            "content-type": content_type,
        }
        if self._rlc:
            headers["dreame-rlc"] = self._rlc
        if self._access_token:
            headers["dreame-auth"] = self._access_token
        return headers

    def _set_rlc(self, region: str | None, lang: str | None, country: str | None) -> None:
        if not (region and lang and country):
            return
        padder = padding.PKCS7(128).padder()
        data = padder.update(f"{region}|{lang}|{country}".encode()) + padder.finalize()
        enc = Cipher(algorithms.AES(CLIENT_ID), modes.ECB()).encryptor()
        self._rlc = base64.b64encode(enc.update(data) + enc.finalize()).decode()

    async def login(self) -> None:
        """Log in using the refresh token if we have one, else username/password."""
        async with self._lock:
            await self._login_locked()

    async def _login_locked(self) -> None:
        if self._refresh_token:
            try:
                await self._token_request(
                    "grant_type=refresh_token&scope=all&platform=ANDROID&type=account"
                    f"&refresh_token={self._refresh_token}"
                )
                return
            except DreameAuthError:
                _LOGGER.debug("Refresh token rejected, falling back to password login")
                self._refresh_token = None

        hashed = _md5(self._password + PASSWORD_SALT)
        await self._token_request(
            "grant_type=password&scope=all&platform=ANDROID&type=account"
            f"&username={quote(self._username, safe='')}&password={hashed}"
        )

    async def _token_request(self, body: str) -> None:
        self._access_token = None
        try:
            async with self._session.post(
                self.base_url + LOGIN_PATH,
                data=body,
                headers=self._headers("application/x-www-form-urlencoded"),
                timeout=REQUEST_TIMEOUT,
            ) as resp:
                text = await resp.text()
                status = resp.status
        except (aiohttp.ClientError, TimeoutError) as err:
            raise DreameConnectionError(f"Login request failed: {err}") from err

        _LOGGER.debug("Login -> %s (%s)", status, "ok" if status == 200 else text[:500])
        if status in (400, 401, 403):
            raise DreameAuthError(text)
        if status != 200:
            raise DreameConnectionError(f"Login failed ({status}): {text[:200]}")

        data = json.loads(text)
        if "access_token" not in data:
            raise DreameAuthError(text)

        self._access_token = data["access_token"]
        self._refresh_token = data.get("refresh_token", self._refresh_token)
        self._expires_at = time.time() + int(data.get("expires_in", 3600))
        self._tenant_id = data.get("tenant_id", self._tenant_id)
        self.uid = data.get("uid", self.uid)
        self._set_rlc(data.get("region"), data.get("lang"), data.get("country"))

    async def _ensure_token(self) -> None:
        async with self._lock:
            if not self._access_token or time.time() > self._expires_at - 600:
                await self._login_locked()

    # ------------------------------------------------------------- requests

    def _sign(self, params: dict[str, Any]) -> dict[str, Any]:
        ms = int(time.time() * 1000)
        base = _splice(params, True) + str(ms) + CLIENT_ID.decode()
        return {**params, "sign": _md5(base), "timestamp": ms}

    async def _call(self, path: str, params: dict[str, Any] | None = None, retry: bool = True) -> Any:
        await self._ensure_token()
        body = json.dumps(self._sign(params), separators=(",", ":")) if params is not None else None
        try:
            async with self._session.post(
                f"{self.base_url}/{path}",
                data=body,
                headers=self._headers("application/json"),
                timeout=REQUEST_TIMEOUT,
            ) as resp:
                status = resp.status
                text = await resp.text()
        except (aiohttp.ClientError, TimeoutError) as err:
            raise DreameConnectionError(f"Request to {path} failed: {err}") from err

        _LOGGER.debug("POST %s %s -> %s %s", path, body, status, text[:1000])
        if status == 401 and retry:
            self._access_token = None
            return await self._call(path, params, retry=False)
        if status == 401:
            raise DreameAuthError(text)
        if status != 200:
            raise DreameConnectionError(f"{path} returned {status}: {text[:200]}")

        data = json.loads(text)
        if data.get("code") not in (0, None):
            raise DreameError(f"{path} returned error: {data}")
        return data

    # --------------------------------------------------------------- public

    async def get_devices(self) -> list[DreameDevice]:
        data = await self._call(DEVICE_LIST_PATH)
        records = ((data.get("data") or {}).get("page") or {}).get("records") or []
        return [DreameDevice.from_api(r) for r in records]

    async def get_device_info(self, did: str) -> DreameDevice:
        data = await self._call(DEVICE_INFO_PATH, {"did": did})
        return DreameDevice.from_api(data["data"])

    async def send_command(self, device: DreameDevice, method: str, params: Any) -> Any:
        host = ""
        if device.bind_domain:
            host = f"-{device.bind_domain.split('.')[0]}"
        self._msg_id += 1
        payload = {
            "did": device.did,
            "id": self._msg_id,
            "data": {"did": device.did, "id": self._msg_id, "method": method, "params": params},
        }
        data = await self._call(f"dreame-iot-com{host}/{SEND_COMMAND_PATH}", payload)
        result = (data.get("data") or {}).get("result")
        if result is None:
            raise DreameConnectionError(f"No result for {method} (device offline?): {data}")
        return result

    async def get_properties(self, device: DreameDevice, props: list[tuple[int, int]]) -> dict[tuple[int, int], Any]:
        params = [{"did": device.did, "siid": s, "piid": p} for s, p in props]
        result = await self.send_command(device, "get_properties", params)
        return {
            (item["siid"], item["piid"]): item.get("value")
            for item in result
            if item.get("code", 0) == 0 and "value" in item
        }

    async def get_cloud_properties(
        self, device: DreameDevice, props: list[tuple[int, int]]
    ) -> dict[tuple[int, int], Any]:
        """Last values the robot reported to the cloud (no round trip to the robot)."""
        keys = ",".join(f"{s}.{p}" for s, p in props)
        data = await self._call(CLOUD_PROPS_PATH, {"did": device.did, "keys": keys})
        values: dict[tuple[int, int], Any] = {}
        items = data.get("data") or []
        if isinstance(items, dict):
            items = [{"key": k, "value": v} for k, v in items.items()]
        for item in items:
            # key is "siid.piid", sometimes prefixed with the did ("<did>.6.3")
            parts = str(item.get("key", "")).split(".")
            if len(parts) >= 2 and parts[-2].isdigit() and parts[-1].isdigit():
                values[(int(parts[-2]), int(parts[-1]))] = item.get("value")
        return values

    async def set_property(self, device: DreameDevice, siid: int, piid: int, value: Any) -> Any:
        return await self.send_command(
            device, "set_properties", [{"did": device.did, "siid": siid, "piid": piid, "value": value}]
        )

    async def action(self, device: DreameDevice, siid: int, aiid: int, params: list | None = None) -> Any:
        return await self.send_command(
            device, "action", {"did": device.did, "siid": siid, "aiid": aiid, "in": params or []}
        )

    async def get_file(self, device: DreameDevice, object_name: str) -> bytes:
        """Download a device file (e.g. the map list) from the Dreame cloud."""
        data = await self._call(
            FILE_URL_PATH,
            {"did": device.did, "model": device.model, "filename": object_name, "region": self._region},
        )
        url = data.get("data")
        if not url:
            raise DreameError(f"No download url for {object_name}: {data}")
        try:
            async with self._session.get(
                url, headers={"user-agent": FILE_USER_AGENT}, timeout=REQUEST_TIMEOUT
            ) as resp:
                if resp.status != 200:
                    raise DreameConnectionError(f"Download of {object_name} returned {resp.status}")
                return await resp.read()
        except (aiohttp.ClientError, TimeoutError) as err:
            raise DreameConnectionError(f"Download of {object_name} failed: {err}") from err
