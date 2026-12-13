"""Numbers of a boneIO Black controller: values that can be set."""

from __future__ import annotations

from homeassistant.components.number import NumberEntity
from homeassistant.components.number.const import (
    DEFAULT_MAX_VALUE,
    DEFAULT_MIN_VALUE,
    DEFAULT_STEP,
    NumberDeviceClass,
    NumberMode,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import BoneIOEntity, async_setup_platform, enum_or_none
from .hub import BoneIOConfigEntry

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant, entry: BoneIOConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_setup_platform(entry, "number", BoneIONumber, async_add_entities)


class BoneIONumber(BoneIOEntity, NumberEntity):
    """A value with bounds; one the controller does not bound has the bounds of an MQTT number."""

    @property
    def device_class(self) -> NumberDeviceClass | None:
        return enum_or_none(NumberDeviceClass, self.data.device_class)

    @property
    def mode(self) -> NumberMode:
        return enum_or_none(NumberMode, self.data.mode) or NumberMode.AUTO

    @property
    def native_min_value(self) -> float:
        minimum = self.data.min
        return DEFAULT_MIN_VALUE if minimum is None else minimum

    @property
    def native_max_value(self) -> float:
        maximum = self.data.max
        return DEFAULT_MAX_VALUE if maximum is None else maximum

    @property
    def native_step(self) -> float:
        step = self.data.step
        return DEFAULT_STEP if step is None else step

    @property
    def native_unit_of_measurement(self) -> str | None:
        return self.data.unit

    @property
    def native_value(self) -> float | None:
        value = (self.data.state or {}).get("value")
        return value if isinstance(value, int | float) and not isinstance(value, bool) else None

    async def async_set_native_value(self, value: float) -> None:
        await self.async_command("set_value", value=value)
