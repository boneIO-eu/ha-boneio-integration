"""The device tree and the areas that come from the controller."""

import json
from dataclasses import replace
from typing import Any

import pytest
from aioboneio import Area, AreasChanged, DeviceUpdated, SnapshotLoaded
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from custom_components.boneio import async_remove_config_entry_device
from custom_components.boneio.const import DOMAIN
from custom_components.boneio.devices import async_register_devices

from .conftest import SetupIntegration, snapshot_for

CONTROLLER = "blk_test01"
BLIND = "blk_test01_cover_c2"  # a child of the controller, in Salon
SLAVE = "blk_test01_can_s1"  # reached through the controller
LAMP = "blk_test01_can_s1_led1"  # a child of the slave, in no area
GATEWAY = "blk_test01_gateway_gw1"  # a kind this version does not know


def registered(hass: HomeAssistant, entry: ConfigEntry, device_id: str) -> dr.DeviceEntry | dr.ChildDeviceEntry:
    registry = dr.async_get(hass)
    found = registry.async_get_device_by_identifier(
        (DOMAIN, device_id), entry.entry_id
    ) or registry.async_get_child_device_by_identifier((DOMAIN, device_id), entry.entry_id)
    assert found is not None
    return found


def area_name(hass: HomeAssistant, device: dr.DeviceEntry | dr.ChildDeviceEntry) -> str | None:
    if device.area_id is None:
        return None
    area = ar.async_get(hass).async_get_area(device.area_id)
    assert area is not None
    return area.name


def move_in_ha(hass: HomeAssistant, device: dr.DeviceEntry | dr.ChildDeviceEntry, name: str) -> None:
    area = ar.async_get(hass).async_get_or_create(name)
    registry = dr.async_get(hass)
    if isinstance(device, dr.ChildDeviceEntry):
        registry.async_update_child_device(device.id, area_id=area.id)
    else:
        registry.async_update_device(device.id, area_id=area.id)


