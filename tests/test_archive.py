"""Tests for keeping event pictures and listing them for the timeline card."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
)
from pytest_homeassistant_custom_component.typing import WebSocketGenerator

from custom_components.simplisafe_legacy_cameras.archive import PictureArchive
from custom_components.simplisafe_legacy_cameras.const import (
    CONF_KEEP_DAYS,
    DOMAIN,
    SIMPLISAFE_EVENT_TOPIC,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.util import dt as dt_util

from .conftest import LEGACY_UUID, SYSTEM_ID, async_setup_this_integration
from .test_image import (  # noqa: F401
    EVENT_TIME,
    JPEG,
    PICTURE_URL,
    _send,
    make_event,
    no_retry_wait,
)

NOW = datetime(2027, 1, 15, 20, 0, tzinfo=dt_util.UTC)
# make_event()'s time: 2027-01-15 08:00 UTC.
EVENT_FILE = f"{DOMAIN}/{LEGACY_UUID}/2027-01-15/20270115T080000Z_motion.jpg"


@pytest.fixture(autouse=True)
def media_dir(
    hass: HomeAssistant, tmp_path: Path, freezer: FrozenDateTimeFactory
) -> Path:
    """Use a temporary media folder at a fixed time."""
    freezer.move_to(NOW)
    hass.config.media_dirs = {"local": str(tmp_path)}
    return tmp_path


async def test_saving_is_off_by_default(hass: HomeAssistant) -> None:
    """Nothing is saved unless days to keep are set, or without a media folder."""
    assert PictureArchive.from_config(hass, 0) is None
    assert PictureArchive.from_config(hass, 30) is not None
    hass.config.media_dirs = {}
    assert PictureArchive.from_config(hass, 30) is None


async def test_save_list_and_prune(hass: HomeAssistant, media_dir: Path) -> None:
    """Pictures are listed newest first, and only old days are deleted."""
    archive = PictureArchive.from_config(hass, 2)
    assert archive is not None
    today = NOW - timedelta(hours=1)
    yesterday = NOW - timedelta(days=1)
    old = NOW - timedelta(days=3)
    for when, kind in ((old, "motion"), (yesterday, "ring"), (today, "motion")):
        await archive.async_save(LEGACY_UUID, kind, when, JPEG)
    camera_dir = media_dir / DOMAIN / LEGACY_UUID
    other_files = [
        media_dir / DOMAIN / "notes.txt",
        camera_dir / "keep-me" / "a.jpg",
        camera_dir / old.date().isoformat() / "notes.txt",
    ]
    for file in other_files:
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("not ours")

    pictures = await archive.async_list(LEGACY_UUID, None, 10)
    assert [(p.taken_at, p.kind) for p in pictures] == [
        (today.replace(microsecond=0), "motion"),
        (yesterday.replace(microsecond=0), "ring"),
    ]
    assert (media_dir / pictures[0].path).read_bytes() == JPEG
    assert len(await archive.async_list(LEGACY_UUID, None, 1)) == 1
    older = await archive.async_list(LEGACY_UUID, pictures[0].taken_at, 10)
    assert [p.kind for p in older] == ["ring"]

    await archive.async_prune()
    assert not list((camera_dir / old.date().isoformat()).glob("*.jpg"))
    assert all(file.exists() for file in other_files)
    assert len(await archive.async_list(LEGACY_UUID, None, 10)) == 2


async def test_camera_id_must_be_a_folder_name(hass: HomeAssistant) -> None:
    """A camera ID can never point outside the archive."""
    archive = PictureArchive.from_config(hass, 1)
    assert archive is not None
    with pytest.raises(ValueError):
        await archive.async_save("../x", "motion", NOW, JPEG)


async def test_event_picture_is_kept_and_listed(
    hass: HomeAssistant,
    simplisafe_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    hass_ws_client: WebSocketGenerator,
    media_dir: Path,
) -> None:
    """A new event picture is saved and the card's command lists it."""
    await async_setup_this_integration(hass, {CONF_KEEP_DAYS: 30})
    aioclient_mock.get(PICTURE_URL, content=JPEG)
    await _send(hass, make_event())
    assert (media_dir / EVENT_FILE).read_bytes() == JPEG

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": f"{DOMAIN}/pictures", "entity_id": "camera.front_door"}
    )
    result = (await client.receive_json())["result"]
    assert result["keep_days"] == 30
    assert sorted(result["entities"]) == [
        "image.front_door_last_motion",
        "image.front_door_last_ring",
    ]
    [picture] = result["pictures"]
    assert picture["time"] == "2027-01-15T08:00:00+00:00"
    assert picture["kind"] == "motion"
    assert picture["url"].startswith(f"/media/local/{EVENT_FILE}?authSig=")


