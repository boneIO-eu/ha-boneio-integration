"""Manifest tests."""

from homeassistant.core import HomeAssistant
from homeassistant.loader import async_get_integration


async def test_manifest_loads(hass: HomeAssistant) -> None:
    """The integration is discoverable with its version and library requirement."""
    integration = await async_get_integration(hass, "boneio")
    assert integration.version is not None
    assert str(integration.version) == "0.2.0"
    assert integration.requirements == ["aioboneio==0.1.0"]
