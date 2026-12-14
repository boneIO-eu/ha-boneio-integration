"""Re-authentication: a refused key, or a controller whose certificate authority changed."""

from __future__ import annotations

import asyncio
from base64 import b64encode
from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aioboneio import (
    CannotConnect,
    CertificateError,
    Disconnected,
    InvalidAuth,
    Key,
    NoPairingCode,
    NotEnabled,
    PairingError,
    PairingNotSupported,
    PairingOffer,
    RateLimited,
    WrongCode,
)
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.boneio.const import DOMAIN

from .conftest import CODES_OK, COMPARISON, DER, HELLO, KEY, PAIRING_CODE, PASTED_KEY, SetupIntegration, offer

NEW_KEY = {**KEY, "id": "key2", "secret": "secret2"}
OLD_DER = b"\x30\x03old"
CODE = {"code": PAIRING_CODE}
KEYS = {"integration_key": PASTED_KEY}


class Flow:
    """The pairing functions of the config flow, patched."""

    def __init__(self, fetch: AsyncMock, pair: AsyncMock, exchange: AsyncMock, client: MagicMock) -> None:
        self.fetch, self.pair, self.exchange, self.client = fetch, pair, exchange, client


@pytest.fixture
def flow() -> Iterator[Flow]:
    client = MagicMock()
    client.hello = replace(HELLO, serial="blk_test01")
    client.start = AsyncMock()
    client.stop = AsyncMock()
    with (
        patch("custom_components.boneio.config_flow.fetch_pairing", AsyncMock(return_value=offer())) as fetch,
        patch(
            "custom_components.boneio.config_flow.pair_with_code", AsyncMock(return_value=Key.from_dict(NEW_KEY))
        ) as pair,
        patch(
            "custom_components.boneio.config_flow.exchange_key",
            AsyncMock(return_value=(HELLO, Key.from_dict(NEW_KEY))),
        ) as exchange,
        patch("custom_components.boneio.config_flow.Client", return_value=client),
    ):
        yield Flow(fetch, pair, exchange, client)


@pytest.fixture
def hub_fetch() -> Iterator[AsyncMock]:
    with patch("custom_components.boneio.hub.fetch_pairing", AsyncMock(return_value=offer("hostname"))) as fetch:
        yield fetch


def pinned_entry(hass: HomeAssistant, der: bytes = DER) -> MockConfigEntry:
    """An entry pinned to ``der``, added but not set up; its setup is patched to succeed."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="blk_test01",
        title="Kitchen",
        data={"host": "ctl.local", "port": 8443, "trust": "pinned", "ca": b64encode(der).decode(), "key": KEY},
    )
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
def setup_ok() -> Iterator[AsyncMock]:
    with patch("custom_components.boneio.async_setup_entry", return_value=True) as setup:
        yield setup


def reauth_flows(hass: HomeAssistant, entry: MockConfigEntry) -> list[Any]:
    return list(entry.async_get_active_flows(hass, {SOURCE_REAUTH}))


async def _submit(hass: HomeAssistant, result: Any, user_input: dict[str, Any] | None = None) -> Any:
    return await hass.config_entries.flow.async_configure(result["flow_id"], user_input or {})


async def _menu(hass: HomeAssistant, entry: MockConfigEntry, option: str) -> Any:
    """Start the re-authentication and choose ``option`` from its menu."""
    result = await entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "reauth_confirm"
    assert result["menu_options"] == ["reauth_pair", "reauth_key"]
    result = await _submit(hass, result, {"next_step_id": option})
    assert result["step_id"] == option
    return result


async def test_revoked_key_starts_reauth(hass: HomeAssistant, setup_integration: SetupIntegration, flow: Flow) -> None:
    entry, fake = await setup_integration()
    fake.start_error = InvalidAuth("x")
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert len(reauth_flows(hass, entry)) == 1


async def test_pair_with_the_same_authority(hass: HomeAssistant, flow: Flow, setup_ok: AsyncMock) -> None:
    entry = pinned_entry(hass)
    result = await _menu(hass, entry, "reauth_pair")
    assert set(result["data_schema"].schema) == {"code"}
    result = await _submit(hass, result, CODE)
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data["key"] == NEW_KEY
    assert entry.data["ca"] == b64encode(DER).decode()
    assert entry.state is ConfigEntryState.LOADED
    assert setup_ok.await_count == 1
    assert flow.client.stop.await_count == 1
    assert flow.pair.call_args.kwargs["name"].startswith("Home Assistant (")


async def test_pair_stores_the_new_authority(hass: HomeAssistant, flow: Flow, setup_ok: AsyncMock) -> None:
    """The code vouches for the new authority: no comparison step, the offer's authority is saved."""
    entry = pinned_entry(hass, OLD_DER)
    result = await _menu(hass, entry, "reauth_pair")
    assert flow.pair.await_count == 0
    result = await _submit(hass, result, CODE)
    await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"
    assert entry.data["ca"] == b64encode(DER).decode()
    assert entry.data["trust"] == "pinned"
    assert entry.data["key"] == NEW_KEY
    assert flow.pair.call_args.args[1] is flow.fetch.return_value
    assert flow.pair.call_args.args[2] == PAIRING_CODE


