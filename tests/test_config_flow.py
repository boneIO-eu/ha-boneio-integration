"""The config flow: pairing with a controller by its address and a pairing code."""

from __future__ import annotations

import asyncio
from base64 import b64encode
from dataclasses import replace
from typing import Any

import pytest
from aioboneio import (
    BoneIOError,
    CannotConnect,
    CertificateError,
    Forbidden,
    InvalidAuth,
    NoPairingCode,
    NotEnabled,
    NotReady,
    PairingError,
    PairingNotSupported,
    PairingOffer,
    RateLimited,
    UnsupportedVersion,
    WrongCode,
)
from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.boneio.const import DOMAIN

from .conftest import CODES_OK, COMPARISON, DER, KEY, PAIRING_CODE, PASTED_KEY, Mocks, offer

ADDRESS = {"host": "ctl.local", "port": 8443}
PAIR = {**ADDRESS, "code": PAIRING_CODE}


async def _start(hass: HomeAssistant, option: str | None = "pair", user_input: dict[str, Any] | None = None) -> Any:
    """The menu of ``user``, then the chosen option's form, then ``user_input`` submitted there."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "user"
    assert result["menu_options"] == ["pair", "key_address"]
    if option is None:
        return result
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": option})
    assert result["step_id"] == option
    if user_input is None:
        return result
    return await hass.config_entries.flow.async_configure(result["flow_id"], user_input)


async def _submit(hass: HomeAssistant, result: Any, user_input: dict[str, Any]) -> Any:
    return await hass.config_entries.flow.async_configure(result["flow_id"], user_input)


async def test_user_flow_pinned(hass: HomeAssistant, mocks: Mocks) -> None:
    result = await _start(hass, "pair", PAIR)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Kitchen"
    assert result["data"] == {
        "host": "ctl.local",
        "port": 8443,
        "trust": "pinned",
        "ca": b64encode(DER).decode(),
        "key": KEY,
    }
    assert result["result"].unique_id == "blk_new01"
    assert PAIRING_CODE not in repr(result["data"])
    _, kwargs = mocks.fetch.call_args
    assert kwargs["system_context"] is not None
    assert mocks.pair.call_args.args[2] == PAIRING_CODE
    assert mocks.pair.call_args.kwargs["name"].startswith("Home Assistant (")
    assert mocks.client.stop.await_count == 1


async def test_user_flow_hostname(hass: HomeAssistant, mocks: Mocks) -> None:
    mocks.fetch.return_value = offer("hostname")
    result = await _start(hass, "pair", PAIR)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["trust"] == "hostname"
    assert result["data"]["ca"] is None


async def test_the_pair_form_asks_for_the_code(hass: HomeAssistant, mocks: Mocks) -> None:
    result = await _start(hass, "pair")
    assert result["type"] is FlowResultType.FORM
    assert set(result["data_schema"].schema) == {"host", "port", "code"}
    assert mocks.fetch.await_count == 0


@pytest.mark.parametrize("typed", ["x", "", "HA-0410u-1050r-3gg28a", "HA-04106-1050r-3gg28ab"])
async def test_a_code_of_the_wrong_syntax_sends_nothing(hass: HomeAssistant, mocks: Mocks, typed: str) -> None:
    result = await _start(hass, "pair", {**ADDRESS, "code": typed})
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"code": "invalid_code"}
    assert mocks.fetch.await_count == 0
    assert mocks.pair.await_count == 0
    result = await _submit(hass, result, PAIR)
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize("typed", [PAIRING_CODE, PAIRING_CODE.upper(), "ha 04106 1050r 3gg28a", "041061050r3gg28a"])
async def test_a_code_is_accepted_as_a_person_pastes_it(hass: HomeAssistant, mocks: Mocks, typed: str) -> None:
    result = await _start(hass, "pair", {**ADDRESS, "code": typed})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert mocks.pair.call_args.args[2] == typed


@pytest.mark.parametrize("typed", [COMPARISON, COMPARISON.lower(), COMPARISON.replace("-", " ")])
async def test_the_comparison_code_pasted_is_refused_without_pairing(
    hass: HomeAssistant, mocks: Mocks, typed: str
) -> None:
    result = await _start(hass, "pair", {**ADDRESS, "code": typed})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "pair"
    assert result["errors"] == {"base": "comparison_code_pasted"}
    assert mocks.pair.await_count == 0
    result = await _submit(hass, result, PAIR)
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_a_hostname_offer_has_no_comparison_code_to_paste(hass: HomeAssistant, mocks: Mocks) -> None:
    mocks.fetch.return_value = offer("hostname")
    result = await _start(hass, "pair", {**ADDRESS, "code": COMPARISON})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert mocks.pair.await_count == 1


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (WrongCode(), "wrong_code"),
        (NoPairingCode(), "no_pairing_code"),
        (PairingNotSupported(), "update_controller"),
        (RateLimited(), "rate_limited"),
        (CannotConnect(), "cannot_connect"),
        (NotReady(), "not_ready"),
        (Forbidden(), "cannot_connect"),
        (ValueError("host"), "invalid_host"),
    ],
)
async def test_pairing_errors_then_success(hass: HomeAssistant, mocks: Mocks, error: Exception, code: str) -> None:
    good = mocks.pair.return_value
    mocks.pair.side_effect = error
    result = await _start(hass, "pair", PAIR)
    assert result["step_id"] == "pair"
    assert result["errors"] == {"base": code}
    mocks.pair.side_effect = None
    mocks.pair.return_value = good
    result = await _submit(hass, result, PAIR)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


async def test_a_wrong_proof_aborts_and_adds_nothing(hass: HomeAssistant, mocks: Mocks) -> None:
    mocks.pair.side_effect = PairingError("bad proof")
    result = await _start(hass, "pair", PAIR)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "pairing_failed"
    assert result["description_placeholders"]["name"].startswith("Home Assistant (")
    assert not hass.config_entries.async_entries(DOMAIN)
    assert mocks.client.start.await_count == 0


async def test_certificate_error_when_pairing_aborts(hass: HomeAssistant, mocks: Mocks) -> None:
    mocks.pair.side_effect = CertificateError()
    result = await _start(hass, "pair", PAIR)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "untrusted"


@pytest.mark.parametrize("error", [PairingError("bad"), CertificateError("bad")])
async def test_untrusted_offer_sends_no_code(hass: HomeAssistant, mocks: Mocks, error: BoneIOError) -> None:
    mocks.fetch.side_effect = error
    result = await _start(hass, "pair", PAIR)
    if isinstance(error, PairingError):
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "untrusted"
    else:
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "pair"
        assert result["errors"] == {"base": "certificate"}
    assert mocks.pair.await_count == 0
    assert mocks.client.start.await_count == 0


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (CannotConnect(), "cannot_connect"),
        (NotReady(), "not_ready"),
        (RateLimited(), "rate_limited"),
        (NotEnabled(), "not_enabled"),
        (Forbidden("https_required"), "https_required"),
        (CertificateError(), "certificate"),
        (ValueError("host"), "invalid_host"),
    ],
)
async def test_offer_errors_then_success(hass: HomeAssistant, mocks: Mocks, error: Exception, code: str) -> None:
    good = mocks.fetch.return_value
    mocks.fetch.side_effect = error
    result = await _start(hass, "pair", PAIR)
    assert result["step_id"] == "pair"
    assert result["errors"] == {"base": code}
    mocks.fetch.side_effect = None
    mocks.fetch.return_value = good
    result = await _submit(hass, result, PAIR)
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_a_new_address_is_fetched_again(hass: HomeAssistant, mocks: Mocks) -> None:
    mocks.pair.side_effect = WrongCode()
    result = await _start(hass, "pair", PAIR)
    assert result["errors"] == {"base": "wrong_code"}
    mocks.pair.side_effect = None
    mocks.fetch.return_value = replace(offer(), host="other.local")
    result = await _submit(hass, result, {"host": "other.local", "port": 8443, "code": PAIRING_CODE})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["host"] == "other.local"
    assert mocks.pair.call_args.args[1].host == "other.local"


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (CertificateError(), "key_left_cannot_connect"),
        (UnsupportedVersion(2, 2), "key_left_unsupported_version"),
        (CannotConnect(), "key_left_cannot_connect"),
        (InvalidAuth(), "key_left_cannot_connect"),
        (Forbidden(), "key_left_cannot_connect"),
    ],
)
async def test_connection_errors_after_the_key_abort_naming_it(
    hass: HomeAssistant, mocks: Mocks, error: Exception, reason: str
) -> None:
    mocks.client.start.side_effect = error
    result = await _start(hass, "pair", PAIR)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason
    assert result["description_placeholders"] == {"name": mocks.pair.call_args.kwargs["name"]}
    assert mocks.pair.await_count == 1
    assert mocks.client.stop.await_count == 1


async def test_no_hello_after_the_key_aborts_naming_it(hass: HomeAssistant, mocks: Mocks) -> None:
    mocks.client.hello = None
    result = await _start(hass, "pair", PAIR)
    assert result["reason"] == "key_left_cannot_connect"
    assert result["description_placeholders"]["name"].startswith("Home Assistant")


async def test_a_failed_fetch_leaves_no_offer(hass: HomeAssistant, mocks: Mocks) -> None:
    mocks.fetch.side_effect = CannotConnect()
    result = await _start(hass, "pair", PAIR)
    assert result["errors"] == {"base": "cannot_connect"}
    assert hass.config_entries.flow._progress[result["flow_id"]]._offer is None


async def test_known_address_aborts_before_any_request(hass: HomeAssistant, mocks: Mocks) -> None:
    MockConfigEntry(
        domain=DOMAIN, unique_id="blk_old", data={**ADDRESS, "trust": "hostname", "ca": None, "key": KEY}
    ).add_to_hass(hass)
    result = await _start(hass, "pair", PAIR)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert mocks.fetch.await_count == 0


async def test_known_serial_aborts(hass: HomeAssistant, mocks: Mocks) -> None:
    MockConfigEntry(
        domain=DOMAIN,
        unique_id="blk_new01",
        data={"host": "other.local", "port": 8443, "trust": "hostname", "ca": None, "key": KEY},
    ).add_to_hass(hass)
    result = await _start(hass, "pair", PAIR)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "key_left_already_configured"
    assert result["description_placeholders"] == {"name": mocks.pair.call_args.kwargs["name"]}


async def test_key_name_fits_the_controller(hass: HomeAssistant, mocks: Mocks) -> None:
    hass.config.location_name = "x" * 200
    await _start(hass, "pair", PAIR)
    assert len(mocks.pair.call_args.kwargs["name"]) == 64


async def test_an_empty_post_to_the_pair_form_is_refused(hass: HomeAssistant, mocks: Mocks) -> None:
    result = await _start(hass, "pair")
    with pytest.raises(InvalidData):
        await _submit(hass, result, {})
    assert mocks.pair.await_count == 0


async def test_concurrent_hosts_use_the_first_offer(hass: HomeAssistant, mocks: Mocks) -> None:
    """Of two addresses typed at once, the first offer to arrive is the attempt's only one; the code goes to it."""
    result = await _start(hass, "pair")
    first_offer = replace(offer(), host="first.local")
    second_offer = replace(offer(), ca=b"\x30\x03evil", host="second.local")
    answers: list[asyncio.Future[PairingOffer]] = [hass.loop.create_future(), hass.loop.create_future()]
    pending = iter(answers)

    async def fetch(*args: Any, **kwargs: Any) -> PairingOffer:
        return await next(pending)

    mocks.fetch.side_effect = fetch
    mocks.pair.side_effect = WrongCode()
    configure = hass.config_entries.flow.async_configure
    tab1 = hass.async_create_task(
        configure(result["flow_id"], {"host": "first.local", "port": 8443, "code": PAIRING_CODE})
    )
    tab2 = hass.async_create_task(
        configure(result["flow_id"], {"host": "second.local", "port": 8443, "code": PAIRING_CODE})
    )
    await asyncio.sleep(0)
    answers[0].set_result(first_offer)
    await tab1
    answers[1].set_result(second_offer)
    await tab2
    assert mocks.pair.await_args_list[0].args[1] is first_offer


