"""Tests for Energy-Charts prices of exactly 0."""
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
import time_machine
from homeassistant.util import dt as dt_util

from custom_components.epex_spot.EPEXSpot.EnergyCharts import EnergyCharts


async def _fetch(duration, changed_prices):
    """Fetch quarter-hourly prices for today, 40 €/MWh except for the changed ones."""
    start = int(dt_util.start_of_local_day().timestamp())
    prices = [40.0] * 96
    for index, price in changed_prices.items():
        prices[index] = price
    data = {
        "unix_seconds": [start + index * 900 for index in range(96)],
        "price": prices,
    }
    response = MagicMock(json=AsyncMock(return_value=data))
    session = MagicMock()
    session.get.return_value.__aenter__ = AsyncMock(return_value=response)
    source = EnergyCharts("CH", duration, session)
    await source.fetch()
    return source.marketdata


@pytest.mark.asyncio
@pytest.mark.parametrize("zero", [0, 0.0, -0.0])
@pytest.mark.parametrize(
    ("duration", "index", "price"),
    [
        pytest.param(15, 12, 0, id="15 minutes"),
        pytest.param(60, 3, 0.03, id="60 minutes"),
    ],
)
@time_machine.travel("2026-12-29 10:00:00 +0100")
async def test_zero_price_is_kept(duration, index, price, zero):
    """A price of 0 is valid and must not shift the following hours."""
    marketdata = await _fetch(duration, {12: zero})  # 03:00 - 03:15

    start = dt_util.start_of_local_day()
    assert [p.start_time for p in marketdata] == [
        start + timedelta(minutes=i * duration) for i in range(24 * 60 // duration)
    ]
    assert marketdata[index].market_price_per_kwh == price
    assert {p.market_price_per_kwh for p in marketdata} == {0.04, price}


@pytest.mark.asyncio
@pytest.mark.parametrize("duration", [15, 60])
@time_machine.travel("2026-12-29 10:00:00 +0100")
async def test_only_zero_prices(duration):
    """A whole day with prices of 0 is valid, too."""
    marketdata = await _fetch(duration, dict.fromkeys(range(96), 0))
    assert [p.market_price_per_kwh for p in marketdata] == [0] * (24 * 60 // duration)


@pytest.mark.asyncio
@time_machine.travel("2026-12-29 10:00:00 +0100")
async def test_missing_price_is_still_skipped():
    """A missing price isn't a price of 0."""
    marketdata = await _fetch(15, {12: None})
    assert len(marketdata) == 95
    assert {p.market_price_per_kwh for p in marketdata} == {0.04}
