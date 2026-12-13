"""Areas reconciled from the state an entry remembers, across lost connections, reloads and refusals."""

import asyncio
import logging
from dataclasses import replace
from datetime import timedelta
from typing import Any
from unittest.mock import patch

import pytest
from aioboneio import Area, AreasChanged, CannotConnect, CommandError, DeviceUpdated, Disconnected, SnapshotLoaded
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.boneio.const import DOMAIN

from .conftest import FakeClient, SetupIntegration, snapshot_for
from .test_area_rename import PORCH, ha_area, rename_in_ha
from .test_devices import BLIND, SLAVE, area_name, move_in_ha, registered


def disconnect(fake: FakeClient) -> None:
    fake.push(Disconnected(error=CannotConnect("gone"), retrying=True))


def snapshot_with(**changes: Any) -> dict[str, Any]:
    """The fixture snapshot with the blind's area and the Salon area's name changed as given."""
    snapshot = snapshot_for("blk_test01")
    if "blind_area" in changes:
        next(item for item in snapshot["devices"] if item["id"] == BLIND)["area"] = changes["blind_area"]
    if "salon_name" in changes:
        next(item for item in snapshot["areas"] if item["id"] == "salon")["name"] = changes["salon_name"]
    return snapshot


def store_key(entry_id: str) -> str:
    return f"{DOMAIN}.areas.{entry_id}"


