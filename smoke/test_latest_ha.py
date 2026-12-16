"""Smoke check for the newest Home Assistant: no test harness, no running Home Assistant.

Run from the repository root: ``PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 pytest smoke -q -c smoke/pytest.ini``.
"""

import importlib
import pkgutil
from types import SimpleNamespace
from typing import Any

import aioboneio
import pytest

import custom_components.boneio as package
from custom_components.boneio.const import DOMAIN
from custom_components.boneio.devices import device_info

CONTROLLER_ID = "blk_test01"


def field(info: Any, name: str) -> Any:
    """A device info field, whether the info is a TypedDict or a dataclass."""
    try:
        return getattr(info, name)
    except AttributeError:
        return info[name]


def device(device_id: str, kind: str, parent: str | None = None, area: str | None = None) -> aioboneio.Device:
    return aioboneio.Device.from_dict(
        {"id": device_id, "name": f"name of {device_id}", "kind": kind, "parent": parent, "area": area}
    )


def test_every_module_imports() -> None:
    names = [m.name for m in pkgutil.walk_packages(package.__path__, f"{package.__name__}.")]
    assert names
    for name in names:
        importlib.import_module(name)


def test_device_info_shapes(caplog: pytest.LogCaptureFixture) -> None:
    controller = device(CONTROLLER_ID, "controller")
    slave = device(f"{CONTROLLER_ID}_can_s1", "via", parent=CONTROLLER_ID)
    output = device(f"{CONTROLLER_ID}_output_out1", "child", parent=CONTROLLER_ID, area="salon")
    hub = SimpleNamespace(
        serial=CONTROLLER_ID,
        entry=SimpleNamespace(data={"host": "blk_test01.local", "port": 8443}),
        client=SimpleNamespace(
            devices={d.id: d for d in (controller, slave, output)},
            areas={"salon": aioboneio.Area(id="salon", name="Salon")},
        ),
        device_ids={CONTROLLER_ID: "registry-controller"},
    )

    infos = [device_info(hub, d) for d in (controller, slave, output)]
    assert field(infos[0], "identifiers") == {(DOMAIN, controller.id)}
    assert field(infos[0], "configuration_url") == "https://blk_test01.local:8443"
    assert field(infos[1], "identifiers") == {(DOMAIN, slave.id)}
    assert field(infos[1], "via_device_id") == "registry-controller"
    assert field(infos[2], "identifiers") == {(DOMAIN, output.id)}
    assert field(infos[2], "parent_device_id") == "registry-controller"
    assert field(infos[2], "suggested_area") == "Salon"
    # Outside a running Home Assistant, mapping-style use of a device info is only logged as a warning.
    assert not [r for r in caplog.records if r.name.startswith("homeassistant")], caplog.text


