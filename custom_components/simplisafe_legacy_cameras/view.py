"""Local HTTP endpoint that relays a camera's authenticated FLV stream.

Home Assistant's stream and go2rtc integrations take a plain URL and cannot
add SimpliSafe's Authorization header. This view gives each camera a local
URL that holds a random, unguessable token instead of the SimpliSafe login,
and relays the media server's bytes as they arrive. Nothing is decoded or
re-encoded here; go2rtc and the stream integration do that.
"""

from __future__ import annotations

from ipaddress import ip_address
import secrets
from typing import TYPE_CHECKING

from aiohttp import web

from homeassistant.components.http import HomeAssistantView

from .const import DOMAIN, LOGGER, STREAM_QUERY_KEY, STREAM_VIEW_URL

# Headers a proxy or tunnel adds. go2rtc and the stream worker never send
# them, so a request that has one came through a proxy and is refused.
_PROXY_HEADERS = (
    "X-Forwarded-For",
    "X-Forwarded-Host",
    "X-Forwarded-Proto",
    "Forwarded",
    "X-Real-IP",
    "CF-Connecting-IP",
    "True-Client-IP",
    "Via",
)

if TYPE_CHECKING:
    from .camera import SimpliSafeLegacyCamera


def _is_loopback(remote: str | None) -> bool:
    """Return whether an address is this machine's."""
    if not remote:
        return False
    try:
        return ip_address(remote).is_loopback
    except ValueError:
        return False


def is_local_request(request: web.Request) -> bool:
    """Return whether a request came straight from this machine.

    request.remote is not used: Home Assistant replaces it with the client a
    trusted proxy names in X-Forwarded-For, which that client can choose.
    """
    if any(header in request.headers for header in _PROXY_HEADERS):
        return False
    transport = request.transport
    peer = transport.get_extra_info("peername") if transport is not None else None
    return isinstance(peer, tuple) and _is_loopback(str(peer[0]))


class StreamRegistry:
    """Map stream tokens to camera entities."""

    def __init__(self) -> None:
        """Initialize."""
        self._cameras: dict[str, SimpliSafeLegacyCamera] = {}

    def add(self, camera: SimpliSafeLegacyCamera) -> str:
        """Register a camera and return its new token."""
        token = secrets.token_urlsafe(32)
        self._cameras[token] = camera
        return token

    def remove(self, token: str) -> None:
        """Forget a token."""
        self._cameras.pop(token, None)

    def get(self, token: str) -> SimpliSafeLegacyCamera | None:
        """Return the camera for a token, comparing in constant time."""
        # compare_digest refuses str with non-ASCII characters; bytes work.
        given = token.encode()
        found = None
        for known, camera in self._cameras.items():
            if secrets.compare_digest(known.encode(), given):
                found = camera
        return found


class LegacyCameraStreamView(HomeAssistantView):
    """Relay one camera's FLV stream to a local consumer."""

    url = STREAM_VIEW_URL
    name = f"api:{DOMAIN}:stream"
    # Home Assistant's login cannot be used by go2rtc or the stream worker.
    # Access is limited to loopback requests that hold a valid token.
    requires_auth = False

    def __init__(self, registry: StreamRegistry) -> None:
        """Initialize."""
        self._registry = registry

    async def get(self, request: web.Request) -> web.StreamResponse:
        """Relay the stream."""
        if not is_local_request(request):
            LOGGER.debug("Refused a stream request that did not come from loopback")
            raise web.HTTPNotFound
        token = request.query.get(STREAM_QUERY_KEY, "")
        if (camera := self._registry.get(token)) is None or camera.hass is None:
            raise web.HTTPNotFound
        return await camera.async_relay_stream(request)
