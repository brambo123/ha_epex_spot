"""Tests for the hourly fetch and fallback decision in EpexSpotDataUpdateCoordinator."""
import zoneinfo
from datetime import datetime, time, timedelta
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest
import time_machine
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.epex_spot import EpexSpotDataUpdateCoordinator
from custom_components.epex_spot.common import (
    Marketprice,
    average_marketdata,
    compress_marketdata,
)
from custom_components.epex_spot.const import (
    CONF_BACKUP_ENTRY,
    CONF_DURATION,
    CONF_MARKET_AREA,
    CONF_SOURCE,
    CONF_SOURCE_ENERGYCHARTS,
    DOMAIN,
)
from custom_components.epex_spot.SourceShell import SourceShell

TZ_UTC = zoneinfo.ZoneInfo("UTC")


def _hourly_prices(day_offsets):
    """Build 24 hourly entries per local day (0 = today, 1 = tomorrow, 2 = forecast)."""
    today = dt_util.now().date()
    entries = []
    for offset in day_offsets:
        start = datetime.combine(
            today + timedelta(days=offset), time(0), tzinfo=dt_util.DEFAULT_TIME_ZONE
        )
        entries += [Marketprice(start + timedelta(hours=h), 0.1, duration=60, is_forecast=offset>=2) for h in range(24)]
    return entries


def _prepare(mocker, tmp_path, cached, fetched, backup_id=None):
    """Coordinator whose source holds `cached` days since the last full-hour refresh.

    The API mock returns `fetched` days, or raises when `fetched` is None.
    Returns (coordinator, source, fetch_mock, backup_mock).
    """
    hass = MagicMock()
    hass.config.config_dir = str(tmp_path)

    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_SOURCE: CONF_SOURCE_ENERGYCHARTS, CONF_MARKET_AREA: "NL"},
        options={CONF_DURATION: 60, CONF_BACKUP_ENTRY: backup_id},
    )
    source = SourceShell(hass, entry, MagicMock())
    source._source._marketdata = _hourly_prices(cached)
    source.update_time()  # flags as calculated at the last full hour

    async def fake_fetch():
        if fetched is None:
            raise aiohttp.ClientError("API down")
        source._source._marketdata = _hourly_prices(fetched)

    fetch_mock = mocker.patch.object(source._source, "fetch", side_effect=fake_fetch)
    mocker.patch.object(source, "async_save_cache", AsyncMock())
    mocker.patch("custom_components.epex_spot.asyncio.sleep", AsyncMock())
    # The coordinator reports its missing config entry via the frame helper,
    # which only exists on a running Home Assistant instance.
    mocker.patch("homeassistant.helpers.frame.report_usage")
    
    if backup_id is None:
        backup_mock = mocker.patch.object(source, "async_load_backup_cache", AsyncMock())
    else:
        backup_mock = mocker.spy(source, "async_load_backup_cache")

    coordinator = EpexSpotDataUpdateCoordinator(hass, source=source)
    return coordinator, source, fetch_mock, backup_mock


@pytest.mark.asyncio
@time_machine.travel("2026-11-03 22:54:00 +0100")
async def test_fetch_source_keeps_fresh_tomorrow_data(mocker, tmp_path):
    """Tomorrow's prices arriving after 16:00 must not be replaced by the backup."""
    coordinator, source, fetch_mock, backup_mock = _prepare(
        mocker, tmp_path, cached=[0], fetched=[0, 1]
    )

    await coordinator.fetch_source()

    fetch_mock.assert_called_once()
    backup_mock.assert_not_called()
    assert source.has_data_today
    assert source.has_data_tomorrow
    assert len(source.marketdata) == 48


@pytest.mark.asyncio
@time_machine.travel("2026-11-03 22:54:00 +0100")
async def test_fetch_source_loads_backup_without_tomorrow_after_16(mocker, tmp_path):
    """No tomorrow data from the API after 16:00 still triggers the backup."""
    coordinator, source, fetch_mock, backup_mock = _prepare(
        mocker, tmp_path, cached=[0], fetched=[0]
    )

    await coordinator.fetch_source()

    fetch_mock.assert_called_once()
    backup_mock.assert_called_once()
    assert source.has_data_today
    assert not source.has_data_tomorrow


