"""Setting up, running and unloading an entry."""

from datetime import UTC, datetime
from unittest.mock import patch

from aioboneio import CannotConnect, Disconnected, InvalidAuth, Key, UnsupportedVersion
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import STATE_ON, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir

from custom_components.boneio.const import DOMAIN

from .conftest import SetupIntegration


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


async def test_invalid_auth_is_an_error(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    entry, fake = await setup_integration()
    fake.start_error = InvalidAuth("x")
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert not list(entry.async_get_active_flows(hass, {SOURCE_REAUTH}))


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
    fake.push(Disconnected(error=InvalidAuth("x"), retrying=False))
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR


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