async def test_quick_events_each_keep_a_picture(
    hass: HomeAssistant,
    simplisafe_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    media_dir: Path,
) -> None:
    """A second event before the first picture is ready does not lose the first."""
    await async_setup_this_integration(hass, {CONF_KEEP_DAYS: 30})
    aioclient_mock.get(PICTURE_URL, content=JPEG)
    async_dispatcher_send(hass, SIMPLISAFE_EVENT_TOPIC.format(SYSTEM_ID), make_event())
    await _send(hass, make_event(timestamp=EVENT_TIME + 10))

    day = media_dir / DOMAIN / LEGACY_UUID / "2027-01-15"
    assert sorted(p.name for p in day.iterdir()) == [
        "20270115T080000Z_motion.jpg",
        "20270115T080010Z_motion.jpg",
    ]
    assert hass.states.get("image.front_door_last_motion").state == (
        "2027-01-15T08:00:10+00:00"
    )


async def test_older_picture_does_not_replace_newer(
    hass: HomeAssistant,
    simplisafe_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """A picture for an older event is kept but not shown over a newer one."""
    await async_setup_this_integration(hass, {CONF_KEEP_DAYS: 30})
    aioclient_mock.get(PICTURE_URL, content=JPEG)
    await _send(hass, make_event(timestamp=EVENT_TIME + 10))
    await _send(hass, make_event())
    assert hass.states.get("image.front_door_last_motion").state == (
        "2027-01-15T08:00:10+00:00"
    )


@pytest.mark.parametrize(
    ("before", "count"),
    [
        ("2027-01-15T08:00:10+00:00", 1),
        ("2027-01-15T08:00:10", 1),
        ("2027-01-15T03:00:10-05:00", 1),
        ("2027-01-15T08:00:00Z", 0),
    ],
)
async def test_list_before_a_time(
    hass: HomeAssistant,
    simplisafe_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    hass_ws_client: WebSocketGenerator,
    before: str,
    count: int,
) -> None:
    """Older pages are listed for times with or without an offset."""
    await async_setup_this_integration(hass, {CONF_KEEP_DAYS: 30})
    aioclient_mock.get(PICTURE_URL, content=JPEG)
    await _send(hass, make_event())

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": f"{DOMAIN}/pictures",
            "entity_id": "camera.front_door",
            "before": before,
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert len(response["result"]["pictures"]) == count


async def test_failed_save_leaves_no_partial_file(
    hass: HomeAssistant, media_dir: Path
) -> None:
    """A picture that cannot be moved into place leaves no .part file."""
    archive = PictureArchive.from_config(hass, 30)
    assert archive is not None
    with (
        patch(
            "custom_components.simplisafe_legacy_cameras.archive.os.replace",
            side_effect=OSError("disk full"),
        ),
        pytest.raises(OSError),
    ):
        await archive.async_save(LEGACY_UUID, "motion", NOW, JPEG)
    day = media_dir / DOMAIN / LEGACY_UUID / "2027-01-15"
    assert list(day.iterdir()) == []


async def test_nothing_kept_when_off(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    hass_ws_client: WebSocketGenerator,
    media_dir: Path,
) -> None:
    """With saving off, no file is written and the card is told so."""
    aioclient_mock.get(PICTURE_URL, content=JPEG)
    await _send(hass, make_event())
    assert not (media_dir / DOMAIN).exists()

    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": f"{DOMAIN}/pictures", "entity_id": "camera.front_door"}
    )
    result = (await client.receive_json())["result"]
    assert result["keep_days"] == 0
    assert result["pictures"] == []


async def test_list_needs_one_of_our_entities(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Other entities are refused."""
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": f"{DOMAIN}/pictures", "entity_id": "sun.sun"}
    )
    response = await client.receive_json()
    assert response["success"] is False
    assert response["error"]["code"] == "not_found"
