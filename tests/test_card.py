"""Tests for serving the timeline card."""

from __future__ import annotations

import hashlib
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

from custom_components.simplisafe_legacy_cameras import _async_register_card
from custom_components.simplisafe_legacy_cameras.const import CARD_URL

CARD = (
    Path(__file__).parent.parent
    / "custom_components/simplisafe_legacy_cameras/frontend/simplisafe-timeline-card.js"
)


def _hass(components: set[str]) -> MagicMock:
    hass = MagicMock()
    hass.config.components = components

    async def run(func, *args):
        return func(*args)

    hass.async_add_executor_job = run
    hass.http.async_register_static_paths = AsyncMock()
    return hass


async def test_card_link_changes_with_the_card() -> None:
    """The link carries a hash of the card, so a changed card is loaded anew."""
    hass = _hass({"frontend"})
    url = await _async_register_card(hass)
    digest = hashlib.sha256(CARD.read_bytes()).hexdigest()[:12]
    assert url == f"{CARD_URL}?v={digest}"
    hass.http.async_register_static_paths.assert_awaited_once()


async def test_no_card_without_frontend() -> None:
    """Without the frontend, no card is served."""
    hass = _hass(set())
    assert await _async_register_card(hass) is None
    hass.http.async_register_static_paths.assert_not_awaited()
