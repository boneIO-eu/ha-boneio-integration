"""Device areas and area names set in Home Assistant, sent to the controllers of every entry."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from enum import Enum, auto
from typing import TYPE_CHECKING, Any, Self

from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.normalized_name_base_registry import normalize_name
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN
from .devices import KIND_CHILD

if TYPE_CHECKING:
    from .hub import BoneIOHub

AREA_SYNC: HassKey[AreaSync] = HassKey(f"{DOMAIN}_area_sync")

SOURCE_INPUT = "input"

# Entry option: send the areas of this entry's devices set in Home Assistant to its controller (default on).
CONF_SYNC_AREAS = "sync_areas"


class AreaSync:
    """Follows the device and area registries for the hubs of every entry and sends what changed to the controllers.

    It lives in ``hass.data`` while at least one hub is added, and so do its registry listeners. A registry write
    made under ``own_write`` is the integration's own: a device's area is then not sent, and an area's new name is
    sent to every hub but the writing one. Registry listeners run inside the write, so the flag covers its event as
    long as the write is not made from inside another event's dispatch, where Home Assistant queues the event for
    later and the flag is already cleared when it is delivered. So the integration writes the registry only from a
    controller's message or from setup, never from a registry listener: the listeners only start requests.
    """

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.hubs: list[BoneIOHub] = []
        # The hub writing the registry now, if any.
        self.writing: BoneIOHub | None = None
        # Home Assistant's area names by area id, as last seen; an area's update event does not hold the old name.
        self.names: dict[str, str] = {area.id: area.name for area in ar.async_get(hass).async_list_areas()}
        self._unlisten: list[Callable[[], None]] = []

    def add_hub(self, hub: BoneIOHub) -> None:
        if not self.hubs:
            self._unlisten = [
                self.hass.bus.async_listen(dr.EVENT_DEVICE_REGISTRY_UPDATED, self._device_changed),
                self.hass.bus.async_listen(ar.EVENT_AREA_REGISTRY_UPDATED, self._area_changed),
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

    @contextmanager
    def own_write(self, hub: BoneIOHub) -> Iterator[None]:
        """Mark the registry writes inside the block as ``hub``'s own."""
        previous, self.writing = self.writing, hub
        try:
            yield
        finally:
            self.writing = previous

    @callback
    def _device_changed(self, event: Event[dr.EventDeviceRegistryUpdatedData]) -> None:
        """Send the new area of a child device whose entry syncs areas; the event holds the old one.

        A cleared area of an input's device stays in Home Assistant only, and drops an area still waiting for it: on
        the controller it would remove the input's own device for good. An input's device is one carrying an entity
        whose source is an input.
        """
        data = event.data
        if data["action"] != "update" or "area_id" not in data["changes"] or self.writing is not None:
            return
        registry_id = data["device_id"]
        for hub in self.hubs:
            if (device := hub.registry_device(registry_id)) is None:
                continue
            registered = dr.async_get(self.hass).async_get(registry_id)
            if hub.sync_areas and device.kind == KIND_CHILD and registered is not None:
                area = ar.async_get(self.hass).async_get_area(registered.area_id) if registered.area_id else None
                if area is not None:
                    hub.async_push_area(device.id, area.name)
                elif any(
                    entity.device == device.id and entity.source == SOURCE_INPUT
                    for entity in hub.client.entities.values()
                ):
                    hub.forget_area(device.id)
                else:
                    hub.async_push_area(device.id, None)
            return

    @callback
    def _area_changed(self, event: Event[ar.EventAreaRegistryUpdatedData]) -> None:
        """Keep ``names``, and send an area's new name to every hub but the writing one whose entry syncs areas.

        Home Assistant fires an update also when the name stayed, so only a name that differs from ``names`` is sent.
        The areas waiting to be sent under the old name take the new one in every hub that syncs areas, the writing
        one too, as the rename may reach the controller before them.
        """
        data = event.data
        if (area_id := data["area_id"]) is None:
            return
        if data["action"] == "remove":
            self.names.pop(area_id, None)
            return
        if (area := ar.async_get(self.hass).async_get_area(area_id)) is None:
            return
        old, self.names[area_id] = self.names.get(area_id), area.name
        if data["action"] != "update" or old is None or old == area.name:
            return
        for hub in self.hubs:
            if hub.sync_areas:
                hub.rename_waiting_areas(old, area.name)
                if hub is not self.writing:
                    hub.async_rename_area(old, area.name)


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
    """A device of the entry: its Home Assistant area id and its controller area id."""

    id: str
    ha: str | None
    ctl: str | None
    child: bool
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
    Without sync no request is planned and a name is never written to Home Assistant. A device in a controller area
    not announced yet waits for a later pass.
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

    for area, link in list(links.items()):
        ha_name, name = views.ha_areas[link.ha], views.ctl_areas[area]
        match step((link.ha_name, link.name), ha_name, name, agree=ha_name == name, can_send=views.sync):
            case Step.WRITE_HA if views.sync:
                taken = ha_by_name.get(normalize_name(name))
                if taken is None or taken == link.ha:
                    writes.append(RenameHa(link.ha, name))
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
        if device.id in moved or (device.ctl is not None and device.ctl not in views.ctl_areas):
            continue
        linked = links[device.ctl].ha if device.ctl in links else None
        agree = (device.ha, device.ctl) == (None, None) or (linked is not None and device.ha == linked)
        if device.new:
            state.devices[device.id] = (device.ha, device.ctl)
            result = Step.NONE if device.ctl is None or agree else Step.WRITE_HA
        else:
            can_send = views.sync and device.child and not (device.input and device.ha is None)
            result = step(state.devices.get(device.id), device.ha, device.ctl, agree=agree, can_send=can_send)
        match result:
            case Step.ADOPT:
                state.devices[device.id] = (device.ha, device.ctl)
            case Step.WRITE_HA:
                create = views.ctl_areas[device.ctl] if device.ctl is not None and linked is None else None
                writes.append(WriteDevice(device.id, linked, create))
            case Step.SEND:
                sent_name = views.ha_areas[device.ha] if device.ha is not None else None
                request = request or SetArea(device.id, sent_name, device.ha)

    return Plan(tuple(writes), request)


def settle(state: AreaState, request: SetArea | RenameArea, views: Views, error: str | None) -> None:
    """Remember the answer to ``request``: what was sent, against what the controller shows now.

    A name another area has already drops the link, and the entry's child devices in both of its areas forget their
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
                if device.child and device.ctl == area and device.ha == link.ha:
                    state.devices[device.id] = (None, device.ctl)
        case RenameArea(area, _, new):
            if (link := state.areas.get(area)) is not None:
                link.ha_name, link.name = new, views.ctl_areas.get(area, link.name)
