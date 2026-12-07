"""Tests for sharing one upstream FLV stream between local consumers."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import pytest

from custom_components.simplisafe_legacy_cameras import relay
from custom_components.simplisafe_legacy_cameras.media import MediaError
from custom_components.simplisafe_legacy_cameras.relay import (
    FlvError,
    FlvTagReader,
    SharedFlvStream,
    Subscriber,
    TagKind,
)

from . import flv


class FakeUpstream:
    """An upstream response whose chunks the test sends one at a time."""

    def __init__(self) -> None:
        """Initialize."""
        self.chunks: asyncio.Queue[bytes | None] = asyncio.Queue()
        self.closed = False
        self.content = self

    async def iter_any(self) -> AsyncIterator[bytes]:
        """Yield chunks until the test sends None."""
        while (chunk := await self.chunks.get()) is not None:
            yield chunk

    def close(self) -> None:
        """Record that the connection was closed."""
        self.closed = True


class Opener:
    """Counts connections and hands out fake upstreams."""

    def __init__(self, error: Exception | None = None) -> None:
        """Initialize."""
        self.calls = 0
        self.upstreams: list[FakeUpstream] = []
        self.error = error
        self.gate = asyncio.Event()
        self.gate.set()

    async def __call__(self) -> FakeUpstream:
        """Open a fake connection."""
        self.calls += 1
        await self.gate.wait()
        if self.error is not None:
            raise self.error
        upstream = FakeUpstream()
        self.upstreams.append(upstream)
        return upstream


async def _drain(subscriber: Subscriber) -> bytes:
    """Return what is queued for a consumer, without waiting for more."""
    out = b""
    while not subscriber.queue.empty():
        item = subscriber.queue.get_nowait()
        if item is None:
            break
        out += item
    return out


async def _settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


def test_reader_splits_tags_across_chunks() -> None:
    """Tags are found however the bytes are split."""
    reader = FlvTagReader()
    tags = []
    for i in range(len(flv.STREAM)):
        tags += reader.feed(flv.STREAM[i : i + 1])
    assert [t.kind for t in tags] == [
        TagKind.HEADER,
        TagKind.METADATA,
        TagKind.VIDEO_CONFIG,
        TagKind.AUDIO_CONFIG,
        TagKind.KEYFRAME,
        TagKind.FRAME,
        TagKind.FRAME,
        TagKind.KEYFRAME,
        TagKind.FRAME,
    ]
    assert b"".join(t.data for t in tags) == flv.STREAM


def test_reader_rejects_other_data() -> None:
    """Data that is not FLV ends the stream instead of being relayed."""
    with pytest.raises(FlvError):
        FlvTagReader().feed(b"<html>not a stream</html>")


def test_reader_enhanced_flv() -> None:
    """Enhanced FLV (e.g. HEVC) setup and keyframes are recognised."""
    reader = FlvTagReader()
    config = flv.tag(9, b"\x90hvc1config")
    key = flv.tag(9, b"\x91hvc1frame")
    inter = flv.tag(9, b"\xa1hvc1frame")
    kinds = [t.kind for t in reader.feed(flv.HEADER + config + key + inter)]
    assert kinds == [
        TagKind.HEADER,
        TagKind.VIDEO_CONFIG,
        TagKind.KEYFRAME,
        TagKind.FRAME,
    ]


async def test_consumers_share_one_connection() -> None:
    """Two consumers that join together use one connection and get it all."""
    opener = Opener()
    opener.gate.clear()
    shared = SharedFlvStream("test", opener)
    first_task = asyncio.create_task(shared.async_subscribe())
    second_task = asyncio.create_task(shared.async_subscribe())
    await _settle()
    opener.gate.set()
    first, second = await first_task, await second_task
    assert opener.calls == 1

    opener.upstreams[0].chunks.put_nowait(flv.STREAM)
    await _settle()
    assert await _drain(first) == flv.STREAM
    assert await _drain(second) == flv.STREAM
    shared.close()
    await _settle()


async def test_late_consumer_starts_at_a_keyframe() -> None:
    """A late consumer gets the header and setup, then the next keyframe."""
    opener = Opener()
    shared = SharedFlvStream("test", opener)
    first = await shared.async_subscribe()
    upstream = opener.upstreams[0]
    upstream.chunks.put_nowait(flv.START + flv.keyframe(0) + flv.frame(1))
    await _settle()

    late = await shared.async_subscribe()
    assert opener.calls == 1
    upstream.chunks.put_nowait(flv.frame(2) + flv.audio(3) + flv.keyframe(4))
    await _settle()

    assert await _drain(late) == flv.START + flv.keyframe(4)
    assert await _drain(first) == (
        flv.START
        + flv.keyframe(0)
        + flv.frame(1)
        + flv.frame(2)
        + flv.audio(3)
        + flv.keyframe(4)
    )
    shared.close()
    await _settle()


async def test_connection_closes_when_last_consumer_leaves() -> None:
    """The connection stays while anyone watches and closes after."""
    opener = Opener()
    shared = SharedFlvStream("test", opener)
    first = await shared.async_subscribe()
    second = await shared.async_subscribe()
    upstream = opener.upstreams[0]

    shared.unsubscribe(first)
    await _settle()
    assert not upstream.closed
    assert shared.connected

    shared.unsubscribe(second)
    await _settle()
    assert upstream.closed
    assert not shared.connected

    await shared.async_subscribe()
    assert opener.calls == 2
    shared.close()
    await _settle()


async def test_upstream_end_ends_consumers() -> None:
    """When SimpliSafe ends the stream, every consumer's stream ends."""
    opener = Opener()
    shared = SharedFlvStream("test", opener)
    subscriber = await shared.async_subscribe()
    opener.upstreams[0].chunks.put_nowait(flv.STREAM)
    opener.upstreams[0].chunks.put_nowait(None)
    received = b"".join([data async for data in subscriber])
    assert received == flv.STREAM
    assert opener.upstreams[0].closed
    assert not shared.connected


