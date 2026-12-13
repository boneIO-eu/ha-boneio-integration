"""The light platform."""

from dataclasses import replace

import pytest
from aioboneio import StateChanged
from homeassistant.components.light import ATTR_BRIGHTNESS, ATTR_COLOR_MODE, ATTR_SUPPORTED_COLOR_MODES
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from custom_components.boneio.const import DOMAIN

from .conftest import SetupIntegration

DESK = "boneio_blk_test01_can_outputcan_s1_led1"  # dimmable, on at 128
HALL = "boneio_blk_test01_lightled2"  # plain, off
STAIRS = "boneio_blk_test01_lightled3"  # dimmable, nothing known yet


def light_id(hass: HomeAssistant, unique_id: str) -> str:
    entity_id = er.async_get(hass).async_get_entity_id("light", DOMAIN, unique_id)
    assert entity_id is not None
    return entity_id


def state_of(hass: HomeAssistant, unique_id: str):  # type: ignore[no-untyped-def]
    state = hass.states.get(light_id(hass, unique_id))
    assert state is not None
    return state


async def test_states(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    await setup_integration()
    desk = state_of(hass, DESK)
    assert desk.state == STATE_ON and desk.attributes[ATTR_BRIGHTNESS] == 128
    assert desk.attributes[ATTR_COLOR_MODE] == "brightness"
    assert state_of(hass, HALL).state == STATE_OFF
    stairs = state_of(hass, STAIRS)
    assert stairs.state == STATE_UNKNOWN and stairs.attributes[ATTR_BRIGHTNESS] is None


async def test_color_modes_follow_the_description(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    await setup_integration()
    assert state_of(hass, DESK).attributes[ATTR_SUPPORTED_COLOR_MODES] == ["brightness"]
    assert state_of(hass, HALL).attributes[ATTR_SUPPORTED_COLOR_MODES] == ["onoff"]


async def test_turn_on_with_brightness(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake = await setup_integration()
    await hass.services.async_call(
        "light", "turn_on", {"entity_id": light_id(hass, DESK), "brightness": 200}, blocking=True
    )
    await hass.services.async_call("light", "turn_on", {"entity_id": light_id(hass, DESK)}, blocking=True)
    assert fake.commands == [(DESK, "turn_on", {"brightness": 200}), (DESK, "turn_on", {})]


async def test_brightness_is_not_sent_to_a_plain_light(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    _, fake = await setup_integration()
    await hass.services.async_call(
        "light", "turn_on", {"entity_id": light_id(hass, HALL), "brightness": 200}, blocking=True
    )
    assert fake.commands == [(HALL, "turn_on", {})]


async def test_turn_off(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake = await setup_integration()
    await hass.services.async_call("light", "turn_off", {"entity_id": light_id(hass, DESK)}, blocking=True)
    assert fake.commands == [(DESK, "turn_off", {})]


@pytest.mark.parametrize(
    ("state", "expected"), [({"on": True, "brightness": 10}, STATE_ON), ({"on": None}, STATE_UNKNOWN)]
)
async def test_state_changed(
    hass: HomeAssistant, setup_integration: SetupIntegration, state: dict[str, object], expected: str
) -> None:
    _, fake = await setup_integration()
    fake.push(StateChanged(entity=replace(fake.entities[DESK], state=state)))
    assert state_of(hass, DESK).state == expected
