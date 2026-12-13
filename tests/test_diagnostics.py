"""Diagnostics of an entry."""

import json

from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.boneio.const import DOMAIN
from custom_components.boneio.diagnostics import async_get_config_entry_diagnostics

from .conftest import SetupIntegration


async def test_diagnostics_hide_the_key_and_the_authority(
    hass: HomeAssistant, hass_client: ClientSessionGenerator, setup_integration: SetupIntegration
) -> None:
    entry, fake = await setup_integration()
    hass.config_entries.async_update_entry(entry, data={**entry.data, "trust": "pinned", "ca": "Q0EtQllURVM="})
    diagnostics = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    text = json.dumps(diagnostics)
    assert "secret1" not in text and "key1" not in text and "Q0EtQllURVM=" not in text
    assert diagnostics["entry"]["host"] == "blk_test01.local"
    assert diagnostics["hello"]["serial"] == "blk_test01"
    assert diagnostics["connected"] is True and diagnostics["ready"] is True
    assert diagnostics["entities_per_platform"]["cover"] >= 1
    assert diagnostics["devices_per_kind"]["controller"] == 1
    cover = next(e for e in diagnostics["entities"] if e["id"] == "boneio_blk_test01_coverc2")
    assert cover["state"] == {"state": "open", "position": 40, "tilt": 70}
    assert "open" in cover["commands"]
    assert diagnostics["areas_differing"] == []
    assert len(diagnostics["entities"]) == len(fake.entities)


async def test_diagnostics_of_an_entry_without_a_hub(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="blk_test01",
        data={"host": "ctl.local", "port": 8443, "trust": "pinned", "ca": "Q0E=", "key": {"secret": "s3"}},
    )
    entry.add_to_hass(hass)
    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert diagnostics["entry"]["host"] == "ctl.local"
    assert "s3" not in json.dumps(diagnostics) and "hello" not in diagnostics
