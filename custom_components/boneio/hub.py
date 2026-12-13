"""The hub of one config entry: its controller's client and the objects it handed to Home Assistant."""

from __future__ import annotations

import asyncio
import itertools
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
    CommandError,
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
    NotConnected,
    PairingOffer,
    SnapshotLoaded,
    StateChanged,
    UnsupportedVersion,
    fetch_pairing,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.normalized_name_base_registry import normalize_name
from homeassistant.util.ssl import get_default_context

from .areas import CONF_SYNC_AREAS
from .const import CONF_CA, CONF_TRUST, DOMAIN
from .devices import (
    KIND_CHILD,
    async_areas_changed,
    async_device_updated,
    async_register_devices,
    async_remove_empty_child,
    async_take_area_renames,
)
from .repairs import async_update_stale_issue

if TYPE_CHECKING:
    from .areas import AreaSync
    from .entity import BoneIOEntity

_LOGGER = logging.getLogger(__name__)

type BoneIOConfigEntry = ConfigEntry[BoneIOHub]

# The controller's answer to a rename whose new name another of its areas has.
AREA_NAME_TAKEN = "area_name_taken"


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

    Areas set in Home Assistant go to the controller one request at a time, and of the areas asked for a device only
    the last counts. While one is on its way, what the controller reports of that device's area is noted but not
    written to the registry, so neither an echo nor an older area undoes the newer one.
    """

    def __init__(self, hass: HomeAssistant, entry: BoneIOConfigEntry, client: Client, area_sync: AreaSync) -> None:
        self.hass = hass
        self.entry = entry
        self.client = client
        self.area_sync = area_sync
        # The controller's effective serial, from its hello once started.
        self.serial = ""
        self.objects: dict[str, BoneIOEntity] = {}
        # By entity id: the description the entity was last seen with and the object handed to Home Assistant for it,
        # also one never added because the user disabled the entity. An entity gets one object until it is gone
        # from the controller or the user deletes it in Home Assistant.
        self.handed: dict[str, tuple[aioboneio.Entity, BoneIOEntity]] = {}
        # Controller device id to device registry id, and the area each device last had on the controller.
        self.device_ids: dict[str, str] = {}
        self.seen_areas: dict[str, str | None] = {}
        # The controller's area names by its area id, as of its last picture, and by area id a mark (request number,
        # new name) for each rename sent whose echo has not come, oldest first. A request's mark is taken off by its
        # echo or, at the latest, when the request ends.
        self.area_names: dict[str, str] = {}
        self.renames: dict[str, list[tuple[int, str]]] = {}
        self._rename_numbers = itertools.count()
        # Renames to send at the next snapshot, by controller area id: the name the area has there and the new one.
        self._renames_to_send: dict[str, tuple[str, str]] = {}
        # Area names to send by controller device id, the device whose area is being sent, and the task sending them.
        self._areas_to_send: dict[str, str | None] = {}
        self._sending_area: str | None = None
        self._sending_name: str | None = None
        self._area_sender: asyncio.Task[None] | None = None
        # By platform: creates the objects of that platform's entities that have none yet.
        self._adders: dict[str, Callable[[], None]] = {}
        # Platforms already reported as unsupported.
        self._reported: set[str] = set()
        self._platforms_ready = False
        self._unlisten: Callable[[], None] | None = None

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
        async_take_area_renames(self)
        self._unlisten = self.client.listen(self._on_message)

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

    def sending_area(self, device_id: str) -> bool:
        """Whether an area for ``device_id`` is waiting to be sent or being sent."""
        return device_id == self._sending_area or device_id in self._areas_to_send

    @callback
    def async_push_area(self, device_id: str, name: str | None) -> None:
        """Send the area named ``name`` (none for ``None``) for ``device_id``, replacing one still waiting."""
        self._areas_to_send[device_id] = name
        self._send_areas()

    def forget_area(self, device_id: str) -> None:
        """Drop the area waiting to be sent for ``device_id``; one being sent still completes."""
        self._areas_to_send.pop(device_id, None)

    def rename_waiting_areas(self, old: str, new: str) -> None:
        """Give the areas waiting to be sent under the name ``old``, compared as Home Assistant compares names, ``new``.

        The area being sent takes it too, so a send the connection cuts off waits under the new name.
        """
        wanted = normalize_name(old)
        if self._sending_name is not None and normalize_name(self._sending_name) == wanted:
            self._sending_name = new
        for device_id, name in self._areas_to_send.items():
            if name is not None and normalize_name(name) == wanted:
                self._areas_to_send[device_id] = new

    @callback
    def async_rename_area(self, old: str, new: str) -> None:
        """Rename the controller's area named ``old``, compared as Home Assistant compares names, to ``new``.

        The name compared is the one the area will have once the renames already sent or waiting are done. Without a
        connection the rename waits for the next snapshot, merged with one already waiting for that area. Nothing when
        the controller has no such area.
        """
        wanted = normalize_name(old)
        for area_id, (name, waiting) in self._renames_to_send.items():
            if normalize_name(waiting) == wanted:
                self._wait_rename(area_id, name, new)
                return
        for area_id, name in self.area_names.items():
            pending = self.renames.get(area_id)
            if pending:
                name = pending[-1][1]
            if area_id in self.client.areas and normalize_name(name) == wanted:
                if self.client.connected:
                    self._start_rename(area_id, name, new)
                else:
                    self._wait_rename(area_id, name, new)
                return

    def _wait_rename(self, area_id: str, name: str, new: str) -> None:
        """Keep the rename of the controller's area ``name`` to ``new`` for the next snapshot; back to it, none."""
        if new == name:
            self._renames_to_send.pop(area_id, None)
        else:
            self._renames_to_send[area_id] = (name, new)

    def _send_waiting_renames(self) -> None:
        """Send each waiting rename whose old name the controller's area still has; drop the others."""
        waiting, self._renames_to_send = self._renames_to_send, {}
        if not self.sync_areas:
            return
        for area_id, (name, new) in waiting.items():
            area = self.client.areas.get(area_id)
            if area is not None and normalize_name(area.name) == normalize_name(name):
                self._start_rename(area_id, area.name, new)

    def _start_rename(self, area_id: str, name: str, new: str) -> None:
        mark = (next(self._rename_numbers), new)
        self.renames.setdefault(area_id, []).append(mark)
        self.entry.async_create_background_task(
            self.hass, self._async_rename_area(area_id, name, mark), f"{DOMAIN} area rename of {area_id}"
        )

    async def _async_rename_area(self, area_id: str, name: str, mark: tuple[int, str]) -> None:
        """Send a rename once; when another area of the controller has the new name, the devices go there instead.

        A rename cut off by a lost connection waits for the next snapshot; any other failure is final. The controller
        sends the echo of a rename before its answer. An answer with no echo (the name was already that), a refusal, a
        timeout or a lost connection leave the request's mark in place, so it is taken off here.
        """
        new = mark[1]
        try:
            await self.client.rename_area(name, new)
        except NotConnected:
            # Merged with a rename waiting for the area: an earlier one cut off too, or a later one asked from this
            # one's new name after the connection was gone.
            waiting = self._renames_to_send.get(area_id)
            if waiting is not None and normalize_name(waiting[1]) == normalize_name(name):
                self._wait_rename(area_id, waiting[0], new)
            elif waiting is not None and normalize_name(waiting[0]) == normalize_name(new):
                self._wait_rename(area_id, name, waiting[1])
            else:
                self._wait_rename(area_id, name, new)
        except BoneIOError as err:
            if isinstance(err, CommandError) and err.code == AREA_NAME_TAKEN:
                self._move_to_named_area(new)
            else:
                _LOGGER.warning("Cannot rename the area %s to %s on %s: %s", name, new, self.entry.title, err)
        finally:
            if mark in (pending := self.renames.get(area_id, [])):
                pending.remove(mark)

    def _move_to_named_area(self, name: str) -> None:
        """Send the area ``name`` for this entry's child devices in the Home Assistant area of that name.

        A device with an area waiting keeps it. One whose area is being sent is moved after it, as that request was
        made before the rename and carries the old name.
        """
        if (area := ar.async_get(self.hass).async_get_area_by_name(name)) is None:
            return
        registry = dr.async_get(self.hass)
        for device in list(self.client.devices.values()):
            registered = registry.async_get(self.device_ids.get(device.id, ""))
            if (
                device.kind == KIND_CHILD
                and registered is not None
                and registered.area_id == area.id
                and device.id not in self._areas_to_send
            ):
                self.async_push_area(device.id, name)

    def _send_areas(self) -> None:
        if self._areas_to_send and (self._area_sender is None or self._area_sender.done()):
            self._area_sender = self.entry.async_create_background_task(
                self.hass, self._async_send_areas(), f"{DOMAIN} areas of {self.entry.entry_id}"
            )

    async def _async_send_areas(self) -> None:
        """Send the waiting areas in turn.

        When the connection ended, the areas wait for the next snapshot. Any other failure drops the area: a request
        left unanswered may still have taken effect, and sending it again later could undo a newer change. With the
        entry's option off, the waiting areas are dropped.
        """
        while self._areas_to_send:
            if not self.sync_areas:
                self._areas_to_send.clear()
                return
            device_id = next(iter(self._areas_to_send))
            name = self._areas_to_send.pop(device_id)
            self._sending_area, self._sending_name = device_id, name
            try:
                await self.client.set_area(device_id, name)
            except NotConnected:
                self._areas_to_send.setdefault(device_id, self._sending_name)
                return
            except BoneIOError as err:
                _LOGGER.debug("The controller did not put %s in an area: %s", device_id, err)
            finally:
                self._sending_area = self._sending_name = None

    def handed_object(self, entity_id: str) -> BoneIOEntity | None:
        """The object that stands for ``entity_id`` in Home Assistant, added or not."""
        handed = self.handed.get(entity_id)
        return handed[1] if handed is not None else None

    @callback
    def _on_message(self, message: Message) -> None:
        self._handle(message)
        if isinstance(message, ControllerReady | SnapshotLoaded | EntityAdded | EntityRemoved):
            async_update_stale_issue(self)

    def _handle(self, message: Message) -> None:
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
            for entity in list(self.objects.values()):
                if entity.data.device == message.device.id:
                    self._write(entity)
            return
        if isinstance(message, AreasChanged):
            async_take_area_renames(self)
            async_areas_changed(self)
            return
        if isinstance(message, EntityRemoved):
            self._entity_removed(message.entity_id)
            return
        if isinstance(message, EntityAdded | EntityUpdated):
            self._entity_announced(message.entity)
            return
        if isinstance(message, SnapshotLoaded):
            async_take_area_renames(self)
            async_register_devices(self)
            self._drop_missing()
            # The renames first, so a rename is on its way before an area send that carries its new name.
            self._send_waiting_renames()
            self._send_areas()
        if isinstance(message, Connected):
            ir.async_delete_issue(self.hass, DOMAIN, api_refused_issue_id(self.entry))
        elif isinstance(message, Disconnected) and isinstance(message.error, Forbidden):
            # The client keeps asking now and then, so no reload follows: the issue stays until it connects.
            self._report_refused()
        if isinstance(message, Connected | SnapshotLoaded | Disconnected):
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
    def _write(entity: BoneIOEntity) -> None:
        """Write ``entity``'s state; a description Home Assistant cannot take spoils only that entity."""
        try:
            entity.async_write_ha_state()
        except Exception:
            _LOGGER.exception("Cannot write the state of %s", entity.entity_id)
