"""The event platform."""

import json
import logging
from pathlib import Path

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


#: Every event type a controller announces: input presses and their sequences,
#: irrigation and security events.
CONTROLLER_EVENT_TYPES = (
    "single",
    "double",
    "triple",
    "long",
    "double_then_long",
    "single_then_long",
    "double_then_single",
    "interlock_fault",
    "cycle_complete",
    "standby_blocked",
    "password_guessing",
    "session_signed_out",
    "api_key_created",
    "config_saved_by_key",
    "proposal_filed",
    "api_key_new_source",
    "api_key_permissions_changed",
)


def test_every_event_type_has_a_name() -> None:
    translations = Path(__file__).parent.parent / "custom_components" / "boneio" / "translations"
    for language in ("en", "pl"):
        strings = json.loads((translations / f"{language}.json").read_text(encoding="utf-8"))
        states = strings["entity"]["event"]["boneio_event"]["state_attributes"]["event_type"]["state"]
        assert sorted(states) == sorted(CONTROLLER_EVENT_TYPES), language


async def test_event_keeps_its_name_and_takes_the_translation_key(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    await setup_integration()
    entry = er.async_get(hass).async_get(er.async_get(hass).async_get_entity_id("event", DOMAIN, INPUT))
    assert entry is not None and entry.translation_key == "boneio_event"
    # Device name + the name the controller gave, as before the key.
    assert get(hass, INPUT).name == "black Input 1"
