"""Updates of a boneIO Black controller: the software of the controller or of a device on it."""

from __future__ import annotations

from typing import Any

from homeassistant.components.update import UpdateEntity
from homeassistant.components.update.const import UpdateDeviceClass, UpdateEntityFeature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import BoneIOEntity, async_setup_platform, enum_or_none
from .hub import BoneIOConfigEntry

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant, entry: BoneIOConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_setup_platform(entry, "update", BoneIOUpdate, async_add_entities)


class BoneIOUpdate(BoneIOEntity, UpdateEntity):
    """An update that can be installed, reporting progress when its state has the field for it."""

    def _text(self, key: str) -> str | None:
        value = (self.data.state or {}).get(key)
        return None if value is None else str(value)

    @property
    def device_class(self) -> UpdateDeviceClass | None:
        return enum_or_none(UpdateDeviceClass, self.data.device_class)

    @property
    def supported_features(self) -> UpdateEntityFeature:
        features = UpdateEntityFeature.INSTALL
        if "in_progress" in (self.data.state or {}):
            features |= UpdateEntityFeature.PROGRESS
        return features

    @property
    def installed_version(self) -> str | None:
        return self._text("installed_version")

    @property
    def latest_version(self) -> str | None:
        return self._text("latest_version")

    @property
    def in_progress(self) -> bool:
        return bool((self.data.state or {}).get("in_progress"))

    @property
    def update_percentage(self) -> int | float | None:
        value = (self.data.state or {}).get("update_percentage")
        return value if isinstance(value, int | float) and not isinstance(value, bool) else None

    @property
    def title(self) -> str | None:
        return self._text("title")

    @property
    def release_url(self) -> str | None:
        return self._text("release_url")

    @property
    def release_summary(self) -> str | None:
        return self._text("release_summary")

    async def async_install(self, version: str | None, backup: bool, **kwargs: Any) -> None:
        await self.async_command("install")
