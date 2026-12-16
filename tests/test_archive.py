"""Tests for keeping event pictures and listing them for the timeline card."""

from __future__ import annotations

from datetime import datetime, timedelta
import os
from pathlib import Path
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
)
from pytest_homeassistant.typing import WebSocketGenerator

from custom_components.simplisafe_legacy_cameras.archive import PictureArchive
from custom_components.simplisafe_legacy_cameras.const import (
    CONF_KEEP_DAYS,
    DOMAIN,
    SIMPLISAFE_EVENT_TOPIC,
)
from custom_components.simplisafe_legacy_cameras.data import (
    RuntimeData,
    async_get_archive,
)
from homeassistant.auth.permissions import AbstractPermissions
from homeassistant.const import EVENT_STATE_CHANGED
from homeassistant.core import Event, HomeAssistant, callback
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


async def test_odd_day_folders_are_skipped(
    hass: HomeAssistant, media_dir: Path
) -> None:
    """A folder named like a date that is not one stops nothing (BUG-03)."""
    archive = PictureArchive.from_config(hass, 30)
    assert archive is not None
    await archive.async_save(LEGACY_UUID, "motion", NOW - timedelta(hours=1), JPEG)
    camera_dir = media_dir / DOMAIN / LEGACY_UUID
    for name in ("2026-13-45", "0000-00-00", "9999-99-99"):
        (camera_dir / name).mkdir()
    (camera_dir / "2027-01-14").write_text("a file, not a folder")
    assert len(await archive.async_list(LEGACY_UUID, None, 10)) == 1
    await archive.async_prune()
    assert (camera_dir / "2026-13-45").is_dir()


@pytest.mark.parametrize("keep_days", [3650, 999_999, 10**12])
async def test_large_days_to_keep_do_not_crash(
    hass: HomeAssistant, keep_days: int
) -> None:
    """Huge values are capped instead of overflowing the date (BUG-04)."""
    archive = PictureArchive.from_config(hass, keep_days)
    assert archive is not None
    assert archive.keep_days == 3650
    await archive.async_save(LEGACY_UUID, "motion", NOW, JPEG)
    await archive.async_prune()
    assert len(await archive.async_list(LEGACY_UUID, None, 10)) == 1


