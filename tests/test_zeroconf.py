"""Controllers found on the network, and several added in a row."""

from __future__ import annotations

from base64 import b64encode
from dataclasses import replace
from ipaddress import ip_address
from typing import Any

import pytest
from aioboneio import CannotConnect, CertificateError, NoPairingCode, PairingError, PairingNotSupported, WrongCode
from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.boneio.const import DOMAIN

from .conftest import COMPARISON, DER, HELLO, KEY, PAIRING_CODE, Mocks, offer

CODE = {"code": PAIRING_CODE}


def info(
    serial: str = "blk_new01", host: str = "192.168.1.50", name: str = "Kitchen", **overrides: str | None
) -> ZeroconfServiceInfo:
    properties: dict[str, str | None] = {"serial": serial, "name": name, "proto": "https", "api": "1", **overrides}
    return ZeroconfServiceInfo(
        ip_address=ip_address(host),
        ip_addresses=[ip_address(host)],
        port=8443,
        hostname=f"{serial}.local.",
        type="_boneio._tcp.local.",
        name=f"{serial}._boneio._tcp.local.",
        properties={key: value for key, value in properties.items() if value is not None},
    )


async def _discover(hass: HomeAssistant, discovery: ZeroconfServiceInfo) -> Any:
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_ZEROCONF}, data=discovery
    )


async def _finish(hass: HomeAssistant, result: Any) -> Any:
    assert result["step_id"] == "discovery_confirm"
    return await hass.config_entries.flow.async_configure(result["flow_id"], CODE)


def _entry(trust: str, host: str = "ctl.local") -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id="blk_new01",
        title="Kitchen",
        data={
            "host": host,
            "port": 8443,
            "trust": trust,
            "ca": b64encode(DER).decode() if trust == "pinned" else None,
            "key": KEY,
        },
    )


