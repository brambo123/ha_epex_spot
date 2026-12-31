import os
import sys
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest
import time_machine

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))

from custom_components.epex_spot.const import CONF_SOURCE_NORDPOOL
from custom_components.epex_spot.EPEXSpot import API_REGISTRY


@pytest.mark.asyncio
@time_machine.travel("2026-07-05 12:00:00 +0000")
async def test_nordpool_api_mock(mocker, mock_response):
    """Test Nordpool DayAhead API with sequential calls for today and tomorrow."""
    
    durations = [15, 60]

    for duration in durations:
        mock_data_today = {
            "multiIndexEntries": [
                {
                    "deliveryStart": "2026-07-05T12:00:00Z",
                    "deliveryEnd": "2026-07-05T13:00:00Z",
                    "entryPerArea": {
                        "NL": 85.50
                    }
                }
            ]
        }
        
        mock_data_tomorrow = {
            "multiIndexEntries": [
                {
                    "deliveryStart": "2026-07-06T12:00:00Z",
                    "deliveryEnd": "2026-07-06T13:00:00Z",
                    "entryPerArea": {
                        "NL": 92.10
                    }
                }
            ]
        }
        
        resp_today = mock_response(mock_data_today, 200)
        resp_tomorrow = mock_response(mock_data_tomorrow, 200)
        
        get_mock = mocker.patch("aiohttp.ClientSession.get", side_effect=[resp_today, resp_tomorrow])

        async with aiohttp.ClientSession() as session:
            api_class = API_REGISTRY[CONF_SOURCE_NORDPOOL]
            service = api_class(
                market_area="NL",
                duration=duration,
                session=session
            )
            
            await service.fetch()
            
            # Nordpool requests today & tomorrow sequentially
            assert get_mock.call_count == 2
            
            # Validate query parameters of the first call (Today)
            call_today_args, call_today_kwargs = get_mock.call_args_list[0]
            assert call_today_args[0] == "https://dataportal-api.nordpoolgroup.com/api/DayAheadPriceIndices"
            
            params_today = call_today_kwargs["params"]
            assert params_today["date"] == "2026-07-05"
            assert params_today["indexNames"] == "NL"
            assert params_today["resolutionInMinutes"] == duration
            
            # Validate query parameters of the second call (Tomorrow)
            _, call_tomorrow_kwargs = get_mock.call_args_list[1]
            assert call_tomorrow_kwargs["params"]["date"] == "2026-07-06"
            
            # Validate combined market data entries
            assert len(service.marketdata) == 2
            assert service.marketdata[0].market_price_per_kwh == 0.08550
            assert service.marketdata[1].market_price_per_kwh == 0.09210
            
            get_mock.reset_mock()


# Recorded responses for AT, shortened to two hours
PUBLISHED = {
    "deliveryDateCET": "2026-12-29",
    "version": 2,
    "updatedAt": "2026-12-28T12:01:51.4454339Z",
    "market": "DayAhead",
    "indexNames": ["AT"],
    "currency": "EUR",
    "resolutionInMinutes": 60,
    "areaStates": [{"state": "Final", "areas": ["AT"]}],
    "multiIndexEntries": [
        {
            "deliveryStart": "2026-12-28T23:00:00Z",
            "deliveryEnd": "2026-12-29T00:00:00Z",
            "entryPerArea": {"AT": 46.68},
        },
        {
            "deliveryStart": "2026-12-29T00:00:00Z",
            "deliveryEnd": "2026-12-29T01:00:00Z",
            "entryPerArea": {"AT": 36.26},
        },
    ],
}
# Recorded before the prices were published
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
    session = MagicMock(get=MagicMock(side_effect=requests))
    return API_REGISTRY[CONF_SOURCE_NORDPOOL]("AT", 60, session)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tomorrow", [pytest.param(UNPUBLISHED, id="unpublished"), *FAILURES]
)
@time_machine.travel("2026-12-29 10:00:00 +0100")
async def test_today_is_kept_without_tomorrow(tomorrow):
    """Today's prices are used, even if tomorrow's prices aren't available."""
    source = _nordpool(PUBLISHED, tomorrow)
    await source.fetch()
    assert len(source.marketdata) == 2
    assert source.marketdata[0].start_time.isoformat() == "2026-12-28T23:00:00+00:00"
    assert source.marketdata[0].market_price_per_kwh == 0.04668


@pytest.mark.asyncio
@time_machine.travel("2026-12-29 10:00:00 +0100")
async def test_unpublished_prices_are_not_logged_as_error(caplog):
    """It's normal that tomorrow's prices are missing until about 13:00."""
    await _nordpool(PUBLISHED, UNPUBLISHED).fetch()
    assert not caplog.records


@pytest.mark.asyncio
@pytest.mark.parametrize("today", [pytest.param(UNPUBLISHED, id="unpublished"), *FAILURES])
@time_machine.travel("2026-12-29 14:00:00 +0100")
async def test_tomorrow_is_used_without_today(today):
    """Tomorrow's prices are used, even if today's prices aren't available."""
    source = _nordpool(today, PUBLISHED)
    await source.fetch()
    assert len(source.marketdata) == 2


@pytest.mark.asyncio
@time_machine.travel("2026-12-29 14:00:00 +0100")
async def test_error_without_any_prices():
    """Known prices are kept and the caller is informed if both days fail."""
    source = _nordpool(TimeoutError("test"), UNPUBLISHED)
    source._marketdata = known = [MagicMock()]
    with pytest.raises(ValueError, match="no prices"):
        await source.fetch()
    assert source.marketdata is known
