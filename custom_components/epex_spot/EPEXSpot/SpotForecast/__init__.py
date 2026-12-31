"""spotforecast.eu"""

from datetime import UTC, timedelta

import aiohttp
from homeassistant.util import dt as dt_util

from ...common import Marketprice


class SpotForecast:
    URL = "https://api.spotforecast.eu/v1"

    MARKET_AREAS = (
        "AL", "AT", "BE", "BG", "CZ", "DE", "DK1", "DK2", "EE", "ES", "FI", "FR",
        "GR", "HR", "HU", "IT-CALA", "IT-CNOR", "IT-CSUD", "IT-NORD", "IT-SARD",
        "IT-SICI", "IT-SUD", "LT", "LV", "MK", "NL", "PL", "PT", "RO", "RS", "SE3",
        "SE4", "SI", "SK", "XK",
    )
    SUPPORTED_DURATIONS = (15, 60)
    REQUIRES_TOKEN = True

    def __init__(
        self,
        market_area: str,
        duration: int,
        token: str,
        session: aiohttp.ClientSession,
    ):
        self._session = session
        self._token = token
        self._market_area = market_area
        self._duration = duration
        self._marketdata = []

    @property
    def name(self) -> str:
        return "spotforecast.eu API V1"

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
    def marketdata(self):
        return self._marketdata

    async def fetch(self):
        """Fetch today's settled prices and the forecast, which starts at the current hour."""
        midnight = dt_util.start_of_local_day().astimezone(UTC)
        prices = await self._fetch_points(
            "prices",
            {
                "from": midnight.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "to": (midnight + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            },
        )
        forecast = await self._fetch_points(
            "forecast",
            {"quantiles": "false"},
            headers={"Authorization": f"Bearer {self._token}"},
        )

        # Settled prices stay, the previous forecast does not. Old days are removed by SourceShell.
        known = [e for e in self._marketdata if not e.is_forecast]
        entries = [*known, *prices, *forecast]
        # Settled prices last, so that they win over a forecast for the same time
        entries.sort(key=lambda e: not e.is_forecast)
        by_start = {e.start_time: e for e in entries}
        self._marketdata = [by_start[start] for start in sorted(by_start)]

    async def _fetch_points(self, path: str, params: dict, **kwargs) -> list[Marketprice]:
        async with self._session.get(
            f"{self.URL}/{path}",
            params={
                "zone": self._market_area,
                "unit": "EUR/kWh",
                "resolution": f"PT{self._duration}M",
                **params,
            },
            **kwargs,
        ) as resp:
            resp.raise_for_status()
            data = await resp.json()

        return [
            Marketprice(
                start_time=dt_util.parse_datetime(point["start"]),
                duration=self._duration,
                price=round(float(point["value"]), 6),
                is_forecast=point["origin"] == "forecast",
            )
            for point in data["points"]
        ]
