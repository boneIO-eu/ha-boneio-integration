"""Selects of a boneIO Black controller: one option out of a list."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import BoneIOEntity, async_setup_platform
from .hub import BoneIOConfigEntry

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant, entry: BoneIOConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_setup_platform(entry, "select", BoneIOSelect, async_add_entities)


class BoneIOSelect(BoneIOEntity, SelectEntity):
    """A choice among the options the controller lists."""

    @property
    def options(self) -> list[str]:
        return list(self.data.options or ())

    @property
    def current_option(self) -> str | None:
        value = (self.data.state or {}).get("value")
        return value if isinstance(value, str) and value in self.options else None

    async def async_select_option(self, option: str) -> None:
        await self.async_command("select_option", option=option)