async def test_bad_data_ends_consumers() -> None:
    """Data that is not FLV closes the connection."""
    opener = Opener()
    shared = SharedFlvStream("test", opener)
    subscriber = await shared.async_subscribe()
    opener.upstreams[0].chunks.put_nowait(b"<html>error page</html>")
    assert [data async for data in subscriber] == []
    assert "FLV header" in subscriber.end_reason
    assert opener.upstreams[0].closed


async def test_open_failure_reaches_every_waiting_consumer() -> None:
    """A failed connection is reported to everyone who was waiting."""
    opener = Opener(MediaError("Media server returned HTTP 403", 403))
    opener.gate.clear()
    shared = SharedFlvStream("test", opener)
    tasks = [asyncio.create_task(shared.async_subscribe()) for _ in range(2)]
    await _settle()
    opener.gate.set()
    for task in tasks:
        with pytest.raises(MediaError):
            await task
    assert opener.calls == 1
    assert not shared.connected


async def test_cancelled_while_connecting() -> None:
    """If the only consumer gives up while connecting, the attempt stops."""
    opener = Opener()
    opener.gate.clear()
    shared = SharedFlvStream("test", opener)
    task = asyncio.create_task(shared.async_subscribe())
    await _settle()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await _settle()
    assert not shared.connected
    opener.gate.set()
    await _settle()
    assert opener.upstreams == []


async def test_slow_consumer_is_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    """A consumer that stops reading is dropped; the others carry on."""
    monkeypatch.setattr(relay, "MAX_QUEUED_TAGS", 4)
    opener = Opener()
    shared = SharedFlvStream("test", opener)
    slow = await shared.async_subscribe()
    fast = await shared.async_subscribe()
    upstream = opener.upstreams[0]
    upstream.chunks.put_nowait(flv.START)
    await _settle()
    await _drain(fast)
    upstream.chunks.put_nowait(flv.keyframe(0) + flv.frame(1))
    await _settle()

    assert [data async for data in slow] == []
    assert slow.end_reason == "the viewer fell too far behind"
    assert await _drain(fast) == flv.keyframe(0) + flv.frame(1)
    assert not upstream.closed
    shared.close()
    await _settle()


async def test_close_ends_everyone() -> None:
    """Removing the camera ends every stream and the connection."""
    opener = Opener()
    shared = SharedFlvStream("test", opener)
    subscriber = await shared.async_subscribe()
    shared.close()
    await _settle()
    assert [data async for data in subscriber] == []
    assert opener.upstreams[0].closed


async def test_close_while_connecting_is_an_error() -> None:
    """Consumers waiting for a connection get an error when the camera goes."""
    opener = Opener()
    opener.gate.clear()
    shared = SharedFlvStream("test", opener)
    task = asyncio.create_task(shared.async_subscribe())
    await _settle()
    shared.close()
    with pytest.raises(MediaError):
        await task
    opener.gate.set()
    await _settle()
    assert opener.upstreams == []


def test_reader_rejects_huge_tags() -> None:
    """A tag claiming to be huge ends the stream instead of filling memory."""
    huge = bytes([9]) + (relay.MAX_TAG_BYTES + 1).to_bytes(3) + bytes(7)
    with pytest.raises(FlvError):
        FlvTagReader().feed(flv.HEADER + huge)


async def test_consumer_dropped_by_queued_bytes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A consumer is also dropped once too many bytes wait for it."""
    monkeypatch.setattr(relay, "MAX_QUEUED_BYTES", len(flv.START) + 1)
    opener = Opener()
    shared = SharedFlvStream("test", opener)
    slow = await shared.async_subscribe()
    upstream = opener.upstreams[0]
    upstream.chunks.put_nowait(flv.START + flv.keyframe(0))
    await _settle()
    assert [data async for data in slow] == []
    assert slow.end_reason == "the viewer fell too far behind"
    await _settle()
    assert upstream.closed
