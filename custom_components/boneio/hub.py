"""The hub of one config entry: its controller's client and the objects it handed to Home Assistant."""

from __future__ import annotations

import logging
from base64 import b64decode
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

import aioboneio
from aioboneio import (
    AreasChanged,
    BoneIOError,
    CertificateError,
    Client,
    Connected,
    ControllerReady,
    DeviceUpdated,
    Disconnected,
    EntityAdded,
    EntityRemoved,
    EntityUpdated,
    EventFired,
    Forbidden,
    InvalidAuth,
    Message,
    PairingOffer,
    PermissionsChanged,
    SnapshotLoaded,
    StateChanged,
    UnsupportedVersion,
    fetch_pairing,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import Context, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util.ssl import get_default_context

from .areas import CONF_SYNC_AREAS, AreaReconciler
from .causes import Causes
from .const import CONF_CA, CONF_TRUST, DOMAIN
from .devices import async_device_updated, async_register_devices, async_remove_empty_child
from .names import NameSender
from .repairs import alarm_of, async_update_alarm_issues, async_update_stale_issue

if TYPE_CHECKING:
    from .entity import BoneIOEntity

_LOGGER = logging.getLogger(__name__)

type BoneIOConfigEntry = ConfigEntry[BoneIOHub]


def unsupported_version_issue_id(entry: ConfigEntry) -> str:
    return f"unsupported_version_{entry.entry_id}"


def api_refused_issue_id(entry: ConfigEntry) -> str:
    return f"api_refused_{entry.entry_id}"


def same_authority(offer: PairingOffer, data: Mapping[str, Any]) -> bool:
    """Whether ``offer`` trusts exactly what the entry ``data`` keeps: the same trust and the same authority."""
    stored = b64decode(data[CONF_CA]) if data[CONF_CA] is not None else None
    return offer.trust == data[CONF_TRUST] and offer.ca == stored


class BoneIOHub:
    """Follows one controller through its client and keeps its entities' states written.

    ``objects`` holds the entities while they are added to Home Assistant, by entity id.

    A registry entry is deleted only when the controller, while ready, reports a static entity removed, or moved to
    another platform this integration has (an ``EntityAdded`` or ``EntityUpdated`` with another platform for an
    entity already handed over). An entity that is just missing from a snapshot, or moved to a platform this
    integration lacks, loses its object and keeps its entry, so it comes back with the same entry when the
    controller reports it again. The one other way is the repair the person confirms, which removes the entries the
    controller does not report, or reports on another platform this integration has, only while it is connected and
    ready (see ``repairs``).

    An entity the controller moves to another device, on the same platform, keeps its entry, which moves to the
    new device. A child device left with no entity in the controller's picture and none in the registry is removed
    from the registry; that is a device, not an entity entry, and nothing goes to the controller for it.

    The areas of the devices and the area names are reconciled with Home Assistant's by ``areas``, which runs from
    the start, or from each snapshot, until the connection is lost.
    """

    def __init__(self, hass: HomeAssistant, entry: BoneIOConfigEntry, client: Client) -> None:
        self.hass = hass
        self.entry = entry
        self.client = client
        # The controller's effective serial, from its hello once started.
        self.serial = ""
        self.objects: dict[str, BoneIOEntity] = {}
        # By entity id: the description the entity was last seen with and the object handed to Home Assistant for it,
        # also one never added because the user disabled the entity. An entity gets one object until it is gone
        # from the controller or the user deletes it in Home Assistant.
        self.handed: dict[str, tuple[aioboneio.Entity, BoneIOEntity]] = {}
        # Controller device id to device registry id.
        self.device_ids: dict[str, str] = {}
        # By platform: creates the objects of that platform's entities that have none yet.
        self._adders: dict[str, Callable[[], None]] = {}
        # Platforms already reported as unsupported.
        self._reported: set[str] = set()
        self._platforms_ready = False
        self._unlisten: Callable[[], None] | None = None
        self.areas = AreaReconciler(self)
        self.names = NameSender(self)
        self.causes = Causes(hass, entry.entry_id)

    @property
    def _issue_id(self) -> str:
        return unsupported_version_issue_id(self.entry)

    def _report_refused(self) -> None:
        """Raise the repair issue for a controller that refuses the native API."""
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            api_refused_issue_id(self.entry),
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="api_refused",
            translation_placeholders={"name": self.entry.title},
        )

    async def async_start(self) -> None:
        """Connect and load the controller's picture, then follow it.

        Raises:
            ConfigEntryAuthFailed: the key was refused, or the controller now offers another authority or trust.
            ConfigEntryError: the controller speaks another protocol version.
            ConfigEntryNotReady: the controller cannot be reached for now, or its certificate does not check while its
                offer shows the authority the entry keeps or cannot be fetched.
        """
        await self.areas.async_load()
        try:
            await self.client.start()
        except InvalidAuth as err:
            raise ConfigEntryAuthFailed(translation_domain=DOMAIN, translation_key="invalid_auth") from err
        except CertificateError as err:
            if await self.async_check_authority():
                raise ConfigEntryAuthFailed(translation_domain=DOMAIN, translation_key="authority_changed") from err
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
                translation_placeholders={"error": str(err)},
            ) from err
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
            if isinstance(err, Forbidden):
                self._report_refused()
            raise ConfigEntryNotReady(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
                translation_placeholders={"error": str(err)},
            ) from err
        ir.async_delete_issue(self.hass, DOMAIN, self._issue_id)
        ir.async_delete_issue(self.hass, DOMAIN, api_refused_issue_id(self.entry))
        assert self.client.hello is not None
        self.serial = self.client.hello.serial
        self._unlisten = self.client.listen(self._on_message)
        self.areas.resume()

    async def async_check_authority(self) -> bool:
        """Whether the controller at the entry's address now offers another authority or trust than the entry keeps.

        False also when the offer cannot be fetched; the setup retry then checks again.
        """
        data = self.entry.data
        try:
            offer = await fetch_pairing(
                async_get_clientsession(self.hass),
                data[CONF_HOST],
                data[CONF_PORT],
                system_context=get_default_context(),
            )
        except BoneIOError:
            return False
        return not same_authority(offer, data)

    async def async_stop(self) -> None:
        """Stop following the controller and end the connection."""
        if self._unlisten is not None:
            self._unlisten()
            self._unlisten = None
        await self.client.stop()
        await self.areas.async_stop()
        await self.names.async_stop()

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
                if description.platform != platform or description.id in self.handed:
                    continue
                try:
                    entity = factory(self, description)
                except Exception:
                    _LOGGER.exception("Cannot make the %s entity %s", platform, description.id)
                    continue
                self.handed[description.id] = (description, entity)
                new.append(entity)
            if new:
                add(new)

        add_new()
        self._adders[platform] = add_new

    @callback
    def async_platforms_ready(self) -> None:
        """Note that every platform has had its setup, so a platform without an adder is really unsupported."""
        self._platforms_ready = True
        self._report_skipped()
        async_update_alarm_issues(self)
        try:
            async_update_stale_issue(self)
        except Exception:
            _LOGGER.exception("Cannot count the stale entities")

    def _report_skipped(self) -> None:
        """Log once per platform the entities whose platform this integration has no adder for."""
        if not self._platforms_ready:
            return
        skipped: dict[str, int] = {}
        for description in self.client.entities.values():
            if description.platform not in self._adders and description.platform not in self._reported:
                skipped[description.platform] = skipped.get(description.platform, 0) + 1
        for platform, count in skipped.items():
            self._reported.add(platform)
            _LOGGER.debug("Skipping %d %s entities: the platform is not supported", count, platform)

    @property
    def sync_areas(self) -> bool:
        """Whether areas set in Home Assistant for this entry's devices go to the controller."""
        return bool(self.entry.options.get(CONF_SYNC_AREAS, True))

    def registry_device(self, registry_id: str) -> aioboneio.Device | None:
        """The controller's device registered under ``registry_id`` by this entry."""
        for device_id, known in self.device_ids.items():
            if known == registry_id:
                return self.client.devices.get(device_id)
        return None

    def supports(self, platform: str) -> bool:
        """Whether the integration has set up ``platform`` for this entry."""
        return platform in self._adders

    def handed_object(self, entity_id: str) -> BoneIOEntity | None:
        """The object that stands for ``entity_id`` in Home Assistant, added or not."""
        handed = self.handed.get(entity_id)
        return handed[1] if handed is not None else None

    @callback
    def _on_message(self, message: Message) -> None:
        self._handle(message)
        if isinstance(message, ControllerReady | SnapshotLoaded | EntityAdded | EntityRemoved):
            async_update_stale_issue(self)
        if isinstance(message, ControllerReady | SnapshotLoaded | EntityRemoved) or (
            isinstance(message, StateChanged | EntityAdded | EntityUpdated) and alarm_of(message.entity) is not None
        ):
            async_update_alarm_issues(self)

    def _handle(self, message: Message) -> None:
        if isinstance(message, StateChanged):
            if (changed := self.objects.get(message.entity.id)) is not None:
                self._write(changed, self.causes.for_state(message.cause))
            return
        if isinstance(message, EventFired):
            # The press's context comes first, also with no entity to fire, so the states it caused share one.
            context = self.causes.context(message.seq) if message.seq is not None else None
            fire = getattr(self.objects.get(message.entity_id), "async_fire", None)
            if fire is not None and fire(message.event_type, message.attributes, context) and message.seq is not None:
                self.causes.describe(message.seq)
            return
        if isinstance(message, DeviceUpdated):
            async_device_updated(self, message.device)
            self.areas.kick()
            for entity in list(self.objects.values()):
                if entity.data.device == message.device.id:
                    self._write(entity)
            return
        if isinstance(message, AreasChanged):
            self.areas.kick()
            return
        if isinstance(message, EntityRemoved):
            self._entity_removed(message.entity_id)
            return
        if isinstance(message, EntityAdded | EntityUpdated):
            self._entity_announced(message.entity)
            return
        if isinstance(message, SnapshotLoaded):
            self.causes.clear()
            self.areas.resume()
            self.areas.send_list()
            async_register_devices(self)
            self._drop_missing()
        elif isinstance(message, Disconnected):
            self.areas.pause()
        if isinstance(message, Connected):
            ir.async_delete_issue(self.hass, DOMAIN, api_refused_issue_id(self.entry))
        elif isinstance(message, Disconnected) and isinstance(message.error, Forbidden):
            # The client keeps asking now and then, so no reload follows: the issue stays until it connects.
            self._report_refused()
        # A permission decides what an entity offers (an alarm panel without ``alarm`` offers no arming).
        if isinstance(message, Connected | SnapshotLoaded | Disconnected | PermissionsChanged):
            for entity in list(self.objects.values()):
                self._write(entity)
        if isinstance(message, SnapshotLoaded):
            for add_new in self._adders.values():
                add_new()
            self._report_skipped()
        elif (
            isinstance(message, Disconnected)
            and message.error is not None
            and (not message.retrying or isinstance(message.error, CertificateError))
        ):
            # The client gave up, or its certificate no longer checks: setting the entry up again shows why, through
            # the errors of start(), and a certificate error there compares the controller's authority with the entry's.
            # The client tells a repeated error once, so this is the one moment to act on it.
            self.hass.config_entries.async_schedule_reload(self.entry.entry_id)

    def _entity_announced(self, description: aioboneio.Entity) -> None:
        """Show an entity added or changed: on its object, or on a new one when it is new or moved platform."""
        if description.device in self.client.devices and description.device not in self.device_ids:
            async_register_devices(self)
        if (handed := self.handed.get(description.id)) is not None:
            last, entity = handed
            if last.platform == description.platform:
                self.handed[description.id] = (description, entity)
                if last.device != description.device:
                    self._follow_device(last, description)
                if (loaded := self.objects.get(description.id)) is not None:
                    self._write(loaded)
            else:
                # The old entry gives way to the entity on its new platform, under the same rule as a removal.
                del self.handed[description.id]
                replaced = description.platform in self._adders and not last.dynamic and self.client.ready
                if not replaced or not self._remove_registry_entry(last):
                    self._drop(description.id, entity)
        for add_new in self._adders.values():
            add_new()
        self._report_skipped()

    def _entity_removed(self, entity_id: str) -> None:
        """Delete a static entity the controller removed while ready; of any other only the object goes."""
        if (handed := self.handed.pop(entity_id, None)) is None:
            return
        last, entity = handed
        if not last.dynamic and self.client.ready and self._remove_registry_entry(last):
            try:
                async_remove_empty_child(self, last.device)
            except Exception:
                _LOGGER.exception("Cannot remove the device %s", last.device)
            return
        self._drop(entity_id, entity)

    def _drop_missing(self) -> None:
        """Drop the objects of entities missing from the snapshot, or now on another platform; entries stay."""
        for entity_id, (last, entity) in list(self.handed.items()):
            current = self.client.entities.get(entity_id)
            if current is not None and current.platform == last.platform:
                self.handed[entity_id] = (current, entity)
                if last.device != current.device:
                    self._follow_device(last, current)
                continue
            del self.handed[entity_id]
            self._drop(entity_id, entity)

    def _follow_device(self, last: aioboneio.Entity, current: aioboneio.Entity) -> None:
        """Move the entity's registry entry to its new device; a child device left with nothing is removed.

        Home Assistant reads an entity's device only when it adds the entity. The entry moves, disabled or not, and
        the state written after it (the caller's) brings the registry's name along. A device not in the picture
        means the controller, as ``BoneIOEntity.device_info`` rules.
        """
        try:
            registry = er.async_get(self.hass)
            registered = registry.async_get(registry.async_get_entity_id(current.platform, DOMAIN, current.id) or "")
            devices = self.client.devices
            target = devices.get(current.device) or devices.get(self.serial)
            device_id = self.device_ids.get(target.id) if target is not None else None
            if registered is not None and registered.config_entry_id == self.entry.entry_id and device_id is not None:
                if registered.device_id != device_id:
                    registry.async_update_entity(registered.entity_id, device_id=device_id)
                if (moved := self.objects.get(current.id)) is not None:
                    self._write(moved)
            if not any(other.device == last.device for other in self.client.entities.values()):
                async_remove_empty_child(self, last.device)
        except Exception:
            _LOGGER.exception("Cannot move the entity %s to the device %s", current.id, current.device)

    def _remove_registry_entry(self, description: aioboneio.Entity) -> bool:
        """Delete the entity's registry entry, if this config entry has one; Home Assistant then removes its object.

        False when there is no such entry or it cannot be deleted.
        """
        registry = er.async_get(self.hass)
        registered = registry.async_get(
            registry.async_get_entity_id(description.platform, DOMAIN, description.id) or ""
        )
        if registered is None or registered.config_entry_id != self.entry.entry_id:
            return False
        try:
            registry.async_remove(registered.entity_id)
        except Exception:
            _LOGGER.exception("Cannot delete the entity %s", registered.entity_id)
            return False
        return True

    def _drop(self, entity_id: str, entity: BoneIOEntity) -> None:
        """Remove the object from Home Assistant, which shows the entity unavailable from its registry entry."""
        if self.objects.get(entity_id) is entity:
            self.hass.async_create_task(entity.async_remove())

    @staticmethod
    def _write(entity: BoneIOEntity, context: Context | None = None) -> None:
        """Write ``entity``'s state, under ``context`` if given; a description Home Assistant cannot take spoils only
        that entity."""
        try:
            entity.async_write_ha_state_with(context)
        except Exception:
            _LOGGER.exception("Cannot write the state of %s", entity.entity_id)
