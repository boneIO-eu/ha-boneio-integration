"""The repair that removes the entities a controller no longer reports."""

from typing import Any
from unittest.mock import patch

from aioboneio import ControllerReady, Device, Disconnected, Entity, EntityAdded
from homeassistant import data_entry_flow
from homeassistant.components.repairs.issue_handler import RepairsFlowManager
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component

from custom_components.boneio import async_remove_entry
from custom_components.boneio.const import DOMAIN

from .conftest import FakeClient, SetupIntegration, snapshot_for

SERIAL = "blk_test01"
OUT1 = [f"boneio_{SERIAL}_outputout1", f"boneio_{SERIAL}_outputout1_backlight"]
CAN_LIGHT = f"boneio_{SERIAL}_can_outputcan_s1_led1"
SENSOR = f"boneio_{SERIAL}_cpu_usage"


def lose(fake: FakeClient, *ids: str) -> None:
    """The controller's picture loses ``ids`` with no message, so their registry entries stay."""
    snapshot = snapshot_for(SERIAL)
    snapshot["entities"] = [item for item in snapshot["entities"] if item["id"] not in ids]
    fake.load(snapshot)


def issue(hass: HomeAssistant, entry_id: str) -> ir.IssueEntry | None:
    return ir.async_get(hass).async_get_issue(DOMAIN, f"stale_entities_{entry_id}")


def entry_ids(hass: HomeAssistant, entity_ids: list[str]) -> list[str]:
    """The registry entities of ``entity_ids``, whatever their platform."""
    return [e.unique_id for e in er.async_get(hass).entities.values() if e.unique_id in entity_ids]


def description(entity_id: str, **fields: Any) -> Entity:
    base = next(i for i in snapshot_for(SERIAL)["entities"] if i["id"] == SENSOR)
    return Entity.from_dict({**base, "id": entity_id, **fields})


async def flow_manager(hass: HomeAssistant) -> RepairsFlowManager:
    assert await async_setup_component(hass, "repairs", {})
    manager: RepairsFlowManager = hass.data["repairs"]["flow_manager"]
    return manager


async def start_fix(hass: HomeAssistant, entry_id: str) -> data_entry_flow.FlowResult:
    manager = await flow_manager(hass)
    return await manager.async_init(DOMAIN, context={"issue_id": f"stale_entities_{entry_id}"})


async def confirm(hass: HomeAssistant, flow_id: str) -> data_entry_flow.FlowResult:
    return await (await flow_manager(hass)).async_configure(flow_id, {})