async def test_change_while_away_is_sent_after_the_snapshot(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    entry, fake = await setup_integration()
    disconnect(fake)
    move_in_ha(hass, registered(hass, entry, BLIND), "Kitchen")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake.calls == []

    fake.push(SnapshotLoaded())
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake.calls == [("set_area", BLIND, "Kitchen")]


async def test_change_while_away_is_sent_after_a_reload(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    entry, fake = await setup_integration()
    disconnect(fake)
    move_in_ha(hass, registered(hass, entry, BLIND), "Kitchen")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake.calls == []

    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake.calls == [("set_area", BLIND, "Kitchen")]


async def test_change_while_unloaded_is_sent_from_the_stored_state(
    hass: HomeAssistant, setup_integration: SetupIntegration, hass_storage: dict[str, Any]
) -> None:
    entry, fake = await setup_integration()
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    salon = ha_area(hass, "Salon").id
    hass_storage[store_key(entry.entry_id)] = {
        "version": 1,
        "minor_version": 1,
        "key": store_key(entry.entry_id),
        "data": {
            "devices": {BLIND: [salon, "salon"]},
            "areas": {"salon": {"ha": salon, "ha_name": "Salon", "name": "Salon"}},
        },
    }
    move_in_ha(hass, registered(hass, entry, BLIND), "Kitchen")

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake.calls == [("set_area", BLIND, "Kitchen")]


async def test_move_on_the_controller_while_away_is_written(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    entry, fake = await setup_integration()
    disconnect(fake)
    fake.load(snapshot_with(blind_area="garage"))
    fake.push(SnapshotLoaded())
    await hass.async_block_till_done(wait_background_tasks=True)
    assert area_name(hass, registered(hass, entry, BLIND)) == "Garage"
    assert fake.calls == []


async def test_both_sides_moved_while_away_home_assistant_wins(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    entry, fake = await setup_integration()
    disconnect(fake)
    move_in_ha(hass, registered(hass, entry, BLIND), "Kitchen")
    fake.load(snapshot_with(blind_area="garage"))
    fake.push(SnapshotLoaded())
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake.calls == [("set_area", BLIND, "Kitchen")]
    assert area_name(hass, registered(hass, entry, BLIND)) == "Kitchen"


async def test_rename_while_away_goes_before_the_areas(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    entry, fake = await setup_integration()
    disconnect(fake)
    rename_in_ha(hass, "Salon", "Living room")
    move_in_ha(hass, registered(hass, entry, PORCH), "Living room")
    fake.push(SnapshotLoaded())
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake.calls == [("rename_area", "Salon", "Living room"), ("set_area", PORCH, "Living room")]


async def test_rename_on_the_controller_while_away_is_written(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    _, fake = await setup_integration()
    salon = ha_area(hass, "Salon").id
    disconnect(fake)
    fake.load(snapshot_with(salon_name="Living room"))
    fake.push(SnapshotLoaded())
    await hass.async_block_till_done(wait_background_tasks=True)
    assert ha_area(hass, "Living room").id == salon
    assert fake.calls == []


async def test_area_missing_from_the_areas_the_controller_announces_clears_its_devices(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    entry, fake = await setup_integration()
    assert area_name(hass, registered(hass, entry, BLIND)) == "Salon"
    fake.push(AreasChanged(areas=(Area(id="garage", name="Garage"),)))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert area_name(hass, registered(hass, entry, BLIND)) is None
    assert fake.calls == []

    # The device is still told to be in the missing area; moving it in Home Assistant is sent all the same.
    move_in_ha(hass, registered(hass, entry, BLIND), "Kitchen")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake.calls == [("set_area", BLIND, "Kitchen")]


async def test_device_the_controller_cannot_move_is_not_sent_and_still_follows_the_controller(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    snapshot = snapshot_for("blk_test01")
    snapshot["devices"].append(
        {"id": "blk_test01_irrigation_ir1", "name": "Garden", "kind": "child", "parent": "blk_test01", "area": "salon"}
    )
    snapshot["entities"].append(
        {
            "id": "boneio_blk_test01_irrigationir1",
            "platform": "switch",
            "device": "blk_test01_irrigation_ir1",
            "name": "Garden",
            "source": "irrigation",
            "dynamic": False,
            "area": "salon",
            "commands": ["turn_on", "turn_off"],
            "state": {"on": False},
            "available": True,
        }
    )
    entry, fake = await setup_integration(snapshot)
    garden = registered(hass, entry, "blk_test01_irrigation_ir1")
    assert area_name(hass, garden) == "Salon"

    move_in_ha(hass, garden, "Kitchen")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake.calls == []
    assert entry.runtime_data.areas.differing() == []
    assert area_name(hass, registered(hass, entry, "blk_test01_irrigation_ir1")) == "Kitchen"

    fake.push(DeviceUpdated(device=replace(fake.devices["blk_test01_irrigation_ir1"], area="garage")))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert area_name(hass, registered(hass, entry, "blk_test01_irrigation_ir1")) == "Garage"
    assert fake.calls == []


async def test_failed_pass_is_logged_and_the_next_kick_runs_a_pass(
    hass: HomeAssistant, setup_integration: SetupIntegration, caplog: pytest.LogCaptureFixture
) -> None:
    entry, fake = await setup_integration()
    with patch("custom_components.boneio.areas.plan", side_effect=RuntimeError("boom")), caplog.at_level(logging.ERROR):
        entry.runtime_data.areas.kick()
        await hass.async_block_till_done(wait_background_tasks=True)
    assert [r for r in caplog.records if r.levelno == logging.ERROR and entry.title in r.getMessage()]

    move_in_ha(hass, registered(hass, entry, BLIND), "Kitchen")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake.calls == [("set_area", BLIND, "Kitchen")]


async def test_rate_limited_request_is_sent_again_after_a_minute(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    entry, fake = await setup_integration()
    fake.call_error = CommandError("rate_limited")
    move_in_ha(hass, registered(hass, entry, BLIND), "Kitchen")
    await hass.async_block_till_done(wait_background_tasks=True)
    fake.call_error = None

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=59))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake.calls == [("set_area", BLIND, "Kitchen")]
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake.calls == [("set_area", BLIND, "Kitchen"), ("set_area", BLIND, "Kitchen")]


async def test_refusal_is_warned_once_and_left_differing(
    hass: HomeAssistant, setup_integration: SetupIntegration, caplog: pytest.LogCaptureFixture
) -> None:
    entry, fake = await setup_integration()
    assert entry.runtime_data.areas.differing() == []
    fake.call_error = CommandError("unknown_device")
    with caplog.at_level(logging.WARNING):
        move_in_ha(hass, registered(hass, entry, BLIND), "Kitchen")
        await hass.async_block_till_done(wait_background_tasks=True)
    assert [r for r in caplog.records if r.levelno == logging.WARNING and "unknown_device" in r.getMessage()]

    fake.push(SnapshotLoaded())
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake.calls == [("set_area", BLIND, "Kitchen")]
    assert entry.runtime_data.areas.differing() == [BLIND]


@pytest.mark.parametrize(("device_id", "write"), [(SLAVE, "async_update_device"), (BLIND, "async_update_child_device")])
async def test_failed_write_sends_nothing_and_keeps_the_state(
    hass: HomeAssistant, setup_integration: SetupIntegration, device_id: str, write: str
) -> None:
    entry, fake = await setup_integration()
    areas = entry.runtime_data.areas
    before = areas.state.devices[device_id]
    registry = dr.async_get(hass)
    with patch.object(registry, write, side_effect=RuntimeError("boom")):
        disconnect(fake)
        snapshot = snapshot_for("blk_test01")
        next(item for item in snapshot["devices"] if item["id"] == device_id)["area"] = "garage"
        fake.load(snapshot)
        fake.push(SnapshotLoaded())
        await hass.async_block_till_done(wait_background_tasks=True)
        fake.push(SnapshotLoaded())
        await hass.async_block_till_done(wait_background_tasks=True)
    assert fake.calls == []
    assert areas.state.devices[device_id] == before
    assert area_name(hass, registered(hass, entry, device_id)) != "Garage"


async def test_removed_entry_takes_its_state_along(
    hass: HomeAssistant, setup_integration: SetupIntegration, hass_storage: dict[str, Any]
) -> None:
    entry, _ = await setup_integration()
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert BLIND in hass_storage[store_key(entry.entry_id)]["data"]["devices"]

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert store_key(entry.entry_id) not in hass_storage


async def test_device_removed_from_the_registry_takes_its_pair_along(
    hass: HomeAssistant, setup_integration: SetupIntegration, hass_storage: dict[str, Any]
) -> None:
    entry, _ = await setup_integration()
    hub = entry.runtime_data
    assert BLIND in hub.areas.state.devices
    dr.async_get(hass).async_remove_device(registered(hass, entry, BLIND).id)
    assert BLIND not in hub.device_ids

    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    stored = hass_storage[store_key(entry.entry_id)]["data"]["devices"]
    assert BLIND not in stored
    assert SLAVE in stored


async def test_request_cut_off_by_an_unload_is_sent_again(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    entry, fake = await setup_integration()
    fake.hold = asyncio.Event()
    move_in_ha(hass, registered(hass, entry, BLIND), "Kitchen")
    assert fake.calls == [("set_area", BLIND, "Kitchen")]

    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    fake.hold = None
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake.calls == [("set_area", BLIND, "Kitchen"), ("set_area", BLIND, "Kitchen")]
