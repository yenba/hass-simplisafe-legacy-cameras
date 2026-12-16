"""Share one SimpliSafe connection between everything watching a camera.

When a camera is opened, Home Assistant's frontend starts its WebRTC player
(go2rtc) and its HLS player (the stream worker) together, and each asks the
local relay for the stream. Without sharing, that is two connections to
SimpliSafe for one viewer. Here one upstream connection is read and its FLV
tags are copied to every local consumer.

A consumer that joins before the stream begins gets all of it, as if it had
its own connection. One that joins later gets the FLV header, the metadata
and the codec setup (sequence headers) first, then tags from the next video
keyframe on, so its decoder starts cleanly.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from enum import Enum, auto
import time

from aiohttp import ClientError, ClientResponse

from .const import LOGGER
from .media import MediaError

_TAG_HEADER_SIZE = 11
_PREVIOUS_TAG_SIZE = 4
_AUDIO = 8
_VIDEO = 9
_SCRIPT = 18
_AAC = 10
_AVC_CODECS = {7, 12}  # H.264, H.265 (as some FLV muxers write it)

# Largest FLV header this accepts; the format's own is 9 bytes.
_MAX_HEADER_SIZE = 64

# Largest tag accepted. Video frames from these cameras are far smaller; a
# larger size means the data is not a real stream.
MAX_TAG_BYTES = 8 * 1024 * 1024

# How far a consumer may fall behind, in tags and bytes, before it is
# dropped, so one stuck consumer cannot grow memory without limit or hold up
# the others.
MAX_QUEUED_TAGS = 1024
MAX_QUEUED_BYTES = 32 * 1024 * 1024


class FlvError(Exception):
    """The upstream data is not a valid FLV stream."""


class TagKind(Enum):
    """What a piece of the FLV stream is."""

    HEADER = auto()
    METADATA = auto()
    AUDIO_CONFIG = auto()
    VIDEO_CONFIG = auto()
    KEYFRAME = auto()
    FRAME = auto()


@dataclass(slots=True, frozen=True)
class FlvTag:
    """One piece of the stream, with the bytes to send for it."""

    kind: TagKind
    data: bytes


def _classify(tag_type: int, body: bytes) -> TagKind:
    """Return what a tag is from its type and first bytes."""
    if tag_type == _SCRIPT:
        return TagKind.METADATA
    if tag_type == _AUDIO:
        if len(body) >= 2 and body[0] >> 4 == _AAC and body[1] == 0:
            return TagKind.AUDIO_CONFIG
        return TagKind.FRAME
    if tag_type == _VIDEO and body:
        first = body[0]
        if first & 0x80:
            # Enhanced FLV: frame type in bits 4-6, packet type in bits 0-3.
            if first & 0x0F == 0:
                return TagKind.VIDEO_CONFIG
            return TagKind.KEYFRAME if (first >> 4) & 0x07 == 1 else TagKind.FRAME
        if first & 0x0F in _AVC_CODECS and len(body) >= 2 and body[1] == 0:
            return TagKind.VIDEO_CONFIG
        return TagKind.KEYFRAME if first >> 4 == 1 else TagKind.FRAME
    return TagKind.FRAME


class FlvTagReader:
    """Split a byte stream into the FLV header and whole tags."""

    def __init__(self) -> None:
        """Initialize."""
        self._buffer = bytearray()
        self._header_done = False

    def feed(self, chunk: bytes) -> list[FlvTag]:
        """Add bytes; return every piece that is now complete."""
        self._buffer += chunk
        tags: list[FlvTag] = []
        if not self._header_done:
            if len(self._buffer) < 9:
                return tags
            if self._buffer[:3] != b"FLV":
                raise FlvError("The stream does not start with an FLV header")
            header_size = int.from_bytes(self._buffer[5:9])
            if not 9 <= header_size <= _MAX_HEADER_SIZE:
                raise FlvError("The FLV header has an invalid size")
            end = header_size + _PREVIOUS_TAG_SIZE
            if len(self._buffer) < end:
                return tags
            tags.append(FlvTag(TagKind.HEADER, bytes(self._buffer[:end])))
            del self._buffer[:end]
            self._header_done = True

        while len(self._buffer) >= _TAG_HEADER_SIZE:
            size = int.from_bytes(self._buffer[1:4])
            if size > MAX_TAG_BYTES:
                raise FlvError("The stream has an FLV tag that is too large")
            end = _TAG_HEADER_SIZE + size + _PREVIOUS_TAG_SIZE
            if len(self._buffer) < end:
                break
            tag_type = self._buffer[0] & 0x1F
            body = bytes(self._buffer[_TAG_HEADER_SIZE : _TAG_HEADER_SIZE + 2])
            tags.append(FlvTag(_classify(tag_type, body), bytes(self._buffer[:end])))
            del self._buffer[:end]
        return tags


@dataclass(slots=True, eq=False)
class Subscriber:
    """One local consumer of a shared stream."""

    queue: asyncio.Queue[bytes | None] = field(
        default_factory=lambda: asyncio.Queue(MAX_QUEUED_TAGS)
    )
    started: bool = False
    queued_bytes: int = 0
    end_reason: str = "the media server closed the stream"

    async def __aiter__(self) -> AsyncIterator[bytes]:
        """Yield the bytes to send, until the stream ends."""
        while (data := await self.queue.get()) is not None:
            self.queued_bytes -= len(data)
            yield data

    def end(self, reason: str, *, discard: bool = False) -> None:
        """Stop this consumer's stream.

        What is already queued is still sent, unless discard is set or there
        is no room left to mark the end.
        """
        self.end_reason = reason
        if discard or self.queue.full():
            while not self.queue.empty():
                self.queue.get_nowait()
            self.queued_bytes = 0
        self.queue.put_nowait(None)


class _Run:
    """One upstream connection and the consumers reading from it."""

    def __init__(self, name: str) -> None:
        """Initialize."""
        self.name = name
        self.subscribers: set[Subscriber] = set()
        self.ready: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self.task: asyncio.Task[None] | None = None
        self.config: dict[TagKind, bytes] = {}

    def deliver(self, tag: FlvTag) -> None:
        """Copy one piece of the stream to every consumer."""
        if tag.kind in (
            TagKind.HEADER,
            TagKind.METADATA,
            TagKind.AUDIO_CONFIG,
            TagKind.VIDEO_CONFIG,
        ):
            self.config[tag.kind] = tag.data
        for subscriber in list(self.subscribers):
            if subscriber.started:
                self._put(subscriber, tag.data)
            elif tag.kind is TagKind.HEADER:
                # Joined before the stream began: it gets the whole stream.
                subscriber.started = True
                self._put(subscriber, tag.data)
            elif tag.kind is TagKind.KEYFRAME and TagKind.HEADER in self.config:
                subscriber.started = True
                for kind in (
                    TagKind.HEADER,
                    TagKind.METADATA,
                    TagKind.VIDEO_CONFIG,
                    TagKind.AUDIO_CONFIG,
                ):
                    if (data := self.config.get(kind)) is not None:
                        self._put(subscriber, data)
                self._put(subscriber, tag.data)

    def _put(self, subscriber: Subscriber, data: bytes) -> None:
        if subscriber not in self.subscribers:
            return
        try:
            if subscriber.queued_bytes + len(data) > MAX_QUEUED_BYTES:
                raise asyncio.QueueFull
            subscriber.queue.put_nowait(data)
            subscriber.queued_bytes += len(data)
        except asyncio.QueueFull:
            LOGGER.debug("A consumer of %s fell too far behind", self.name)
            self.subscribers.discard(subscriber)
            subscriber.end("the viewer fell too far behind", discard=True)

    def end_all(self, reason: str) -> None:
        """End every consumer's stream."""
        for subscriber in self.subscribers:
            subscriber.end(reason)
        self.subscribers.clear()


