"""Build small, made-up FLV streams for tests."""

from __future__ import annotations

HEADER = b"FLV\x01\x05\x00\x00\x00\x09" + b"\x00\x00\x00\x00"


def tag(tag_type: int, body: bytes, timestamp: int = 0) -> bytes:
    """Return one FLV tag, with its trailing previous-tag-size field."""
    head = (
        bytes([tag_type])
        + len(body).to_bytes(3)
        + (timestamp & 0xFFFFFF).to_bytes(3)
        + bytes([timestamp >> 24 & 0xFF])
        + b"\x00\x00\x00"
    )
    return head + body + (len(head) + len(body)).to_bytes(4)


METADATA = tag(18, b"\x02\x00\x0aonMetaData")
VIDEO_CONFIG = tag(9, b"\x17\x00\x00\x00\x00avc-config")
AUDIO_CONFIG = tag(8, b"\xaf\x00aac-config")


def keyframe(n: int) -> bytes:
    """Return an H.264 keyframe tag."""
    return tag(9, b"\x17\x01\x00\x00\x00" + f"key{n}".encode(), n)


def frame(n: int) -> bytes:
    """Return an H.264 inter frame tag."""
    return tag(9, b"\x27\x01\x00\x00\x00" + f"inter{n}".encode(), n)


def audio(n: int) -> bytes:
    """Return an AAC audio frame tag."""
    return tag(8, b"\xaf\x01" + f"audio{n}".encode(), n)


START = HEADER + METADATA + VIDEO_CONFIG + AUDIO_CONFIG
STREAM = START + keyframe(0) + audio(1) + frame(2) + keyframe(3) + frame(4)