async def test_issue_counts_what_the_controller_lost_once_ready(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    entry, fake = await setup_integration()
    assert issue(hass, entry.entry_id) is None
    fake.ready = False
    lose(fake, *OUT1)
    fake.push(EntityAdded(entity=description("boneio_blk_test01_late")))
    await hass.async_block_till_done()
    assert issue(hass, entry.entry_id) is None
    fake.push(ControllerReady())
    await hass.async_block_till_done()
    found = issue(hass, entry.entry_id)
    assert found is not None
    assert found.is_fixable
    assert found.severity is ir.IssueSeverity.WARNING
    assert found.data == {"entry_id": entry.entry_id}
    assert found.translation_placeholders == {"name": SERIAL, "count": "2"}


async def test_modbus_and_can_devices_are_left_out(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    entry, fake = await setup_integration()
    modbus = {"id": f"{SERIAL}_modbus_m1", "name": "Meter", "kind": "via", "parent": SERIAL}
    below = {"id": f"{SERIAL}_cover_below", "name": "Below", "kind": "child", "parent": modbus["id"]}
    fake.push(DeviceUpdatedFor(modbus))
    fake.push(DeviceUpdatedFor(below))
    fake.push(EntityAdded(entity=description("boneio_blk_test01_meter", device=modbus["id"])))
    fake.push(EntityAdded(entity=description("boneio_blk_test01_below", device=below["id"])))
    await hass.async_block_till_done()
    assert len(entry_ids(hass, ["boneio_blk_test01_meter", "boneio_blk_test01_below", CAN_LIGHT])) == 3
    lose(fake, "boneio_blk_test01_meter", "boneio_blk_test01_below", CAN_LIGHT)
    fake.push(ControllerReady())
    await hass.async_block_till_done()
    assert issue(hass, entry.entry_id) is None


def DeviceUpdatedFor(device: dict[str, Any]) -> Any:
    from aioboneio import DeviceUpdated

    return DeviceUpdated(device=Device.from_dict(device))


async def test_fix_removes_the_entries_and_the_emptied_device(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    entry, fake = await setup_integration()
    registry = dr.async_get(hass)
    stray = registry.async_get_or_create(config_entry_id=entry.entry_id, identifiers={(DOMAIN, f"{SERIAL}_gone")})
    entry.runtime_data.device_ids[f"{SERIAL}_gone"] = stray.id
    entry.runtime_data.areas.state.devices[f"{SERIAL}_gone"] = (None, None)
    lose(fake, *OUT1)
    fake._devices.pop(f"{SERIAL}_output_out1")
    fake.push(ControllerReady())
    await hass.async_block_till_done()
    shown = await start_fix(hass, entry.entry_id)
    assert shown["type"] is data_entry_flow.FlowResultType.FORM
    assert shown["step_id"] == "confirm"
    assert shown["description_placeholders"]["count"] == "2"
    done = await confirm(hass, shown["flow_id"])
    assert done["type"] is data_entry_flow.FlowResultType.CREATE_ENTRY
    assert entry_ids(hass, OUT1) == []
    assert registry.async_get_child_device_by_identifier((DOMAIN, f"{SERIAL}_output_out1"), entry.entry_id) is None
    assert registry.async_get(stray.id) is None
    assert f"{SERIAL}_gone" not in entry.runtime_data.device_ids
    assert f"{SERIAL}_gone" not in entry.runtime_data.areas.state.devices
    # What the controller still reports stays, a CAN slave's device too.
    assert registry.async_get_device_by_identifier((DOMAIN, f"{SERIAL}_can_s1"), entry.entry_id) is not None
    assert entry_ids(hass, [CAN_LIGHT, SENSOR]) != []
    assert issue(hass, entry.entry_id) is None


async def test_fix_lists_ten_names_and_counts_the_rest(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    entry, fake = await setup_integration()
    registered = {e.unique_id for e in er.async_get(hass).entities.values()}
    lost = [i["id"] for i in snapshot_for(SERIAL)["entities"] if "can" not in i["id"] and i["id"] in registered][:11]
    lose(fake, *lost)
    fake.push(ControllerReady())
    await hass.async_block_till_done()
    shown = await start_fix(hass, entry.entry_id)
    assert shown["step_id"] == "confirm_more"
    assert shown["description_placeholders"]["more"] == "1"
    assert len(shown["description_placeholders"]["names"].splitlines()) == 10
    done = await confirm(hass, shown["flow_id"])
    assert done["type"] is data_entry_flow.FlowResultType.CREATE_ENTRY
    assert entry_ids(hass, lost) == []


async def test_fix_aborts_when_the_controller_went_away(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    entry, fake = await setup_integration()
    lose(fake, *OUT1)
    fake.push(ControllerReady())
    await hass.async_block_till_done()
    shown = await start_fix(hass, entry.entry_id)
    fake.push(Disconnected(error=None, retrying=True))
    done = await confirm(hass, shown["flow_id"])
    assert done["type"] is data_entry_flow.FlowResultType.ABORT
    assert done["reason"] == "not_ready"
    assert len(entry_ids(hass, OUT1)) == 2
    assert issue(hass, entry.entry_id) is not None
    # Connected but not ready is no better, and a flow started then aborts at once.
    fake.connected = True
    again = await start_fix(hass, entry.entry_id)
    assert again["type"] is data_entry_flow.FlowResultType.ABORT
    assert len(entry_ids(hass, OUT1)) == 2


async def test_entity_that_came_back_is_kept(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    entry, fake = await setup_integration()
    lose(fake, *OUT1)
    fake.push(ControllerReady())
    await hass.async_block_till_done()
    shown = await start_fix(hass, entry.entry_id)
    snapshot = snapshot_for(SERIAL)
    fake.push(EntityAdded(entity=Entity.from_dict(next(i for i in snapshot["entities"] if i["id"] == OUT1[0]))))
    done = await confirm(hass, shown["flow_id"])
    assert done["type"] is data_entry_flow.FlowResultType.CREATE_ENTRY
    assert entry_ids(hass, OUT1) == [OUT1[0]]


async def test_issue_goes_when_the_entities_come_back(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    entry, fake = await setup_integration()
    lose(fake, *OUT1)
    fake.push(ControllerReady())
    await hass.async_block_till_done()
    assert issue(hass, entry.entry_id) is not None
    snapshot = snapshot_for(SERIAL)
    for entity_id in OUT1:
        fake.push(EntityAdded(entity=Entity.from_dict(next(i for i in snapshot["entities"] if i["id"] == entity_id))))
    await hass.async_block_till_done()
    assert issue(hass, entry.entry_id) is None


async def test_issue_goes_with_the_entry(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    entry, fake = await setup_integration()
    lose(fake, *OUT1)
    fake.push(ControllerReady())
    await hass.async_block_till_done()
    assert issue(hass, entry.entry_id) is not None
    await async_remove_entry(hass, entry)
    assert issue(hass, entry.entry_id) is None


async def test_fix_removes_only_what_it_showed(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    entry, fake = await setup_integration()
    lose(fake, *OUT1)
    fake.push(ControllerReady())
    await hass.async_block_till_done()
    shown = await start_fix(hass, entry.entry_id)
    lose(fake, *OUT1, SENSOR)
    done = await confirm(hass, shown["flow_id"])
    assert done["type"] is data_entry_flow.FlowResultType.CREATE_ENTRY
    assert entry_ids(hass, OUT1) == []
    assert entry_ids(hass, [SENSOR]) == [SENSOR]


async def test_fix_keeps_a_device_the_controller_still_reports(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    entry, fake = await setup_integration()
    device_id = f"{SERIAL}_output_out1"
    assert device_id in fake.devices
    lose(fake, *OUT1)
    fake.push(ControllerReady())
    await hass.async_block_till_done()
    shown = await start_fix(hass, entry.entry_id)
    await confirm(hass, shown["flow_id"])
    assert entry_ids(hass, OUT1) == []
    assert dr.async_get(hass).async_get_child_device_by_identifier((DOMAIN, device_id), entry.entry_id) is not None
    assert device_id in entry.runtime_data.device_ids


async def test_failing_count_at_setup_does_not_fail_the_entry(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    with patch("custom_components.boneio.hub.async_update_stale_issue", side_effect=RuntimeError("boom")):
        entry, _ = await setup_integration()
    assert entry.state is ConfigEntryState.LOADED


async def test_fix_does_not_widen_what_a_later_display_lists(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    entry, fake = await setup_integration()
    lose(fake, *OUT1)
    fake.push(ControllerReady())
    await hass.async_block_till_done()
    shown = await start_fix(hass, entry.entry_id)
    lose(fake, *OUT1, SENSOR)
    again = await (await flow_manager(hass)).async_configure(shown["flow_id"], None)
    assert again["type"] is data_entry_flow.FlowResultType.FORM
    done = await confirm(hass, shown["flow_id"])
    assert done["type"] is data_entry_flow.FlowResultType.CREATE_ENTRY
    assert entry_ids(hass, OUT1) == []
    assert entry_ids(hass, [SENSOR]) == [SENSOR]


async def test_entry_left_on_an_old_platform_is_listed_and_removed(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    """The controller now reports the id as a light: the sensor entry is stale, the light is not."""
    entry, fake = await setup_integration()
    entities = er.async_get(hass)
    entities.async_get_or_create("light", DOMAIN, SENSOR, config_entry=entry)
    fake._entities[SENSOR] = description(SENSOR, platform="light")
    fake.push(ControllerReady())
    await hass.async_block_till_done()
    assert issue(hass, entry.entry_id) is not None
    shown = await start_fix(hass, entry.entry_id)
    assert shown["description_placeholders"]["count"] == "1"
    await confirm(hass, shown["flow_id"])
    assert [e.domain for e in entities.entities.values() if e.unique_id == SENSOR] == ["light"]


async def test_entry_of_an_entity_on_a_platform_the_integration_lacks_is_not_stale(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    """The entity comes back with the same entry when the controller reports its old platform again."""
    entry, fake = await setup_integration()
    fake._entities[SENSOR] = description(SENSOR, platform="lawn_mower")
    fake.push(ControllerReady())
    await hass.async_block_till_done()
    assert issue(hass, entry.entry_id) is None
