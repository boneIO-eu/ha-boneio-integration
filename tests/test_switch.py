"""The switch platform."""

from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from aioboneio import BoneIOError, CannotConnect, CommandError, Disconnected, NotConnected, SnapshotLoaded, StateChanged
from homeassistant.const import ATTR_DEVICE_CLASS, STATE_OFF, STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from custom_components.boneio.const import DOMAIN

from .conftest import SetupIntegration

KITCHEN = "boneio_blk_test01_outputout1"  # on, on a child device of its own name, an outlet
PUMP = "boneio_blk_test01_outputout2"  # off, with a device class Home Assistant does not know
FAN = "boneio_blk_test01_outputout3"  # state not known yet


def switch_id(hass: HomeAssistant, unique_id: str) -> str:
    entity_id = er.async_get(hass).async_get_entity_id("switch", DOMAIN, unique_id)
    assert entity_id is not None
    return entity_id


def state_of(hass: HomeAssistant, unique_id: str) -> str:
    state = hass.states.get(switch_id(hass, unique_id))
    assert state is not None
    return state.state


async def test_states(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    await setup_integration()
    assert state_of(hass, KITCHEN) == STATE_ON
    assert state_of(hass, PUMP) == STATE_OFF
    assert state_of(hass, FAN) == STATE_UNKNOWN


async def test_names(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    await setup_integration()
    registry = er.async_get(hass)
    kitchen = registry.async_get(switch_id(hass, KITCHEN))
    pump = registry.async_get(switch_id(hass, PUMP))
    assert kitchen is not None and kitchen.original_name is None
    assert pump is not None and pump.original_name == "Pump"


async def test_device_class(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    await setup_integration()
    kitchen = hass.states.get(switch_id(hass, KITCHEN))
    pump = hass.states.get(switch_id(hass, PUMP))
    assert kitchen is not None and kitchen.attributes[ATTR_DEVICE_CLASS] == "outlet"
    assert pump is not None and ATTR_DEVICE_CLASS not in pump.attributes


@pytest.mark.parametrize(("service", "command"), [("turn_on", "turn_on"), ("turn_off", "turn_off")])
async def test_commands(hass: HomeAssistant, setup_integration: SetupIntegration, service: str, command: str) -> None:
    _, fake = await setup_integration()
    await hass.services.async_call("switch", service, {"entity_id": switch_id(hass, PUMP)}, blocking=True)
    assert fake.commands == [(PUMP, command, {})]


async def test_state_changed(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake = await setup_integration()
    fake.push(StateChanged(entity=replace(fake.entities[PUMP], state={"on": True})))
    assert state_of(hass, PUMP) == STATE_ON
    fake.push(StateChanged(entity=replace(fake.entities[PUMP], state={"on": None})))
    assert state_of(hass, PUMP) == STATE_UNKNOWN


async def test_unavailable_while_reconnecting(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake = await setup_integration()
    fake.push(Disconnected(error=CannotConnect("x"), retrying=True))
    assert state_of(hass, KITCHEN) == STATE_UNAVAILABLE
    fake.push(SnapshotLoaded())
    assert state_of(hass, KITCHEN) == STATE_ON


async def test_unavailable_in_description(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake = await setup_integration()
    fake.push(StateChanged(entity=replace(fake.entities[KITCHEN], available=False)))
    assert state_of(hass, KITCHEN) == STATE_UNAVAILABLE


@pytest.mark.parametrize(
    ("error", "translation_key"),
    [(CommandError("unknown_entity"), "command_refused"), (NotConnected(), "not_connected")],
)
async def test_command_failure(
    hass: HomeAssistant, setup_integration: SetupIntegration, error: BoneIOError, translation_key: str
) -> None:
    _, fake = await setup_integration()
    fake.command = AsyncMock(side_effect=error)  # type: ignore[method-assign]
    with pytest.raises(HomeAssistantError) as raised:
        await hass.services.async_call("switch", "turn_on", {"entity_id": switch_id(hass, PUMP)}, blocking=True)
    assert raised.value.translation_key == translation_key
