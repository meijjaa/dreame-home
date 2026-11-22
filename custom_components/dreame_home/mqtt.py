"""Push updates from the Dreame cloud over MQTT, independent of Home Assistant.

Connection details follow Tasshack/dreame-vacuum (MIT):
- host:port = the device's bindDomain, TLS with Dreame's private root CA (no hostname check)
- client id  = "p_" + md5(did + "mqtt" + visitor id), username = account uid, password = access token
- topic      = /status/<did>/<masterUid>/<model>/<region>/
- the broker expects bit 0x08 set in the CONNECT flags byte (mimics the official app)

Messages are JSON {"data": {"method": "properties_changed", "params": [{"siid", "piid", "value"}]}}.
paho runs its own network thread; callbacks are handed to the asyncio loop with call_soon_threadsafe.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import ssl
from collections.abc import Callable
from typing import Any

import paho.mqtt.client as mqtt

from .api import DreameCloudClient, DreameDevice, DreameError

_LOGGER = logging.getLogger(__name__)

DREAME_ROOT_CA = """-----BEGIN CERTIFICATE-----
MIIDDzCCAfegAwIBAgIJAPvMK3fFXUEgMA0GCSqGSIb3DQEBCwUAMB0xGzAZBgNV
BAMMEkdsb2JhbFNpZ24gUm9vdCBDQTAgFw02OTEyMzExNjAwMDBaGA8yOTY5MDUw
MjE2MDAwMFowHTEbMBkGA1UEAwwSR2xvYmFsU2lnbiBSb290IENBMIIBIjANBgkq
hkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAtdVI+1rZpIpB8YlmnzWFnvJyGzlBbxEh
RwgSanox6OypwX27htEFFJzMxz5YGv9nABm3b3SUB+0zcAkJYw/Q9lZoT1w0m9Cr
5KJMxofpD8JjsZWFE5hvJ5NIyRS4tOgimGsIfvHGMzihZ9sLnq7kBtX7u5hIv/A5
eSvifaroS2NombTFMQrV6ZNIvpFALbMUbp02+mexm7P59c7OzJVupQAWJSFOepIu
UwhyYLe1oR/HTiKcIuzDSp49QxhSNYuLpSUOYo/YU4GTMoKEhXD7u+AyeOzuHrnV
H7+/U7TlXFtMkyt+ZwQw+s8+/jzi4v9jG5XL82uVbr2FN0EC0PEhrwIDAQABo1Aw
TjAdBgNVHQ4EFgQUQXiLQz2aun8vl2Hy1RCja8nZ4qMwHwYDVR0jBBgwFoAUQXiL
Qz2aun8vl2Hy1RCja8nZ4qMwDAYDVR0TBAUwAwEB/zANBgkqhkiG9w0BAQsFAAOC
AQEAaAuVj1RNRRXfV7wk2VtLr6aKPoi7mlG9OSijHxAbmwV1KMyGR6gUpqToBpe/
xQN+AjJK1Unex0hkN7+RZhpe8ajWqtniZ+oq9Xd+be0JW2KqZmA18r5arJj4DiCt
Asa557/RNxuiIMc/uwvPtVq2C9uPX562esS02e2bRODH+l+aKcFzeCKotccJGej7
NrfwypYpmoqrwko/4pe9cMBc3O1CLl2ZYy+YreHMFitmL6xGnC4a6HuTcZgK/ntj
zewB8u+e2dMQwnBclahtLtb8oMmCHCWlgMTVU1MrjlWldvULalpMnIE5gsHKNXeC
z0PJitlGIfun4TuQQhVCf5B2aA==
-----END CERTIFICATE-----
"""

KEEPALIVE = 60


class _DreameClient(mqtt.Client):
    def _packet_queue(self, command, packet, *args, **kwargs):  # type: ignore[override]
        if command == 0x10:  # CONNECT: set bit 3 of the connect flags byte
            packet = bytearray(packet)
            i = 1
            while packet[i] & 0x80:  # skip the remaining-length bytes
                i += 1
            packet[i + 8] |= 0x08
        return super()._packet_queue(command, packet, *args, **kwargs)


def _ssl_context() -> ssl.SSLContext:
    """Trust public CAs plus Dreame's private root (blocking: loads system certificates)."""
    ctx = ssl.create_default_context()
    ctx.load_verify_locations(cadata=DREAME_ROOT_CA)
    ctx.check_hostname = False  # the private chain does not match the host name
    # Python 3.13+ enables strict X.509 checks by default; Dreame's private root lacks the
    # Authority Key Identifier extension that strict mode requires. The chain is still verified.
    ctx.verify_flags &= ~getattr(ssl, "VERIFY_X509_STRICT", 0)
    return ctx


