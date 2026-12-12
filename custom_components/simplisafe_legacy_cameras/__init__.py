"""SimpliSafe Legacy Cameras.

Adds live view and snapshots to SimpliSafe cameras that stream from
SimpliSafe's legacy media server. It reuses the login, systems and devices of
Home Assistant's built-in SimpliSafe integration.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
import weakref

from homeassistant.config_entries import (
    SIGNAL_CONFIG_ENTRY_CHANGED,
    ConfigEntry,
    ConfigEntryChange,
    ConfigEntryState,
)
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from .const import DOMAIN, SIMPLISAFE_DOMAIN
from .view import LegacyCameraStreamView, StreamRegistry

PLATFORMS = [Platform.CAMERA, Platform.IMAGE]


@dataclass
class DomainData:
    """State shared by the integration for the life of Home Assistant."""

    streams: StreamRegistry = field(default_factory=StreamRegistry)
    view_registered: bool = False


@callback
def _simplisafe_fingerprint(hass: HomeAssistant) -> frozenset[tuple[str, Any]]:
    """Identify the currently loaded SimpliSafe entries and their data.

    Weak references compare by identity once their object is gone, so a new
    data object never matches an old one, unlike id(), which can be reused.
    """
    return frozenset(
        (entry.entry_id, _ref(getattr(entry, "runtime_data", None)))
        for entry in hass.config_entries.async_entries(SIMPLISAFE_DOMAIN)
        if entry.state is ConfigEntryState.LOADED
    )


def _ref(value: Any) -> Any:
    try:
        return weakref.ref(value)
    except TypeError:
        return id(value)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up the integration."""
    data: DomainData = hass.data.setdefault(DOMAIN, DomainData())
    if not data.view_registered:
        # Routes cannot be removed, so the view is registered once per run.
        hass.http.register_view(LegacyCameraStreamView(data.streams))
        data.view_registered = True

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # When the built-in integration loads, unloads or reloads, its data
    # objects are replaced, so rebuild the cameras from the new ones.
    fingerprint = _simplisafe_fingerprint(hass)

    @callback
    def _async_entry_changed(change: ConfigEntryChange, changed: ConfigEntry) -> None:
        if changed.domain != SIMPLISAFE_DOMAIN:
            return
        if _simplisafe_fingerprint(hass) != fingerprint:
            hass.config_entries.async_schedule_reload(entry.entry_id)

    entry.async_on_unload(
        async_dispatcher_connect(
            hass, SIGNAL_CONFIG_ENTRY_CHANGED, _async_entry_changed
        )
    )
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload the integration."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
