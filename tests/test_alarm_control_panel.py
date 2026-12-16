"""The alarm control panel platform."""

import logging
from dataclasses import replace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from aioboneio import CommandError, PermissionsChanged, StateChanged
from homeassistant.components.alarm_control_panel.const import AlarmControlPanelEntityFeature as Feature
from homeassistant.const import STATE_UNKNOWN
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er

from custom_components.boneio.const import DOMAIN

from .conftest import SetupIntegration

HOUSE = "boneio_blk_test01_alarmcontrolpanelhouse"  # disarmed, code for text, arming without a code allowed
ALL = Feature.ARM_HOME | Feature.ARM_AWAY | Feature.ARM_NIGHT | Feature.TRIGGER


def get(hass: HomeAssistant, unique_id: str = HOUSE) -> tuple[str, State]:
    entity_id = er.async_get(hass).async_get_entity_id("alarm_control_panel", DOMAIN, unique_id)
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    return entity_id, state


async def test_description_and_state(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake = await setup_integration()
    _, state = get(hass)
    assert state.state == "disarmed"
    assert state.attributes["code_format"] == "text"
    assert state.attributes["code_arm_required"] is False
    # An unknown feature of a newer controller is left out.
    assert state.attributes["supported_features"] == ALL
    fake.push(StateChanged(entity=replace(fake.entities[HOUSE], state={"state": "armed_away"})))
    assert get(hass)[1].state == "armed_away"


async def test_no_feature_is_offered_without_the_alarm_permission(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    _, fake = await setup_integration()
    fake.permissions = {**fake.permissions, "alarm": False}
    fake.push(PermissionsChanged(permissions=fake.permissions))
    assert get(hass)[1].attributes["supported_features"] == 0
    fake.permissions = {**fake.permissions, "alarm": True}
    fake.push(PermissionsChanged(permissions=fake.permissions))
    assert get(hass)[1].attributes["supported_features"] == ALL


@pytest.mark.parametrize("value", [None, "panic", 3])
async def test_state_that_is_no_alarm_state_reads_unknown(
    hass: HomeAssistant, setup_integration: SetupIntegration, value: Any
) -> None:
    _, fake = await setup_integration()
    fake.push(StateChanged(entity=replace(fake.entities[HOUSE], state={"state": value})))
    assert get(hass)[1].state == STATE_UNKNOWN


async def test_code_format_and_features_follow_the_description(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    _, fake = await setup_integration()
    description = replace(
        fake.entities[HOUSE], code_required=False, code_arm_required=True, supported_features=("arm_night", "x")
    )
    fake.push(StateChanged(entity=description))
    attributes = get(hass)[1].attributes
    assert attributes["code_format"] is None
    assert attributes["code_arm_required"] is True
    assert attributes["supported_features"] == Feature.ARM_NIGHT


@pytest.mark.parametrize(
    ("service", "command"),
    [
        ("alarm_arm_home", "arm_home"),
        ("alarm_arm_away", "arm_away"),
        ("alarm_arm_night", "arm_night"),
        ("alarm_trigger", "trigger"),
        ("alarm_disarm", "disarm"),
    ],
)
async def test_commands_carry_the_code_only_when_given(
    hass: HomeAssistant,
    setup_integration: SetupIntegration,
    caplog: pytest.LogCaptureFixture,
    service: str,
    command: str,
) -> None:
    _, fake = await setup_integration()
    caplog.set_level(logging.DEBUG)
    entity_id, _ = get(hass)
    await hass.services.async_call("alarm_control_panel", service, {"entity_id": entity_id}, blocking=True)
    await hass.services.async_call(
        "alarm_control_panel", service, {"entity_id": entity_id, "code": "1234"}, blocking=True
    )
    assert fake.commands == [(HOUSE, command, {}), (HOUSE, command, {"code": "1234"})]
    assert "1234" not in caplog.text
    assert "1234" not in str(get(hass)[1].attributes)


async def test_refused_command_does_not_leak_the_code(
    hass: HomeAssistant, setup_integration: SetupIntegration, caplog: pytest.LogCaptureFixture
) -> None:
    _, fake = await setup_integration()
    fake.command = AsyncMock(side_effect=CommandError("invalid_args"))  # type: ignore[method-assign]
    caplog.set_level(logging.DEBUG)
    entity_id, _ = get(hass)
    with pytest.raises(HomeAssistantError) as raised:
        await hass.services.async_call(
            "alarm_control_panel", "alarm_disarm", {"entity_id": entity_id, "code": "1234"}, blocking=True
        )
    assert raised.value.translation_key == "command_refused"
    assert "1234" not in caplog.text
    assert "1234" not in str(raised.value.translation_placeholders)


async def test_arming_without_a_code_is_refused_when_the_description_requires_one(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    _, fake = await setup_integration()
    fake.push(StateChanged(entity=replace(fake.entities[HOUSE], code_arm_required=True)))
    entity_id, _ = get(hass)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call("alarm_control_panel", "alarm_arm_home", {"entity_id": entity_id}, blocking=True)
    assert fake.commands == []
