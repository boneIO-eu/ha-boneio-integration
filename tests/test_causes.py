"""What switched an entity: contexts shared by one cause, and the event that stands for a cause with no entity."""

from dataclasses import replace

from aioboneio import Cause, Disconnected, EventFired, SnapshotLoaded, StateChanged
from homeassistant.const import EVENT_STATE_CHANGED, STATE_UNAVAILABLE
from homeassistant.core import Context, HomeAssistant, State
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockUser, async_capture_events

from custom_components.boneio.causes import KEEP, Causes
from custom_components.boneio.const import DOMAIN, EVENT_CAUSE

from .conftest import FakeClient, SetupIntegration

INPUT = "boneio_blk_test01_eventin1"  # single, double, long
HALL = "boneio_blk_test01_lightled2"  # off
PUMP = "boneio_blk_test01_outputout2"  # off
COVER = "boneio_blk_test01_coverc2"  # open at 40


def entity_id(hass: HomeAssistant, domain: str, unique_id: str) -> str:
    found = er.async_get(hass).async_get_entity_id(domain, DOMAIN, unique_id)
    assert found is not None
    return found


def state(hass: HomeAssistant, domain: str, unique_id: str) -> State:
    found = hass.states.get(entity_id(hass, domain, unique_id))
    assert found is not None
    return found


def switched(fake: FakeClient, unique_id: str, on: bool, cause: Cause | None = None) -> StateChanged:
    return StateChanged(entity=replace(fake.entities[unique_id], state={"on": on}), cause=cause)


