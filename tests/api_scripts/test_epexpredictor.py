"""Tests for the EpexPredictor API client."""

import os
import sys

import aiohttp
import pytest

# Dynamic path fix
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))

from custom_components.epex_spot.const import CONF_SOURCE_EPEXPREDICTOR
from custom_components.epex_spot.EPEXSpot import API_REGISTRY
from custom_components.epex_spot.EPEXSpot.EpexPredictor.const import (
    EPEXPREDICTOR_PUBLIC_URL,
    EPEXPREDICTOR_REGIONS,
)

SAMPLE_API_RESPONSE = {
    "prices": [
        {"startsAt": "2027-01-02T11:00:00Z","total": 11.8885},
        {"startsAt": "2027-01-02T12:00:00Z","total": 11.7982},
        {"startsAt": "2027-01-02T13:00:00Z","total": 13.151},
        {"startsAt": "2027-01-02T14:00:00Z","total": 14.9928},
        {"startsAt": "2027-01-02T15:00:00Z","total": 15.9938},
        {"startsAt": "2027-01-02T16:00:00Z","total": 16.5225},
        {"startsAt": "2027-01-02T17:00:00Z","total": 16.5},
        {"startsAt": "2027-01-02T18:00:00Z","total": 16.454},
        {"startsAt": "2027-01-02T19:00:00Z","total": 15.897},
        {"startsAt": "2027-01-02T20:00:00Z","total": 14.9767},
        {"startsAt": "2027-01-02T21:00:00Z","total": 14.942},
        {"startsAt": "2027-01-02T22:00:00Z","total": 12.9932},
        {"startsAt": "2027-01-02T23:00:00Z","total": 6.3905},
        {"startsAt": "2027-01-03T00:00:00Z","total": 5.6111},
        {"startsAt": "2027-01-03T01:00:00Z","total": 5.5577},
        {"startsAt": "2027-01-03T02:00:00Z","total": 4.8645},
        {"startsAt": "2027-01-03T03:00:00Z","total": 5.0432},
        {"startsAt": "2027-01-03T04:00:00Z","total": 4.5169},
        {"startsAt": "2027-01-03T05:00:00Z","total": 4.5596},
        {"startsAt": "2027-01-03T06:00:00Z","total": 5.4813},
        {"startsAt": "2027-01-03T07:00:00Z","total": 5.5241},
        {"startsAt": "2027-01-03T08:00:00Z","total": 5.3132},
        {"startsAt": "2027-01-03T09:00:00Z","total": 7.0415},
        {"startsAt": "2027-01-03T10:00:00Z","total": 7.1836},
    ],
    "knownUntil": "2026-01-15T06:00:00+00:00",
}


def test_class_attributes():
    """Verify class-level constants."""
    api_class = API_REGISTRY[CONF_SOURCE_EPEXPREDICTOR]
    assert hasattr(api_class, "MARKET_AREAS")
    assert hasattr(api_class, "SUPPORTED_DURATIONS")
    assert api_class.REQUIRES_TOKEN is False
    assert api_class.REQUIRES_SERVER_URL is True
    assert "DE" in api_class.MARKET_AREAS


def test_constructor_validates_region():
    """Constructor should reject invalid market areas."""
    api_class = API_REGISTRY[CONF_SOURCE_EPEXPREDICTOR]
    with pytest.raises(ValueError, match="Unsupported region"):
        api_class(
            market_area="INVALID",
            duration=60,
            session=None,
        )


def test_constructor_validates_duration():
    """Constructor should reject invalid durations."""
    api_class = API_REGISTRY[CONF_SOURCE_EPEXPREDICTOR]
    with pytest.raises(ValueError, match="Unsupported duration"):
        api_class(
            market_area="DE",
            duration=30,
            session=None,
        )


def test_properties():
    """Verify basic properties."""
    api_class = API_REGISTRY[CONF_SOURCE_EPEXPREDICTOR]
    api = api_class(
        market_area="DE",
        duration=60,
        session=None,
    )
    assert api.name == "EpexPredictor"
    assert api.market_area == "DE"
    assert api.duration == 60
    assert api.currency == "EUR"
    assert api.marketdata == []
    assert api.known_until is None


