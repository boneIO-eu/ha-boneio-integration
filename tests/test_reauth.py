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
    NotEnabled,
    PairingError,
    PairingOffer,
    comparison_code,
)
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.boneio.const import DOMAIN

from .conftest import CODES_OK, DER, HELLO, KEY, SetupIntegration, offer

NEW_KEY = {**KEY, "id": "key2", "secret": "secret2"}
OLD_DER = b"\x30\x03old"
LOGIN = {"username": "admin", "password": "hunter2-not-for-logs"}


class Flow:
    """The pairing functions of the config flow, patched."""

    def __init__(self, fetch: AsyncMock, create: AsyncMock, client: MagicMock) -> None:
        self.fetch, self.create, self.client = fetch, create, client


@pytest.fixture
def flow() -> Iterator[Flow]:
    client = MagicMock()
    client.hello = replace(HELLO, serial="blk_test01")
    client.start = AsyncMock()
    client.stop = AsyncMock()
    with (
        patch("custom_components.boneio.config_flow.fetch_pairing", AsyncMock(return_value=offer())) as fetch,
        patch(
            "custom_components.boneio.config_flow.create_key", AsyncMock(return_value=Key.from_dict(NEW_KEY))
        ) as create,
        patch("custom_components.boneio.config_flow.Client", return_value=client),
    ):
        yield Flow(fetch, create, client)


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


async def test_revoked_key_starts_reauth(hass: HomeAssistant, setup_integration: SetupIntegration, flow: Flow) -> None:
    entry, fake = await setup_integration()
    fake.start_error = InvalidAuth("x")
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert len(reauth_flows(hass, entry)) == 1


async def test_same_authority_asks_only_for_the_password(hass: HomeAssistant, flow: Flow, setup_ok: AsyncMock) -> None:
    entry = pinned_entry(hass)
    result = await entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_credentials"
    result = await _submit(hass, result, LOGIN)
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data["key"] == NEW_KEY
    assert entry.data["ca"] == b64encode(DER).decode()
    assert entry.state is ConfigEntryState.LOADED
    assert setup_ok.await_count == 1
    assert flow.client.stop.await_count == 1


async def test_changed_authority_shows_both_codes(hass: HomeAssistant, flow: Flow, setup_ok: AsyncMock) -> None:
    entry = pinned_entry(hass, OLD_DER)
    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_code"
    placeholders = result["description_placeholders"]
    assert placeholders["old_code"] == comparison_code(OLD_DER)
    assert placeholders["new_code"] == "ABCD-1234"
    assert flow.create.await_count == 0
    result = await _submit(hass, result, CODES_OK)
    assert result["step_id"] == "reauth_credentials"
    assert flow.create.await_count == 0

    result = await _submit(hass, result, LOGIN)
    await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"
    assert entry.data["ca"] == b64encode(DER).decode()
    assert entry.data["key"] == NEW_KEY
    assert flow.create.await_count == 1


async def test_credentials_posted_to_the_code_step_confirm_nothing(
    hass: HomeAssistant, flow: Flow, setup_ok: AsyncMock
) -> None:
    entry = pinned_entry(hass, OLD_DER)
    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_code"
    with pytest.raises(InvalidData):
        await _submit(hass, result, LOGIN)
    handler = hass.config_entries.flow._progress[result["flow_id"]]
    assert handler.cur_step["step_id"] == "reauth_code"
    assert (await handler.async_step_reauth_credentials(LOGIN))["reason"] == "untrusted"
    assert flow.create.await_count == 0


