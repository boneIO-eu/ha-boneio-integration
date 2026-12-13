"""The sensor platform."""

from dataclasses import replace

from aioboneio import StateChanged
from homeassistant.const import ATTR_DEVICE_CLASS, ATTR_UNIT_OF_MEASUREMENT, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er

from custom_components.boneio.const import DOMAIN

from .conftest import SetupIntegration, snapshot_for

CPU = "boneio_blk_test01_cpu_usage"  # 12.5 %, a measurement, diagnostic
TEMP = "boneio_blk_test01_sensortemp"  # 21.5 °C with attributes
STATUS = "boneio_blk_test01_sensorstatus"  # text, classes from a newer controller
VOLTAGE = "boneio_blk_test01_sensorvoltage"  # text in a sensor with a unit
LEVEL = "boneio_blk_test01_sensorlevel"  # a number written as text, in a sensor with a unit
BOOT = "boneio_blk_test01_sensorboot"  # a timestamp
EMPTY = "boneio_blk_test01_sensorempty"  # null


def get(hass: HomeAssistant, unique_id: str) -> State:
    entity_id = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, unique_id)
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    return state


async def test_states(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake = await setup_integration()
    assert get(hass, CPU).state == "12.5"
    assert get(hass, CPU).attributes[ATTR_UNIT_OF_MEASUREMENT] == "%"
    assert get(hass, EMPTY).state == STATE_UNKNOWN
    fake.push(StateChanged(entity=replace(fake.entities[CPU], state={"value": 30})))
    assert get(hass, CPU).state == "30"


async def test_unknown_classes_read_as_none(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    await setup_integration()
    state = get(hass, STATUS)
    assert state.state == "all good"
    assert ATTR_DEVICE_CLASS not in state.attributes
    assert "state_class" not in state.attributes


async def test_attributes_are_exposed(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    await setup_integration()
    state = get(hass, TEMP)
    assert state.state == "21.5"
    assert state.attributes["address"] == "28-0123"
    assert state.attributes[ATTR_DEVICE_CLASS] == "temperature"


async def test_text_in_a_numeric_sensor_reads_unknown(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake = await setup_integration()
    assert get(hass, VOLTAGE).state == STATE_UNKNOWN
    assert get(hass, LEVEL).state == "42.0"
    for text in ("nan", "inf"):
        fake.push(StateChanged(entity=replace(fake.entities[VOLTAGE], state={"value": text})))
        assert get(hass, VOLTAGE).state == STATE_UNKNOWN


async def test_timestamp_sensor(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake = await setup_integration()
    assert get(hass, BOOT).state == "2026-12-01T10:00:00+00:00"
    for bad in ("yesterday", "2026-12-01T10:00:00", 5):
        fake.push(StateChanged(entity=replace(fake.entities[BOOT], state={"value": bad})))
        assert get(hass, BOOT).state == STATE_UNKNOWN


async def test_uptime_sensor(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    """Uptime is a point in time to Home Assistant, as a timestamp is."""
    _, fake = await setup_integration()
    for value in (5, "5 days", "2026-12-01T10:00:00"):
        fake.push(StateChanged(entity=replace(fake.entities[BOOT], device_class="uptime", state={"value": value})))
        assert get(hass, BOOT).state == STATE_UNKNOWN
    fake.push(
        StateChanged(
            entity=replace(fake.entities[BOOT], device_class="uptime", state={"value": "2026-12-01T10:00:00+00:00"})
        )
    )
    assert get(hass, BOOT).state == "2026-12-01T10:00:00+00:00"


async def test_angle_state_class_needs_degrees(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake = await setup_integration()
    angle = replace(fake.entities[CPU], state_class="measurement_angle", unit="deg", state={"value": 90})
    fake.push(StateChanged(entity=angle))
    state = get(hass, CPU)
    assert state.state == "90"
    assert "state_class" not in state.attributes
    fake.push(StateChanged(entity=replace(angle, unit="°")))
    assert get(hass, CPU).attributes["state_class"] == "measurement_angle"


async def test_huge_number_reads_unknown(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake = await setup_integration()
    fake.push(StateChanged(entity=replace(fake.entities[CPU], state={"value": 10**400})))
    assert get(hass, CPU).state == STATE_UNKNOWN


async def test_config_category_is_dropped(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    snapshot = snapshot_for("blk_test01")
    for item in snapshot["entities"]:
        if item["id"] == CPU:
            item["entity_category"] = "config"
    await setup_integration(snapshot)
    entity = er.async_get(hass).async_get(er.async_get(hass).async_get_entity_id("sensor", DOMAIN, CPU) or "")
    assert entity is not None and entity.entity_category is None
    assert hass.states.get(entity.entity_id) is not None