async def test_prune_deletes_only_its_own_files(
    hass: HomeAssistant, media_dir: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """Other pictures and linked folders are left alone (BUG-10)."""
    archive = PictureArchive.from_config(hass, 1)
    assert archive is not None
    old = NOW - timedelta(days=3)
    await archive.async_save(LEGACY_UUID, "motion", old, JPEG)
    day = media_dir / DOMAIN / LEGACY_UUID / old.date().isoformat()
    (day / "keep-this.jpg").write_bytes(JPEG)
    (day / "tmpab_cd123.part").write_bytes(b"left by 0.2.2")

    # A camera folder that links somewhere else is not pruned.
    elsewhere = tmp_path_factory.mktemp("elsewhere")
    elsewhere_day = elsewhere / old.date().isoformat()
    elsewhere_day.mkdir()
    (elsewhere_day / "20270112T080000Z_motion.jpg").write_bytes(JPEG)
    (media_dir / DOMAIN / "00000000-0000-4000-8000-00000000d00f").symlink_to(elsewhere)

    await archive.async_prune()
    assert sorted(p.name for p in day.iterdir()) == ["keep-this.jpg"]
    assert (elsewhere_day / "20270112T080000Z_motion.jpg").exists()


async def test_stale_part_files_are_removed(
    hass: HomeAssistant, media_dir: Path
) -> None:
    """Unfinished files from an earlier run are removed, even today."""
    archive = PictureArchive.from_config(hass, 30)
    assert archive is not None
    await archive.async_save(LEGACY_UUID, "motion", NOW, JPEG)
    day = media_dir / DOMAIN / LEGACY_UUID / "2027-01-15"
    stale = day / "20270115T080000Z_motion.jpg.0123456789abcdef.part"
    fresh = day / "20270115T090000Z_motion.jpg.fedcba9876543210.part"
    stale.write_bytes(b"x")
    fresh.write_bytes(b"x")
    # Time is frozen in these tests, so set the times around the start.
    started = archive._started
    os.utime(stale, (started - 3600, started - 3600))
    os.utime(fresh, (started + 1, started + 1))
    await archive.async_prune()
    assert not stale.exists()
    assert fresh.exists()
    assert len(await archive.async_list(LEGACY_UUID, None, 10)) == 1


async def test_saved_pictures_follow_the_umask(
    hass: HomeAssistant, media_dir: Path
) -> None:
    """Pictures get the usual permissions, not 0600 (BUG-11)."""
    archive = PictureArchive.from_config(hass, 30)
    assert archive is not None
    old_umask = os.umask(0o022)
    try:
        await archive.async_save(LEGACY_UUID, "motion", NOW, JPEG)
    finally:
        os.umask(old_umask)
    [picture] = (media_dir / DOMAIN / LEGACY_UUID).rglob("*.jpg")
    assert picture.stat().st_mode & 0o777 == 0o644


async def test_picture_is_saved_before_the_state_changes(
    hass: HomeAssistant,
    simplisafe_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    media_dir: Path,
) -> None:
    """The card reloads on the state change, so the file is there first (BUG-08)."""
    await async_setup_this_integration(hass, {CONF_KEEP_DAYS: 30})
    aioclient_mock.get(PICTURE_URL, content=JPEG)
    seen: list[bool] = []

    @callback
    def _changed(event: Event) -> None:
        if event.data["entity_id"] == "image.front_door_last_motion":
            seen.append((media_dir / EVENT_FILE).exists())

    hass.bus.async_listen(EVENT_STATE_CHANGED, _changed)
    await _send(hass, make_event())
    assert seen == [True]


async def test_card_hears_about_saved_pictures(
    hass: HomeAssistant,
    simplisafe_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """A subscription gets a message for each saved picture, even an older one."""
    await async_setup_this_integration(hass, {CONF_KEEP_DAYS: 30})
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": f"{DOMAIN}/subscribe_pictures", "entity_id": "camera.front_door"}
    )
    assert (await client.receive_json())["success"]

    aioclient_mock.get(PICTURE_URL, content=JPEG)
    await _send(hass, make_event())
    assert (await client.receive_json())["type"] == "event"
    # A late picture for an older event does not change the entity's state.
    await _send(hass, make_event(timestamp=EVENT_TIME - 600))
    assert (await client.receive_json())["type"] == "event"


@pytest.mark.parametrize("command", ["pictures", "subscribe_pictures"])
async def test_entity_permission_is_checked(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
    command: str,
) -> None:
    """A user who may not read the camera gets nothing (SEC-03)."""
    client = await hass_ws_client(hass)
    with patch.object(AbstractPermissions, "check_entity", return_value=False):
        await client.send_json_auto_id(
            {"type": f"{DOMAIN}/{command}", "entity_id": "camera.front_door"}
        )
        response = await client.receive_json()
    assert response["success"] is False
    assert response["error"]["code"] == "unauthorized"


async def test_save_error_is_handled(
    hass: HomeAssistant,
    simplisafe_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A camera ID the archive refuses is logged, not raised (BUG-12)."""
    await async_setup_this_integration(hass, {CONF_KEEP_DAYS: 30})
    aioclient_mock.get(PICTURE_URL, content=JPEG)
    with patch.object(
        PictureArchive, "async_save", side_effect=ValueError("Not a camera ID")
    ):
        await _send(hass, make_event())
    assert "Could not keep the picture" in caplog.text
    assert hass.states.get("image.front_door_last_motion").state != "unknown"


async def test_archive_lives_in_runtime_data(
    hass: HomeAssistant,
    simplisafe_entry: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """The archive belongs to the loaded entry and goes away when it unloads."""
    entry = await async_setup_this_integration(hass, {CONF_KEEP_DAYS: 30})
    assert isinstance(entry.runtime_data, RuntimeData)
    assert entry.runtime_data.archive is not None
    assert async_get_archive(hass) is entry.runtime_data.archive
    assert not hasattr(hass.data[DOMAIN], "archive")

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert async_get_archive(hass) is None

    # The card is told saving is off, not given a stale archive.
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": f"{DOMAIN}/pictures", "entity_id": "camera.front_door"}
    )
    result = (await client.receive_json())["result"]
    assert result["keep_days"] == 0
    assert result["pictures"] == []
