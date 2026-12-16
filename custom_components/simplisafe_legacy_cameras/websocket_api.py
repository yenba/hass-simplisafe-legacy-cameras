"""The websocket commands the timeline card uses to list saved pictures."""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

import probatio

from homeassistant.auth.permissions.const import POLICY_READ
from homeassistant.components import websocket_api
from homeassistant.components.http.auth import async_sign_path
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.util import dt as dt_util

from .const import CAMERA_UNIQUE_ID_SUFFIX, DOMAIN, SIGNAL_PICTURE_SAVED
from .data import async_get_archive
from .image import EVENT_PICTURES

if TYPE_CHECKING:
    from .archive import PictureArchive

# Signed picture links stop working after this; the card asks again sooner.
LINK_LIFETIME = timedelta(hours=1)
_PICTURE_SUFFIXES = tuple(f"-{kind.key}" for kind in EVENT_PICTURES)
_UNIQUE_ID_SUFFIXES = (CAMERA_UNIQUE_ID_SUFFIX, *_PICTURE_SUFFIXES)


def camera_id_for_entity(hass: HomeAssistant, entity_id: str) -> str | None:
    """Return the SimpliSafe camera ID behind one of this integration's entities."""
    entry = er.async_get(hass).async_get(entity_id)
    if entry is None or entry.platform != DOMAIN:
        return None
    for suffix in _UNIQUE_ID_SUFFIXES:
        if entry.unique_id.endswith(suffix):
            return entry.unique_id.removesuffix(suffix)
    return None


def _picture_entities(hass: HomeAssistant, camera_id: str) -> list[str]:
    registry = er.async_get(hass)
    return [
        entity_id
        for suffix in _PICTURE_SUFFIXES
        if (
            entity_id := registry.async_get_entity_id(
                "image", DOMAIN, f"{camera_id}{suffix}"
            )
        )
    ]


@callback
def async_register(hass: HomeAssistant) -> None:
    """Register the command."""
    websocket_api.async_register_command(hass, ws_list_pictures)
    websocket_api.async_register_command(hass, ws_subscribe_pictures)


def _camera_id_for_message(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> str | None:
    """Return the camera ID for a request, or send an error and return None.

    The user must be allowed to read the entity; with entity permissions in
    use, other users get the same answer as for an unknown entity.
    """
    entity_id = msg["entity_id"]
    if not connection.user.permissions.check_entity(entity_id, POLICY_READ):
        connection.send_error(
            msg["id"], websocket_api.ERR_UNAUTHORIZED, "Not allowed to read this entity"
        )
        return None
    if (camera_id := camera_id_for_entity(hass, entity_id)) is None:
        connection.send_error(
            msg["id"],
            websocket_api.ERR_NOT_FOUND,
            "Not a SimpliSafe Legacy Cameras entity",
        )
        return None
    return camera_id


@websocket_api.websocket_command(
    {
        probatio.Required("type"): f"{DOMAIN}/pictures",
        probatio.Required("entity_id"): str,
        probatio.Optional("before"): str,
        probatio.Optional("limit", default=20): probatio.All(
            int, probatio.Range(min=1, max=100)
        ),
    }
)
@websocket_api.async_response
async def ws_list_pictures(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """List a camera's saved pictures, newest first."""
    if (camera_id := _camera_id_for_message(hass, connection, msg)) is None:
        return
    before = None
    if "before" in msg:
        if (before := dt_util.parse_datetime(msg["before"])) is None:
            connection.send_error(
                msg["id"], websocket_api.ERR_INVALID_FORMAT, "Invalid time"
            )
            return
        # Saved times are UTC; a time without an offset is taken as UTC too.
        before = (
            dt_util.as_utc(before)
            if before.tzinfo
            else before.replace(tzinfo=dt_util.UTC)
        )

    archive: PictureArchive | None = async_get_archive(hass)
    result: dict[str, Any] = {
        "keep_days": archive.keep_days if archive else 0,
        "entities": _picture_entities(hass, camera_id),
        "pictures": [],
    }
    if archive is not None:
        pictures = await archive.async_list(camera_id, before, msg["limit"])
        result["pictures"] = [
            {
                "time": picture.taken_at.isoformat(),
                "kind": picture.kind,
                "url": async_sign_path(
                    hass,
                    f"/media/{archive.media_id}/{quote(picture.path)}",
                    LINK_LIFETIME,
                    refresh_token_id=connection.refresh_token_id,
                ),
            }
            for picture in pictures
        ]
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command(
    {
        probatio.Required("type"): f"{DOMAIN}/subscribe_pictures",
        probatio.Required("entity_id"): str,
    }
)
@callback
def ws_subscribe_pictures(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Send an empty event each time a picture of the camera is saved."""
    if (camera_id := _camera_id_for_message(hass, connection, msg)) is None:
        return

    @callback
    def _async_saved(saved_camera_id: str) -> None:
        if saved_camera_id == camera_id:
            connection.send_message(websocket_api.event_message(msg["id"], {}))

    connection.subscriptions[msg["id"]] = async_dispatcher_connect(
        hass, SIGNAL_PICTURE_SAVED, _async_saved
    )
    connection.send_result(msg["id"])
