"""Entities and devices added, changed and removed on the controller while the entry runs."""

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from typing import Any
from unittest.mock import patch

import pytest
from aioboneio import (
    CannotConnect,
    Connected,
    Device,
    DeviceUpdated,
    Disconnected,
    EntityAdded,
    EntityRemoved,
    EntityUpdated,
    SnapshotLoaded,
    StateChanged,
)
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import ATTR_DEVICE_CLASS, ATTR_FRIENDLY_NAME, STATE_OFF, STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.boneio.const import DOMAIN
from custom_components.boneio.entity import BoneIOEntity

from .conftest import FakeClient, SetupIntegration, snapshot_for
from .test_devices import registered as registered_device

PUMP = "boneio_blk_test01_outputout2"  # a static switch on the controller, off
KITCHEN = "boneio_blk_test01_outputout1"  # the main switch of a child device that also has a backlight
BACKLIGHT = "boneio_blk_test01_outputout1_backlight"
KITCHEN_DEVICE = "blk_test01_output_out1"
BLIND = "boneio_blk_test01_coverc2"  # the only entity of its child device
BLIND_DEVICE = "blk_test01_cover_c2"
LAMP = "boneio_blk_test01_can_outputcan_s1_led1"  # a dynamic light behind a CAN controller


def registry_id(hass: HomeAssistant, domain: str, unique_id: str) -> str | None:
    return er.async_get(hass).async_get_entity_id(domain, DOMAIN, unique_id)


def restored(hass: HomeAssistant, entity_id: str) -> bool:
    """Whether Home Assistant shows the entity only from its registry entry: unavailable and restored."""
    state = hass.states.get(entity_id)
    return state is not None and state.state == STATE_UNAVAILABLE and state.attributes.get("restored") is True


def child_device(hass: HomeAssistant, entry: ConfigEntry, device_id: str) -> dr.ChildDeviceEntry | None:
    return dr.async_get(hass).async_get_child_device_by_identifier((DOMAIN, device_id), entry.entry_id)


def without(snapshot: dict[str, Any], *entity_ids: str) -> dict[str, Any]:
    return {**snapshot, "entities": [item for item in snapshot["entities"] if item["id"] not in entity_ids]}


@contextmanager
def objects_made() -> Iterator[list[str]]:
    """The ids of the entity objects made inside the block."""
    made: list[str] = []
    make = BoneIOEntity.__init__

    def counting(self: BoneIOEntity, hub: Any, description: Any) -> None:
        made.append(description.id)
        make(self, hub, description)

    with patch.object(BoneIOEntity, "__init__", counting):
        yield made


@contextmanager
def adding_takes_a_turn() -> Iterator[None]:
    """Make Home Assistant yield to the event loop while it adds an object, as it may."""

    async def yield_once(self: BoneIOEntity) -> None:
        await asyncio.sleep(0)

    with patch.object(BoneIOEntity, "async_prepare_to_add_to_hass", yield_once):
        yield


def load_snapshot(fake: FakeClient, snapshot: dict[str, Any]) -> None:
    fake.load(snapshot)
    fake.push(SnapshotLoaded())