async def test_press_and_what_it_switched_share_one_context(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    _, fake = await setup_integration()
    changes = async_capture_events(hass, EVENT_STATE_CHANGED)
    causes = async_capture_events(hass, EVENT_CAUSE)
    fake.push(EventFired(entity_id=INPUT, event_type="single", attributes={}, seq=5))
    fake.push(switched(fake, HALL, True, Cause(kind="input", seq=5, id="in1", event_type="single")))
    await hass.async_block_till_done()
    assert [change.data["entity_id"] for change in changes] == [
        entity_id(hass, "event", INPUT),
        entity_id(hass, "light", HALL),
    ]
    assert state(hass, "event", INPUT).context.id == state(hass, "light", HALL).context.id
    assert causes == []


async def test_a_cause_with_no_entity_is_one_event_for_all_its_states(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    entry, fake = await setup_integration()
    causes = async_capture_events(hass, EVENT_CAUSE)
    morning = Cause(kind="schedule", seq=7, name="Morning")
    fake.push(switched(fake, HALL, True, morning))
    fake.push(switched(fake, PUMP, True, morning))
    await hass.async_block_till_done()
    assert [event.data for event in causes] == [{"entry_id": entry.entry_id, "kind": "schedule", "name": "Morning"}]
    assert state(hass, "light", HALL).context.id == causes[0].context.id
    assert state(hass, "switch", PUMP).context.id == causes[0].context.id


async def test_a_press_with_no_event_entity_is_described_by_an_event(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    entry, fake = await setup_integration()
    causes = async_capture_events(hass, EVENT_CAUSE)
    fake.push(switched(fake, HALL, True, Cause(kind="input", seq=9, id="in5", name="IN 05", event_type="double")))
    await hass.async_block_till_done()
    assert [event.data for event in causes] == [
        {"entry_id": entry.entry_id, "kind": "input", "id": "in5", "name": "IN 05", "event_type": "double"}
    ]
    assert state(hass, "light", HALL).context.id == causes[0].context.id


async def test_event_reports_of_one_hold_with_the_same_number_share_a_context_and_fire_no_second_cause(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    _, fake = await setup_integration()
    causes = async_capture_events(hass, EVENT_CAUSE)
    fake.push(EventFired(entity_id=INPUT, event_type="long", attributes={}, seq=8))
    await hass.async_block_till_done()
    first = state(hass, "event", INPUT).context.id
    fake.push(EventFired(entity_id=INPUT, event_type="long", attributes={}, seq=8))
    await hass.async_block_till_done()
    assert state(hass, "event", INPUT).context.id == first
    assert causes == []
    fake.push(EventFired(entity_id="boneio_blk_test01_eventgone", event_type="long", attributes={}, seq=8))
    await hass.async_block_till_done()
    assert causes == []


async def test_a_command_from_home_assistant_keeps_its_context(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    _, fake = await setup_integration()
    causes = async_capture_events(hass, EVENT_CAUSE)
    call = Context()
    await hass.services.async_call(
        "light", "turn_on", {"entity_id": entity_id(hass, "light", HALL)}, blocking=True, context=call
    )
    fake.push(switched(fake, HALL, True, Cause(kind="api", seq=11)))
    await hass.async_block_till_done()
    assert state(hass, "light", HALL).context.id == call.id
    assert causes == []


async def test_another_cause_right_after_a_command_from_home_assistant_is_not_given_its_context(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    _, fake = await setup_integration()
    causes = async_capture_events(hass, EVENT_CAUSE)
    call = Context()
    await hass.services.async_call(
        "light", "turn_on", {"entity_id": entity_id(hass, "light", HALL)}, blocking=True, context=call
    )
    fake.push(switched(fake, HALL, True, Cause(kind="panel", seq=12)))
    await hass.async_block_till_done()
    assert state(hass, "light", HALL).context.id != call.id
    assert [event.data["kind"] for event in causes] == ["panel"]
    assert state(hass, "light", HALL).context.id == causes[0].context.id


async def test_a_state_with_no_cause_leaves_the_context_to_home_assistant(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    _, fake = await setup_integration()
    causes = async_capture_events(hass, EVENT_CAUSE)
    call = Context()
    await hass.services.async_call(
        "light", "turn_on", {"entity_id": entity_id(hass, "light", HALL)}, blocking=True, context=call
    )
    fake.push(switched(fake, HALL, True))
    await hass.async_block_till_done()
    assert state(hass, "light", HALL).context.id == call.id
    fake.push(switched(fake, PUMP, True))
    await hass.async_block_till_done()
    assert state(hass, "switch", PUMP).context.id not in (call.id, state(hass, "light", HALL).context.id)
    assert causes == []


async def test_a_snapshot_starts_the_numbers_again(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake = await setup_integration()
    causes = async_capture_events(hass, EVENT_CAUSE)
    fake.push(switched(fake, HALL, True, Cause(kind="timer", seq=7)))
    await hass.async_block_till_done()
    first = state(hass, "light", HALL).context.id
    fake.push(SnapshotLoaded())
    fake.push(switched(fake, HALL, False, Cause(kind="timer", seq=7)))
    await hass.async_block_till_done()
    assert state(hass, "light", HALL).context.id != first
    assert len(causes) == 2
    assert state(hass, "light", HALL).context.id == causes[1].context.id


async def test_only_the_latest_numbers_keep_their_context(hass: HomeAssistant) -> None:
    causes = Causes(hass, "entry")
    fired = async_capture_events(hass, EVENT_CAUSE)
    contexts = []
    for seq in range(1, KEEP + 2):
        contexts.append(causes.context(seq))
        causes.describe(seq)
    assert causes.context(2) is contexts[1]
    assert causes.context(1) is not contexts[0]
    # The number came back as new, so nothing describes it yet.
    causes.for_state(Cause(kind="timer", seq=1))
    await hass.async_block_till_done()
    assert len(fired) == 1


async def test_a_press_on_a_disabled_event_entity_is_described_by_an_event(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    _, fake = await setup_integration()
    er.async_get(hass).async_update_entity(entity_id(hass, "event", INPUT), disabled_by=er.RegistryEntryDisabler.USER)
    await hass.async_block_till_done()
    causes = async_capture_events(hass, EVENT_CAUSE)
    fake.push(EventFired(entity_id=INPUT, event_type="single", attributes={}, seq=13))
    fake.push(switched(fake, HALL, True, Cause(kind="input", seq=13, id="in1", event_type="single")))
    await hass.async_block_till_done()
    assert [event.data["kind"] for event in causes] == ["input"]
    assert state(hass, "light", HALL).context.id == causes[0].context.id


async def test_a_state_nobody_sees_describes_nothing(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake = await setup_integration()
    er.async_get(hass).async_update_entity(entity_id(hass, "switch", PUMP), disabled_by=er.RegistryEntryDisabler.USER)
    await hass.async_block_till_done()
    causes = async_capture_events(hass, EVENT_CAUSE)
    morning = Cause(kind="schedule", seq=20, name="Morning")
    fake.push(switched(fake, PUMP, True, morning))
    await hass.async_block_till_done()
    assert causes == []
    fake.push(switched(fake, HALL, True, morning))
    await hass.async_block_till_done()
    assert len(causes) == 1
    assert state(hass, "light", HALL).context.id == causes[0].context.id


async def test_a_state_with_no_cause_right_after_a_caused_one_does_not_carry_the_cause(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    _, fake = await setup_integration()
    fake.push(switched(fake, HALL, True, Cause(kind="timer", seq=30)))
    await hass.async_block_till_done()
    caused = state(hass, "light", HALL).context
    fake.push(switched(fake, HALL, False))
    await hass.async_block_till_done()
    after = state(hass, "light", HALL).context
    assert after.id != caused.id
    assert after.parent_id != caused.id


async def test_an_event_with_no_number_after_a_numbered_one_gets_its_own_context(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    _, fake = await setup_integration()
    fake.push(EventFired(entity_id=INPUT, event_type="single", attributes={}, seq=31))
    await hass.async_block_till_done()
    pressed = state(hass, "event", INPUT).context.id
    fake.push(EventFired(entity_id=INPUT, event_type="double", attributes={}))
    await hass.async_block_till_done()
    assert state(hass, "event", INPUT).context.id != pressed


async def test_unavailable_right_after_a_caused_state_does_not_carry_the_cause(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    _, fake = await setup_integration()
    fake.push(switched(fake, HALL, True, Cause(kind="timer", seq=32)))
    await hass.async_block_till_done()
    caused = state(hass, "light", HALL).context.id
    fake.push(Disconnected(error=None, retrying=True))
    await hass.async_block_till_done()
    assert state(hass, "light", HALL).state == STATE_UNAVAILABLE
    assert state(hass, "light", HALL).context.id != caused


async def test_the_context_of_a_command_from_home_assistant_outlives_a_cause_in_between(
    hass: HomeAssistant, setup_integration: SetupIntegration, hass_admin_user: MockUser
) -> None:
    _, fake = await setup_integration()
    call = Context(user_id=hass_admin_user.id)
    await hass.services.async_call(
        "light", "turn_on", {"entity_id": entity_id(hass, "light", HALL)}, blocking=True, context=call
    )
    fake.push(switched(fake, HALL, True, Cause(kind="input", seq=33, id="in1", event_type="single")))
    await hass.async_block_till_done()
    assert state(hass, "light", HALL).context.id != call.id
    fake.push(switched(fake, HALL, False, Cause(kind="api", seq=34)))
    await hass.async_block_till_done()
    assert state(hass, "light", HALL).context.id == call.id
    assert state(hass, "light", HALL).context.user_id == hass_admin_user.id


async def test_every_state_of_one_cover_movement_shares_its_cause(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    _, fake = await setup_integration()
    causes = async_capture_events(hass, EVENT_CAUSE)
    move = Cause(kind="panel", seq=40)
    contexts = []
    for position in (40, 30, 20):
        cover = replace(fake.entities[COVER], state={"state": "closing", "position": position, "tilt": 70})
        fake.push(StateChanged(entity=cover, cause=move))
        await hass.async_block_till_done()
        contexts.append(state(hass, "cover", COVER).context.id)
    assert len(causes) == 1
    assert contexts == [causes[0].context.id] * 3
