"""Area renames travel from Home Assistant to the controllers and from a controller to Home Assistant, once."""

import asyncio
from typing import Any

from aioboneio import Area, AreasChanged, CannotConnect, CommandError, Disconnected, SnapshotLoaded
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar

from .conftest import FakeClient, SetupIntegration, snapshot_for
from .test_devices import BLIND, area_name, registered

KITCHEN_LIGHT = "blk_test01_output_out1"  # in Salon with the blind


def ha_area(hass: HomeAssistant, name: str) -> ar.AreaEntry:
    area = ar.async_get(hass).async_get_area_by_name(name)
    assert area is not None
    return area


def rename_in_ha(hass: HomeAssistant, old: str, new: str) -> str:
    """Rename the Home Assistant area ``old`` to ``new``; its id."""
    area_id = ha_area(hass, old).id
    ar.async_get(hass).async_update(area_id, name=new)
    return area_id


def renamed_on_controller(fake: FakeClient, area_id: str, name: str) -> None:
    """The controller's ``areas`` after its area ``area_id`` was renamed to ``name``."""
    areas = tuple(Area(id=area.id, name=name if area.id == area_id else area.name) for area in fake.areas.values())
    fake.push(AreasChanged(areas=areas))


def with_area_names(serial: str, names: dict[str, str]) -> dict[str, Any]:
    """The fixture snapshot of ``serial`` with its areas named by id from ``names``."""
    snapshot = snapshot_for(serial)
    for area in snapshot["areas"]:
        area["name"] = names.get(area["id"], area["name"])
    return snapshot


