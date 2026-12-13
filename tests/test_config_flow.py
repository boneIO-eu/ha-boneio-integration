"""The config flow: pairing with a controller by its address."""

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
    NotEnabled,
    NotReady,
    PairingError,
    PairingOffer,
    RateLimited,
    UnsupportedVersion,
)
from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.boneio.const import DOMAIN

from .conftest import CODES_OK, DER, KEY, Mocks, offer

SECRET_PASSWORD = "hunter2-not-for-logs"


async def _start(hass: HomeAssistant, user_input: dict[str, Any] | None = None) -> Any:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["step_id"] == "user"
    if user_input is None:
        return result
    return await hass.config_entries.flow.async_configure(result["flow_id"], user_input)


ADDRESS = {"host": "ctl.local", "port": 8443}
LOGIN = {"username": "admin", "password": SECRET_PASSWORD}


async def _confirm(hass: HomeAssistant, result: Any) -> Any:
    return await hass.config_entries.flow.async_configure(result["flow_id"], CODES_OK)


async def _login(hass: HomeAssistant, result: Any) -> Any:
    return await hass.config_entries.flow.async_configure(result["flow_id"], LOGIN)


async def test_user_flow_pinned(hass: HomeAssistant, mocks: Mocks) -> None:
    result = await _start(hass, ADDRESS)
    assert result["step_id"] == "code"
    result = await _confirm(hass, result)
    assert result["step_id"] == "credentials"
    result = await _login(hass, result)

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
    assert SECRET_PASSWORD not in repr(result["data"])
    assert "admin" not in repr(result["data"])
    _, kwargs = mocks.fetch.call_args
    assert kwargs["system_context"] is not None
    assert mocks.create.call_args.kwargs["name"].startswith("Home Assistant (")
    assert mocks.client.stop.await_count == 1


async def test_user_flow_hostname(hass: HomeAssistant, mocks: Mocks) -> None:
    mocks.fetch.return_value = offer("hostname")
    result = await _start(hass, ADDRESS)
    assert result["step_id"] == "credentials"
    result = await _login(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["trust"] == "hostname"
    assert result["data"]["ca"] is None


async def test_code_is_shown(hass: HomeAssistant, mocks: Mocks) -> None:
    result = await _start(hass, ADDRESS)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "code"
    assert result["description_placeholders"]["code"] == "ABCD-1234"


async def test_password_is_not_sent_before_the_code(hass: HomeAssistant, mocks: Mocks) -> None:
    result = await _start(hass, ADDRESS)
    assert result["step_id"] == "code"
    assert mocks.create.await_count == 0
    result = await _confirm(hass, result)
    assert result["step_id"] == "credentials"
    assert mocks.create.await_count == 0
    assert mocks.client.start.await_count == 0
    # An abandoned flow sends nothing either.
    hass.config_entries.flow.async_abort(result["flow_id"])
    assert mocks.create.await_count == 0


async def test_credentials_posted_to_the_code_step_confirm_nothing(hass: HomeAssistant, mocks: Mocks) -> None:
    result = await _start(hass, ADDRESS)
    assert result["step_id"] == "code"
    with pytest.raises(InvalidData):
        await _login(hass, result)
    flow = hass.config_entries.flow._progress[result["flow_id"]]
    assert flow.cur_step["step_id"] == "code"
    assert (await flow.async_step_credentials(LOGIN))["reason"] == "untrusted"
    assert mocks.create.await_count == 0


async def test_an_empty_post_to_the_code_step_is_refused(hass: HomeAssistant, mocks: Mocks) -> None:
    result = await _start(hass, ADDRESS)
    with pytest.raises(InvalidData):
        await hass.config_entries.flow.async_configure(result["flow_id"], {})
    flow = hass.config_entries.flow._progress[result["flow_id"]]
    assert flow.cur_step["step_id"] == "code"
    assert (await flow.async_step_credentials(LOGIN))["reason"] == "untrusted"
    assert mocks.create.await_count == 0


async def test_an_unticked_box_confirms_nothing(hass: HomeAssistant, mocks: Mocks) -> None:
    result = await _start(hass, ADDRESS)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"codes_match": False})
    assert result["step_id"] == "code"
    assert result["errors"] == {"base": "codes_not_confirmed"}
    flow = hass.config_entries.flow._progress[result["flow_id"]]
    assert (await flow.async_step_credentials(LOGIN))["reason"] == "untrusted"
    assert (await _confirm(hass, result))["step_id"] == "credentials"
    assert mocks.create.await_count == 0


async def test_a_held_offer_is_not_fetched_again(hass: HomeAssistant, mocks: Mocks) -> None:
    result = await _confirm(hass, await _start(hass, ADDRESS))
    flow = hass.config_entries.flow._progress[result["flow_id"]]
    held = flow._offer
    mocks.fetch.return_value = offer()
    result = await flow._async_pair("other.local", 8443)
    assert result["step_id"] == "code"
    assert flow._offer is held
    assert mocks.fetch.await_count == 1


