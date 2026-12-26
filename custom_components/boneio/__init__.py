"""Home Assistant integration for boneIO Black controllers."""

from __future__ import annotations

from base64 import b64decode

from aioboneio import Client, Key, pinned_context
from homeassistant.config_entries import SIGNAL_CONFIG_ENTRY_CHANGED, ConfigEntry, ConfigEntryChange
from homeassistant.const import CONF_HOST, CONF_PORT, EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import DeviceEntry
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.util.ssl import get_default_context

from .areas import async_get_area_sync, async_remove_area_state
from .const import CONF_CA, CONF_KEY, CONF_TRUST, DOMAIN
from .devices import async_register_devices
from .hub import BoneIOConfigEntry, BoneIOHub, api_refused_issue_id, unsupported_version_issue_id
from .repairs import async_delete_alarm_issues, async_update_alarm_issues, stale_entities_issue_id

PLATFORMS = [
    Platform.ALARM_CONTROL_PANEL,
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CLIMATE,
    Platform.COVER,
    Platform.EVENT,
    Platform.LIGHT,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.UPDATE,
    Platform.VALVE,
    Platform.WATER_HEATER,
]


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
    area_sync = async_get_area_sync(hass)
    hub = BoneIOHub(hass, entry, client)
    area_sync.add_hub(hub)
    # Also run when the setup fails from here on.
    entry.async_on_unload(lambda: area_sync.remove_hub(hub))
    await hub.async_start()
    entry.runtime_data = hub
    # Not when Home Assistant stops: an issue the person ignored stays so over a restart.
    entry.async_on_unload(lambda: async_delete_alarm_issues(hub))

    @callback
    def renamed(change: ConfigEntryChange, changed: ConfigEntry) -> None:
        if changed is entry and change is ConfigEntryChange.UPDATED:
            async_update_alarm_issues(hub)

    # Not an update listener: Home Assistant refuses to reconfigure an entry that has one.
    entry.async_on_unload(async_dispatcher_connect(hass, SIGNAL_CONFIG_ENTRY_CHANGED, renamed))

    async def stop(event: Event) -> None:
        await hub.async_stop()

    entry.async_on_unload(hass.bus.async_listen(EVENT_HOMEASSISTANT_STOP, stop))
    try:
        async_register_devices(hub)
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
        hub.async_platforms_ready()
    except Exception:
        await hub.async_stop()
        raise
    return True


async def async_unload_entry(hass: HomeAssistant, entry: BoneIOConfigEntry) -> bool:
    """End the connection, then unload the platforms, so nothing new reaches a platform being reset."""
    await entry.runtime_data.async_stop()
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: BoneIOConfigEntry) -> None:
    """Drop the repair issues the entry may have raised and what it remembers of its areas."""
    ir.async_delete_issue(hass, DOMAIN, unsupported_version_issue_id(entry))
    ir.async_delete_issue(hass, DOMAIN, api_refused_issue_id(entry))
    ir.async_delete_issue(hass, DOMAIN, stale_entities_issue_id(entry))
    await async_remove_area_state(hass, entry.entry_id)


async def async_remove_config_entry_device(hass: HomeAssistant, entry: BoneIOConfigEntry, device: DeviceEntry) -> bool:
    """Let the user delete a device only once the controller no longer reports it."""
    if not hasattr(entry, "runtime_data"):
        # The entry failed to set up, so there is no controller picture to hold a device against.
        return True
    devices = entry.runtime_data.client.devices
    return not any(domain == DOMAIN and identifier in devices for domain, identifier in device.identifiers)
