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
        {"startsAt": "2026-01-15T00:00:00+00:00", "total": 0.085},
        {"startsAt": "2026-01-15T01:00:00+00:00", "total": 0.075},
        {"startsAt": "2026-01-15T02:00:00+00:00", "total": 0.065},
        {"startsAt": "2026-01-15T03:00:00+00:00", "total": 0.055},
        {"startsAt": "2026-01-15T04:00:00+00:00", "total": 0.045},
        {"startsAt": "2026-01-15T05:00:00+00:00", "total": 0.055},
        {"startsAt": "2026-01-15T06:00:00+00:00", "total": 0.075},
        {"startsAt": "2026-01-15T07:00:00+00:00", "total": 0.095},
        {"startsAt": "2026-01-15T08:00:00+00:00", "total": 0.125},
        {"startsAt": "2026-01-15T09:00:00+00:00", "total": 0.145},
        {"startsAt": "2026-01-15T10:00:00+00:00", "total": 0.155},
        {"startsAt": "2026-01-15T11:00:00+00:00", "total": 0.145},
        {"startsAt": "2026-01-15T12:00:00+00:00", "total": 0.135},
        {"startsAt": "2026-01-15T13:00:00+00:00", "total": 0.125},
        {"startsAt": "2026-01-15T14:00:00+00:00", "total": 0.115},
        {"startsAt": "2026-01-15T15:00:00+00:00", "total": 0.105},
        {"startsAt": "2026-01-15T16:00:00+00:00", "total": 0.095},
        {"startsAt": "2026-01-15T17:00:00+00:00", "total": 0.085},
        {"startsAt": "2026-01-15T18:00:00+00:00", "total": 0.075},
        {"startsAt": "2026-01-15T19:00:00+00:00", "total": 0.065},
        {"startsAt": "2026-01-15T20:00:00+00:00", "total": 0.055},
        {"startsAt": "2026-01-15T21:00:00+00:00", "total": 0.045},
        {"startsAt": "2026-01-15T22:00:00+00:00", "total": 0.035},
        {"startsAt": "2026-01-15T23:00:00+00:00", "total": 0.025},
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
        assert service.marketdata[0].market_price_per_kwh == 0.085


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
        assert params["unit"] == "EUR_PER_KWH"
        assert params["hours"] == 120
        assert params["hourly"] == "false"
