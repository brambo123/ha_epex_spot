"""Component for EPEX Spot support."""

import asyncio
import logging
import random
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import aiohttp
import homeassistant.helpers.config_validation as cv
import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_DEVICE_ID, Platform
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.device_registry import (
    DeviceEntryType,
    DeviceInfo,
)
from homeassistant.helpers.device_registry import (
    async_get as dr_async_get,
)
from homeassistant.helpers.entity import Entity, EntityDescription
from homeassistant.helpers.event import (
    async_track_time_change,
    async_track_time_interval,
)
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
)
from homeassistant.util import dt

from .const import (
    ATTR_DATA,
    CONF_DURATION,
    CONF_EARLIEST_START_POST,
    CONF_EARLIEST_START_TIME,
    CONF_LATEST_END_POST,
    CONF_LATEST_END_TIME,
    CONF_PRICE_TYPE,
    CONF_SURCHARGE_ABS,
    CONFIG_VERSION,
    DOMAIN,
    FETCH_TIMEOUT,
    RETRY_INTERVAL,
)
from .localization import CURRENCY_MAPPING
from .SourceShell import SourceShell

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.SENSOR]

GET_EXTREME_PRICE_INTERVAL_SCHEMA = vol.Schema(
    {
        **cv.ENTITY_SERVICE_FIELDS,  # for device_id
        vol.Optional(CONF_EARLIEST_START_TIME): cv.time,
        vol.Optional(CONF_EARLIEST_START_POST): cv.positive_int,
        vol.Optional(CONF_LATEST_END_TIME): cv.time,
        vol.Optional(CONF_LATEST_END_POST): cv.positive_int,
        vol.Required(CONF_DURATION): cv.positive_time_period,
        vol.Optional(CONF_PRICE_TYPE, default="market_price"): vol.In(
            ["market_price", "total_price", "import_price", "export_price"]
        ),
    }
)
FETCH_DATA_SCHEMA = vol.Schema(
    {
        **cv.ENTITY_SERVICE_FIELDS,  # for device_id
    }
)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up component from a config entry."""

    # Without a limit, an unresponsive API blocks the startup of Home Assistant until
    # the setup is cancelled
    session = async_create_clientsession(
        hass, timeout=aiohttp.ClientTimeout(total=FETCH_TIMEOUT)
    )
    source = SourceShell(hass, entry, session)

    await source.async_load_cache()
    source.update_time()

    coordinator = EpexSpotDataUpdateCoordinator(hass, source=source)

    if not coordinator.source.has_data_today:
        try:
            await coordinator.source.fetch()
            await coordinator.source.async_save_cache()
            coordinator.source.update_time()
            if not coordinator.source.has_data_today:
                await coordinator.source.async_load_backup_cache()

        except Exception as err:  # noqa: BLE001
            # Don't log the error text, it might contain a URL including the API token
            _LOGGER.warning(
                f"Failed to fetch data for {source.name} during setup: {type(err).__name__}"
            )
            await coordinator.source.async_load_backup_cache()

    coordinator.source.update_time()
    coordinator.async_set_updated_data(None)
    
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    entry.async_on_unload(
        async_track_time_change(
            hass, coordinator.on_refresh, hour=None, minute=0, second=0
        )
    )
    if source.duration == 30 or source.duration == 15:
        entry.async_on_unload(
            async_track_time_change(
                hass, coordinator.on_refresh, hour=None, minute=30, second=0
            )
        )
    if source.duration == 15:
        entry.async_on_unload(
            async_track_time_change(
                hass, coordinator.on_refresh, hour=None, minute=15, second=0
            )
        )
        entry.async_on_unload(
            async_track_time_change(
                hass, coordinator.on_refresh, hour=None, minute=45, second=0
            )
        )

    entry.async_on_unload(
        async_track_time_change(
            hass, coordinator.fetch_source, hour=None, minute=50, second=0
        )
    )

    if source.marketdata_now is None:
        # The entities are unavailable, don't wait for the hourly fetch
        coordinator.retry_until_available(entry)

    # service call handling
    async def get_lowest_price_interval(call: ServiceCall) -> ServiceResponse:
        """Get the time interval during which the price is at its lowest point."""
        return _find_extreme_price_interval(call, lambda a, b: a < b)

    async def get_highest_price_interval(call: ServiceCall) -> ServiceResponse:
        """Get the time interval during which the price is at its highest point."""
        return _find_extreme_price_interval(call, lambda a, b: a > b)

    async def fetch_data(call: ServiceCall) -> None:
        entries = hass.data[DOMAIN]
        if ATTR_DEVICE_ID in call.data:
            device_id = call.data[ATTR_DEVICE_ID][0]
            device_registry = dr_async_get(hass)
            if not (device_entry := device_registry.async_get(device_id)):
                raise HomeAssistantError(f"No device found for device id: {device_id}")
            coordinators = [entries[next(iter(device_entry.config_entries))]]
        else:
            coordinators = entries.values()

        for c in coordinators:
            await c.source.fetch()
            await c.on_refresh()

    def _find_extreme_price_interval(
        call: ServiceCall, cmp: Callable[[float, float], bool]
    ) -> ServiceResponse:
        entries = hass.data[DOMAIN]
        if ATTR_DEVICE_ID in call.data:
            device_id = call.data[ATTR_DEVICE_ID][0]
            device_registry = dr_async_get(hass)
            if not (device_entry := device_registry.async_get(device_id)):
                raise HomeAssistantError(f"No device found for device id: {device_id}")
            coordinator = entries[next(iter(device_entry.config_entries))]
        else:
            coordinator = next(iter(entries.values()))

        if coordinator is None:
            return None

        return coordinator.source.find_extreme_price_interval(
            call_data=call.data, cmp=cmp
        )

    hass.services.async_register(
        DOMAIN,
        "get_lowest_price_interval",
        get_lowest_price_interval,
        schema=GET_EXTREME_PRICE_INTERVAL_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN,
        "get_highest_price_interval",
        get_highest_price_interval,
        schema=GET_EXTREME_PRICE_INTERVAL_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN, "fetch_data", fetch_data, schema=FETCH_DATA_SCHEMA
    )

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry):
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)

    if unload_ok:
        hass.data[DOMAIN].pop(entry.entry_id)
    return unload_ok

async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Clean up storage cache when the integration is removed by the user."""
    try:
        store = Store(hass, 1, f"epex_spot.{entry.entry_id}")
        await store.async_remove()
    except Exception as err:  # noqa: BLE001
        _LOGGER.error(f"Error removing EPEX Spot storage cache: {err}")

