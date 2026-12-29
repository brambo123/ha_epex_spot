"""Tests for responses without any usable prices.

Regardless of what the API returns, the known prices and the cache must be kept.
"""
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest
import time_machine
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.epex_spot import EpexSpotDataUpdateCoordinator, async_setup_entry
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
from custom_components.epex_spot.SourceShell import SourceShell

NOW = "2026-11-03 13:50:00 +0100"
OWN_ID = "own"
BACKUP_ID = "backup"

# Responses which are invalid for every source
INVALID = {
    "null": None,
    "empty object": {},
    "empty list": [],
    "empty string": "",
    "text": "Service unavailable",
    "number": 0,
    "boolean": False,
    "list of null": [None],
    "error object": {"error": "Internal error", "data": None},
}

# Well-formed responses without any prices
NO_PRICES = {
    "Awattar": {"data": []},
    "SMARD.de": {"timestamps": [1793660400000], "series": [[1793660400000, None]]},
    "smartENERGY.at": {"interval": 15, "unit": "ct/kWh", "data": []},
    "Tibber": {
        "data": {
            "viewer": {
                "homes": [
                    {
                        "currentSubscription": {
                            "priceInfo": {"today": [], "tomorrow": []}
                        }
                    }
                ]
            }
        }
    },
    "Energyforecast.de": {"forecast": {"data": []}},
    "ENTSO-E-Transparency": (
        '<Publication_MarketDocument xmlns="urn:iec62325.351:tc57wg16:451-3:'
        'publicationdocument:7:3"/>'
    ),
    "Energy-Charts.info": {"unix_seconds": [1793660400, 1793664000], "price": [None, None]},
    "Nord Pool": {"multiIndexEntries": []},
    "Hofer Gruenstrom": {"data": []},
    "EnergyZero": {"base": []},
    "Jeroen.nl": [],
}

RESPONSES = [
    pytest.param(source, data, id=f"{source}-{name}")
    for source in API_REGISTRY
    for name, data in {**INVALID, "no prices": NO_PRICES[source]}.items()
]


def _prices(price, day_offset=0):
    """Build 24 hourly prices for today or another day."""
    start = dt_util.start_of_local_day() + timedelta(days=day_offset)
    return [
        Marketprice(start + timedelta(hours=hour), price, duration=60)
        for hour in range(24)
    ]


def _cache(prices):
    return {"duration": 60, "marketdata": [price.to_dict() for price in prices]}


def _session(data=None, error=None):
    """Return a session which responds to every request with the given data."""
    response = MagicMock(status=200)
    response.json = AsyncMock(return_value=data)
    response.text = AsyncMock(return_value=data)
    request = MagicMock()
    request.__aenter__ = AsyncMock(return_value=response, side_effect=error)
    request.__aexit__ = AsyncMock(return_value=False)
    return MagicMock(get=MagicMock(return_value=request), post=MagicMock(return_value=request))


def _entry(source_name):
    return MockConfigEntry(
        domain=DOMAIN,
        entry_id=OWN_ID,
        data={
            CONF_SOURCE: source_name,
            CONF_MARKET_AREA: min(API_REGISTRY[source_name].MARKET_AREAS),
            CONF_TOKEN: "token",
        },
        options={CONF_DURATION: 60, CONF_BACKUP_ENTRY: BACKUP_ID},
    )


@pytest.fixture
def storage(mocker):
    """Replace the storage of Home Assistant with a dict."""
    data = {}

    class FakeStore:
        def __init__(self, _hass, _version, key):
            self._key = key.removeprefix("epex_spot.")

        async def async_load(self):
            return data.get(self._key)

        async def async_save(self, value):
            data[self._key] = value

    mocker.patch("custom_components.epex_spot.SourceShell.Store", FakeStore)
    mocker.patch("custom_components.epex_spot.SourceShell.persistent_notification")
    mocker.patch("custom_components.epex_spot.async_track_time_change")
    mocker.patch("custom_components.epex_spot.asyncio.sleep", AsyncMock())
    # The coordinator reports its missing config entry via the frame helper,
    # which only exists on a running Home Assistant instance.
    mocker.patch("homeassistant.helpers.frame.report_usage")
    return data


