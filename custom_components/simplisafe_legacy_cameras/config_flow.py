"""Config flow for SimpliSafe Legacy Cameras."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult

from .const import DOMAIN, SIMPLISAFE_DOMAIN


class SimpliSafeLegacyCamerasConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add the integration; it needs no settings of its own."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm and create the entry."""
        if not self.hass.config_entries.async_entries(SIMPLISAFE_DOMAIN):
            return self.async_abort(reason="simplisafe_not_configured")
        if user_input is None:
            return self.async_show_form(step_id="user")
        return self.async_create_entry(title="SimpliSafe Legacy Cameras", data={})