async def test_tree(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    entry, _ = await setup_integration()
    controller = registered(hass, entry, CONTROLLER)
    assert isinstance(controller, dr.DeviceEntry)
    assert (controller.name, controller.manufacturer, controller.model) == ("black", "boneIO", "boneIO Black")
    assert (controller.sw_version, controller.serial_number) == ("1.7.0", "blka2b3c4")
    assert controller.configuration_url == "https://blk_test01.local:8443"
    assert controller.via_device_id is None

    slave = registered(hass, entry, SLAVE)
    assert isinstance(slave, dr.DeviceEntry)
    assert slave.via_device_id == controller.id
    assert slave.name == "Garage controller"

    lamp = registered(hass, entry, LAMP)
    assert isinstance(lamp, dr.ChildDeviceEntry)
    assert lamp.parent_device_id == slave.id
    blind = registered(hass, entry, BLIND)
    assert isinstance(blind, dr.ChildDeviceEntry)
    assert blind.parent_device_id == controller.id

    children = dr.async_child_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert {child.id for child in children} == {
        blind.id,
        lamp.id,
        registered(hass, entry, "blk_test01_output_out1").id,
        registered(hass, entry, "blk_test01_output_out5").id,
    }


async def test_child_takes_the_controllers_area_on_first_registration(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    entry, _ = await setup_integration()
    assert area_name(hass, registered(hass, entry, BLIND)) == "Salon"
    assert registered(hass, entry, LAMP).area_id is None
    assert registered(hass, entry, CONTROLLER).area_id is None


async def test_area_is_written_when_ha_restored_another(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    entry, fake = await setup_integration()
    blind = registered(hass, entry, BLIND)
    move_in_ha(hass, blind, "Kitchen")
    dr.async_get(hass).async_remove_device(blind.id)
    assert (DOMAIN, BLIND) not in {
        i
        for child in dr.async_child_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
        for i in child.identifiers
    }

    snapshot = snapshot_for("blk_test01")
    next(item for item in snapshot["devices"] if item["id"] == BLIND)["area"] = "garage"
    fake.load(snapshot)
    async_register_devices(entry.runtime_data)
    assert area_name(hass, registered(hass, entry, BLIND)) == "Garage"


async def test_reconnect_keeps_an_area_changed_in_ha(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    entry, fake = await setup_integration()
    move_in_ha(hass, registered(hass, entry, BLIND), "Kitchen")
    move_in_ha(hass, registered(hass, entry, SLAVE), "Hall")
    fake.push(SnapshotLoaded())
    await hass.async_block_till_done()
    assert area_name(hass, registered(hass, entry, BLIND)) == "Kitchen"
    assert area_name(hass, registered(hass, entry, SLAVE)) == "Hall"


@pytest.mark.parametrize("device_id", [BLIND, SLAVE])
async def test_device_updated_renames_and_moves(
    hass: HomeAssistant, setup_integration: SetupIntegration, device_id: str
) -> None:
    entry, fake = await setup_integration()
    fake.push(DeviceUpdated(device=replace(fake.devices[device_id], name="Renamed", area="garage")))
    device = registered(hass, entry, device_id)
    assert device.name == "Renamed"
    assert area_name(hass, device) == "Garage"


async def test_device_updated_with_the_same_area_keeps_the_users(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    entry, fake = await setup_integration()
    move_in_ha(hass, registered(hass, entry, BLIND), "Kitchen")
    fake.push(DeviceUpdated(device=replace(fake.devices[BLIND], name="Renamed")))
    device = registered(hass, entry, BLIND)
    assert device.name == "Renamed"
    assert area_name(hass, device) == "Kitchen"


async def test_device_updated_with_null_area_clears_a_child(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    entry, fake = await setup_integration()
    fake.push(DeviceUpdated(device=replace(fake.devices[BLIND], area=None)))
    assert registered(hass, entry, BLIND).area_id is None


async def test_area_not_announced_counts_as_none(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    entry, fake = await setup_integration()
    fake.push(DeviceUpdated(device=replace(fake.devices[BLIND], area="attic")))
    assert area_name(hass, registered(hass, entry, BLIND)) is None


async def test_device_moves_once_its_new_area_is_announced(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    entry, fake = await setup_integration()
    fake.push(DeviceUpdated(device=replace(fake.devices[BLIND], area="attic")))
    fake.push(AreasChanged(areas=(*fake.areas.values(), Area(id="attic", name="Attic"))))
    assert area_name(hass, registered(hass, entry, BLIND)) == "Attic"
    assert area_name(hass, registered(hass, entry, LAMP)) is None


async def test_unknown_kind_is_a_via_device(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    entry, _ = await setup_integration()
    gateway = registered(hass, entry, GATEWAY)
    assert isinstance(gateway, dr.DeviceEntry)
    assert gateway.via_device_id == registered(hass, entry, CONTROLLER).id
    assert gateway.manufacturer == "Acme"


async def test_orphan_child_hangs_on_the_controller(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    snapshot: dict[str, Any] = json.loads(json.dumps(snapshot_for("blk_test01")))
    snapshot["devices"].append(
        {"id": "blk_test01_orphan", "name": "Orphan", "kind": "child", "parent": "nowhere", "area": None}
    )
    entry, _ = await setup_integration(snapshot)
    orphan = registered(hass, entry, "blk_test01_orphan")
    assert isinstance(orphan, dr.ChildDeviceEntry)
    assert orphan.parent_device_id == registered(hass, entry, CONTROLLER).id


async def test_main_entity_takes_the_device_name(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    await setup_integration()
    registry = er.async_get(hass)
    for unique_id, friendly_name in (
        ("boneio_blk_test01_outputout1", "Kitchen light"),
        ("boneio_blk_test01_outputout1_backlight", "Kitchen light Backlight"),
    ):
        entity_id = registry.async_get_entity_id("switch", DOMAIN, unique_id)
        assert entity_id is not None
        state = hass.states.get(entity_id)
        assert state is not None and state.attributes["friendly_name"] == friendly_name


async def test_reported_device_cannot_be_removed(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    entry, _ = await setup_integration()
    device = registered(hass, entry, SLAVE)
    assert isinstance(device, dr.DeviceEntry)
    assert not await async_remove_config_entry_device(hass, entry, device)


async def test_gone_device_can_be_removed(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    entry, _ = await setup_integration()
    ghost = dr.async_get(hass).async_get_or_create(config_entry_id=entry.entry_id, identifiers={(DOMAIN, "ghost")})
    assert await async_remove_config_entry_device(hass, entry, ghost)


@pytest.mark.parametrize(
    ("host", "url"), [("fe80::1", "https://[fe80::1]:8443"), ("[2001:db8::50]", "https://[2001:db8::50]:8443")]
)
async def test_ipv6_host_makes_a_valid_panel_address(
    hass: HomeAssistant, setup_integration: SetupIntegration, host: str, url: str
) -> None:
    entry, fake = await setup_integration()
    hass.config_entries.async_update_entry(entry, data={**entry.data, "host": host})
    fake.push(DeviceUpdated(device=fake.devices[CONTROLLER]))
    controller = registered(hass, entry, CONTROLLER)
    assert controller.configuration_url == url
