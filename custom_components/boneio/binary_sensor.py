"""Binary sensors of a boneIO Black controller: inputs and other on/off readings."""

from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.components.binary_sensor.const import BinarySensorDeviceClass
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import BoneIOEntity, async_setup_platform, enum_or_none
from .hub import BoneIOConfigEntry

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant, entry: BoneIOConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_setup_platform(entry, "binary_sensor", BoneIOBinarySensor, async_add_entities)


class BoneIOBinarySensor(BoneIOEntity, BinarySensorEntity):
    """A reading that is on or off."""

    @property
    def entity_category(self) -> EntityCategory | None:
        """Home Assistant refuses a config entity here, so it shows without a category."""
        category = super().entity_category
        return None if category is EntityCategory.CONFIG else category

    @property
    def device_class(self) -> BinarySensorDeviceClass | None:
        return enum_or_none(BinarySensorDeviceClass, self.data.device_class)

    @property
    def is_on(self) -> bool | None:
        value = (self.data.state or {}).get("on")
        return value if isinstance(value, bool) else None