def test_default_server_url():
    """Verify default server URL is used when none provided."""
    api_class = API_REGISTRY[CONF_SOURCE_EPEXPREDICTOR]
    api = api_class(
        market_area="DE",
        duration=60,
        session=None,
    )
    assert api._server_url == EPEXPREDICTOR_PUBLIC_URL


def test_custom_server_url():
    """Verify custom server URL is used."""
    api_class = API_REGISTRY[CONF_SOURCE_EPEXPREDICTOR]
    api = api_class(
        market_area="DE",
        duration=60,
        session=None,
        server_url="https://epexpredictor.example.com",
    )
    assert api._server_url == "https://epexpredictor.example.com"


def test_trailing_slash_stripped():
    """Verify trailing slash is stripped from server URL."""
    api_class = API_REGISTRY[CONF_SOURCE_EPEXPREDICTOR]
    api = api_class(
        market_area="DE",
        duration=60,
        session=None,
        server_url="https://epexpredictor.batzill.com/",
    )
    assert api._server_url == "https://epexpredictor.batzill.com"


def test_regions_tuple():
    """Verify EPEXPREDICTOR_REGIONS contains expected values."""
    assert "DE" in EPEXPREDICTOR_REGIONS
    assert "AT" in EPEXPREDICTOR_REGIONS
    assert "NL" in EPEXPREDICTOR_REGIONS
    assert "SE1" in EPEXPREDICTOR_REGIONS
    assert len(EPEXPREDICTOR_REGIONS) == 13


@pytest.mark.asyncio
async def test_fetch_parses_response(mocker, mock_response):
    """fetch() should populate marketdata and known_until."""
    resp = mock_response(SAMPLE_API_RESPONSE, 200)
    get_mock = mocker.patch("aiohttp.ClientSession.get", return_value=resp)

    async with aiohttp.ClientSession() as session:
        api_class = API_REGISTRY[CONF_SOURCE_EPEXPREDICTOR]
        service = api_class(
            market_area="DE",
            duration=15,
            session=session,
        )
        await service.fetch()

        get_mock.assert_called_once()
        assert service.known_until is not None
        assert len(service.marketdata) == 24

        # Verify the first entry has the expected price
        assert service.marketdata[0].market_price_per_kwh == 0.118885


@pytest.mark.asyncio
async def test_fetch_hourly_duration_sends_hourly_param(mocker, mock_response):
    """fetch() with duration=60 sends hourly=true; server returns data directly."""
    resp = mock_response(SAMPLE_API_RESPONSE, 200)
    get_mock = mocker.patch("aiohttp.ClientSession.get", return_value=resp)

    async with aiohttp.ClientSession() as session:
        api_class = API_REGISTRY[CONF_SOURCE_EPEXPREDICTOR]
        service = api_class(
            market_area="DE",
            duration=60,
            session=session,
        )
        await service.fetch()

        assert service.known_until is not None

        # Server returns hourly data when hourly=true; no client-side averaging
        assert len(service.marketdata) == 24

        # Verify hourly=true was sent
        called_url, called_kwargs = get_mock.call_args
        params = called_kwargs["params"]
        assert params["hourly"] == "true"


@pytest.mark.asyncio
async def test_fetch_sends_correct_params(mocker, mock_response):
    """Verify the HTTP request sends base price params (surcharge=0, tax=0)."""
    resp = mock_response(SAMPLE_API_RESPONSE, 200)
    get_mock = mocker.patch("aiohttp.ClientSession.get", return_value=resp)

    async with aiohttp.ClientSession() as session:
        api_class = API_REGISTRY[CONF_SOURCE_EPEXPREDICTOR]
        service = api_class(
            market_area="NL",
            duration=15,
            session=session,
            server_url="https://epexpredictor.batzill.com",
        )
        await service.fetch()

        called_url, called_kwargs = get_mock.call_args
        assert called_url[0] == "https://epexpredictor.batzill.com/prices"
        assert "params" in called_kwargs
        params = called_kwargs["params"]
        assert params["region"] == "NL"
        assert params["surcharge"] == 0.0
        assert params["taxPercent"] == 0.0
        assert params["unit"] == "CT_PER_KWH"
        assert params["hours"] == 120
        assert params["hourly"] == "false"
