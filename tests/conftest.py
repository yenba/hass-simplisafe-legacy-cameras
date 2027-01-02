"""Fixtures. All identifiers here are made up; none come from a real account."""

from __future__ import annotations

from collections.abc import Generator
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from simplipy.api import API
from simplipy.device import DeviceTypes
from simplipy.device.camera import Camera as SimplipyCamera
from simplipy.system import SystemStates
from simplipy.system.v3 import SystemV3

from custom_components.simplisafe_legacy_cameras.const import DOMAIN
from homeassistant.const import CONF_TOKEN, CONF_USERNAME
from homeassistant.core import HomeAssistant

SYSTEM_ID = 1000001
LEGACY_UUID = "00000000-0000-4000-8000-00000000d001"
MIST_UUID = "00000000-0000-4000-8000-00000000d002"
FAKE_ACCESS_TOKEN = "fake-access-token"
FAKE_REFRESH_TOKEN = "fake-refresh-token"
USER_ID = 12345


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Load integrations from custom_components."""


@pytest.fixture(autouse=True)
def auto_mock_http(aioclient_mock: AiohttpClientMocker) -> None:
    """Mock HTTP before setup takes Home Assistant's shared client session."""


def camera_data(
    uuid: str,
    name: str,
    provider: str | None,
    *,
    model: str = "SS002",
    status: str = "online",
    shutter: str = "open",
) -> dict[str, Any]:
    """Return camera data shaped like SimpliSafe's subscription payload."""
    admin: dict[str, Any] = {"fps": 20, "firmwareVersion": "0.0.0"}
    if provider is not None:
        admin["webRTCProvider"] = provider
    return {
        "uuid": uuid,
        "serial": f"ws{uuid[-4:]}",
        "model": model,
        "status": status,
        "cameraSettings": {
            "cameraName": name,
            "pictureQuality": "1080p",
            "shutterOff": shutter,
            "shutterHome": shutter,
            "shutterAway": shutter,
            "admin": admin,
        },
    }


class FakeSimpliSafe:
    """Stands in for a signed-in simplipy API and its systems."""

    def __init__(self, cameras: list[dict[str, Any]]) -> None:
        """Initialize."""
        api = MagicMock(spec=API)
        api.access_token = FAKE_ACCESS_TOKEN
        api.refresh_token = FAKE_REFRESH_TOKEN
        api.user_id = USER_ID
        api.websocket = None
        api.async_request = AsyncMock(return_value={})
        api.add_refresh_token_callback = MagicMock(return_value=lambda: None)
        api.async_get_systems = AsyncMock(side_effect=lambda: self.systems)
        self._api = api

        system = MagicMock(spec=SystemV3)
        system.system_id = SYSTEM_ID
        system.state = SystemStates.OFF
        system.async_update = AsyncMock()
        system.camera_data = {camera["uuid"]: camera for camera in cameras}
        system.cameras = {
            uuid: SimplipyCamera(system, DeviceTypes.CAMERA, uuid)
            for uuid in system.camera_data
        }
        self.systems = {SYSTEM_ID: system}

    @property
    def system(self) -> Any:
        """Return the only system."""
        return self.systems[SYSTEM_ID]


@pytest.fixture
def cameras() -> list[dict[str, Any]]:
    """Return the cameras on the fake account."""
    return [
        camera_data(LEGACY_UUID, "Front Door", "simplisafe"),
        camera_data(MIST_UUID, "Driveway", "mist", model="SSOBCM4"),
    ]


@pytest.fixture
def simplisafe(cameras: list[dict[str, Any]]) -> FakeSimpliSafe:
    """Return fake runtime data for the built-in integration."""
    return FakeSimpliSafe(cameras)


@pytest.fixture
def simplisafe_entry(simplisafe: FakeSimpliSafe) -> Generator[MagicMock]:
    """Make signing in with the saved refresh token return the fake account."""
    with patch(
        "custom_components.simplisafe_legacy_cameras.API.async_from_refresh_token",
        AsyncMock(return_value=simplisafe._api),
    ) as from_refresh_token:
        yield from_refresh_token


def make_entry(
    hass: HomeAssistant, options: dict[str, Any] | None = None
) -> MockConfigEntry:
    """Add this integration's entry, signed in to the fake account."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=str(USER_ID),
        data={CONF_USERNAME: str(USER_ID), CONF_TOKEN: FAKE_REFRESH_TOKEN},
        options=options or {},
    )
    entry.add_to_hass(hass)
    return entry


async def async_setup_this_integration(
    hass: HomeAssistant, options: dict[str, Any] | None = None
) -> MockConfigEntry:
    """Set up this integration against the fake account."""
    entry = make_entry(hass, options)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


@pytest.fixture
async def setup_integration(
    hass: HomeAssistant, simplisafe_entry: MagicMock
) -> MockConfigEntry:
    """Set up this integration against the fake account."""
    return await async_setup_this_integration(hass)
