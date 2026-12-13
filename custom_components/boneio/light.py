"""Lights of a boneIO Black controller: dimmable or plain."""

from __future__ import annotations

from typing import Any

from homeassistant.components.light import LightEntity
from homeassistant.components.light.const import ATTR_BRIGHTNESS, ColorMode
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import BoneIOEntity, async_setup_platform
from .hub import BoneIOConfigEntry

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant, entry: BoneIOConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_setup_platform(entry, "light", BoneIOLight, async_add_entities)


class BoneIOLight(BoneIOEntity, LightEntity):
    """A light; dimmable when its description says so."""

    @property
    def supported_color_modes(self) -> set[ColorMode]:
        return {ColorMode.BRIGHTNESS if self.data.brightness else ColorMode.ONOFF}

    @property
    def color_mode(self) -> ColorMode:
        return ColorMode.BRIGHTNESS if self.data.brightness else ColorMode.ONOFF

    @property
    def is_on(self) -> bool | None:
        return (self.data.state or {}).get("on")

    @property
    def brightness(self) -> int | None:
        return (self.data.state or {}).get("brightness") if self.data.brightness else None

    async def async_turn_on(self, **kwargs: Any) -> None:
        if self.data.brightness and ATTR_BRIGHTNESS in kwargs:
            await self.async_command("turn_on", brightness=kwargs[ATTR_BRIGHTNESS])
        else:
            await self.async_command("turn_on")

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.async_command("turn_off")
