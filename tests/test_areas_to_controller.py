"""Device areas set in Home Assistant go to the controller, and never come back as another write or send."""

import asyncio
from dataclasses import replace

from aioboneio import Area, AreasChanged, CommandError, DeviceUpdated, NotConnected, SnapshotLoaded
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr

from custom_components.boneio.areas import AREA_SYNC

from .conftest import FakeClient, SetupIntegration
from .test_devices import BLIND, CONTROLLER, SLAVE, area_name, move_in_ha, registered

KITCHEN_LIGHT = "blk_test01_output_out1"  # a child of the controller, in Salon like the blind


def announce(fake: FakeClient, area_id: str, name: str) -> None:
    """The controller made an area, as after a ``set_area`` with a new name."""
    fake.push(AreasChanged(areas=(*fake.areas.values(), Area(id=area_id, name=name))))


def moved_on_controller(fake: FakeClient, device_id: str, area_id: str | None) -> None:
    fake.push(DeviceUpdated(device=replace(fake.devices[device_id], area=area_id)))


async def test_area_change_goes_to_the_controller(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    entry, fake = await setup_integration()
    move_in_ha(hass, registered(hass, entry, BLIND), "Kitchen")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake.calls == [("set_area", BLIND, "Kitchen")]


async def test_cleared_area_sends_none(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    entry, fake = await setup_integration()
    dr.async_get(hass).async_update_child_device(registered(hass, entry, BLIND).id, area_id=None)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake.calls == [("set_area", BLIND, None)]


async def test_removed_area_clears_its_devices(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake = await setup_integration()
    areas = ar.async_get(hass)
    salon = areas.async_get_area_by_name("Salon")
    assert salon is not None
    areas.async_delete(salon.id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert sorted(fake.calls) == [("set_area", BLIND, None), ("set_area", KITCHEN_LIGHT, None)]


async def test_controller_and_via_devices_stay_in_home_assistant(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    entry, fake = await setup_integration()
    move_in_ha(hass, registered(hass, entry, CONTROLLER), "Office")
    move_in_ha(hass, registered(hass, entry, SLAVE), "Garage")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake.calls == []


async def test_echo_writes_nothing_and_sends_nothing(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    entry, fake = await setup_integration()
    move_in_ha(hass, registered(hass, entry, BLIND), "Kitchen")
    await hass.async_block_till_done(wait_background_tasks=True)
    before = registered(hass, entry, BLIND)

    announce(fake, "kitchen", "Kitchen")
    moved_on_controller(fake, BLIND, "kitchen")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake.calls == [("set_area", BLIND, "Kitchen")]
    assert registered(hass, entry, BLIND) == before


async def test_fast_a_b_c_ends_at_c(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    entry, fake = await setup_integration()
    gate = asyncio.Event()
    send = fake.set_area

    async def held(device_id: str, area_name: str | None) -> None:
        await send(device_id, area_name)
        if area_name == "Garage":
            await gate.wait()

    fake.set_area = held  # type: ignore[method-assign]
    move_in_ha(hass, registered(hass, entry, BLIND), "Garage")
    move_in_ha(hass, registered(hass, entry, BLIND), "Kitchen")
    assert fake.calls == [("set_area", BLIND, "Garage")]

    # The echo of B comes while C waits its turn: Home Assistant stays at C.
    moved_on_controller(fake, BLIND, "garage")
    assert area_name(hass, registered(hass, entry, BLIND)) == "Kitchen"

    gate.set()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake.calls == [("set_area", BLIND, "Garage"), ("set_area", BLIND, "Kitchen")]

    announce(fake, "kitchen", "Kitchen")
    moved_on_controller(fake, BLIND, "kitchen")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert area_name(hass, registered(hass, entry, BLIND)) == "Kitchen"
    assert fake.calls == [("set_area", BLIND, "Garage"), ("set_area", BLIND, "Kitchen")]


async def test_change_from_the_controller_is_not_sent_back(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    entry, fake = await setup_integration()
    moved_on_controller(fake, BLIND, "garage")
    moved_on_controller(fake, KITCHEN_LIGHT, None)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert area_name(hass, registered(hass, entry, BLIND)) == "Garage"
    assert registered(hass, entry, KITCHEN_LIGHT).area_id is None
    assert fake.calls == []


async def test_refused_area_stays_in_home_assistant(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    entry, fake = await setup_integration()
    fake.call_error = CommandError("area_not_supported")
    move_in_ha(hass, registered(hass, entry, BLIND), "Kitchen")
    await hass.async_block_till_done(wait_background_tasks=True)
    fake.call_error = None

    fake.push(SnapshotLoaded())
    moved_on_controller(fake, BLIND, "salon")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake.calls == [("set_area", BLIND, "Kitchen")]
    assert area_name(hass, registered(hass, entry, BLIND)) == "Kitchen"


async def test_change_while_disconnected_is_sent_after_the_snapshot(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    entry, fake = await setup_integration()
    fake.call_error = NotConnected()
    move_in_ha(hass, registered(hass, entry, BLIND), "Kitchen")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake.calls == [("set_area", BLIND, "Kitchen")]

    fake.call_error = None
    fake.push(SnapshotLoaded())
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake.calls == [("set_area", BLIND, "Kitchen"), ("set_area", BLIND, "Kitchen")]
    assert area_name(hass, registered(hass, entry, BLIND)) == "Kitchen"


async def test_option_off_sends_nothing(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    entry, fake = await setup_integration()
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    await hass.config_entries.options.async_configure(flow["flow_id"], {"sync_areas": False})
    await hass.async_block_till_done()
    assert entry.options == {"sync_areas": False}
    assert entry.state is ConfigEntryState.LOADED
    assert fake.stops == 0

    move_in_ha(hass, registered(hass, entry, BLIND), "Kitchen")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake.calls == []


async def test_option_is_per_entry(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    off, fake_off = await setup_integration()
    on, fake_on = await setup_integration(serial="blk_test02")
    hass.config_entries.async_update_entry(off, options={"sync_areas": False})

    move_in_ha(hass, registered(hass, off, BLIND), "Kitchen")
    move_in_ha(hass, registered(hass, on, "blk_test02_cover_c2"), "Kitchen")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake_off.calls == []
    assert fake_on.calls == [("set_area", "blk_test02_cover_c2", "Kitchen")]


async def test_two_entries_each_gets_only_its_own_device(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    first, fake_first = await setup_integration()
    second, fake_second = await setup_integration(serial="blk_test02")
    move_in_ha(hass, registered(hass, first, BLIND), "Garage")
    move_in_ha(hass, registered(hass, second, "blk_test02_cover_c2"), "Kitchen")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake_first.calls == [("set_area", BLIND, "Garage")]
    assert fake_second.calls == [("set_area", "blk_test02_cover_c2", "Kitchen")]


async def test_last_hub_removes_the_listeners(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    listeners = hass.bus.async_listeners().get(dr.EVENT_DEVICE_REGISTRY_UPDATED, 0)
    first, fake_first = await setup_integration()
    second, fake_second = await setup_integration(serial="blk_test02")

    await hass.config_entries.async_unload(first.entry_id)
    assert AREA_SYNC in hass.data
    await hass.config_entries.async_unload(second.entry_id)
    await hass.async_block_till_done()
    assert AREA_SYNC not in hass.data
    assert hass.bus.async_listeners().get(dr.EVENT_DEVICE_REGISTRY_UPDATED, 0) == listeners

    move_in_ha(hass, registered(hass, first, BLIND), "Kitchen")
    move_in_ha(hass, registered(hass, second, "blk_test02_cover_c2"), "Kitchen")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake_first.calls == fake_second.calls == []


async def test_failed_setup_leaves_no_area_sync(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    listeners = hass.bus.async_listeners().get(dr.EVENT_DEVICE_REGISTRY_UPDATED, 0)
    entry, fake = await setup_integration()
    fake.start_error = NotConnected()
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert AREA_SYNC not in hass.data
    assert hass.bus.async_listeners().get(dr.EVENT_DEVICE_REGISTRY_UPDATED, 0) == listeners


async def test_option_turned_off_drops_a_waiting_area(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    entry, fake = await setup_integration()
    fake.call_error = NotConnected()
    move_in_ha(hass, registered(hass, entry, BLIND), "Kitchen")
    await hass.async_block_till_done(wait_background_tasks=True)
    hass.config_entries.async_update_entry(entry, options={"sync_areas": False})

    fake.call_error = None
    fake.push(SnapshotLoaded())
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake.calls == [("set_area", BLIND, "Kitchen")]