async def test_rename_in_home_assistant_goes_to_every_controller_that_has_it(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    _, first = await setup_integration()
    _, second = await setup_integration(serial="blk_test02")
    _, third = await setup_integration(with_area_names("blk_test03", {"salon": "Hall"}), serial="blk_test03")
    rename_in_ha(hass, "Salon", "Living room")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert first.calls == [("rename_area", "Salon", "Living room")]
    assert second.calls == [("rename_area", "Salon", "Living room")]
    assert third.calls == []


async def test_echo_of_a_rename_from_home_assistant_does_nothing(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    entry, fake = await setup_integration()
    area_id = rename_in_ha(hass, "Salon", "Living room")
    await hass.async_block_till_done(wait_background_tasks=True)
    updates: list[Any] = []
    hass.bus.async_listen(ar.EVENT_AREA_REGISTRY_UPDATED, updates.append)

    renamed_on_controller(fake, "salon", "Living room")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake.calls == [("rename_area", "Salon", "Living room")]
    assert updates == []
    assert ha_area(hass, "Living room").id == area_id
    assert area_name(hass, registered(hass, entry, BLIND)) == "Living room"


async def test_quick_rename_back_ends_at_the_last_name(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    """A second rename before the first one's echo goes to the controller's new name, and both echoes change nothing."""
    _, fake = await setup_integration()
    fake.hold = asyncio.Event()
    area_id = rename_in_ha(hass, "Salon", "Living room")
    rename_in_ha(hass, "Living room", "Salon")
    assert fake.calls == [("rename_area", "Salon", "Living room"), ("rename_area", "Living room", "Salon")]

    updates: list[Any] = []
    hass.bus.async_listen(ar.EVENT_AREA_REGISTRY_UPDATED, updates.append)
    renamed_on_controller(fake, "salon", "Living room")
    renamed_on_controller(fake, "salon", "Salon")
    fake.hold.set()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert updates == []
    assert ha_area(hass, "Salon").id == area_id
    assert len(fake.calls) == 2


async def test_quick_rename_back_with_the_echoes_after_the_answers(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    """The controller may announce a new name after it answered: each echo is still known as the integration's own."""
    _, fake = await setup_integration()
    fake.hold = asyncio.Event()
    area_id = rename_in_ha(hass, "Salon", "Living room")
    rename_in_ha(hass, "Living room", "Salon")
    fake.hold.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    updates: list[Any] = []
    hass.bus.async_listen(ar.EVENT_AREA_REGISTRY_UPDATED, updates.append)
    renamed_on_controller(fake, "salon", "Living room")
    renamed_on_controller(fake, "salon", "Salon")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert updates == []
    assert ha_area(hass, "Salon").id == area_id
    assert len(fake.calls) == 2


async def test_registry_write_without_a_change_sends_nothing(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    _, fake = await setup_integration()
    areas = ar.async_get(hass)
    salon = ha_area(hass, "Salon")
    areas.async_update(salon.id, icon="mdi:sofa")
    areas.async_update(salon.id, name="Salon")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake.calls == []


async def test_rename_on_one_controller_renames_the_area_and_reaches_the_other(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    _, first = await setup_integration()
    _, second = await setup_integration(serial="blk_test02")
    salon_id = ha_area(hass, "Salon").id

    renamed_on_controller(first, "salon", "Living room")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert ha_area(hass, "Living room").id == salon_id
    assert ar.async_get(hass).async_get_area_by_name("Salon") is None
    assert second.calls == [("rename_area", "Salon", "Living room")]
    assert first.calls == []


async def test_no_ping_pong(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, first = await setup_integration()
    _, second = await setup_integration(serial="blk_test02")
    salon_id = ha_area(hass, "Salon").id
    renamed_on_controller(first, "salon", "Living room")
    await hass.async_block_till_done(wait_background_tasks=True)
    updates: list[Any] = []
    hass.bus.async_listen(ar.EVENT_AREA_REGISTRY_UPDATED, updates.append)

    renamed_on_controller(second, "salon", "Living room")
    renamed_on_controller(first, "salon", "Living room")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert first.calls == []
    assert second.calls == [("rename_area", "Salon", "Living room")]
    assert updates == []
    assert ha_area(hass, "Living room").id == salon_id


async def test_case_only_rename_on_a_controller_does_not_return_to_it(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    """The controller's new name compares equal to the old one, so only the writing hub's skip keeps it from A."""
    _, first = await setup_integration()
    _, second = await setup_integration(serial="blk_test02")
    renamed_on_controller(first, "salon", "SALON")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert ha_area(hass, "SALON").name == "SALON"
    assert first.calls == []
    assert second.calls == [("rename_area", "Salon", "SALON")]


async def test_rename_to_a_name_home_assistant_already_has_moves_the_devices(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    entry, fake = await setup_integration()
    kitchen = ar.async_get(hass).async_get_or_create("Kitchen")
    renamed_on_controller(fake, "salon", "Kitchen")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert registered(hass, entry, BLIND).area_id == kitchen.id
    assert registered(hass, entry, KITCHEN_LIGHT).area_id == kitchen.id
    assert ha_area(hass, "Salon").name == "Salon"
    assert fake.calls == []


async def test_name_taken_on_the_controller_moves_its_devices(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    _, fake = await setup_integration()
    fake.rename_error = CommandError("area_name_taken")
    rename_in_ha(hass, "Salon", "Garage")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake.calls[0] == ("rename_area", "Salon", "Garage")
    assert sorted(fake.calls[1:]) == [("set_area", BLIND, "Garage"), ("set_area", KITCHEN_LIGHT, "Garage")]


async def test_other_rename_failure_is_not_retried(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake = await setup_integration()
    fake.rename_error = CannotConnect("no answer came in time")
    rename_in_ha(hass, "Salon", "Living room")
    await hass.async_block_till_done(wait_background_tasks=True)
    fake.rename_error = None
    fake.push(SnapshotLoaded())
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake.calls == [("rename_area", "Salon", "Living room")]


async def test_rename_while_disconnected_is_seen_at_the_next_snapshot(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    _, fake = await setup_integration()
    salon_id = ha_area(hass, "Salon").id
    fake.push(Disconnected(error=CannotConnect("gone"), retrying=True))
    fake.load(with_area_names("blk_test01", {"salon": "Living room"}))
    fake.push(SnapshotLoaded())
    await hass.async_block_till_done(wait_background_tasks=True)
    assert ha_area(hass, "Living room").id == salon_id
    assert fake.calls == []


async def test_first_snapshot_after_start_renames_nothing(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    salon = ar.async_get(hass).async_get_or_create("Salon")
    _, fake = await setup_integration(with_area_names("blk_test01", {"salon": "Living room"}))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert ha_area(hass, "Salon").id == salon.id
    assert fake.calls == []


async def test_option_off_keeps_renames_from_that_controller(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    off, fake_off = await setup_integration()
    _, fake_on = await setup_integration(serial="blk_test02")
    hass.config_entries.async_update_entry(off, options={"sync_areas": False})
    salon_id = ha_area(hass, "Salon").id

    renamed_on_controller(fake_off, "salon", "Living room")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert ha_area(hass, "Salon").id == salon_id
    assert fake_on.calls == fake_off.calls == []


async def test_option_off_sends_no_rename_to_that_controller(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    off, fake_off = await setup_integration()
    _, fake_on = await setup_integration(serial="blk_test02")
    hass.config_entries.async_update_entry(off, options={"sync_areas": False})

    rename_in_ha(hass, "Salon", "Lounge")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake_off.calls == []
    assert fake_on.calls == [("rename_area", "Salon", "Lounge")]
