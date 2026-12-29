"""Tests for the setup with an unresponsive or failing API."""
import asyncio
from datetime import datetime, time, timedelta
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.epex_spot import async_setup_entry
from custom_components.epex_spot.common import Marketprice
from custom_components.epex_spot.const import (
    CONF_BACKUP_ENTRY,
    CONF_DURATION,
    CONF_MARKET_AREA,
    CONF_SOURCE,
    CONF_TOKEN,
    DOMAIN,
)
from custom_components.epex_spot.EPEXSpot import API_REGISTRY

BACKUP_ID = "backup"


def _prices(first_hour=0):
    """Build hourly prices for today, starting at the given hour."""
    today = dt_util.now().date()
    return [
        Marketprice(
            datetime.combine(today, time(hour), tzinfo=dt_util.DEFAULT_TIME_ZONE),
            0.1,
            duration=60,
        )
        for hour in range(first_hour, 24)
    ]


class UnresponsiveConnector(aiohttp.BaseConnector):
    """A connector whose connections are never established."""

    async def connect(self, *_args, **_kwargs):
        await asyncio.Event().wait()


@pytest.fixture
def setup(mocker):
    """Return a function to set up an entry with the given fetch result and caches."""
    mocker.patch("custom_components.epex_spot.FETCH_TIMEOUT", 0.05)
    mocker.patch("custom_components.epex_spot.async_track_time_change")
    mocker.patch("custom_components.epex_spot.SourceShell.persistent_notification")
    # The coordinator reports its missing config entry via the frame helper,
    # which only exists on a running Home Assistant instance.
    mocker.patch("homeassistant.helpers.frame.report_usage")

    async def _setup(
        source_name="Energy-Charts.info", fetch=None, cache=None, backup=None
    ):
        api_class = API_REGISTRY[source_name]
        entry = MockConfigEntry(
            domain=DOMAIN,
            data={
                CONF_SOURCE: source_name,
                CONF_MARKET_AREA: sorted(api_class.MARKET_AREAS)[0],
                CONF_TOKEN: "token",
            },
            options={CONF_DURATION: 60, CONF_BACKUP_ENTRY: BACKUP_ID},
        )
        if fetch is not None:
            mocker.patch.object(api_class, "fetch", fetch)

        caches = {
            f"epex_spot.{entry.entry_id}": cache,
            f"epex_spot.{BACKUP_ID}": backup,
        }

        def _store(_hass, _version, key):
            prices = caches[key]
            data = prices and {
                "duration": 60,
                "marketdata": [price.to_dict() for price in prices],
            }
            return MagicMock(
                async_load=AsyncMock(return_value=data), async_save=AsyncMock()
            )

        mocker.patch("custom_components.epex_spot.SourceShell.Store", _store)

        hass = MagicMock(data={})
        hass.config_entries.async_forward_entry_setups = AsyncMock()

        # Use real sessions to test the configured timeout
        sessions = []

        def _create_session(_hass, **kwargs):
            sessions.append(
                aiohttp.ClientSession(connector=UnresponsiveConnector(), **kwargs)
            )
            return sessions[-1]

        mocker.patch(
            "custom_components.epex_spot.async_create_clientsession", _create_session
        )
        try:
            async with asyncio.timeout(2):  # fail instead of blocking the test run
                assert await async_setup_entry(hass, entry)
        finally:
            for session in sessions:
                await session.close()
        return hass.data[DOMAIN][entry.entry_id].source

    return _setup


@pytest.mark.asyncio
@pytest.mark.parametrize("source_name", API_REGISTRY)
async def test_unresponsive_api_leads_to_retry(setup, source_name):
    """An API which never responds must not block the setup."""
    with pytest.raises(ConfigEntryNotReady):
        await setup(source_name)


@pytest.mark.asyncio
async def test_failing_api_leads_to_retry_without_leaking_url(setup):
    """The setup is retried and the reason doesn't contain the URL with the token."""
    error = aiohttp.ClientError("https://example.com?token=secret")
    with pytest.raises(ConfigEntryNotReady) as exc_info:
        await setup(fetch=AsyncMock(side_effect=error))
    assert "secret" not in str(exc_info.value)


@pytest.mark.asyncio
async def test_no_prices_lead_to_retry(setup):
    """The setup is retried if the API responds without any prices."""
    with pytest.raises(ConfigEntryNotReady):
        await setup(fetch=AsyncMock())


@pytest.mark.asyncio
async def test_outdated_cache_leads_to_retry(setup):
    """Yesterday's prices don't count as available prices."""
    yesterday = [
        Marketprice(p.start_time - timedelta(days=1), 0.1, duration=60)
        for p in _prices()
    ]
    with pytest.raises(ConfigEntryNotReady):
        await setup(cache=yesterday)


@pytest.mark.asyncio
async def test_cached_prices_are_used_without_fetch(setup):
    """No request is necessary if the cache contains today's prices."""
    fetch = AsyncMock()
    source = await setup(fetch=fetch, cache=_prices())
    fetch.assert_not_called()
    assert len(source.marketdata) == 24


@pytest.mark.asyncio
async def test_fallback_is_used_after_timeout(setup):
    """The fallback source still takes over if the API doesn't respond."""
    source = await setup(backup=_prices())
    assert source.has_data_today


@pytest.mark.asyncio
async def test_incomplete_prices_do_not_lead_to_retry(setup):
    """Incomplete prices are better than none, so the setup continues."""
    source = await setup(cache=_prices(12))
    assert not source.has_data_today
    assert len(source.marketdata) == 12
