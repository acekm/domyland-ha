"""Buttons: refresh, cancel the selected pass, order a previous visitor, a car or a guest."""
from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import DomylandConfigEntry
from .api import ApiError, build_pass_request
from .entity import DomylandEntity
from .services import arrive_time, to_ha_error


async def async_setup_entry(hass: HomeAssistant, entry: DomylandConfigEntry,
                            async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    coordinator = entry.runtime_data
    # Refresh keeps the v1 unique_id so the existing entity_id survives the migration.
    async_add_entities([Refresh(coordinator, "refresh", f"{entry.entry_id}_refresh"),
                        CancelSelected(coordinator, "cancel_selected"),
                        OrderPrevious(coordinator, "order_previous"),
                        OrderCar(coordinator, "order_car"),
                        OrderGuest(coordinator, "order_guest")])


class Refresh(DomylandEntity, ButtonEntity):
    _attr_icon = "mdi:refresh"

    async def async_press(self) -> None:
        await self.coordinator.async_request_refresh()


class CancelSelected(DomylandEntity, ButtonEntity):
    _attr_icon = "mdi:cancel"

    async def async_press(self) -> None:
        coordinator = self.coordinator
        item = coordinator.find_pass(coordinator.selected_pass_id or "")
        if item is None and coordinator.selected_pass_id is None and coordinator.data["passes"]:
            item = coordinator.data["passes"][0]  # the select shows the newest by default
        if item is None:
            raise to_ha_error(ApiError("no_pass_selected"))
        if not item["active"]:
            raise to_ha_error(ApiError("pass_not_active"))
        try:
            await coordinator.async_cancel(item["id"])
        except ApiError as err:
            raise to_ha_error(err) from None


class OrderPrevious(DomylandEntity, ButtonEntity):
    """Order the visitor chosen in 'Previous visitors' for now (today)."""

    _attr_icon = "mdi:account-arrow-right"

    async def async_press(self) -> None:
        coordinator = self.coordinator
        options = coordinator.chip_options()
        chip = next((c for c in options.values() if str(c.get("id")) == coordinator.selected_chip_id),
                    None) or next(iter(options.values()), None)
        if chip is None:
            raise to_ha_error(ApiError("no_pass_selected"))
        try:
            await coordinator.async_order_chip(chip, arrive_time(None))
        except ApiError as err:
            raise to_ha_error(err) from None


class OrderCar(DomylandEntity, ButtonEntity):
    """Order a guest car from the dashboard form for now (today)."""

    _attr_icon = "mdi:car-arrow-right"

    async def async_press(self) -> None:
        coordinator = self.coordinator
        form = dict(coordinator.car_form)
        try:
            await coordinator.async_create(lambda regex: build_pass_request(
                "car", arrive=arrive_time(None), reg_number=form["number"],
                car_model=form["model"], car_type_id=form["type"], reg_regex=regex))
        except ApiError as err:
            raise to_ha_error(err) from None
        coordinator.car_form.update(number="", model="")
        coordinator.async_update_listeners()


class OrderGuest(DomylandEntity, ButtonEntity):
    """Order a pedestrian guest typed into the dashboard field, for now (today)."""

    _attr_icon = "mdi:account-arrow-right"

    async def async_press(self) -> None:
        coordinator = self.coordinator
        name = coordinator.guest_form["name"]
        try:
            await coordinator.async_create(lambda regex: build_pass_request(
                "guest", arrive=arrive_time(None), name=name))
        except ApiError as err:
            raise to_ha_error(err) from None
        coordinator.guest_form["name"] = ""
        coordinator.async_update_listeners()
