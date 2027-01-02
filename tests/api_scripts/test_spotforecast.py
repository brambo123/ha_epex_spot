import os
import sys

import aiohttp
import pytest
import time_machine
from homeassistant.util import dt as dt_util

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))

from custom_components.epex_spot.const import CONF_SOURCE_SPOTFORECAST
from custom_components.epex_spot.EPEXSpot import API_REGISTRY


def _point(start, value, origin):
    return {"start": start, "value": value, "origin": origin}


def _service(session, duration=60):
    return API_REGISTRY[CONF_SOURCE_SPOTFORECAST](
        market_area="NL", token="demo", duration=duration, session=session
    )


def _mock_api(mocker, mock_response, prices, forecast, forecast_status=200):
    def get(url, **_kwargs):
        if url.endswith("/v1/prices"):
            return mock_response({"points": prices})
        return mock_response({"points": forecast}, forecast_status)

    return mocker.patch("aiohttp.ClientSession.get", side_effect=get)


@pytest.mark.asyncio
@pytest.mark.parametrize("duration, resolution", [(15, "PT15M"), (60, "PT60M")])
@time_machine.travel("2026-07-05 12:20:00 +0000")
async def test_spotforecast_api_mock(mocker, mock_response, duration, resolution):
    """Settled prices since midnight, then the forecast, each marked for what it is."""
    get_mock = _mock_api(
        mocker,
        mock_response,
        prices=[
            _point("2026-07-04T22:00:00Z", 0.05, "market"),
            _point("2026-07-05T12:00:00Z", 0.1234567, "market"),
        ],
        forecast=[
            _point("2026-07-04T22:00:00Z", 0.0654, "forecast"),
            _point("2026-07-05T12:00:00Z", 0.1234567, "market"),
            _point("2026-07-06T22:00:00Z", -0.01, "forecast"),
        ],
    )

    async with aiohttp.ClientSession() as session:
        service = _service(session, duration)
        await service.fetch()

    assert [(e.market_price_per_kwh, e.is_forecast) for e in service.marketdata] == [
        (0.05, False),
        (0.123457, False),
        (-0.01, True),
    ]
    assert {e.duration for e in service.marketdata} == {duration}

    calls = {call.args[0].rsplit("/", 1)[-1]: call.kwargs for call in get_mock.call_args_list}
    # Midnight in Amsterdam, not in UTC
    assert calls["prices"]["params"]["from"] == "2026-07-04T22:00:00Z"
    assert "headers" not in calls["prices"]
    assert calls["forecast"]["headers"] == {"Authorization": "Bearer demo"}
    for call in calls.values():
        assert call["params"]["zone"] == "NL"
        assert call["params"]["unit"] == "EUR/kWh"
        assert call["params"]["resolution"] == resolution


@pytest.mark.asyncio
@time_machine.travel("2026-07-05 12:20:00 +0000")
async def test_spotforecast_replaces_the_old_forecast(mocker, mock_response):
    """A new run replaces the previous one, and a settled price replaces its forecast."""
    old = [
        _point("2026-07-06T10:00:00Z", 0.20, "forecast"),
        _point("2026-07-06T11:00:00Z", 0.21, "forecast"),
        _point("2026-07-07T10:00:00Z", 0.22, "forecast"),
    ]
    new = [
        _point("2026-07-06T10:00:00Z", 0.30, "market"),
        _point("2026-07-07T10:00:00Z", 0.32, "forecast"),
    ]
    settled = [_point("2026-07-05T08:00:00Z", 0.10, "market")]

    async with aiohttp.ClientSession() as session:
        service = _service(session)
        _mock_api(mocker, mock_response, settled, old)
        await service.fetch()
        _mock_api(mocker, mock_response, settled, new)
        await service.fetch()

    assert [(e.start_time.day, e.market_price_per_kwh, e.is_forecast) for e in service.marketdata] == [
        (5, 0.10, False),
        (6, 0.30, False),
        (7, 0.32, True),
    ]


@pytest.mark.asyncio
@time_machine.travel("2026-07-05 12:20:00 +0000")
async def test_spotforecast_keeps_known_prices(mocker, mock_response):
    """Prices already settled stay when a later response no longer has them."""
    first = _point("2026-07-05T12:00:00Z", 0.10, "market")
    second = _point("2026-07-05T13:00:00Z", 0.11, "market")

    async with aiohttp.ClientSession() as session:
        service = _service(session)
        _mock_api(mocker, mock_response, [], [first, second])
        await service.fetch()
        _mock_api(mocker, mock_response, [], [second])
        await service.fetch()

    assert [e.market_price_per_kwh for e in service.marketdata] == [0.10, 0.11]


@pytest.mark.asyncio
@time_machine.travel("2026-07-05 12:20:00 +0000")
async def test_spotforecast_rejected_token_raises(mocker, mock_response):
    """The config flow relies on this to refuse a wrong token, and old data must survive."""
    async with aiohttp.ClientSession() as session:
        service = _service(session)
        point = _point("2026-07-05T12:00:00Z", 0.1, "market")
        _mock_api(mocker, mock_response, [point], [point])
        await service.fetch()

        _mock_api(mocker, mock_response, [point], {}, forecast_status=401)
        with pytest.raises(aiohttp.ClientResponseError):
            await service.fetch()

    assert len(service.marketdata) == 1
    assert service.marketdata[0].start_time == dt_util.parse_datetime("2026-07-05T12:00:00+00:00")
