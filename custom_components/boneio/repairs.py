"""The repair that removes the entities the controller no longer reports, and the issues of the controller's own alarms."""

from __future__ import annotations

from typing import TYPE_CHECKING

import aioboneio
import probatio
from homeassistant.components.repairs import RepairsFlow, RepairsFlowResult
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir

from .const import DOMAIN
from .devices import async_remove_empty_child

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry

    from .hub import BoneIOHub

# The most entity names the confirmation lists; the rest are only counted.
MAX_LISTED = 10


def stale_entities_issue_id(entry: ConfigEntry) -> str:
    return f"stale_entities_{entry.entry_id}"


# The alarms about the controller itself, by the id of their binary sensor on the controller. With too low a supply the
# relays do not switch now; an overheating controller still works.
ALARMS = {"supply_alert": ir.IssueSeverity.ERROR, "overheat_alert": ir.IssueSeverity.WARNING}


def alarm_issue_id(entry: ConfigEntry, alarm: str) -> str:
    return f"{alarm}_{entry.entry_id}"


def alarm_of(entity: aioboneio.Entity) -> str | None:
    """Which of ``ALARMS`` the entity tells of, if any. Its id is all that every controller sends to know it by."""
    if entity.platform != "binary_sensor" or entity.source != "system":
        return None
    return next((alarm for alarm in ALARMS if entity.id.endswith(f"_update{alarm}")), None)


def async_update_alarm_issues(hub: BoneIOHub) -> None:
    """Have an issue for each alarm that is on, and none for one that is off or that the controller does not have.

    A state not known, or a lost connection, changes nothing: the issue stays as it was, also ignored. That an entity
    is missing counts only once the controller is ready and has told all it has.
    """
    if not hub.client.connected:
        return
    entities = {alarm: entity for entity in hub.client.entities.values() if (alarm := alarm_of(entity)) is not None}
    for alarm, severity in ALARMS.items():
        if (entity := entities.get(alarm)) is None:
            on = False if hub.client.ready else None
        else:
            on = (entity.state or {}).get("on") if entity.available else None
        if on is True:
            ir.async_create_issue(
                hub.hass,
                DOMAIN,
                alarm_issue_id(hub.entry, alarm),
                is_fixable=False,
                severity=severity,
                translation_key=alarm,
                translation_placeholders={"name": hub.entry.title},
            )
        elif on is False:
            ir.async_delete_issue(hub.hass, DOMAIN, alarm_issue_id(hub.entry, alarm))


def async_delete_alarm_issues(hub: BoneIOHub) -> None:
    """Take the issues down with the entry: nothing would end them then."""
    for alarm in ALARMS:
        ir.async_delete_issue(hub.hass, DOMAIN, alarm_issue_id(hub.entry, alarm))


def _modbus_or_can(hub: BoneIOHub, registered: dr.AnyDeviceEntry | None) -> bool:
    """Whether the device, or one it hangs below, is a Modbus or CAN device of this controller."""
    prefixes = (f"{hub.serial}_modbus_", f"{hub.serial}_can_")
    registry = dr.async_get(hub.hass)
    seen: set[str] = set()
    while registered is not None and registered.id not in seen:
        seen.add(registered.id)
        if any(domain == DOMAIN and identifier.startswith(prefixes) for domain, identifier in registered.identifiers):
            return True
        parent = (
            registered.parent_device_id if isinstance(registered, dr.ChildDeviceEntry) else registered.via_device_id
        )
        registered = registry.async_get(parent) if parent else None
    return False


def stale_entities(hub: BoneIOHub) -> list[er.RegistryEntry]:
    """The entry's registry entities the controller does not report, those of Modbus and CAN devices left out.

    An entity the controller reports under the same id on another platform this integration has counts as not
    reported: the entity lives on under that platform's entry. On a platform the integration lacks it keeps its entry.

    Those devices come and go with the controller's configuration, so an entity missing there may only be one the
    controller has not loaded.
    """
    devices = dr.async_get(hub.hass)
    return [
        entity
        for entity in er.async_entries_for_config_entry(er.async_get(hub.hass), hub.entry.entry_id)
        if (
            (reported := hub.client.entities.get(entity.unique_id)) is None
            or (reported.platform != entity.domain and hub.supports(reported.platform))
        )
        and not (entity.device_id and _modbus_or_can(hub, devices.async_get(entity.device_id)))
    ]


