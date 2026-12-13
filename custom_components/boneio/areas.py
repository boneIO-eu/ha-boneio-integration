"""Device areas and area names set in Home Assistant, sent to the controllers of every entry."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING

from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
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
