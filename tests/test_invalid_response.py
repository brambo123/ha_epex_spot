"""Tests for responses without any usable prices.

Regardless of what the API returns, the known prices and the cache must be kept.
"""
import json
from datetime import timedelta
from pathlib import Path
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

FIXTURES = Path(__file__).parent / "fixtures"
NOW = "2026-12-29 13:50:00 +0100"  # The responses in the fixtures were recorded that day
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

# Recorded responses (status and body) for a day without prices or a missing token
RECORDED = {
    "Awattar": (200, {"object": "list", "data": [], "url": "/at/v1/marketdata"}),
    "ENTSO-E-Transparency": (401, (FIXTURES / "entsoe_no_token.xml").read_text()),
    "Nord Pool": (
        200,
        {
            "deliveryDateCET": "2027-01-15",
            "version": 0,
            "updatedAt": "2026-12-29T08:16:05.6414494Z",
            "market": "DayAhead",
            "indexNames": ["AT"],
            "currency": "EUR",
            "resolutionInMinutes": 60,
            "areaStates": [],
            "multiIndexEntries": [],
        },
    ),
    "Hofer Gruenstrom": (204, ""),
    "EnergyZero": (
        404,
        {"code": 5, "message": "no prices found for the given date", "details": []},
    ),
}

# Responses without any prices, derived from the format expected by the sources, as no
# such response could be recorded
DERIVED = {
    "SMARD.de": {"timestamps": [1798412400000], "series": [[1798412400000, None]]},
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
    "Energy-Charts.info": {
        "unix_seconds": [1798498800, 1798502400],
        "price": [None, None],
    },
    "Jeroen.nl": [],
}

RESPONSES = [
    pytest.param(source, 200, data, id=f"{source}-{name}")
    for source in API_REGISTRY
    for name, data in INVALID.items()
]
RESPONSES += [
    pytest.param(source, 200, data, id=f"{source}-no prices")
    for source, data in DERIVED.items()
]
RESPONSES += [
    pytest.param(source, status, data, id=f"{source}-recorded")
    for source, (status, data) in RECORDED.items()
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


def _load(fixture):
    """Load a recorded response with prices."""
    text = (FIXTURES / fixture).read_text()
    return 200, json.loads(text) if fixture.endswith(".json") else text


def _response(status, data):
    response = MagicMock(status=status)
    response.json = AsyncMock(return_value=data)
    response.text = AsyncMock(return_value=data)
    if status >= 400:
        response.raise_for_status.side_effect = aiohttp.ClientResponseError(
            MagicMock(), (), status=status
        )
    return response


def _session(*responses, error=None):
    """Return a session with the given responses, the last one is repeated."""
    remaining = [_response(*response) for response in responses]

    def _request(*_args, **_kwargs):
        request = MagicMock()
        request.__aexit__ = AsyncMock(return_value=False)
        if error is not None:
            request.__aenter__ = AsyncMock(side_effect=error)
        else:
            response = remaining.pop(0) if len(remaining) > 1 else remaining[0]
            request.__aenter__ = AsyncMock(return_value=response)
        return request

    return MagicMock(get=_request, post=_request)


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
@pytest.mark.parametrize(("source_name", "status", "data"), RESPONSES)
@time_machine.travel(NOW)
async def test_hourly_fetch_keeps_prices_and_cache(storage, source_name, status, data):
    """An invalid response changes neither the known prices nor the cache."""
    source, _ = await _hourly_fetch(storage, source_name, _session((status, data)))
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


# Nord Pool is missing, as it can't handle the recorded response for a day whose prices
# aren't published yet.
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("source_name", "fixtures", "price"),
    [
        ("Awattar", ["awattar.json"], 0.06275),
        ("SMARD.de", ["smard_index.json", "smard_data.json"], 0.04183),
        ("smartENERGY.at", ["smartenergy.json"], 0.06275),
        ("Hofer Gruenstrom", ["hofer_gruenstrom.json", None], 0.06275),
        ("EnergyZero", ["energyzero.json"], 0.0805025),
        ("ENTSO-E-Transparency", ["entsoe.xml"], 0.08789),
    ],
)
@time_machine.travel(NOW)
async def test_recorded_prices_replace_known_prices(
    storage, source_name, fixtures, price
):
    """Valid prices are still used and cached."""
    responses = [_load(fixture) if fixture else (204, "") for fixture in fixtures]
    source, coordinator = await _hourly_fetch(
        storage, source_name, _session(*responses)
    )

    assert coordinator._error_count == 0
    assert source.has_data_today
    assert source.marketdata_now.market_price_per_kwh == pytest.approx(price, abs=1e-6)
    cached = {p["start_time"]: p["price"] for p in storage[OWN_ID]["marketdata"]}
    now = source.marketdata_now.to_dict()
    assert cached[now["start_time"]] == now["price"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("source_name", "status", "data"), RESPONSES)
@time_machine.travel(NOW)
async def test_setup_uses_fallback_and_keeps_cache(
    mocker, storage, source_name, status, data
):
    """The setup uses the fallback source and doesn't touch the own cache."""
    yesterday = _cache(_prices(0.1, day_offset=-1))
    storage[OWN_ID] = yesterday
    storage[BACKUP_ID] = _cache(_prices(0.3))

    source = await _setup(mocker, source_name, _session((status, data)))

    assert source.marketdata_now.market_price_per_kwh == 0.3
    assert storage[OWN_ID] == yesterday
