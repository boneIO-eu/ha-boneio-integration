"""Names given in Home Assistant to a controller's child devices go to the controller, which then owns the name."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import TYPE_CHECKING

from aioboneio import BoneIOError, CommandError, NotConnected
from homeassistant.core import CALLBACK_TYPE, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_call_later

from .areas import RATE_LIMIT_WAIT, RATE_LIMITED
from .const import DOMAIN
from .devices import KIND_CHILD

if TYPE_CHECKING:
    from .hub import BoneIOHub

_LOGGER = logging.getLogger(__name__)


class NameSender:
    """Sends the names set in Home Assistant for the child devices of one entry, one request at a time.

    A name is a ``name`` of the main entity of a child device (the entity that goes by the device's name) or a
    ``name_by_user`` of the device; both mean ``rename`` of the device on the controller. Nothing is sent unless the
    controller allows names, and resetting a name to the default sends nothing. When the controller takes a name,
    the override in Home Assistant is cleared, so the controller's name is the only one; clearing is itself a reset
    and so is not sent. A refused or failed name keeps the override, and is logged once per device. A rate-limited
    request is retried after ``RATE_LIMIT_WAIT`` seconds; a lost connection drops it.
    """

    def __init__(self, hub: BoneIOHub) -> None:
        self.hub = hub
        # Controller device id to the name last set for it, not yet sent.
        self._pending: dict[str, str] = {}
        self._logged: set[str] = set()
        self._running = False
        self._wait: CALLBACK_TYPE | None = None

    @callback
    def entity_renamed(self, entity_id: str) -> None:
        """React to a change of the entity registry entry ``entity_id``; only a main entity's name counts."""
        entry = er.async_get(self.hub.hass).async_get(entity_id)
        if entry is None or entry.platform != DOMAIN or entry.config_entry_id != self.hub.entry.entry_id:
            return
        entity = self.hub.handed_object(entry.unique_id)
        if entity is None or entity.name is not None:
            return
        self._queue(entity.data.device, entry.name)

    @callback
    def device_renamed(self, registry_id: str) -> None:
        """React to a change of the device registry entry ``registry_id``."""
        if (device := self.hub.registry_device(registry_id)) is None:
            return
        registered = dr.async_get(self.hub.hass).async_get(registry_id)
        if registered is not None:
            self._queue(device.id, registered.name_by_user)

    def _queue(self, device_id: str, name: str | None) -> None:
        device = self.hub.client.devices.get(device_id)
        if not name or device is None or device.kind != KIND_CHILD or name == device.name:
            return
        self._pending[device_id] = name
        self._kick()

    def _kick(self) -> None:
        if self._running or self._wait is not None:
            return
        self._running = True
        entry = self.hub.entry
        entry.async_create_background_task(self.hub.hass, self._async_run(), f"{DOMAIN} names of {entry.entry_id}")

    async def async_stop(self) -> None:
        self._pending.clear()
        if self._wait is not None:
            self._wait()
            self._wait = None

    @callback
    def _waited(self, _now: datetime) -> None:
        self._wait = None
        self._kick()

    async def _async_run(self) -> None:
        try:
            while self._pending and self._wait is None:
                device_id, name = next(iter(self._pending.items()))
                del self._pending[device_id]
                await self._async_send(device_id, name)
        except Exception:
            _LOGGER.exception("%s: sending a name failed", self.hub.entry.title)
        finally:
            self._running = False

    async def _async_send(self, device_id: str, name: str) -> None:
        client = self.hub.client
        if not client.permissions.get("names"):
            self._log_once(device_id, "%s does not take names from Home Assistant; the name of %s stays set here", None)
            return
        try:
            await client.rename(device_id, name)
        except NotConnected:
            return
        except BoneIOError as err:
            if isinstance(err, CommandError) and err.code == RATE_LIMITED:
                self._pending.setdefault(device_id, name)
                self._wait = async_call_later(self.hub.hass, RATE_LIMIT_WAIT, self._waited)
                return
            self._log_once(
                device_id, "%s did not take the name of %s (%s); Home Assistant keeps the name set here", err
            )
            return
        self._logged.discard(device_id)
        self._clear(device_id, name)

    def _log_once(self, device_id: str, message: str, err: BoneIOError | None) -> None:
        if device_id in self._logged:
            return
        self._logged.add(device_id)
        title = self.hub.entry.title
        if err is None:
            _LOGGER.info(message, title, device_id)
        else:
            _LOGGER.warning(message, title, device_id, err)

    def _clear(self, device_id: str, sent: str) -> None:
        """Drop the overrides in Home Assistant that still hold the name just taken."""
        hub = self.hub
        registry_id = hub.device_ids.get(device_id)
        devices = dr.async_get(hub.hass)
        if registry_id is not None and (device := devices.async_get(registry_id)) is not None:
            if device.name_by_user == sent and isinstance(device, dr.ChildDeviceEntry):
                devices.async_update_child_device(registry_id, name_by_user=None)
            entities = er.async_get(hub.hass)
            for entry in er.async_entries_for_device(entities, registry_id):
                entity = hub.handed_object(entry.unique_id) if entry.platform == DOMAIN else None
                if entity is not None and entity.name is None and entry.name == sent:
                    entities.async_update_entity(entry.entity_id, name=None)
