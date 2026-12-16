"""Alarm control panels of a boneIO Black controller: arming modes, with the code checked by the controller."""

from __future__ import annotations

from homeassistant.components.alarm_control_panel import AlarmControlPanelEntity
from homeassistant.components.alarm_control_panel.const import (
    AlarmControlPanelEntityFeature,
    AlarmControlPanelState,
    CodeFormat,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import BoneIOEntity, async_setup_platform, enum_or_none
from .hub import BoneIOConfigEntry

PARALLEL_UPDATES = 0

FEATURES = {
    "arm_home": AlarmControlPanelEntityFeature.ARM_HOME,
    "arm_away": AlarmControlPanelEntityFeature.ARM_AWAY,
    "arm_night": AlarmControlPanelEntityFeature.ARM_NIGHT,
    "trigger": AlarmControlPanelEntityFeature.TRIGGER,
}


async def async_setup_entry(
    hass: HomeAssistant, entry: BoneIOConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_setup_platform(entry, "alarm_control_panel", BoneIOAlarmControlPanel, async_add_entities)


class BoneIOAlarmControlPanel(BoneIOEntity, AlarmControlPanelEntity):
    """An alarm panel. The controller checks the code: a wrong one changes nothing and the state stays."""

    @property
    def alarm_state(self) -> AlarmControlPanelState | None:
        state = (self.data.state or {}).get("state")
        return enum_or_none(AlarmControlPanelState, state) if isinstance(state, str) else None

    @property
    def code_format(self) -> CodeFormat | None:
        return CodeFormat.TEXT if self.data.code_required else None

    @property
    def code_arm_required(self) -> bool:
        return self.data.code_arm_required

    @property
    def supported_features(self) -> AlarmControlPanelEntityFeature:
        features = AlarmControlPanelEntityFeature(0)
        if not self.hub.client.permissions.get("alarm"):
            # The controller refuses every arming and the trigger to this key: none is offered.
            # Disarm is no feature in Home Assistant, so its button stays, refused like the rest.
            return features
        for name in self.data.supported_features:
            features |= FEATURES.get(name, AlarmControlPanelEntityFeature(0))
        return features

    async def _command(self, command: str, code: str | None) -> None:
        await self.async_command(command, **({"code": code} if code else {}))

    async def async_alarm_arm_home(self, code: str | None = None) -> None:
        await self._command("arm_home", code)

    async def async_alarm_arm_away(self, code: str | None = None) -> None:
        await self._command("arm_away", code)

    async def async_alarm_arm_night(self, code: str | None = None) -> None:
        await self._command("arm_night", code)

    async def async_alarm_trigger(self, code: str | None = None) -> None:
        await self._command("trigger", code)

    async def async_alarm_disarm(self, code: str | None = None) -> None:
        await self._command("disarm", code)
