"""Config flow for boneIO Black."""

from __future__ import annotations

from base64 import b64encode
from collections.abc import Mapping
from typing import Any

import probatio
from aioboneio import (
    BoneIOError,
    CannotConnect,
    CertificateError,
    Client,
    Forbidden,
    Hello,
    InvalidAuth,
    Key,
    NoPairingCode,
    NotEnabled,
    NotReady,
    PairingError,
    PairingNotSupported,
    PairingOffer,
    RateLimited,
    UnsupportedVersion,
    WrongCode,
    exchange_key,
    fetch_pairing,
    normalize_code,
    pair_with_code,
)
from aiohttp import ClientSession
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    SOURCE_ZEROCONF,
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    FlowType,
    OptionsFlow,
)
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import TextSelector, TextSelectorConfig, TextSelectorType
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo
from homeassistant.util.ssl import get_default_context

from .areas import CONF_SYNC_AREAS
from .const import CONF_CA, CONF_KEY, CONF_TRUST, DEFAULT_PORT, DOMAIN
from .hub import same_authority

# The controller refuses key names longer than this.
KEY_NAME_LIMIT = 64

CONF_CODE = "code"
CONF_INTEGRATION_KEY = "integration_key"

# A code form confirms only with this box ticked: a post without it, such as one meant for another form, is refused
# by the schema.
CODES_MATCH = "codes_match"
_CODES_MATCH_SCHEMA = probatio.Schema({probatio.Required(CODES_MATCH): bool})

_CODE_SCHEMA = probatio.Schema({probatio.Required(CONF_CODE): str})

# Errors that leave the person on the same form, by the error code the form shows.
_RETRY_ERRORS: tuple[tuple[type[BoneIOError], str], ...] = (
    (RateLimited, "rate_limited"),
    (NotReady, "not_ready"),
    (CannotConnect, "cannot_connect"),
)

# What a controller says to a pairing code, by the error code the form shows.
_CODE_ERRORS: tuple[tuple[type[BoneIOError], str], ...] = (
    (WrongCode, "wrong_code"),
    (NoPairingCode, "no_pairing_code"),
    (PairingNotSupported, "update_controller"),
)


def _same_code(offer: PairingOffer, code: str) -> bool:
    """Whether ``code`` is the comparison code of ``offer``, pasted where the pairing code belongs."""
    if offer.code is None:
        return False
    try:
        return normalize_code(code) == normalize_code(offer.code)
    except ValueError:
        return False


def _syntax_error(code: str) -> dict[str, str]:
    try:
        normalize_code(code)
    except ValueError:
        return {CONF_CODE: "invalid_code"}
    return {}


def _retry_error(err: BoneIOError) -> str | None:
    return next((code for kind, code in _RETRY_ERRORS if isinstance(err, kind)), None)


class BoneIOConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the setup of a boneIO Black controller.

    The person pastes the pairing code the controller's panel shows. The code authenticates both sides, so a
    controller whose certificate authority was swapped on the way cannot make a key: nothing but the controller's own
    answer to the code is kept. The alternative is a pasted integration key, which needs the person to compare the
    controller's comparison code with the panel's first, for a ``pinned`` offer.

    Re-authentication pairs again at the entry's address, with a code that also vouches for a new authority.
    """

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> BoneIOOptionsFlow:
        return BoneIOOptionsFlow()

    def __init__(self) -> None:
        self._offer: PairingOffer | None = None
        # Set by a discovery: the address announced and the serial the controller must answer with.
        self._discovered: tuple[str, int, str] | None = None
        # The offer whose comparison code the person confirmed.
        self._confirmed: PairingOffer | None = None
        # Set by a reconfigure that met another authority: the new address and the offer found there.
        self._moved: tuple[str, int, PairingOffer] | None = None

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask how to add the controller: with a pairing code, or with an integration key."""
        return self.async_show_menu(step_id="user", menu_options=["pair", "key_address"])

    async def async_step_pair(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the controller's address and the pairing code its panel shows."""
        errors: dict[str, str] = {}
        if user_input is not None:
            host, port = user_input[CONF_HOST].strip(), user_input[CONF_PORT]
            self._async_abort_entries_match({CONF_HOST: host, CONF_PORT: port})
            errors = _syntax_error(user_input[CONF_CODE])
            if not errors:
                result = await self._async_pair(host, port, user_input[CONF_CODE])
                if not isinstance(result, str):
                    return result
                errors["base"] = result
        schema = probatio.Schema(
            {
                probatio.Required(CONF_HOST): str,
                probatio.Required(CONF_PORT, default=DEFAULT_PORT): int,
                probatio.Required(CONF_CODE): str,
            }
        )
        suggested = {k: v for k, v in (user_input or {}).items() if k != CONF_CODE}
        return self.async_show_form(
            step_id="pair", data_schema=self.add_suggested_values_to_schema(schema, suggested), errors=errors
        )

    async def async_step_key_address(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the address of a controller to add with an integration key."""
        errors: dict[str, str] = {}
        if user_input is not None:
            host, port = user_input[CONF_HOST].strip(), user_input[CONF_PORT]
            self._async_abort_entries_match({CONF_HOST: host, CONF_PORT: port})
            self._forget_other_address(host, port)
            offer = await self._async_hold_offer(host, port)
            if offer == "untrusted":
                return self.async_abort(reason="untrusted")
            if isinstance(offer, str):
                errors["base"] = offer
            else:
                return await self._async_to_key(offer)
        schema = probatio.Schema(
            {probatio.Required(CONF_HOST): str, probatio.Required(CONF_PORT, default=DEFAULT_PORT): int}
        )
        return self.async_show_form(
            step_id="key_address", data_schema=self.add_suggested_values_to_schema(schema, user_input), errors=errors
        )

    def _forget_other_address(self, host: str, port: int) -> None:
        """Drop a held offer made for another address than the one now typed."""
        if self._offer is not None and (self._offer.host, self._offer.port) != (host, port):
            self._offer = None

    async def _async_to_key(self, offer: PairingOffer) -> ConfigFlowResult:
        """The comparison code first when the offer's authority is new to this flow, then the key."""
        if offer.trust == "pinned" and not self._trusted(offer):
            return await self.async_step_key_code()
        return await self.async_step_key()

    def _trusted(self, offer: PairingOffer) -> bool:
        """Whether a key may be sent to the controller of ``offer``: no authority to vouch for, or one vouched for."""
        if offer.trust == "hostname" or offer is self._confirmed:
            return True
        return self.source == SOURCE_REAUTH and same_authority(offer, self._get_reauth_entry().data)

    async def async_step_zeroconf(self, discovery_info: ZeroconfServiceInfo) -> ConfigFlowResult:
        """Offer a controller announced on the network, or follow a known one to its new address."""
        properties = discovery_info.properties
        if properties.get("api") != "1":
            return self.async_abort(reason="native_api_off")
        if properties.get("proto") != "https":
            return self.async_abort(reason="https_required")
        serial = properties.get("effective_serial") or properties.get("serial")
        if not serial:
            return self.async_abort(reason="invalid_discovery")
        host, port = discovery_info.host, discovery_info.port or DEFAULT_PORT
        entry = await self.async_set_unique_id(serial)
        # A hostname entry's certificate is checked against the name it was added under, so an address
        # must not replace it; a pinned one is checked against its stored authority, whatever the address.
        moved = {CONF_HOST: host, CONF_PORT: port} if entry and entry.data.get(CONF_TRUST) == "pinned" else None
        self._abort_if_unique_id_configured(updates=moved)
        self._discovered = (host, port, serial)
        placeholders = {"name": properties.get("name") or serial, "serial": serial}
        self.context["title_placeholders"] = placeholders
        return self.async_show_form(
            step_id="discovery_confirm", data_schema=_CODE_SCHEMA, description_placeholders=placeholders
        )

    async def async_step_discovery_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Pair with the announced controller with the code the person pastes."""
        if self._discovered is None:
            return self.async_abort(reason="untrusted")
        host, port, _ = self._discovered
        placeholders = self.context["title_placeholders"]
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _syntax_error(user_input[CONF_CODE])
            if not errors:
                result = await self._async_pair(host, port, user_input[CONF_CODE])
                if result == "certificate":
                    return self.async_abort(reason="certificate_by_address")
                if not isinstance(result, str):
                    return result
                errors["base"] = result
        return self.async_show_form(
            step_id="discovery_confirm",
            data_schema=_CODE_SCHEMA,
            description_placeholders=placeholders,
            errors=errors,
        )

    async def _async_pair(self, host: str, port: int, code: str) -> ConfigFlowResult | str:
        """Fetch the pairing offer, then pair with ``code`` (whose syntax is checked).

        Returns an error code when the caller's form should be shown again with it; the flow is aborted
        when the controller cannot be trusted.
        """
        self._forget_other_address(host, port)
        offer = await self._async_hold_offer(host, port)
        if offer == "untrusted":
            return self.async_abort(reason="untrusted")
        if isinstance(offer, str):
            return offer
        return await self._async_use_code(offer, code)

    async def _async_use_code(self, offer: PairingOffer, code: str) -> ConfigFlowResult | str:
        """Make a key with the pairing code and finish; an error code when the form should show it again."""
        if _same_code(offer, code):
            return "comparison_code_pasted"
        name = f"Home Assistant ({self.hass.config.location_name})"[:KEY_NAME_LIMIT]
        session = async_get_clientsession(self.hass)
        try:
            key = await pair_with_code(session, offer, code, name=name)
        except PairingError:
            return self.async_abort(reason="pairing_failed", description_placeholders={"name": name})
        except CertificateError:
            return self.async_abort(reason="untrusted")
        except ValueError:
            return "invalid_host"
        except BoneIOError as err:
            return (
                next((c for kind, c in _CODE_ERRORS if isinstance(err, kind)), None)
                or _retry_error(err)
                or "cannot_connect"
            )
        # A key exists on the controller from here on: never ask for the code again.
        return await self._async_finish(session, offer, key, name)

    async def _async_hold_offer(self, host: str, port: int) -> PairingOffer | str:
        """The one offer of this attempt, fetched only while none is held.

        Of runs fetching at the same time, the first to complete takes hold; the others drop their own result and
        answer with the held offer, so every form shows the same code and a confirmation can only be for it.
        """
        if self._offer is None:
            offer = await self._async_offer(host, port)
            if self._offer is None:
                if isinstance(offer, str):
                    return offer
                self._offer = offer
        return self._offer

    async def _async_offer(self, host: str, port: int) -> PairingOffer | str:
        """The controller's pairing offer, or the error code of why there is none; ``untrusted`` ends the flow."""
        try:
            return await fetch_pairing(
                async_get_clientsession(self.hass), host, port, system_context=get_default_context()
            )
        except NotEnabled:
            return "not_enabled"
        except Forbidden as err:
            if err.code == "https_required":
                return "https_required"
            return "cannot_connect"
        except CertificateError:
            return "certificate"
        except PairingError:
            return "untrusted"
        except BoneIOError as err:
            return _retry_error(err) or "cannot_connect"
        except ValueError:
            return "invalid_host"

    async def async_step_key_code(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Let the person confirm the comparison code is the one the controller's panel shows."""
        offer = self._offer
        if offer is None or offer.trust != "pinned":
            return self.async_abort(reason="untrusted")
        errors: dict[str, str] = {}
        if user_input is not None:
            if user_input.get(CODES_MATCH) is True:
                self._confirmed = offer
                return await self.async_step_key()
            errors["base"] = "codes_not_confirmed"
        return self.async_show_form(
            step_id="key_code",
            data_schema=_CODES_MATCH_SCHEMA,
            description_placeholders={"code": offer.code or ""},
            errors=errors,
        )

    async def async_step_key(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for an integration key made in the controller's panel; it is renewed at once."""
        offer = self._offer
        if offer is None or not self._trusted(offer):
            return self.async_abort(reason="untrusted")
        errors: dict[str, str] = {}
        if user_input is not None:
            session = async_get_clientsession(self.hass)
            try:
                _, key = await exchange_key(session, offer, user_input[CONF_INTEGRATION_KEY].strip())
            except InvalidAuth:
                errors["base"] = "invalid_key"
            except CertificateError:
                return self.async_abort(reason="untrusted")
            except UnsupportedVersion:
                return self.async_abort(reason="unsupported_version")
            except BoneIOError as err:
                errors["base"] = _retry_error(err) or "cannot_connect"
            else:
                return await self._async_finish(session, offer, key, key.id)
        schema = probatio.Schema(
            {probatio.Required(CONF_INTEGRATION_KEY): TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))}
        )
        return self.async_show_form(step_id="key", data_schema=schema, errors=errors)

    async def _async_hello(self, session: ClientSession, offer: PairingOffer, key: Key) -> Hello:
        """Connect once with ``key`` and return the controller's hello.

        Raises:
            BoneIOError: no connection, or no hello on it; ``UnsupportedVersion`` among them.
        """
        client = Client(session, offer.host, key, tls=offer.tls, port=offer.port)
        try:
            await client.start()
            hello = client.hello
        finally:
            await client.stop()
        if hello is None:
            raise CannotConnect("no hello")
        return hello

    async def _async_finish(self, session: ClientSession, offer: PairingOffer, key: Key, name: str) -> ConfigFlowResult:
        """Connect once with the new key, then create the entry or, re-authenticating, update it.

        Every other ending names the key left behind.
        """
        left = {"name": name}
        try:
            hello = await self._async_hello(session, offer, key)
        except UnsupportedVersion:
            return self.async_abort(reason="key_left_unsupported_version", description_placeholders=left)
        except BoneIOError:
            return self.async_abort(reason="key_left_cannot_connect", description_placeholders=left)
        trust = {
            CONF_TRUST: offer.trust,
            CONF_CA: b64encode(offer.ca).decode() if offer.ca is not None else None,
            CONF_KEY: key.to_dict(),
        }
        if self.source in (SOURCE_REAUTH, SOURCE_RECONFIGURE):
            reauth = self.source == SOURCE_REAUTH
            entry = self._get_reauth_entry() if reauth else self._get_reconfigure_entry()
            if hello.serial != entry.unique_id:
                return self.async_abort(reason="wrong_device", description_placeholders=left)
            moved = {} if reauth else {CONF_HOST: offer.host, CONF_PORT: offer.port}
            return self.async_update_reload_and_abort(entry, data_updates={**moved, **trust})
        if self._discovered is not None and hello.serial != self._discovered[2]:
            return self.async_abort(reason="wrong_device", description_placeholders=left)
        # A discovery of this controller still waiting is ended by HA when the entry is created.
        await self.async_set_unique_id(hello.serial, raise_on_progress=False)
        self._abort_if_unique_id_configured(error="key_left_already_configured", description_placeholders=left)
        waiting = [
            flow["flow_id"]
            for flow in self._async_in_progress()
            if flow["context"].get("source") == SOURCE_ZEROCONF and flow["context"].get("unique_id") != hello.serial
        ]
        return self.async_create_entry(
            title=hello.name,
            next_flow=(FlowType.CONFIG_FLOW, waiting[0]) if waiting else None,
            data={CONF_HOST: offer.host, CONF_PORT: offer.port, **trust},
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """Pair again with the entry's controller: its key was refused, or its authority changed."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Fetch the offer at the entry's address, unless one is held, then ask how to pair again.

        An offer that cannot be trusted ends the flow; any other failure is shown on a form that tries again.
        """
        data = self._get_reauth_entry().data
        offer = await self._async_hold_offer(data[CONF_HOST], data[CONF_PORT])
        if offer == "untrusted":
            return self.async_abort(reason="untrusted")
        if isinstance(offer, str):
            error = "reauth_certificate" if offer == "certificate" else offer
            return self.async_show_form(step_id="reauth_confirm", errors={"base": error})
        return self.async_show_menu(step_id="reauth_confirm", menu_options=["reauth_pair", "reauth_key"])

    async def async_step_reauth_pair(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for a pairing code; it also vouches for a new authority the offer carries."""
        offer = self._offer
        if offer is None:
            return self.async_abort(reason="untrusted")
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _syntax_error(user_input[CONF_CODE])
            if not errors:
                result = await self._async_use_code(offer, user_input[CONF_CODE])
                if not isinstance(result, str):
                    return result
                errors["base"] = result
        return self.async_show_form(step_id="reauth_pair", data_schema=_CODE_SCHEMA, errors=errors)

    async def async_step_reauth_key(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Pair again with an integration key; a new authority needs the comparison code confirmed first."""
        offer = self._offer
        if offer is None:
            return self.async_abort(reason="untrusted")
        return await self._async_to_key(offer)

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Change the address the entry reaches its controller at.

        Connects with the entry's own key when the offer carries the entry's trust and authority. Another authority
        asks for a pairing code, which vouches for it. Every submit fetches its own offer, as the address may differ
        from the last one. The entry changes only once the controller answering has the entry's serial.
        """
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            host, port = user_input[CONF_HOST].strip(), user_input[CONF_PORT]
            offer = await self._async_offer(host, port)
            if offer == "untrusted":
                return self.async_abort(reason="untrusted")
            if isinstance(offer, str):
                errors["base"] = offer
            elif not same_authority(offer, entry.data):
                self._moved = (host, port, offer)
                return await self.async_step_reconfigure_code()
            else:
                try:
                    hello = await self._async_hello(
                        async_get_clientsession(self.hass), offer, Key.from_dict(entry.data[CONF_KEY])
                    )
                except InvalidAuth:
                    errors["base"] = "invalid_auth_reconfigure"
                except BoneIOError as err:
                    errors["base"] = _retry_error(err) or "cannot_connect"
                else:
                    await self.async_set_unique_id(hello.serial, raise_on_progress=False)
                    self._abort_if_unique_id_mismatch(reason="reconfigure_wrong_device")
                    return self.async_update_reload_and_abort(entry, data_updates={CONF_HOST: host, CONF_PORT: port})
        schema = probatio.Schema({probatio.Required(CONF_HOST): str, probatio.Required(CONF_PORT): int})
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                schema, user_input or {CONF_HOST: entry.data[CONF_HOST], CONF_PORT: entry.data[CONF_PORT]}
            ),
            errors=errors,
        )

    async def async_step_reconfigure_code(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The new address has another authority than the entry's: a pairing code makes a new key for it."""
        if self._moved is None:
            return self.async_abort(reason="untrusted")
        offer = self._moved[2]
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _syntax_error(user_input[CONF_CODE])
            if not errors:
                result = await self._async_use_code(offer, user_input[CONF_CODE])
                if not isinstance(result, str):
                    return result
                errors["base"] = result
        return self.async_show_form(step_id="reconfigure_code", data_schema=_CODE_SCHEMA, errors=errors)


class BoneIOOptionsFlow(OptionsFlow):
    """Whether device areas set in Home Assistant go to the controller; read at each change, so nothing reloads."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        current = self.config_entry.options.get(CONF_SYNC_AREAS, True)
        schema = probatio.Schema({probatio.Required(CONF_SYNC_AREAS, default=current): bool})
        return self.async_show_form(step_id="init", data_schema=schema)
