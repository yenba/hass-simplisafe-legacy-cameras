"""Tests for the camera entities and the stream relay."""

from __future__ import annotations

from http import HTTPStatus
import re
import time
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.diagnostics import (
    get_diagnostics_for_config_entry,
)
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)
from simplipy.system import SystemStates
from yarl import URL

from custom_components.simplisafe_legacy_cameras import DomainData
from custom_components.simplisafe_legacy_cameras.camera import (
    SimpliSafeLegacyCamera,
    shutter_is_closed,
)
from custom_components.simplisafe_legacy_cameras.const import (
    DOMAIN,
    SIMPLISAFE_DOMAIN,
)
from custom_components.simplisafe_legacy_cameras.relay import Subscriber
from custom_components.simplisafe_legacy_cameras.view import LegacyCameraStreamView
from homeassistant.components.camera import (
    CameraWebRTCProvider,
    async_get_image,
    async_register_webrtc_provider,
)
from homeassistant.components.stream import redact_credentials
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.setup import async_setup_component

from . import flv
from .conftest import (
    FAKE_ACCESS_TOKEN,
    LEGACY_UUID,
    MIST_UUID,
    FakeSimpliSafe,
    async_setup_this_integration,
    camera_data,
)

ENTITY_ID = "camera.front_door"
JPEG = b"\xff\xd8frame-one\xff\xd9"
MJPEG_URL = re.compile(rf"https://media\.simplisafe\.com/v1/{LEGACY_UUID}/mjpg")
FLV_URL = re.compile(rf"https://media\.simplisafe\.com/v1/{LEGACY_UUID}/flv")


def _request(
    path: str, peer: str, headers: dict[str, str] | None = None
) -> web.Request:
    transport = MagicMock()
    transport.get_extra_info.side_effect = lambda name, default=None: (
        (peer, 12345) if name == "peername" else default
    )
    return make_mocked_request("GET", path, headers=headers, transport=transport)


def _entity(hass: HomeAssistant) -> SimpliSafeLegacyCamera:
    component = hass.data["camera"]
    entity = component.get_entity(ENTITY_ID)
    assert isinstance(entity, SimpliSafeLegacyCamera)
    return entity


async def _stream_path(hass: HomeAssistant) -> str:
    source = await _entity(hass).stream_source()
    assert source is not None
    url = URL(source)
    assert url.host == "127.0.0.1"
    return url.path_qs


async def _token(hass: HomeAssistant) -> str:
    return URL(await _stream_path(hass)).query["auth"]


@pytest.fixture
async def http(hass: HomeAssistant) -> None:
    """Set up the HTTP server so the view can be reached."""
    assert await async_setup_component(hass, "http", {})


async def test_only_legacy_cameras_get_entities(
    hass: HomeAssistant,
    http: None,
    setup_integration: MockConfigEntry,
    simplisafe_entry: MockConfigEntry,
) -> None:
    """Cameras on WebRTC providers are skipped."""
    registry = er.async_get(hass)
    entries = er.async_entries_for_config_entry(registry, setup_integration.entry_id)
    cameras = [entry for entry in entries if entry.domain == "camera"]
    assert [entry.unique_id for entry in cameras] == [f"{LEGACY_UUID}-legacy-camera"]
    assert cameras[0].entity_id == ENTITY_ID
    assert (
        registry.async_get_entity_id("camera", DOMAIN, f"{MIST_UUID}-legacy-camera")
        is None
    )

    # The entity sits on the device the built-in integration made, and no
    # device of our own is created.
    device_registry = dr.async_get(hass)
    device = device_registry.async_get(entries[0].device_id)
    assert device is not None
    assert (SIMPLISAFE_DOMAIN, LEGACY_UUID) in device.identifiers
    assert device.config_entry_id == simplisafe_entry.entry_id
    assert not dr.async_entries_for_config_entry(
        device_registry, setup_integration.entry_id
    )
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state != STATE_UNAVAILABLE


@pytest.mark.parametrize("cameras", [[camera_data(LEGACY_UUID, "Front Door", None)]])
async def test_missing_provider_counts_as_legacy(
    hass: HomeAssistant, http: None, setup_integration: MockConfigEntry
) -> None:
    """Cameras that report no provider use the legacy server."""
    assert hass.states.get(ENTITY_ID) is not None


