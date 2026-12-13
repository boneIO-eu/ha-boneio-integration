"""The cover platform."""

from dataclasses import replace
from typing import Any

import pytest
from aioboneio import StateChanged
from homeassistant.components.cover import (
    ATTR_CURRENT_POSITION,
    ATTR_CURRENT_TILT_POSITION,
)
from homeassistant.components.cover import CoverEntityFeature as Feature
from homeassistant.const import ATTR_DEVICE_CLASS, ATTR_SUPPORTED_FEATURES
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from custom_components.boneio.const import DOMAIN

from .conftest import SetupIntegration

KITCHEN = "boneio_blk_test01_coverc2"  # open at 40, tilt 70, has tilt_open and tilt_close
AWNING = "boneio_blk_test01_coverc3"  # no position, "stop"
TILT = "boneio_blk_test01_coverc4"  # closing, position 0, tilt without tilt_open
GATE = "boneio_blk_test01_coverc5"  # open, close and stop only, state not known

BASIC = Feature.OPEN | Feature.CLOSE | Feature.STOP
TILTING = Feature.SET_TILT_POSITION | Feature.OPEN_TILT | Feature.CLOSE_TILT | Feature.STOP_TILT


def cover_id(hass: HomeAssistant, unique_id: str) -> str:
    entity_id = er.async_get(hass).async_get_entity_id("cover", DOMAIN, unique_id)
    assert entity_id is not None
    return entity_id


def state_of(hass: HomeAssistant, unique_id: str) -> Any:
    state = hass.states.get(cover_id(hass, unique_id))
    assert state is not None
    return state


async def test_states(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    await setup_integration()
    kitchen = state_of(hass, KITCHEN)
    assert kitchen.state == "open"
    assert kitchen.attributes[ATTR_CURRENT_POSITION] == 40
    assert kitchen.attributes[ATTR_CURRENT_TILT_POSITION] == 70
    assert state_of(hass, TILT).state == "closing"
    assert state_of(hass, GATE).state == "unknown"


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        ({"state": "open", "position": None}, "open"),
        ({"state": "closed", "position": None}, "closed"),
        ({"state": "opening", "position": None}, "opening"),
        ({"state": "closing", "position": None}, "closing"),
        ({"state": "stop", "position": None}, "open"),
        ({"state": None, "position": None}, "unknown"),
        ({"state": "open", "position": 0}, "closed"),
        ({"state": "closed", "position": 30}, "open"),
    ],
)
async def test_state_values(
    hass: HomeAssistant, setup_integration: SetupIntegration, state: dict[str, object], expected: str
) -> None:
    _, fake = await setup_integration()
    fake.push(StateChanged(entity=replace(fake.entities[KITCHEN], state={**state, "tilt": None})))
    assert state_of(hass, KITCHEN).state == expected


async def test_cover_without_position_reads_stop_as_open(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    await setup_integration()
    awning = state_of(hass, AWNING)
    assert awning.state == "open"
    assert ATTR_CURRENT_POSITION not in awning.attributes


async def test_features_follow_the_description(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    await setup_integration()
    assert state_of(hass, KITCHEN).attributes[ATTR_SUPPORTED_FEATURES] == BASIC | Feature.SET_POSITION | TILTING
    assert state_of(hass, AWNING).attributes[ATTR_SUPPORTED_FEATURES] == BASIC
    assert state_of(hass, GATE).attributes[ATTR_SUPPORTED_FEATURES] == BASIC


async def test_device_class(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    await setup_integration()
    assert state_of(hass, KITCHEN).attributes[ATTR_DEVICE_CLASS] == "blind"
    assert state_of(hass, GATE).attributes[ATTR_DEVICE_CLASS] == "gate"
    assert ATTR_DEVICE_CLASS not in state_of(hass, AWNING).attributes


@pytest.mark.parametrize(
    ("unique_id", "service", "data", "command"),
    [
        (KITCHEN, "open_cover", {}, ("open", {})),
        (KITCHEN, "close_cover", {}, ("close", {})),
        (KITCHEN, "stop_cover", {}, ("stop", {})),
        (KITCHEN, "set_cover_position", {"position": 25}, ("set_position", {"position": 25})),
        (KITCHEN, "set_cover_tilt_position", {"tilt_position": 60}, ("set_tilt", {"tilt": 60})),
        (KITCHEN, "open_cover_tilt", {}, ("tilt_open", {})),
        (KITCHEN, "close_cover_tilt", {}, ("tilt_close", {})),
        (KITCHEN, "stop_cover_tilt", {}, ("stop", {})),
        (GATE, "open_cover", {}, ("open", {})),
    ],
)
async def test_commands(
    hass: HomeAssistant,
    setup_integration: SetupIntegration,
    unique_id: str,
    service: str,
    data: dict[str, Any],
    command: tuple[str, dict[str, Any]],
) -> None:
    _, fake = await setup_integration()
    await hass.services.async_call("cover", service, {"entity_id": cover_id(hass, unique_id), **data}, blocking=True)
    assert fake.commands == [(unique_id, *command)]


@pytest.mark.parametrize(("service", "tilt"), [("open_cover_tilt", 100), ("close_cover_tilt", 0)])
async def test_tilt_falls_back_to_set_tilt(
    hass: HomeAssistant, setup_integration: SetupIntegration, service: str, tilt: int
) -> None:
    _, fake = await setup_integration()
    await hass.services.async_call("cover", service, {"entity_id": cover_id(hass, TILT)}, blocking=True)
    assert fake.commands == [(TILT, "set_tilt", {"tilt": tilt})]
