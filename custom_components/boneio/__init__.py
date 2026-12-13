"""Home Assistant integration for boneIO Black controllers."""

from __future__ import annotations

from base64 import b64decode

from aioboneio import Client, Key, pinned_context
from homeassistant.const import CONF_HOST, CONF_PORT, EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Event, HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util.ssl import get_default_context

from .const import CONF_CA, CONF_KEY, CONF_TRUST
from .hub import BoneIOConfigEntry, BoneIOHub

PLATFORMS = [Platform.SWITCH]


async def async_setup_entry(hass: HomeAssistant, entry: BoneIOConfigEntry) -> bool:
    """Connect to the controller and set up its platforms."""
    data = entry.data
    tls = pinned_context(b64decode(data[CONF_CA])) if data[CONF_TRUST] == "pinned" else get_default_context()

    async def store_key(key: Key) -> None:
        # No update listener reloads the entry, so the running client carries on with the new key.
        hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_KEY: key.to_dict()})

    client = Client(
        async_get_clientsession(hass),
        data[CONF_HOST],
        Key.from_dict(data[CONF_KEY]),
        tls=tls,
        port=data[CONF_PORT],
        on_new_key=store_key,
    )
    hub = BoneIOHub(hass, entry, client)
    await hub.async_start()
    entry.runtime_data = hub

    async def stop(event: Event) -> None:
        await hub.async_stop()

    entry.async_on_unload(hass.bus.async_listen(EVENT_HOMEASSISTANT_STOP, stop))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: BoneIOConfigEntry) -> bool:
    """Unload the platforms, then end the connection."""
    if unloaded := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        await entry.runtime_data.async_stop()
    return unloaded