def async_update_stale_issue(hub: BoneIOHub) -> None:
    """Raise the repair for the stale entities, or take it down when there are none; nothing unless ready.

    The list is only trustworthy while the controller is connected and ready: before that, entities it has not told
    yet would count as gone.
    """
    if not (hub.client.connected and hub.client.ready):
        return
    issue_id = stale_entities_issue_id(hub.entry)
    if not (stale := stale_entities(hub)):
        ir.async_delete_issue(hub.hass, DOMAIN, issue_id)
        return
    ir.async_create_issue(
        hub.hass,
        DOMAIN,
        issue_id,
        is_fixable=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key="stale_entities",
        translation_placeholders={"name": hub.entry.title, "count": str(len(stale))},
        data={"entry_id": hub.entry.entry_id},
    )


def _remove_stale(hub: BoneIOHub, stale: list[er.RegistryEntry]) -> None:
    """Remove ``stale``, then the child devices left without entities and this entry's emptied plain devices."""
    entities = er.async_get(hub.hass)
    devices = dr.async_get(hub.hass)
    on_devices = {entity.device_id for entity in stale if entity.device_id}
    for entity in stale:
        entities.async_remove(entity.entity_id)
    for registry_id in on_devices:
        if isinstance(child := devices.async_get(registry_id), dr.ChildDeviceEntry):
            for domain, identifier in child.identifiers:
                if domain == DOMAIN and identifier not in hub.client.devices:
                    async_remove_empty_child(hub, identifier)
    for device in dr.async_entries_for_config_entry(devices, hub.entry.entry_id):
        if (
            not any(domain == DOMAIN and identifier in hub.client.devices for domain, identifier in device.identifiers)
            and not _modbus_or_can(hub, device)
            and not er.async_entries_for_device(entities, device.id, include_disabled_entities=True)
            and not dr.async_entries_for_parent_device(devices, device.id)
        ):
            devices.async_remove_device(device.id)


class StaleEntitiesRepairFlow(RepairsFlow):
    """Asks once, then removes the entities the controller does not report at that moment."""

    def __init__(self, entry_id: str) -> None:
        self.entry_id = entry_id
        # The registry ids of the entities the first display listed; only those can be removed.
        self.shown: set[str] | None = None

    async def async_step_init(self, user_input: dict[str, str] | None = None) -> RepairsFlowResult:
        return await self.async_step_confirm()

    async def async_step_confirm(self, user_input: dict[str, str] | None = None) -> RepairsFlowResult:
        """Show the entities, or remove them once confirmed.

        The list is made again at every call, with no await between it and the removal, so only what was shown and
        the controller still reports missing at that moment goes, and nothing while it is disconnected or not ready.
        The first display fixes what is shown; a later one renders only that.
        """
        entry = self.hass.config_entries.async_get_entry(self.entry_id)
        if entry is None or entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="not_ready")
        hub: BoneIOHub = entry.runtime_data
        if not (hub.client.connected and hub.client.ready):
            return self.async_abort(reason="not_ready")
        stale = stale_entities(hub)
        if user_input is not None:
            _remove_stale(hub, [entity for entity in stale if entity.id in (self.shown or ())])
            return self.async_create_entry(data={})
        if self.shown is None:
            self.shown = {entity.id for entity in stale}
        stale = [entity for entity in stale if entity.id in self.shown]
        if not stale:
            return self.async_create_entry(data={})
        names = sorted(entity.name or entity.original_name or entity.entity_id for entity in stale)
        more = len(names) - MAX_LISTED
        return self.async_show_form(
            step_id="confirm" if more <= 0 else "confirm_more",
            data_schema=probatio.Schema({}),
            description_placeholders={
                "name": entry.title,
                "count": str(len(stale)),
                "names": "\n".join(f"- {name}" for name in names[:MAX_LISTED]),
                "more": str(more),
            },
        )

    async_step_confirm_more = async_step_confirm


async def async_create_fix_flow(
    hass: HomeAssistant, issue_id: str, data: dict[str, str | int | float | None] | None
) -> RepairsFlow:
    """The fix flow of the stale entities issue; ``data`` carries the entry id."""
    assert data is not None
    entry_id = data["entry_id"]
    assert isinstance(entry_id, str)
    return StaleEntitiesRepairFlow(entry_id)