class SharedFlvStream:
    """One camera's FLV stream, shared by all of its local consumers."""

    def __init__(
        self,
        name: str | Callable[[], str],
        open_upstream: Callable[[], Awaitable[ClientResponse]],
    ) -> None:
        """Initialize.

        open_upstream connects to SimpliSafe; its exceptions are passed on
        to the consumers that were waiting for the connection. name, or the
        function that returns it, is only used in log messages.
        """
        self._name = name
        self._open_upstream = open_upstream
        self._run: _Run | None = None

    @property
    def name(self) -> str:
        """Return the name used in log messages."""
        return self._name() if callable(self._name) else self._name

    @property
    def connected(self) -> bool:
        """Return whether an upstream connection is open or opening."""
        return self._run is not None

    async def async_subscribe(self) -> Subscriber:
        """Join the stream, connecting to SimpliSafe if nobody else is watching."""
        run = self._run
        if run is None:
            run = self._run = _Run(self.name)
            run.task = asyncio.create_task(
                self._async_read(run), name=f"{self.name} stream"
            )
        subscriber = Subscriber()
        run.subscribers.add(subscriber)
        try:
            await asyncio.shield(run.ready)
        except BaseException:
            self.unsubscribe(subscriber)
            raise
        return subscriber

    def unsubscribe(self, subscriber: Subscriber) -> None:
        """Leave the stream; the connection closes when the last one leaves."""
        run = self._run
        if run is None or subscriber not in run.subscribers:
            return
        run.subscribers.discard(subscriber)
        if not run.subscribers:
            self._stop(run)

    def close(self) -> None:
        """Close the connection and end every consumer's stream."""
        if (run := self._run) is not None:
            if not run.ready.done():
                # Consumers still waiting for the connection get an error,
                # not a cancellation they did not ask for.
                run.ready.set_exception(MediaError("The camera was removed"))
                run.ready.exception()
            run.end_all("the camera was removed")
            self._stop(run)

    def _stop(self, run: _Run) -> None:
        if self._run is run:
            self._run = None
        if run.task is not None:
            run.task.cancel()

    async def _async_read(self, run: _Run) -> None:
        """Read the upstream connection and copy it to the consumers."""
        try:
            upstream = await self._open_upstream()
        except asyncio.CancelledError:
            if not run.ready.done():
                run.ready.cancel()
            raise
        except Exception as err:  # Passed on to the consumers.
            run.ready.set_exception(err)
            # Retrieved by the consumers waiting on it, if there are any.
            run.ready.exception()
            if self._run is run:
                self._run = None
            run.subscribers.clear()
            return
        run.ready.set_result(None)

        started = time.monotonic()
        received = 0
        reason = "the media server closed the stream"
        reader = FlvTagReader()
        LOGGER.debug("Opened the SimpliSafe stream for %s", self.name)
        try:
            async for chunk in upstream.content.iter_any():
                received += len(chunk)
                for tag in reader.feed(chunk):
                    run.deliver(tag)
                if not run.subscribers:
                    reason = "nobody is watching"
                    break
        except asyncio.CancelledError:
            reason = "nobody is watching"
            raise
        except FlvError as err:
            reason = str(err)
        except (ClientError, TimeoutError) as err:
            reason = f"the media server stream failed ({type(err).__name__})"
        except Exception as err:
            LOGGER.exception("Unexpected error in the stream for %s", self.name)
            reason = f"an unexpected error ({type(err).__name__})"
        finally:
            upstream.close()
            if self._run is run:
                self._run = None
            run.end_all(reason)
            LOGGER.debug(
                "Closed the SimpliSafe stream for %s after %.0f s and %.1f MB: %s",
                self.name,
                time.monotonic() - started,
                received / 1_000_000,
                reason,
            )
