"""Camera entities for SimpliSafe cameras on the legacy media server."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import time
from typing import Any
from urllib.parse import urlencode

from aiohttp import ClientResponse, web
from simplipy.api import API
from simplipy.device.camera import Camera as SimplipyCamera
from simplipy.system import SystemStates
from simplipy.system.v3 import SystemV3

from homeassistant.components.camera import Camera, CameraEntityFeature
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import (
    DEFAULT_WIDTH,
    DOMAIN,
    FAILURE_BACKOFF_SECONDS,
    LEGACY_PROVIDERS,
    LOGGER,
    SIMPLISAFE_DOMAIN,
    SNAPSHOT_CACHE_SECONDS,
    STREAM_QUERY_KEY,
    STREAM_READ_TIMEOUT_SECONDS,
    STREAM_VIEW_URL,
)
from .media import (
    STREAM_TIMEOUT,
    MediaError,
    async_fetch_snapshot,
    async_open_media,
    flv_url,
)
from .relay import SharedFlvStream
from .view import StreamRegistry

_HOME_STATES = {SystemStates.HOME, SystemStates.HOME_COUNT}
_AWAY_STATES = {SystemStates.AWAY, SystemStates.AWAY_COUNT}


def web_rtc_provider(camera: SimplipyCamera) -> str | None:
    """Return the streaming provider a camera reports."""
    admin = camera.camera_settings.get("admin") or {}
    provider = admin.get("webRTCProvider")
    return str(provider) if provider is not None else None


def is_legacy_camera(camera: SimplipyCamera) -> bool:
    """Return whether a camera streams from the legacy media server."""
    return web_rtc_provider(camera) in LEGACY_PROVIDERS


def shutter_is_closed(camera: SimplipyCamera, state: SystemStates) -> bool:
    """Return whether the privacy shutter is set to be closed in this state.

    Asking for a picture while the shutter is closed would open it, so
    snapshots are skipped then (as homebridge-simplisafe3 does). States other
    than off, home and away, such as an alarm, are left to the camera.
    """
    if state is SystemStates.OFF:
        return not camera.shutter_open_when_off
    if state in _HOME_STATES:
        return not camera.shutter_open_when_home
    if state in _AWAY_STATES:
        return not camera.shutter_open_when_away
    return False


def simplisafe_api(runtime: Any) -> API | None:
    """Return the simplipy API object held by the built-in integration.

    The built-in integration keeps it in a private attribute. This is checked
    at runtime so a change there makes cameras unavailable instead of failing.
    """
    api = getattr(runtime, "_api", None)
    return api if isinstance(api, API) else None


def simplisafe_systems(runtime: Any) -> dict[Any, Any]:
    """Return the built-in integration's systems, or nothing if they moved."""
    systems = getattr(runtime, "systems", None)
    return systems if isinstance(systems, dict) else {}


