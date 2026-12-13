"""The controller's devices in Home Assistant's device registry."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

import aioboneio
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import ChildDeviceInfo, DeviceInfo
from yarl import URL

from .const import DOMAIN

if TYPE_CHECKING:
    from .hub import BoneIOHub

_LOGGER = logging.getLogger(__name__)

KIND_CONTROLLER = "controller"
KIND_CHILD = "child"


def _parent_id(hub: BoneIOHub, device: aioboneio.Device) -> str | None:
    """The registry id a device hangs on: its parent's, or the controller's when the parent is not there.

    A child device cannot be the parent of another, so such a parent counts as missing too.
    """
    parent = hub.client.devices.get(device.parent) if device.parent is not None else None
    if parent is not None and parent.kind != KIND_CHILD and (parent_id := hub.device_ids.get(parent.id)):
        return parent_id
    return hub.device_ids.get(hub.serial)


def _device_fields(hub: BoneIOHub, device: aioboneio.Device) -> tuple[dict[str, Any], bool]:
    """The registry fields for ``device`` and whether it is a child device (a parent hangs on it by id)."""
    identifiers = {(DOMAIN, device.id)}
    parent_id = _parent_id(hub, device)
    if device.kind == KIND_CHILD and parent_id is not None:
        fields: dict[str, Any] = {"identifiers": identifiers, "name": device.name, "parent_device_id": parent_id}
        if (area := hub.client.areas.get(device.area or "")) is not None:
            fields["suggested_area"] = area.name
        return fields, True
    fields = {
        "identifiers": identifiers,
        "name": device.name,
        "manufacturer": device.manufacturer,
        "model": device.model,
        "sw_version": device.sw_version,
        "serial_number": device.serial,
    }
    if device.kind == KIND_CONTROLLER:
        fields["manufacturer"] = device.manufacturer or "boneIO"
        data = hub.entry.data
        fields["configuration_url"] = str(
            URL.build(scheme="https", host=data[CONF_HOST].strip("[]"), port=data[CONF_PORT])
        )
    elif parent_id is not None:
        fields["via_device_id"] = parent_id
    return fields, False


def device_info(hub: BoneIOHub, device: aioboneio.Device) -> DeviceInfo | ChildDeviceInfo:
    """What the registry needs to know of ``device``: a child device, or a plain one reached via its parent."""
    fields, is_child = _device_fields(hub, device)
    info: DeviceInfo | ChildDeviceInfo
    if is_child:
        info = ChildDeviceInfo(**fields)  # type: ignore[typeddict-item]  # keys are fixed in _device_fields
    else:
        info = DeviceInfo(**fields)  # type: ignore[typeddict-item]
    return info


def _register(hub: BoneIOHub, device: aioboneio.Device) -> None:
    """Register ``device``, or update what is known of it; a device new to the registry is marked new for areas."""
    registry = dr.async_get(hub.hass)
    entry_id = hub.entry.entry_id
    identifier = (DOMAIN, device.id)
    new = (
        registry.async_get_device_by_identifier(identifier, entry_id) is None
        and registry.async_get_child_device_by_identifier(identifier, entry_id) is None
    )
    fields, is_child = _device_fields(hub, device)
    registered: dr.AnyDeviceEntry
    if is_child:
        registered = registry.async_get_or_create_child(config_entry_id=entry_id, **fields)
    else:
        registered = registry.async_get_or_create(config_entry_id=entry_id, **fields)
    hub.device_ids[device.id] = registered.id
    if new:
        hub.areas.mark_new(device.id)


@callback
def async_register_devices(hub: BoneIOHub) -> None:
    """Register every device the controller reports: it first, then each device after the one it hangs on.

    Then the areas are reconciled.
    """
    devices = hub.client.devices
    done: set[str] = set()

    def register(device: aioboneio.Device) -> None:
        if device.id in done:
            return
        done.add(device.id)
        parent = devices.get(device.parent) if device.parent is not None else None
        if parent is not None and parent.kind != KIND_CHILD:
            register(parent)
        try:
            _register(hub, device)
        except Exception:
            _LOGGER.exception("Cannot register the device %s", device.id)

    for device in sorted(devices.values(), key=lambda device: device.kind != KIND_CONTROLLER):
        register(device)
    hub.areas.kick()


@callback
def async_device_updated(hub: BoneIOHub, device: aioboneio.Device) -> None:
    """Take what the controller changed of a device into its registry entry."""
    try:
        _register(hub, device)
    except Exception:
        _LOGGER.exception("Cannot register the device %s", device.id)


@callback
def async_remove_empty_child(hub: BoneIOHub, device_id: str) -> None:
    """Remove the child device ``device_id`` from the registry once no entity in the registry is on it."""
    registry = dr.async_get(hub.hass)
    child = registry.async_get_child_device_by_identifier((DOMAIN, device_id), hub.entry.entry_id)
    if child is None or er.async_entries_for_device(er.async_get(hub.hass), child.id, include_disabled_entities=True):
        return
    registry.async_remove_device(child.id)
    hub.device_ids.pop(device_id, None)
    hub.areas.forget(device_id)
