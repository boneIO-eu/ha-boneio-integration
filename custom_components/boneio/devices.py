"""The controller's devices in Home Assistant's device registry, and the areas they come from."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import aioboneio
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import callback
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import ChildDeviceInfo, DeviceInfo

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


def device_info(hub: BoneIOHub, device: aioboneio.Device) -> DeviceInfo | ChildDeviceInfo:
    """What the registry needs to know of ``device``: a child device, or a plain one reached via its parent."""
    identifiers = {(DOMAIN, device.id)}
    parent_id = _parent_id(hub, device)
    if device.kind == KIND_CHILD and parent_id is not None:
        child = ChildDeviceInfo(identifiers=identifiers, name=device.name, parent_device_id=parent_id)
        if (area := hub.client.areas.get(device.area or "")) is not None:
            child["suggested_area"] = area.name
        return child
    info = DeviceInfo(
        identifiers=identifiers,
        name=device.name,
        manufacturer=device.manufacturer,
        model=device.model,
        sw_version=device.sw_version,
        serial_number=device.serial,
    )
    if device.kind == KIND_CONTROLLER:
        info["manufacturer"] = device.manufacturer or "boneIO"
        data = hub.entry.data
        info["configuration_url"] = f"https://{data[CONF_HOST]}:{data[CONF_PORT]}"
    elif parent_id is not None:
        info["via_device_id"] = parent_id
    return info


def _area_id(hub: BoneIOHub, device: aioboneio.Device) -> str | None:
    """The id of the Home Assistant area for ``device``'s area, creating the area when it is missing."""
    area = hub.client.areas.get(device.area or "")
    return ar.async_get(hub.hass).async_get_or_create(area.name).id if area is not None else None


def _write_area(hub: BoneIOHub, device: aioboneio.Device, registered: dr.AnyDeviceEntry) -> None:
    """Set the registered device's area to the controller's; none clears it (a child then follows its parent)."""
    registry = dr.async_get(hub.hass)
    area_id = _area_id(hub, device)
    if isinstance(registered, dr.ChildDeviceEntry):
        registry.async_update_child_device(registered.id, area_id=area_id)
    else:
        registry.async_update_device(registered.id, area_id=area_id)


def _register(hub: BoneIOHub, device: aioboneio.Device) -> dr.AnyDeviceEntry:
    """Register ``device``, or update what is known of it; a new device gets the controller's area written."""
    registry = dr.async_get(hub.hass)
    entry_id = hub.entry.entry_id
    identifier = (DOMAIN, device.id)
    new = (
        registry.async_get_device_by_identifier(identifier, entry_id) is None
        and registry.async_get_child_device_by_identifier(identifier, entry_id) is None
    )
    info = device_info(hub, device)
    registered: dr.AnyDeviceEntry
    if "parent_device_id" in info:
        registered = registry.async_get_or_create_child(config_entry_id=entry_id, **info)
    else:
        registered = registry.async_get_or_create(config_entry_id=entry_id, **info)
    hub.device_ids[device.id] = registered.id
    if new and device.area is not None:
        _write_area(hub, device, registered)
    hub.seen_areas[device.id] = device.area
    return registered


@callback
def async_register_devices(hub: BoneIOHub) -> None:
    """Register every device the controller reports: it first, then each device after the one it hangs on.

    Areas are written only for devices this entry registers for the first time.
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


@callback
def async_device_updated(hub: BoneIOHub, device: aioboneio.Device) -> None:
    """Take a device the controller changed: its name and details always, its area only when it moved."""
    moved = device.id in hub.device_ids and device.area != hub.seen_areas.get(device.id)
    try:
        registered = _register(hub, device)
        if moved:
            _write_area(hub, device, registered)
    except Exception:
        _LOGGER.exception("Cannot register the device %s", device.id)
