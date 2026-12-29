import os
import sys
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest
import time_machine
from homeassistant.util import dt as dt_util

# Dynamic path fix
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))

from custom_components.epex_spot.const import CONF_SOURCE_ENERGYCHARTS
from custom_components.epex_spot.EPEXSpot import API_REGISTRY


@pytest.mark.asyncio
@time_machine.travel("2026-07-05 12:00:00 +0000")  # Freeze time to July 5, 2026
async def test_energycharts_api_mock(mocker, mock_response):
    """Test the EnergyCharts API with a mocked response and date validations."""
    
    # 1. Prepare simulated Energy-Charts array structure
    mock_data = {
        "unix_seconds": [1783256400, 1783257300, 1783258200, 1783259100, 1783260000],
        "price": [50.5, 62.1, 40.8, 50.6, 65.3]
    }
    
    resp = mock_response(mock_data, 200)
    get_mock = mocker.patch("aiohttp.ClientSession.get", return_value=resp)

    # Test matrix for supported market areas and durations
    test_matrix = {"FR": 15, "NL": 60}
    
    for area, duration in test_matrix.items():
        async with aiohttp.ClientSession() as session:
            api_class = API_REGISTRY[CONF_SOURCE_ENERGYCHARTS]
            service = api_class(
                market_area=area, duration=duration, session=session
            )
            
            # Execute the fetch logic
            await service.fetch()
            
            # Verify aiohttp was triggered
            get_mock.assert_called_once()
            
            # Extract and validate call arguments
            called_url, called_kwargs = get_mock.call_args
            
            # Validate Base URL
            assert called_url[0] == "https://api.energy-charts.info/price"
            
            # Validate Query Parameters
            assert "params" in called_kwargs
            params = called_kwargs["params"]
            assert params["bzn"] == area
            
            # Due to time_machine, date.today() should match exactly
            assert params["start"] == "2026-07-05"
            assert params["end"] == "2026-07-06"
            
            # Validate market data processing
            assert service.marketdata is not None
            assert len(service.marketdata) > 0
            
            # Validate specific processing (e.g. average calculation for 60m duration)
            if duration == 60:
                assert len(service.marketdata) == 2
                # (15 min intervals averaged into 1 hour interval)
                expected_avg = (50.5 + 62.1 + 40.8 + 50.6) / 4.0 / 1000.0
                assert service.marketdata[0].market_price_per_kwh == pytest.approx(expected_avg, rel=1e-5)
            else:
                assert len(service.marketdata) == 5
                assert service.marketdata[0].market_price_per_kwh == 50.5 / 1000.0
            
            # Reset mock counter for the next iteration
            get_mock.reset_mock()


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
    source = API_REGISTRY[CONF_SOURCE_ENERGYCHARTS]("CH", duration, session)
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
