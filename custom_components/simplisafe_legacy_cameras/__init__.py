"""SimpliSafe Legacy Cameras.

Adds live view and snapshots to SimpliSafe cameras that stream from
SimpliSafe's legacy media server. It reuses the login, systems and devices of
Home Assistant's built-in SimpliSafe integration.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any
import weakref

from homeassistant.components.frontend import add_extra_js_url, remove_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import (
    SIGNAL_CONFIG_ENTRY_CHANGED,
    ConfigEntry,
    ConfigEntryChange,
    ConfigEntryState,
)
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.event import async_track_time_change

from . import websocket_api
from .archive import PictureArchive
from .const import (
    CARD_URL,
    CONF_KEEP_DAYS,
    DEFAULT_KEEP_DAYS,
    DOMAIN,
    SIMPLISAFE_DOMAIN,
)
from .view import LegacyCameraStreamView, StreamRegistry

_CARD_FILE = Path(__file__).parent / "frontend" / "simplisafe-timeline-card.js"

PLATFORMS = [Platform.CAMERA, Platform.IMAGE]


@dataclass
class DomainData:
    """State shared by the integration for the life of Home Assistant."""

    streams: StreamRegistry = field(default_factory=StreamRegistry)
    view_registered: bool = False
    # The card's link with its version, once the card is served.
    card_url: str | None = None
    # Saved event pictures; None while saving is off.
    archive: PictureArchive | None = None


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
        # Routes cannot be removed, so they are registered once per run.
        # While the entry is unloaded they answer 404 or with no pictures.
        hass.http.register_view(LegacyCameraStreamView(data.streams))
        data.card_url = await _async_register_card(hass)
        websocket_api.async_register(hass)
        data.view_registered = True
    if (card_url := data.card_url) is not None:
        # Dashboards load the card only while the integration is set up.
        add_extra_js_url(hass, card_url)
        entry.async_on_unload(lambda: remove_extra_js_url(hass, card_url))

    data.archive = PictureArchive.from_config(
        hass, int(entry.options.get(CONF_KEEP_DAYS, DEFAULT_KEEP_DAYS))
    )
    if (archive := data.archive) is not None:
        entry.async_create_background_task(
            hass, archive.async_prune(), "Delete old SimpliSafe event pictures"
        )

        async def _async_prune_daily(_now: Any) -> None:
            await archive.async_prune()

        entry.async_on_unload(
            async_track_time_change(
                hass, _async_prune_daily, hour=0, minute=5, second=0
            )
        )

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
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded and (data := hass.data.get(DOMAIN)) is not None:
        data.archive = None
    return unloaded


async def _async_register_card(hass: HomeAssistant) -> str | None:
    """Serve the timeline card; return the link dashboards load it from."""
    if "frontend" not in hass.config.components:
        return None
    manifest = await hass.async_add_executor_job(
        (Path(__file__).parent / "manifest.json").read_text
    )
    version = json.loads(manifest)["version"]
    await hass.http.async_register_static_paths(
        [StaticPathConfig(CARD_URL, str(_CARD_FILE), cache_headers=False)]
    )
    # The version in the link makes browsers fetch the card again after updates.
    return f"{CARD_URL}?v={version}"
