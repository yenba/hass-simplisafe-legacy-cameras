"""Config flow for SimpliSafe Legacy Cameras."""

from __future__ import annotations

from typing import Any

import probatio

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.core import callback
from homeassistant.helpers import selector

from .const import (
    CONF_KEEP_DAYS,
    DEFAULT_KEEP_DAYS,
    DOMAIN,
    MAX_KEEP_DAYS,
    SIMPLISAFE_DOMAIN,
)


class SimpliSafeLegacyCamerasConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add the integration; it needs no settings of its own."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlowHandler:
        """Return the options flow."""
        return OptionsFlowHandler()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm and create the entry."""
        if not self.hass.config_entries.async_entries(SIMPLISAFE_DOMAIN):
            return self.async_abort(reason="simplisafe_not_configured")
        if user_input is None:
            return self.async_show_form(step_id="user")
        return self.async_create_entry(title="SimpliSafe Legacy Cameras", data={})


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
