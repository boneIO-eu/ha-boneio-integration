"""Diagnostics of a boneIO Black config entry: the controller's picture, with the key and the authority hidden."""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from .const import CONF_CA, CONF_KEY, DOMAIN
from .hub import BoneIOConfigEntry, api_refused_issue_id, unsupported_version_issue_id
from .repairs import stale_entities_issue_id

TO_REDACT = {CONF_KEY, CONF_CA}


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: BoneIOConfigEntry) -> dict[str, Any]:
    """The entry's data and, when its hub has started, what the controller reported."""
    registry = ir.async_get(hass)
    issues = [
        issue_id
        for issue_id in (
            unsupported_version_issue_id(entry),
            api_refused_issue_id(entry),
            stale_entities_issue_id(entry),
        )
        if registry.async_get_issue(DOMAIN, issue_id) is not None
    ]
    result: dict[str, Any] = {"entry": async_redact_data(dict(entry.data), TO_REDACT), "issues": issues}
    hub = getattr(entry, "runtime_data", None)
    if hub is None:
        return result
    client = hub.client
    result |= {
        "hello": asdict(client.hello) if client.hello is not None else None,
        "connected": client.connected,
        "ready": client.ready,
        "entities_per_platform": dict(Counter(e.platform for e in client.entities.values())),
        "devices_per_kind": dict(Counter(d.kind for d in client.devices.values())),
        "areas_differing": hub.areas.differing(),
        "entities": [
            {
                "id": e.id,
                "platform": e.platform,
                "device": e.device,
                "source": e.source,
                "dynamic": e.dynamic,
                "available": e.available,
                "commands": sorted(e.commands),
                "state": dict(e.state) if e.state is not None else None,
            }
            for e in client.entities.values()
        ],
    }
    return result
