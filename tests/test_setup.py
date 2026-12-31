"""Tests for the setup and the config flow with an unresponsive or failing API."""

import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest
import pytest_asyncio
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.epex_spot import async_setup_entry
from custom_components.epex_spot.common import Marketprice
from custom_components.epex_spot.config_flow import _async_validate_connection
from custom_components.epex_spot.const import (
    CONF_BACKUP_ENTRY,
    CONF_DURATION,
    CONF_MARKET_AREA,
    CONF_SOURCE,
    CONF_SOURCE_ENERGYCHARTS,
    CONF_SOURCE_ENTSOE,
    DOMAIN,
)
from custom_components.epex_spot.EPEXSpot import API_REGISTRY

BACKUP_ID = "backup"


class UnresponsiveConnector(aiohttp.BaseConnector):
    """A connector whose connections are never established."""

    async def connect(self, *_args, **_kwargs):
        await asyncio.Event().wait()


@pytest_asyncio.fixture
async def unresponsive_api(mocker):
    """Use real sessions with a short timeout, whose requests are never answered."""
    sessions = []

    def _create_session(_hass, **kwargs):
        session = aiohttp.ClientSession(connector=UnresponsiveConnector(), **kwargs)
        sessions.append(session)
        return session

    for module in ("custom_components.epex_spot", "custom_components.epex_spot.config_flow"):
        mocker.patch(f"{module}.FETCH_TIMEOUT", 0.05)
        mocker.patch(f"{module}.async_create_clientsession", _create_session)
    yield
    for session in sessions:
        await session.close()


async def _setup(mocker, backup_prices):
    """Set up an entry without cached prices and return its source."""
    caches = {
        f"epex_spot.{BACKUP_ID}": {
            "duration": 60,
            "marketdata": [price.to_dict() for price in backup_prices],
        }
    }
    mocker.patch(
        "custom_components.epex_spot.SourceShell.Store",
        lambda _hass, _version, key: MagicMock(
            async_load=AsyncMock(return_value=caches.get(key))
        ),
    )
    mocker.patch("custom_components.epex_spot.SourceShell.persistent_notification")
    mocker.patch("custom_components.epex_spot.async_track_time_change")
    mocker.patch("homeassistant.helpers.frame.report_usage")

    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_SOURCE: CONF_SOURCE_ENERGYCHARTS, CONF_MARKET_AREA: "CH"},
        options={CONF_DURATION: 60, CONF_BACKUP_ENTRY: BACKUP_ID},
    )
    hass = MagicMock(data={})
    hass.config_entries.async_forward_entry_setups = AsyncMock()
    async with asyncio.timeout(2):  # fail instead of blocking the test run
        assert await async_setup_entry(hass, entry)
    return hass.data[DOMAIN][entry.entry_id].source


@pytest.mark.asyncio
async def test_unresponsive_api_does_not_block_setup(mocker, unresponsive_api):
    """The entry is loaded without prices."""
    source = await _setup(mocker, backup_prices=[])
    assert source.marketdata_now is None


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [aiohttp.ClientError, TimeoutError, KeyError])
async def test_fallback_is_used_after_any_error(mocker, error):
    """The entry is loaded with the prices of the fallback source."""
    mocker.patch("custom_components.epex_spot.async_create_clientsession")
    mocker.patch.object(
        API_REGISTRY[CONF_SOURCE_ENERGYCHARTS], "fetch", side_effect=error("test")
    )
    start = dt_util.start_of_local_day()
    prices = [Marketprice(start + timedelta(hours=h), 0.1, duration=60) for h in range(24)]
    source = await _setup(mocker, backup_prices=prices)
    assert source.has_data_today


@pytest.mark.asyncio
async def test_unresponsive_api_does_not_block_config_flow(unresponsive_api):
    """The connection check fails instead of getting stuck."""
    async with asyncio.timeout(2):
        assert not await _async_validate_connection(
            MagicMock(), CONF_SOURCE_ENTSOE, "CH", 60, token="token"
        )
