"""Read-only access to the built-in SimpliSafe integration's data."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from simplipy.api import API
from simplipy.device.camera import Camera as SimplipyCamera
from simplipy.system.v3 import SystemV3

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, issue_registry as ir

from .const import DOMAIN, LEGACY_PROVIDERS, LOGGER, SIMPLISAFE_DOMAIN

# Repair issue shown while the built-in integration's data is not in the
# form this integration reads.
ISSUE_DATA_CHANGED = "simplisafe_data_changed"
ISSUES_URL = "https://github.com/yenba/hass-simplisafe-legacy-cameras/issues"


def web_rtc_provider(camera: SimplipyCamera) -> str | None:
    """Return the streaming provider a camera reports."""
    admin = camera.camera_settings.get("admin") or {}
    provider = admin.get("webRTCProvider")
    return str(provider) if provider is not None else None


def is_legacy_camera(camera: SimplipyCamera) -> bool:
    """Return whether a camera streams from the legacy media server."""
    return web_rtc_provider(camera) in LEGACY_PROVIDERS


def simplisafe_api(runtime: Any) -> API | None:
    """Return the simplipy API object held by the built-in integration.

    The built-in integration keeps it in a private attribute. This is checked
    at runtime so a change there makes cameras unavailable instead of failing.
    """
    api = getattr(runtime, "_api", None)
    return api if isinstance(api, API) else None


def simplisafe_systems(runtime: Any) -> dict[Any, Any]:
    """Return the built-in integration's systems, or nothing if they moved."""
    systems = getattr(runtime, "systems", None)
    return systems if isinstance(systems, dict) else {}


@dataclass(slots=True)
class Target:
    """What one request needs: the login and the camera."""

    api: API
    system: SystemV3
    camera: SimplipyCamera


@dataclass(frozen=True, slots=True)
class CameraRef:
    """Where to find one legacy camera in the built-in integration."""

    source_entry_id: str
    system_id: int
    camera_id: str
    device: dr.DeviceEntry


@callback
def async_find_legacy_cameras(hass: HomeAssistant) -> list[CameraRef]:
    """Return every legacy camera that has a device from the built-in integration."""
    device_registry = dr.async_get(hass)
    found: list[CameraRef] = []
    data_changed = False

    for source in hass.config_entries.async_loaded_entries(SIMPLISAFE_DOMAIN):
        runtime = getattr(source, "runtime_data", None)
        if runtime is None or simplisafe_api(runtime) is None:
            LOGGER.warning(
                "The SimpliSafe integration's data was not in the expected form; "
                "its cameras were skipped"
            )
            data_changed = True
            continue
        for system_id, system in simplisafe_systems(runtime).items():
            if not isinstance(system, SystemV3):
                continue
            for camera_id, camera in system.cameras.items():
                if not is_legacy_camera(camera):
                    LOGGER.debug(
                        "Skipping a camera that uses the %s provider",
                        web_rtc_provider(camera),
                    )
                    continue
                # Attach to the device the built-in integration made; never
                # create one of our own.
                device = device_registry.async_get_device_by_identifier(
                    (SIMPLISAFE_DOMAIN, camera.serial), source.entry_id
                )
                if device is None:
                    continue
                found.append(CameraRef(source.entry_id, system_id, camera_id, device))

    if data_changed:
        # Most likely a Home Assistant update changed the built-in
        # integration; tell the user why the cameras are gone.
        ir.async_create_issue(
            hass,
            DOMAIN,
            ISSUE_DATA_CHANGED,
            is_fixable=False,
            severity=ir.IssueSeverity.ERROR,
            translation_key=ISSUE_DATA_CHANGED,
            translation_placeholders={"issues_url": ISSUES_URL},
            learn_more_url=ISSUES_URL,
        )
    else:
        ir.async_delete_issue(hass, DOMAIN, ISSUE_DATA_CHANGED)
    return found


@callback
def async_find_target(hass: HomeAssistant, ref: CameraRef) -> Target | None:
    """Look up the login and camera from the built-in integration."""
    entry = hass.config_entries.async_get_entry(ref.source_entry_id)
    if entry is None or entry.state is not ConfigEntryState.LOADED:
        return None
    runtime = getattr(entry, "runtime_data", None)
    if runtime is None or (api := simplisafe_api(runtime)) is None:
        return None
    system = simplisafe_systems(runtime).get(ref.system_id)
    if not isinstance(system, SystemV3):
        return None
    camera = system.cameras.get(ref.camera_id)
    if camera is None or not is_legacy_camera(camera):
        return None
    return Target(api, system, camera)
