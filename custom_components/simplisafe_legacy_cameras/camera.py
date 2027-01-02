"""Camera entities for SimpliSafe cameras on the legacy media server."""

from __future__ import annotations

import asyncio
import time
from typing import Any
from urllib.parse import urlencode

from aiohttp import ClientResponse, web
from simplipy.device.camera import Camera as SimplipyCamera
from simplipy.system import SystemStates

from homeassistant.components.camera import Camera, CameraEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import (
    CAMERA_UNIQUE_ID_SUFFIX,
    DEFAULT_WIDTH,
    DOMAIN,
    FAILURE_BACKOFF_SECONDS,
    LOGGER,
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
from .simplisafe import (
    CameraRef,
    Target,
    async_find_legacy_cameras,
    async_find_target,
    async_get_hub,
)
from .view import StreamRegistry

# Entities do not poll: state comes from the integration's coordinator and
# the stream is opened on demand, so updates need no limit.
PARALLEL_UPDATES = 0

_HOME_STATES = {SystemStates.HOME, SystemStates.HOME_COUNT}
_AWAY_STATES = {SystemStates.AWAY, SystemStates.AWAY_COUNT}
# States that only happen while the system is armed, in home or away mode
# (the state does not say which).
_ARMED_STATES = {
    SystemStates.ALARM,
    SystemStates.ALARM_COUNT,
    SystemStates.ENTRY_DELAY,
    SystemStates.EXIT_DELAY,
}


def shutter_is_closed(camera: SimplipyCamera, state: SystemStates) -> bool:
    """Return whether the privacy shutter may be set to be closed in this state.

    Asking for a picture while the shutter is closed would open it, so
    snapshots are skipped then (as homebridge-simplisafe3 does). When the
    state does not say which rule applies, the shutter counts as closed
    unless every rule that could apply leaves it open: an alarm or a delay
    uses the home and away rules, and an error, test or unknown state uses
    all three.
    """
    open_when_off = camera.shutter_open_when_off
    open_when_home = camera.shutter_open_when_home
    open_when_away = camera.shutter_open_when_away
    if state is SystemStates.OFF:
        return not open_when_off
    if state in _HOME_STATES:
        return not open_when_home
    if state in _AWAY_STATES:
        return not open_when_away
    if state in _ARMED_STATES:
        return not (open_when_home and open_when_away)
    return not (open_when_off and open_when_home and open_when_away)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a camera entity for every legacy SimpliSafe camera."""
    registry: StreamRegistry = hass.data[DOMAIN].streams
    cameras = [
        SimpliSafeLegacyCamera(hass, registry, ref)
        for ref in async_find_legacy_cameras(hass)
    ]
    # Each camera gets its stream token before it is added, because the
    # camera base class asks stream_source() for a WebRTC provider while it
    # is being added. Tokens of cameras that are never added (for example
    # disabled ones) are removed when the entry unloads.
    for camera in cameras:
        camera.async_issue_token()

    @callback
    def _async_forget_tokens() -> None:
        for camera in cameras:
            camera.async_forget_token()

    entry.async_on_unload(_async_forget_tokens)
    async_add_entities(cameras)


class SimpliSafeLegacyCamera(Camera):
    """A SimpliSafe camera served by the legacy media server."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_brand = "SimpliSafe"
    _attr_supported_features = CameraEntityFeature.STREAM

    def __init__(
        self,
        hass: HomeAssistant,
        registry: StreamRegistry,
        ref: CameraRef,
    ) -> None:
        """Initialize."""
        super().__init__()
        self._registry = registry
        self._ref = ref
        self._camera_id = ref.camera_id
        self._token: str | None = None
        self._last_available: bool | None = None
        self._attr_unique_id = f"{ref.camera_id}{CAMERA_UNIQUE_ID_SUFFIX}"
        if (hub := async_get_hub(hass)) is not None:
            self._attr_device_info = hub.device_info(ref)

        self._snapshot: bytes | None = None
        self._snapshot_at = 0.0
        # Snapshots and the live stream back off separately, so a failed
        # snapshot does not block live view. A 403 (rate limiting) sets both.
        self._snapshot_retry_after = 0.0
        self._stream_retry_after = 0.0
        self._snapshot_lock = asyncio.Lock()
        self._shared = SharedFlvStream(self._log_name, self._async_open_flv)
        self._viewer_count = 0

    def _log_name(self) -> str:
        """Return the name used for this camera in log messages."""
        return self.entity_id or "a SimpliSafe camera"

    @callback
    def _async_target(self) -> Target | None:
        """Look up the login and camera."""
        return async_find_target(self.hass, self._ref)

    @property
    def available(self) -> bool:
        """Return whether the camera is online."""
        if not super().available or (target := self._async_target()) is None:
            return False
        status = target.system.camera_data.get(self._camera_id, {}).get("status")
        return status == "online"

    @callback
    def async_issue_token(self) -> None:
        """Give the camera a stream token, if it has none."""
        if self._token is None:
            self._token = self._registry.add(self)

    @callback
    def async_forget_token(self) -> None:
        """Remove the camera's stream token."""
        if self._token is not None:
            self._registry.remove(self._token)
            self._token = None

    async def async_added_to_hass(self) -> None:
        """Follow the account's updates."""
        await super().async_added_to_hass()
        self._last_available = self.available
        if self._token is None:
            # Added again after a removal: the provider was chosen without a
            # stream source, so choose again now that there is one.
            self.async_issue_token()
            await self.async_refresh_providers(write_state=False)

        if (hub := async_get_hub(self.hass)) is not None:
            self.async_on_remove(
                hub.coordinator.async_add_listener(self._async_handle_update)
            )

    async def async_will_remove_from_hass(self) -> None:
        """Stop the stream and remove the token."""
        self.async_forget_token()
        self._shared.close()
        await super().async_will_remove_from_hass()

    @callback
    def _async_handle_update(self) -> None:
        """Write state, and re-pick the WebRTC provider when availability changes.

        A camera that was offline had no stream source, so no provider was
        chosen for it; one is chosen once it comes online.
        """
        available = self.available
        if available != self._last_available:
            if self._last_available is not None:
                LOGGER.info(
                    "%s is %s",
                    self.entity_id,
                    "back online" if available else "offline or not available",
                )
            self._last_available = available
            self.hass.async_create_task(self._async_refresh_and_write())
            return
        self.async_write_ha_state()

    async def _async_refresh_and_write(self) -> None:
        """Re-pick the provider, then write the state.

        async_refresh_providers writes the state only when the provider
        changes, which it does not when there is no WebRTC provider at all.
        """
        await self.async_refresh_providers(write_state=False)
        self.async_write_ha_state()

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
            self._note_failure(err, stream=True)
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
        if not shared and time.monotonic() < self._stream_retry_after:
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
            headers={
                "Content-Type": "video/x-flv",
                "Cache-Control": "no-store",
                "Referrer-Policy": "no-referrer",
            }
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

    def diagnostics(self) -> dict[str, Any]:
        """Return this camera's state for diagnostics, without identifiers."""
        now = time.monotonic()
        return {
            "available": self.available,
            "has_stream_token": self._token is not None,
            "webrtc_provider": getattr(self.webrtc_provider, "domain", None),
            "stream_open": self._shared.connected,
            "viewers_so_far": self._viewer_count,
            "snapshot_age_seconds": (
                round(now - self._snapshot_at, 1) if self._snapshot else None
            ),
            "snapshot_backoff_seconds": max(
                0.0, round(self._snapshot_retry_after - now, 1)
            ),
            "stream_backoff_seconds": max(
                0.0, round(self._stream_retry_after - now, 1)
            ),
        }

    def _note_failure(self, err: MediaError, *, stream: bool) -> None:
        """Back off after a failure so nothing hammers SimpliSafe.

        A rate limit applies to the whole account, so it stops both snapshots
        and new streams; other failures only stop the same kind of request.
        """
        retry_after = time.monotonic() + FAILURE_BACKOFF_SECONDS
        if stream or err.rate_limited:
            self._stream_retry_after = retry_after
        if not stream or err.rate_limited:
            self._snapshot_retry_after = retry_after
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
        for a while to avoid waking the camera each time. It is always fetched
        at the full width; Home Assistant scales it when a size is asked for.
        """
        async with self._snapshot_lock:
            now = time.monotonic()
            if self._snapshot and now - self._snapshot_at < SNAPSHOT_CACHE_SECONDS:
                return self._snapshot
            if now < self._snapshot_retry_after:
                return self._snapshot
            if (target := self._async_target()) is None or not self.available:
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
                    DEFAULT_WIDTH,
                )
            except MediaError as err:
                self._note_failure(err, stream=False)
                LOGGER.debug("Snapshot failed for %s: %s", self.entity_id, err)
                return self._snapshot

            self._snapshot = image
            self._snapshot_at = time.monotonic()
            return image