async def test_concurrent_hosts_show_the_first_offer(hass: HomeAssistant, mocks: Mocks) -> None:
    """Of two addresses typed at once, the first offer to arrive is the attempt's only one."""
    result = await _start(hass)
    first_offer = replace(offer(), host="first.local", code="AAAA-1111")
    second_offer = replace(offer(), ca=b"\x30\x03evil", host="second.local", code="BBBB-2222")
    answers: list[asyncio.Future[PairingOffer]] = [hass.loop.create_future(), hass.loop.create_future()]
    pending = iter(answers)

    async def fetch(*args: Any, **kwargs: Any) -> PairingOffer:
        return await next(pending)

    mocks.fetch.side_effect = fetch
    configure = hass.config_entries.flow.async_configure
    tab1 = hass.async_create_task(configure(result["flow_id"], {"host": "first.local", "port": 8443}))
    tab2 = hass.async_create_task(configure(result["flow_id"], {"host": "second.local", "port": 8443}))
    await asyncio.sleep(0)
    answers[0].set_result(first_offer)
    shown1 = await tab1
    answers[1].set_result(second_offer)
    shown2 = await tab2
    for shown in (shown1, shown2):
        assert shown["step_id"] == "code"
        assert shown["description_placeholders"]["code"] == "AAAA-1111"

    result = await _login(hass, await _confirm(hass, shown2))
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert (result["data"]["host"], result["data"]["port"]) == ("first.local", 8443)
    assert mocks.create.await_count == 1
    assert mocks.create.call_args.args[1] is first_offer


@pytest.mark.parametrize("error", [PairingError("bad"), CertificateError("bad")])
async def test_untrusted_pairing_sends_no_password(hass: HomeAssistant, mocks: Mocks, error: BoneIOError) -> None:
    mocks.fetch.side_effect = error
    result = await _start(hass, ADDRESS)
    if isinstance(error, PairingError):
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "untrusted"
    else:
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "user"
        assert result["errors"] == {"base": "certificate"}
    assert mocks.create.await_count == 0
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
async def test_pairing_errors_then_success(hass: HomeAssistant, mocks: Mocks, error: Exception, code: str) -> None:
    good = mocks.fetch.return_value
    mocks.fetch.side_effect = error
    result = await _start(hass, ADDRESS)
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": code}
    mocks.fetch.side_effect = None
    mocks.fetch.return_value = good
    result = await hass.config_entries.flow.async_configure(result["flow_id"], ADDRESS)
    result = await _login(hass, await _confirm(hass, result))
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (CannotConnect(), "cannot_connect"),
        (NotReady(), "not_ready"),
        (RateLimited(), "rate_limited"),
        (InvalidAuth(), "invalid_auth"),
        (Forbidden(), "not_admin"),
    ],
)
async def test_key_errors_then_success(hass: HomeAssistant, mocks: Mocks, error: Exception, code: str) -> None:
    good = mocks.create.return_value
    mocks.create.side_effect = error
    result = await _confirm(hass, await _start(hass, ADDRESS))
    result = await _login(hass, result)
    assert result["step_id"] == "credentials"
    assert result["errors"] == {"base": code}
    assert SECRET_PASSWORD not in repr(result)
    mocks.create.side_effect = None
    mocks.create.return_value = good
    result = await _login(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_certificate_error_when_making_the_key_aborts(hass: HomeAssistant, mocks: Mocks) -> None:
    mocks.create.side_effect = CertificateError()
    result = await _login(hass, await _confirm(hass, await _start(hass, ADDRESS)))
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "untrusted"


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
    result = await _login(hass, await _confirm(hass, await _start(hass, ADDRESS)))
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason
    assert result["description_placeholders"] == {"name": mocks.create.call_args.kwargs["name"]}
    assert mocks.create.await_count == 1
    assert mocks.client.stop.await_count == 1


async def test_no_hello_after_the_key_aborts_naming_it(hass: HomeAssistant, mocks: Mocks) -> None:
    mocks.client.hello = None
    result = await _login(hass, await _confirm(hass, await _start(hass, ADDRESS)))
    assert result["reason"] == "key_left_cannot_connect"
    assert result["description_placeholders"]["name"].startswith("Home Assistant")
    assert mocks.create.await_count == 1


async def test_a_failed_fetch_leaves_no_offer(hass: HomeAssistant, mocks: Mocks) -> None:
    mocks.fetch.side_effect = CannotConnect()
    result = await _start(hass, ADDRESS)
    assert result["errors"] == {"base": "cannot_connect"}
    assert hass.config_entries.flow._progress[result["flow_id"]]._offer is None


async def test_known_address_aborts_before_any_request(hass: HomeAssistant, mocks: Mocks) -> None:
    MockConfigEntry(
        domain=DOMAIN, unique_id="blk_old", data={**ADDRESS, "trust": "hostname", "ca": None, "key": KEY}
    ).add_to_hass(hass)
    result = await _start(hass, ADDRESS)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert mocks.fetch.await_count == 0


async def test_known_serial_aborts(hass: HomeAssistant, mocks: Mocks) -> None:
    MockConfigEntry(
        domain=DOMAIN,
        unique_id="blk_new01",
        data={"host": "other.local", "port": 8443, "trust": "hostname", "ca": None, "key": KEY},
    ).add_to_hass(hass)
    result = await _login(hass, await _confirm(hass, await _start(hass, ADDRESS)))
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "key_left_already_configured"
    assert result["description_placeholders"] == {"name": mocks.create.call_args.kwargs["name"]}
    assert mocks.create.await_count == 1


async def test_key_name_fits_the_controller(hass: HomeAssistant, mocks: Mocks) -> None:
    hass.config.location_name = "x" * 200
    await _login(hass, await _confirm(hass, await _start(hass, ADDRESS)))
    assert len(mocks.create.call_args.kwargs["name"]) == 64
