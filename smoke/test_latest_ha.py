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