class DreameMqtt:
    """MQTT push connection for one device."""

    def __init__(
        self,
        loop: asyncio.AbstractEventLoop,
        client: DreameCloudClient,
        device: DreameDevice,
        on_message: Callable[[dict[str, Any]], None],
        on_connection: Callable[[bool], None] | None = None,
    ) -> None:
        self._loop = loop
        self._api = client
        self._device = device
        self._on_message = on_message
        self._on_connection = on_connection
        self._mqtt: _DreameClient | None = None
        self.connected = False
        self.last_error: str | None = None

        host, _, port = (device.bind_domain or "").partition(":")
        if not host or not port:
            raise DreameError(f"Device has no MQTT host (bindDomain={device.bind_domain!r})")
        self.host, self.port = host, int(port)
        master_uid = device.raw.get("masterUid")
        if not master_uid:
            raise DreameError("Device info has no masterUid")
        self.topic = f"/status/{device.did}/{master_uid}/{device.model}/{client.region}/"

    async def async_start(self) -> None:
        token = await self._api.async_valid_token()
        if not self._api.uid:
            raise DreameError("Login response had no uid")
        await self._loop.run_in_executor(None, self._start, token)

    def _start(self, token: str) -> None:
        client_id = "p_" + hashlib.md5(f"{self._device.did}mqtt{self._api.visitor_id}".encode()).hexdigest()
        client = _DreameClient(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id, clean_session=True)
        client.tls_set_context(_ssl_context())
        client.username_pw_set(self._api.uid, token)
        client.reconnect_delay_set(1, 60)
        client.enable_logger(logging.getLogger(f"{__name__}.paho"))  # TLS errors end up here
        client.on_connect = self._handle_connect
        client.on_connect_fail = self._handle_connect_fail
        client.on_disconnect = self._handle_disconnect
        client.on_message = self._handle_message
        self._mqtt = client
        _LOGGER.debug("Connecting MQTT %s:%s topic %s", self.host, self.port, self.topic)
        client.connect_async(self.host, self.port, keepalive=KEEPALIVE)
        client.loop_start()

    async def async_stop(self) -> None:
        client, self._mqtt = self._mqtt, None
        if client is not None:
            await self._loop.run_in_executor(None, self._stop, client)

    @staticmethod
    def _stop(client: mqtt.Client) -> None:
        client.disconnect()
        client.loop_stop()

    # ------------------------------------------------------------ paho thread

    def _handle_connect(self, client, userdata, flags, reason_code, properties) -> None:
        if reason_code.is_failure:
            self.last_error = f"connect refused: {reason_code}"
            _LOGGER.debug("MQTT connect refused: %s", reason_code)
            self._loop.call_soon_threadsafe(self._refresh_credentials)
            return
        self.last_error = None
        client.subscribe(self.topic)
        self._set_connected(True)

    def _handle_connect_fail(self, client, userdata) -> None:
        """Network/TLS failure before the broker answered (paho retries automatically)."""
        self.last_error = "could not connect (network or TLS error; enable debug logging for details)"
        _LOGGER.debug("MQTT connect to %s:%s failed", self.host, self.port)

    def _handle_disconnect(self, client, userdata, flags, reason_code, properties) -> None:
        if self._mqtt is None:
            return  # stopped on purpose
        self.last_error = f"disconnected: {reason_code}"
        _LOGGER.debug("MQTT disconnected: %s", reason_code)
        self._set_connected(False)
        # The token may have expired; make sure the automatic reconnect uses a fresh one.
        self._loop.call_soon_threadsafe(self._refresh_credentials)

    def _handle_message(self, client, userdata, message) -> None:
        try:
            payload = json.loads(message.payload.decode("utf-8"))
        except ValueError:
            _LOGGER.debug("Ignoring non-JSON MQTT message on %s", message.topic)
            return
        data = payload.get("data") if isinstance(payload, dict) else None
        if isinstance(data, dict):
            self._loop.call_soon_threadsafe(self._on_message, data)

    def _set_connected(self, connected: bool) -> None:
        if connected != self.connected:
            self.connected = connected
            if self._on_connection:
                self._loop.call_soon_threadsafe(self._on_connection, connected)

    # ------------------------------------------------------------ event loop

    def _refresh_credentials(self) -> None:
        self._loop.create_task(self._async_refresh_credentials())

    async def _async_refresh_credentials(self) -> None:
        try:
            token = await self._api.async_valid_token()
        except DreameError as err:
            _LOGGER.debug("MQTT token refresh failed: %s", err)
            return
        if self._mqtt is not None:
            self._mqtt.username_pw_set(self._api.uid, token)


def map_properties(params: list[dict[str, Any]]) -> dict[tuple[int, int], Any]:
    """Convert properties_changed params into {(siid, piid): value}."""
    values: dict[tuple[int, int], Any] = {}
    for param in params or []:
        if isinstance(param, dict) and "siid" in param and "piid" in param:
            values[(int(param["siid"]), int(param["piid"]))] = param.get("value")
    return values