@pytest.mark.parametrize(
    ("stored", "trust", "answer", "ca"),
    [
        (None, "hostname", "pinned", b64encode(DER).decode()),
        (OLD_DER, "pinned", "hostname", None),
    ],
)
async def test_pair_follows_a_change_of_trust(
    hass: HomeAssistant,
    flow: Flow,
    setup_ok: AsyncMock,
    stored: bytes | None,
    trust: str,
    answer: str,
    ca: str | None,
) -> None:
    flow.fetch.return_value = offer(answer)
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="blk_test01",
        title="Kitchen",
        data={
            "host": "ctl.local",
            "port": 8443,
            "trust": trust,
            "ca": b64encode(stored).decode() if stored else None,
            "key": KEY,
        },
    )
    entry.add_to_hass(hass)
    result = await _submit(hass, await _menu(hass, entry, "reauth_pair"), CODE)
    await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"
    assert (entry.data["trust"], entry.data["ca"]) == (answer, ca)


async def test_comparison_code_pasted_is_refused(hass: HomeAssistant, flow: Flow, setup_ok: AsyncMock) -> None:
    entry = pinned_entry(hass)
    result = await _submit(hass, await _menu(hass, entry, "reauth_pair"), {"code": COMPARISON})
    assert result["step_id"] == "reauth_pair"
    assert result["errors"] == {"base": "comparison_code_pasted"}
    assert flow.pair.await_count == 0
    assert (await _submit(hass, result, CODE))["reason"] == "reauth_successful"


async def test_invalid_code_sends_nothing(hass: HomeAssistant, flow: Flow, setup_ok: AsyncMock) -> None:
    entry = pinned_entry(hass)
    result = await _submit(hass, await _menu(hass, entry, "reauth_pair"), {"code": "nope"})
    assert result["errors"] == {"code": "invalid_code"}
    assert flow.pair.await_count == 0


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (WrongCode(), "wrong_code"),
        (NoPairingCode(), "no_pairing_code"),
        (PairingNotSupported(), "update_controller"),
        (RateLimited(), "rate_limited"),
        (CannotConnect(), "cannot_connect"),
    ],
)
async def test_code_errors_then_success(
    hass: HomeAssistant, flow: Flow, setup_ok: AsyncMock, error: Exception, code: str
) -> None:
    entry = pinned_entry(hass)
    flow.pair.side_effect = error
    result = await _submit(hass, await _menu(hass, entry, "reauth_pair"), CODE)
    assert result["step_id"] == "reauth_pair"
    assert result["errors"] == {"base": code}
    flow.pair.side_effect = None
    flow.pair.return_value = Key.from_dict(NEW_KEY)
    assert (await _submit(hass, result, CODE))["reason"] == "reauth_successful"


async def test_wrong_proof_aborts_and_changes_nothing(hass: HomeAssistant, flow: Flow, setup_ok: AsyncMock) -> None:
    entry = pinned_entry(hass, OLD_DER)
    before = dict(entry.data)
    flow.pair.side_effect = PairingError("bad proof")
    result = await _submit(hass, await _menu(hass, entry, "reauth_pair"), CODE)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "pairing_failed"
    assert dict(entry.data) == before
    assert flow.client.start.await_count == 0


async def test_pair_step_needs_an_offer(hass: HomeAssistant, flow: Flow, setup_ok: AsyncMock) -> None:
    entry = pinned_entry(hass)
    flow.fetch.side_effect = CannotConnect()
    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    handler = hass.config_entries.flow._progress[result["flow_id"]]
    assert (await handler.async_step_reauth_pair(CODE))["reason"] == "untrusted"
    assert (await handler.async_step_reauth_key(KEYS))["reason"] == "untrusted"
    assert flow.pair.await_count == 0


