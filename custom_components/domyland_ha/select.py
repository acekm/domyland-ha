"""Selects: recent pass (cancel), previous visitor (order again), car type (car form)."""
from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import DomylandConfigEntry
from .api import CAR_TYPES
from .entity import DomylandEntity

NONE_OPTION = "—"


def pass_label(item: dict) -> str:
    title = item["title"] or item["kind_label"]
    return f"{title} — {item['status'] or '?'} · #{item['id']}"


async def async_setup_entry(hass: HomeAssistant, entry: DomylandConfigEntry,
                            async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    coordinator = entry.runtime_data
    async_add_entities([SelectedPass(coordinator, "selected_pass"),
                        PreviousVisitor(coordinator, "previous_visitor"),
                        CarType(coordinator, "car_type")])


class SelectedPass(DomylandEntity, SelectEntity):
    """One of the 10 newest passes, for the cancel button."""

    _attr_icon = "mdi:format-list-checks"

    def _labels(self) -> dict[str, str]:
        return {pass_label(p): p["id"] for p in self.coordinator.data["passes"]}

    def _selected(self) -> dict | None:
        passes = self.coordinator.data["passes"]
        chosen = self.coordinator.find_pass(self.coordinator.selected_pass_id or "")
        return chosen or (passes[0] if passes else None)

    @property
    def options(self) -> list[str]:
        return list(self._labels()) or [NONE_OPTION]

    @property
    def current_option(self) -> str | None:
        item = self._selected()
        return pass_label(item) if item else NONE_OPTION

    @property
    def extra_state_attributes(self):
        item = self._selected()
        return {"pass_id": item["id"], "active": item["active"]} if item else {}

    async def async_select_option(self, option: str) -> None:
        pass_id = self._labels().get(option)
        if pass_id:
            self.coordinator.selected_pass_id = pass_id
            self.async_write_ha_state()


class PreviousVisitor(DomylandEntity, SelectEntity):
    """Previous guests, cars and delivery services from the app's suggestions."""

    _attr_icon = "mdi:account-clock"

    def selected_chip(self) -> dict | None:
        options = self.coordinator.chip_options()
        chosen = next((c for c in options.values()
                       if str(c.get("id")) == self.coordinator.selected_chip_id), None)
        return chosen or next(iter(options.values()), None)

    @property
    def options(self) -> list[str]:
        return list(self.coordinator.chip_options()) or [NONE_OPTION]

    @property
    def current_option(self) -> str | None:
        chip = self.selected_chip()
        if chip is None:
            return NONE_OPTION
        return next(label for label, c in self.coordinator.chip_options().items() if c is chip)

    async def async_select_option(self, option: str) -> None:
        chip = self.coordinator.chip_options().get(option)
        if chip is not None:
            self.coordinator.selected_chip_id = str(chip.get("id"))
            self.async_write_ha_state()


class CarType(DomylandEntity, SelectEntity):
    _attr_icon = "mdi:car-info"
    _attr_options = list(CAR_TYPES.values())

    @property
    def current_option(self) -> str | None:
        return CAR_TYPES.get(self.coordinator.car_form["type"], CAR_TYPES[1])

    async def async_select_option(self, option: str) -> None:
        for type_id, title in CAR_TYPES.items():
            if title == option:
                self.coordinator.car_form["type"] = type_id
                self.async_write_ha_state()
