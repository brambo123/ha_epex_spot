"""Nordpool API Client."""

import logging
from datetime import date, datetime, timedelta

import aiohttp
from homeassistant.util import dt as dt_util

from ...common import Marketprice

_LOGGER = logging.getLogger(__name__)

BIDDING_ZONES = {
    "EE", "LT", "LV", "AT", "BE", "FR", "GER", "NL", "PL", "DK1", "DK2", "FI", "NO1", "NO2", "NO3", "NO4", "NO5", "SE1",
    "SE2", "SE3", "SE4"
}


class Nordpool:
    """Client for Nordpool day-ahead electricity prices."""
    URL = "https://dataportal-api.nordpoolgroup.com/api/DayAheadPriceIndices"

    MARKET_AREAS = BIDDING_ZONES
    SUPPORTED_DURATIONS = (15, 30, 60)
    REQUIRES_TOKEN = False

    def __init__(self, market_area: str, duration: int, session: aiohttp.ClientSession):
        if market_area not in self.MARKET_AREAS:
            raise ValueError(f"Unsupported bidding zone: {market_area}")

        if duration not in self.SUPPORTED_DURATIONS:
            raise ValueError(f"Unsupported duration: {duration}")

        self._session = session
        self._market_area = market_area
        self._duration = duration
        self._marketdata: list[Marketprice] = []

    @property
    def name(self):
        return "Nordpool API"

    @property
    def market_area(self):
        return self._market_area

    @property
    def duration(self):
        return self._duration

    @property
    def currency(self):
        return "EUR"

    @property
    def marketdata(self):
        return self._marketdata

    async def fetch(self):
        today = dt_util.now().date()
        marketdata: list[Marketprice] = []

        # The days are independent, one of them is still useful without the other
        for fetch_date in (today, today + timedelta(days=1)):
            try:
                json_data = await self._fetch_data(fetch_date=fetch_date)
                marketdata.extend(self._extract_marketdata(json_data))
            except (aiohttp.ClientError, TimeoutError) as err:
                _LOGGER.error(f"Error fetching data for {fetch_date} from Nordpool: {err}")
            except (AttributeError, KeyError, ValueError, TypeError) as err:
                _LOGGER.error(f"Invalid data format received from Nordpool: {err}")

        if not marketdata:
            # Handled by the caller, which keeps known prices or uses the fallback source
            raise ValueError("Nordpool returned no prices")

        self._marketdata = marketdata

    #
    # HTTP request
    #
    async def _fetch_data(self, fetch_date: date):
        params = {
            "indexNames": self._market_area,
            "date": fetch_date.isoformat(),
            "market": "DayAhead",
            "resolutionInMinutes": self._duration,
            "currency": self.currency,
        }

        async with self._session.get(self.URL, params=params) as resp:
            resp.raise_for_status()
            return await resp.json()

    #
    # Convert raw JSON array to Marketprice objects
    #
    def _extract_marketdata(
            self, data
    ) -> list[Marketprice]:
        extract: list[Marketprice] = []

        # The list is empty as long as the prices aren't published
        area_states = data.get("areaStates")
        if area_states and data["currency"] == "EUR" and area_states[0]["state"] != "Final":
            raise ValueError("Price received is not yet final.")

        entries = data.get("multiIndexEntries", [])
        for entry in entries:
            entry_per_area = entry.get("entryPerArea", {})
            if self._market_area not in entry_per_area:
                continue

            start_utc = datetime.fromisoformat(entry['deliveryStart'])
            end_utc = datetime.fromisoformat(entry['deliveryEnd'])
            price = (entry_per_area[self._market_area]) / 1000

            extract.append(
                Marketprice(
                    start_time=start_utc,
                    end_time=end_utc,
                    price=round(price, 6),
                )
            )

        return extract
