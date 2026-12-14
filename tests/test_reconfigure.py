"""Changing the address of an entry."""

from __future__ import annotations

from base64 import b64encode
from collections.abc import Iterator
from dataclasses import replace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aioboneio import CannotConnect, InvalidAuth, Key, PairingError, WrongCode
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.boneio.const import DOMAIN

from .conftest import COMPARISON, DER, HELLO, KEY, PAIRING_CODE, offer
from .test_zeroconf import _discover, info

NEW_ADDRESS = {"host": "new.local", "port": 9443}
NEW_KEY = {**KEY, "id": "key2", "secret": "secret2"}
CODE = {"code": PAIRING_CODE}


class Flow:
    def __init__(self, fetch: AsyncMock, pair: AsyncMock, client: MagicMock) -> None:
        self.fetch, self.pair, self.client = fetch, pair, client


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
        patch("custom_components.boneio.config_flow.Client", return_value=client),
        patch("custom_components.boneio.async_setup_entry", return_value=True),
    ):
        yield Flow(fetch, pair, client)


def make_entry(hass: HomeAssistant, trust: str = "pinned") -> MockConfigEntry:
    pinned = trust == "pinned"
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="blk_test01",
        title="Kitchen",
        data={
            "host": "ctl.local",
            "port": 8443,
            "trust": trust,
            "ca": b64encode(DER).decode() if pinned else None,
            "key": KEY,
        },
    )
    entry.add_to_hass(hass)
    return entry


async def submit(hass: HomeAssistant, entry: MockConfigEntry, user_input: dict[str, Any]) -> Any:
    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], user_input)
    await hass.async_block_till_done()
    return result


async def test_new_address_is_saved_and_the_entry_reloaded(hass: HomeAssistant, flow: Flow) -> None:
    entry = make_entry(hass)
    result = await submit(hass, entry, NEW_ADDRESS)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert (entry.data["host"], entry.data["port"]) == ("new.local", 9443)
    assert entry.data["key"] == KEY
    assert flow.fetch.await_args.args[1:] == ("new.local", 9443)
    assert flow.pair.await_count == 0
    assert flow.client.stop.await_count == 1


async def test_hostname_entry_changes_its_host(hass: HomeAssistant, flow: Flow) -> None:
    flow.fetch.return_value = offer("hostname")
    entry = make_entry(hass, "hostname")
    result = await submit(hass, entry, NEW_ADDRESS)
    assert result["reason"] == "reconfigure_successful"
    assert entry.data["host"] == "new.local"
    assert entry.data["trust"] == "hostname"


async def test_unchanged_authority_asks_for_no_code(hass: HomeAssistant, flow: Flow) -> None:
    entry = make_entry(hass)
    result = await submit(hass, entry, NEW_ADDRESS)
    assert result["reason"] == "reconfigure_successful"
    assert flow.pair.await_count == 0


async def test_another_authority_asks_for_a_pairing_code(hass: HomeAssistant, flow: Flow) -> None:
    new_der = b"\x30\x03xxx"
    flow.fetch.return_value = replace(offer(), ca=new_der, host="new.local", port=9443)
    entry = make_entry(hass)
    result = await submit(hass, entry, NEW_ADDRESS)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure_code"
    assert flow.pair.await_count == 0
    assert entry.data["host"] == "ctl.local"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], CODE)
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert (entry.data["host"], entry.data["port"]) == ("new.local", 9443)
    assert entry.data["ca"] == b64encode(new_der).decode()
    assert entry.data["key"] == NEW_KEY
    assert flow.pair.call_args.args[2] == PAIRING_CODE
    assert flow.pair.call_args.args[1].host == "new.local"


async def test_another_trust_asks_for_a_pairing_code(hass: HomeAssistant, flow: Flow) -> None:
    flow.fetch.return_value = replace(offer("hostname"), host="new.local", port=9443)
    entry = make_entry(hass)
    result = await submit(hass, entry, NEW_ADDRESS)
    assert result["step_id"] == "reconfigure_code"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], CODE)
    assert result["reason"] == "reconfigure_successful"
    assert (entry.data["trust"], entry.data["ca"]) == ("hostname", None)


async def _to_code_step(hass: HomeAssistant, flow: Flow) -> tuple[Any, MockConfigEntry]:
    flow.fetch.return_value = replace(offer(), ca=b"\x30\x03xxx")
    entry = make_entry(hass)
    return await submit(hass, entry, NEW_ADDRESS), entry


