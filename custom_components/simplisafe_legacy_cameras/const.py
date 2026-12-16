"""Constants for SimpliSafe Legacy Cameras."""

from __future__ import annotations

import logging
from typing import Final

LOGGER = logging.getLogger(__package__)

DOMAIN: Final = "simplisafe_legacy_cameras"

# The built-in Home Assistant integration that owns the SimpliSafe login,
# the systems and the camera devices.
SIMPLISAFE_DOMAIN: Final = "simplisafe"

# Cameras report how they stream in camera_settings.admin.webRTCProvider.
# A missing value or "simplisafe" means the legacy FLV/MJPEG media server,
# the same rule homebridge-simplisafe3 uses. Other providers ("mist" for
# LiveKit, "kvs" for Kinesis) are WebRTC and are left to other integrations.
LEGACY_PROVIDERS: Final = frozenset({None, "", "simplisafe"})

MEDIA_URL_BASE: Final = "https://media.simplisafe.com/v1"

# Width requested from the media server when Home Assistant does not ask for
# a specific one. 1280 matches simplipy's Camera.video_url() default.
DEFAULT_WIDTH: Final = 1280

# Snapshot timing, taken from homebridge-simplisafe3's streaming delegate:
# a fresh snapshot is reused for 60 s, a failed one backs off for 60 s, and a
# single request gives up after 8 s.
SNAPSHOT_CACHE_SECONDS: Final = 60
FAILURE_BACKOFF_SECONDS: Final = 60
SNAPSHOT_TIMEOUT_SECONDS: Final = 8

# Upper bound on bytes read while looking for one JPEG frame, so a misbehaving
# response cannot grow memory without limit.
SNAPSHOT_MAX_BYTES: Final = 8 * 1024 * 1024

# Connection and idle-read timeouts for the live FLV stream.
STREAM_CONNECT_TIMEOUT_SECONDS: Final = 15
STREAM_READ_TIMEOUT_SECONDS: Final = 30

STREAM_VIEW_URL: Final = f"/api/{DOMAIN}/stream"
# Home Assistant hides this query parameter when it logs a stream's URL.
STREAM_QUERY_KEY: Final = "auth"

# The built-in integration sends each SimpliSafe event to this dispatcher
# topic, one per system (DISPATCHER_TOPIC_WEBSOCKET_EVENT in its const.py).
SIMPLISAFE_EVENT_TOPIC: Final = "simplisafe_websocket_event_{0}"

# SimpliSafe is still saving an event's picture when the event arrives, so the
# download is tried after each of these waits, in seconds. On a doorbell the
# picture was first ready 22 to 52 seconds after the event; the later waits
# leave room for slower uploads (tries at 20, 30, 40, 50, 65, 95 and 155 s).
EVENT_PICTURE_RETRY_DELAYS: Final = (20, 10, 10, 10, 15, 30, 60)

# Option: how many days of event pictures to keep in the media folder.
# 0 keeps none, so nothing is written to disk unless the user turns it on.
CONF_KEEP_DAYS: Final = "keep_days"
DEFAULT_KEEP_DAYS: Final = 0
# Upper limit for the option, ten years. Much larger values overflow the
# date arithmetic (about 740,000 days reaches year 1).
MAX_KEEP_DAYS: Final = 3650

# The camera entity's unique ID is the camera ID plus this. Event pictures
# add "-" and their kind (image.EVENT_PICTURES).
CAMERA_UNIQUE_ID_SUFFIX: Final = "-legacy-camera"

# Sent with the camera ID each time a picture is saved to the media folder,
# so the timeline card can show it at once.
SIGNAL_PICTURE_SAVED: Final = f"{DOMAIN}_picture_saved"

# Where the timeline card is served from.
CARD_URL: Final = f"/{DOMAIN}/simplisafe-timeline-card.js"
