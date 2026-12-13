"""The valve platform."""

from dataclasses import replace

import pytest
from aioboneio import StateChanged
from homeassistant.components.valve import ValveEntityFeature
from homeassistant.const import ATTR_DEVICE_CLASS, ATTR_SUPPORTED_FEATURES
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from custom_components.boneio.const import DOMAIN

from .conftest import SetupIntegration

GARDEN = "boneio_blk_test01_valvev1"  # open, water
HEATING = "boneio_blk_test01_valvev2"  # state not known yet


def valve_id(hass: HomeAssistant, unique_id: str) -> str:
    entity_id = er.async_get(hass).async_get_entity_id("valve", DOMAIN, unique_id)
    assert entity_id is not None
    return entity_id


def state_of(hass: HomeAssistant, unique_id: str) -> str:
    state = hass.states.get(valve_id(hass, unique_id))
    assert state is not None
    return state.state


async def test_states(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake = await setup_integration()
    assert state_of(hass, GARDEN) == "open"
    assert state_of(hass, HEATING) == "unknown"
    fake.push(StateChanged(entity=replace(fake.entities[GARDEN], state={"open": False})))
    assert state_of(hass, GARDEN) == "closed"


async def test_features_and_class(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    await setup_integration()
    garden = hass.states.get(valve_id(hass, GARDEN))
    heating = hass.states.get(valve_id(hass, HEATING))
    assert garden is not None and heating is not None
    assert garden.attributes[ATTR_SUPPORTED_FEATURES] == ValveEntityFeature.OPEN | ValveEntityFeature.CLOSE
    assert garden.attributes[ATTR_DEVICE_CLASS] == "water"
    assert ATTR_DEVICE_CLASS not in heating.attributes


@pytest.mark.parametrize(("service", "command"), [("open_valve", "open"), ("close_valve", "close")])
async def test_commands(hass: HomeAssistant, setup_integration: SetupIntegration, service: str, command: str) -> None:
    _, fake = await setup_integration()
    await hass.services.async_call("valve", service, {"entity_id": valve_id(hass, GARDEN)}, blocking=True)
    assert fake.commands == [(GARDEN, command, {})]