async def _hourly_fetch(storage, source_name, session):
    """Fetch with today's prices already known, return the source and coordinator."""
    storage[OWN_ID] = _cache(_prices(0.1))
    source = SourceShell(MagicMock(), _entry(source_name), session)
    await source.async_load_cache()
    assert source.has_data_today

    coordinator = EpexSpotDataUpdateCoordinator(MagicMock(), source=source)
    await coordinator.fetch_source()
    return source, coordinator


async def _setup(mocker, source_name, session):
    """Set up an entry and return its source."""
    mocker.patch(
        "homeassistant.helpers.aiohttp_client._async_create_clientsession",
        return_value=session,
    )
    hass = MagicMock(data={})
    hass.config_entries.async_forward_entry_setups = AsyncMock()
    assert await async_setup_entry(hass, _entry(source_name))
    return hass.data[DOMAIN][OWN_ID].source


def _assert_known_prices_kept(storage, source):
    assert [p.to_dict() for p in source.marketdata] == _cache(_prices(0.1))["marketdata"]
    assert storage[OWN_ID] == _cache(_prices(0.1))


@pytest.mark.asyncio
@pytest.mark.parametrize(("source_name", "data"), RESPONSES)
@time_machine.travel(NOW)
async def test_hourly_fetch_keeps_prices_and_cache(storage, source_name, data):
    """An invalid response changes neither the known prices nor the cache."""
    source, _ = await _hourly_fetch(storage, source_name, _session(data))
    _assert_known_prices_kept(storage, source)


@pytest.mark.asyncio
@pytest.mark.parametrize("source_name", API_REGISTRY)
@pytest.mark.parametrize("error", [aiohttp.ClientError, TimeoutError, ValueError])
@time_machine.travel(NOW)
async def test_failed_request_keeps_prices_and_cache(storage, source_name, error):
    """A failed request changes neither the known prices nor the cache."""
    source, _ = await _hourly_fetch(storage, source_name, _session(error=error("test")))
    _assert_known_prices_kept(storage, source)


@pytest.mark.asyncio
@time_machine.travel(NOW)
async def test_outdated_prices_do_not_replace_known_prices(mocker, storage):
    """A response with yesterday's prices only is as useless as an empty one."""

    async def fetch(self):
        self._marketdata = _prices(0.2, day_offset=-1)

    mocker.patch.object(API_REGISTRY["Energy-Charts.info"], "fetch", fetch)
    source, coordinator = await _hourly_fetch(storage, "Energy-Charts.info", _session())
    _assert_known_prices_kept(storage, source)
    assert coordinator._error_count == 1


@pytest.mark.asyncio
@time_machine.travel(NOW)
async def test_error_while_processing_prices_keeps_known_prices(mocker, storage):
    """Prices which were already replaced are restored if the fetch fails later."""

    async def fetch(self):
        self._marketdata = _prices(0.2)
        raise KeyError("test")

    mocker.patch.object(API_REGISTRY["smartENERGY.at"], "fetch", fetch)
    source, _ = await _hourly_fetch(storage, "smartENERGY.at", _session())
    _assert_known_prices_kept(storage, source)


@pytest.mark.asyncio
@time_machine.travel(NOW)
async def test_valid_response_replaces_prices_and_cache(storage):
    """Valid prices are still used and cached."""
    start = int(dt_util.start_of_local_day().timestamp())
    data = {
        "unix_seconds": [start + hour * 3600 for hour in range(24)],
        "price": [200] * 24,
    }
    source, coordinator = await _hourly_fetch(storage, "Energy-Charts.info", _session(data))
    assert coordinator._error_count == 0
    assert [p.market_price_per_kwh for p in source.marketdata] == [0.2] * 24
    assert [p["price"] for p in storage[OWN_ID]["marketdata"]] == [0.2] * 24


@pytest.mark.asyncio
@pytest.mark.parametrize(("source_name", "data"), RESPONSES)
@time_machine.travel(NOW)
async def test_setup_uses_fallback_and_keeps_cache(mocker, storage, source_name, data):
    """The setup uses the fallback source and doesn't touch the own cache."""
    yesterday = _cache(_prices(0.1, day_offset=-1))
    storage[OWN_ID] = yesterday
    storage[BACKUP_ID] = _cache(_prices(0.3))

    source = await _setup(mocker, source_name, _session(data))

    assert source.marketdata_now.market_price_per_kwh == 0.3
    assert storage[OWN_ID] == yesterday
