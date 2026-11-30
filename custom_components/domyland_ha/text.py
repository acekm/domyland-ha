"""Dashboard form fields: car plate and model, guest name."""
from __future__ import annotations

from homeassistant.components.text import TextEntity, TextMode
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import DomylandConfigEntry
from .entity import DomylandEntity


async def async_setup_entry(hass: HomeAssistant, entry: DomylandConfigEntry,
                            async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    coordinator = entry.runtime_data
    async_add_entities([CarField(coordinator, "car_number", "number", 20, "mdi:card-text-outline"),
                        CarField(coordinator, "car_model", "model", 60, "mdi:car"),
                        CarField(coordinator, "guest_name", "name", 100, "mdi:account-edit-outline",
                                 form="guest_form")])


class CarField(DomylandEntity, TextEntity):
    _attr_mode = TextMode.TEXT
    _attr_native_min = 0

    def __init__(self, coordinator, key: str, field: str, max_len: int, icon: str,
                 form: str = "car_form"):
        super().__init__(coordinator, key)
        self._form = getattr(coordinator, form)
        self._field = field
        self._attr_native_max = max_len
        self._attr_icon = icon

    @property
    def native_value(self) -> str:
        return self._form[self._field]

    async def async_set_value(self, value: str) -> None:
        self._form[self._field] = value.strip()
        self.async_write_ha_state()