async def test_entity_added_creates_entity_and_device(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    entry, fake = await setup_integration()
    # The device is in the picture, but no device_updated for it has come yet.
    fake._devices["blk_test01_output_out9"] = Device.from_dict(
        {"id": "blk_test01_output_out9", "name": "Porch light", "kind": "child", "parent": "blk_test01", "area": None}
    )
    porch = replace(fake.entities[PUMP], id="boneio_blk_test01_outputout9", device="blk_test01_output_out9", state=None)
    fake.push(EntityAdded(entity=porch))
    await hass.async_block_till_done()

    entity_id = registry_id(hass, "switch", porch.id)
    assert entity_id is not None
    device = child_device(hass, entry, "blk_test01_output_out9")
    assert device is not None and device.name == "Porch light"
    registered = er.async_get(hass).async_get(entity_id)
    assert registered is not None and registered.device_id == device.id

    fake.push(StateChanged(entity=replace(porch, state={"on": True})))
    state = hass.states.get(entity_id)
    assert state is not None and state.state == STATE_ON


async def test_entity_added_again_writes_the_new_description(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    _, fake = await setup_integration()
    fake.push(EntityAdded(entity=replace(fake.entities[PUMP], name="Well pump")))
    entity_id = registry_id(hass, "switch", PUMP)
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None and state.attributes[ATTR_FRIENDLY_NAME] == "black Well pump"


async def test_entity_updated_renames_without_reload(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    entry, fake = await setup_integration()
    fake.push(EntityUpdated(entity=replace(fake.entities[PUMP], name="Well pump", device_class="outlet")))
    entity_id = registry_id(hass, "switch", PUMP)
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes[ATTR_FRIENDLY_NAME] == "black Well pump"
    assert state.attributes[ATTR_DEVICE_CLASS] == "outlet"
    assert state.state == STATE_OFF
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert fake.stops == 0


async def test_platform_change_replaces_the_entity(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake = await setup_integration()
    switch_id = registry_id(hass, "switch", PUMP)
    assert switch_id is not None
    fake.push(EntityUpdated(entity=replace(fake.entities[PUMP], platform="light")))
    await hass.async_block_till_done()

    assert registry_id(hass, "switch", PUMP) is None
    assert hass.states.get(switch_id) is None
    light_id = registry_id(hass, "light", PUMP)
    assert light_id is not None
    state = hass.states.get(light_id)
    assert state is not None and state.state == STATE_OFF


@pytest.mark.parametrize(
    ("unique_id", "old", "new", "ready"), [(LAMP, "light", "switch", True), (PUMP, "switch", "light", False)]
)
async def test_platform_change_of_a_dynamic_entity_or_while_not_ready_keeps_the_old_entry(
    hass: HomeAssistant, setup_integration: SetupIntegration, unique_id: str, old: str, new: str, ready: bool
) -> None:
    _, fake = await setup_integration()
    old_id = registry_id(hass, old, unique_id)
    assert old_id is not None
    fake.ready = ready
    fake.push(EntityUpdated(entity=replace(fake.entities[unique_id], platform=new)))
    await hass.async_block_till_done()

    assert registry_id(hass, old, unique_id) == old_id
    assert restored(hass, old_id)
    assert registry_id(hass, new, unique_id) is not None


@pytest.mark.parametrize("message", [EntityUpdated, EntityAdded])
async def test_move_to_a_platform_this_integration_lacks_keeps_the_entry(
    hass: HomeAssistant, setup_integration: SetupIntegration, message: type[EntityUpdated | EntityAdded]
) -> None:
    _, fake = await setup_integration()
    switch_id = registry_id(hass, "switch", PUMP)
    assert switch_id is not None
    fake.push(message(entity=replace(fake.entities[PUMP], platform="siren")))
    await hass.async_block_till_done()
    assert registry_id(hass, "switch", PUMP) == switch_id
    assert restored(hass, switch_id)


async def test_entry_of_another_config_entry_is_not_deleted(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    _, fake = await setup_integration()
    registry = er.async_get(hass)
    entity_id = registry_id(hass, "switch", PUMP)
    assert entity_id is not None
    other = MockConfigEntry(domain=DOMAIN, unique_id="other")
    other.add_to_hass(hass)
    registry.async_update_entity(entity_id, config_entry_id=other.entry_id)
    await hass.async_block_till_done()
    fake.push(EntityRemoved(entity_id=PUMP))
    await hass.async_block_till_done()
    assert registry_id(hass, "switch", PUMP) == entity_id


async def test_registry_failure_on_removal_is_contained(
    hass: HomeAssistant, setup_integration: SetupIntegration, caplog: pytest.LogCaptureFixture
) -> None:
    _, fake = await setup_integration()
    with patch.object(er.EntityRegistry, "async_remove", side_effect=RuntimeError("boom")):
        fake.push(EntityRemoved(entity_id=PUMP))
        fake.push(EntityUpdated(entity=replace(fake.entities[BACKLIGHT], platform="light")))
    await hass.async_block_till_done()
    assert "boom" in caplog.text
    # The hub keeps going after the failures.
    fake.push(StateChanged(entity=replace(fake.entities[KITCHEN], state={"on": False})))
    entity_id = registry_id(hass, "switch", KITCHEN)
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None and state.state == STATE_OFF


async def test_platform_change_in_a_snapshot_keeps_the_old_entry(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    _, fake = await setup_integration()
    switch_id = registry_id(hass, "switch", PUMP)
    assert switch_id is not None
    snapshot = snapshot_for("blk_test01")
    next(item for item in snapshot["entities"] if item["id"] == PUMP)["platform"] = "light"
    load_snapshot(fake, snapshot)
    await hass.async_block_till_done()

    assert registry_id(hass, "switch", PUMP) == switch_id
    assert restored(hass, switch_id)
    light_id = registry_id(hass, "light", PUMP)
    assert light_id is not None
    state = hass.states.get(light_id)
    assert state is not None and state.state == STATE_OFF


def controller_registry_id(hass: HomeAssistant, entry: ConfigEntry) -> str:
    return registered_device(hass, entry, "blk_test01").id


async def test_entity_moved_to_another_device_follows_it(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    entry, fake = await setup_integration()
    entity_id = registry_id(hass, "cover", BLIND)
    assert entity_id is not None
    unique_id = er.async_get(hass).async_get(entity_id).unique_id  # type: ignore[union-attr]
    assert hass.states.get(entity_id).attributes[ATTR_FRIENDLY_NAME] == "Kitchen blind"  # type: ignore[union-attr]
    fake.push(EntityUpdated(entity=replace(fake.entities[BLIND], device="blk_test01", name="Kitchen blind")))
    await hass.async_block_till_done()

    registered = er.async_get(hass).async_get(entity_id)
    assert registered is not None
    assert registered.device_id == controller_registry_id(hass, entry)
    assert registered.unique_id == unique_id
    assert registry_id(hass, "cover", BLIND) == entity_id
    state = hass.states.get(entity_id)
    assert state is not None and state.state == "open"
    assert state.attributes[ATTR_FRIENDLY_NAME] == "black Kitchen blind"
    assert registered.original_name == "Kitchen blind"


async def test_emptied_child_device_is_removed_after_the_move(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    entry, fake = await setup_integration()
    assert child_device(hass, entry, BLIND_DEVICE) is not None
    fake.push(EntityUpdated(entity=replace(fake.entities[BLIND], device="blk_test01")))
    await hass.async_block_till_done()

    assert child_device(hass, entry, BLIND_DEVICE) is None
    assert BLIND_DEVICE not in entry.runtime_data.device_ids
    assert BLIND_DEVICE not in entry.runtime_data.areas.state.devices
    assert child_device(hass, entry, KITCHEN_DEVICE) is not None


async def test_child_device_with_another_entity_stays(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    entry, fake = await setup_integration()
    fake.push(EntityUpdated(entity=replace(fake.entities[BACKLIGHT], device="blk_test01")))
    await hass.async_block_till_done()

    kitchen = child_device(hass, entry, KITCHEN_DEVICE)
    assert kitchen is not None and KITCHEN_DEVICE in entry.runtime_data.device_ids
    main = er.async_get(hass).async_get(registry_id(hass, "switch", KITCHEN) or "")
    assert main is not None and main.device_id == kitchen.id
    moved = er.async_get(hass).async_get(registry_id(hass, "switch", BACKLIGHT) or "")
    assert moved is not None and moved.device_id == controller_registry_id(hass, entry)


async def test_disabled_entity_moves_too(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    entry, fake = await setup_integration()
    registry = er.async_get(hass)
    entity_id = registry_id(hass, "cover", BLIND)
    assert entity_id is not None
    registry.async_update_entity(entity_id, disabled_by=er.RegistryEntryDisabler.USER)
    await hass.async_block_till_done()
    fake.push(EntityUpdated(entity=replace(fake.entities[BLIND], device="blk_test01")))
    await hass.async_block_till_done()

    registered = registry.async_get(entity_id)
    assert registered is not None and registered.disabled_by is er.RegistryEntryDisabler.USER
    assert registered.device_id == controller_registry_id(hass, entry)
    assert child_device(hass, entry, BLIND_DEVICE) is None


async def test_move_seen_in_a_snapshot(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    entry, fake = await setup_integration()
    entity_id = registry_id(hass, "cover", BLIND)
    assert entity_id is not None
    snapshot = snapshot_for("blk_test01")
    next(item for item in snapshot["entities"] if item["id"] == BLIND)["device"] = "blk_test01"
    snapshot["devices"] = [item for item in snapshot["devices"] if item["id"] != BLIND_DEVICE]
    load_snapshot(fake, snapshot)
    await hass.async_block_till_done()

    registered = er.async_get(hass).async_get(entity_id)
    assert registered is not None and registered.device_id == controller_registry_id(hass, entry)
    assert child_device(hass, entry, BLIND_DEVICE) is None
    assert BLIND_DEVICE not in entry.runtime_data.device_ids
    state = hass.states.get(entity_id)
    assert state is not None and state.state == "open"


async def test_move_sends_nothing_to_the_controller(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    entry, fake = await setup_integration()
    assert entry.runtime_data.sync_areas
    fake.push(EntityUpdated(entity=replace(fake.entities[BLIND], device="blk_test01")))
    await hass.async_block_till_done(wait_background_tasks=True)

    assert child_device(hass, entry, BLIND_DEVICE) is None
    assert fake.calls == []


async def test_static_removal_when_ready_deletes_the_registry_entry(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    entry, fake = await setup_integration()
    entity_id = registry_id(hass, "switch", PUMP)
    assert entity_id is not None
    fake.push(EntityRemoved(entity_id=PUMP))
    await hass.async_block_till_done()
    assert registry_id(hass, "switch", PUMP) is None
    assert hass.states.get(entity_id) is None
    assert PUMP not in entry.runtime_data.objects


async def test_static_removal_while_not_ready_keeps_the_registry_entry(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    entry, fake = await setup_integration()
    entity_id = registry_id(hass, "switch", PUMP)
    assert entity_id is not None
    fake.ready = False
    fake.push(EntityRemoved(entity_id=PUMP))
    await hass.async_block_till_done()
    assert registry_id(hass, "switch", PUMP) == entity_id
    assert restored(hass, entity_id)
    assert PUMP not in entry.runtime_data.objects


async def test_dynamic_removal_keeps_the_registry_entry(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    entry, fake = await setup_integration()
    entity_id = registry_id(hass, "light", LAMP)
    assert entity_id is not None
    fake.push(EntityRemoved(entity_id=LAMP))
    await hass.async_block_till_done()
    assert registry_id(hass, "light", LAMP) == entity_id
    assert restored(hass, entity_id)
    assert LAMP not in entry.runtime_data.objects


async def test_removal_of_a_disabled_entity(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake = await setup_integration()
    entity_id = registry_id(hass, "switch", PUMP)
    assert entity_id is not None
    er.async_get(hass).async_update_entity(entity_id, disabled_by=er.RegistryEntryDisabler.USER)
    await hass.async_block_till_done()
    fake.push(EntityRemoved(entity_id=PUMP))
    await hass.async_block_till_done()
    assert registry_id(hass, "switch", PUMP) is None


async def test_disabled_entity_is_handed_over_once(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake = await setup_integration()
    entity_id = registry_id(hass, "switch", PUMP)
    assert entity_id is not None
    er.async_get(hass).async_update_entity(entity_id, disabled_by=er.RegistryEntryDisabler.USER)
    await hass.async_block_till_done()

    with objects_made() as made:
        fake.push(SnapshotLoaded())
        fake.push(SnapshotLoaded())
        await hass.async_block_till_done()
    assert made == []


async def test_second_snapshot_while_adding_makes_no_second_object(
    hass: HomeAssistant, setup_integration: SetupIntegration, caplog: pytest.LogCaptureFixture
) -> None:
    _, fake = await setup_integration()
    porch = replace(fake.entities[PUMP], id="boneio_blk_test01_outputout9")
    with objects_made() as made, adding_takes_a_turn():
        # Snapshots come before Home Assistant finished adding the first object.
        fake.push(EntityAdded(entity=porch))
        fake.push(SnapshotLoaded())
        fake.push(SnapshotLoaded())
        await hass.async_block_till_done()
    assert made == [porch.id]
    assert "already" not in caplog.text


async def test_entity_gone_while_adding_does_not_stay(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    entry, fake = await setup_integration()
    porch = replace(fake.entities[PUMP], id="boneio_blk_test01_outputout9")
    with adding_takes_a_turn():
        fake.push(EntityAdded(entity=porch))
        load_snapshot(fake, snapshot_for("blk_test01"))
        await hass.async_block_till_done()
    assert porch.id not in entry.runtime_data.objects
    entity_id = registry_id(hass, "switch", porch.id)
    assert entity_id is not None and restored(hass, entity_id)


async def test_empty_child_device_is_removed(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    entry, fake = await setup_integration()
    assert child_device(hass, entry, BLIND_DEVICE) is not None
    fake.push(EntityRemoved(entity_id=BLIND))
    await hass.async_block_till_done()
    assert child_device(hass, entry, BLIND_DEVICE) is None
    assert BLIND_DEVICE not in entry.runtime_data.device_ids


async def test_child_device_with_entities_left_stays(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    entry, fake = await setup_integration()
    fake.push(EntityRemoved(entity_id=BACKLIGHT))
    await hass.async_block_till_done()
    assert registry_id(hass, "switch", BACKLIGHT) is None
    assert child_device(hass, entry, KITCHEN_DEVICE) is not None


async def test_child_device_with_a_disabled_entity_left_stays(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    entry, fake = await setup_integration()
    backlight = registry_id(hass, "switch", BACKLIGHT)
    assert backlight is not None
    er.async_get(hass).async_update_entity(backlight, disabled_by=er.RegistryEntryDisabler.USER)
    await hass.async_block_till_done()
    fake.push(EntityRemoved(entity_id=KITCHEN))
    await hass.async_block_till_done()
    assert child_device(hass, entry, KITCHEN_DEVICE) is not None


async def test_snapshot_without_static_entities_keeps_registry_entries(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    entry, fake = await setup_integration()
    snapshot = snapshot_for("blk_test01")
    switches = [item["id"] for item in snapshot["entities"] if item["platform"] == "switch"]
    before = {unique_id: registry_id(hass, "switch", unique_id) for unique_id in switches}
    assert fake.ready
    load_snapshot(fake, without(snapshot, *switches))
    await hass.async_block_till_done()

    for unique_id, entity_id in before.items():
        assert entity_id is not None
        assert registry_id(hass, "switch", unique_id) == entity_id
        assert restored(hass, entity_id)
        assert unique_id not in entry.runtime_data.objects
    assert child_device(hass, entry, KITCHEN_DEVICE) is not None


@pytest.mark.parametrize("comes_back", ["snapshot", "entity_added"])
async def test_entity_coming_back_reuses_the_registry_entry(
    hass: HomeAssistant, setup_integration: SetupIntegration, comes_back: str
) -> None:
    _, fake = await setup_integration()
    entity_id = registry_id(hass, "switch", PUMP)
    assert entity_id is not None
    description = fake.entities[PUMP]
    load_snapshot(fake, without(snapshot_for("blk_test01"), PUMP))
    await hass.async_block_till_done()
    assert restored(hass, entity_id)

    if comes_back == "snapshot":
        load_snapshot(fake, snapshot_for("blk_test01"))
    else:
        fake.push(EntityAdded(entity=description))
    await hass.async_block_till_done()
    assert registry_id(hass, "switch", PUMP) == entity_id
    state = hass.states.get(entity_id)
    assert state is not None and state.state == STATE_OFF


async def test_entity_deleted_in_ha_comes_back_when_announced(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    entry, fake = await setup_integration()
    entity_id = registry_id(hass, "switch", PUMP)
    assert entity_id is not None
    er.async_get(hass).async_remove(entity_id)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id) is None
    assert PUMP not in entry.runtime_data.objects

    fake.push(EntityAdded(entity=fake.entities[PUMP]))
    await hass.async_block_till_done()
    entity_id = registry_id(hass, "switch", PUMP)
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None and state.state == STATE_OFF


async def test_renamed_entity_id_keeps_one_object(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    entry, fake = await setup_integration()
    entity_id = registry_id(hass, "switch", PUMP)
    assert entity_id is not None
    er.async_get(hass).async_update_entity(entity_id, new_entity_id="switch.well_pump")
    await hass.async_block_till_done()
    assert PUMP in entry.runtime_data.objects

    with objects_made() as made:
        fake.push(SnapshotLoaded())
        await hass.async_block_till_done()
    assert made == []
    state = hass.states.get("switch.well_pump")
    assert state is not None and state.state == STATE_OFF


async def test_nothing_disappears_while_reconnecting(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    entry, fake = await setup_integration()
    hub = entry.runtime_data
    objects = dict(hub.objects)
    registered = {entity.entity_id for entity in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)}

    fake.push(Disconnected(error=CannotConnect("x"), retrying=True))
    await hass.async_block_till_done()
    assert hub.objects == objects
    current = {entity.entity_id for entity in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)}
    assert current == registered
    pump = registry_id(hass, "switch", PUMP)
    assert pump is not None
    state = hass.states.get(pump)
    assert state is not None and state.state == STATE_UNAVAILABLE

    assert fake.hello is not None
    fake.push(Connected(hello=fake.hello))
    fake.push(SnapshotLoaded())
    await hass.async_block_till_done()
    assert hub.objects == objects
    state = hass.states.get(pump)
    assert state is not None and state.state == STATE_OFF


async def test_device_updated_writes_its_entities(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake = await setup_integration()
    fake.push(DeviceUpdated(device=replace(fake.devices[KITCHEN_DEVICE], name="Hall light")))
    entity_id = registry_id(hass, "switch", KITCHEN)
    assert entity_id is not None
    state = hass.states.get(entity_id)
    # The main entity no longer has its device's name, so it shows its own after the device's.
    assert state is not None and state.attributes[ATTR_FRIENDLY_NAME] == "Hall light Kitchen light"
