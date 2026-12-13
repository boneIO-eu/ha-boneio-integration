"""The update platform."""

from dataclasses import replace

from aioboneio import StateChanged
from homeassistant.components.update import UpdateEntityFeature
from homeassistant.const import ATTR_DEVICE_CLASS, ATTR_SUPPORTED_FEATURES, STATE_OFF, STATE_ON, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er

from custom_components.boneio.const import DOMAIN

from .conftest import SetupIntegration

FIRMWARE = "boneio_blk_test01_updatefirmware"


def get(hass: HomeAssistant, unique_id: str) -> tuple[str, State]:
    entity_id = er.async_get(hass).async_get_entity_id("update", DOMAIN, unique_id)
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    return entity_id, state


async def test_states(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake = await setup_integration()
    state = get(hass, FIRMWARE)[1]
    assert state.state == STATE_ON
    attributes = state.attributes
    assert attributes["installed_version"] == "1.7.0"
    assert attributes["latest_version"] == "1.7.1"
    assert attributes["title"] == "boneIO Black"
    assert attributes["release_url"] == "https://example.com/release"
    assert attributes["release_summary"] == "Fixes"
    assert attributes[ATTR_DEVICE_CLASS] == "firmware"
    fake.push(
        StateChanged(
            entity=replace(fake.entities[FIRMWARE], state={"installed_version": "1.7.1", "latest_version": "1.7.1"})
        )
    )
    assert get(hass, FIRMWARE)[1].state == STATE_OFF
    fake.push(
        StateChanged(entity=replace(fake.entities[FIRMWARE], state={"installed_version": None, "latest_version": None}))
    )
    assert get(hass, FIRMWARE)[1].state == STATE_UNKNOWN


async def test_update_progress(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake = await setup_integration()
    install, progress = UpdateEntityFeature.INSTALL, UpdateEntityFeature.PROGRESS
    state = get(hass, FIRMWARE)[1]
    assert state.attributes[ATTR_SUPPORTED_FEATURES] == install | progress
    assert state.attributes["in_progress"] is False
    running = {"installed_version": "1.7.0", "latest_version": "1.7.1", "in_progress": True, "update_percentage": 40}
    fake.push(StateChanged(entity=replace(fake.entities[FIRMWARE], state=running)))
    attributes = get(hass, FIRMWARE)[1].attributes
    assert attributes["in_progress"] is True
    assert attributes["update_percentage"] == 40
    # A state without the field does not report progress.
    plain = {"installed_version": "1.7.0", "latest_version": "1.7.1"}
    fake.push(StateChanged(entity=replace(fake.entities[FIRMWARE], state=plain)))
    assert get(hass, FIRMWARE)[1].attributes[ATTR_SUPPORTED_FEATURES] == install


async def test_install(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake = await setup_integration()
    entity_id, _ = get(hass, FIRMWARE)
    await hass.services.async_call("update", "install", {"entity_id": entity_id}, blocking=True)
    assert fake.commands == [(FIRMWARE, "install", {})]
