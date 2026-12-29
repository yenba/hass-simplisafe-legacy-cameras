"""State the integration keeps while Home Assistant runs."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback

from .archive import PictureArchive
from .const import DOMAIN
from .view import StreamRegistry

if TYPE_CHECKING:
    from .simplisafe import SimpliSafeHub


@dataclass
class DomainData:
    """What lives for the whole run, in hass.data[DOMAIN].

    Routes and static files cannot be removed, so they are registered once
    per run and outlast any one config entry.
    """

    streams: StreamRegistry = field(default_factory=StreamRegistry)
    view_registered: bool = False
    # The card's link with its version, once the card is served.
    card_url: str | None = None


@dataclass
class RuntimeData:
    """What belongs to the loaded config entry, in entry.runtime_data."""

    # The SimpliSafe login, systems and events.
    hub: SimpliSafeHub
    # Saved event pictures; None while saving is off.
    archive: PictureArchive | None = None


type LegacyCamerasConfigEntry = ConfigEntry[RuntimeData]


@callback
def async_get_archive(hass: HomeAssistant) -> PictureArchive | None:
    """Return the picture archive of the set-up entry, if saving is on.

    Home Assistant removes runtime_data when the entry unloads.
    """
    for entry in hass.config_entries.async_entries(DOMAIN):
        if (data := getattr(entry, "runtime_data", None)) is not None:
            return data.archive
    return None
