"""The number platform."""

from dataclasses import replace

from aioboneio import StateChanged
from homeassistant.const import ATTR_UNIT_OF_MEASUREMENT, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er

from custom_components.boneio.const import DOMAIN

from .conftest import SetupIntegration

SETPOINT = "boneio_blk_test01_numbersetpoint"  # 5, no bounds
FADE = "boneio_blk_test01_numberfade"  # unknown, 0.5..10 step 0.5 in seconds, a slider
ODD = "boneio_blk_test01_numberodd"  # a mode Home Assistant does not know


def get(hass: HomeAssistant, unique_id: str) -> tuple[str, State]:
    entity_id = er.async_get(hass).async_get_entity_id("number", DOMAIN, unique_id)
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    return entity_id, state


async def test_states(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake = await setup_integration()
    assert get(hass, SETPOINT)[1].state == "5"
    assert get(hass, FADE)[1].state == STATE_UNKNOWN
    assert get(hass, FADE)[1].attributes[ATTR_UNIT_OF_MEASUREMENT] == "s"
    fake.push(StateChanged(entity=replace(fake.entities[FADE], state={"value": 2.5})))
    assert get(hass, FADE)[1].state == "2.5"


async def test_number_defaults(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    """A bound the controller does not give is the one an MQTT number has."""
    await setup_integration()
    attributes = get(hass, SETPOINT)[1].attributes
    assert (attributes["min"], attributes["max"], attributes["step"], attributes["mode"]) == (0, 100, 1, "auto")
    attributes = get(hass, FADE)[1].attributes
    assert (attributes["min"], attributes["max"], attributes["step"], attributes["mode"]) == (0.5, 10, 0.5, "slider")
    assert get(hass, ODD)[1].attributes["mode"] == "auto"


async def test_set_value(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake = await setup_integration()
    entity_id, _ = get(hass, FADE)
    await hass.services.async_call("number", "set_value", {"entity_id": entity_id, "value": 4}, blocking=True)
    assert fake.commands == [(FADE, "set_value", {"value": 4.0})]
