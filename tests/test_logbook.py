"""The logbook's words for a cause with no entity."""

from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest
from aioboneio import Cause, EventFired
from homeassistant.components.recorder import Recorder
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.recorder.common import async_wait_recording_done
from pytest_homeassistant_custom_component.typing import WebSocketGenerator

from custom_components.boneio import logbook
from custom_components.boneio.const import DOMAIN, EVENT_CAUSE

from .conftest import SetupIntegration
from .test_causes import HALL, INPUT, PUMP, switched


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(recorder_mock: Recorder, enable_custom_integrations: None) -> None:
    """Start the recorder before Home Assistant, as it must be, then load the integration under test."""


def describer(hass: HomeAssistant) -> Callable[[Any], dict[str, Any]]:
    described: dict[tuple[str, str], Callable[[Any], dict[str, Any]]] = {}
    logbook.async_describe_events(hass, lambda domain, event, describe: described.update({(domain, event): describe}))
    return described[(DOMAIN, EVENT_CAUSE)]


@pytest.mark.parametrize(
    ("cause", "message"),
    [
        ({"kind": "input", "id": "in5", "name": "IN 05", "event_type": "double"}, "input IN 05 (double)"),
        ({"kind": "input", "id": "in5", "event_type": "single"}, "input in5 (single)"),
        ({"kind": "schedule", "id": "s1", "name": "Morning"}, "schedule Morning"),
        ({"kind": "schedule", "id": "s1"}, "schedule s1"),
        ({"kind": "timer"}, "timer"),
        ({"kind": "panel"}, "web panel"),
        ({"kind": "mqtt"}, "MQTT command"),
        ({"kind": "interlock"}, "interlock"),
        ({"kind": "mcp"}, "MCP"),
        ({"kind": "irrigation"}, "irrigation"),
    ],
)
async def test_each_kind_has_its_words(hass: HomeAssistant, cause: dict[str, str], message: str) -> None:
    entry = MockConfigEntry(domain=DOMAIN, title="Kitchen")
    entry.add_to_hass(hass)
    described = describer(hass)(SimpleNamespace(data={"entry_id": entry.entry_id, **cause}))
    assert described == {"name": message, "message": "on Kitchen"}


async def test_a_cause_of_an_entry_gone_goes_by_the_product_name(hass: HomeAssistant) -> None:
    described = describer(hass)(SimpleNamespace(data={"entry_id": "gone", "kind": "timer"}))
    assert described == {"name": "timer", "message": "on boneIO Black"}


@pytest.mark.parametrize(
    ("data", "name"),
    [({}, "unknown cause"), ({"kind": "timer"}, "timer"), ({"entry_id": "gone"}, "unknown cause")],
)
async def test_a_cause_event_from_someone_else_without_the_fields_does_not_raise(
    hass: HomeAssistant, data: dict[str, str], name: str
) -> None:
    described = describer(hass)(SimpleNamespace(data=data))
    assert described == {"name": name, "message": "on boneIO Black"}


async def logbook_entries(hass: HomeAssistant, client: Any, start: Any) -> list[dict[str, Any]]:
    await async_wait_recording_done(hass)
    await client.send_json({"id": 1, "type": "logbook/get_events", "start_time": start.isoformat()})
    response = await client.receive_json()
    assert response["success"], response
    entries: list[dict[str, Any]] = response["result"]
    return entries


async def test_the_logbook_names_the_cause(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    setup_integration: SetupIntegration,
) -> None:
    # The frontend package is not installed here; the logbook only registers its panel with it.
    hass.config.components.add("frontend")
    assert await async_setup_component(hass, "logbook", {})
    _, fake = await setup_integration()
    start = dt_util.utcnow()
    hall = er.async_get(hass).async_get_entity_id("light", DOMAIN, HALL)
    pump = er.async_get(hass).async_get_entity_id("switch", DOMAIN, PUMP)
    button = er.async_get(hass).async_get_entity_id("event", DOMAIN, INPUT)

    fake.push(EventFired(entity_id=INPUT, event_type="single", attributes={}, seq=5))
    fake.push(switched(fake, HALL, True, Cause(kind="input", seq=5, id="in1", event_type="single")))
    fake.push(switched(fake, PUMP, True, Cause(kind="schedule", seq=7, name="Morning")))
    await hass.async_block_till_done()

    entries = await logbook_entries(hass, await hass_ws_client(hass), start)
    by_entity = {entry.get("entity_id"): entry for entry in entries}
    assert by_entity[hall]["context_entity_id"] == button
    assert by_entity[pump]["context_event_type"] == EVENT_CAUSE
    assert by_entity[pump]["context_name"] == "schedule Morning"
    assert by_entity[pump]["context_message"] == "on blk_test01"
