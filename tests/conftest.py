"""Fixtures. All identifiers here are made up; none come from a real account."""

from __future__ import annotations

from collections.abc import Generator
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from simplipy.api import API
from simplipy.device import DeviceTypes
from simplipy.device.camera import Camera as SimplipyCamera
from simplipy.system import SystemStates
from simplipy.system.v3 import SystemV3

from custom_components.simplisafe_legacy_cameras.const import DOMAIN, SIMPLISAFE_DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

SYSTEM_ID = 1000001
LEGACY_UUID = "00000000-0000-4000-8000-00000000d001"
MIST_UUID = "00000000-0000-4000-8000-00000000d002"
FAKE_ACCESS_TOKEN = "fake-access-token"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Load integrations from custom_components."""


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
    """Stands in for the built-in integration's runtime data."""

    def __init__(self, cameras: list[dict[str, Any]]) -> None:
        """Initialize."""
        api = MagicMock(spec=API)
        api.access_token = FAKE_ACCESS_TOKEN
        api.async_request = AsyncMock(return_value={})
        self._api = api

        system = MagicMock(spec=SystemV3)
        system.system_id = SYSTEM_ID
        system.state = SystemStates.OFF
        system.camera_data = {camera["uuid"]: camera for camera in cameras}
        system.cameras = {
            uuid: SimplipyCamera(system, DeviceTypes.CAMERA, uuid)
            for uuid in system.camera_data
        }
        self.systems = {SYSTEM_ID: system}
        self.coordinator = SimpleNamespace(
            async_add_listener=MagicMock(return_value=lambda: None)
        )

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
def simplisafe_entry(
    hass: HomeAssistant, simplisafe: FakeSimpliSafe
) -> Generator[MockConfigEntry]:
    """Add a loaded built-in SimpliSafe entry and its camera devices."""
    entry = MockConfigEntry(domain=SIMPLISAFE_DOMAIN, unique_id="1", data={})
    entry.add_to_hass(hass)
    entry.runtime_data = simplisafe
    entry.mock_state(hass, ConfigEntryState.LOADED)

    device_registry = dr.async_get(hass)
    for uuid in simplisafe.system.camera_data:
        device_registry.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={(SIMPLISAFE_DOMAIN, uuid)},
            name=simplisafe.system.camera_data[uuid]["cameraSettings"]["cameraName"],
            manufacturer="SimpliSafe",
        )
    yield entry


async def async_setup_this_integration(
    hass: HomeAssistant, options: dict[str, Any] | None = None
) -> MockConfigEntry:
    """Set up this integration on top of a fake built-in entry."""
    # The real built-in integration would reach SimpliSafe's cloud; its
    # entry is already marked loaded, so its setup is stubbed out.
    with patch("homeassistant.components.simplisafe.async_setup", return_value=True):
        hass.config.components.add(SIMPLISAFE_DOMAIN)
        entry = MockConfigEntry(domain=DOMAIN, data={}, options=options or {})
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


@pytest.fixture
async def setup_integration(
    hass: HomeAssistant, simplisafe_entry: MockConfigEntry
) -> MockConfigEntry:
    """Set up this integration on top of the fake built-in entry."""
    return await async_setup_this_integration(hass)