# The integration key


async def test_key_flow_pinned(hass: HomeAssistant, mocks: Mocks) -> None:
    result = await _start(hass, "key_address", ADDRESS)
    assert result["step_id"] == "key_code"
    assert result["description_placeholders"]["code"] == COMPARISON
    assert mocks.exchange.await_count == 0
    result = await _submit(hass, result, CODES_OK)
    assert result["step_id"] == "key"
    assert mocks.exchange.await_count == 0
    result = await _submit(hass, result, {"integration_key": f" {PASTED_KEY} "})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["trust"] == "pinned"
    assert result["data"]["key"] == KEY
    assert mocks.exchange.call_args.args[2] == PASTED_KEY
    assert PASTED_KEY not in repr(result["data"])
    assert mocks.pair.await_count == 0


async def test_key_flow_hostname_has_no_code_to_compare(hass: HomeAssistant, mocks: Mocks) -> None:
    mocks.fetch.return_value = offer("hostname")
    result = await _start(hass, "key_address", ADDRESS)
    assert result["step_id"] == "key"
    result = await _submit(hass, result, {"integration_key": PASTED_KEY})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["trust"] == "hostname"


async def test_key_is_not_sent_before_the_code_is_confirmed(hass: HomeAssistant, mocks: Mocks) -> None:
    result = await _start(hass, "key_address", ADDRESS)
    with pytest.raises(InvalidData):
        await _submit(hass, result, {"integration_key": PASTED_KEY})
    result = await _submit(hass, result, {"codes_match": False})
    assert result["step_id"] == "key_code"
    assert result["errors"] == {"base": "codes_not_confirmed"}
    flow = hass.config_entries.flow._progress[result["flow_id"]]
    assert (await flow.async_step_key({"integration_key": PASTED_KEY}))["reason"] == "untrusted"
    assert mocks.exchange.await_count == 0


