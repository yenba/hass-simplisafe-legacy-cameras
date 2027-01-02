"""SimpliSafe Legacy Cameras.

Adds live view and snapshots to SimpliSafe cameras that stream from
SimpliSafe's legacy media server. It signs in to SimpliSafe with its own
login and makes its own camera devices.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from simplipy.api import API
from simplipy.errors import InvalidCredentialsError, SimplipyError

from homeassistant.components.frontend import add_extra_js_url, remove_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.const import CONF_TOKEN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_change

from . import websocket_api
from .archive import PictureArchive
from .const import CARD_URL, CONF_KEEP_DAYS, DEFAULT_KEEP_DAYS, DOMAIN
from .data import DomainData, LegacyCamerasConfigEntry, RuntimeData
from .simplisafe import SimpliSafeHub
from .view import LegacyCameraStreamView

__all__ = ["DomainData", "LegacyCamerasConfigEntry", "RuntimeData"]

_CARD_FILE = Path(__file__).parent / "frontend" / "simplisafe-timeline-card.js"

PLATFORMS = [Platform.CAMERA, Platform.IMAGE]


async def async_setup_entry(
    hass: HomeAssistant, entry: LegacyCamerasConfigEntry
) -> bool:
    """Set up the integration."""
    # Entries made by 0.2.x and earlier have no login of their own; asking
    # for one starts the reauthentication flow.
    if not entry.data.get(CONF_TOKEN):
        raise ConfigEntryAuthFailed("Sign in to SimpliSafe")

    try:
        api = await API.async_from_refresh_token(
            entry.data[CONF_TOKEN], session=async_get_clientsession(hass)
        )
    except InvalidCredentialsError as err:
        raise ConfigEntryAuthFailed("SimpliSafe refused the login") from err
    except SimplipyError as err:
        raise ConfigEntryNotReady(f"Could not reach SimpliSafe: {err}") from err

    hub = SimpliSafeHub(hass, entry, api)
    try:
        await hub.async_init()
    except InvalidCredentialsError as err:
        await hub.async_shutdown()
        raise ConfigEntryAuthFailed("SimpliSafe refused the login") from err
    except SimplipyError as err:
        await hub.async_shutdown()
        raise ConfigEntryNotReady(
            f"Could not load the SimpliSafe systems: {err}"
        ) from err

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

    entry.runtime_data = RuntimeData(
        hub=hub,
        archive=PictureArchive.from_config(
            hass, int(entry.options.get(CONF_KEEP_DAYS, DEFAULT_KEEP_DAYS))
        ),
    )
    if (archive := entry.runtime_data.archive) is not None:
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

    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: LegacyCamerasConfigEntry
) -> bool:
    """Unload the integration."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.hub.async_shutdown()
    return unloaded


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: LegacyCamerasConfigEntry, device: dr.DeviceEntry
) -> bool:
    """Allow deleting a camera's device once the camera is gone from the account."""
    current = {ref.camera_id for ref in entry.runtime_data.hub.legacy_cameras()}
    return not any(
        domain == DOMAIN and camera_id in current
        for domain, camera_id in device.identifiers
    )


async def _async_register_card(hass: HomeAssistant) -> str | None:
    """Serve the timeline card; return the link dashboards load it from."""
    if "frontend" not in hass.config.components:
        return None
    card = await hass.async_add_executor_job(_CARD_FILE.read_bytes)
    await hass.http.async_register_static_paths(
        [StaticPathConfig(CARD_URL, str(_CARD_FILE), cache_headers=False)]
    )
    # A hash of the card in the link makes browsers, and the frontend's
    # service worker, load the card again whenever it changes, even when the
    # version number stays the same.
    return f"{CARD_URL}?v={hashlib.sha256(card).hexdigest()[:12]}"
