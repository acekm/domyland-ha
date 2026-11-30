"""Pass sensors: last pass, active passes, passes today, last arrival."""
from __future__ import annotations

from datetime import datetime

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import DomylandConfigEntry
from .entity import DomylandEntity, pass_summary


async def async_setup_entry(hass: HomeAssistant, entry: DomylandConfigEntry,
                            async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    coordinator = entry.runtime_data
    async_add_entities([LastPass(coordinator, "last_pass"), ActivePasses(coordinator, "active_passes"),
                        PassesToday(coordinator, "passes_today"), LastArrival(coordinator, "last_arrival")])


class LastPass(DomylandEntity, SensorEntity):
    _attr_icon = "mdi:badge-account-outline"

    def _item(self) -> dict | None:
        passes = self.coordinator.data["passes"]
        return passes[0] if passes else None

    @property
    def native_value(self):
        item = self._item()
        return item["status"] if item else None

    @property
    def entity_picture(self):
        item = self._item()
        return item["icon"] if item else None

    @property
    def extra_state_attributes(self):
        item = self._item()
        return pass_summary(item) if item else {}


class ActivePasses(DomylandEntity, SensorEntity):
    _attr_icon = "mdi:account-clock-outline"
    _unrecorded_attributes = frozenset({"passes"})

    def _active(self) -> list[dict]:
        return [p for p in self.coordinator.data["passes"] if p["active"]]

    @property
    def native_value(self):
        return len(self._active())

    @property
    def extra_state_attributes(self):
        return {"passes": [pass_summary(p) for p in self._active()]}


class PassesToday(DomylandEntity, SensorEntity):
    _attr_icon = "mdi:calendar-account-outline"
    _unrecorded_attributes = frozenset({"recent"})

    @property
    def native_value(self):
        today = dt_util.now().date()
        return sum(1 for p in self.coordinator.data["passes"]
                   if p["created"] and dt_util.as_local(datetime.fromisoformat(p["created"])).date() == today)

    @property
    def extra_state_attributes(self):
        return {"recent": [pass_summary(p) for p in self.coordinator.data["passes"]]}


class LastArrival(DomylandEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_icon = "mdi:account-arrow-right-outline"

    @property
    def native_value(self):
        return self.coordinator.arrival_time(self.coordinator.last_arrival)

    @property
    def extra_state_attributes(self):
        value = self.coordinator.last_arrival or {}
        return {k: value.get(k) for k in ("pass_id", "title", "kind_label", "service", "time_text")}
