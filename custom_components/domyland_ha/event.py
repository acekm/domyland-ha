"""Pass history events (created/accepted/arrived/departed/cancelled) for automations."""
from __future__ import annotations

from homeassistant.components.event import EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import DomylandConfigEntry
from .const import EVENT_TYPE_LIST
from .entity import DomylandEntity


async def async_setup_entry(hass: HomeAssistant, entry: DomylandConfigEntry,
                            async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    async_add_entities([PassEvent(entry.runtime_data, "pass_event")])


class PassEvent(DomylandEntity, EventEntity):
    _attr_event_types = EVENT_TYPE_LIST
    _attr_icon = "mdi:badge-account-alert-outline"

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        # Events detected by the first refresh, before this entity existed.
        self._drain()

    @callback
    def _handle_coordinator_update(self) -> None:
        self._drain()

    @callback
    def _drain(self) -> None:
        queue = self.coordinator.event_queue
        while queue:
            event = queue.pop(0)
            item, entry = event["pass"], event["entry"]
            self._trigger_event(entry["type"], {
                "event": entry["event"], "server_time": entry["time"],
                "server_time_text": entry["time_text"], "pass_id": item["id"],
                "title": item["title"], "kind": item["kind"], "kind_label": item["kind_label"],
                "service": item["service"], "status": item["status"],
            })
            self.async_write_ha_state()
