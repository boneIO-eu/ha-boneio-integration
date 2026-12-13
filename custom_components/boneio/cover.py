"""Covers of a boneIO Black controller: blinds, shutters and gates."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from homeassistant.components.cover import ATTR_POSITION, ATTR_TILT_POSITION, CoverDeviceClass, CoverEntity
from homeassistant.components.cover import CoverEntityFeature as Feature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import BoneIOEntity, async_setup_platform, enum_or_none
from .hub import BoneIOConfigEntry

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant, entry: BoneIOConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_setup_platform(entry, "cover", BoneIOCover, async_add_entities)


class BoneIOCover(BoneIOEntity, CoverEntity):
    """A cover; position and tilt only when its description says so."""

    @property
    def device_class(self) -> CoverDeviceClass | None:
        return enum_or_none(CoverDeviceClass, self.data.device_class)

    @property
    def supported_features(self) -> Feature:
        features = Feature.OPEN | Feature.CLOSE | Feature.STOP
        if self.data.position:
            features |= Feature.SET_POSITION
        if self.data.tilt:
            features |= Feature.SET_TILT_POSITION | Feature.OPEN_TILT | Feature.CLOSE_TILT | Feature.STOP_TILT
        return features

    @property
    def _state(self) -> Mapping[str, Any]:
        return self.data.state or {}

    @property
    def current_cover_position(self) -> int | None:
        return self._state.get("position")

    @property
    def current_cover_tilt_position(self) -> int | None:
        return self._state.get("tilt")

    @property
    def is_closed(self) -> bool | None:
        if (position := self.current_cover_position) is not None:
            return position == 0
        state = self._state.get("state")
        return None if state is None else state == "closed"

    @property
    def is_opening(self) -> bool | None:
        state = self._state.get("state")
        return None if state is None else state == "opening"

    @property
    def is_closing(self) -> bool | None:
        state = self._state.get("state")
        return None if state is None else state == "closing"

    async def async_open_cover(self, **kwargs: Any) -> None:
        await self.async_command("open")

    async def async_close_cover(self, **kwargs: Any) -> None:
        await self.async_command("close")

    async def async_stop_cover(self, **kwargs: Any) -> None:
        await self.async_command("stop")

    async def async_set_cover_position(self, **kwargs: Any) -> None:
        await self.async_command("set_position", position=kwargs[ATTR_POSITION])

    async def async_set_cover_tilt_position(self, **kwargs: Any) -> None:
        await self.async_command("set_tilt", tilt=kwargs[ATTR_TILT_POSITION])

    async def async_open_cover_tilt(self, **kwargs: Any) -> None:
        if "tilt_open" in self.data.commands:
            await self.async_command("tilt_open")
        else:
            await self.async_command("set_tilt", tilt=100)

    async def async_close_cover_tilt(self, **kwargs: Any) -> None:
        if "tilt_close" in self.data.commands:
            await self.async_command("tilt_close")
        else:
            await self.async_command("set_tilt", tilt=0)

    async def async_stop_cover_tilt(self, **kwargs: Any) -> None:
        await self.async_command("stop")
