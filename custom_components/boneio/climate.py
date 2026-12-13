"""Climate entities of a boneIO Black controller: a thermostat with modes and a target temperature."""

from __future__ import annotations

from homeassistant.components.climate import ClimateEntity
from homeassistant.components.climate.const import ClimateEntityFeature, HVACAction, HVACMode
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import BoneIOEntity, async_setup_platform, enum_or_none, finite_or_none
from .hub import BoneIOConfigEntry

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant, entry: BoneIOConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_setup_platform(entry, "climate", BoneIOClimate, async_add_entities)


class BoneIOClimate(BoneIOEntity, ClimateEntity):
    """A thermostat; the modes and actions are the controller's own, as Home Assistant names them."""

    @property
    def hvac_modes(self) -> list[HVACMode]:
        modes = (enum_or_none(HVACMode, mode) for mode in self.data.modes)
        return [mode for mode in modes if mode is not None]

    @property
    def hvac_mode(self) -> HVACMode | None:
        mode = (self.data.state or {}).get("mode")
        return enum_or_none(HVACMode, mode) if isinstance(mode, str) else None

    @property
    def hvac_action(self) -> HVACAction | None:
        action = (self.data.state or {}).get("action")
        return enum_or_none(HVACAction, action) if isinstance(action, str) else None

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
    def supported_features(self) -> ClimateEntityFeature:
        features = ClimateEntityFeature(0)
        if "set_temperature" in self.data.commands:
            features |= ClimateEntityFeature.TARGET_TEMPERATURE
        if "set_mode" in self.data.commands and HVACMode.OFF in (modes := self.hvac_modes) and len(modes) > 1:
            features |= ClimateEntityFeature.TURN_ON | ClimateEntityFeature.TURN_OFF
        return features

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        await self.async_command("set_mode", mode=hvac_mode.value)

    async def async_set_temperature(self, **kwargs: float) -> None:
        await self.async_command("set_temperature", temperature=kwargs[ATTR_TEMPERATURE])

    async def async_turn_off(self) -> None:
        await self.async_set_hvac_mode(HVACMode.OFF)

    async def async_turn_on(self) -> None:
        await self.async_set_hvac_mode(next(mode for mode in self.hvac_modes if mode is not HVACMode.OFF))
