"""The integration's own SimpliSafe login, systems and events.

The integration signs in to SimpliSafe itself, through simplipy, and keeps
its own refresh token. It does not read anything from Home Assistant's
built-in SimpliSafe integration.
"""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from simplipy.api import API
from simplipy.device.camera import Camera as SimplipyCamera
from simplipy.errors import InvalidCredentialsError, SimplipyError, WebsocketError
from simplipy.system.v3 import SystemV3
from simplipy.websocket import WebsocketEvent

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_TOKEN
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    DOMAIN,
    EVENT_TOPIC,
    LEGACY_PROVIDERS,
    LOGGER,
    UPDATE_INTERVAL_SECONDS,
    WEBSOCKET_RETRIES,
    WEBSOCKET_RETRY_DELAY_SECONDS,
)

if TYPE_CHECKING:
    from .data import LegacyCamerasConfigEntry


def web_rtc_provider(camera: SimplipyCamera) -> str | None:
    """Return the streaming provider a camera reports."""
    admin = camera.camera_settings.get("admin") or {}
    provider = admin.get("webRTCProvider")
    return str(provider) if provider is not None else None


def is_legacy_camera(camera: SimplipyCamera) -> bool:
    """Return whether a camera streams from the legacy media server."""
    return web_rtc_provider(camera) in LEGACY_PROVIDERS


@dataclass(slots=True)
class Target:
    """What one request needs: the login and the camera."""

    api: API
    system: SystemV3
    camera: SimplipyCamera


@dataclass(frozen=True, slots=True)
class CameraRef:
    """Where to find one legacy camera on the account."""

    system_id: int
    camera_id: str


