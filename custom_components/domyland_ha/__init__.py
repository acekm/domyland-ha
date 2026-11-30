"""Домиленд HA: Domyland passes in Home Assistant (polling, read-only)."""
from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN
from .coordinator import DomylandCoordinator
from .services import async_setup_services

PLATFORMS = [Platform.SENSOR, Platform.EVENT, Platform.SELECT, Platform.TEXT, Platform.BUTTON]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
_LOGGER = logging.getLogger(__name__)

type DomylandConfigEntry = ConfigEntry[DomylandCoordinator]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: DomylandConfigEntry) -> bool:
    # 0.2.0 had a "repeat selected" button; 0.3.0 replaced it with "order previous visitor".
    registry = er.async_get(hass)
    if old_id := registry.async_get_entity_id("button", DOMAIN, f"{entry.entry_id}_repeat_selected"):
        registry.async_remove(old_id)
    coordinator = DomylandCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: DomylandConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    from homeassistant.helpers.storage import Store

    from .const import DOMAIN, STORE_VERSION

    await Store(hass, STORE_VERSION, f"{DOMAIN}.{entry.entry_id}").async_remove()


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """v1 (session test with two fixed passes) -> v2 (live pass list)."""
    if entry.version > 2:
        return False
    if entry.version == 1:
        data = {k: v for k, v in entry.data.items() if k != "watched_passes"}
        registry = er.async_get(hass)
        for item in er.async_entries_for_config_entry(registry, entry.entry_id):
            if item.unique_id.startswith(f"{entry.entry_id}_pass_"):
                registry.async_remove(item.entity_id)
        hass.config_entries.async_update_entry(
            entry, data=data, version=2, title="Домиленд",
            unique_id=f"place_{data.get('place_id')}",
        )
        _LOGGER.info("Migrated Домиленд HA entry to version 2")
    return True
