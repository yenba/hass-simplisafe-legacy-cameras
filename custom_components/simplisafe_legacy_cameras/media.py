"""Requests to SimpliSafe's legacy camera media server."""

from __future__ import annotations

from urllib.parse import urlencode

from aiohttp import ClientError, ClientResponse, ClientSession, ClientTimeout
from simplipy.api import API
from simplipy.const import DEFAULT_USER_AGENT
from simplipy.errors import SimplipyError

from .const import (
    MEDIA_URL_BASE,
    SNAPSHOT_MAX_BYTES,
    SNAPSHOT_TIMEOUT_SECONDS,
    STREAM_CONNECT_TIMEOUT_SECONDS,
    STREAM_READ_TIMEOUT_SECONDS,
)

_SOI = b"\xff\xd8"
_EOI = b"\xff\xd9"

STREAM_TIMEOUT = ClientTimeout(
    total=None,
    sock_connect=STREAM_CONNECT_TIMEOUT_SECONDS,
    sock_read=STREAM_READ_TIMEOUT_SECONDS,
)
SNAPSHOT_TIMEOUT = ClientTimeout(total=SNAPSHOT_TIMEOUT_SECONDS)


class MediaError(Exception):
    """A media request failed."""

    def __init__(self, message: str, status: int | None = None) -> None:
        """Initialize."""
        super().__init__(message)
        self.status = status

    @property
    def rate_limited(self) -> bool:
        """Return whether SimpliSafe refused the request as rate limited."""
        # homebridge-simplisafe3 treats 403 from SimpliSafe as rate limiting.
        return self.status == 403


def flv_url(camera_uuid: str, width: int) -> str:
    """Return the live FLV (H.264 + AAC) URL for a camera."""
    query = urlencode({"x": width, "audioEncoding": "AAC"})
    return f"{MEDIA_URL_BASE}/{camera_uuid}/flv?{query}"


def mjpeg_url(camera_uuid: str, width: int) -> str:
    """Return the MJPEG URL for a camera, at one frame per second."""
    query = urlencode({"x": width, "fr": 1})
    return f"{MEDIA_URL_BASE}/{camera_uuid}/mjpg?{query}"


async def _async_refresh_token(api: API) -> None:
    """Let simplipy refresh its access token the way it normally does.

    A request through simplipy's own wrapper handles a 401 by refreshing the
    token, with its own lock and rate window, and saves the new refresh token
    through the built-in integration's callbacks. That keeps a single owner of
    the login and avoids calling private simplipy methods.
    """
    try:
        await api.async_request("get", "api/authCheck")
    except SimplipyError as err:
        raise MediaError("Could not refresh the SimpliSafe login") from err


async def async_open_media(
    session: ClientSession, api: API, url: str, client_timeout: ClientTimeout
) -> ClientResponse:
    """Open a media URL with the account's token, refreshing it once on 401.

    The caller must release the returned response.
    """
    for attempt in range(2):
        if not api.access_token:
            if attempt == 0:
                await _async_refresh_token(api)
                continue
            raise MediaError("Not logged in to SimpliSafe", 401)
        try:
            response = await session.get(
                url,
                headers={
                    "Authorization": f"Bearer {api.access_token}",
                    "User-Agent": DEFAULT_USER_AGENT,
                },
                timeout=client_timeout,
            )
        except (ClientError, TimeoutError) as err:
            raise MediaError(f"Media request failed: {type(err).__name__}") from err

        if response.status == 200:
            return response

        status = response.status
        response.release()
        if status == 401 and attempt == 0:
            await _async_refresh_token(api)
            continue
        raise MediaError(f"Media server returned HTTP {status}", status)

    raise MediaError("Media server kept refusing the login", 401)


class JpegFrameFinder:
    """Find the first complete JPEG frame in a byte stream (e.g. MJPEG)."""

    def __init__(self, max_bytes: int = SNAPSHOT_MAX_BYTES) -> None:
        """Initialize."""
        self._buffer = bytearray()
        self._started = False
        self._seen = 0
        self._max_bytes = max_bytes

    def feed(self, chunk: bytes) -> bytes | None:
        """Add data; return the first full frame once one is available."""
        self._seen += len(chunk)
        if self._seen > self._max_bytes:
            raise MediaError("No complete JPEG frame within the size limit")

        self._buffer += chunk
        if not self._started:
            start = self._buffer.find(_SOI)
            if start == -1:
                # Keep the last byte in case the marker spans two chunks.
                del self._buffer[:-1]
                return None
            del self._buffer[:start]
            self._started = True

        end = self._buffer.find(_EOI, len(_SOI))
        if end == -1:
            return None
        return bytes(self._buffer[: end + len(_EOI)])


async def async_fetch_snapshot(
    session: ClientSession, api: API, camera_uuid: str, width: int
) -> bytes:
    """Return one JPEG frame from the camera's MJPEG stream."""
    response = await async_open_media(
        session, api, mjpeg_url(camera_uuid, width), SNAPSHOT_TIMEOUT
    )
    finder = JpegFrameFinder()
    try:
        async for chunk in response.content.iter_any():
            if (frame := finder.feed(chunk)) is not None:
                return frame
    except (ClientError, TimeoutError) as err:
        raise MediaError(f"Snapshot read failed: {type(err).__name__}") from err
    finally:
        response.close()
    raise MediaError("Stream ended before a complete JPEG frame")
