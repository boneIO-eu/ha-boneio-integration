"""Switches of a boneIO Black controller: outputs, groups and virtual switches."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.components.switch.const import SwitchDeviceClass
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import BoneIOEntity, async_setup_platform, enum_or_none
from .hub import BoneIOConfigEntry

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant, entry: BoneIOConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_setup_platform(entry, "switch", BoneIOSwitch, async_add_entities)


class BoneIOSwitch(BoneIOEntity, SwitchEntity):
    """A switch; on while its state's ``on`` is true."""

    @property
    def device_class(self) -> SwitchDeviceClass | None:
        return enum_or_none(SwitchDeviceClass, self.data.device_class)

    @property
    def is_on(self) -> bool | None:
        return (self.data.state or {}).get("on")

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.async_command("turn_on")

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.async_command("turn_off")