# The integration key


async def test_key_with_the_same_authority_goes_straight_to_the_key(
    hass: HomeAssistant, flow: Flow, setup_ok: AsyncMock
) -> None:
    entry = pinned_entry(hass)
    result = await entry.start_reauth_flow(hass)
    result = await _submit(hass, result, {"next_step_id": "reauth_key"})
    assert result["step_id"] == "key"
    result = await _submit(hass, result, KEYS)
    await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"
    assert entry.data["key"] == NEW_KEY
    assert flow.exchange.call_args.args[2] == PASTED_KEY
    assert flow.pair.await_count == 0


async def test_key_with_a_new_authority_compares_the_code_first(
    hass: HomeAssistant, flow: Flow, setup_ok: AsyncMock
) -> None:
    entry = pinned_entry(hass, OLD_DER)
    result = await entry.start_reauth_flow(hass)
    result = await _submit(hass, result, {"next_step_id": "reauth_key"})
    assert result["step_id"] == "key_code"
    assert result["description_placeholders"]["code"] == COMPARISON
    assert flow.exchange.await_count == 0
    handler = hass.config_entries.flow._progress[result["flow_id"]]
    assert (await handler.async_step_key(KEYS))["reason"] == "untrusted"
    result = await _submit(hass, result, {"codes_match": False})
    assert result["errors"] == {"base": "codes_not_confirmed"}
    result = await _submit(hass, result, CODES_OK)
    assert result["step_id"] == "key"
    result = await _submit(hass, result, KEYS)
    await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"
    assert entry.data["ca"] == b64encode(DER).decode()
    assert entry.data["key"] == NEW_KEY
    assert flow.exchange.await_count == 1


async def test_key_error_shows_the_form_again(hass: HomeAssistant, flow: Flow, setup_ok: AsyncMock) -> None:
    entry = pinned_entry(hass)
    flow.exchange.side_effect = InvalidAuth()
    result = await _submit(hass, await entry.start_reauth_flow(hass), {"next_step_id": "reauth_key"})
    result = await _submit(hass, result, KEYS)
    assert result["step_id"] == "key"
    assert result["errors"] == {"base": "invalid_key"}


# What the new key leads to


async def test_reauth_on_another_controller_changes_nothing(
    hass: HomeAssistant, flow: Flow, setup_ok: AsyncMock
) -> None:
    flow.client.hello = HELLO
    entry = pinned_entry(hass, OLD_DER)
    before = dict(entry.data)
    result = await _submit(hass, await _menu(hass, entry, "reauth_pair"), CODE)
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_device"
    assert result["description_placeholders"]["name"] == flow.pair.call_args.kwargs["name"]
    assert dict(entry.data) == before
    assert setup_ok.await_count == 0


async def test_connection_error_after_the_new_key_names_it(
    hass: HomeAssistant, flow: Flow, setup_ok: AsyncMock
) -> None:
    flow.client.start.side_effect = CannotConnect()
    entry = pinned_entry(hass)
    before = dict(entry.data)
    result = await _submit(hass, await _menu(hass, entry, "reauth_pair"), CODE)
    assert result["reason"] == "key_left_cannot_connect"
    assert result["description_placeholders"]["name"] == flow.pair.call_args.kwargs["name"]
    assert dict(entry.data) == before


async def test_no_code_after_certificate_or_pairing_error(hass: HomeAssistant, flow: Flow, setup_ok: AsyncMock) -> None:
    entry = pinned_entry(hass)
    flow.fetch.side_effect = CertificateError()
    result = await entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": "reauth_certificate"}
    flow.fetch.side_effect = PairingError("bad")
    result = await _submit(hass, result)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "untrusted"
    assert flow.pair.call_count == 0
    assert flow.client.start.await_count == 0


async def test_failed_offer_can_be_retried(hass: HomeAssistant, flow: Flow, setup_ok: AsyncMock) -> None:
    entry = pinned_entry(hass)
    flow.fetch.side_effect = CannotConnect()
    result = await entry.start_reauth_flow(hass)
    assert result["errors"] == {"base": "cannot_connect"}
    flow.fetch.side_effect = None
    result = await _submit(hass, result)
    assert result["type"] is FlowResultType.MENU