@pytest.mark.parametrize(
    "cameras",
    [[camera_data(LEGACY_UUID, "Front Door", "simplisafe", status="offline")]],
)
async def test_offline_camera_is_unavailable(
    hass: HomeAssistant, http: None, setup_integration: MockConfigEntry
) -> None:
    """An offline camera is unavailable and offers no stream."""
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    assert await _entity(hass).stream_source() is None


async def test_relay_streams_bytes(
    hass: HomeAssistant,
    http: None,
    setup_integration: MockConfigEntry,
    hass_client_no_auth: Any,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """The relay sends the media server's bytes with the account's token."""
    aioclient_mock.get(FLV_URL, content=flv.STREAM)
    path = await _stream_path(hass)

    client = await hass_client_no_auth()
    response = await client.get(path)
    assert response.status == HTTPStatus.OK
    assert response.headers["Content-Type"] == "video/x-flv"
    assert await response.read() == flv.STREAM

    _, url, _, headers = aioclient_mock.mock_calls[-1]
    assert url.query["audioEncoding"] == "AAC"
    assert headers["Authorization"] == f"Bearer {FAKE_ACCESS_TOKEN}"


@pytest.mark.parametrize(
    "query", ["?auth=not-a-real-token", "", "?auth=", "?auth=%C3%A9", "?auth=%00"]
)
async def test_relay_rejects_bad_token(
    hass: HomeAssistant,
    http: None,
    setup_integration: MockConfigEntry,
    hass_client_no_auth: Any,
    aioclient_mock: AiohttpClientMocker,
    query: str,
) -> None:
    """A wrong, missing or non-ASCII token gets 404 and never reaches SimpliSafe."""
    client = await hass_client_no_auth()
    response = await client.get(f"/api/{DOMAIN}/stream{query}")
    assert response.status == HTTPStatus.NOT_FOUND
    assert aioclient_mock.call_count == 0


async def test_relay_route_serves_a_good_token(
    hass: HomeAssistant,
    http: None,
    setup_integration: MockConfigEntry,
    hass_client_no_auth: Any,
) -> None:
    """The same route with the right token reaches the camera.

    This shows the 404s above come from the token check, not a missing route.
    """
    client = await hass_client_no_auth()
    with patch.object(
        SimpliSafeLegacyCamera,
        "async_relay_stream",
        AsyncMock(return_value=web.Response(status=HTTPStatus.NO_CONTENT)),
    ):
        response = await client.get(await _stream_path(hass))
    assert response.status == HTTPStatus.NO_CONTENT


async def test_relay_rejects_remote_clients(
    hass: HomeAssistant, http: None, setup_integration: MockConfigEntry
) -> None:
    """Only loopback requests are served, even with a valid token."""
    data: DomainData = hass.data[DOMAIN]
    view = LegacyCameraStreamView(data.streams)
    path = await _stream_path(hass)
    with pytest.raises(web.HTTPNotFound):
        await view.get(_request(path, "192.0.2.10"))


@pytest.mark.parametrize(
    "header",
    [
        "X-Forwarded-For",
        "X-Forwarded-Host",
        "X-Forwarded-Proto",
        "Forwarded",
        "X-Real-IP",
        "CF-Connecting-IP",
        "True-Client-IP",
        "Via",
    ],
)
async def test_relay_rejects_proxied_requests(
    hass: HomeAssistant, http: None, setup_integration: MockConfigEntry, header: str
) -> None:
    """A request a proxy forwarded is refused even when the proxy is local.

    Home Assistant trusts X-Forwarded-For from trusted proxies, so the
    address it reports could be chosen by the client.
    """
    data: DomainData = hass.data[DOMAIN]
    view = LegacyCameraStreamView(data.streams)
    path = await _stream_path(hass)
    with pytest.raises(web.HTTPNotFound):
        await view.get(_request(path, "127.0.0.1", {header: "127.0.0.1"}))


async def test_token_is_hidden_in_stream_logs(
    hass: HomeAssistant, http: None, setup_integration: MockConfigEntry
) -> None:
    """Home Assistant's stream logs redact the token from the URL."""
    source = await _entity(hass).stream_source()
    assert source is not None
    assert await _token(hass) not in redact_credentials(source)


async def test_open_stream_can_be_joined_during_backoff(
    hass: HomeAssistant, http: None, setup_integration: MockConfigEntry
) -> None:
    """Viewers may join a stream that is already open during a backoff."""
    entity = _entity(hass)
    entity._stream_retry_after = time.monotonic() + 60
    subscriber = Subscriber()
    subscriber.end("test")
    shared = MagicMock(connected=True)
    shared.async_subscribe = AsyncMock(return_value=subscriber)
    entity._shared = shared
    request = _request(await _stream_path(hass), "127.0.0.1")
    with patch.object(web.StreamResponse, "prepare", AsyncMock()):
        await entity.async_relay_stream(request)
    shared.async_subscribe.assert_awaited_once()


async def test_relay_refreshes_login_once(
    hass: HomeAssistant,
    http: None,
    setup_integration: MockConfigEntry,
    simplisafe: FakeSimpliSafe,
    hass_client_no_auth: Any,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """A 401 asks simplipy to refresh the login, then retries once."""
    responses = iter([HTTPStatus.UNAUTHORIZED, HTTPStatus.OK])

    async def _respond(method: str, url: URL, data: Any) -> AiohttpClientMockResponse:
        return AiohttpClientMockResponse(
            method, url, status=next(responses), response=flv.STREAM
        )

    aioclient_mock.get(FLV_URL, side_effect=_respond)
    client = await hass_client_no_auth()
    response = await client.get(await _stream_path(hass))
    assert response.status == HTTPStatus.OK
    simplisafe._api.async_request.assert_awaited_once_with("get", "api/authCheck")
    assert aioclient_mock.call_count == 2


async def test_relay_backs_off_after_rate_limit(
    hass: HomeAssistant,
    http: None,
    setup_integration: MockConfigEntry,
    hass_client_no_auth: Any,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """After a 403 the relay stops asking SimpliSafe for a while."""
    aioclient_mock.get(FLV_URL, status=HTTPStatus.FORBIDDEN)
    client = await hass_client_no_auth()
    path = await _stream_path(hass)
    assert (await client.get(path)).status == HTTPStatus.BAD_GATEWAY
    assert (await client.get(path)).status == HTTPStatus.SERVICE_UNAVAILABLE
    assert aioclient_mock.call_count == 1


async def test_snapshot_is_cached(
    hass: HomeAssistant,
    http: None,
    setup_integration: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Repeated snapshot requests reuse one picture."""
    aioclient_mock.get(MJPEG_URL, content=b"--b\r\n\r\n" + JPEG + b"\r\n--b")
    image = await async_get_image(hass, ENTITY_ID)
    assert image.content == JPEG
    image = await async_get_image(hass, ENTITY_ID)
    assert image.content == JPEG
    assert aioclient_mock.call_count == 1


async def test_snapshot_is_always_full_width(
    hass: HomeAssistant,
    http: None,
    setup_integration: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """A small request does not leave a small picture in the cache."""
    aioclient_mock.get(MJPEG_URL, content=b"--b\r\n\r\n" + JPEG + b"\r\n--b")
    entity = _entity(hass)
    assert await entity.async_camera_image(width=300, height=169) == JPEG
    assert await entity.async_camera_image() == JPEG
    assert aioclient_mock.call_count == 1
    assert aioclient_mock.mock_calls[0][1].query["x"] == "1280"


async def test_failed_snapshot_does_not_block_live_view(
    hass: HomeAssistant,
    http: None,
    setup_integration: MockConfigEntry,
    hass_client_no_auth: Any,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Snapshots and the stream back off separately, except after a 403."""
    aioclient_mock.get(MJPEG_URL, status=HTTPStatus.BAD_GATEWAY)
    aioclient_mock.get(FLV_URL, content=flv.STREAM)
    entity = _entity(hass)
    assert await entity.async_camera_image() is None
    client = await hass_client_no_auth()
    response = await client.get(await _stream_path(hass))
    assert response.status == HTTPStatus.OK
    # The snapshot backs off: no second request.
    assert await entity.async_camera_image() is None
    assert aioclient_mock.call_count == 2


async def test_rate_limited_snapshot_blocks_new_streams(
    hass: HomeAssistant,
    http: None,
    setup_integration: MockConfigEntry,
    hass_client_no_auth: Any,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """A 403 is an account-wide rate limit, so new streams wait too."""
    aioclient_mock.get(MJPEG_URL, status=HTTPStatus.FORBIDDEN)
    assert await _entity(hass).async_camera_image() is None
    client = await hass_client_no_auth()
    response = await client.get(await _stream_path(hass))
    assert response.status == HTTPStatus.SERVICE_UNAVAILABLE
    assert aioclient_mock.call_count == 1


@pytest.mark.parametrize(
    "cameras",
    [[camera_data(LEGACY_UUID, "Front Door", "simplisafe", status="offline")]],
)
async def test_no_snapshot_request_while_offline(
    hass: HomeAssistant,
    http: None,
    setup_integration: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """An offline camera is not asked for pictures."""
    assert await _entity(hass).async_camera_image() is None
    assert aioclient_mock.call_count == 0


async def test_https_stream_source(
    hass: HomeAssistant, http: None, setup_integration: MockConfigEntry
) -> None:
    """With HTTPS on Home Assistant, the local URL is HTTPS and not verified."""
    entity = _entity(hass)
    assert hass.config.api is not None
    with patch.object(hass.config.api, "use_ssl", True):
        source = await entity.stream_source()
    assert source is not None
    assert source.startswith("https://127.0.0.1:")
    assert entity.stream_options["verify_ssl"] is False


@pytest.mark.parametrize(
    "cameras",
    [[camera_data(LEGACY_UUID, "Front Door", "simplisafe", shutter="closed")]],
)
async def test_no_snapshot_with_shutter_closed(
    hass: HomeAssistant,
    http: None,
    setup_integration: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """A closed privacy shutter is never opened for a snapshot."""
    assert await _entity(hass).async_camera_image() is None
    assert aioclient_mock.call_count == 0


@pytest.mark.parametrize(
    ("settings", "state", "closed"),
    [
        # Off: closed only for alarms; home: open; away: closed.
        (("closedAlarmOnly", "open", "closed"), SystemStates.OFF, True),
        (("closedAlarmOnly", "open", "closed"), SystemStates.HOME, False),
        (("closedAlarmOnly", "open", "closed"), SystemStates.HOME_COUNT, False),
        (("closedAlarmOnly", "open", "closed"), SystemStates.AWAY, True),
        (("closedAlarmOnly", "open", "closed"), SystemStates.AWAY_COUNT, True),
        # Alarm and delay states could be home or away: closed if either is.
        (("closedAlarmOnly", "open", "closed"), SystemStates.ALARM, True),
        (("closedAlarmOnly", "open", "closed"), SystemStates.ENTRY_DELAY, True),
        (("closedAlarmOnly", "open", "closed"), SystemStates.EXIT_DELAY, True),
        (("closed", "open", "open"), SystemStates.ENTRY_DELAY, False),
        (("closed", "open", "open"), SystemStates.ALARM_COUNT, False),
        # Error, test and unknown states could be anything.
        (("closed", "open", "open"), SystemStates.ERROR, True),
        (("open", "open", "closed"), SystemStates.UNKNOWN, True),
        (("open", "open", "open"), SystemStates.TEST, False),
        (("open", "open", "open"), SystemStates.UNKNOWN, False),
    ],
)
def test_shutter_rules(
    simplisafe: FakeSimpliSafe,
    settings: tuple[str, str, str],
    state: SystemStates,
    closed: bool,
) -> None:
    """Each state uses the shutter settings that could apply to it."""
    camera = simplisafe.system.cameras[LEGACY_UUID]
    shutter = simplisafe.system.camera_data[LEGACY_UUID]["cameraSettings"]
    shutter.update(
        shutterOff=settings[0], shutterHome=settings[1], shutterAway=settings[2]
    )
    assert shutter_is_closed(camera, state) is closed


async def test_reloads_when_simplisafe_reloads(
    hass: HomeAssistant,
    http: None,
    setup_integration: MockConfigEntry,
    simplisafe_entry: MockConfigEntry,
    cameras: list[dict[str, Any]],
) -> None:
    """New data from the built-in integration rebuilds the entities."""
    assert setup_integration.state is ConfigEntryState.LOADED
    simplisafe_entry.mock_state(hass, ConfigEntryState.NOT_LOADED)
    await hass.async_block_till_done()
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    simplisafe_entry.runtime_data = FakeSimpliSafe(cameras)
    simplisafe_entry.mock_state(hass, ConfigEntryState.LOADED)
    await hass.async_block_till_done()
    assert setup_integration.state is ConfigEntryState.LOADED
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state != STATE_UNAVAILABLE


async def test_unload(
    hass: HomeAssistant, http: None, setup_integration: MockConfigEntry
) -> None:
    """The integration unloads and forgets its stream tokens."""
    token = await _token(hass)
    assert await hass.config_entries.async_unload(setup_integration.entry_id)
    await hass.async_block_till_done()
    data: DomainData = hass.data[DOMAIN]
    assert data.streams.get(token) is None
    assert data.streams._cameras == {}
    assert SIMPLISAFE_DOMAIN in hass.config.components


async def test_disabled_camera_token_is_removed_on_unload(
    hass: HomeAssistant,
    http: None,
    simplisafe_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """A camera that is never added still has its token removed."""
    entity_registry.async_get_or_create(
        "camera",
        DOMAIN,
        f"{LEGACY_UUID}-legacy-camera",
        suggested_object_id="front_door",
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    entry = await async_setup_this_integration(hass)
    assert hass.states.get(ENTITY_ID) is None
    data: DomainData = hass.data[DOMAIN]
    assert len(data.streams._cameras) == 1
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert data.streams._cameras == {}


class FakeWebRTCProvider(CameraWebRTCProvider):
    """Stands in for go2rtc: supports any http:// stream source."""

    @property
    def domain(self) -> str:
        """Return the provider's domain."""
        return "fake_go2rtc"

    @callback
    def async_is_supported(self, stream_source: str) -> bool:
        """Accept http sources, as go2rtc does."""
        return stream_source.startswith("http://")

    async def async_handle_async_webrtc_offer(
        self, camera: Any, offer_sdp: str, session_id: str, send_message: Any
    ) -> None:
        """Not needed here."""

    async def async_on_webrtc_candidate(self, session_id: str, candidate: Any) -> None:
        """Not needed here."""


@pytest.fixture
async def webrtc_provider(hass: HomeAssistant, http: None) -> FakeWebRTCProvider:
    """Register a fake go2rtc before the cameras are added."""
    assert await async_setup_component(hass, "camera", {})
    provider = FakeWebRTCProvider()
    async_register_webrtc_provider(hass, provider)
    return provider


async def test_webrtc_provider_is_picked(
    hass: HomeAssistant,
    webrtc_provider: FakeWebRTCProvider,
    setup_integration: MockConfigEntry,
) -> None:
    """go2rtc gets the camera at startup, so browsers use WebRTC."""
    assert _entity(hass).webrtc_provider is webrtc_provider


@pytest.mark.parametrize(
    "cameras",
    [[camera_data(LEGACY_UUID, "Front Door", "simplisafe", status="offline")]],
)
async def test_webrtc_provider_after_coming_online(
    hass: HomeAssistant,
    webrtc_provider: FakeWebRTCProvider,
    setup_integration: MockConfigEntry,
    simplisafe: FakeSimpliSafe,
) -> None:
    """A camera that starts offline gets WebRTC once it comes online."""
    entity = _entity(hass)
    assert entity.webrtc_provider is None

    simplisafe.system.camera_data[LEGACY_UUID]["status"] = "online"
    listener = simplisafe.coordinator.async_add_listener.call_args.args[0]
    listener()
    await hass.async_block_till_done()
    assert entity.webrtc_provider is webrtc_provider
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state != STATE_UNAVAILABLE


async def test_diagnostics_leave_out_identifiers(
    hass: HomeAssistant,
    http: None,
    setup_integration: MockConfigEntry,
    hass_client: Any,
) -> None:
    """Diagnostics describe the cameras without IDs, serials, names or tokens."""
    assert await async_setup_component(hass, "diagnostics", {})
    result = await get_diagnostics_for_config_entry(
        hass, hass_client, setup_integration
    )
    text = str(result)
    for secret in (LEGACY_UUID, "Front Door", "front_door", await _token(hass)):
        assert secret not in text
    [camera] = result["cameras"]
    assert camera["provider"] == "simplisafe"
    assert camera["entity"]["available"] is True
    assert camera["entity"]["stream_open"] is False


async def test_repair_issue_when_simplisafe_data_changes(
    hass: HomeAssistant,
    http: None,
    simplisafe_entry: MockConfigEntry,
    simplisafe: FakeSimpliSafe,
    issue_registry: ir.IssueRegistry,
) -> None:
    """A change in the built-in integration's data shows a repair (IMP-04)."""
    simplisafe._api = None
    entry = await async_setup_this_integration(hass)
    assert hass.states.get(ENTITY_ID) is None
    issue = issue_registry.async_get_issue(DOMAIN, "simplisafe_data_changed")
    assert issue is not None
    assert issue.translation_placeholders == {
        "issues_url": "https://github.com/yenba/hass-simplisafe-legacy-cameras/issues"
    }

    simplisafe._api = FakeSimpliSafe([])._api
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert issue_registry.async_get_issue(DOMAIN, "simplisafe_data_changed") is None
    assert hass.states.get(ENTITY_ID) is not None
