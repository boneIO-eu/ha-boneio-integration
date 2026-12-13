"""Config flow for boneIO Black."""

from __future__ import annotations

from base64 import b64decode, b64encode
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
    NotEnabled,
    NotReady,
    PairingError,
    PairingOffer,
    RateLimited,
    UnsupportedVersion,
    comparison_code,
    create_key,
    fetch_pairing,
)
from aiohttp import ClientSession
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_ZEROCONF,
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    FlowType,
    OptionsFlow,
)
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT, CONF_USERNAME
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

# A code form confirms only with this box ticked: a post without it, such as one meant for another form, is refused
# by the schema.
CODES_MATCH = "codes_match"
_CODES_MATCH_SCHEMA = probatio.Schema({probatio.Required(CODES_MATCH): bool})

# Errors that leave the person on the same form, by the error code the form shows.
_RETRY_ERRORS: tuple[tuple[type[BoneIOError], str], ...] = (
    (RateLimited, "rate_limited"),
    (NotReady, "not_ready"),
    (CannotConnect, "cannot_connect"),
)


def _retry_error(err: BoneIOError) -> str | None:
    return next((code for kind, code in _RETRY_ERRORS if isinstance(err, kind)), None)


class BoneIOConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the setup of a boneIO Black controller.

    A password is asked for, and a key made with it, only once the controller's certificate is trusted: with
    ``pinned`` trust, after the person confirmed the code the controller's panel shows. The password lives
    only in the call that makes the key.

    Re-authentication pairs again at the entry's address. When the controller offers the authority and trust the
    entry keeps, the offer's context trusts exactly that authority and only the password is asked for; otherwise the
    person first compares the old code with the new one. The entry changes only once the controller answering with
    the new key has the entry's serial.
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
        # The offer whose code the person confirmed.
        self._confirmed: PairingOffer | None = None

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the controller's address."""
        errors: dict[str, str] = {}
        if user_input is not None:
            host, port = user_input[CONF_HOST].strip(), user_input[CONF_PORT]
            self._async_abort_entries_match({CONF_HOST: host, CONF_PORT: port})
            result = await self._async_pair(host, port)
            if isinstance(result, str):
                errors["base"] = result
            else:
                return result
        schema = probatio.Schema(
            {probatio.Required(CONF_HOST): str, probatio.Required(CONF_PORT, default=DEFAULT_PORT): int}
        )
        return self.async_show_form(
            step_id="user", data_schema=self.add_suggested_values_to_schema(schema, user_input), errors=errors
        )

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
        return self.async_show_form(step_id="discovery_confirm", description_placeholders=placeholders)

    async def async_step_discovery_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Pair with the announced controller once the person agrees."""
        if self._discovered is None:
            return self.async_abort(reason="untrusted")
        host, port, _ = self._discovered
        placeholders = self.context["title_placeholders"]
        errors: dict[str, str] = {}
        if user_input is not None:
            result = await self._async_pair(host, port)
            if result == "certificate":
                return self.async_abort(reason="certificate_by_address")
            if not isinstance(result, str):
                return result
            errors["base"] = result
        return self.async_show_form(step_id="discovery_confirm", description_placeholders=placeholders, errors=errors)

    async def _async_pair(self, host: str, port: int) -> ConfigFlowResult | str:
        """Fetch the pairing offer, then go on to the code or the credentials.

        Returns an error code when the caller's form should be shown again with it; the flow is aborted
        when the controller cannot be trusted.
        """
        offer = await self._async_hold_offer(host, port)
        if offer == "untrusted":
            return self.async_abort(reason="untrusted")
        if isinstance(offer, str):
            return offer
        if offer.trust == "pinned":
            return await self.async_step_code()
        return await self.async_step_credentials()

    async def _async_hold_offer(self, host: str, port: int) -> PairingOffer | str:
        """The one offer of this attempt, fetched only while none is held.

        Of runs fetching at the same time, the first to complete takes hold; the others drop their own result and
        answer with the held offer, so every form shows the same codes and a confirmation can only be for them.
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

    async def async_step_code(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Let the person confirm the code is the one the controller's panel shows."""
        offer = self._offer
        if offer is None or offer.trust != "pinned":
            return self.async_abort(reason="untrusted")
        errors: dict[str, str] = {}
        if user_input is not None:
            if user_input.get(CODES_MATCH) is True:
                self._confirmed = offer
                return await self.async_step_credentials()
            errors["base"] = "codes_not_confirmed"
        return self.async_show_form(
            step_id="code",
            data_schema=_CODES_MATCH_SCHEMA,
            description_placeholders={"code": offer.code or ""},
            errors=errors,
        )

    async def async_step_credentials(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for an administrator's user name and password and make the key; a pinned offer must be confirmed."""
        offer = self._offer
        if offer is None or (offer.trust == "pinned" and offer is not self._confirmed):
            return self.async_abort(reason="untrusted")
        return await self._async_credentials("credentials", offer, user_input)

    async def _async_credentials(
        self, step_id: str, offer: PairingOffer, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            name = f"Home Assistant ({self.hass.config.location_name})"[:KEY_NAME_LIMIT]
            session = async_get_clientsession(self.hass)
            try:
                key = await create_key(session, offer, user_input[CONF_USERNAME], user_input[CONF_PASSWORD], name=name)
            except InvalidAuth:
                errors["base"] = "invalid_auth"
            except Forbidden:
                errors["base"] = "not_admin"
            except CertificateError:
                return self.async_abort(reason="untrusted")
            except BoneIOError as err:
                errors["base"] = _retry_error(err) or "cannot_connect"
            else:
                # A key exists on the controller from here on: never ask for the password again.
                return await self._async_finish(session, offer, key, name)
        schema = probatio.Schema(
            {
                probatio.Required(CONF_USERNAME): str,
                probatio.Required(CONF_PASSWORD): TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD)),
            }
        )
        suggested = {CONF_USERNAME: user_input[CONF_USERNAME]} if user_input else None
        return self.async_show_form(
            step_id=step_id, data_schema=self.add_suggested_values_to_schema(schema, suggested), errors=errors
        )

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
        if self.source == SOURCE_REAUTH:
            entry = self._get_reauth_entry()
            if hello.serial != entry.unique_id:
                return self.async_abort(reason="wrong_device", description_placeholders=left)
            return self.async_update_reload_and_abort(entry, data_updates=trust)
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
        """Fetch the offer at the entry's address, unless one is held.

        An offer that cannot be trusted ends the flow; any other failure is shown on a form that tries again.
        """
        data = self._get_reauth_entry().data
        offer = await self._async_hold_offer(data[CONF_HOST], data[CONF_PORT])
        if offer == "untrusted":
            return self.async_abort(reason="untrusted")
        if isinstance(offer, str):
            error = "reauth_certificate" if offer == "certificate" else offer
            return self.async_show_form(step_id="reauth_confirm", errors={"base": error})
        if same_authority(offer, data):
            return await self.async_step_reauth_credentials()
        return await self.async_step_reauth_code()

    async def async_step_reauth_code(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Show the old code and the new one; only a confirmation lets the password be asked for.

        A side without a code (``hostname`` trust) has its own step, whose text tells that change.
        """
        offer = self._offer
        if offer is None:
            return self.async_abort(reason="untrusted")
        errors: dict[str, str] = {}
        if user_input is not None:
            if user_input.get(CODES_MATCH) is True:
                self._confirmed = offer
                return await self.async_step_reauth_credentials()
            errors["base"] = "codes_not_confirmed"
        stored = self._get_reauth_entry().data[CONF_CA]
        placeholders = {}
        if stored is not None:
            placeholders["old_code"] = comparison_code(b64decode(stored))
        if offer.code is not None:
            placeholders["new_code"] = offer.code
        if "old_code" not in placeholders:
            step_id = "reauth_code_new_only"
        elif "new_code" not in placeholders:
            step_id = "reauth_code_old_only"
        else:
            step_id = "reauth_code"
        return self.async_show_form(
            step_id=step_id, data_schema=_CODES_MATCH_SCHEMA, description_placeholders=placeholders, errors=errors
        )

    async_step_reauth_code_new_only = async_step_reauth_code
    async_step_reauth_code_old_only = async_step_reauth_code

    async def async_step_reauth_credentials(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for an administrator's user name and password again and make a new key.

        Only for an offer the person confirmed, or one with the authority and trust the entry keeps.
        """
        offer = self._offer
        if offer is None or (offer is not self._confirmed and not same_authority(offer, self._get_reauth_entry().data)):
            return self.async_abort(reason="untrusted")
        return await self._async_credentials("reauth_credentials", offer, user_input)

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Change the address the entry reaches its controller at.

        Never asks for a password: it connects with the entry's own key, so the offer must carry the entry's trust and
        authority. Every submit fetches its own offer, as the address may differ from the last one. The entry changes
        only once the controller answering has the entry's serial.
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
                errors["base"] = "authority_differs"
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


class BoneIOOptionsFlow(OptionsFlow):
    """Whether device areas set in Home Assistant go to the controller; read at each change, so nothing reloads."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        current = self.config_entry.options.get(CONF_SYNC_AREAS, True)
        schema = probatio.Schema({probatio.Required(CONF_SYNC_AREAS, default=current): bool})
        return self.async_show_form(step_id="init", data_schema=schema)