async def test_concurrent_offers_use_the_first_one(hass: HomeAssistant, flow: Flow, setup_ok: AsyncMock) -> None:
    """The first offer to arrive is the attempt's only one: the code goes to it, and its authority is stored."""
    entry = pinned_entry(hass, OLD_DER)
    genuine = offer()
    other = replace(offer(), ca=b"\x30\x03evil")
    flow.fetch.side_effect = CannotConnect()
    result = await entry.start_reauth_flow(hass)
    answers: list[asyncio.Future[PairingOffer]] = [hass.loop.create_future(), hass.loop.create_future()]
    pending = iter(answers)

    async def fetch(*args: Any, **kwargs: Any) -> PairingOffer:
        return await next(pending)

    flow.fetch.side_effect = fetch
    first = hass.async_create_task(_submit(hass, result))
    second = hass.async_create_task(_submit(hass, result))
    await asyncio.sleep(0)
    answers[0].set_result(genuine)
    tab1 = await first
    answers[1].set_result(other)
    tab2 = await second
    assert tab1["type"] is tab2["type"] is FlowResultType.MENU

    result = await _submit(hass, await _submit(hass, tab2, {"next_step_id": "reauth_pair"}), CODE)
    await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"
    assert flow.pair.call_args.args[1] is genuine
    assert entry.data["ca"] == b64encode(DER).decode()


async def test_certificate_error_with_same_authority_keeps_retrying(
    hass: HomeAssistant, setup_integration: SetupIntegration, hub_fetch: AsyncMock, flow: Flow
) -> None:
    entry, fake = await setup_integration()
    fake.start_error = CertificateError()
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert hub_fetch.await_count == 1
    assert hub_fetch.call_args.args[1:] == ("blk_test01.local", 8443)
    assert not reauth_flows(hass, entry)


async def test_certificate_error_with_failed_offer_keeps_retrying(
    hass: HomeAssistant, setup_integration: SetupIntegration, hub_fetch: AsyncMock, flow: Flow
) -> None:
    entry, fake = await setup_integration()
    fake.start_error = CertificateError()
    hub_fetch.side_effect = CertificateError()
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert not reauth_flows(hass, entry)


async def test_certificate_error_with_new_authority_starts_reauth(
    hass: HomeAssistant, setup_integration: SetupIntegration, hub_fetch: AsyncMock, flow: Flow
) -> None:
    entry, fake = await setup_integration()
    fake.start_error = CertificateError()
    hub_fetch.return_value = offer("pinned")
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert len(reauth_flows(hass, entry)) == 1


async def test_authority_change_while_running(
    hass: HomeAssistant, setup_integration: SetupIntegration, hub_fetch: AsyncMock, flow: Flow
) -> None:
    """A certificate error told while running sets the entry up again, once; its start finds the new authority."""
    entry, fake = await setup_integration()
    fake.start_error = CertificateError()
    hub_fetch.return_value = offer("pinned")
    fake.push(Disconnected(error=CertificateError(), retrying=True))
    await hass.async_block_till_done()
    assert fake.stops == 1
    assert hub_fetch.await_count == 1
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert len(reauth_flows(hass, entry)) == 1


@pytest.mark.parametrize("answer", [offer("hostname"), NotEnabled()], ids=["same_authority", "failed_offer"])
async def test_certificate_error_while_running_without_a_new_authority_retries(
    hass: HomeAssistant, setup_integration: SetupIntegration, hub_fetch: AsyncMock, flow: Flow, answer: Any
) -> None:
    entry, fake = await setup_integration()
    fake.start_error = CertificateError()
    if isinstance(answer, Exception):
        hub_fetch.side_effect = answer
    else:
        hub_fetch.return_value = answer
    fake.push(Disconnected(error=CertificateError(), retrying=True))
    await hass.async_block_till_done()
    assert fake.stops == 1
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert not reauth_flows(hass, entry)


async def test_setup_retry_checks_the_authority_again(
    hass: HomeAssistant, setup_integration: SetupIntegration, hub_fetch: AsyncMock, flow: Flow
) -> None:
    """The first attempt cannot fetch the offer; Home Assistant's next attempt finds the new authority."""
    entry, fake = await setup_integration()
    fake.start_error = CertificateError()
    hub_fetch.side_effect = NotEnabled()
    fake.push(Disconnected(error=CertificateError(), retrying=True))
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert not reauth_flows(hass, entry)

    hub_fetch.side_effect = None
    hub_fetch.return_value = offer("pinned")
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=5))
    await hass.async_block_till_done()
    assert hub_fetch.await_count == 2
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert len(reauth_flows(hass, entry)) == 1