@pytest.mark.parametrize(
    ("error", "code"),
    [(InvalidAuth(), "invalid_key"), (CannotConnect(), "cannot_connect"), (RateLimited(), "rate_limited")],
)
async def test_key_errors_then_success(hass: HomeAssistant, mocks: Mocks, error: Exception, code: str) -> None:
    good = mocks.exchange.return_value
    mocks.exchange.side_effect = error
    result = await _submit(hass, await _start(hass, "key_address", ADDRESS), CODES_OK)
    result = await _submit(hass, result, {"integration_key": PASTED_KEY})
    assert result["step_id"] == "key"
    assert result["errors"] == {"base": code}
    assert PASTED_KEY not in repr(result)
    mocks.exchange.side_effect = None
    mocks.exchange.return_value = good
    result = await _submit(hass, result, {"integration_key": PASTED_KEY})
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    ("error", "reason"), [(CertificateError(), "untrusted"), (UnsupportedVersion(2, 2), "unsupported_version")]
)
async def test_key_errors_that_abort(hass: HomeAssistant, mocks: Mocks, error: Exception, reason: str) -> None:
    mocks.exchange.side_effect = error
    result = await _submit(hass, await _start(hass, "key_address", ADDRESS), CODES_OK)
    result = await _submit(hass, result, {"integration_key": PASTED_KEY})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason


async def test_key_address_offer_errors_show_the_form_again(hass: HomeAssistant, mocks: Mocks) -> None:
    mocks.fetch.side_effect = CannotConnect()
    result = await _start(hass, "key_address", ADDRESS)
    assert result["step_id"] == "key_address"
    assert result["errors"] == {"base": "cannot_connect"}
    mocks.fetch.side_effect = PairingError("x")
    result = await _submit(hass, result, ADDRESS)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "untrusted"
    assert mocks.exchange.await_count == 0
