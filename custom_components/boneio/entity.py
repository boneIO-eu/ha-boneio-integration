"""The base of every boneIO Black entity: its description read live from the controller's picture."""

from __future__ import annotations

from collections.abc import Callable
from enum import Enum
from math import isfinite
from typing import TYPE_CHECKING, Any

import aioboneio
from aioboneio import BoneIOError, CommandError
from homeassistant.const import EntityCategory
from homeassistant.core import Context, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import ChildDeviceInfo, DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .devices import device_info

if TYPE_CHECKING:
    from .hub import BoneIOConfigEntry, BoneIOHub


def enum_or_none[E: Enum](enum: type[E], value: str | None) -> E | None:
    """The member of ``enum`` whose value is ``value``; None for a value this version does not know."""
    try:
        return enum(value)
    except ValueError:
        return None


def finite_or_none(value: Any) -> float | None:
    """``value`` when it is a finite number; None for a bool, a string, NaN, an infinity and anything else."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        return value if isfinite(value) else None
    except OverflowError:  # an int too big for a float
        return None


def async_setup_platform(
    entry: BoneIOConfigEntry,
    platform: str,
    factory: Callable[[BoneIOHub, aioboneio.Entity], BoneIOEntity],
    add: AddConfigEntryEntitiesCallback,
) -> None:
    """Have the entry's hub make ``platform``'s entities with ``factory`` and hand them to ``add``."""
    entry.runtime_data.add_platform(platform, factory, add)


class BoneIOEntity(Entity):
    """One entity of the controller; every property reads the description as it is now."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, hub: BoneIOHub, description: aioboneio.Entity) -> None:
        self.hub = hub
        self._description = description
        self._attr_unique_id = description.id

    @property
    def data(self) -> aioboneio.Entity:
        """The entity's description in the client's picture, or the last one seen while it is not there."""
        if (current := self.hub.client.entities.get(self._description.id)) is not None:
            self._description = current
        return self._description

    @property
    def available(self) -> bool:
        client = self.hub.client
        return client.connected and self._description.id in client.entities and self.data.available

    @property
    def name(self) -> str | None:
        """None for the main entity of a child device, which then goes by the device's name."""
        data = self.data
        device = self.hub.client.devices.get(data.device)
        if device is not None and device.kind == "child" and data.name in (None, "", device.name):
            return None
        return data.name

    @property
    def entity_category(self) -> EntityCategory | None:
        return enum_or_none(EntityCategory, self.data.entity_category)

    @property
    def icon(self) -> str | None:
        return self.data.icon

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        attributes = (self.data.state or {}).get("attributes")
        return dict(attributes) if isinstance(attributes, dict) else None

    @property
    def device_info(self) -> DeviceInfo | ChildDeviceInfo:
        devices = self.hub.client.devices
        # An entity whose device is not in the picture goes on the controller.
        device = devices.get(self.data.device) or devices.get(self.hub.serial)
        if device is None:
            return DeviceInfo(identifiers={(DOMAIN, self.hub.serial)})
        return device_info(self.hub, device)

    @callback
    def async_write_ha_state_with(self, context: Context | None) -> None:
        """Write the state under ``context``, if given, for this write only: later writes keep the context before."""
        if context is None:
            self.async_write_ha_state()
            return
        # A cause's context belongs to one write; Home Assistant has no public way to set one for a single write.
        kept = self._context, self._context_set
        self.async_set_context(context)
        try:
            self.async_write_ha_state()
        finally:
            self._context, self._context_set = kept

    async def async_added_to_hass(self) -> None:
        entity_id = self._description.id
        if self.hub.handed_object(entity_id) is not self:
            # The entity went away on the controller while Home Assistant was adding this object.
            # Not eager: the removal must run after Home Assistant has finished adding.
            self.hass.async_create_task(self.async_remove(), eager_start=False)
            return
        self.hub.objects[entity_id] = self

    async def async_removed_from_registry(self) -> None:
        # The user deleted the entity: announced again, it gets a new object.
        if self.hub.handed_object(self._description.id) is self:
            del self.hub.handed[self._description.id]

    async def async_will_remove_from_hass(self) -> None:
        if self.hub.objects.get(self._description.id) is self:
            del self.hub.objects[self._description.id]

    async def async_command(self, command: str, **args: Any) -> None:
        """Send ``command`` with ``args`` to the entity on the controller."""
        try:
            await self.hub.client.command(self._description.id, command, args)
        except CommandError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_refused",
                translation_placeholders={"code": err.code},
            ) from err
        except BoneIOError as err:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="not_connected") from err
