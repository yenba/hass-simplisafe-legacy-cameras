"""Tests for the pictures saved with motion and doorbell events."""

from __future__ import annotations

from collections.abc import Generator
import time
from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    mock_restore_cache_with_extra_data,
)
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)
from simplipy.device import DeviceTypes
from simplipy.websocket import WebsocketEvent, websocket_event_from_payload

from custom_components.simplisafe_legacy_cameras.const import SIMPLISAFE_EVENT_TOPIC
from custom_components.simplisafe_legacy_cameras.image import (
    SimpliSafeEventPicture,
    is_simplisafe_url,
    jpeg_size,
    sized_picture_url,
)
from homeassistant.const import STATE_UNKNOWN
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .conftest import (
    FAKE_ACCESS_TOKEN,
    LEGACY_UUID,
    SYSTEM_ID,
    async_setup_this_integration,
    camera_data,
)

MOTION_ID = "image.front_door_last_motion"
RING_ID = "image.front_door_last_ring"
WS_SERIAL = f"ws{LEGACY_UUID[-4:]}"
PICTURE_URL = "https://media.simplisafe.com/v1/fake-clip/snapshot.jpg"
JPEG = b"\xff\xd8saved-picture\xff\xd9"
EVENT_TIME = 1_800_000_000
MOTION_CID = 1170
RING_CID = 1458


@pytest.fixture(autouse=True)
def no_retry_wait() -> Generator[None]:
    """Try the download twice without waiting."""
    with patch(
        "custom_components.simplisafe_legacy_cameras.image.EVENT_PICTURE_RETRY_DELAYS",
        (0, 0),
    ):
        yield


def make_event(
    cid: int = MOTION_CID,
    *,
    serial: str = WS_SERIAL,
    picture: str | None = PICTURE_URL,
    timestamp: int = EVENT_TIME,
) -> WebsocketEvent:
    """Return an event shaped like SimpliSafe's websocket payload."""
    data: dict[str, Any] = {
        "eventCid": cid,
        "info": "Motion detected",
        "sid": SYSTEM_ID,
        "eventTimestamp": timestamp,
        "pinName": "",
        "sensorName": "Front Door",
        "sensorSerial": serial,
        "sensorType": DeviceTypes.CAMERA.value,
    }
    if picture is not None:
        data["videoStartedBy"] = "clip1"
        data["video"] = {
            "clip1": {
                "_links": {
                    "snapshot/jpg": {"href": picture},
                    "download/mp4": {"href": "https://media.simplisafe.com/clip.mp4"},
                }
            }
        }
    return websocket_event_from_payload({"data": data})


def _entity(hass: HomeAssistant, entity_id: str) -> SimpliSafeEventPicture:
    entity = hass.data["image"].get_entity(entity_id)
    assert isinstance(entity, SimpliSafeEventPicture)
    return entity


async def _send(hass: HomeAssistant, event: WebsocketEvent) -> None:
    async_dispatcher_send(hass, SIMPLISAFE_EVENT_TOPIC.format(SYSTEM_ID), event)
    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.mark.parametrize(
    ("url", "allowed"),
    [
        (PICTURE_URL, True),
        ("https://simplisafe.com/a.jpg", True),
        ("http://media.simplisafe.com/a.jpg", False),
        ("https://media.simplisafe.com.example.net/a.jpg", False),
        ("https://evilsimplisafe.com/a.jpg", False),
        ("https://user@example.net/.simplisafe.com", False),
        ("not a url", False),
        # A template span that hides another host (SEC-01).
        ("https://evil.example{@media.simplisafe.com/v1/x/snapshot?a=}", False),
        ("https://user@media.simplisafe.com/a.jpg", False),
        ("https://media.simplisafe.com:8443/a.jpg", False),
        ("https://media.simplisafe.com:443/a.jpg", True),
        ("https://evil.example\\@media.simplisafe.com/a.jpg", False),
        ("https://media%2esimplisafe.com/a.jpg", False),
        ("https://[::1/a.jpg", False),
    ],
)
def test_only_simplisafe_hosts_get_the_token(url: str, allowed: bool) -> None:
    """The token goes only to HTTPS SimpliSafe hosts."""
    assert is_simplisafe_url(url) is allowed


