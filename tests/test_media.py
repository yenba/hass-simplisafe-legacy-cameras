"""Tests for the media helpers."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

from aiohttp import ClientSession
import pytest
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from simplipy.api import API

from custom_components.simplisafe_legacy_cameras.media import (
    SNAPSHOT_TIMEOUT,
    JpegFrameFinder,
    MediaError,
    async_open_media,
    flv_url,
    mjpeg_url,
)

MEDIA = "https://media.simplisafe.com/v1/abc/mjpg"

JPEG = b"\xff\xd8" + b"image-bytes" + b"\xff\xd9"


def test_urls() -> None:
    """URLs follow the media server's format."""
    assert flv_url("abc", 1280) == (
        "https://media.simplisafe.com/v1/abc/flv?x=1280&audioEncoding=AAC"
    )
    assert (
        mjpeg_url("abc", 640) == "https://media.simplisafe.com/v1/abc/mjpg?x=640&fr=1"
    )


def test_frame_in_one_chunk() -> None:
    """A frame surrounded by multipart headers is found."""
    finder = JpegFrameFinder()
    assert (
        finder.feed(b"--boundary\r\nContent-Type: image/jpeg\r\n\r\n" + JPEG + b"\r\n")
        == JPEG
    )


@pytest.mark.parametrize("split", range(1, len(JPEG)))
def test_frame_split_anywhere(split: int) -> None:
    """Markers that span chunk boundaries are still found."""
    finder = JpegFrameFinder()
    data = b"junk" + JPEG + JPEG
    offset = 4 + split
    assert finder.feed(data[:offset]) is None
    assert finder.feed(data[offset:]) == JPEG


def test_frame_marker_split_before_start() -> None:
    """A start marker split across chunks before any frame is found."""
    finder = JpegFrameFinder()
    assert finder.feed(b"junk\xff") is None
    assert finder.feed(b"\xd8body\xff\xd9") == b"\xff\xd8body\xff\xd9"


def test_size_limit() -> None:
    """Endless data without a frame stops at the limit."""
    finder = JpegFrameFinder(max_bytes=10)
    assert finder.feed(b"12345") is None
    with pytest.raises(MediaError):
        finder.feed(b"678901")


def test_rate_limited_flag() -> None:
    """403 is treated as rate limiting."""
    assert MediaError("x", 403).rate_limited
    assert not MediaError("x", 500).rate_limited


def _api() -> API:
    api = MagicMock(spec=API)
    api.access_token = "fake-access-token"
    api.async_request = AsyncMock(return_value={})
    return api


def _session(aioclient_mock: AiohttpClientMocker) -> ClientSession:
    return aioclient_mock.create_session(MagicMock())


async def test_redirect_within_simplisafe_keeps_the_token(
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """A redirect to another SimpliSafe HTTPS link is followed with the token."""
    other = "https://media2.simplisafe.com/v1/abc/mjpg"
    aioclient_mock.get(MEDIA, status=302, headers={"Location": other})
    aioclient_mock.get(other, content=JPEG)
    response = await async_open_media(
        _session(aioclient_mock), _api(), MEDIA, SNAPSHOT_TIMEOUT
    )
    assert response.status == 200
    assert aioclient_mock.call_count == 2
    assert (
        aioclient_mock.mock_calls[1][3]["Authorization"] == "Bearer fake-access-token"
    )


@pytest.mark.parametrize(
    "location",
    [
        "https://example.net/a.jpg",
        "http://media.simplisafe.com/a.jpg",
        "//evil.example/",
    ],
)
async def test_redirect_away_is_refused(
    aioclient_mock: AiohttpClientMocker, location: str
) -> None:
    """The token is never sent to a host a redirect names (SEC-02)."""
    aioclient_mock.get(MEDIA, status=302, headers={"Location": location})
    with pytest.raises(MediaError) as err:
        await async_open_media(
            _session(aioclient_mock), _api(), MEDIA, SNAPSHOT_TIMEOUT
        )
    assert err.value.status == 302
    assert aioclient_mock.call_count == 1


async def test_redirect_loop_ends(aioclient_mock: AiohttpClientMocker) -> None:
    """A redirect loop stops instead of running forever."""
    aioclient_mock.get(MEDIA, status=302, headers={"Location": MEDIA})
    with pytest.raises(MediaError):
        await async_open_media(
            _session(aioclient_mock), _api(), MEDIA, SNAPSHOT_TIMEOUT
        )
    assert aioclient_mock.call_count == 11


async def test_other_hosts_are_never_asked(aioclient_mock: AiohttpClientMocker) -> None:
    """A link that is not SimpliSafe's is refused before any request."""
    with pytest.raises(MediaError):
        await async_open_media(
            _session(aioclient_mock),
            _api(),
            "https://example.net/a.jpg",
            SNAPSHOT_TIMEOUT,
        )
    assert aioclient_mock.call_count == 0
