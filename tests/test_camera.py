"""Tests for the camera entities and the stream relay."""

from __future__ import annotations

from http import HTTPStatus
import re
from typing import Any
from unittest.mock import MagicMock

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import (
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
from custom_components.simplisafe_legacy_cameras.view import LegacyCameraStreamView
from homeassistant.components.camera import (
    CameraWebRTCProvider,
    async_get_image,
    async_register_webrtc_provider,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component

from .conftest import (
    FAKE_ACCESS_TOKEN,
    LEGACY_UUID,
    MIST_UUID,
    FakeSimpliSafe,
    camera_data,
)

ENTITY_ID = "camera.front_door"
JPEG = b"\xff\xd8frame-one\xff\xd9"
MJPEG_URL = re.compile(rf"https://media\.simplisafe\.com/v1/{LEGACY_UUID}/mjpg")
FLV_URL = re.compile(rf"https://media\.simplisafe\.com/v1/{LEGACY_UUID}/flv")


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
    return url.path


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
    assert [entry.unique_id for entry in entries] == [f"{LEGACY_UUID}-legacy-camera"]
    assert entries[0].entity_id == ENTITY_ID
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
    aioclient_mock.get(FLV_URL, content=b"FLV\x01fake-video-bytes")
    path = await _stream_path(hass)

    client = await hass_client_no_auth()
    response = await client.get(path)
    assert response.status == HTTPStatus.OK
    assert response.headers["Content-Type"] == "video/x-flv"
    assert await response.read() == b"FLV\x01fake-video-bytes"

    _, url, _, headers = aioclient_mock.mock_calls[-1]
    assert url.query["audioEncoding"] == "AAC"
    assert headers["Authorization"] == f"Bearer {FAKE_ACCESS_TOKEN}"


async def test_relay_rejects_bad_token(
    hass: HomeAssistant,
    http: None,
    setup_integration: MockConfigEntry,
    hass_client_no_auth: Any,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """A wrong token gets nothing and never reaches SimpliSafe."""
    client = await hass_client_no_auth()
    response = await client.get(f"/api/{DOMAIN}/stream/not-a-real-token")
    assert response.status == HTTPStatus.NOT_FOUND
    assert aioclient_mock.call_count == 0


async def test_relay_rejects_remote_clients(
    hass: HomeAssistant, http: None, setup_integration: MockConfigEntry
) -> None:
    """Only loopback requests are served, even with a valid token."""
    data: DomainData = hass.data[DOMAIN]
    view = LegacyCameraStreamView(data.streams)
    token = (await _stream_path(hass)).rsplit("/", 1)[1]
    request = MagicMock(remote="192.0.2.10")
    with pytest.raises(Exception) as err:
        await view.get(request, token)
    assert getattr(err.value, "status", None) == HTTPStatus.NOT_FOUND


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
            method, url, status=next(responses), response=b"FLV"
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
    ("state", "closed"),
    [
        (SystemStates.OFF, True),
        (SystemStates.HOME, False),
        (SystemStates.HOME_COUNT, False),
        (SystemStates.AWAY, True),
        (SystemStates.ALARM, False),
    ],
)
def test_shutter_rules(
    simplisafe: FakeSimpliSafe, state: SystemStates, closed: bool
) -> None:
    """Each arming state uses its own shutter setting."""
    camera = simplisafe.system.cameras[LEGACY_UUID]
    settings = simplisafe.system.camera_data[LEGACY_UUID]["cameraSettings"]
    settings.update(
        shutterOff="closedAlarmOnly", shutterHome="open", shutterAway="closed"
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
    path = await _stream_path(hass)
    assert await hass.config_entries.async_unload(setup_integration.entry_id)
    await hass.async_block_till_done()
    data: DomainData = hass.data[DOMAIN]
    assert data.streams.get(path.rsplit("/", 1)[1]) is None
    assert SIMPLISAFE_DOMAIN in hass.config.components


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
