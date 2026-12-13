"""The button platform."""

from homeassistant.const import ATTR_DEVICE_CLASS, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er

from custom_components.boneio.const import DOMAIN

from .conftest import SetupIntegration

RESTART = "boneio_blk_test01_buttonrestart"


def get(hass: HomeAssistant, unique_id: str) -> tuple[str, State]:
    entity_id = er.async_get(hass).async_get_entity_id("button", DOMAIN, unique_id)
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    return entity_id, state


async def test_state_and_press(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake = await setup_integration()
    entity_id, state = get(hass, RESTART)
    assert state.state == STATE_UNKNOWN
    assert state.attributes[ATTR_DEVICE_CLASS] == "restart"
    await hass.services.async_call("button", "press", {"entity_id": entity_id}, blocking=True)
    assert fake.commands == [(RESTART, "press", {})]
