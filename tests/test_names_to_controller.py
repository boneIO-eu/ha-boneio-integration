"""Names set in Home Assistant go to the controller; once it takes one, Home Assistant's override is cleared."""

from datetime import timedelta

from aioboneio import BoneIOError, CommandError, NotPermitted
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util.dt import utcnow
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.boneio.areas import RATE_LIMIT_WAIT

from .conftest import FakeClient, SetupIntegration
from .test_devices import registered

LIGHT = "blk_test01_output_out1"
MAIN = "boneio_blk_test01_outputout1"  # the main entity of LIGHT's device
BACKLIGHT = "boneio_blk_test01_outputout1_backlight"


def allow_names(fake: FakeClient) -> None:
    fake.permissions = {**fake.permissions, "names": True}


def entity_id(hass: HomeAssistant, unique_id: str) -> str:
    found = er.async_get(hass).async_get_entity_id("switch", "boneio", unique_id)
    assert found is not None
    return found


def rename_entity(hass: HomeAssistant, unique_id: str, name: str | None) -> None:
    er.async_get(hass).async_update_entity(entity_id(hass, unique_id), name=name)


def entity_name(hass: HomeAssistant, unique_id: str) -> str | None:
    entry = er.async_get(hass).async_get(entity_id(hass, unique_id))
    assert entry is not None
    return entry.name


def device_name(hass: HomeAssistant, entry, device_id: str) -> str | None:
    return registered(hass, entry, device_id).name_by_user


async def test_main_entity_rename_is_sent_and_cleared(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake = await setup_integration()
    allow_names(fake)
    rename_entity(hass, MAIN, "Reading lamp")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake.calls == [("rename", LIGHT, "Reading lamp")]
    assert entity_name(hass, MAIN) is None


async def test_device_rename_is_sent_and_cleared(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    entry, fake = await setup_integration()
    allow_names(fake)
    dr.async_get(hass).async_update_child_device(registered(hass, entry, LIGHT).id, name_by_user="Reading lamp")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake.calls == [("rename", LIGHT, "Reading lamp")]
    assert device_name(hass, entry, LIGHT) is None


async def test_names_off_sends_nothing_and_keeps_the_override(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    entry, fake = await setup_integration()
    rename_entity(hass, MAIN, "Reading lamp")
    dr.async_get(hass).async_update_child_device(registered(hass, entry, LIGHT).id, name_by_user="Lamp")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake.calls == []
    assert entity_name(hass, MAIN) == "Reading lamp"
    assert device_name(hass, entry, LIGHT) == "Lamp"


async def test_refusals_keep_the_override_and_are_logged_once(
    hass: HomeAssistant, setup_integration: SetupIntegration, caplog
) -> None:
    _, fake = await setup_integration()
    allow_names(fake)
    for error in (NotPermitted(), CommandError("name_not_supported"), BoneIOError("x")):
        fake.name_error = error
        rename_entity(hass, MAIN, "Reading lamp")
        await hass.async_block_till_done(wait_background_tasks=True)
        assert entity_name(hass, MAIN) == "Reading lamp"
        rename_entity(hass, MAIN, None)
    assert [call[0] for call in fake.calls] == ["rename"] * 3
    assert caplog.text.count("did not take the name") == 1


async def test_reset_to_default_sends_nothing(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    entry, fake = await setup_integration()
    allow_names(fake)
    fake.name_error = BoneIOError("x")
    rename_entity(hass, MAIN, "Reading lamp")
    await hass.async_block_till_done(wait_background_tasks=True)
    fake.calls.clear()
    rename_entity(hass, MAIN, None)
    dr.async_get(hass).async_update_child_device(registered(hass, entry, LIGHT).id, name_by_user=None)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake.calls == []


async def test_other_entities_are_ignored(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake = await setup_integration()
    allow_names(fake)
    rename_entity(hass, BACKLIGHT, "Glow")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake.calls == []
    assert entity_name(hass, BACKLIGHT) == "Glow"


async def test_clearing_does_not_send_again(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake = await setup_integration()
    allow_names(fake)
    rename_entity(hass, MAIN, "Reading lamp")
    await hass.async_block_till_done(wait_background_tasks=True)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake.calls == [("rename", LIGHT, "Reading lamp")]
    assert entity_name(hass, MAIN) is None


async def test_rate_limited_name_is_sent_again_later(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake = await setup_integration()
    allow_names(fake)
    fake.name_error = CommandError("rate_limited")
    rename_entity(hass, MAIN, "Reading lamp")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entity_name(hass, MAIN) == "Reading lamp"
    fake.name_error = None
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=RATE_LIMIT_WAIT + 1))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert [call[:3] for call in fake.calls] == [("rename", LIGHT, "Reading lamp")] * 2
    assert entity_name(hass, MAIN) is None


async def test_not_permitted_area_request_is_taken_as_refused(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    entry, fake = await setup_integration()
    fake.call_error = NotPermitted()
    dr.async_get(hass).async_update_child_device(registered(hass, entry, LIGHT).id, area_id=None)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake.calls == [("set_area", LIGHT, None)]