@pytest.mark.parametrize(
    ("trust", "stored", "answer", "step_id"),
    [
        ("pinned", OLD_DER, "pinned", "reauth_code"),
        ("hostname", None, "pinned", "reauth_code_new_only"),
        ("pinned", OLD_DER, "hostname", "reauth_code_old_only"),
    ],
)
async def test_stale_post_of_the_error_form_confirms_no_code(
    hass: HomeAssistant,
    flow: Flow,
    setup_ok: AsyncMock,
    trust: str,
    stored: bytes | None,
    answer: str,
    step_id: str,
) -> None:
    """Another view re-runs the step by its GET and reaches the codes; the error form's empty post confirms nothing."""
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
    flow.fetch.side_effect = CannotConnect()
    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    flow.fetch.side_effect = None
    flow.fetch.return_value = offer(answer)
    assert (await hass.config_entries.flow.async_configure(result["flow_id"]))["step_id"] == step_id
    with pytest.raises(InvalidData):
        await _submit(hass, result, {})
    handler = hass.config_entries.flow._progress[result["flow_id"]]
    assert handler.cur_step["step_id"] == step_id
    assert (await handler.async_step_reauth_credentials(LOGIN))["reason"] == "untrusted"
    assert flow.create.await_count == 0


async def test_an_unticked_box_confirms_no_code(hass: HomeAssistant, flow: Flow, setup_ok: AsyncMock) -> None:
    entry = pinned_entry(hass, OLD_DER)
    result = await entry.start_reauth_flow(hass)
    result = await _submit(hass, result, {"codes_match": False})
    assert result["step_id"] == "reauth_code"
    assert result["errors"] == {"base": "codes_not_confirmed"}
    handler = hass.config_entries.flow._progress[result["flow_id"]]
    assert (await handler.async_step_reauth_credentials(LOGIN))["reason"] == "untrusted"
    assert (await _submit(hass, result, CODES_OK))["step_id"] == "reauth_credentials"
    assert flow.create.await_count == 0


async def _two_concurrent_fetches(
    hass: HomeAssistant, flow: Flow, entry: MockConfigEntry, first_offer: PairingOffer, second_offer: PairingOffer
) -> tuple[Any, Any]:
    """Run ``reauth_confirm`` twice at once, the fetches answering ``first_offer`` then ``second_offer`` in turn."""
    flow.fetch.side_effect = CannotConnect()
    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    answers: list[asyncio.Future[PairingOffer]] = [hass.loop.create_future(), hass.loop.create_future()]
    pending = iter(answers)

    async def fetch(*args: Any, **kwargs: Any) -> PairingOffer:
        return await next(pending)

    flow.fetch.side_effect = fetch
    first = hass.async_create_task(_submit(hass, result))
    second = hass.async_create_task(_submit(hass, result))
    await asyncio.sleep(0)
    answers[0].set_result(first_offer)
    first_result = await first
    answers[1].set_result(second_offer)
    return first_result, await second


async def test_concurrent_offers_confirm_only_the_one_shown(
    hass: HomeAssistant, flow: Flow, setup_ok: AsyncMock
) -> None:
    """The first offer to arrive is the attempt's only one: every tab shows its codes, and only it gets the password."""
    entry = pinned_entry(hass, OLD_DER)
    genuine = offer()
    other = replace(offer(), ca=b"\x30\x03evil", code="BBBB-2222")
    tab1, tab2 = await _two_concurrent_fetches(hass, flow, entry, genuine, other)
    for shown in (tab1, tab2):
        assert shown["step_id"] == "reauth_code"
        assert shown["description_placeholders"]["new_code"] == "ABCD-1234"
    assert flow.create.await_count == 0

    # The person compares the codes in the first tab and confirms there.
    result = await _submit(hass, await _submit(hass, tab1, CODES_OK), LOGIN)
    await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"
    assert flow.create.await_count == 1
    assert flow.create.call_args.args[1] is genuine
    assert entry.data["ca"] == b64encode(DER).decode()


