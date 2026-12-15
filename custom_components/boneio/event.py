"""Events of a boneIO Black controller: input presses and other things with no lasting state."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from homeassistant.components.event import EventEntity
from homeassistant.components.event.const import EventDeviceClass
from homeassistant.core import Context, HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import BoneIOEntity, async_setup_platform, enum_or_none
from .hub import BoneIOConfigEntry

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant, entry: BoneIOConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_setup_platform(entry, "event", BoneIOEvent, async_add_entities)


class BoneIOEvent(BoneIOEntity, EventEntity):
    """An entity that fires the events of its description's types.

    The translation key names each type in Home Assistant's history and
    automation editor; the entity's own name still comes from the controller.
    """

    _attr_translation_key = "boneio_event"

    @property
    def device_class(self) -> EventDeviceClass | None:
        return enum_or_none(EventDeviceClass, self.data.device_class)

    @property
    def event_types(self) -> list[str]:
        return list(self.data.event_types)

    @callback
    def async_fire(self, event_type: str, attributes: Mapping[str, Any], context: Context | None = None) -> bool:
        """Record the event under ``context``, if given; a type this entity does not list is dropped.

        Whether the event was written.
        """
        if event_type not in self.event_types:
            _LOGGER.debug("Ignoring the event %s of %s: not one of its types", event_type, self._description.id)
            return False
        self._trigger_event(event_type, dict(attributes))
        self.async_write_ha_state_with(context)
        return True
