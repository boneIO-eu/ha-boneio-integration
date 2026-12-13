"""Device areas set in Home Assistant, sent to the controllers of every entry."""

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
    """Follows the device registry for the hubs of every entry and sends an area changed there to its controller.

    It lives in ``hass.data`` while at least one hub is added, and so does its registry listener. A registry write
    made under ``own_write`` is the integration's own and is not sent. Registry listeners run inside the write, so
    the flag covers its event as long as the write is not made from inside another event's dispatch, where Home
    Assistant queues the event for later.
    """

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.hubs: list[BoneIOHub] = []
        # The hub writing the registry now, if any.
        self.writing: BoneIOHub | None = None
        self._unlisten: Callable[[], None] | None = None

    def add_hub(self, hub: BoneIOHub) -> None:
        if not self.hubs:
            self._unlisten = self.hass.bus.async_listen(dr.EVENT_DEVICE_REGISTRY_UPDATED, self._device_changed)
        self.hubs.append(hub)

    def remove_hub(self, hub: BoneIOHub) -> None:
        """Forget ``hub``; with the last one the listener and the entry in ``hass.data`` go too."""
        if hub in self.hubs:
            self.hubs.remove(hub)
        if self.hubs:
            return
        if self._unlisten is not None:
            self._unlisten()
            self._unlisten = None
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

        A cleared area of an input's device stays in Home Assistant only: on the controller it would remove the
        input's own device for good. An input's device is one carrying an entity whose source is an input.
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
                elif not any(
                    entity.device == device.id and entity.source == SOURCE_INPUT
                    for entity in hub.client.entities.values()
                ):
                    hub.async_push_area(device.id, None)
            return


@callback
def async_get_area_sync(hass: HomeAssistant) -> AreaSync:
    """The ``AreaSync`` in ``hass.data``, made when there is none."""
    if (sync := hass.data.get(AREA_SYNC)) is None:
        sync = hass.data[AREA_SYNC] = AreaSync(hass)
    return sync
