"""Config flow for boneIO Black."""

from __future__ import annotations

from base64 import b64encode
from typing import Any

import probatio
from aioboneio import (
    BoneIOError,
    CannotConnect,
    CertificateError,
    Client,
    Forbidden,
    InvalidAuth,
    Key,
    NotEnabled,
    NotReady,
    PairingError,
    PairingOffer,
    RateLimited,
    UnsupportedVersion,
    create_key,
    fetch_pairing,
)
from aiohttp import ClientSession
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT, CONF_USERNAME
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import TextSelector, TextSelectorConfig, TextSelectorType
from homeassistant.util.ssl import get_default_context

from .const import CONF_CA, CONF_KEY, CONF_TRUST, DEFAULT_PORT, DOMAIN

# The controller refuses key names longer than this.
KEY_NAME_LIMIT = 64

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
    """

    VERSION = 1

    def __init__(self) -> None:
        self._offer: PairingOffer | None = None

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

    async def _async_pair(self, host: str, port: int) -> ConfigFlowResult | str:
        """Fetch the pairing offer, then go on to the code or the credentials.

        Returns an error code when the caller's form should be shown again with it; the flow is aborted
        when the controller cannot be trusted.
        """
        self._offer = None
        try:
            offer = await fetch_pairing(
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
            return self.async_abort(reason="untrusted")
        except BoneIOError as err:
            return _retry_error(err) or "cannot_connect"
        except ValueError:
            return "invalid_host"
        self._offer = offer
        if offer.trust == "pinned":
            return await self.async_step_code()
        return await self.async_step_credentials()

    async def async_step_code(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Let the person confirm the code is the one the controller's panel shows."""
        offer = self._offer
        if offer is None or offer.trust != "pinned":
            return self.async_abort(reason="untrusted")
        if user_input is not None:
            return await self.async_step_credentials()
        return self.async_show_form(step_id="code", description_placeholders={"code": offer.code or ""})

    async def async_step_credentials(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for an administrator's user name and password and make the key."""
        offer = self._offer
        if offer is None:
            return self.async_abort(reason="untrusted")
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
            step_id="credentials", data_schema=self.add_suggested_values_to_schema(schema, suggested), errors=errors
        )

    async def _async_finish(self, session: ClientSession, offer: PairingOffer, key: Key, name: str) -> ConfigFlowResult:
        """Connect once with the new key and create the entry; every other ending names the key left behind."""
        left = {"name": name}
        client = Client(session, offer.host, key, tls=offer.tls, port=offer.port)
        try:
            await client.start()
            hello = client.hello
        except UnsupportedVersion:
            return self.async_abort(reason="key_left_unsupported_version", description_placeholders=left)
        except BoneIOError:
            hello = None
        finally:
            await client.stop()
        if hello is None:
            return self.async_abort(reason="key_left_cannot_connect", description_placeholders=left)
        await self.async_set_unique_id(hello.serial)
        self._abort_if_unique_id_configured(error="key_left_already_configured", description_placeholders=left)
        return self.async_create_entry(
            title=hello.name,
            data={
                CONF_HOST: offer.host,
                CONF_PORT: offer.port,
                CONF_TRUST: offer.trust,
                CONF_CA: b64encode(offer.ca).decode() if offer.ca is not None else None,
                CONF_KEY: key.to_dict(),
            },
        )
