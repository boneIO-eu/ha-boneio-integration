"""The config flow: pairing with a controller by its address."""

from __future__ import annotations

from base64 import b64encode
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
    RateLimited,
    UnsupportedVersion,
)
from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.boneio.const import DOMAIN

from .conftest import DER, KEY, Mocks, offer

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
    return await hass.config_entries.flow.async_configure(result["flow_id"], {})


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


async def test_a_later_offer_does_not_inherit_the_confirmation(hass: HomeAssistant, mocks: Mocks) -> None:
    result = await _confirm(hass, await _start(hass, ADDRESS))
    assert result["step_id"] == "credentials"
    flow = hass.config_entries.flow._progress[result["flow_id"]]
    mocks.fetch.return_value = offer()
    await flow._async_pair("other.local", 8443)
    assert (await flow.async_step_credentials(LOGIN))["reason"] == "untrusted"
    assert mocks.create.await_count == 0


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
    result = await _start(hass, ADDRESS)
    mocks.fetch.side_effect = CannotConnect()
    flow = hass.config_entries.flow._progress[result["flow_id"]]
    assert flow._offer is not None
    assert await flow._async_pair("ctl.local", 8443) == "cannot_connect"
    assert flow._offer is None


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
