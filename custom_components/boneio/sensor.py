"""Sensors of a boneIO Black controller: readings that are numbers, text or points in time."""

from __future__ import annotations

from datetime import date, datetime
from math import isfinite
from typing import Any

from homeassistant.components.sensor import SensorEntity
from homeassistant.components.sensor.const import NON_NUMERIC_DEVICE_CLASSES, SensorDeviceClass, SensorStateClass
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .entity import BoneIOEntity, async_setup_platform, enum_or_none
from .hub import BoneIOConfigEntry

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant, entry: BoneIOConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_setup_platform(entry, "sensor", BoneIOSensor, async_add_entities)


class BoneIOSensor(BoneIOEntity, SensorEntity):
    """A reading; a value Home Assistant would refuse for the sensor's classes reads as unknown."""

    @property
    def device_class(self) -> SensorDeviceClass | None:
        return enum_or_none(SensorDeviceClass, self.data.device_class)

    @property
    def state_class(self) -> SensorStateClass | None:
        return enum_or_none(SensorStateClass, self.data.state_class)

    @property
    def native_unit_of_measurement(self) -> str | None:
        # A unit on a class that is not numeric is refused by Home Assistant.
        return None if self.device_class in NON_NUMERIC_DEVICE_CLASSES else self.data.unit

    @property
    def native_value(self) -> Any:
        value = (self.data.state or {}).get("value")
        device_class = self.device_class
        if value is None or isinstance(value, bool):
            return None
        if device_class in (SensorDeviceClass.TIMESTAMP, SensorDeviceClass.DATE):
            return _parse_time(value, device_class)
        if device_class in NON_NUMERIC_DEVICE_CLASSES:
            return value
        numeric = (
            self.native_unit_of_measurement is not None or self.state_class is not None or device_class is not None
        )
        if not numeric:
            return value
        if isinstance(value, str):
            try:
                value = float(value)
            except ValueError:
                return None
        return value if isinstance(value, int | float) and isfinite(value) else None


def _parse_time(value: Any, device_class: SensorDeviceClass) -> datetime | date | None:
    """A timestamp with a time zone, or a date; None for anything else."""
    if not isinstance(value, str):
        return None
    if device_class is SensorDeviceClass.DATE:
        return dt_util.parse_date(value)
    parsed = dt_util.parse_datetime(value)
    return parsed if parsed is not None and parsed.tzinfo is not None else None
