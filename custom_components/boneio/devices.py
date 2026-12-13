"""The controller's devices in Home Assistant's device registry, and the areas they come from."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

import aioboneio
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import callback
from homeassistant.helpers import area_registry as ar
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


def _area_known(hub: BoneIOHub, device: aioboneio.Device) -> bool:
    """Whether ``device`` is in no area or in one the controller has announced already."""
    return device.area is None or device.area in hub.client.areas


def _area_id(hub: BoneIOHub, device: aioboneio.Device) -> str | None:
    """The id of the Home Assistant area for ``device``'s area, creating the area when it is missing."""
    area = hub.client.areas.get(device.area or "")
    return ar.async_get(hub.hass).async_get_or_create(area.name).id if area is not None else None


def _write_area_id(hub: BoneIOHub, registered: dr.AnyDeviceEntry, area_id: str | None) -> None:
    """Set the registered device's area; the write is the hub's own, so it is not sent back to the controller."""
    registry = dr.async_get(hub.hass)
    with hub.area_sync.own_write(hub):
        if isinstance(registered, dr.ChildDeviceEntry):
            registry.async_update_child_device(registered.id, area_id=area_id)
        else:
            registry.async_update_device(registered.id, area_id=area_id)


def _write_area(hub: BoneIOHub, device: aioboneio.Device, registered: dr.AnyDeviceEntry) -> None:
    """Set the registered device's area to the controller's; none clears it (a child then follows its parent)."""
    with hub.area_sync.own_write(hub):
        _write_area_id(hub, registered, _area_id(hub, device))


def _register(hub: BoneIOHub, device: aioboneio.Device) -> dr.AnyDeviceEntry:
    """Register ``device``, or update what is known of it; a new device gets the controller's area written."""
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
    # An area not announced yet is neither written nor seen, so it is written once it is announced.
    if _area_known(hub, device):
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
    """Take a device the controller changed: its name and details always, its area only when it moved.

    A move into an area not announced yet waits for that area. While an area set in Home Assistant is on its way to
    the controller for the device, the controller's area is only noted.
    """
    moved = (
        device.id in hub.device_ids
        and device.area != hub.seen_areas.get(device.id)
        and _area_known(hub, device)
        and not hub.sending_area(device.id)
    )
    try:
        registered = _register(hub, device)
        if moved:
            _write_area(hub, device, registered)
    except Exception:
        _LOGGER.exception("Cannot register the device %s", device.id)


@callback
def async_areas_changed(hub: BoneIOHub) -> None:
    """Move the devices whose area was not announced yet when they were put in it."""
    for device in list(hub.client.devices.values()):
        if device.id in hub.device_ids and device.area != hub.seen_areas.get(device.id):
            async_device_updated(hub, device)


@callback
def async_take_area_renames(hub: BoneIOHub) -> None:
    """Take into Home Assistant the areas the controller renamed since ``hub.area_names`` was last set.

    The Home Assistant area with the old name takes the new one when no other area has it; otherwise this entry's
    devices of that controller area that are in the old Home Assistant area move to the area that has the new name.
    A new name that a rename the hub sent is waiting for is its echo: it takes off the oldest such mark, surrounding
    spaces ignored, and is not taken as a rename. Areas waiting to be sent are rewritten by the
    area listener, and only when Home Assistant's area is renamed.
    Nothing is renamed while ``hub.area_names`` is empty (the first picture), nor with the entry's option off.
    """
    previous, hub.area_names = hub.area_names, {area.id: area.name for area in hub.client.areas.values()}
    echoed = set()
    for area_id, name in hub.area_names.items():
        pending = hub.renames.get(area_id, [])
        mark = next((mark for mark in pending if mark[1].strip() == name.strip()), None)
        if mark is not None and name != previous.get(area_id):
            pending.remove(mark)
            echoed.add(area_id)
    if not hub.sync_areas:
        return
    areas = ar.async_get(hub.hass)
    registry = dr.async_get(hub.hass)
    for area_id, name in hub.area_names.items():
        old = previous.get(area_id)
        if old is None or old == name or area_id in echoed:
            continue
        if (renamed := areas.async_get_area_by_name(old)) is None:
            continue
        try:
            taken = areas.async_get_area_by_name(name)
            if taken is None or taken.id == renamed.id:
                with hub.area_sync.own_write(hub):
                    areas.async_update(renamed.id, name=name)
                continue
            for device in list(hub.client.devices.values()):
                registered = registry.async_get(hub.device_ids.get(device.id, ""))
                if device.area == area_id and registered is not None and registered.area_id == renamed.id:
                    _write_area_id(hub, registered, taken.id)
        except Exception:
            _LOGGER.exception("Cannot rename the area %s to %s", old, name)


@callback
def async_remove_empty_child(hub: BoneIOHub, device_id: str) -> None:
    """Remove the child device ``device_id`` from the registry once no entity in the registry is on it."""
    registry = dr.async_get(hub.hass)
    child = registry.async_get_child_device_by_identifier((DOMAIN, device_id), hub.entry.entry_id)
    if child is None or er.async_entries_for_device(er.async_get(hub.hass), child.id, include_disabled_entities=True):
        return
    registry.async_remove_device(child.id)
    hub.device_ids.pop(device_id, None)
    hub.seen_areas.pop(device_id, None)
