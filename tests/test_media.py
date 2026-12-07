"""Tests for the media helpers."""

from __future__ import annotations

import pytest

from custom_components.simplisafe_legacy_cameras.media import (
    JpegFrameFinder,
    MediaError,
    flv_url,
    mjpeg_url,
)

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
