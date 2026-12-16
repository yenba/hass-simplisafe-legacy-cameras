"""Keep event pictures in Home Assistant's media folder for a number of days.

Pictures are saved as
``<media>/simplisafe_legacy_cameras/<camera id>/<local date>/<UTC time>_<kind>.jpg``
so they can be browsed under Media and listed by the timeline card. Only
this integration's own picture files (and its unfinished ``.part`` files) in
folders named like a date are ever deleted.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
import os
from pathlib import Path
import re
import secrets
import time

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .const import DOMAIN, LOGGER, MAX_KEEP_DAYS

_DAY_FOLDER = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_FILE_NAME = re.compile(r"^(\d{8}T\d{6}Z)_([a-z]+)\.jpg$")
# Unfinished files: this version's names, and tempfile names (tmp + 8
# characters) from versions up to 0.2.2.
_PART_FILE = re.compile(
    r"^(\d{8}T\d{6}Z_[a-z]+\.jpg\.[0-9a-f]{16}|tmp[a-z0-9_]{8})\.part$"
)
_FILE_TIME = "%Y%m%dT%H%M%SZ"
# Camera folders are named by SimpliSafe camera IDs; anything else is left alone.
_CAMERA_FOLDER = re.compile(r"^[A-Za-z0-9-]+$")


def _folder_date(name: str) -> date | None:
    """Return the date a day folder is named for, or None if it is not one."""
    if not _DAY_FOLDER.match(name):
        return None
    try:
        return date.fromisoformat(name)
    except ValueError:
        return None


def _is_real_dir(path: Path) -> bool:
    """Return whether a path is a folder and not a link to one."""
    return path.is_dir() and not path.is_symlink()


@dataclass(frozen=True, slots=True)
class SavedPicture:
    """A picture in the archive."""

    taken_at: datetime
    kind: str
    path: str  # Relative to the media folder.


class PictureArchive:
    """Event pictures saved in one media folder."""

    def __init__(
        self, hass: HomeAssistant, media_id: str, media_dir: Path, keep_days: int
    ) -> None:
        """Initialize."""
        self._hass = hass
        self.media_id = media_id
        self._media_dir = media_dir
        self.root = media_dir / DOMAIN
        self.keep_days = min(keep_days, MAX_KEEP_DAYS)
        # .part files older than this were left by an earlier run.
        self._started = time.time()

    @classmethod
    def from_config(cls, hass: HomeAssistant, keep_days: int) -> PictureArchive | None:
        """Return the archive, or None when saving is off or there is no media folder."""
        if keep_days <= 0:
            return None
        media_dirs = hass.config.media_dirs
        if not media_dirs:
            LOGGER.warning(
                "Event pictures are not saved: Home Assistant has no media folder"
            )
            return None
        media_id = "local" if "local" in media_dirs else next(iter(media_dirs))
        return cls(hass, media_id, Path(media_dirs[media_id]), keep_days)

    def _camera_dir(self, camera_id: str) -> Path:
        if not _CAMERA_FOLDER.match(camera_id):
            raise ValueError(f"Not a camera ID: {camera_id!r}")
        return self.root / camera_id

    async def async_save(
        self, camera_id: str, kind: str, taken_at: datetime, image: bytes
    ) -> None:
        """Save a picture."""
        await self._hass.async_add_executor_job(
            self._save, camera_id, kind, taken_at, image
        )

    def _save(
        self, camera_id: str, kind: str, taken_at: datetime, image: bytes
    ) -> None:
        day = dt_util.as_local(taken_at).date().isoformat()
        folder = self._camera_dir(camera_id) / day
        name = f"{dt_util.as_utc(taken_at).strftime(_FILE_TIME)}_{kind}.jpg"
        folder.mkdir(parents=True, exist_ok=True)
        # Write to a temporary file first so a half-written picture is never
        # listed. os.open applies the process umask, so the picture gets the
        # same permissions as other files in the media folder.
        part = folder / f"{name}.{secrets.token_hex(8)}.part"
        fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(image)
            os.replace(part, folder / name)
        except BaseException:
            part.unlink(missing_ok=True)
            raise

    async def async_list(
        self, camera_id: str, before: datetime | None, limit: int
    ) -> list[SavedPicture]:
        """Return up to `limit` pictures, newest first, taken before `before`."""
        return await self._hass.async_add_executor_job(
            self._list, camera_id, before, limit
        )

    def _list(
        self, camera_id: str, before: datetime | None, limit: int
    ) -> list[SavedPicture]:
        camera_dir = self._camera_dir(camera_id)
        if not camera_dir.is_dir():
            return []
        oldest = self._oldest_day_kept()
        pictures: list[SavedPicture] = []
        days = sorted(
            (
                (day_date, d)
                for d in camera_dir.iterdir()
                if (day_date := _folder_date(d.name)) is not None and d.is_dir()
            ),
            reverse=True,
        )
        for day_date, day in days:
            if day_date < oldest:
                break
            in_day: list[SavedPicture] = []
            for file in day.iterdir():
                if not (match := _FILE_NAME.match(file.name)):
                    continue
                taken_at = datetime.strptime(match[1], _FILE_TIME).replace(
                    tzinfo=dt_util.UTC
                )
                if before is not None and taken_at >= before:
                    continue
                in_day.append(
                    SavedPicture(
                        taken_at,
                        match[2],
                        file.relative_to(self._media_dir).as_posix(),
                    )
                )
            in_day.sort(key=lambda p: p.taken_at, reverse=True)
            pictures.extend(in_day)
            if len(pictures) >= limit:
                break
        return pictures[:limit]

    def _oldest_day_kept(self) -> date:
        try:
            return dt_util.now().date() - timedelta(days=self.keep_days - 1)
        except OverflowError:
            return date.min

    async def async_prune(self) -> None:
        """Delete the days of pictures that are older than the days kept."""
        await self._hass.async_add_executor_job(self._prune)

    def _prune(self) -> None:
        if not _is_real_dir(self.root):
            return
        oldest = self._oldest_day_kept()
        removed = 0
        for camera_dir in self.root.iterdir():
            if not _is_real_dir(camera_dir) or not _CAMERA_FOLDER.match(
                camera_dir.name
            ):
                continue
            for day in camera_dir.iterdir():
                day_date = _folder_date(day.name)
                if day_date is None or not _is_real_dir(day):
                    continue
                expired = day_date < oldest
                for file in day.iterdir():
                    if file.is_symlink() or not file.is_file():
                        continue
                    if _PART_FILE.match(file.name):
                        # Left over from a crash: in an old folder, or from
                        # before this run started.
                        stale = expired or file.stat().st_mtime < self._started
                    else:
                        stale = expired and _FILE_NAME.match(file.name) is not None
                    if stale:
                        file.unlink()
                        removed += 1
                if expired and not any(day.iterdir()):
                    day.rmdir()
        if removed:
            LOGGER.debug("Deleted %s old event picture files", removed)
