"""Buttons of a boneIO Black controller."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.components.button.const import ButtonDeviceClass
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import BoneIOEntity, async_setup_platform, enum_or_none
from .hub import BoneIOConfigEntry

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant, entry: BoneIOConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_setup_platform(entry, "button", BoneIOButton, async_add_entities)


class BoneIOButton(BoneIOEntity, ButtonEntity):
    """A button that has no state, only the press."""

    @property
    def device_class(self) -> ButtonDeviceClass | None:
        return enum_or_none(ButtonDeviceClass, self.data.device_class)

    async def async_press(self) -> None:
        await self.async_command("press")
