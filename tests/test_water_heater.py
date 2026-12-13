"""The water heater platform."""

from dataclasses import replace
from typing import Any

import pytest
from aioboneio import StateChanged
from homeassistant.components.water_heater.const import WaterHeaterEntityFeature
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er

from custom_components.boneio.const import DOMAIN

from .conftest import SetupIntegration

BOILER = "boneio_blk_test01_waterheaterboiler"  # off, heat_pump or eco; heat_pump, 40.5 now, 45 wanted
TEMPERATURE = WaterHeaterEntityFeature.TARGET_TEMPERATURE
OPERATION = WaterHeaterEntityFeature.OPERATION_MODE


def get(hass: HomeAssistant, unique_id: str = BOILER) -> tuple[str, State]:
    entity_id = er.async_get(hass).async_get_entity_id("water_heater", DOMAIN, unique_id)
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    return entity_id, state


async def test_description_and_state(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    await setup_integration()
    _, state = get(hass)
    assert state.state == "heat_pump"
    assert state.attributes["operation_list"] == ["off", "heat_pump", "eco"]
    assert state.attributes["current_temperature"] == 40.5
    assert state.attributes["temperature"] == 45
    assert state.attributes["supported_features"] == TEMPERATURE | OPERATION


async def test_bounds_the_controller_gives(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake = await setup_integration()
    default = get(hass)[1].attributes
    fake.push(StateChanged(entity=replace(fake.entities[BOILER], min_temp=30, max_temp=60, temp_step=1)))
    attributes = get(hass)[1].attributes
    assert (attributes["min_temp"], attributes["max_temp"]) == (30, 60)
    assert attributes["target_temp_step"] == 1
    assert default["min_temp"] != 30


@pytest.mark.parametrize("value", [None, "45", float("nan"), float("-inf"), False])
async def test_temperature_that_is_no_number_reads_none(
    hass: HomeAssistant, setup_integration: SetupIntegration, value: Any
) -> None:
    _, fake = await setup_integration()
    state_data = {"mode": "eco", "target_temperature": value, "current_temperature": value}
    fake.push(StateChanged(entity=replace(fake.entities[BOILER], state=state_data)))
    _, state = get(hass)
    assert state.attributes["temperature"] is None
    assert state.attributes["current_temperature"] is None


@pytest.mark.parametrize("value", [None, "turbo", 3])
async def test_mode_that_is_not_listed_reads_none(
    hass: HomeAssistant, setup_integration: SetupIntegration, value: Any
) -> None:
    _, fake = await setup_integration()
    state_data = {"mode": value, "target_temperature": 45, "current_temperature": 40}
    fake.push(StateChanged(entity=replace(fake.entities[BOILER], state=state_data)))
    assert get(hass)[1].state == "unknown"


async def test_features_follow_commands_and_modes(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake = await setup_integration()
    entity = fake.entities[BOILER]

    def features(**changes: Any) -> int:
        fake.push(StateChanged(entity=replace(entity, **changes)))
        return int(get(hass)[1].attributes["supported_features"])

    assert features(commands=frozenset({"set_mode"})) == OPERATION
    assert features(modes=()) == TEMPERATURE


async def test_set_operation_mode(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake = await setup_integration()
    entity_id, _ = get(hass)
    await hass.services.async_call(
        "water_heater", "set_operation_mode", {"entity_id": entity_id, "operation_mode": "eco"}, blocking=True
    )
    assert fake.commands == [(BOILER, "set_mode", {"mode": "eco"})]


async def test_set_temperature(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake = await setup_integration()
    entity_id, _ = get(hass)
    await hass.services.async_call(
        "water_heater", "set_temperature", {"entity_id": entity_id, "temperature": 50}, blocking=True
    )
    assert fake.commands == [(BOILER, "set_temperature", {"temperature": 50})]