class SimpliSafeHub:
    """The account: its login, systems, updates and websocket events."""

    def __init__(
        self, hass: HomeAssistant, entry: LegacyCamerasConfigEntry, api: API
    ) -> None:
        """Initialize."""
        self._hass = hass
        self._entry = entry
        self.api = api
        self.systems: dict[int, SystemV3] = {}
        self._websocket_task: asyncio.Task[None] | None = None
        self.coordinator: DataUpdateCoordinator[None] = DataUpdateCoordinator(
            hass,
            LOGGER,
            config_entry=entry,
            name="SimpliSafe Legacy Cameras",
            update_interval=timedelta(seconds=UPDATE_INTERVAL_SECONDS),
            update_method=self._async_update,
        )

    async def async_init(self) -> None:
        """Load the systems, save the login and start listening for events."""
        systems = await self.api.async_get_systems()
        self.systems = {
            system_id: system
            for system_id, system in systems.items()
            if isinstance(system, SystemV3)
        }
        self._async_register_devices()

        self._entry.async_on_unload(
            self.api.add_refresh_token_callback(self._async_handle_refresh_token)
        )
        # simplipy swaps the refresh token when it signs in; keep the new one.
        self._async_save_refresh_token(self.api.refresh_token)

        if self.api.websocket is not None:
            self._entry.async_on_unload(
                self.api.websocket.add_event_callback(self._async_on_event)
            )
            self._async_start_websocket()

    async def async_shutdown(self) -> None:
        """Stop listening for events."""
        await self._async_stop_websocket()

    @callback
    def legacy_cameras(self) -> list[CameraRef]:
        """Return every camera that streams from the legacy media server."""
        found: list[CameraRef] = []
        for system_id, system in self.systems.items():
            for camera_id, camera in system.cameras.items():
                if is_legacy_camera(camera):
                    found.append(CameraRef(system_id, camera_id))
                else:
                    LOGGER.debug(
                        "Skipping a camera that uses the %s provider",
                        web_rtc_provider(camera),
                    )
        return found

    @callback
    def find_target(self, ref: CameraRef) -> Target | None:
        """Return the login and camera for one camera, if it is still there."""
        system = self.systems.get(ref.system_id)
        if system is None:
            return None
        camera = system.cameras.get(ref.camera_id)
        if camera is None or not is_legacy_camera(camera):
            return None
        return Target(self.api, system, camera)

    @callback
    def device_info(self, ref: CameraRef) -> DeviceInfo:
        """Return the device of one camera."""
        return DeviceInfo(identifiers={(DOMAIN, ref.camera_id)})

    @callback
    def _async_register_devices(self) -> None:
        """Make a device for each legacy camera."""
        device_registry = dr.async_get(self._hass)
        for ref in self.legacy_cameras():
            system = self.systems[ref.system_id]
            camera = system.cameras[ref.camera_id]
            data = system.camera_data.get(ref.camera_id, {})
            admin = camera.camera_settings.get("admin") or {}
            device_registry.async_get_or_create(
                config_entry_id=self._entry.entry_id,
                identifiers={(DOMAIN, ref.camera_id)},
                manufacturer="SimpliSafe",
                model=camera.camera_type.name.capitalize().replace("_", " "),
                model_id=data.get("model"),
                name=camera.name,
                sw_version=admin.get("firmwareVersion"),
            )

    async def _async_update(self) -> None:
        """Refresh the systems, which hold camera status and alarm state."""
        try:
            await asyncio.gather(
                *(system.async_update(cached=False) for system in self.systems.values())
            )
        except InvalidCredentialsError as err:
            await self._async_stop_websocket()
            raise ConfigEntryAuthFailed("SimpliSafe refused the login") from err
        except SimplipyError as err:
            raise UpdateFailed(f"Could not update from SimpliSafe: {err}") from err
        self._async_start_websocket()

    @callback
    def _async_save_refresh_token(self, token: str | None) -> None:
        if token and token != self._entry.data.get(CONF_TOKEN):
            LOGGER.debug("Saving the new SimpliSafe refresh token")
            self._hass.config_entries.async_update_entry(
                self._entry, data={**self._entry.data, CONF_TOKEN: token}
            )

    async def _async_handle_refresh_token(self, token: str) -> None:
        """Save a new refresh token and reconnect the websocket with it."""
        self._async_save_refresh_token(token)
        await self._async_stop_websocket()
        self._async_start_websocket()

    @callback
    def _async_on_event(self, event: WebsocketEvent) -> None:
        """Pass a websocket event on to this integration's entities."""
        LOGGER.debug("SimpliSafe event %s", getattr(event, "event_type", None))
        async_dispatcher_send(self._hass, EVENT_TOPIC.format(event.system_id), event)

    @callback
    def _async_start_websocket(self) -> None:
        """Start the websocket task unless it is running."""
        if self.api.websocket is None or self._entry.state not in (
            ConfigEntryState.LOADED,
            ConfigEntryState.SETUP_IN_PROGRESS,
        ):
            return
        if self._websocket_task is not None and not self._websocket_task.done():
            return
        self._websocket_task = self._entry.async_create_background_task(
            self._hass, self._async_websocket_loop(), "SimpliSafe legacy cameras events"
        )

    async def _async_stop_websocket(self) -> None:
        task, self._websocket_task = self._websocket_task, None
        if task is None or task.done():
            return
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    async def _async_websocket_loop(self) -> None:
        """Keep the websocket connected, with a few retries after errors.

        After the last retry the task ends; the next successful update starts
        it again.
        """
        if (websocket := self.api.websocket) is None:
            return
        retries = 0
        while True:
            try:
                await websocket.async_connect()
                await websocket.async_listen()
                retries = 0
            except asyncio.CancelledError:
                await websocket.async_disconnect()
                raise
            except WebsocketError as err:
                retries += 1
                if retries > WEBSOCKET_RETRIES:
                    LOGGER.warning(
                        "Lost SimpliSafe's event connection (%s); trying again "
                        "after the next update",
                        err,
                    )
                    return
                delay = WEBSOCKET_RETRY_DELAY_SECONDS * 2 ** (retries - 1)
                LOGGER.debug("Websocket error (%s); retrying in %s s", err, delay)
                await asyncio.sleep(delay)


@callback
def async_get_hub(hass: HomeAssistant) -> SimpliSafeHub | None:
    """Return the hub of the set-up entry, if there is one.

    Home Assistant removes runtime_data when the entry unloads.
    """
    for entry in hass.config_entries.async_entries(DOMAIN):
        hub: Any = getattr(getattr(entry, "runtime_data", None), "hub", None)
        if isinstance(hub, SimpliSafeHub):
            return hub
    return None


@callback
def async_find_legacy_cameras(hass: HomeAssistant) -> list[CameraRef]:
    """Return every legacy camera of the set-up entry."""
    hub = async_get_hub(hass)
    return hub.legacy_cameras() if hub is not None else []


@callback
def async_find_target(hass: HomeAssistant, ref: CameraRef) -> Target | None:
    """Return the login and camera for one camera, while the entry is set up."""
    hub = async_get_hub(hass)
    return hub.find_target(ref) if hub is not None else None
