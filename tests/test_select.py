"""The select platform."""

from dataclasses import replace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from aioboneio import CommandError, StateChanged
from homeassistant.const import STATE_UNKNOWN
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from custom_components.boneio.const import DOMAIN

from .conftest import SetupIntegration

MODE = "boneio_blk_test01_selectmode"  # eco or comfort, now eco


def get(hass: HomeAssistant, unique_id: str) -> tuple[str, State]:
    entity_id = er.async_get(hass).async_get_entity_id("select", DOMAIN, unique_id)
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    return entity_id, state


async def test_options_and_state(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake = await setup_integration()
    _, state = get(hass, MODE)
    assert state.attributes["options"] == ["eco", "comfort"]
    assert state.state == "eco"
    fake.push(StateChanged(entity=replace(fake.entities[MODE], state={"value": "comfort"})))
    assert get(hass, MODE)[1].state == "comfort"


@pytest.mark.parametrize("value", [None, "turbo", 3])
async def test_state_that_is_no_option_reads_unknown(
    hass: HomeAssistant, setup_integration: SetupIntegration, value: Any
) -> None:
    _, fake = await setup_integration()
    fake.push(StateChanged(entity=replace(fake.entities[MODE], state={"value": value})))
    assert get(hass, MODE)[1].state == STATE_UNKNOWN


async def test_select_option(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake = await setup_integration()
    entity_id, _ = get(hass, MODE)
    await hass.services.async_call(
        "select", "select_option", {"entity_id": entity_id, "option": "comfort"}, blocking=True
    )
    assert fake.commands == [(MODE, "select_option", {"option": "comfort"})]


async def test_refused_option(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake = await setup_integration()
    fake.command = AsyncMock(side_effect=CommandError("invalid_args"))  # type: ignore[method-assign]
    entity_id, _ = get(hass, MODE)
    with pytest.raises(HomeAssistantError) as raised:
        await hass.services.async_call(
            "select", "select_option", {"entity_id": entity_id, "option": "comfort"}, blocking=True
        )
    assert raised.value.translation_key == "command_refused"