async def test_doorbell_gets_motion_and_ring_pictures(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """A legacy doorbell gets both pictures; other cameras get none."""
    registry = er.async_get(hass)
    assert registry.async_get(MOTION_ID) is not None
    assert registry.async_get(RING_ID) is not None
    assert registry.async_get("image.driveway_last_motion") is None
    assert hass.states.get(MOTION_ID).state == STATE_UNKNOWN


@pytest.mark.parametrize(
    "cameras",
    [[camera_data(LEGACY_UUID, "Front Door", "simplisafe", model="SS001")]],
)
async def test_indoor_camera_gets_only_motion(
    hass: HomeAssistant, setup_integration: MockConfigEntry
) -> None:
    """A camera that is not a doorbell has no ring picture."""
    assert hass.states.get(MOTION_ID) is not None
    assert hass.states.get(RING_ID) is None


async def test_motion_event_saves_the_picture(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """A motion event's picture is downloaded with the account's token."""
    aioclient_mock.get(PICTURE_URL, content=JPEG)
    await _send(hass, make_event())

    state = hass.states.get(MOTION_ID)
    assert state.state == "2027-01-15T08:00:00+00:00"
    assert hass.states.get(RING_ID).state == STATE_UNKNOWN
    assert await _entity(hass, MOTION_ID).async_image() == JPEG
    _, _, _, headers = aioclient_mock.mock_calls[-1]
    assert headers["Authorization"] == f"Bearer {FAKE_ACCESS_TOKEN}"


async def test_ring_event_saves_the_ring_picture(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """A ring updates the ring picture only."""
    aioclient_mock.get(PICTURE_URL, content=JPEG)
    await _send(hass, make_event(RING_CID))

    assert hass.states.get(RING_ID).state != STATE_UNKNOWN
    assert hass.states.get(MOTION_ID).state == STATE_UNKNOWN


@pytest.mark.parametrize(
    "event",
    [
        make_event(serial="ws-other"),
        make_event(picture=None),
        make_event(picture="https://example.net/picture.jpg"),
        make_event(1400),
    ],
    ids=["other camera", "no picture", "other host", "other event"],
)
async def test_events_that_change_nothing(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    event: WebsocketEvent,
) -> None:
    """Events for other cameras, or without a SimpliSafe picture, are ignored."""
    await _send(hass, event)
    assert aioclient_mock.call_count == 0
    assert hass.states.get(MOTION_ID).state == STATE_UNKNOWN


async def test_download_is_retried(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """A picture SimpliSafe has not finished saving is tried again."""
    aioclient_mock.get(PICTURE_URL, status=404)
    await _send(hass, make_event())
    assert aioclient_mock.call_count == 2
    assert hass.states.get(MOTION_ID).state == STATE_UNKNOWN

    aioclient_mock.clear_requests()
    aioclient_mock.get(PICTURE_URL, content=JPEG)
    await _send(hass, make_event())
    assert hass.states.get(MOTION_ID).state != STATE_UNKNOWN


async def test_non_jpeg_is_rejected(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Something that is not a JPEG never replaces the picture."""
    aioclient_mock.get(PICTURE_URL, content=b"<html>error</html>")
    await _send(hass, make_event())
    assert hass.states.get(MOTION_ID).state == STATE_UNKNOWN


async def test_restored_picture_is_fetched_once(
    hass: HomeAssistant,
    simplisafe_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """After a restart the last picture's link is restored and used once."""
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(MOTION_ID, "2027-01-15T08:00:00+00:00"),
                {"url": PICTURE_URL, "taken_at": "2027-01-15T08:00:00+00:00"},
            ),
            (
                State(RING_ID, "2027-01-15T08:00:00+00:00"),
                {"url": "https://example.net/x.jpg", "taken_at": None},
            ),
        ],
    )
    aioclient_mock.get(PICTURE_URL, status=404)
    await async_setup_this_integration(hass)

    assert hass.states.get(MOTION_ID).state == "2027-01-15T08:00:00+00:00"
    assert hass.states.get(RING_ID).state == STATE_UNKNOWN
    motion = _entity(hass, MOTION_ID)
    assert await motion.async_image() is None
    assert await motion.async_image() is None
    assert aioclient_mock.call_count == 1


def sized_jpeg(width: int, height: int) -> bytes:
    """Return a minimal JPEG whose frame header gives this size."""
    return (
        b"\xff\xd8"
        + b"\xff\xe0\x00\x04\x00\x00"
        + b"\xff\xc0\x00\x11\x08"
        + height.to_bytes(2, "big")
        + width.to_bytes(2, "big")
        + b"\x03"
        + b"\x00" * 9
        + b"\xff\xd9"
    )


def test_jpeg_size() -> None:
    """The picture's size is read from its frame header."""
    assert jpeg_size(sized_jpeg(320, 180)) == (320, 180)
    assert jpeg_size(sized_jpeg(1280, 720)) == (1280, 720)
    assert jpeg_size(JPEG) is None
    assert jpeg_size(b"\xff\xd8") is None


def test_sized_picture_url() -> None:
    """Width is added to the query, and a link template is dropped."""
    base = "https://media.simplisafe.com/v1/cam/snapshot"
    assert sized_picture_url(f"{base}?ts=5", 1280) == f"{base}?ts=5&width=1280"
    assert sized_picture_url(f"{base}?ts=5{{&width}}", 640) == (
        f"{base}?ts=5&width=640"
    )
    assert sized_picture_url(f"{base}?width=9", 640) is None
    # Removing the template must not move the request to another host.
    assert (
        sized_picture_url(
            "https://evil.example{@media.simplisafe.com/v1/x/snapshot?a=}", 1280
        )
        is None
    )


async def test_wider_picture_is_kept(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """A wider copy replaces the default picture."""
    wide = sized_jpeg(1280, 720)
    aioclient_mock.get(f"{PICTURE_URL}?width=1280", content=wide)
    aioclient_mock.get(PICTURE_URL, content=sized_jpeg(320, 180))
    await _send(hass, make_event())

    entity = _entity(hass, MOTION_ID)
    assert await entity.async_image() == wide
    assert entity._url == f"{PICTURE_URL}?width=1280"
    assert aioclient_mock.call_count == 2


async def test_default_picture_kept_when_wider_fails(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """When the wider copy fails, the default picture stays."""
    small = sized_jpeg(320, 180)
    aioclient_mock.get(f"{PICTURE_URL}?width=1280", status=400)
    aioclient_mock.get(PICTURE_URL, content=small)
    await _send(hass, make_event())

    entity = _entity(hass, MOTION_ID)
    assert await entity.async_image() == small
    assert entity._url == PICTURE_URL


async def test_default_picture_kept_when_not_wider(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """When SimpliSafe ignores the width, the first picture stays."""
    small = sized_jpeg(320, 180)
    aioclient_mock.get(PICTURE_URL, content=small)
    await _send(hass, make_event())

    entity = _entity(hass, MOTION_ID)
    assert await entity.async_image() == small
    assert entity._url == PICTURE_URL


async def test_wide_picture_is_asked_for_first_once_known(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """After the wide picture worked once, each event needs one request."""
    wide = sized_jpeg(1280, 720)
    aioclient_mock.get(f"{PICTURE_URL}?width=1280", content=wide)
    aioclient_mock.get(PICTURE_URL, content=sized_jpeg(320, 180))
    await _send(hass, make_event())
    assert aioclient_mock.call_count == 2

    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{PICTURE_URL}?width=1280", content=wide)
    await _send(hass, make_event(timestamp=EVENT_TIME + 60))
    assert aioclient_mock.call_count == 1
    assert _entity(hass, MOTION_ID)._url == f"{PICTURE_URL}?width=1280"


async def test_wide_picture_not_asked_for_when_not_wider(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """When the width is ignored, later events skip the extra request."""
    aioclient_mock.get(PICTURE_URL, content=sized_jpeg(320, 180))
    await _send(hass, make_event())
    assert aioclient_mock.call_count == 2
    aioclient_mock.clear_requests()
    aioclient_mock.get(PICTURE_URL, content=sized_jpeg(320, 180))
    await _send(hass, make_event(timestamp=EVENT_TIME + 60))
    assert aioclient_mock.call_count == 1


async def test_rate_limit_delays_the_next_try(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """After a 403, the next download waits for the backoff (BUG-07)."""
    times: list[float] = []
    responses = iter([403, 200])

    async def _respond(method: str, url: Any, data: Any) -> Any:
        times.append(time.monotonic())
        return AiohttpClientMockResponse(
            method, url, status=next(responses), response=JPEG
        )

    aioclient_mock.get(PICTURE_URL, side_effect=_respond)
    with patch(
        "custom_components.simplisafe_legacy_cameras.image.FAILURE_BACKOFF_SECONDS",
        0.2,
    ):
        await _send(hass, make_event(picture=f"{PICTURE_URL}?width=320"))
    assert len(times) == 2
    assert times[1] - times[0] >= 0.2
    assert hass.states.get(MOTION_ID).state != STATE_UNKNOWN
