"""Tests for the setup with an unresponsive or failing API."""
import asyncio
from datetime import datetime, time
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.epex_spot import async_setup_entry
from custom_components.epex_spot.common import Marketprice
from custom_components.epex_spot.config_flow import _async_validate_token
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
TOKEN_SOURCES = [name for name, api in API_REGISTRY.items() if api.REQUIRES_TOKEN]


def _prices():
    """Build hourly prices for today."""
    today = dt_util.now().date()
    return [
        Marketprice(
            datetime.combine(today, time(hour), tzinfo=dt_util.DEFAULT_TIME_ZONE),
            0.1,
            duration=60,
        )
        for hour in range(24)
    ]


class UnresponsiveConnector(aiohttp.BaseConnector):
    """A connector whose connections are never established."""

    async def connect(self, *_args, **_kwargs):
        await asyncio.Event().wait()


@pytest.fixture
def setup(mocker):
    """Return a function to set up an entry with the given fetch result and caches.

    It returns the source and the scheduled retry, which is None if there isn't any.
    """
    mocker.patch("custom_components.epex_spot.FETCH_TIMEOUT", 0.05)
    mocker.patch("custom_components.epex_spot.async_track_time_change")
    interval = mocker.patch("custom_components.epex_spot.async_track_time_interval")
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
        source = hass.data[DOMAIN][entry.entry_id].source
        if not interval.called:
            return source, None
        retry = interval.call_args.args[1]
        return source, MagicMock(run=lambda: retry(None), cancel=interval.return_value)

    return _setup


@pytest.mark.asyncio
@pytest.mark.parametrize("source_name", API_REGISTRY)
async def test_unresponsive_api_does_not_block_setup(setup, source_name):
    """The entry is loaded without prices and the fetch is retried."""
    source, retry = await setup(source_name)
    assert source.marketdata_now is None
    assert retry is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [aiohttp.ClientError, TimeoutError, KeyError])
async def test_failing_api_does_not_prevent_setup(setup, caplog, error):
    """The entry is loaded after any error and the URL with the token isn't logged."""
    fetch = AsyncMock(side_effect=error("https://example.com?token=secret"))
    source, retry = await setup(fetch=fetch)
    await retry.run()
    assert source.marketdata_now is None
    assert error.__name__ in caplog.text
    assert "secret" not in caplog.text


@pytest.mark.asyncio
async def test_retry_stops_as_soon_as_a_price_is_available(setup):
    """The fetch is retried until it succeeds, but not longer."""
    results = [TimeoutError, None, _prices()]

    async def fetch(self):
        result = results.pop(0)
        if result is TimeoutError:
            raise result
        self._marketdata = result or []

    source, retry = await setup(fetch=fetch)

    await retry.run()  # no prices
    assert source.marketdata_now is None
    retry.cancel.assert_not_called()

    await retry.run()
    assert source.marketdata_now is not None
    retry.cancel.assert_called_once()


@pytest.mark.asyncio
async def test_retry_does_not_fetch_if_price_is_already_available(setup):
    """The hourly fetch might have been faster."""
    fetch = AsyncMock()
    source, retry = await setup(fetch=fetch)
    source._source._marketdata = _prices()
    source.update_time()

    await retry.run()
    fetch.assert_called_once()  # during the setup
    retry.cancel.assert_called_once()


@pytest.mark.asyncio
async def test_cached_prices_are_used_without_fetch(setup):
    """No request is necessary if the cache contains today's prices."""
    fetch = AsyncMock()
    source, retry = await setup(fetch=fetch, cache=_prices())
    fetch.assert_not_called()
    assert source.marketdata_now is not None
    assert retry is None


@pytest.mark.asyncio
@pytest.mark.parametrize("fetch", [None, AsyncMock(side_effect=KeyError("price"))])
async def test_fallback_is_used_after_error(setup, fetch):
    """The fallback source takes over after a timeout or any other error."""
    source, retry = await setup(fetch=fetch, backup=_prices())
    assert source.has_data_today
    assert retry is None


async def _validate_token(mocker, session, source_name="ENTSO-E-Transparency"):
    """Validate a token with the given session."""
    mocker.patch(
        "custom_components.epex_spot.config_flow.async_get_clientsession",
        return_value=session,
    )
    area = min(API_REGISTRY[source_name].MARKET_AREAS)
    return await _async_validate_token(MagicMock(), source_name, area, "secret")


@pytest.mark.asyncio
@pytest.mark.parametrize("source_name", TOKEN_SOURCES)
async def test_token_validation_has_a_timeout(mocker, source_name):
    """The dialog isn't blocked and doesn't blame the token if the API doesn't respond."""
    mocker.patch("custom_components.epex_spot.config_flow.FETCH_TIMEOUT", 0.05)
    async with aiohttp.ClientSession(connector=UnresponsiveConnector()) as session:
        async with asyncio.timeout(2):
            assert await _validate_token(mocker, session, source_name) == "cannot_connect"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (401, "invalid_auth"),
        (403, "invalid_auth"),
        (429, "cannot_connect"),
        (503, "cannot_connect"),
        (None, "cannot_connect"),
    ],
)
@pytest.mark.parametrize("source_name", TOKEN_SOURCES)
async def test_token_validation_request_error(mocker, source_name, status, expected):
    """Only a rejected token is reported as invalid."""
    if status is None:
        error = aiohttp.ClientConnectionError("test")
    else:
        error = aiohttp.ClientResponseError(MagicMock(), (), status=status)
    session = MagicMock()
    session.get.return_value.__aenter__ = AsyncMock(side_effect=error)
    session.post.return_value.__aenter__ = AsyncMock(side_effect=error)
    assert await _validate_token(mocker, session, source_name) == expected


@pytest.mark.asyncio
async def test_token_validation_does_not_log_token(mocker, caplog):
    """The text of request errors contains the URL with the token."""
    error = aiohttp.ClientError("https://example.com?securityToken=secret")
    session = MagicMock()
    session.get.return_value.__aenter__ = AsyncMock(side_effect=error)
    await _validate_token(mocker, session)
    assert "secret" not in caplog.text


@pytest.mark.asyncio
async def test_token_validation_unexpected_response(mocker):
    """Tibber reports an invalid token with status 200."""
    data = {"errors": [{"message": "invalid token"}], "data": None}
    response = MagicMock(json=AsyncMock(return_value=data))
    session = MagicMock()
    session.post.return_value.__aenter__ = AsyncMock(return_value=response)
    assert await _validate_token(mocker, session, "Tibber") == "invalid_auth"
