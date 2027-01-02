"""Config flow for SimpliSafe Legacy Cameras."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import probatio
from simplipy.api import API
from simplipy.errors import InvalidCredentialsError, SimplipyError
from simplipy.util.auth import (
    get_auth0_code_challenge,
    get_auth0_code_verifier,
    get_auth_url,
)

from homeassistant.config_entries import (
    SOURCE_REAUTH,
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_TOKEN, CONF_USERNAME
from homeassistant.core import callback
from homeassistant.helpers import config_validation as cv, selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import (
    AUTH_CODE_DOCS_URL,
    CONF_KEEP_DAYS,
    DEFAULT_KEEP_DAYS,
    DOMAIN,
    LOGGER,
    MAX_KEEP_DAYS,
)

CONF_AUTH_CODE = "auth_code"
# SimpliSafe's authorization codes are 45 characters long.
AUTH_CODE_LENGTH = 45

STEP_USER_SCHEMA = probatio.Schema(
    {probatio.Required(probatio.Secret(CONF_AUTH_CODE)): cv.string}
)


class SimpliSafeLegacyCamerasConfigFlow(ConfigFlow, domain=DOMAIN):
    """Sign in to SimpliSafe with an authorization code."""

    VERSION = 1

    def __init__(self) -> None:
        """Start a sign-in with a new code verifier."""
        self._code_verifier = get_auth0_code_verifier()
        self._auth_url = get_auth_url(get_auth0_code_challenge(self._code_verifier))

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlowHandler:
        """Return the options flow."""
        return OptionsFlowHandler()

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Ask for a new sign-in when the login is missing or refused."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Explain why a new sign-in is needed, then ask for it."""
        if user_input is None:
            return self.async_show_form(step_id="reauth_confirm")
        return await self.async_step_user()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the sign-in link and take the authorization code."""
        errors: dict[str, str] = {}
        if user_input is not None:
            # People often copy the "=" before the code from the address.
            auth_code = user_input[CONF_AUTH_CODE].strip().removeprefix("=")
            if len(auth_code) != AUTH_CODE_LENGTH:
                errors[CONF_AUTH_CODE] = "invalid_auth_code_length"
            else:
                try:
                    api = await API.async_from_auth(
                        auth_code,
                        self._code_verifier,
                        session=async_get_clientsession(self.hass),
                    )
                except InvalidCredentialsError:
                    errors[CONF_AUTH_CODE] = "invalid_auth"
                except SimplipyError as err:
                    LOGGER.error("Could not sign in to SimpliSafe: %s", err)
                    errors["base"] = "cannot_connect"
                else:
                    return await self._async_finish(api)

        return self.async_show_form(
            step_id="user",
            data_schema=STEP_USER_SCHEMA,
            errors=errors,
            description_placeholders={
                "url": self._auth_url,
                "docs_url": AUTH_CODE_DOCS_URL,
            },
        )

    async def _async_finish(self, api: API) -> ConfigFlowResult:
        """Save the login, for a new entry or the one being reauthenticated."""
        user_id = str(api.user_id)
        data = {CONF_USERNAME: user_id, CONF_TOKEN: api.refresh_token}

        if self.source == SOURCE_REAUTH:
            entry = self._get_reauth_entry()
            # Entries made by 0.2.x and earlier have no account yet; any
            # account may sign in to them once.
            if entry.unique_id is not None and entry.unique_id != user_id:
                return self.async_abort(reason="wrong_account")
            return self.async_update_reload_and_abort(
                entry, unique_id=user_id, data=data
            )

        await self.async_set_unique_id(user_id)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(title="SimpliSafe Legacy Cameras", data=data)


class OptionsFlowHandler(OptionsFlowWithReload):
    """Choose how long event pictures are kept."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show and save the options."""
        if user_input is not None:
            return self.async_create_entry(
                data={CONF_KEEP_DAYS: int(user_input[CONF_KEEP_DAYS])}
            )
        keep_days = self.config_entry.options.get(CONF_KEEP_DAYS, DEFAULT_KEEP_DAYS)
        schema = probatio.Schema(
            {
                probatio.Required(CONF_KEEP_DAYS, default=keep_days): probatio.All(
                    selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=0,
                            max=MAX_KEEP_DAYS,
                            step=1,
                            mode=selector.NumberSelectorMode.BOX,
                            unit_of_measurement="days",
                        )
                    ),
                    probatio.Coerce(int),
                    probatio.Range(min=0, max=MAX_KEEP_DAYS),
                )
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