async def test_the_code_step_refuses_bad_codes(hass: HomeAssistant, flow: Flow) -> None:
    result, entry = await _to_code_step(hass, flow)
    configure = hass.config_entries.flow.async_configure
    result = await configure(result["flow_id"], {"code": "nope"})
    assert result["errors"] == {"code": "invalid_code"}
    result = await configure(result["flow_id"], {"code": COMPARISON})
    assert result["errors"] == {"base": "comparison_code_pasted"}
    flow.pair.side_effect = WrongCode()
    result = await configure(result["flow_id"], CODE)
    assert result["errors"] == {"base": "wrong_code"}
    assert entry.data["host"] == "ctl.local"
    flow.pair.side_effect = PairingError("bad")
    result = await configure(result["flow_id"], CODE)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "pairing_failed"
    assert entry.data["host"] == "ctl.local"
    assert entry.data["key"] == KEY


async def test_the_code_step_of_another_controller_changes_nothing(hass: HomeAssistant, flow: Flow) -> None:
    result, entry = await _to_code_step(hass, flow)
    flow.client.hello = replace(HELLO, serial="blk_other")
    result = await hass.config_entries.flow.async_configure(result["flow_id"], CODE)
    assert result["reason"] == "wrong_device"
    assert result["description_placeholders"]["name"] == flow.pair.call_args.kwargs["name"]
    assert entry.data["host"] == "ctl.local"
    assert entry.data["key"] == KEY


async def test_the_code_step_needs_an_offer(hass: HomeAssistant, flow: Flow) -> None:
    result, _ = await _to_code_step(hass, flow)
    handler = hass.config_entries.flow._progress[result["flow_id"]]
    handler._moved = None
    assert (await handler.async_step_reconfigure_code(CODE))["reason"] == "untrusted"
    assert flow.pair.await_count == 0


async def test_another_serial_changes_nothing(hass: HomeAssistant, flow: Flow) -> None:
    flow.client.hello = replace(HELLO, serial="blk_other")
    entry = make_entry(hass)
    result = await submit(hass, entry, NEW_ADDRESS)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_wrong_device"
    assert entry.data["host"] == "ctl.local"
    assert flow.pair.await_count == 0


async def test_refused_key_changes_nothing(hass: HomeAssistant, flow: Flow) -> None:
    flow.client.start.side_effect = InvalidAuth("x")
    entry = make_entry(hass)
    result = await submit(hass, entry, NEW_ADDRESS)
    assert result["errors"] == {"base": "invalid_auth_reconfigure"}
    assert entry.data["host"] == "ctl.local"
    assert flow.client.stop.await_count == 1


async def test_untrusted_offer_ends_the_flow(hass: HomeAssistant, flow: Flow) -> None:
    flow.fetch.side_effect = PairingError("x")
    entry = make_entry(hass)
    result = await submit(hass, entry, NEW_ADDRESS)
    assert result["reason"] == "untrusted"
    assert entry.data["host"] == "ctl.local"


async def test_each_submit_fetches_its_own_offer(hass: HomeAssistant, flow: Flow) -> None:
    flow.fetch.side_effect = CannotConnect()
    entry = make_entry(hass)
    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"host": "a.local", "port": 1})
    assert result["errors"] == {"base": "cannot_connect"}
    flow.fetch.side_effect = None
    flow.fetch.return_value = offer()
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"host": "b.local", "port": 2})
    assert result["reason"] == "reconfigure_successful"
    assert [call.args[1] for call in flow.fetch.await_args_list] == ["a.local", "b.local"]
    assert entry.data["host"] == "b.local"


async def test_unreachable_controller_changes_nothing(hass: HomeAssistant, flow: Flow) -> None:
    flow.client.start.side_effect = CannotConnect("x")
    entry = make_entry(hass)
    result = await submit(hass, entry, NEW_ADDRESS)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}
    assert entry.data["host"] == "ctl.local"


async def test_malformed_host_changes_nothing(hass: HomeAssistant, flow: Flow) -> None:
    flow.fetch.side_effect = ValueError("host")
    entry = make_entry(hass)
    result = await submit(hass, entry, {"host": "bad host", "port": 1})
    assert result["errors"] == {"base": "invalid_host"}
    assert entry.data["host"] == "ctl.local"


async def test_discovery_in_progress_does_not_stop_a_reconfigure(hass: HomeAssistant, flow: Flow) -> None:
    discovered = await _discover(hass, info(serial="blk_test01"))
    assert discovered["step_id"] == "discovery_confirm"
    entry = make_entry(hass)
    result = await submit(hass, entry, NEW_ADDRESS)
    assert result["reason"] == "reconfigure_successful"
    assert entry.data["host"] == "new.local"