def test_entities_write_their_state(caplog: pytest.LogCaptureFixture) -> None:
    """What Home Assistant reads to write a state comes from the description and state, with no warning."""
    from homeassistant.components.alarm_control_panel.const import AlarmControlPanelEntityFeature as AlarmFeature
    from homeassistant.components.climate import ClimateEntityFeature
    from homeassistant.components.water_heater import WaterHeaterEntityFeature
    from homeassistant.util.unit_system import METRIC_SYSTEM, US_CUSTOMARY_SYSTEM

    from custom_components.boneio.alarm_control_panel import BoneIOAlarmControlPanel
    from custom_components.boneio.climate import BoneIOClimate
    from custom_components.boneio.water_heater import BoneIOWaterHeater

    thermostat = {"set_mode", "set_temperature"}
    temperatures = {"target_temperature": 21.5, "current_temperature": 19.5}
    descriptions = {
        "climate": {
            "commands": sorted(thermostat),
            "modes": ["off", "heat"],
            "state": {"mode": "heat", **temperatures},
        },
        "water_heater": {
            "commands": sorted(thermostat),
            "modes": ["off", "eco"],
            "state": {"mode": "eco", **temperatures},
        },
        "alarm_control_panel": {
            "supported_features": ["arm_home", "trigger", "unknown"],
            "code_required": True,
            "state": {"state": "armed_home"},
        },
    }
    entities = {
        platform: aioboneio.Entity.from_dict(
            {"id": f"{CONTROLLER_ID}_{platform}", "platform": platform, "device": CONTROLLER_ID, "name": "x", **extra}
        )
        for platform, extra in descriptions.items()
    }
    hub = SimpleNamespace(
        client=SimpleNamespace(
            entities={e.id: e for e in entities.values()}, devices={}, connected=True, permissions={"alarm": True}
        ),
        serial=CONTROLLER_ID,
    )
    made = {
        "climate": BoneIOClimate(hub, entities["climate"]),  # type: ignore[arg-type]
        "water_heater": BoneIOWaterHeater(hub, entities["water_heater"]),  # type: ignore[arg-type]
        "alarm_control_panel": BoneIOAlarmControlPanel(hub, entities["alarm_control_panel"]),  # type: ignore[arg-type]
    }
    for entity in made.values():
        entity.hass = SimpleNamespace(config=SimpleNamespace(units=METRIC_SYSTEM))  # type: ignore[assignment]

    climate = made["climate"]
    assert climate.state == "heat"
    assert climate.state_attributes["current_temperature"] == 19.5
    assert climate.state_attributes["temperature"] == 21.5
    assert climate.capability_attributes["hvac_modes"] == ["off", "heat"]
    assert (
        climate.supported_features
        == ClimateEntityFeature.TARGET_TEMPERATURE | ClimateEntityFeature.TURN_ON | ClimateEntityFeature.TURN_OFF
    )

    heater = made["water_heater"]
    assert heater.state == "eco"
    assert heater.state_attributes["current_temperature"] == 19.5
    assert heater.state_attributes["temperature"] == 21.5
    assert heater.capability_attributes["operation_list"] == ["off", "eco"]
    assert (
        heater.supported_features
        == WaterHeaterEntityFeature.TARGET_TEMPERATURE | WaterHeaterEntityFeature.OPERATION_MODE
    )

    # The controller's unit is Celsius: a Fahrenheit installation sees 19.5 as about 67.
    for entity in (climate, heater):
        entity.hass.config.units = US_CUSTOMARY_SYSTEM
        assert entity.state_attributes["current_temperature"] == pytest.approx(67, abs=1)

    alarm = made["alarm_control_panel"]
    assert alarm.state == "armed_home"
    assert alarm.state_attributes["code_format"] == "text"
    assert alarm.capability_attributes is None or "code_format" not in alarm.capability_attributes
    assert alarm.supported_features == AlarmFeature.ARM_HOME | AlarmFeature.TRIGGER

    assert not [r for r in caplog.records if r.name.startswith("homeassistant")], caplog.text


def test_a_cause_context_applies_to_one_write() -> None:
    """``async_write_ha_state_with`` leans on private parts of ``Entity``: the next state must not keep the context."""
    import asyncio
    import tempfile

    from homeassistant.core import Context, HomeAssistant
    from homeassistant.helpers.entity import EntityPlatformState

    from custom_components.boneio.switch import BoneIOSwitch

    raw = {"id": f"{CONTROLLER_ID}_out1", "platform": "switch", "device": CONTROLLER_ID, "name": "x"}
    description = aioboneio.Entity.from_dict({**raw, "state": {"on": True}})
    hub = SimpleNamespace(
        client=SimpleNamespace(entities={description.id: description}, devices={}, connected=True),
        serial=CONTROLLER_ID,
    )

    async def run() -> tuple[str, str]:
        with tempfile.TemporaryDirectory() as config_dir:
            hass = HomeAssistant(config_dir)
            switch = BoneIOSwitch(hub, description)  # type: ignore[arg-type]
            switch.hass = hass
            switch.entity_id = "switch.out1"
            switch.platform = SimpleNamespace(platform_name=DOMAIN, domain="switch")  # type: ignore[assignment]
            switch._platform_state = EntityPlatformState.ADDED  # a state is only written for an added entity
            cause = Context()
            switch.async_write_ha_state_with(cause)
            first = hass.states.get("switch.out1")
            assert first is not None
            assert first.context.id == cause.id
            hub.client.entities[description.id] = aioboneio.Entity.from_dict({**raw, "state": {"on": False}})
            switch.async_write_ha_state_with(None)
            second = hass.states.get("switch.out1")
            assert second is not None
            await hass.async_stop(force=True)
            return first.context.id, second.context.id

    first, second = asyncio.run(run())
    assert first != second