@pytest.mark.asyncio
@time_machine.travel("2026-11-03 22:54:00 +0100")
async def test_fetch_source_loads_backup_when_api_fails(mocker, tmp_path):
    """A failing API without any data for today triggers the backup."""
    coordinator, source, fetch_mock, backup_mock = _prepare(
        mocker, tmp_path, cached=[], fetched=None
    )

    await coordinator.fetch_source()

    fetch_mock.assert_called_once()
    backup_mock.assert_called_once()
    assert coordinator._error_count == 1
    assert not source.has_data_today


@pytest.mark.asyncio
@time_machine.travel("2026-11-03 22:54:00 +0100")
async def test_fetch_source_skips_when_data_complete(mocker, tmp_path):
    """With today's and tomorrow's data present, nothing is fetched."""
    coordinator, _source, fetch_mock, backup_mock = _prepare(
        mocker, tmp_path, cached=[0, 1], fetched=[0, 1]
    )

    await coordinator.fetch_source()

    fetch_mock.assert_not_called()
    backup_mock.assert_not_called()

@pytest.mark.asyncio
@time_machine.travel("2026-11-03 22:54:00 +0100")
async def test_fetch_source_loads_valid_backup_cache(mocker, tmp_path, hass_storage):
    """Valid backup cache data is actually loaded into source marketdata."""
    hass_storage["epex_spot.other_entry_id"] = {
        "version": 1,
        "minor_version": 1,
        "key": "epex_spot.other_entry_id",
        "data": {
            "duration": 60,
            "marketdata": [e.to_dict() for e in _hourly_prices([0, 1, 2])],
        },
    }
    coordinator, source, fetch_mock, backup_mock = _prepare(
        mocker, tmp_path, cached=[0], fetched=None, backup_id="other_entry_id"
    )
    
    notify_mock = mocker.patch(
        "custom_components.epex_spot.SourceShell.persistent_notification.create"
    )
    
    await coordinator.fetch_source()

    fetch_mock.assert_called_once()
    backup_mock.assert_called_once()
    assert len(source.marketdata) == 48
    
    notify_mock.assert_called_once()
    assert notify_mock.call_args.kwargs["title"].endswith("Primary API Offline")

def test_compress_marketdata_does_not_merge_actual_and_forecast():
    t0 = datetime(2026, 7, 8, 0, 0, 0, tzinfo=TZ_UTC)
    entries = [
        Marketprice(start_time=t0, duration=60, price=0.10, is_forecast=False),
        Marketprice(start_time=t0 + timedelta(hours=1), duration=60, price=0.10, is_forecast=True),
    ]
    compressed = compress_marketdata(entries, duration=180)
    assert len(compressed) == 2
    assert compressed[0].is_forecast is False
    assert compressed[1].is_forecast is True


def test_average_marketdata_marks_group_as_forecast_if_any_forecast():
    t0 = datetime(2026, 7, 8, 0, 0, 0, tzinfo=TZ_UTC)
    entries = [
        Marketprice(start_time=t0, duration=60, price=0.10, is_forecast=False),
        Marketprice(start_time=t0 + timedelta(hours=1), duration=60, price=0.20, is_forecast=True),
    ]
    averaged = average_marketdata(entries, target_duration=120)
    assert len(averaged) == 1
    assert averaged[0].market_price_per_kwh == pytest.approx(0.15)
    assert averaged[0].is_forecast is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("fetched", "expected"),
    [
        pytest.param([1], [0, 1], id="only tomorrow"),
        pytest.param([], [0], id="no prices"),
        pytest.param([-1], [0], id="only yesterday"),
        pytest.param([0, 1], [0, 1], id="today and tomorrow"),
        pytest.param(None, [0], id="error"),
    ],
)
@time_machine.travel("2026-11-03 14:50:00 +0100")
async def test_fetched_prices_are_merged(mocker, tmp_path, fetched, expected):
    """Known prices are kept if the API doesn't return them."""
    coordinator, source, _, backup_mock = _prepare(
        mocker, tmp_path, cached=[0], fetched=fetched
    )

    await coordinator.fetch_source()
    source.update_time()

    assert [e.to_dict() for e in source.marketdata] == [
        e.to_dict() for e in _hourly_prices(expected)
    ]
    assert source.marketdata_now is not None
    backup_mock.assert_not_called()


