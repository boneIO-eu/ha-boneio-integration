"""The binary_sensor platform."""

from dataclasses import replace

from aioboneio import StateChanged
from homeassistant.const import ATTR_DEVICE_CLASS, STATE_OFF, STATE_ON, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er

from custom_components.boneio.const import DOMAIN

from .conftest import SetupIntegration, snapshot_for

DOOR = "boneio_blk_test01_binary_sensordoor"  # on, a door
MOTION = "boneio_blk_test01_binary_sensormotion"  # state not known yet


def get(hass: HomeAssistant, unique_id: str) -> State:
    entity_id = er.async_get(hass).async_get_entity_id("binary_sensor", DOMAIN, unique_id)
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    return state


async def test_states(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake = await setup_integration()
    assert get(hass, DOOR).state == STATE_ON
    assert get(hass, DOOR).attributes[ATTR_DEVICE_CLASS] == "door"
    assert get(hass, MOTION).state == STATE_UNKNOWN
    fake.push(StateChanged(entity=replace(fake.entities[DOOR], state={"on": False})))
    assert get(hass, DOOR).state == STATE_OFF


async def test_non_boolean_reads_unknown(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake = await setup_integration()
    fake.push(StateChanged(entity=replace(fake.entities[DOOR], state={"on": "yes"})))
    assert get(hass, DOOR).state == STATE_UNKNOWN


async def test_config_category_is_dropped(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    snapshot = snapshot_for("blk_test01")
    for item in snapshot["entities"]:
        if item["id"] == DOOR:
            item["entity_category"] = "config"
    await setup_integration(snapshot)
    entity = er.async_get(hass).async_get(er.async_get(hass).async_get_entity_id("binary_sensor", DOMAIN, DOOR) or "")
    assert entity is not None and entity.entity_category is None
    assert hass.states.get(entity.entity_id) is not None
