"""Config flow for Dreame Home."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import SelectSelector, SelectSelectorConfig, SelectSelectorMode

from .api import DreameAuthError, DreameCloudClient, DreameDevice, DreameError
from .const import CONF_DID, CONF_REFRESH_TOKEN, CONF_REGION, DEFAULT_REGION, DOMAIN, REGIONS

_LOGGER = logging.getLogger(__name__)

USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_USERNAME): str,
        vol.Required(CONF_PASSWORD): str,
        vol.Required(CONF_REGION, default=DEFAULT_REGION): SelectSelector(
            SelectSelectorConfig(options=REGIONS, mode=SelectSelectorMode.DROPDOWN, translation_key="region")
        ),
    }
)


class DreameHomeConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Dreame Home."""

    VERSION = 1

    def __init__(self) -> None:
        self._credentials: dict[str, Any] = {}
        self._devices: dict[str, DreameDevice] = {}

    async def _async_login(self, data: dict[str, Any]) -> tuple[DreameCloudClient | None, dict[str, str]]:
        client = DreameCloudClient(
            async_get_clientsession(self.hass), data[CONF_USERNAME], data[CONF_PASSWORD], data[CONF_REGION]
        )
        try:
            await client.login()
        except DreameAuthError:
            return None, {"base": "invalid_auth"}
        except DreameError:
            _LOGGER.exception("Could not reach the Dreame cloud")
            return None, {"base": "cannot_connect"}
        return client, {}

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            client, errors = await self._async_login(user_input)
            if client:
                try:
                    devices = await client.get_devices()
                except DreameError:
                    _LOGGER.exception("Could not fetch device list")
                    errors["base"] = "cannot_connect"
                else:
                    self._devices = {d.did: d for d in devices if ".vacuum." in d.model}
                    if not self._devices:
                        return self.async_abort(reason="no_devices")
                    self._credentials = {**user_input, CONF_REFRESH_TOKEN: client.refresh_token}
                    return await self.async_step_device()

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(USER_SCHEMA, user_input),
            errors=errors,
        )

    async def async_step_device(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is None and len(self._devices) == 1:
            user_input = {CONF_DID: next(iter(self._devices))}

        if user_input is not None:
            device = self._devices[user_input[CONF_DID]]
            await self.async_set_unique_id(device.did)
            self._abort_if_unique_id_configured()
            return self.async_create_entry(title=device.name, data={**self._credentials, CONF_DID: device.did})

        options = {did: f"{d.name} ({d.model})" for did, d in self._devices.items()}
        return self.async_show_form(
            step_id="device",
            data_schema=vol.Schema({vol.Required(CONF_DID): vol.In(options)}),
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            data = {**entry.data, CONF_PASSWORD: user_input[CONF_PASSWORD]}
            client, errors = await self._async_login(data)
            if client:
                return self.async_update_reload_and_abort(
                    entry, data={**data, CONF_REFRESH_TOKEN: client.refresh_token}
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_PASSWORD): str}),
            description_placeholders={"username": entry.data[CONF_USERNAME]},
            errors=errors,
        )