@pytest.mark.asyncio
@time_machine.travel("2026-11-03 14:50:00 +0100")
async def test_fetched_prices_replace_known_prices(mocker, tmp_path):
    """New prices are used, e.g. instead of those of the fallback source."""
    _, source, _, _ = _prepare(mocker, tmp_path, cached=[0, 1], fetched=[0])
    for entry in source.marketdata:
        entry._market_price_per_kwh = 0.2

    await source.fetch()

    prices = [e.market_price_per_kwh for e in source.marketdata]
    assert prices == [0.1] * 24 + [0.2] * 24


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("known_is_forecast", "new_is_forecast", "expected"),
    [
        pytest.param(True, False, (0.1, False), id="actual replaces forecast"),
        pytest.param(False, True, (0.2, False), id="forecast doesn't replace actual"),
        pytest.param(True, True, (0.1, True), id="new forecast replaces old one"),
    ],
)
@time_machine.travel("2026-11-03 14:50:00 +0100")
async def test_merge_with_forecast(
    mocker, tmp_path, known_is_forecast, new_is_forecast, expected
):
    """A forecast is only used as long as the actual price isn't known."""
    _, source, fetch_mock, _ = _prepare(mocker, tmp_path, cached=[1], fetched=[1])
    for entry in source.marketdata:
        entry._market_price_per_kwh = 0.2
        entry._is_forecast = known_is_forecast

    async def fake_fetch():
        source._source._marketdata = _hourly_prices([1])
        for entry in source._source._marketdata:
            entry._is_forecast = new_is_forecast

    fetch_mock.side_effect = fake_fetch
    await source.fetch()

    assert [(e.market_price_per_kwh, e.is_forecast) for e in source.marketdata] == [
        expected
    ] * 24


@pytest.mark.asyncio
@time_machine.travel("2026-11-03 14:50:00 +0100")
async def test_partially_processed_prices_are_discarded(mocker, tmp_path):
    """Known prices are restored if the source fails after replacing them."""
    _, source, fetch_mock, _ = _prepare(mocker, tmp_path, cached=[0], fetched=[0])
    known = list(source.marketdata)

    async def fake_fetch():
        source._source._marketdata = _hourly_prices([1])
        raise KeyError("price")

    fetch_mock.side_effect = fake_fetch
    with pytest.raises(KeyError):
        await source.fetch()

    assert source.marketdata == known


@pytest.mark.asyncio
@time_machine.travel("2026-10-25 14:50:00 +0100")
async def test_merge_when_clocks_go_back(mocker, tmp_path):
    """The repeated hour isn't duplicated if the time zone is stored differently."""
    _, source, fetch_mock, _ = _prepare(mocker, tmp_path, cached=[], fetched=[])
    start = datetime(2026, 10, 24, 22, tzinfo=TZ_UTC)
    prices = [Marketprice(start + timedelta(hours=h), 0.1, duration=60) for h in range(25)]
    source._source._marketdata = [Marketprice.from_dict(e.to_dict()) for e in prices]

    async def fake_fetch():
        zone = zoneinfo.ZoneInfo("Europe/Zurich")
        source._source._marketdata = [
            Marketprice(e.start_time.astimezone(zone), 0.1, duration=60) for e in prices
        ]

    fetch_mock.side_effect = fake_fetch
    await source.fetch()

    assert [e.start_time.timestamp() for e in source.marketdata] == [
        e.start_time.timestamp() for e in prices
    ]
