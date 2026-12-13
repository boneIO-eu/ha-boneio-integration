"""Valves of a boneIO Black controller: open or closed, with no position."""

from __future__ import annotations

from homeassistant.components.valve.const import ValveDeviceClass, ValveEntityFeature
from homeassistant.components.valve.entity import ValveEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import BoneIOEntity, async_setup_platform, enum_or_none
from .hub import BoneIOConfigEntry

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant, entry: BoneIOConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_setup_platform(entry, "valve", BoneIOValve, async_add_entities)


class BoneIOValve(BoneIOEntity, ValveEntity):
    """A valve that is open or closed."""

    _attr_reports_position = False
    _attr_supported_features = ValveEntityFeature.OPEN | ValveEntityFeature.CLOSE

    @property
    def device_class(self) -> ValveDeviceClass | None:
        return enum_or_none(ValveDeviceClass, self.data.device_class)

    @property
    def is_closed(self) -> bool | None:
        is_open = (self.data.state or {}).get("open")
        return None if is_open is None else not is_open

    async def async_open_valve(self) -> None:
        await self.async_command("open")

    async def async_close_valve(self) -> None:
        await self.async_command("close")
