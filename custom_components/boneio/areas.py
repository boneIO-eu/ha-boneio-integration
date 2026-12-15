"""Device areas and area names kept agreed between Home Assistant and the controller of each entry."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from datetime import datetime
from enum import Enum, auto
from typing import TYPE_CHECKING, Any, Self

from aioboneio import BoneIOError, CommandError, NotConnected
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.normalized_name_base_registry import normalize_name
from homeassistant.helpers.storage import Store
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN
from .devices import KIND_CHILD

if TYPE_CHECKING:
    from .hub import BoneIOHub

_LOGGER = logging.getLogger(__name__)

AREA_SYNC: HassKey[AreaSync] = HassKey(f"{DOMAIN}_area_sync")

SOURCE_INPUT = "input"
# The sources of the entities whose own child device the controller can move to another area.
MOVABLE_SOURCES = frozenset({"output", "group", "cover", SOURCE_INPUT})

# Entry option: send the areas of this entry's devices set in Home Assistant to its controller (default on).
CONF_SYNC_AREAS = "sync_areas"

# The controller's answers to an area request that are not warned about, or that are waited out.
AREA_NAME_TAKEN = "area_name_taken"
RATE_LIMITED = "rate_limited"
# Seconds to wait after a rate-limited request before the next pass.
RATE_LIMIT_WAIT = 60


class AreaSync:
    """The one listener of the device, entity and area registries for the hubs of every entry.

    It lives in ``hass.data`` while at least one hub is added, and so do its registry listeners. A device's area
    change wakes the hub that registered the device; any change of an area wakes every hub; a name set for a device or its main entity goes to the hub's ``names``. A device gone from the
    registry, however it went, leaves the hub that registered it along with what that hub remembers of its area.
    """

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.hubs: list[BoneIOHub] = []
        self._unlisten: list[Callable[[], None]] = []

    def add_hub(self, hub: BoneIOHub) -> None:
        if not self.hubs:
            self._unlisten = [
                self.hass.bus.async_listen(dr.EVENT_DEVICE_REGISTRY_UPDATED, self._device_changed),
                self.hass.bus.async_listen(ar.EVENT_AREA_REGISTRY_UPDATED, self._area_changed),
                self.hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, self._entity_changed),
            ]
        self.hubs.append(hub)

    def remove_hub(self, hub: BoneIOHub) -> None:
        """Forget ``hub``; with the last one the listener and the entry in ``hass.data`` go too."""
        if hub in self.hubs:
            self.hubs.remove(hub)
        if self.hubs:
            return
        for unlisten in self._unlisten:
            unlisten()
        self._unlisten = []
        if self.hass.data.get(AREA_SYNC) is self:
            del self.hass.data[AREA_SYNC]

    @callback
    def _device_changed(self, event: Event[dr.EventDeviceRegistryUpdatedData]) -> None:
        data = event.data
        if data["action"] == "remove":
            for hub in self.hubs:
                for device_id, registry_id in list(hub.device_ids.items()):
                    if registry_id == data["device_id"]:
                        del hub.device_ids[device_id]
                        hub.areas.forget(device_id)
            return
        if data["action"] != "update":
            return
        for hub in self.hubs:
            if hub.registry_device(data["device_id"]) is not None:
                if "name_by_user" in data["changes"]:
                    hub.names.device_renamed(data["device_id"])
                if "area_id" in data["changes"]:
                    hub.areas.kick()
                return

    @callback
    def _entity_changed(self, event: Event[er.EventEntityRegistryUpdatedData]) -> None:
        if event.data["action"] == "update" and "name" in event.data["changes"]:
            for hub in self.hubs:
                hub.names.entity_renamed(event.data["entity_id"])

    @callback
    def _area_changed(self, event: Event[ar.EventAreaRegistryUpdatedData]) -> None:
        for hub in self.hubs:
            hub.areas.kick()
            hub.areas.send_list()


@callback
def async_get_area_sync(hass: HomeAssistant) -> AreaSync:
    """The ``AreaSync`` in ``hass.data``, made when there is none."""
    if (sync := hass.data.get(AREA_SYNC)) is None:
        sync = hass.data[AREA_SYNC] = AreaSync(hass)
    return sync


class Step(Enum):
    """What to do about one value seen on both sides against the pair remembered for it."""

    NONE = auto()
    ADOPT = auto()
    WRITE_HA = auto()
    SEND = auto()


def step(base: tuple[Any, Any] | None, ha: Any, ctl: Any, *, agree: bool, can_send: bool) -> Step:
    """Compare Home Assistant's value and the controller's with the remembered pair ``base``.

    Nothing remembered, or both sides agreeing, is adopted. Of the two sides only the one that changed is followed;
    when both changed, Home Assistant wins. A change in Home Assistant that cannot be sent is adopted.
    """
    if base is None:
        return Step.ADOPT
    if (ha, ctl) == base:
        return Step.NONE
    if agree:
        return Step.ADOPT
    if ha == base[0]:
        return Step.WRITE_HA
    return Step.SEND if can_send else Step.ADOPT


@dataclass(frozen=True, slots=True)
class DeviceView:
    """A device of the entry: its Home Assistant area id and its controller area id, which is none or a key of
    ``Views.ctl_areas``."""

    id: str
    ha: str | None
    ctl: str | None
    movable: bool
    input: bool
    new: bool


@dataclass(frozen=True, slots=True)
class Views:
    """Both sides now. ``ha_areas`` and ``ctl_areas`` map area ids to names."""

    sync: bool
    ha_areas: Mapping[str, str]
    ctl_areas: Mapping[str, str]
    devices: tuple[DeviceView, ...]


@dataclass(slots=True)
class Link:
    """The Home Assistant area a controller area is, and both names as last agreed."""

    ha: str
    ha_name: str
    name: str


def _optional_str(value: Any) -> str | None:
    if value is None or isinstance(value, str):
        return value
    raise TypeError(value)


def _str(value: Any) -> str:
    if isinstance(value, str):
        return value
    raise TypeError(value)


@dataclass(slots=True)
class AreaState:
    """What an entry remembers: a (Home Assistant area, controller area) pair per device and the links by
    controller area id."""

    devices: dict[str, tuple[str | None, str | None]]
    areas: dict[str, Link]

    def as_dict(self) -> dict[str, Any]:
        return {
            "devices": {device: list(pair) for device, pair in self.devices.items()},
            "areas": {area: asdict(link) for area, link in self.areas.items()},
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> Self:
        """The state ``as_dict`` gave; an empty one for anything else."""
        data = data or {}
        try:
            devices = {device: (_optional_str(ha), _optional_str(ctl)) for device, (ha, ctl) in data["devices"].items()}
            areas = {area: Link(**{k: _str(v) for k, v in link.items()}) for area, link in data["areas"].items()}
        except AttributeError, KeyError, TypeError, ValueError:
            return cls({}, {})
        return cls(devices, areas)


@dataclass(frozen=True, slots=True)
class WriteDevice:
    """Put a device in the Home Assistant area ``area``, or in the one named ``create``, made when missing; neither
    clears it."""

    device: str
    area: str | None
    create: str | None


@dataclass(frozen=True, slots=True)
class RenameHa:
    area: str
    name: str


@dataclass(frozen=True, slots=True)
class MoveHa:
    """Move a device to the Home Assistant area that has the name its old one was to take."""

    device: str
    area: str


@dataclass(frozen=True, slots=True)
class SetArea:
    """``set_area`` for a device; ``sent`` is the id of the Home Assistant area whose name it carries."""

    device: str
    name: str | None
    sent: str | None


@dataclass(frozen=True, slots=True)
class RenameArea:
    """``rename_area`` of the controller area ``area`` from ``name`` to ``new``."""

    area: str
    name: str
    new: str


@dataclass(frozen=True, slots=True)
class Plan:
    writes: tuple[WriteDevice | RenameHa | MoveHa, ...]
    request: SetArea | RenameArea | None


def plan(state: AreaState, views: Views) -> Plan:
    """One pass: links, then area names, then devices.

    The remembered pairs change only by adoption; links are made, dropped and moved here. Every write to Home
    Assistant is for now; of the requests to the controller only the first found is planned, names before devices.
    Without sync no request is planned and no Home Assistant area is renamed.
    """
    links = state.areas
    for area, link in list(links.items()):
        if link.ha not in views.ha_areas or area not in views.ctl_areas:
            del links[area]
    ha_by_name = {normalize_name(name): area for area, name in views.ha_areas.items()}
    for area, name in views.ctl_areas.items():
        if area not in links and (ha := ha_by_name.get(normalize_name(name))) is not None:
            links[area] = Link(ha, views.ha_areas[ha], name)

    writes: list[WriteDevice | RenameHa | MoveHa] = []
    request: SetArea | RenameArea | None = None
    moved: set[str] = set()
    names = dict(views.ha_areas)

    for area, link in list(links.items()):
        ha_name, name = views.ha_areas[link.ha], views.ctl_areas[area]
        match step((link.ha_name, link.name), ha_name, name, agree=ha_name == name, can_send=views.sync):
            case Step.WRITE_HA if views.sync:
                taken = ha_by_name.get(normalize_name(name))
                if taken is None or taken == link.ha:
                    writes.append(RenameHa(link.ha, name))
                    names[link.ha] = name
                    continue
                for device in views.devices:
                    if device.ctl == area and device.ha == link.ha:
                        writes.append(MoveHa(device.id, taken))
                        moved.add(device.id)
                links[area] = Link(taken, views.ha_areas[taken], name)
            case Step.SEND:
                request = request or RenameArea(area, name, ha_name)
            case Step.ADOPT | Step.WRITE_HA:
                link.ha_name, link.name = ha_name, name

    for device in views.devices:
        if device.id in moved:
            continue
        linked = links[device.ctl].ha if device.ctl in links else None
        agree = (device.ha, device.ctl) == (None, None) or (linked is not None and device.ha == linked)
        if device.new:
            state.devices[device.id] = (device.ha, device.ctl)
            result = Step.NONE if device.ctl is None or agree else Step.WRITE_HA
        else:
            can_send = views.sync and device.movable and not (device.input and device.ha is None)
            result = step(state.devices.get(device.id), device.ha, device.ctl, agree=agree, can_send=can_send)
        match result:
            case Step.ADOPT:
                state.devices[device.id] = (device.ha, device.ctl)
            case Step.WRITE_HA:
                create = views.ctl_areas[device.ctl] if device.ctl is not None and linked is None else None
                writes.append(WriteDevice(device.id, linked, create))
            case Step.SEND:
                sent_name = names[device.ha] if device.ha is not None else None
                request = request or SetArea(device.id, sent_name, device.ha)

    return Plan(tuple(writes), request)


def settle(state: AreaState, request: SetArea | RenameArea, views: Views, error: str | None) -> None:
    """Remember the answer to ``request``: what was sent, against what the controller shows now.

    A name another area has already drops the link, and the entry's movable devices in both of its areas forget their
    Home Assistant area, so that they are sent by the new name and join the controller area that has it.
    """
    match request:
        case SetArea(device_id, _, sent):
            for device in views.devices:
                if device.id == device_id:
                    state.devices[device_id] = (sent, device.ctl)
        case RenameArea(area, _, _) if error == "area_name_taken":
            if (link := state.areas.pop(area, None)) is None:
                return
            for device in views.devices:
                if device.movable and device.ctl == area and device.ha == link.ha:
                    state.devices[device.id] = (None, device.ctl)
        case RenameArea(area, _, new):
            if (link := state.areas.get(area)) is not None:
                link.ha_name, link.name = new, views.ctl_areas.get(area, link.name)


def _store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, Any]]:
    return Store(hass, 1, f"{DOMAIN}.areas.{entry_id}")


async def async_remove_area_state(hass: HomeAssistant, entry_id: str) -> None:
    """Delete what the entry ``entry_id`` remembers of its areas."""
    await _store(hass, entry_id).async_remove()


class AreaReconciler:
    """Keeps the areas of an entry's devices and its controller's area names agreed with Home Assistant's.

    Passes run one task at a time while something is marked to reconcile, and only from the moment the controller's
    picture is loaded until the connection is lost. A pass writes to Home Assistant at once and sends at most one
    request; the views are taken again after the answer, and another pass follows. A lost connection stops the
    passes until the next picture; a rate-limited request stops them for ``RATE_LIMIT_WAIT`` seconds. The remembered
    state is saved whenever it changed, and at the latest on ``async_stop``.
    """

    def __init__(self, hub: BoneIOHub) -> None:
        self.hub = hub
        self.state = AreaState({}, {})
        self._store = _store(hub.hass, hub.entry.entry_id)
        # The state as last handed to the store, and whether it may not be written yet.
        self._saved = self.state.as_dict()
        self._unsaved = False
        # Controller device ids registered for the first time and not yet through a pass.
        self._new: set[str] = set()
        # Devices and areas whose refusal by the controller's permissions is already logged.
        self._unpermitted: set[str] = set()
        self._dirty = False
        self._running = False
        self._paused = True
        self._wait: CALLBACK_TYPE | None = None

    async def async_load(self) -> None:
        self.state = AreaState.from_dict(await self._store.async_load())
        self._saved = self.state.as_dict()

    @callback
    def kick(self) -> None:
        """Mark the entry to reconcile, and start the passes unless they run, are paused or wait."""
        self._dirty = True
        if self._running or self._paused or self._wait is not None:
            return
        self._running = True
        entry = self.hub.entry
        entry.async_create_background_task(self.hub.hass, self._async_run(), f"{DOMAIN} areas of {entry.entry_id}")

    def pause(self) -> None:
        """Run no pass until ``resume``: the controller's picture is not loaded."""
        self._paused = True

    def resume(self) -> None:
        """Let passes run again; the next ``kick`` starts them."""
        self._paused = False

    async def async_stop(self) -> None:
        """Run no more passes, and write the state not written yet."""
        self._paused = True
        if self._wait is not None:
            self._wait()
            self._wait = None
        if self._unsaved:
            self._unsaved = False
            await self._store.async_save(self._saved)

    @callback
    def send_list(self) -> None:
        """Tell the controller every area of Home Assistant by name, for its panel to offer for import.

        Not while the entry sends no areas. The client sends nothing to a controller that does not take the list; one
        not connected gets it on the next connection, which sends it again.
        """
        if not self.hub.sync_areas:
            return
        names = [area.name for area in ar.async_get(self.hub.hass).async_list_areas()]
        entry = self.hub.entry
        entry.async_create_background_task(
            self.hub.hass, self._async_send_list(names), f"{DOMAIN} area list of {entry.entry_id}"
        )

    async def _async_send_list(self, names: list[str]) -> None:
        try:
            await self.hub.client.send_areas(names)
        except NotConnected:
            pass
        except BoneIOError as err:
            _LOGGER.debug("%s: the area list was not sent: %s", self.hub.entry.title, err)

    def mark_new(self, device_id: str) -> None:
        self._new.add(device_id)

    def forget(self, device_id: str) -> None:
        """Drop what is remembered of a device gone from the registry."""
        self._new.discard(device_id)
        self.state.devices.pop(device_id, None)
        self._save()

    def differing(self) -> list[str]:
        """The movable devices whose Home Assistant area is not the one linked to their controller area."""
        links = self.state.areas
        return [
            device.id
            for device in self._views().devices
            if device.movable
            and (device.ha, device.ctl) != (None, None)
            and not (device.ctl in links and links[device.ctl].ha == device.ha)
        ]

    async def _async_run(self) -> None:
        try:
            while self._dirty and not self._paused and self._wait is None:
                self._dirty = False
                views = self._views()
                result = plan(self.state, views)
                self._new -= {device.id for device in views.devices}
                self._save()
                for write in result.writes:
                    self._write(write)
                if result.request is not None:
                    await self._async_send(result.request)
        except Exception:
            _LOGGER.exception("%s: an area pass failed", self.hub.entry.title)
        finally:
            self._running = False

    async def _async_send(self, request: SetArea | RenameArea) -> None:
        """Send ``request`` and remember its answer; a lost connection pauses, a rate limit waits."""
        client = self.hub.client
        error: str | None = None
        key, permission, what = (
            (request.device, "areas", "areas")
            if isinstance(request, SetArea)
            else (request.area, "area_names", "area names")
        )
        if not client.permissions.get(permission):
            # Settled as a refusal is: Home Assistant keeps its value, and nothing is sent.
            if key not in self._unpermitted:
                self._unpermitted.add(key)
                _LOGGER.info(
                    "%s does not take %s from Home Assistant; %s stays set here", self.hub.entry.title, what, key
                )
            settle(self.state, request, self._views(), "")
            self._save()
            self._dirty = True
            return
        self._unpermitted.discard(key)
        try:
            match request:
                case SetArea(device, name, _):
                    await client.set_area(device, name)
                case RenameArea(_, name, new):
                    await client.rename_area(name, new)
        except NotConnected:
            self._paused = True
            return
        except BoneIOError as err:
            error = err.code if isinstance(err, CommandError) else ""
            if error == RATE_LIMITED:
                self._wait = async_call_later(self.hub.hass, RATE_LIMIT_WAIT, self._waited)
                return
            if error != AREA_NAME_TAKEN:
                _LOGGER.warning("%s did not take %s: %s", self.hub.entry.title, request, err)
        settle(self.state, request, self._views(), error)
        self._save()
        self._dirty = True

    @callback
    def _waited(self, _now: datetime) -> None:
        self._wait = None
        self.kick()

    def _views(self) -> Views:
        hub = self.hub
        registry = dr.async_get(hub.hass)
        entities = hub.client.entities.values()
        inputs = {entity.device for entity in entities if entity.source == SOURCE_INPUT}
        movable = {entity.device for entity in entities if entity.source in MOVABLE_SOURCES}
        devices = []
        for device_id, registry_id in hub.device_ids.items():
            device = hub.client.devices.get(device_id)
            registered = registry.async_get(registry_id)
            if device is not None and registered is not None:
                devices.append(
                    DeviceView(
                        device_id,
                        registered.area_id,
                        device.area if device.area in hub.client.areas else None,
                        device.kind == KIND_CHILD and device_id in movable,
                        device_id in inputs,
                        device_id in self._new,
                    )
                )
        return Views(
            sync=hub.sync_areas,
            ha_areas={area.id: area.name for area in ar.async_get(hub.hass).async_list_areas()},
            ctl_areas={area.id: area.name for area in hub.client.areas.values()},
            devices=tuple(devices),
        )

    def _write(self, write: WriteDevice | RenameHa | MoveHa) -> None:
        """Make one write of a pass to Home Assistant; a failed one is only logged."""
        areas = ar.async_get(self.hub.hass)
        try:
            match write:
                case RenameHa(area, name):
                    areas.async_update(area, name=name)
                case WriteDevice(device, area, create):
                    self._set_area(device, areas.async_get_or_create(create).id if create is not None else area)
                case MoveHa(device, area):
                    self._set_area(device, area)
        except Exception:
            _LOGGER.exception("Cannot write %s to Home Assistant", write)

    def _set_area(self, device_id: str, area_id: str | None) -> None:
        registry = dr.async_get(self.hub.hass)
        registered = registry.async_get(self.hub.device_ids.get(device_id, ""))
        if isinstance(registered, dr.ChildDeviceEntry):
            registry.async_update_child_device(registered.id, area_id=area_id)
        elif registered is not None:
            registry.async_update_device(registered.id, area_id=area_id)

    def _save(self) -> None:
        if (data := self.state.as_dict()) != self._saved:
            self._saved, self._unsaved = data, True
            self._store.async_delay_save(lambda: data, 1)
