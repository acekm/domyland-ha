"""Shared entity base: one service device per config entry."""
from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import DomylandCoordinator


class DomylandEntity(CoordinatorEntity[DomylandCoordinator]):
    _attr_has_entity_name = True

    def __init__(self, coordinator: DomylandCoordinator, key: str, unique_id: str | None = None):
        super().__init__(coordinator)
        entry = coordinator.config_entry
        self._attr_translation_key = key
        self._attr_unique_id = unique_id or f"{entry.entry_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)}, name="Домиленд", manufacturer="Домиленд",
            model=entry.data.get("place_title") or "Пропуска", entry_type=DeviceEntryType.SERVICE,
        )


def pass_summary(item: dict) -> dict:
    """Pass fields shown in Home Assistant (user chose: everything the app shows)."""
    return {
        "pass_id": item["id"], "title": item["title"], "subtitle": item["subtitle"],
        "kind": item["kind"], "kind_label": item["kind_label"], "service": item["service"],
        "status": item["status"], "active": item["active"], "comment": item["comment"],
        "created": item["created"], "history": item["history"],
    }
