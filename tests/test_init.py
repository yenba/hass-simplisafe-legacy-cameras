"""Tests for setup, the login and the websocket."""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry
from simplipy.errors import InvalidCredentialsError, SimplipyError, WebsocketError

from custom_components.simplisafe_legacy_cameras import (
    async_remove_config_entry_device,
)
from custom_components.simplisafe_legacy_cameras.const import DOMAIN, EVENT_TOPIC
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import CONF_TOKEN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from .conftest import (
    LEGACY_UUID,
    SYSTEM_ID,
    FakeSimpliSafe,
    async_setup_this_integration,
    make_entry,
)


def _reauth_flows(hass: HomeAssistant) -> list[Any]:
    return [
        flow
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if flow["context"]["source"] == SOURCE_REAUTH
    ]


@pytest.mark.parametrize(
    ("side_effect", "state", "reauth"),
    [
        (InvalidCredentialsError("no"), ConfigEntryState.SETUP_ERROR, True),
        (SimplipyError("down"), ConfigEntryState.SETUP_RETRY, False),
    ],
)
async def test_sign_in_fails(
    hass: HomeAssistant,
    simplisafe_entry: MagicMock,
    side_effect: Exception,
    state: ConfigEntryState,
    reauth: bool,
) -> None:
    """A refused login asks to sign in again; an outage retries later."""
    simplisafe_entry.side_effect = side_effect
    entry = make_entry(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is state
    assert bool(_reauth_flows(hass)) is reauth


@pytest.mark.parametrize(
    ("side_effect", "state", "reauth"),
    [
        (InvalidCredentialsError("no"), ConfigEntryState.SETUP_ERROR, True),
        (SimplipyError("down"), ConfigEntryState.SETUP_RETRY, False),
    ],
)
async def test_loading_systems_fails(
    hass: HomeAssistant,
    simplisafe_entry: MagicMock,
    simplisafe: FakeSimpliSafe,
    side_effect: Exception,
    state: ConfigEntryState,
    reauth: bool,
) -> None:
    """Errors while loading the systems are handled the same way."""
    simplisafe._api.async_get_systems.side_effect = side_effect
    entry = make_entry(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is state
    assert bool(_reauth_flows(hass)) is reauth


async def test_refresh_tokens_are_saved(
    hass: HomeAssistant, simplisafe_entry: MagicMock, simplisafe: FakeSimpliSafe
) -> None:
    """The token from sign-in, and every later one, is saved to the entry."""
    simplisafe._api.refresh_token = "after-sign-in"
    entry = await async_setup_this_integration(hass)
    assert entry.data[CONF_TOKEN] == "after-sign-in"

    [callback_fn] = simplisafe._api.add_refresh_token_callback.call_args.args
    await callback_fn("rotated")
    assert entry.data[CONF_TOKEN] == "rotated"
    # Saving a token does not reload the entry.
    assert entry.state is ConfigEntryState.LOADED


async def test_update_failures(
    hass: HomeAssistant, simplisafe_entry: MagicMock, simplisafe: FakeSimpliSafe
) -> None:
    """An update that SimpliSafe refuses asks to sign in again."""
    entry = await async_setup_this_integration(hass)
    coordinator = entry.runtime_data.hub.coordinator

    simplisafe.system.async_update.side_effect = SimplipyError("down")
    await coordinator.async_refresh()
    assert coordinator.last_update_success is False
    assert not _reauth_flows(hass)

    simplisafe.system.async_update.side_effect = InvalidCredentialsError("no")
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert _reauth_flows(hass)


async def test_stale_device_can_be_removed(
    hass: HomeAssistant,
    simplisafe_entry: MagicMock,
    simplisafe: FakeSimpliSafe,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Only the device of a camera that is gone can be deleted."""
    entry = await async_setup_this_integration(hass)
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, LEGACY_UUID), entry.entry_id
    )
    assert device is not None
    assert not await async_remove_config_entry_device(hass, entry, device)

    del simplisafe.system.cameras[LEGACY_UUID]
    assert await async_remove_config_entry_device(hass, entry, device)


class FakeWebsocket:
    """Stands in for simplipy's websocket client."""

    def __init__(self) -> None:
        """Initialize."""
        self.callbacks: list[Any] = []
        self.async_connect = AsyncMock()
        self.async_disconnect = AsyncMock()
        self.listening = asyncio.Event()
        self.listen_errors: list[Exception] = []

    def add_event_callback(self, callback_fn: Any) -> Any:
        """Keep the callback."""
        self.callbacks.append(callback_fn)
        return lambda: self.callbacks.remove(callback_fn)

    async def async_listen(self) -> None:
        """Fail with the queued errors, then wait until cancelled."""
        if self.listen_errors:
            raise self.listen_errors.pop(0)
        self.listening.set()
        await asyncio.Event().wait()


@pytest.fixture
def websocket(simplisafe: FakeSimpliSafe) -> FakeWebsocket:
    """Give the fake account a websocket."""
    websocket = FakeWebsocket()
    simplisafe._api.websocket = websocket
    return websocket


async def test_websocket_events_reach_entities(
    hass: HomeAssistant, simplisafe_entry: MagicMock, websocket: FakeWebsocket
) -> None:
    """Events are sent to this integration's own topic; unload disconnects."""
    entry = await async_setup_this_integration(hass)
    await asyncio.wait_for(websocket.listening.wait(), 1)
    websocket.async_connect.assert_awaited_once()

    received: list[Any] = []
    async_dispatcher_connect(hass, EVENT_TOPIC.format(SYSTEM_ID), received.append)
    event = MagicMock(system_id=SYSTEM_ID)
    [callback_fn] = websocket.callbacks
    callback_fn(event)
    await hass.async_block_till_done()
    assert received == [event]

    assert await hass.config_entries.async_unload(entry.entry_id)
    websocket.async_disconnect.assert_awaited_once()
    assert websocket.callbacks == []


async def test_websocket_retries_then_waits_for_an_update(
    hass: HomeAssistant,
    simplisafe_entry: MagicMock,
    websocket: FakeWebsocket,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """After a few errors the websocket stops; the next update restarts it."""
    monkeypatch.setattr(
        "custom_components.simplisafe_legacy_cameras.simplisafe.asyncio.sleep",
        AsyncMock(),
    )
    websocket.listen_errors = [WebsocketError("gone")] * 4
    entry = await async_setup_this_integration(hass)
    hub = entry.runtime_data.hub
    await hass.async_block_till_done()
    assert websocket.async_connect.await_count == 4
    assert hub._websocket_task is not None
    assert hub._websocket_task.done()

    await hub.coordinator.async_refresh()
    await asyncio.wait_for(websocket.listening.wait(), 1)
    assert websocket.async_connect.await_count == 5

    # A new refresh token reconnects with it.
    [callback_fn] = entry.runtime_data.hub.api.add_refresh_token_callback.call_args.args
    await callback_fn("rotated")
    await hass.async_block_till_done()
    assert websocket.async_connect.await_count == 6
    assert websocket.async_disconnect.await_count == 1
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_entry_with_saved_login_needs_no_built_in_integration(
    hass: HomeAssistant, simplisafe_entry: MagicMock
) -> None:
    """The built-in SimpliSafe integration is not loaded or needed."""
    entry: MockConfigEntry = await async_setup_this_integration(hass)
    assert entry.state is ConfigEntryState.LOADED
    assert "simplisafe" not in hass.config.components
