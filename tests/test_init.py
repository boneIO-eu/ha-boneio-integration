"""Setting up, running and unloading an entry."""

import logging
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from aioboneio import (
    CannotConnect,
    Connected,
    Disconnected,
    Forbidden,
    InvalidAuth,
    Key,
    SnapshotLoaded,
    UnsupportedVersion,
)
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir

from custom_components.boneio import async_remove_config_entry_device
from custom_components.boneio.const import DOMAIN

from .conftest import SetupIntegration, offer, snapshot_for


def entity_id(hass: HomeAssistant, domain: str, unique_id: str) -> str | None:
    return er.async_get(hass).async_get_entity_id(domain, DOMAIN, unique_id)


async def test_setup_and_unload(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    entry, fake = await setup_integration()
    assert entry.state is ConfigEntryState.LOADED
    assert (fake.host, fake.port) == ("blk_test01.local", 8443)
    assert fake.key == Key.from_dict(entry.data["key"])

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert fake.stops == 1


async def test_cannot_connect_retries(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    entry, fake = await setup_integration()
    fake.start_error = CannotConnect("x")
    await hass.config_entries.async_reload(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_unsupported_version_raises_an_issue(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    entry, fake = await setup_integration()
    issue_id = f"unsupported_version_{entry.entry_id}"
    fake.start_error = UnsupportedVersion(2, 2)
    await hass.config_entries.async_reload(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.translation_key == "unsupported_version"
    assert issue.severity is ir.IssueSeverity.ERROR
    assert not issue.is_fixable
    assert issue.translation_placeholders == {"name": entry.title}

    fake.start_error = None
    await hass.config_entries.async_reload(entry.entry_id)
    assert entry.state is ConfigEntryState.LOADED
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None


async def test_final_disconnect_reloads(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    entry, fake = await setup_integration()
    fake.start_error = InvalidAuth("x")
    with patch("custom_components.boneio.config_flow.fetch_pairing", AsyncMock(return_value=offer("hostname"))):
        fake.push(Disconnected(error=InvalidAuth("x"), retrying=False))
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert len(list(entry.async_get_active_flows(hass, {SOURCE_REAUTH}))) == 1


async def test_new_key_is_stored_without_reload(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    entry, fake = await setup_integration()
    before = dict(entry.data)
    new = Key(
        id="key2",
        secret="secret2",
        created_at=datetime(2027, 11, 1, tzinfo=UTC),
        expires_at=datetime(2028, 11, 1, tzinfo=UTC),
    )
    assert fake.on_new_key is not None
    await fake.on_new_key(new)
    await hass.async_block_till_done()

    assert entry.data["key"] == new.to_dict()
    assert {**entry.data, "key": None} == {**before, "key": None}
    assert fake.stops == 0
    assert entry.state is ConfigEntryState.LOADED


async def test_two_controllers_are_independent(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    _, fake_a = await setup_integration(serial="blk_a")
    _, fake_b = await setup_integration(serial="blk_b")
    switch_a = entity_id(hass, "switch", "boneio_blk_a_outputout1")
    switch_b = entity_id(hass, "switch", "boneio_blk_b_outputout1")
    assert switch_a is not None and switch_b is not None

    fake_a.push(Disconnected(error=CannotConnect("x"), retrying=True))
    await hass.async_block_till_done()
    assert (state_a := hass.states.get(switch_a)) is not None and state_a.state == STATE_UNAVAILABLE
    assert (state_b := hass.states.get(switch_b)) is not None and state_b.state == STATE_ON

    await hass.services.async_call("switch", "turn_off", {"entity_id": switch_b}, blocking=True)
    assert fake_b.commands == [("boneio_blk_b_outputout1", "turn_off", {})]
    assert fake_a.commands == []


async def test_unknown_platform_and_kind_do_not_break_setup(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    entry, _ = await setup_integration()
    assert entry.state is ConfigEntryState.LOADED
    for unique_id in (
        "boneio_blk_test01_outputout1",
        "boneio_blk_test01_outputout2",
        "boneio_blk_test01_outputout3",
        "boneio_blk_test01_gateway_gw1_permit_join",
    ):
        switch = entity_id(hass, "switch", unique_id)
        assert switch is not None and hass.states.get(switch) is not None
    assert entity_id(hass, "siren", "boneio_blk_test01_sirensiren1") is None


async def test_failed_platform_setup_stops_the_client(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    with patch.object(hass.config_entries, "async_forward_entry_setups", side_effect=RuntimeError("boom")):
        entry, fake = await setup_integration()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert fake.stops == 1


async def test_removed_entry_takes_its_issue_along(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    entry, fake = await setup_integration()
    fake.start_error = UnsupportedVersion(2, 2)
    await hass.config_entries.async_reload(entry.entry_id)
    registry = ir.async_get(hass)
    assert registry.async_get_issue(DOMAIN, f"unsupported_version_{entry.entry_id}") is not None

    await hass.config_entries.async_remove(entry.entry_id)
    assert registry.async_get_issue(DOMAIN, f"unsupported_version_{entry.entry_id}") is None


async def test_hub_stops_before_platforms_unload(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    entry, fake = await setup_integration()
    hub = entry.runtime_data
    real = hass.config_entries.async_unload_platforms
    handed: list[int] = []

    async def unload_platforms(*args: Any, **kwargs: Any) -> bool:
        snapshot = snapshot_for("blk_test01")
        snapshot["entities"].append({**snapshot["entities"][0], "id": "boneio_blk_test01_late", "name": "Late"})
        fake.load(snapshot)
        before = len(hub.handed)
        fake.push(SnapshotLoaded())
        handed.append(len(hub.handed) - before)
        return await real(*args, **kwargs)

    with patch.object(hass.config_entries, "async_unload_platforms", unload_platforms):
        assert await hass.config_entries.async_unload(entry.entry_id)
    assert handed == [0]


async def test_skipped_platform_is_logged_once(
    hass: HomeAssistant, setup_integration: SetupIntegration, caplog: pytest.LogCaptureFixture
) -> None:
    _, fake = await setup_integration()
    caplog.set_level(logging.DEBUG, logger="custom_components.boneio")
    fake.push(SnapshotLoaded())
    fake.push(SnapshotLoaded())
    assert sum("siren" in r.getMessage() for r in caplog.records if r.levelno == logging.DEBUG) == 1


async def test_skipped_platform_is_logged_after_platforms_are_set_up(
    hass: HomeAssistant, setup_integration: SetupIntegration, caplog: pytest.LogCaptureFixture
) -> None:
    """The first picture reports too, once, and never a platform the integration has."""
    caplog.set_level(logging.DEBUG, logger="custom_components.boneio")
    await setup_integration()
    skipped = [r.getMessage() for r in caplog.records if "not supported" in r.getMessage()]
    assert len(skipped) == 1 and "siren" in skipped[0]


async def test_device_can_be_removed_after_failed_setup(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    entry, fake = await setup_integration()
    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, "blk_test01_can_s1"), entry.entry_id)
    assert device is not None
    fake.start_error = UnsupportedVersion(2, 2)
    await hass.config_entries.async_reload(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert await async_remove_config_entry_device(hass, entry, device)


async def test_forbidden_raises_an_issue_until_connected(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    entry, fake = await setup_integration()
    fake.start_error = Forbidden("https_required")
    await hass.config_entries.async_reload(entry.entry_id)
    registry = ir.async_get(hass)
    issue = registry.async_get_issue(DOMAIN, f"api_refused_{entry.entry_id}")
    assert issue is not None
    assert issue.translation_key == "api_https_required"
    assert issue.translation_placeholders == {"name": "blk_test01", "code": "https_required"}
    assert entry.state is ConfigEntryState.SETUP_RETRY

    fake.start_error = None
    await hass.config_entries.async_reload(entry.entry_id)
    assert entry.state is ConfigEntryState.LOADED
    assert registry.async_get_issue(DOMAIN, f"api_refused_{entry.entry_id}") is None


async def test_forbidden_while_running_raises_an_issue_and_connecting_clears_it(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    entry, fake = await setup_integration()
    issue_id = f"api_refused_{entry.entry_id}"
    fake.push(Disconnected(error=Forbidden("native_api_off"), retrying=True))
    registry = ir.async_get(hass)
    issue = registry.async_get_issue(DOMAIN, issue_id)
    assert issue is not None and issue.translation_key == "api_refused"

    fake.push(Connected(hello=fake.hello))
    assert registry.async_get_issue(DOMAIN, issue_id) is None


async def test_removed_entry_takes_the_refused_issue_along(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    entry, fake = await setup_integration()
    fake.push(Disconnected(error=Forbidden("x"), retrying=True))
    await hass.config_entries.async_remove(entry.entry_id)
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"api_refused_{entry.entry_id}") is None
