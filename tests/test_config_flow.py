"""Tests for the config flow."""

from __future__ import annotations

from datetime import timedelta

import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.simplisafe_legacy_cameras.const import DOMAIN
from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.util import dt as dt_util


async def test_requires_simplisafe(hass: HomeAssistant) -> None:
    """The flow stops when the built-in integration is missing."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "simplisafe_not_configured"


async def test_creates_entry(
    hass: HomeAssistant, simplisafe_entry: MockConfigEntry
) -> None:
    """The flow confirms and creates an entry with no data."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {}


async def test_single_instance(
    hass: HomeAssistant, simplisafe_entry: MockConfigEntry
) -> None:
    """Only one entry is allowed."""
    MockConfigEntry(domain=DOMAIN, data={}).add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "single_instance_allowed"


async def test_options_set_days_to_keep(
    hass: HomeAssistant, simplisafe_entry: MockConfigEntry
) -> None:
    """The options flow stores how many days of pictures to keep."""
    entry = MockConfigEntry(domain=DOMAIN, data={})
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"keep_days": 30}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {"keep_days": 30}

    # Let the config entry store finish its delayed save, so no timer is
    # left for the test's cleanup check (it reschedules after a second save).
    for _ in range(2):
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=1))
        await hass.async_block_till_done()
    assert hass.config_entries._store._delay_handle is None


async def test_options_refuse_too_many_days(
    hass: HomeAssistant, simplisafe_entry: MockConfigEntry
) -> None:
    """Days to keep has an upper limit (BUG-04)."""
    entry = MockConfigEntry(domain=DOMAIN, data={})
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    with pytest.raises(InvalidData):
        await hass.config_entries.options.async_configure(
            result["flow_id"], {"keep_days": 999_999}
        )