async def async_migrate_entry(hass: HomeAssistant, config_entry: ConfigEntry) -> bool:
    """Migrate old entry data to the new entry schema."""

    data = config_entry.data.copy()

    current_version = data.get("version", 1)

    if current_version != CONFIG_VERSION:
        _LOGGER.info(
            "Migrating entry %s to version %s", config_entry.entry_id, CONFIG_VERSION
        )
        new_options = {**config_entry.options}

        if (
            CONF_SURCHARGE_ABS in config_entry.options
            and config_entry.options[CONF_SURCHARGE_ABS] is not None
        ):
            new_options[CONF_SURCHARGE_ABS] = (
                config_entry.options[CONF_SURCHARGE_ABS] * 0.01
            )

        hass.config_entries.async_update_entry(
            config_entry, options=new_options, version=CONFIG_VERSION
        )

        _LOGGER.info(
            "Migration of entry %s to version %s successful",
            config_entry.entry_id,
            CONFIG_VERSION,
        )

    return True


class EpexSpotDataUpdateCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Class to manage fetching data API."""

    source: SourceShell

    def __init__(
        self,
        hass: HomeAssistant,
        source: SourceShell,
    ) -> None:
        """Initialize."""
        self.source = source
        self._error_count = 0

        super().__init__(hass, _LOGGER, name=DOMAIN)

    async def _async_update_data(self) -> dict[str, Any]:
        """Update data via library."""
        self.source.update_time()

    def retry_until_available(self, entry: ConfigEntry) -> None:
        """Fetch regularly in the background until there is a price for now."""

        async def _retry(_now: datetime) -> None:
            # The hourly fetch might have been faster
            if self.source.marketdata_now is None:
                try:
                    await self.source.fetch()
                    await self.source.async_save_cache()
                except Exception as err:  # noqa: BLE001
                    _LOGGER.debug(f"Retry failed for {self.source.name}: {type(err).__name__}")
                await self.async_refresh()

            if self.source.marketdata_now is not None:
                cancel_retry()

        cancel_retry = async_track_time_interval(
            self.hass, _retry, timedelta(minutes=RETRY_INTERVAL)
        )
        entry.async_on_unload(cancel_retry)

    async def on_refresh(self, *args: Any):
        await self.async_refresh()

    async def fetch_source(self, *args: Any):
        # skip fetch function if we do not expect new data
        if self.source.has_data_today and (dt.now().hour < 12 or self.source.has_data_tomorrow):
            return

        # spread fetch over 9 minutes to reduce peak load on servers
        await asyncio.sleep(random.uniform(0, 9 * 60))
        try:
            await self.source.fetch()
            self._error_count = 0
            await self.source.async_save_cache()
            self.source.update_time()
        except Exception as err:  # noqa: BLE001
            self._error_count += 1
            if self._error_count >= 3:
                _LOGGER.warning(
                    f"Failed to fetch new data for {self.source.name} after {self._error_count} attempts. "
                    f"Existing market data remains active. Error: {err}"
                )
            else:
                _LOGGER.info(f"Fetch attempt {self._error_count} failed for {self.source.name}: {err}")

        # Try backup
        if not self.source.has_data_today or (not self.source.has_data_tomorrow and dt.now().hour >= 16):
            await self.source.async_load_backup_cache()


class EpexSpotEntity(CoordinatorEntity, Entity):
    """A entity implementation for EPEX Spot service."""

    _coordinator: EpexSpotDataUpdateCoordinator
    _source: SourceShell
    _attr_has_entity_name = True
    _unrecorded_attributes = frozenset({ATTR_DATA})

    def __init__(
        self, coordinator: EpexSpotDataUpdateCoordinator, description: EntityDescription
    ):
        super().__init__(coordinator)
        self._coordinator = coordinator
        self._source = coordinator.source
        self._localized = CURRENCY_MAPPING[coordinator.source.currency]
        self._attr_unique_id = f"{self._source.unique_id} {description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{self._source.name} {self._source.market_area}")},
            name="EPEX Spot Data",
            manufacturer=self._source.name,
            model=self._source.market_area,
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def available(self) -> bool:
        return super().available and self._source._marketdata_now is not None
