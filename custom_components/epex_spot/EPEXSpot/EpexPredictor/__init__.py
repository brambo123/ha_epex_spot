"""EpexPredictor API Client.

Fetches ML-based day-ahead price forecasts from an EpexPredictor server.
"""

import logging
from datetime import datetime

import aiohttp
from homeassistant.util import dt as dt_util

from ...common import Marketprice, average_marketdata

from .const import EPEXPREDICTOR_PUBLIC_URL, EPEXPREDICTOR_REGIONS

_LOGGER = logging.getLogger(__name__)

# Unit string the server uses when unit=EUR_PER_KWH
_UNIT_EUR_PER_KWH = "EUR_PER_KWH"


class EpexPredictor:
    """Client for the EpexPredictor forecast API."""

    MARKET_AREAS = EPEXPREDICTOR_REGIONS
    SUPPORTED_DURATIONS = (15, 60)
    REQUIRES_TOKEN = False
    REQUIRES_SERVER_URL = True
    DEFAULT_SERVER_URL = EPEXPREDICTOR_PUBLIC_URL

    def __init__(
        self,
        market_area: str,
        duration: int,
        session: aiohttp.ClientSession,
        server_url: str | None = None,
    ):
        if market_area not in self.MARKET_AREAS:
            raise ValueError(f"Unsupported region: {market_area}")

        if duration not in self.SUPPORTED_DURATIONS:
            raise ValueError(f"Unsupported duration: {duration}")

        self._session = session
        self._market_area = market_area
        self._duration = duration
        self._marketdata: list[Marketprice] = []
        self._server_url = (server_url or self.DEFAULT_SERVER_URL).rstrip("/")
        self._known_until: datetime | None = None


    @property
    def name(self) -> str:
        return "EpexPredictor"

    @property
    def market_area(self) -> str:
        return self._market_area

    @property
    def duration(self) -> int:
        return self._duration

    @property
    def currency(self) -> str:
        return "EUR"

    @property
    def marketdata(self) -> list[Marketprice]:
        return self._marketdata

    @property
    def known_until(self) -> datetime | None:
        """Timestamp until which the forecast data is known to be final."""
        return self._known_until

    async def fetch(self):
        """Fetch forecast data from the EpexPredictor server."""
        data = await self._fetch_data()
        marketdata = self._extract_marketdata(data)

        # Downsample if the user wants a coarser duration
        base_duration = 15
        if self._duration != base_duration:
            marketdata = average_marketdata(marketdata, self._duration)

        self._marketdata = marketdata

    async def _fetch_data(self) -> dict:
        """Perform the HTTP GET request to the /prices endpoint."""
        # Request base price only (surcharge=0, taxPercent=0)
        # The ha_epex_spot pipeline applies surcharge/tax via options
        params = {
            "region": self._market_area,
            "surcharge": 0.0,
            "taxPercent": 0.0,
            "unit": _UNIT_EUR_PER_KWH,
            "hours": 120,
        }

        url = f"{self._server_url}/prices"
        async with self._session.get(url, params=params) as resp:
            resp.raise_for_status()
            return await resp.json()

    def _extract_marketdata(self, data: dict) -> list[Marketprice]:
        """Convert API response to a list of Marketprice objects."""
        entries: list[Marketprice] = []

        prices = data.get("prices", [])

        # Parse knownUntil once from the response envelope
        self._known_until = None
        if "knownUntil" in data:
            self._known_until = dt_util.parse_datetime(data["knownUntil"])

        for item in prices:
            starts_at_str = item.get("startsAt")
            if not starts_at_str:
                continue

            start_time = dt_util.parse_datetime(starts_at_str)
            if start_time is None:
                continue

            price = round(float(item.get("total", 0)), 6)

            # Determine is_forecast: True when start_time > knownUntil
            is_forecast = False
            if self._known_until is not None:
                is_forecast = start_time > self._known_until

            entries.append(
                Marketprice(
                    start_time=start_time,
                    duration=15,
                    price=price,
                    attributes={"is_forecast": is_forecast},
                )
            )

        return entries
