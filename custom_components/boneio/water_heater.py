"""Water heaters of a boneIO Black controller: a target temperature and operation modes."""

from __future__ import annotations

from homeassistant.components.water_heater import WaterHeaterEntity
from homeassistant.components.water_heater.const import WaterHeaterEntityFeature
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import BoneIOEntity, async_setup_platform, finite_or_none
from .hub import BoneIOConfigEntry

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant, entry: BoneIOConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_setup_platform(entry, "water_heater", BoneIOWaterHeater, async_add_entities)


class BoneIOWaterHeater(BoneIOEntity, WaterHeaterEntity):
    """A water heater; its operation modes are free strings of the controller's."""

    @property
    def operation_list(self) -> list[str]:
        return list(self.data.modes)

    @property
    def current_operation(self) -> str | None:
        mode = (self.data.state or {}).get("mode")
        return mode if isinstance(mode, str) and mode in self.data.modes else None

    # The unit and the temperatures go by their native names on the newest Home Assistant and by
    # the plain ones on older versions, which read only those.
    @property
    def native_temperature_unit(self) -> str:
        return UnitOfTemperature.CELSIUS

    temperature_unit = native_temperature_unit

    @property
    def native_current_temperature(self) -> float | None:
        return finite_or_none((self.data.state or {}).get("current_temperature"))

    current_temperature = native_current_temperature

    @property
    def native_target_temperature(self) -> float | None:
        return finite_or_none((self.data.state or {}).get("target_temperature"))

    target_temperature = native_target_temperature

    @property
    def min_temp(self) -> float:
        minimum = self.data.min_temp
        return super().min_temp if minimum is None else minimum

    @property
    def max_temp(self) -> float:
        maximum = self.data.max_temp
        return super().max_temp if maximum is None else maximum

    @property
    def target_temperature_step(self) -> float | None:
        return self.data.temp_step

    @property
    def supported_features(self) -> WaterHeaterEntityFeature:
        features = WaterHeaterEntityFeature(0)
        if "set_temperature" in self.data.commands:
            features |= WaterHeaterEntityFeature.TARGET_TEMPERATURE
        if self.data.modes:
            features |= WaterHeaterEntityFeature.OPERATION_MODE
        return features

    async def async_set_operation_mode(self, operation_mode: str) -> None:
        await self.async_command("set_mode", mode=operation_mode)

    async def async_set_temperature(self, **kwargs: float) -> None:
        await self.async_command("set_temperature", temperature=kwargs[ATTR_TEMPERATURE])
