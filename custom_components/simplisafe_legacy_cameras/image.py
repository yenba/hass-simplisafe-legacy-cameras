"""The pictures SimpliSafe saves when a camera sees motion or a doorbell rings."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime
import re
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from aiohttp import ClientError
from simplipy.device.camera import CameraTypes
from simplipy.websocket import (
    EVENT_CAMERA_MOTION_DETECTED,
    EVENT_DOORBELL_DETECTED,
    WebsocketEvent,
)

from homeassistant.components.image import ImageEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import ExtraStoredData, RestoreEntity
from homeassistant.util import dt as dt_util

from .const import (
    DEFAULT_WIDTH,
    DOMAIN,
    EVENT_PICTURE_RETRY_DELAYS,
    LOGGER,
    SIMPLISAFE_EVENT_TOPIC,
    SNAPSHOT_MAX_BYTES,
)
from .media import SNAPSHOT_TIMEOUT, MediaError, async_open_media
from .simplisafe import CameraRef, async_find_legacy_cameras, async_find_target

_JPEG_START = b"\xff\xd8"

# An RFC 6570 expression such as "{&width}" in a templated SimpliSafe link.
_URL_TEMPLATE = re.compile(r"\{[^}]*\}")

# The event's link template names "width". SimpliSafe sends 320x180 without
# it and 1280x720 with width=1280 (seen on a Video Doorbell Pro).
_WIDTH_PARAM = "width"


@dataclass(frozen=True, slots=True)
class EventPicture:
    """One kind of event that comes with a picture."""

    key: str
    event_type: str
    doorbell_only: bool = False

    @property
    def archive_name(self) -> str:
        """Return the name used for this kind in saved picture files."""
        return self.key.removeprefix("last_")


EVENT_PICTURES = (
    EventPicture("last_motion", EVENT_CAMERA_MOTION_DETECTED),
    EventPicture("last_ring", EVENT_DOORBELL_DETECTED, doorbell_only=True),
)


def is_simplisafe_url(url: str) -> bool:
    """Return whether a URL is HTTPS on a SimpliSafe host.

    The account's token is sent with the request, so it must never go to
    any other host, whatever an event says.
    """
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    return parts.scheme == "https" and (
        host == "simplisafe.com" or host.endswith(".simplisafe.com")
    )


def event_image_url(event: WebsocketEvent) -> str | None:
    """Return the link to the picture SimpliSafe saved for an event, if any."""
    media_urls = getattr(event, "media_urls", None)
    if not isinstance(media_urls, dict):
        return None
    url = media_urls.get("image_url")
    return url if isinstance(url, str) and url else None


def sized_picture_url(url: str, width: int) -> str | None:
    """Return the link that asks for a picture `width` wide, if it can be made."""
    parts = urlsplit(_URL_TEMPLATE.sub("", url))
    query = parse_qsl(parts.query, keep_blank_values=True)
    if any(key == _WIDTH_PARAM for key, _ in query):
        return None
    new_query = urlencode([*query, (_WIDTH_PARAM, str(width))])
    return urlunsplit(parts._replace(query=new_query))


def jpeg_size(data: bytes) -> tuple[int, int] | None:
    """Return a JPEG's (width, height) from its frame header, if found."""
    index = 2
    while index + 9 < len(data):
        if data[index] != 0xFF:
            return None
        marker = data[index + 1]
        if marker == 0xFF:
            index += 1
            continue
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            index += 2
            continue
        length = int.from_bytes(data[index + 2 : index + 4], "big")
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            height = int.from_bytes(data[index + 5 : index + 7], "big")
            width = int.from_bytes(data[index + 7 : index + 9], "big")
            return width, height
        if length < 2:
            return None
        index += 2 + length
    return None


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add event pictures for every legacy SimpliSafe camera."""
    entities: list[SimpliSafeEventPicture] = []
    for ref in async_find_legacy_cameras(hass):
        if (target := async_find_target(hass, ref)) is None:
            continue
        ws_serial = target.system.camera_data.get(ref.camera_id, {}).get("serial")
        if not ws_serial:
            continue
        is_doorbell = target.camera.camera_type is CameraTypes.DOORBELL
        entities.extend(
            SimpliSafeEventPicture(hass, ref, str(ws_serial), kind)
            for kind in EVENT_PICTURES
            if is_doorbell or not kind.doorbell_only
        )
    async_add_entities(entities)


@dataclass(slots=True)
class _StoredPicture(ExtraStoredData):
    """The link to the last picture, kept across restarts."""

    url: str | None
    taken_at: datetime | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "taken_at": self.taken_at.isoformat() if self.taken_at else None,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> _StoredPicture:
        url = data.get("url")
        taken_at = data.get("taken_at")
        return cls(
            url if isinstance(url, str) and is_simplisafe_url(url) else None,
            dt_util.parse_datetime(taken_at) if isinstance(taken_at, str) else None,
        )


class SimpliSafeEventPicture(ImageEntity, RestoreEntity):
    """The picture SimpliSafe saved for a camera's latest event of one kind."""

    _attr_has_entity_name = True
    _attr_content_type = "image/jpeg"

    def __init__(
        self,
        hass: HomeAssistant,
        ref: CameraRef,
        ws_serial: str,
        kind: EventPicture,
    ) -> None:
        """Initialize."""
        super().__init__(hass)
        self._ref = ref
        self._ws_serial = ws_serial
        self._kind = kind
        self._attr_translation_key = kind.key
        self._attr_unique_id = f"{ref.camera_id}-{kind.key}"
        self.device_entry = ref.device

        self._url: str | None = None
        self._image: bytes | None = None
        # A restored link is tried once; links may not last forever.
        self._lazy_fetch_tried = False
        # One download per event. A new event does not cancel an older one,
        # so every event's picture is kept even when events come quickly.
        self._fetch_tasks: set[asyncio.Task[None]] = set()

    @property
    def available(self) -> bool:
        """Return whether the built-in integration is loaded."""
        return super().available and async_find_target(self.hass, self._ref) is not None

    @property
    def extra_restore_state_data(self) -> _StoredPicture:
        """Keep the link and time of the last picture."""
        return _StoredPicture(self._url, self._attr_image_last_updated)

    async def async_added_to_hass(self) -> None:
        """Restore the last picture's link and listen for new events."""
        await super().async_added_to_hass()
        if (stored := await self.async_get_last_extra_data()) is not None:
            picture = _StoredPicture.from_dict(stored.as_dict())
            if picture.url and picture.taken_at:
                self._url = picture.url
                self._attr_image_last_updated = picture.taken_at

        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIMPLISAFE_EVENT_TOPIC.format(self._ref.system_id),
                self._async_on_event,
            )
        )
        self.async_on_remove(self._async_cancel_fetches)

    @callback
    def _async_cancel_fetches(self) -> None:
        for task in self._fetch_tasks:
            task.cancel()
        self._fetch_tasks.clear()

    @callback
    def _async_on_event(self, event: WebsocketEvent) -> None:
        """Fetch the picture for a new event from this camera."""
        if (
            getattr(event, "event_type", None) != self._kind.event_type
            or getattr(event, "sensor_serial", None) != self._ws_serial
        ):
            return
        if (url := event_image_url(event)) is None:
            LOGGER.debug(
                "SimpliSafe sent no picture with an event for %s", self.entity_id
            )
            return
        if not is_simplisafe_url(url):
            LOGGER.warning(
                "Ignored a picture for %s that was not on a SimpliSafe host",
                self.entity_id,
            )
            return

        taken_at = getattr(event, "timestamp", None)
        if not isinstance(taken_at, datetime):
            taken_at = dt_util.utcnow()
        task = self.hass.async_create_background_task(
            self._async_fetch_new(url, taken_at),
            f"Fetch the SimpliSafe picture for {self.entity_id}",
        )
        self._fetch_tasks.add(task)
        task.add_done_callback(self._fetch_tasks.discard)

    async def _async_fetch_new(self, url: str, taken_at: datetime) -> None:
        """Download a new picture, waiting while SimpliSafe finishes saving it."""
        error: MediaError | None = None
        for delay in EVENT_PICTURE_RETRY_DELAYS:
            await asyncio.sleep(delay)
            try:
                image = await self._async_download(url)
            except MediaError as err:
                error = err
                continue
            except Exception:
                LOGGER.exception(
                    "Unexpected error getting the picture for %s", self.entity_id
                )
                return
            url, image = await self._async_widest(url, image)
            # A slow download for an older event must not replace a newer picture.
            shown = self._attr_image_last_updated
            if shown is None or taken_at >= shown:
                self._url = url
                self._image = image
                self._attr_image_last_updated = taken_at
                self.async_write_ha_state()
                LOGGER.debug("Saved a new picture for %s", self.entity_id)
            await self._async_archive(image, taken_at)
            return
        LOGGER.debug("Could not get the picture for %s: %s", self.entity_id, error)

    async def _async_archive(self, image: bytes, taken_at: datetime) -> None:
        """Keep the picture in the media folder when the user turned that on."""
        data = self.hass.data.get(DOMAIN)
        if data is None or (archive := data.archive) is None:
            return
        try:
            await archive.async_save(
                self._ref.camera_id, self._kind.archive_name, taken_at, image
            )
        except OSError as err:
            LOGGER.warning("Could not keep the picture for %s: %s", self.entity_id, err)

    async def _async_widest(self, url: str, image: bytes) -> tuple[str, bytes]:
        """Ask for a wider copy of a picture that is ready; keep the wider one."""
        if (sized_url := sized_picture_url(url, DEFAULT_WIDTH)) is None:
            return url, image
        size = jpeg_size(image)
        try:
            sized_image = await self._async_download(sized_url)
        except MediaError as err:
            LOGGER.debug("No wider picture for %s: %s", self.entity_id, err)
            return url, image
        sized_size = jpeg_size(sized_image)
        LOGGER.debug(
            "Picture for %s is %s by default and %s when asked for %s wide",
            self.entity_id,
            size,
            sized_size,
            DEFAULT_WIDTH,
        )
        if sized_size and (size is None or sized_size[0] > size[0]):
            return sized_url, sized_image
        return url, image

    async def _async_download(self, url: str) -> bytes:
        """Return the JPEG at a SimpliSafe URL."""
        if (target := async_find_target(self.hass, self._ref)) is None:
            raise MediaError("The camera is not available")
        response = await async_open_media(
            async_get_clientsession(self.hass), target.api, url, SNAPSHOT_TIMEOUT
        )
        try:
            data = bytearray()
            async for chunk in response.content.iter_any():
                data += chunk
                if len(data) > SNAPSHOT_MAX_BYTES:
                    raise MediaError("The picture is too large")
        except (ClientError, TimeoutError) as err:
            raise MediaError(f"Picture read failed: {type(err).__name__}") from err
        finally:
            response.close()
        if not data.startswith(_JPEG_START):
            raise MediaError("SimpliSafe did not return a JPEG")
        return bytes(data)

    async def async_image(self) -> bytes | None:
        """Return the last picture."""
        if self._image is None and self._url and not self._lazy_fetch_tried:
            self._lazy_fetch_tried = True
            try:
                self._image = await self._async_download(self._url)
            except MediaError as err:
                LOGGER.debug(
                    "Could not get the saved picture for %s: %s", self.entity_id, err
                )
        return self._image
