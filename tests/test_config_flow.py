"""Tests for the config flow."""

from __future__ import annotations

from collections.abc import Generator
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
)
from simplipy.errors import InvalidCredentialsError, SimplipyError

from custom_components.simplisafe_legacy_cameras.const import DOMAIN
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.const import CONF_TOKEN, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.util import dt as dt_util

from .conftest import FAKE_REFRESH_TOKEN, USER_ID, FakeSimpliSafe

AUTH_CODE = "a" * 45
NEW_REFRESH_TOKEN = "new-refresh-token"


@pytest.fixture
def from_auth(simplisafe: FakeSimpliSafe) -> Generator[AsyncMock]:
    """Make signing in with an authorization code return the fake account."""
    simplisafe._api.refresh_token = NEW_REFRESH_TOKEN
    with patch(
        "custom_components.simplisafe_legacy_cameras.config_flow.API.async_from_auth",
        AsyncMock(return_value=simplisafe._api),
    ) as mock:
        yield mock


async def _start(hass: HomeAssistant) -> str:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["description_placeholders"]["url"].startswith("https://")
    return result["flow_id"]


async def test_creates_entry(
    hass: HomeAssistant, from_auth: AsyncMock, simplisafe_entry: MagicMock
) -> None:
    """A good code creates an entry with the account and its refresh token."""
    flow_id = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        flow_id, {"auth_code": f"={AUTH_CODE}"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        CONF_USERNAME: str(USER_ID),
        CONF_TOKEN: NEW_REFRESH_TOKEN,
    }
    assert result["result"].unique_id == str(USER_ID)
    # The "=" people copy from the address is dropped.
    assert from_auth.await_args.args[0] == AUTH_CODE


@pytest.mark.parametrize(
    ("side_effect", "code", "errors"),
    [
        (None, "too-short", {"auth_code": "invalid_auth_code_length"}),
        (InvalidCredentialsError("no"), AUTH_CODE, {"auth_code": "invalid_auth"}),
        (SimplipyError("down"), AUTH_CODE, {"base": "cannot_connect"}),
    ],
)
async def test_sign_in_errors(
    hass: HomeAssistant,
    from_auth: AsyncMock,
    simplisafe_entry: MagicMock,
    side_effect: Exception | None,
    code: str,
    errors: dict[str, str],
) -> None:
    """A bad code shows the form again with the reason; a retry works."""
    from_auth.side_effect = side_effect
    flow_id = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        flow_id, {"auth_code": code}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == errors

    from_auth.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        flow_id, {"auth_code": AUTH_CODE}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_single_instance(hass: HomeAssistant) -> None:
    """Only one entry is allowed."""
    MockConfigEntry(domain=DOMAIN, data={}).add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "single_instance_allowed"


async def test_old_entry_asks_to_sign_in(
    hass: HomeAssistant, from_auth: AsyncMock, simplisafe_entry: MagicMock
) -> None:
    """An entry from 0.2.x or earlier, with no login, is signed in by reauth."""
    entry = MockConfigEntry(domain=DOMAIN, data={}, options={"keep_days": 7})
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR

    [flow] = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert flow["step_id"] == "reauth_confirm"
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], {})
    assert result["step_id"] == "user"
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"auth_code": AUTH_CODE}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.unique_id == str(USER_ID)
    assert entry.data[CONF_TOKEN] == NEW_REFRESH_TOKEN
    assert entry.options == {"keep_days": 7}
    assert entry.state is ConfigEntryState.LOADED


async def test_reauth_refuses_another_account(
    hass: HomeAssistant, from_auth: AsyncMock
) -> None:
    """Reauthentication must sign in to the entry's own account."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="999",
        data={CONF_USERNAME: "999", CONF_TOKEN: FAKE_REFRESH_TOKEN},
    )
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"auth_code": AUTH_CODE}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_account"
    assert entry.data[CONF_TOKEN] == FAKE_REFRESH_TOKEN


async def test_options_set_days_to_keep(hass: HomeAssistant) -> None:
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


async def test_options_refuse_too_many_days(hass: HomeAssistant) -> None:
    """Days to keep has an upper limit (BUG-04)."""
    entry = MockConfigEntry(domain=DOMAIN, data={})
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    with pytest.raises(InvalidData):
        await hass.config_entries.options.async_configure(
            result["flow_id"], {"keep_days": 999_999}
        )
