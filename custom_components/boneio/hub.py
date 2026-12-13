"""The hub of one config entry: its controller's client and the objects it handed to Home Assistant."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING

import aioboneio
from aioboneio import (
    BoneIOError,
    Client,
    Connected,
    DeviceUpdated,
    Disconnected,
    EventFired,
    InvalidAuth,
    Message,
    SnapshotLoaded,
    StateChanged,
    UnsupportedVersion,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .devices import async_device_updated, async_register_devices

if TYPE_CHECKING:
    from .entity import BoneIOEntity

_LOGGER = logging.getLogger(__name__)

type BoneIOConfigEntry = ConfigEntry[BoneIOHub]


def unsupported_version_issue_id(entry: ConfigEntry) -> str:
    return f"unsupported_version_{entry.entry_id}"


class BoneIOHub:
    """Follows one controller through its client and keeps its entities' states written.

    ``objects`` holds the entities while they are added to Home Assistant, by entity id.
    """

    def __init__(self, hass: HomeAssistant, entry: BoneIOConfigEntry, client: Client) -> None:
        self.hass = hass
        self.entry = entry
        self.client = client
        # The controller's effective serial, from its hello once started.
        self.serial = ""
        self.objects: dict[str, BoneIOEntity] = {}
        # Controller device id to device registry id, and the area each device last had on the controller.
        self.device_ids: dict[str, str] = {}
        self.seen_areas: dict[str, str | None] = {}
        # One per platform: creates the objects of that platform's entities that have none yet.
        self._adders: list[Callable[[], None]] = []
        self._unlisten: Callable[[], None] | None = None

    @property
    def _issue_id(self) -> str:
        return unsupported_version_issue_id(self.entry)

    async def async_start(self) -> None:
        """Connect and load the controller's picture, then follow it.

        Raises:
            ConfigEntryError: the key was refused, or the controller speaks another protocol version.
            ConfigEntryNotReady: the controller cannot be reached for now.
        """
        try:
            await self.client.start()
        except InvalidAuth as err:
            raise ConfigEntryError(translation_domain=DOMAIN, translation_key="invalid_auth") from err
        except UnsupportedVersion as err:
            placeholders = {"name": self.entry.title}
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                self._issue_id,
                is_fixable=False,
                severity=ir.IssueSeverity.ERROR,
                translation_key="unsupported_version",
                translation_placeholders=placeholders,
            )
            raise ConfigEntryError(
                translation_domain=DOMAIN, translation_key="unsupported_version", translation_placeholders=placeholders
            ) from err
        except BoneIOError as err:
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
                translation_placeholders={"error": str(err)},
            ) from err
        ir.async_delete_issue(self.hass, DOMAIN, self._issue_id)
        assert self.client.hello is not None
        self.serial = self.client.hello.serial
        self._unlisten = self.client.listen(self._on_message)

    async def async_stop(self) -> None:
        """Stop following the controller and end the connection."""
        if self._unlisten is not None:
            self._unlisten()
            self._unlisten = None
        await self.client.stop()

    def add_platform(
        self,
        platform: str,
        factory: Callable[[BoneIOHub, aioboneio.Entity], BoneIOEntity],
        add: AddConfigEntryEntitiesCallback,
    ) -> None:
        """Hand ``platform``'s entities to ``add`` now, and those that come with each later snapshot."""

        @callback
        def add_new() -> None:
            new = []
            for description in self.client.entities.values():
                if description.platform != platform or description.id in self.objects:
                    continue
                try:
                    new.append(factory(self, description))
                except Exception:
                    _LOGGER.exception("Cannot make the %s entity %s", platform, description.id)
            if new:
                add(new)

        add_new()
        self._adders.append(add_new)

    @callback
    def _on_message(self, message: Message) -> None:
        if isinstance(message, StateChanged):
            if (changed := self.objects.get(message.entity.id)) is not None:
                self._write(changed)
            return
        if isinstance(message, EventFired):
            if (fire := getattr(self.objects.get(message.entity_id), "async_fire", None)) is not None:
                self.hass.async_create_task(fire(message.event_type, message.attributes))
            return
        if isinstance(message, DeviceUpdated):
            async_device_updated(self, message.device)
            return
        if isinstance(message, SnapshotLoaded):
            async_register_devices(self)
        if isinstance(message, Connected | SnapshotLoaded | Disconnected):
            for entity in list(self.objects.values()):
                self._write(entity)
        if isinstance(message, SnapshotLoaded):
            for add_new in self._adders:
                add_new()
        elif isinstance(message, Disconnected) and not message.retrying and message.error is not None:
            # The client gave up: setting the entry up again shows why, through the errors of start().
            self.hass.config_entries.async_schedule_reload(self.entry.entry_id)

    @staticmethod
    def _write(entity: BoneIOEntity) -> None:
        """Write ``entity``'s state; a description Home Assistant cannot take spoils only that entity."""
        try:
            entity.async_write_ha_state()
        except Exception:
            _LOGGER.exception("Cannot write the state of %s", entity.entity_id)
