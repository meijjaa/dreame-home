"""The Dreame Home integration (Dreamehome cloud)."""

from __future__ import annotations

from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import DreameAuthError, DreameCloudClient, DreameError
from .const import CONF_DID, CONF_REFRESH_TOKEN, CONF_REGION
from .coordinator import DreameConfigEntry, DreameCoordinator
from .floors import load_map_iv

PLATFORMS: list[Platform] = [Platform.VACUUM, Platform.SENSOR, Platform.BINARY_SENSOR, Platform.SELECT, Platform.BUTTON, Platform.IMAGE]


async def async_setup_entry(hass: HomeAssistant, entry: DreameConfigEntry) -> bool:
    """Set up Dreame Home from a config entry."""
    client = DreameCloudClient(
        async_get_clientsession(hass),
        entry.data[CONF_USERNAME],
        entry.data[CONF_PASSWORD],
        entry.data[CONF_REGION],
        entry.data.get(CONF_REFRESH_TOKEN),
    )
    try:
        await client.login()
        device = await client.get_device_info(entry.data[CONF_DID])
        device.map_iv = await hass.async_add_executor_job(load_map_iv, device.model)
    except DreameAuthError as err:
        raise ConfigEntryAuthFailed(str(err)) from err
    except DreameError as err:
        raise ConfigEntryNotReady(str(err)) from err

    coordinator = DreameCoordinator(hass, entry, client, device)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    # The select and button platforms only create floor entities when floors are known right now.
    coordinator.floors_at_setup = set(coordinator.floors)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # Realtime status and live map; polling keeps working when MQTT is unavailable.
    await coordinator.async_start_push()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: DreameConfigEntry) -> bool:
    """Unload a config entry."""
    await entry.runtime_data.async_stop_push()
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
