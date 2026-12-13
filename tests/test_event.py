"""The event platform."""

import logging

import pytest
from aioboneio import EventFired
from homeassistant.const import ATTR_DEVICE_CLASS, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er

from custom_components.boneio.const import DOMAIN

from .conftest import SetupIntegration

INPUT = "boneio_blk_test01_eventin1"


def get(hass: HomeAssistant, unique_id: str) -> State:
    entity_id = er.async_get(hass).async_get_entity_id("event", DOMAIN, unique_id)
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    return state


async def test_event_fires(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake = await setup_integration()
    state = get(hass, INPUT)
    assert state.state == STATE_UNKNOWN
    assert state.attributes["event_types"] == ["single", "double", "long"]
    assert state.attributes[ATTR_DEVICE_CLASS] == "button"
    fake.push(EventFired(entity_id=INPUT, event_type="long", attributes={"duration": 1.2}))
    await hass.async_block_till_done()
    state = get(hass, INPUT)
    assert state.state != STATE_UNKNOWN
    assert state.attributes["event_type"] == "long"
    assert state.attributes["duration"] == 1.2


async def test_event_of_unknown_type_is_ignored(
    hass: HomeAssistant, setup_integration: SetupIntegration, caplog: pytest.LogCaptureFixture
) -> None:
    _, fake = await setup_integration()
    with caplog.at_level(logging.DEBUG):
        fake.push(EventFired(entity_id=INPUT, event_type="triple", attributes={}))
        await hass.async_block_till_done()
    assert get(hass, INPUT).state == STATE_UNKNOWN
    assert "triple" in caplog.text


async def test_event_of_unknown_entity_is_ignored(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake = await setup_integration()
    fake.push(EventFired(entity_id="boneio_blk_test01_nothing", event_type="single", attributes={}))
    await hass.async_block_till_done()
    assert get(hass, INPUT).state == STATE_UNKNOWN