async def test_concurrent_offers_after_the_entry_authority_ask_only_for_its_password(
    hass: HomeAssistant, flow: Flow, setup_ok: AsyncMock
) -> None:
    entry = pinned_entry(hass)
    genuine = offer()
    other = replace(offer(), ca=OLD_DER, code="BBBB-2222")
    tab1, tab2 = await _two_concurrent_fetches(hass, flow, entry, genuine, other)
    assert tab1["step_id"] == tab2["step_id"] == "reauth_credentials"
    result = await _submit(hass, tab1, LOGIN)
    await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"
    assert flow.create.await_count == 1
    assert flow.create.call_args.args[1] is genuine


async def test_password_step_needs_a_trusted_offer(hass: HomeAssistant, flow: Flow, setup_ok: AsyncMock) -> None:
    entry = pinned_entry(hass, OLD_DER)
    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_code"
    handler = hass.config_entries.flow._progress[result["flow_id"]]
    result = await handler.async_step_reauth_credentials(LOGIN)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "untrusted"
    assert flow.create.await_count == 0


async def test_pinned_to_hostname_shows_the_old_code_only(hass: HomeAssistant, flow: Flow, setup_ok: AsyncMock) -> None:
    flow.fetch.return_value = offer("hostname")
    entry = pinned_entry(hass, OLD_DER)
    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_code_old_only"
    assert result["description_placeholders"]["old_code"] == comparison_code(OLD_DER)
    assert "new_code" not in result["description_placeholders"]
    assert flow.create.await_count == 0
    result = await _submit(hass, await _submit(hass, result, CODES_OK), LOGIN)
    await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"
    assert (entry.data["trust"], entry.data["ca"]) == ("hostname", None)


async def test_no_password_after_certificate_or_pairing_error(
    hass: HomeAssistant, flow: Flow, setup_ok: AsyncMock
) -> None:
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
    assert flow.create.call_count == 0
    assert flow.client.start.await_count == 0


async def test_failed_offer_can_be_retried(hass: HomeAssistant, flow: Flow, setup_ok: AsyncMock) -> None:
    entry = pinned_entry(hass)
    flow.fetch.side_effect = CannotConnect()
    result = await entry.start_reauth_flow(hass)
    assert result["errors"] == {"base": "cannot_connect"}
    flow.fetch.side_effect = None
    result = await _submit(hass, result)
    assert result["step_id"] == "reauth_credentials"


async def test_reauth_on_another_controller_changes_nothing(
    hass: HomeAssistant, flow: Flow, setup_ok: AsyncMock
) -> None:
    flow.client.hello = HELLO
    entry = pinned_entry(hass, OLD_DER)
    before = dict(entry.data)
    result = await entry.start_reauth_flow(hass)
    result = await _submit(hass, await _submit(hass, result, CODES_OK), LOGIN)
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_device"
    assert result["description_placeholders"]["name"] == flow.create.call_args.kwargs["name"]
    assert dict(entry.data) == before
    assert setup_ok.await_count == 0


async def test_connection_error_after_the_new_key_names_it(
    hass: HomeAssistant, flow: Flow, setup_ok: AsyncMock
) -> None:
    flow.client.start.side_effect = CannotConnect()
    entry = pinned_entry(hass)
    before = dict(entry.data)
    result = await _submit(hass, await entry.start_reauth_flow(hass), LOGIN)
    assert result["reason"] == "key_left_cannot_connect"
    assert result["description_placeholders"]["name"] == flow.create.call_args.kwargs["name"]
    assert dict(entry.data) == before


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


async def test_hostname_trust_to_pinned(hass: HomeAssistant, flow: Flow, setup_ok: AsyncMock) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="blk_test01",
        title="Kitchen",
        data={"host": "ctl.local", "port": 8443, "trust": "hostname", "ca": None, "key": KEY},
    )
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_code_new_only"
    assert result["description_placeholders"]["new_code"] == "ABCD-1234"
    assert "old_code" not in result["description_placeholders"]
    assert flow.create.await_count == 0
    result = await _submit(hass, await _submit(hass, result, CODES_OK), LOGIN)
    await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"
    assert (entry.data["trust"], entry.data["ca"]) == ("pinned", b64encode(DER).decode())
