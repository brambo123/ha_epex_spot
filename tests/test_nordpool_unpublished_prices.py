"""Tests for Nord Pool if the prices for one of the days aren't available."""
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest
import time_machine

from custom_components.epex_spot.EPEXSpot.Nordpool import Nordpool

# Recorded responses for AT, for a day with and a day without published prices
PUBLISHED = json.loads(
    (Path(__file__).parent / "fixtures" / "nordpool.json").read_text()
)
UNPUBLISHED = {
    "deliveryDateCET": "2026-12-30",
    "version": 0,
    "updatedAt": "2026-12-29T09:04:35.7903935Z",
    "market": "DayAhead",
    "indexNames": ["AT"],
    "currency": "EUR",
    "resolutionInMinutes": 60,
    "areaStates": [],
    "multiIndexEntries": [],
}
# Not recorded, derived from the published prices
PRELIMINARY = PUBLISHED | {"areaStates": [{"state": "Preliminary", "areas": ["AT"]}]}

FAILURES = [
    pytest.param(PRELIMINARY, id="preliminary"),
    pytest.param(None, id="null"),
    pytest.param({"currency": "EUR", "areaStates": [{}]}, id="invalid"),
    pytest.param(aiohttp.ClientError("test"), id="request error"),
    pytest.param(TimeoutError("test"), id="timeout"),
]


def _nordpool(*responses):
    """Return the source with the responses for today and tomorrow."""
    requests = []
    for data in responses:
        response = MagicMock(json=AsyncMock(return_value=data))
        error = data if isinstance(data, Exception) else None
        request = MagicMock()
        request.__aenter__ = AsyncMock(return_value=response, side_effect=error)
        request.__aexit__ = AsyncMock(return_value=False)
        requests.append(request)
    return Nordpool("AT", 60, MagicMock(get=MagicMock(side_effect=requests)))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tomorrow", [pytest.param(UNPUBLISHED, id="unpublished"), *FAILURES]
)
@time_machine.travel("2026-12-29 10:00:00 +0100")
async def test_today_is_kept_without_tomorrow(tomorrow):
    """Today's prices are used, even if tomorrow's prices aren't available."""
    source = _nordpool(PUBLISHED, tomorrow)
    await source.fetch()
    assert len(source.marketdata) == 24
    assert source.marketdata[0].start_time.isoformat() == "2026-12-28T23:00:00+00:00"
    assert source.marketdata[0].market_price_per_kwh == 0.04668


@pytest.mark.asyncio
@time_machine.travel("2026-12-29 10:00:00 +0100")
async def test_unpublished_prices_are_not_logged_as_error(caplog):
    """It's normal that tomorrow's prices are missing until about 13:00."""
    await _nordpool(PUBLISHED, UNPUBLISHED).fetch()
    assert not caplog.records


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("today", "error"),
    [
        pytest.param(UNPUBLISHED, ValueError, id="unpublished"),
        pytest.param(PRELIMINARY, ValueError, id="preliminary"),
        pytest.param(aiohttp.ClientError("test"), aiohttp.ClientError, id="request error"),
        pytest.param(TimeoutError("test"), TimeoutError, id="timeout"),
    ],
)
@time_machine.travel("2026-12-29 10:00:00 +0100")
async def test_error_for_today_is_raised_and_keeps_prices(today, error):
    """The caller needs the error to use the fallback source."""
    source = _nordpool(today, PUBLISHED)
    source._marketdata = known = [MagicMock()]
    with pytest.raises(error):
        await source.fetch()
    assert source.marketdata is known