@dataclass(slots=True)
class _Target:
    """What one request needs: the login and the camera."""

    api: API
    system: SystemV3
    camera: SimplipyCamera


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a camera entity for every legacy SimpliSafe camera."""
    registry: StreamRegistry = hass.data[DOMAIN].streams
    device_registry = dr.async_get(hass)
    entities: list[SimpliSafeLegacyCamera] = []

    for source in hass.config_entries.async_loaded_entries(SIMPLISAFE_DOMAIN):
        runtime = getattr(source, "runtime_data", None)
        if runtime is None or simplisafe_api(runtime) is None:
            LOGGER.warning(
                "The SimpliSafe integration's data was not in the expected form; "
                "its cameras were skipped"
            )
            continue
        for system_id, system in simplisafe_systems(runtime).items():
            if not isinstance(system, SystemV3):
                continue
            for camera_id, camera in system.cameras.items():
                if not is_legacy_camera(camera):
                    LOGGER.debug(
                        "Skipping a camera that uses the %s provider",
                        web_rtc_provider(camera),
                    )
                    continue
                # Attach to the device the built-in integration made; never
                # create one of our own.
                device = device_registry.async_get_device_by_identifier(
                    (SIMPLISAFE_DOMAIN, camera.serial), source.entry_id
                )
                if device is None:
                    continue
                entities.append(
                    SimpliSafeLegacyCamera(
                        registry, source.entry_id, system_id, camera_id, device
                    )
                )

    async_add_entities(entities)


class SimpliSafeLegacyCamera(Camera):
    """A SimpliSafe camera served by the legacy media server."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_brand = "SimpliSafe"
    _attr_supported_features = CameraEntityFeature.STREAM

    def __init__(
        self,
        registry: StreamRegistry,
        source_entry_id: str,
        system_id: int,
        camera_id: str,
        device: dr.DeviceEntry,
    ) -> None:
        """Initialize."""
        super().__init__()
        self._registry = registry
        self._source_entry_id = source_entry_id
        self._system_id = system_id
        self._camera_id = camera_id
        self._token: str | None = None
        self._last_available: bool | None = None
        self._attr_unique_id = f"{camera_id}-legacy-camera"
        self.device_entry = device

        self._snapshot: bytes | None = None
        self._snapshot_at = 0.0
        self._retry_after = 0.0
        self._snapshot_lock = asyncio.Lock()
        self._shared = SharedFlvStream("a camera", self._async_open_flv)
        self._viewer_count = 0

    @callback
    def _async_target(self) -> _Target | None:
        """Look up the login and camera from the built-in integration."""
        entry = self.hass.config_entries.async_get_entry(self._source_entry_id)
        if entry is None or entry.state is not ConfigEntryState.LOADED:
            return None
        runtime = getattr(entry, "runtime_data", None)
        if runtime is None or (api := simplisafe_api(runtime)) is None:
            return None
        system = simplisafe_systems(runtime).get(self._system_id)
        if not isinstance(system, SystemV3):
            return None
        camera = system.cameras.get(self._camera_id)
        if camera is None or not is_legacy_camera(camera):
            return None
        return _Target(api, system, camera)

    @property
    def available(self) -> bool:
        """Return whether the camera is online."""
        if not super().available or (target := self._async_target()) is None:
            return False
        status = target.system.camera_data.get(self._camera_id, {}).get("status")
        return status == "online"

    async def async_internal_added_to_hass(self) -> None:
        """Give the camera its stream token.

        This runs before the camera's own setup, which asks stream_source()
        to pick a WebRTC provider (go2rtc). An entity that is never added
        (for example a disabled one) never gets a token.
        """
        if self._token is None:
            self._token = self._registry.add(self)
        self.async_on_remove(self._async_forget_token)
        self.async_on_remove(self._shared.close)
        await super().async_internal_added_to_hass()

    async def async_added_to_hass(self) -> None:
        """Follow the built-in integration's updates."""
        await super().async_added_to_hass()
        self._shared.name = self.entity_id
        self._last_available = self.available

        entry = self.hass.config_entries.async_get_entry(self._source_entry_id)
        coordinator = getattr(getattr(entry, "runtime_data", None), "coordinator", None)
        if coordinator is not None:
            self.async_on_remove(
                coordinator.async_add_listener(self._async_handle_update)
            )

    @callback
    def _async_handle_update(self) -> None:
        """Write state, and re-pick the WebRTC provider when availability changes.

        A camera that was offline had no stream source, so no provider was
        chosen for it; one is chosen once it comes online.
        """
        available = self.available
        if available != self._last_available:
            self._last_available = available
            # async_refresh_providers also writes the state.
            self.hass.async_create_task(self.async_refresh_providers())
            return
        self.async_write_ha_state()

    @callback
    def _async_forget_token(self) -> None:
        if self._token is not None:
            self._registry.remove(self._token)
            self._token = None

    def _local_base_url(self) -> str:
        """Return the URL go2rtc and the stream worker use to reach us."""
        api_config = self.hass.config.api
        if api_config is None:
            raise RuntimeError("Home Assistant's HTTP server is not set up")
        scheme = "https" if api_config.use_ssl else "http"
        return f"{scheme}://127.0.0.1:{api_config.port}"

    async def stream_source(self) -> str | None:
        """Return the local relay URL for this camera."""
        if self._token is None or not self.available:
            return None
        if self.hass.config.api is not None and self.hass.config.api.use_ssl:
            # The certificate will not be for 127.0.0.1.
            self.stream_options["verify_ssl"] = False
        query = urlencode({STREAM_QUERY_KEY: self._token})
        return f"{self._local_base_url()}{STREAM_VIEW_URL}?{query}"

    async def _async_open_flv(self) -> ClientResponse:
        """Connect to the camera's FLV stream on SimpliSafe's media server."""
        if (target := self._async_target()) is None:
            raise MediaError("The camera is not available")
        try:
            return await async_open_media(
                async_get_clientsession(self.hass),
                target.api,
                flv_url(self._camera_id, DEFAULT_WIDTH),
                STREAM_TIMEOUT,
            )
        except MediaError as err:
            self._note_failure(err)
            raise

    async def async_relay_stream(self, request: web.Request) -> web.StreamResponse:
        """Copy the camera's FLV stream to a local consumer.

        Consumers watching at the same time share one SimpliSafe connection.
        """
        if self._async_target() is None:
            raise web.HTTPServiceUnavailable
        shared = self._shared.connected
        # After a failure, wait before asking SimpliSafe again, but anyone may
        # join a stream that is already open.
        if not shared and time.monotonic() < self._retry_after:
            raise web.HTTPServiceUnavailable

        try:
            subscriber = await self._shared.async_subscribe()
        except MediaError as err:
            LOGGER.warning("Could not start the stream for %s: %s", self.entity_id, err)
            raise web.HTTPBadGateway from err
        except Exception as err:
            LOGGER.exception(
                "Unexpected error starting the stream for %s", self.entity_id
            )
            raise web.HTTPBadGateway from err

        self._viewer_count += 1
        viewer = self._viewer_count
        LOGGER.debug(
            "Viewer %s of %s (%s) joined %s",
            viewer,
            self.entity_id,
            request.headers.get("User-Agent", "an unknown client"),
            "a shared stream" if shared else "a new stream",
        )
        started = time.monotonic()
        response = web.StreamResponse(
            headers={"Content-Type": "video/x-flv", "Cache-Control": "no-store"}
        )
        reason = None
        try:
            await response.prepare(request)
            async for data in subscriber:
                async with asyncio.timeout(STREAM_READ_TIMEOUT_SECONDS):
                    await response.write(data)
            reason = subscriber.end_reason
        except TimeoutError:
            reason = "the viewer stopped reading"
        except ConnectionResetError:
            # Includes aiohttp's ClientConnectionResetError from write().
            reason = "the viewer disconnected"
        except asyncio.CancelledError:
            reason = "the viewer disconnected"
            raise
        finally:
            self._shared.unsubscribe(subscriber)
            LOGGER.debug(
                "Viewer %s of %s left after %.0f s: %s",
                viewer,
                self.entity_id,
                time.monotonic() - started,
                reason,
            )
        return response

    def _note_failure(self, err: MediaError) -> None:
        """Back off after a failure so nothing hammers SimpliSafe."""
        self._retry_after = time.monotonic() + FAILURE_BACKOFF_SECONDS
        if err.rate_limited:
            LOGGER.warning(
                "SimpliSafe refused a request for %s (HTTP 403, usually rate "
                "limiting); waiting %s s before trying again",
                self.entity_id,
                FAILURE_BACKOFF_SECONDS,
            )

    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        """Return a recent still image.

        Dashboards ask for stills every few seconds, so one picture is reused
        for a while to avoid waking the camera each time.
        """
        async with self._snapshot_lock:
            now = time.monotonic()
            if self._snapshot and now - self._snapshot_at < SNAPSHOT_CACHE_SECONDS:
                return self._snapshot
            if now < self._retry_after:
                return self._snapshot
            if (target := self._async_target()) is None:
                return self._snapshot
            if shutter_is_closed(target.camera, target.system.state):
                LOGGER.debug(
                    "Privacy shutter is closed; no snapshot for %s", self.entity_id
                )
                return None

            try:
                image = await async_fetch_snapshot(
                    async_get_clientsession(self.hass),
                    target.api,
                    self._camera_id,
                    width or DEFAULT_WIDTH,
                )
            except MediaError as err:
                self._note_failure(err)
                LOGGER.debug("Snapshot failed for %s: %s", self.entity_id, err)
                return self._snapshot

            self._snapshot = image
            self._snapshot_at = time.monotonic()
            return image
