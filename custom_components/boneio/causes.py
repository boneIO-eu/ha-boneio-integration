"""The Home Assistant contexts of a controller's causes, so the logbook says what switched an entity."""

from __future__ import annotations

from collections import OrderedDict

from aioboneio import Cause
from homeassistant.core import Context, HomeAssistant

from .const import EVENT_CAUSE

# How many of the latest cause numbers keep their context.
KEEP = 64


class Causes:
    """One context per cause number, for the latest ``KEEP`` numbers, and which of them the logbook can describe.

    Every Home Assistant write of one number shares its context, so the logbook takes the first one recorded, the
    event entity of a press or a ``boneio_cause`` event, as what caused the rest. A number is described once that
    first write is made.
    """

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self._hass = hass
        self._entry_id = entry_id
        self._contexts: OrderedDict[int, Context] = OrderedDict()
        self._described: set[int] = set()

    def clear(self) -> None:
        """Forget every number: the controller numbers its causes from 1 again after a restart."""
        self._contexts.clear()
        self._described.clear()

    def context(self, seq: int) -> Context:
        """The context of the number ``seq``, new if it has none."""
        if (context := self._contexts.get(seq)) is None:
            context = self._contexts[seq] = Context()
            if len(self._contexts) > KEEP:
                oldest, _ = self._contexts.popitem(last=False)
                self._described.discard(oldest)
        return context

    def describe(self, seq: int) -> None:
        """Note that a write carrying the context of ``seq`` was made."""
        self._described.add(seq)

    def for_state(self, cause: Cause | None) -> Context | None:
        """The context for a state change with ``cause``, None to leave the context to Home Assistant.

        A native API command (``api``) keeps the context Home Assistant gave its service call. The first state of a
        number nothing describes yet fires a ``boneio_cause`` event with the number's context.
        """
        if cause is None or cause.kind == "api" or cause.seq is None:
            return None
        context = self.context(cause.seq)
        if cause.seq not in self._described:
            data = {"entry_id": self._entry_id, "kind": cause.kind}
            for key, value in (("id", cause.id), ("name", cause.name), ("event_type", cause.event_type)):
                if value is not None:
                    data[key] = value
            self._hass.bus.async_fire(EVENT_CAUSE, data, context=context)
            self.describe(cause.seq)
        return context
