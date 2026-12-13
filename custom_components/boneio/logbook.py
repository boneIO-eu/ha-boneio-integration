"""The logbook's words for a cause of a state change that is no entity."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from homeassistant.components.logbook.const import LOGBOOK_ENTRY_MESSAGE, LOGBOOK_ENTRY_NAME
from homeassistant.components.logbook.models import LazyEventPartialState
from homeassistant.core import HomeAssistant, callback

from .const import DOMAIN, EVENT_CAUSE

# The words of the kinds that carry nothing more; a kind not here goes by its own name.
WORDS = {"timer": "timer", "panel": "web panel", "mqtt": "MQTT command", "interlock": "interlock", "mcp": "MCP"}


def _message(data: Mapping[str, Any]) -> str:
    kind = str(data["kind"])
    if kind not in ("input", "schedule"):
        return WORDS.get(kind, kind)
    message = f"{kind} {label}" if (label := data.get("name") or data.get("id")) else kind
    if kind == "input" and (event_type := data.get("event_type")):
        message = f"{message} ({event_type})"
    return message


@callback
def async_describe_events(
    hass: HomeAssistant,
    async_describe_event: Callable[[str, str, Callable[[LazyEventPartialState], dict[str, Any]]], None],
) -> None:
    """Describe the cause events: by the controller's name, with what the cause was."""

    @callback
    def describe(event: LazyEventPartialState) -> dict[str, Any]:
        entry = hass.config_entries.async_get_entry(event.data["entry_id"])
        return {
            LOGBOOK_ENTRY_NAME: entry.title if entry is not None else "boneIO Black",
            LOGBOOK_ENTRY_MESSAGE: _message(event.data),
        }

    async_describe_event(DOMAIN, EVENT_CAUSE, describe)