async def test_discovery_to_entry(hass: HomeAssistant, mocks: Mocks) -> None:
    result = await _discover(hass, info())
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "discovery_confirm"
    assert mocks.fetch.await_count == 0

    result = await _finish(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Kitchen"
    assert result["result"].unique_id == "blk_new01"
    assert mocks.fetch.call_args.args[1:] == ("192.168.1.50", 8443)
    assert "next_flow" not in result


async def test_flow_title_has_name_and_serial(hass: HomeAssistant, mocks: Mocks) -> None:
    result = await _discover(hass, info())
    flow = hass.config_entries.flow.async_get(result["flow_id"])
    assert flow["context"]["title_placeholders"] == {"name": "Kitchen", "serial": "blk_new01"}
    assert result["description_placeholders"] == {"name": "Kitchen", "serial": "blk_new01"}


async def test_known_pinned_controller_gets_its_new_address(hass: HomeAssistant, mocks: Mocks) -> None:
    entry = _entry("pinned")
    entry.add_to_hass(hass)
    result = await _discover(hass, info(host="192.168.1.77"))
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data["host"] == "192.168.1.77"
    assert entry.data["port"] == 8443
    assert entry.data["key"] == KEY


async def test_known_hostname_controller_keeps_its_name(hass: HomeAssistant, mocks: Mocks) -> None:
    entry = _entry("hostname")
    entry.add_to_hass(hass)
    result = await _discover(hass, info(host="192.168.1.77"))
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data["host"] == "ctl.local"


async def test_native_api_off_aborts(hass: HomeAssistant, mocks: Mocks) -> None:
    for api in (None, "0"):
        result = await _discover(hass, info(api=api))
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "native_api_off"
    assert not hass.config_entries.flow.async_progress()


async def test_plain_http_aborts(hass: HomeAssistant, mocks: Mocks) -> None:
    result = await _discover(hass, info(proto="http"))
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "https_required"
    assert not hass.config_entries.flow.async_progress()


async def test_record_without_a_serial_aborts(hass: HomeAssistant, mocks: Mocks) -> None:
    discovery = info()
    del discovery.properties["serial"]
    result = await _discover(hass, discovery)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "invalid_discovery"


async def test_effective_serial_is_the_identity(hass: HomeAssistant, mocks: Mocks) -> None:
    result = await _discover(hass, info(serial="hardware01", effective_serial="blk_new01"))
    flow = hass.config_entries.flow.async_get(result["flow_id"])
    assert flow["context"]["unique_id"] == "blk_new01"
    assert flow["context"]["title_placeholders"]["serial"] == "blk_new01"
    result = await _finish(hass, result)
    assert result["result"].unique_id == "blk_new01"


async def test_wrong_device_aborts_naming_the_key(hass: HomeAssistant, mocks: Mocks) -> None:
    mocks.client.hello = replace(HELLO, serial="blk_other")
    result = await _discover(hass, info())
    result = await _finish(hass, result)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_device"
    assert result["description_placeholders"]["name"].startswith("Home Assistant (")
    assert not hass.config_entries.async_entries(DOMAIN)


async def test_confirm_shows_pairing_errors_and_goes_on(hass: HomeAssistant, mocks: Mocks) -> None:
    mocks.fetch.side_effect = CannotConnect("down")
    result = await _finish(hass, await _discover(hass, info()))
    assert result["step_id"] == "discovery_confirm"
    assert result["errors"] == {"base": "cannot_connect"}
    mocks.fetch.side_effect = None
    mocks.fetch.return_value = offer()
    result = await _finish(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_confirm_asks_for_the_code_only(hass: HomeAssistant, mocks: Mocks) -> None:
    result = await _discover(hass, info())
    assert set(result["data_schema"].schema) == {"code"}
    with pytest.raises(InvalidData):
        await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert mocks.pair.await_count == 0


async def test_confirm_refuses_a_code_of_the_wrong_syntax(hass: HomeAssistant, mocks: Mocks) -> None:
    result = await _discover(hass, info())
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": "nonsense"})
    assert result["errors"] == {"code": "invalid_code"}
    assert mocks.fetch.await_count == 0


async def test_confirm_refuses_the_comparison_code(hass: HomeAssistant, mocks: Mocks) -> None:
    result = await _discover(hass, info())
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": COMPARISON})
    assert result["errors"] == {"base": "comparison_code_pasted"}
    assert mocks.pair.await_count == 0


@pytest.mark.parametrize(
    ("error", "code"),
    [(WrongCode(), "wrong_code"), (NoPairingCode(), "no_pairing_code"), (PairingNotSupported(), "update_controller")],
)
async def test_confirm_shows_code_errors(hass: HomeAssistant, mocks: Mocks, error: Exception, code: str) -> None:
    mocks.pair.side_effect = error
    result = await _finish(hass, await _discover(hass, info()))
    assert result["errors"] == {"base": code}
    assert not hass.config_entries.async_entries(DOMAIN)


async def test_wrong_proof_aborts_the_discovery(hass: HomeAssistant, mocks: Mocks) -> None:
    mocks.pair.side_effect = PairingError("x")
    result = await _finish(hass, await _discover(hass, info()))
    assert result["reason"] == "pairing_failed"
    assert not hass.config_entries.async_entries(DOMAIN)


async def test_next_flow_points_at_the_other_discovered(hass: HomeAssistant, mocks: Mocks) -> None:
    first = await _discover(hass, info())
    second = await _discover(hass, info(serial="blk_new02", host="192.168.1.51", name="Garage"))

    result = await _finish(hass, first)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["next_flow"] == (config_entries.FlowType.CONFIG_FLOW, second["flow_id"])

    mocks.client.hello = replace(HELLO, serial="blk_new02", name="Garage")
    result = await _finish(hass, second)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert "next_flow" not in result


async def test_announcement_with_the_stored_address_changes_nothing(hass: HomeAssistant, mocks: Mocks) -> None:
    entry = _entry("pinned", host="192.168.1.50")
    entry.add_to_hass(hass)
    before = dict(entry.data)
    result = await _discover(hass, info())
    assert result["reason"] == "already_configured"
    assert dict(entry.data) == before


async def test_ignored_controller_stays_ignored(hass: HomeAssistant, mocks: Mocks) -> None:
    entry = MockConfigEntry(domain=DOMAIN, unique_id="blk_new01", source=config_entries.SOURCE_IGNORE, data={})
    entry.add_to_hass(hass)
    result = await _discover(hass, info())
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert dict(entry.data) == {}


async def test_certificate_error_by_address_aborts(hass: HomeAssistant, mocks: Mocks) -> None:
    mocks.fetch.side_effect = CertificateError("bad")
    result = await _discover(hass, info())
    result = await _finish(hass, result)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "certificate_by_address"
    assert mocks.pair.await_count == 0


async def test_manual_add_beats_a_waiting_discovery(hass: HomeAssistant, mocks: Mocks) -> None:
    same = await _discover(hass, info())
    other = await _discover(hass, info(serial="blk_new02", host="192.168.1.51", name="Garage"))
    flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"host": "ctl.local", "port": 8443, **CODE}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["next_flow"] == (config_entries.FlowType.CONFIG_FLOW, other["flow_id"])
    assert same["flow_id"] not in [f["flow_id"] for f in hass.config_entries.flow.async_progress()]


async def test_manual_add_with_only_its_own_discovery_has_no_next_flow(hass: HomeAssistant, mocks: Mocks) -> None:
    await _discover(hass, info())
    flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"host": "ctl.local", "port": 8443, **CODE}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert "next_flow" not in result


async def test_confirm_retry_fetches_a_new_offer(hass: HomeAssistant, mocks: Mocks) -> None:
    mocks.pair.side_effect = WrongCode()
    result = await _finish(hass, await _discover(hass, info()))
    assert result["errors"] == {"base": "wrong_code"}
    mocks.pair.side_effect = None
    fresh = replace(offer(), ca=b"\x30\x03new")
    mocks.fetch.return_value = fresh
    result = await _finish(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert mocks.fetch.await_count == 2
    assert mocks.pair.await_args_list[-1].args[1] is fresh
