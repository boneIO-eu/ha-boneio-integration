"""The issues in Repairs while a controller's supply is too low or it overheats."""

from dataclasses import replace
from typing import Any

import pytest
from aioboneio import ControllerReady, Disconnected, Entity, EntityAdded, EntityRemoved, SnapshotLoaded, StateChanged
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from custom_components.boneio.const import DOMAIN

from .conftest import FakeClient, SetupIntegration, snapshot_for

SERIAL = "blk_test01"
ALARMS = ["supply_alert", "overheat_alert"]


def alert(alarm: str, state: dict[str, Any] | None, serial: str = SERIAL, **fields: Any) -> dict[str, Any]:
    """The alarm's entity as the controller sends it."""
    return {
        "id": f"boneio_{serial}_update{alarm}",
        "config_id": alarm,
        "platform": "binary_sensor",
        "device": serial,
        "name": alarm,
        "source": "system",
        "dynamic": False,
        "area": None,
        "commands": [],
        "device_class": "problem",
        "entity_category": "diagnostic",
        "state": state,
        "available": True,
        **fields,
    }


def with_alerts(*alerts: dict[str, Any], serial: str = SERIAL) -> dict[str, Any]:
    snapshot = snapshot_for(serial)
    snapshot["entities"] += alerts
    return snapshot


def raised(hass: HomeAssistant) -> dict[str, ir.IssueEntry]:
    """The active issues of the controllers' alarms, by issue id."""
    return {
        issue_id: issue
        for (domain, issue_id), issue in ir.async_get(hass).issues.items()
        if domain == DOMAIN and issue.active and issue_id.startswith(tuple(ALARMS))
    }


def turn(fake: FakeClient, alarm: str, state: dict[str, Any] | None, **fields: Any) -> None:
    entity = fake.entities[f"boneio_{SERIAL}_update{alarm}"]
    fake.push(StateChanged(entity=replace(entity, state=state, **fields)))


@pytest.mark.parametrize("alarm", ALARMS)
async def test_the_issue_stands_while_the_alarm_is_on(
    hass: HomeAssistant, setup_integration: SetupIntegration, alarm: str
) -> None:
    entry, fake = await setup_integration(with_alerts(*(alert(a, {"on": False}) for a in ALARMS)))
    assert raised(hass) == {}
    turn(fake, alarm, {"on": True})
    issues = raised(hass)
    assert list(issues) == [f"{alarm}_{entry.entry_id}"]
    issue = issues[f"{alarm}_{entry.entry_id}"]
    assert not issue.is_fixable
    assert issue.translation_key == alarm
    assert issue.translation_placeholders == {"name": SERIAL}
    turn(fake, alarm, {"on": False})
    assert raised(hass) == {}


async def test_an_alarm_already_on_at_the_start_and_each_controller_with_its_own(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    first, _ = await setup_integration(with_alerts(*(alert(a, {"on": True}) for a in ALARMS)))
    second, _ = await setup_integration(
        with_alerts(alert("supply_alert", {"on": True}, "blk_test02"), serial="blk_test02"), serial="blk_test02"
    )
    assert set(raised(hass)) == {
        f"supply_alert_{first.entry_id}",
        f"overheat_alert_{first.entry_id}",
        f"supply_alert_{second.entry_id}",
    }


@pytest.mark.parametrize(
    ("state", "available"),
    [(None, True), ({}, True), ({"on": None}, True), ({"on": "yes"}, True), ({"on": True}, False)],
)
async def test_a_state_not_known_raises_nothing_and_ends_nothing(
    hass: HomeAssistant, setup_integration: SetupIntegration, state: dict[str, Any] | None, available: bool
) -> None:
    _, fake = await setup_integration(with_alerts(alert("supply_alert", state, available=available)))
    assert raised(hass) == {}
    turn(fake, "supply_alert", {"on": True}, available=True)
    turn(fake, "supply_alert", state, available=available)
    assert len(raised(hass)) == 1


async def test_a_lost_connection_keeps_the_issue_and_what_the_person_ignored(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    entry, fake = await setup_integration(with_alerts(alert("supply_alert", {"on": True})))
    issue_id = f"supply_alert_{entry.entry_id}"
    ir.async_ignore_issue(hass, DOMAIN, issue_id, True)
    fake.push(Disconnected(error=None, retrying=True))
    assert issue_id in raised(hass)
    fake.push(SnapshotLoaded())
    turn(fake, "supply_alert", {"on": True, "attributes": {"voltage": 18.1}})
    assert raised(hass)[issue_id].dismissed_version is not None


async def test_a_renamed_entry_is_named_so_at_once(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    entry, _ = await setup_integration(with_alerts(alert("supply_alert", {"on": True}), alert("overheat_alert", None)))
    hass.config_entries.async_update_entry(entry, title="Boiler room")
    await hass.async_block_till_done()
    assert [issue.translation_placeholders for issue in raised(hass).values()] == [{"name": "Boiler room"}]
    assert await hass.config_entries.async_unload(entry.entry_id)
    hass.config_entries.async_update_entry(entry, title="Cellar")
    await hass.async_block_till_done()
    assert raised(hass) == {}


async def test_it_goes_with_the_entity(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake = await setup_integration(with_alerts(*(alert(a, {"on": True}) for a in ALARMS)))
    fake.push(EntityRemoved(entity_id=f"boneio_{SERIAL}_updatesupply_alert"))
    await hass.async_block_till_done()
    assert [issue.translation_key for issue in raised(hass).values()] == ["overheat_alert"]
    # A controller that has just started has not told everything yet.
    fake.load(snapshot_for(SERIAL))
    fake.ready = False
    fake.push(SnapshotLoaded())
    await hass.async_block_till_done()
    assert len(raised(hass)) == 1
    fake.push(ControllerReady())
    await hass.async_block_till_done()
    assert raised(hass) == {}
    fake.push(EntityAdded(entity=Entity.from_dict(alert("supply_alert", {"on": True}))))
    await hass.async_block_till_done()
    assert len(raised(hass)) == 1


async def test_it_goes_when_the_entry_is_unloaded(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    entry, _ = await setup_integration(with_alerts(*(alert(a, {"on": True}) for a in ALARMS)))
    assert len(raised(hass)) == 2
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert raised(hass) == {}


async def test_home_assistant_stopping_forgets_no_issue(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    await setup_integration(with_alerts(alert("supply_alert", {"on": True})))
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    assert len(raised(hass)) == 1


async def test_an_input_named_like_the_alarm_is_none(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    named = alert("supply_alert", {"on": True})
    await setup_integration(
        with_alerts(
            {**named, "id": f"boneio_{SERIAL}_binary_sensorsupply_alert", "source": "input"},
            {**named, "id": f"boneio_{SERIAL}_binary_sensormy_updatesupply_alert", "source": "input"},
        )
    )
    assert raised(hass) == {}
