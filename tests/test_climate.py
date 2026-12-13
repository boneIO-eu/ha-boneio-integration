"""The climate platform."""

from dataclasses import replace
from typing import Any

import pytest
from aioboneio import StateChanged
from homeassistant.components.climate.const import ClimateEntityFeature, HVACAction, HVACMode
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er

from custom_components.boneio.const import DOMAIN

from .conftest import SetupIntegration

HEATING = "boneio_blk_test01_climateheating"  # off, heat and a mode of the future; heat, 19.5 now, 21 wanted
TEMPERATURE = ClimateEntityFeature.TARGET_TEMPERATURE
ON_OFF = ClimateEntityFeature.TURN_ON | ClimateEntityFeature.TURN_OFF


def get(hass: HomeAssistant, unique_id: str = HEATING) -> tuple[str, State]:
    entity_id = er.async_get(hass).async_get_entity_id("climate", DOMAIN, unique_id)
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    return entity_id, state


async def test_description_and_state(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    await setup_integration()
    _, state = get(hass)
    assert state.state == "heat"
    assert state.attributes["hvac_modes"] == [HVACMode.OFF, HVACMode.HEAT]  # the unknown "turbo" is left out
    assert state.attributes["hvac_action"] == HVACAction.HEATING
    assert state.attributes["current_temperature"] == 19.5
    assert state.attributes["temperature"] == 21.0
    assert (state.attributes["min_temp"], state.attributes["max_temp"]) == (10, 30)
    assert state.attributes["target_temp_step"] == 0.5
    assert state.attributes["supported_features"] == TEMPERATURE | ON_OFF


async def test_bounds_the_controller_does_not_give(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake = await setup_integration()
    fake.push(StateChanged(entity=replace(fake.entities[HEATING], min_temp=None, max_temp=None, temp_step=None)))
    _, state = get(hass)
    assert (state.attributes["min_temp"], state.attributes["max_temp"]) == (7, 35)
    assert "target_temp_step" not in state.attributes


@pytest.mark.parametrize("value", [None, "21", float("nan"), float("inf"), True])
async def test_temperature_that_is_no_number_reads_none(
    hass: HomeAssistant, setup_integration: SetupIntegration, value: Any
) -> None:
    _, fake = await setup_integration()
    state_data = {"mode": "heat", "target_temperature": value, "current_temperature": value, "action": "idle"}
    fake.push(StateChanged(entity=replace(fake.entities[HEATING], state=state_data)))
    _, state = get(hass)
    assert state.attributes["temperature"] is None
    assert state.attributes["current_temperature"] is None


@pytest.mark.parametrize("value", [None, "turbo", 3])
async def test_mode_and_action_that_are_unknown_read_none(
    hass: HomeAssistant, setup_integration: SetupIntegration, value: Any
) -> None:
    _, fake = await setup_integration()
    state_data = {"mode": value, "target_temperature": 21, "current_temperature": 20, "action": value}
    fake.push(StateChanged(entity=replace(fake.entities[HEATING], state=state_data)))
    _, state = get(hass)
    assert state.state == "unknown"
    assert "hvac_action" not in state.attributes


async def test_features_follow_commands_and_modes(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake = await setup_integration()
    entity = fake.entities[HEATING]

    def features(**changes: Any) -> int:
        fake.push(StateChanged(entity=replace(entity, **changes)))
        return int(get(hass)[1].attributes["supported_features"])

    assert features(commands=frozenset({"set_mode"})) == ON_OFF
    assert features(modes=("off",)) == TEMPERATURE
    assert features(modes=("heat", "cool")) == TEMPERATURE
    assert features(modes=("off", "turbo")) == TEMPERATURE
    assert features(modes=()) == TEMPERATURE


async def test_set_hvac_mode(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake = await setup_integration()
    entity_id, _ = get(hass)
    await hass.services.async_call(
        "climate", "set_hvac_mode", {"entity_id": entity_id, "hvac_mode": "off"}, blocking=True
    )
    assert fake.commands == [(HEATING, "set_mode", {"mode": "off"})]


async def test_set_temperature(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake = await setup_integration()
    entity_id, _ = get(hass)
    await hass.services.async_call(
        "climate", "set_temperature", {"entity_id": entity_id, "temperature": 21.5}, blocking=True
    )
    assert fake.commands == [(HEATING, "set_temperature", {"temperature": 21.5})]


async def test_turn_off_and_on(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake = await setup_integration()
    entity_id, _ = get(hass)
    await hass.services.async_call("climate", "turn_off", {"entity_id": entity_id}, blocking=True)
    await hass.services.async_call("climate", "turn_on", {"entity_id": entity_id}, blocking=True)
    assert fake.commands == [(HEATING, "set_mode", {"mode": "off"}), (HEATING, "set_mode", {"mode": "heat"})]
