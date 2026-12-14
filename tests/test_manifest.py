"""Manifest, catalogue and brand file tests."""

import json
import re
import struct
from pathlib import Path

from homeassistant.core import HomeAssistant
from homeassistant.loader import async_get_integration

ROOT = Path(__file__).parent.parent
BRAND = ROOT / "custom_components" / "boneio" / "brand"


def png_size(path: Path) -> tuple[int, int]:
    """Width and height from the PNG header."""
    header = path.read_bytes()[:24]
    assert header[:8] == b"\x89PNG\r\n\x1a\n", path
    return struct.unpack(">II", header[16:24])


async def test_manifest_loads(hass: HomeAssistant) -> None:
    """The integration is discoverable with its version and library requirement."""
    integration = await async_get_integration(hass, "boneio")
    assert integration.version is not None
    assert str(integration.version) == "0.6.0"
    assert integration.requirements == ["aioboneio==0.3.0"]
    assert integration.issue_tracker is not None
    assert integration.issue_tracker.endswith("/issues")


def test_hacs_json_names_the_minimum_home_assistant() -> None:
    """The catalogue's minimum Home Assistant is the one the readme asks for."""
    hacs = json.loads((ROOT / "hacs.json").read_text())
    assert hacs["name"]
    minimum = re.search(r"Home Assistant (\d{4}\.\d+) or newer", (ROOT / "README.md").read_text())
    assert minimum is not None
    assert hacs["homeassistant"] == f"{minimum.group(1)}.0"


def test_brand_files_fit_the_catalogue() -> None:
    """Every brand file is a PNG; icons are square, logos have a shortest side in the allowed range."""
    files = {path.name for path in BRAND.glob("*")}
    assert {"icon.png", "icon@2x.png", "logo.png", "logo@2x.png", "dark_logo.png", "dark_logo@2x.png"} <= files
    for name in files:
        width, height = png_size(BRAND / name)
        scale = 2 if "@2x" in name else 1
        if name.startswith("icon"):
            assert (width, height) == (256 * scale, 256 * scale), name
        else:
            assert (128 * scale) <= min(width, height) <= (256 * scale), name
