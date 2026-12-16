"""Diagnostics for bug reports. Camera IDs, serials and names are left out."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .camera import SimpliSafeLegacyCamera
from .const import CAMERA_UNIQUE_ID_SUFFIX, DOMAIN
from .data import LegacyCamerasConfigEntry
from .simplisafe import async_find_legacy_cameras, async_find_target, web_rtc_provider


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: LegacyCamerasConfigEntry
) -> dict[str, Any]:
    """Return what helps with a bug report, without identifiers or names."""
    runtime = getattr(entry, "runtime_data", None)
    archive = runtime.archive if runtime is not None else None
    entity_registry = er.async_get(hass)
    camera_component = hass.data.get("camera")

    cameras: list[dict[str, Any]] = []
    for number, ref in enumerate(async_find_legacy_cameras(hass), start=1):
        info: dict[str, Any] = {"camera": number}
        if (target := async_find_target(hass, ref)) is not None:
            camera = target.camera
            info |= {
                "provider": web_rtc_provider(camera),
                "model": target.system.camera_data.get(ref.camera_id, {}).get("model"),
                "status": target.system.camera_data.get(ref.camera_id, {}).get(
                    "status"
                ),
                "camera_type": getattr(camera.camera_type, "name", None),
                "system_state": getattr(target.system.state, "name", None),
                "shutter_open_when": {
                    "off": camera.shutter_open_when_off,
                    "home": camera.shutter_open_when_home,
                    "away": camera.shutter_open_when_away,
                },
            }
        entity_id = entity_registry.async_get_entity_id(
            "camera", DOMAIN, f"{ref.camera_id}{CAMERA_UNIQUE_ID_SUFFIX}"
        )
        entity = (
            camera_component.get_entity(entity_id)
            if entity_id and camera_component is not None
            else None
        )
        if isinstance(entity, SimpliSafeLegacyCamera):
            info["entity"] = entity.diagnostics()
        cameras.append(info)

    return {
        "options": dict(entry.options),
        "archive": {"keep_days": archive.keep_days} if archive else None,
        "cameras": cameras,
    }
