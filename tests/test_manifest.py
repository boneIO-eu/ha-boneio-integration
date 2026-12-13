"""Manifest and catalogue tests."""

import json
import re
from pathlib import Path

from homeassistant.core import HomeAssistant
from homeassistant.loader import async_get_integration

ROOT = Path(__file__).parent.parent


async def test_manifest_loads(hass: HomeAssistant) -> None:
    """The integration is discoverable with its version and library requirement."""
    integration = await async_get_integration(hass, "boneio")
    assert integration.version is not None
    assert str(integration.version) == "0.4.0"
    assert integration.requirements == ["aioboneio==0.1.0"]
    assert integration.issue_tracker is not None
    assert integration.issue_tracker.endswith("/issues")


def test_hacs_json_names_the_minimum_home_assistant() -> None:
    """The catalogue's minimum Home Assistant is the one the readme asks for."""
    hacs = json.loads((ROOT / "hacs.json").read_text())
    assert hacs["name"]
    minimum = re.search(r"Home Assistant (\d{4}\.\d+) or newer", (ROOT / "README.md").read_text())
    assert minimum is not None
    assert hacs["homeassistant"] == f"{minimum.group(1)}.0"
