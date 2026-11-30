"""Actions, selected-pass select and buttons on a real Home Assistant core (network mocked)."""
from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.service import async_get_all_descriptions
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.domyland_ha import api
from custom_components.domyland_ha.const import DOMAIN

CLIENT = "custom_components.domyland_ha.api.DomylandClient"
SESSION = {"domyland_token": "fixture-d", "x_token": "fixture-y", "customer_ext_id": "fixture-ext",
           "place_id": "100", "building_id": "200", "app_name": "superdom-android"}
PLACE = {"id": 100, "buildingId": 200, "regNumberValidation": [{"id": 1, "regex": api.DEFAULT_REG_REGEX}]}


def parsed(pass_id, status, title="Курьер · Яндекс Доставка", icon="vendors/yandex_delivery.png"):
    return api.parse_pass({"id": pass_id, "icon": "https://static.domyland.ru/img/" + icon, "title": title,
                           "status": {"title": status}, "fields": [{"title": "Создан", "value": "19 ноября 2026 13:42"}]})


@pytest.fixture
async def setup(hass: HomeAssistant):
    await hass.config.async_set_time_zone("Europe/Moscow")
    entry = MockConfigEntry(domain=DOMAIN, version=2, unique_id="place_100", data=dict(SESSION))
    entry.add_to_hass(hass)
    passes = [parsed(31, "Ожидание"), parsed(30, "Отбыл", "Гость Тест", "v4/customer-api/icons/android/person.png")]
    mocks = {
        "fetch_passes": AsyncMock(return_value=passes),
        "fetch_place": AsyncMock(return_value=PLACE),
        "create_pass": AsyncMock(return_value=["555"]),
        "cancel_pass": AsyncMock(return_value="Отменён"),
        "fetch_chips": AsyncMock(return_value=[]),
    }
    with patch.multiple(CLIENT, **mocks):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        reg = er.async_get(hass)
        ids = {e.translation_key: e.entity_id for e in er.async_entries_for_config_entry(reg, entry.entry_id)}
        yield entry, mocks, ids


async def call(hass, name, data):
    return await hass.services.async_call(DOMAIN, name, data, blocking=True, return_response=True)


async def test_descriptions_loaded(hass, setup):
    desc = (await async_get_all_descriptions(hass))[DOMAIN]
    assert set(desc) == {"create_pass", "cancel_pass", "repeat_pass"}
    assert {"kind", "service", "reg_number", "arrive"} <= set(desc["create_pass"]["fields"])


async def test_create_courier_once_with_response(hass, setup):
    _, mocks, _ = setup
    result = await call(hass, "create_pass", {"kind": "courier", "service": "Яндекс Доставка"})
    assert result["pass_id"] == "555" and result["kind"] == "courier"
    body = mocks["create_pass"].await_args.args[0]
    assert (body["type"], body["subType"]) == (2, 3)
    assert body["passes"][0]["deliveryServiceId"] == 1
    assert mocks["create_pass"].await_count == 1


async def test_duplicate_blocked_but_rejection_allows_retry(hass, setup):
    _, mocks, _ = setup
    await call(hass, "create_pass", {"kind": "taxi", "reg_number": "А1"})
    with pytest.raises(ServiceValidationError) as err:
        await call(hass, "create_pass", {"kind": "taxi", "reg_number": "А1"})
    assert err.value.translation_key == "duplicate_request"
    assert mocks["create_pass"].await_count == 1

    mocks["create_pass"].side_effect = api.ApiError("api_rejected")
    with pytest.raises(HomeAssistantError):
        await call(hass, "create_pass", {"kind": "taxi", "reg_number": "В2"})
    mocks["create_pass"].side_effect = None
    await call(hass, "create_pass", {"kind": "taxi", "reg_number": "В2"})  # allowed after a definite rejection
    assert mocks["create_pass"].await_count == 3


async def test_unknown_outcome_blocks_blind_repeat(hass, setup):
    _, mocks, _ = setup
    mocks["create_pass"].side_effect = api.ApiError("outcome_unknown")
    with pytest.raises(HomeAssistantError) as err:
        await call(hass, "create_pass", {"kind": "guest", "name": "Тест"})
    assert err.value.translation_key == "outcome_unknown"
    with pytest.raises(ServiceValidationError):
        await call(hass, "create_pass", {"kind": "guest", "name": "Тест"})
    assert mocks["create_pass"].await_count == 1


async def test_validation_errors_send_nothing(hass, setup):
    _, mocks, _ = setup
    for data, key in (({"kind": "guest"}, "guest_name_required"),
                      ({"kind": "car", "reg_number": "БЕЗЦИФР", "car_model": "x"}, "invalid_reg_number"),
                      ({"kind": "courier", "service": "OZON",
                        "arrive": (dt_util.now() - timedelta(hours=2)).isoformat()}, "arrive_out_of_range")):
        with pytest.raises(ServiceValidationError) as err:
            await call(hass, "create_pass", data)
        assert err.value.translation_key == key
    assert mocks["create_pass"].await_count == 0


async def test_cancel_and_repeat(hass, setup):
    _, mocks, _ = setup
    assert await call(hass, "cancel_pass", {"pass_id": "31"}) == {"pass_id": "31", "status": "Отменён"}
    mocks["cancel_pass"].assert_awaited_once_with("31")
    mocks["fetch_chips"].return_value = [{"id": 30, "passTypeId": 2, "passSubTypeId": 1, "human": "Гость Тест",
                                          "comment": "", "deliveryService": None}]
    result = await call(hass, "repeat_pass", {"pass_id": "30"})
    assert result["source_pass_id"] == "30" and result["pass_id"] == "555"
    assert mocks["create_pass"].await_args.args[0]["passes"][0]["fullName"] == "Гость Тест"
    with pytest.raises(ServiceValidationError) as err:
        await call(hass, "repeat_pass", {"pass_id": "999"})
    assert err.value.translation_key == "pass_not_repeatable"


async def test_select_and_buttons(hass, setup):
    _, mocks, ids = setup
    select = hass.states.get(ids["selected_pass"])
    assert select.state.endswith("#31") and len(select.attributes["options"]) == 2
    await hass.services.async_call("button", "press", {"entity_id": ids["cancel_selected"]}, blocking=True)
    mocks["cancel_pass"].assert_awaited_once_with("31")

    other = next(o for o in select.attributes["options"] if o.endswith("#30"))
    await hass.services.async_call("select", "select_option", {"entity_id": ids["selected_pass"], "option": other},
                                   blocking=True)
    assert hass.states.get(ids["selected_pass"]).state == other
    with pytest.raises(ServiceValidationError) as err:  # finished pass cannot be cancelled
        await hass.services.async_call("button", "press", {"entity_id": ids["cancel_selected"]}, blocking=True)
    assert err.value.translation_key == "pass_not_active"
    assert "repeat_selected" not in ids


async def test_previous_visitors_and_car_form(hass: HomeAssistant):
    await hass.config.async_set_time_zone("Europe/Moscow")
    entry = MockConfigEntry(domain=DOMAIN, version=2, unique_id="place_100", data=dict(SESSION))
    entry.add_to_hass(hass)
    reg = er.async_get(hass)
    stale = reg.async_get_or_create("button", DOMAIN, f"{entry.entry_id}_repeat_selected", config_entry=entry)
    chips = [
        {"id": 1, "passTypeId": 2, "passSubTypeId": 1, "title": "Тест HA Пеший", "human": "Тест HA Пеший"},
        {"id": 2, "passTypeId": 2, "passSubTypeId": 3, "title": "ВкусВилл",
         "deliveryService": {"id": 11, "title": "ВкусВилл"}, "comment": ""},
        {"id": 3, "passTypeId": 1, "passSubTypeId": 2, "title": "Model · A111AA77", "regNumber": "A111AA77",
         "carModel": "Model", "carType": {"id": 1}, "regNumberType": 1, "comment": ""},
    ]
    mocks = {"fetch_passes": AsyncMock(return_value=[]), "fetch_place": AsyncMock(return_value=PLACE),
             "create_pass": AsyncMock(return_value=["777"]), "fetch_chips": AsyncMock(return_value=chips)}
    with patch.multiple(CLIENT, **mocks):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert reg.async_get(stale.entity_id) is None
        ids = {e.translation_key: e.entity_id for e in er.async_entries_for_config_entry(reg, entry.entry_id)}
        visitors = hass.states.get(ids["previous_visitor"])
        assert visitors.attributes["options"] == ["Курьер: ВкусВилл", "Авто: Model · A111AA77"]  # test entry hidden

        await hass.services.async_call("select", "select_option",
                                       {"entity_id": ids["previous_visitor"], "option": "Авто: Model · A111AA77"},
                                       blocking=True)
        await hass.services.async_call("button", "press", {"entity_id": ids["order_previous"]}, blocking=True)
        body = mocks["create_pass"].await_args.args[0]
        assert (body["type"], body["subType"], body["passes"][0]["regNumber"]) == (1, 2, "A111AA77")
        assert mocks["fetch_chips"].await_count == 2  # refetched after the order

        # Car form: empty plate is rejected without sending anything.
        with pytest.raises(ServiceValidationError):
            await hass.services.async_call("button", "press", {"entity_id": ids["order_car"]}, blocking=True)
        await hass.services.async_call("text", "set_value", {"entity_id": ids["car_number"], "value": " в 777 ок 77 "},
                                       blocking=True)
        await hass.services.async_call("text", "set_value", {"entity_id": ids["car_model"], "value": "Kia"},
                                       blocking=True)
        await hass.services.async_call("select", "select_option",
                                       {"entity_id": ids["car_type"], "option": "Мотоцикл"}, blocking=True)
        await hass.services.async_call("button", "press", {"entity_id": ids["order_car"]}, blocking=True)
        await hass.async_block_till_done()
        visitor = mocks["create_pass"].await_args.args[0]["passes"][0]
        assert (visitor["regNumber"], visitor["carModel"], visitor["carTypeId"]) == ("В777ОК77", "Kia", 6)
        assert mocks["create_pass"].await_count == 2
        assert hass.states.get(ids["car_number"]).state == ""  # cleared after success


async def test_401_on_write_starts_reauth(hass, setup):
    _, mocks, _ = setup
    mocks["create_pass"].side_effect = api.InvalidAuth("authorization_rejected")
    with pytest.raises(HomeAssistantError) as err:
        await call(hass, "create_pass", {"kind": "courier", "service": "OZON"})
    assert err.value.translation_key == "authorization_rejected"
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress()
    assert any(f["context"]["source"] == config_entries.SOURCE_REAUTH for f in flows)


async def test_guest_form(hass: HomeAssistant, setup):
    _, mocks, ids = setup
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call("button", "press", {"entity_id": ids["order_guest"]}, blocking=True)
    assert err.value.translation_key == "guest_name_required"
    assert mocks["create_pass"].await_count == 0
    await hass.services.async_call("text", "set_value", {"entity_id": ids["guest_name"], "value": "  Тест Гостевой "},
                                   blocking=True)
    await hass.services.async_call("button", "press", {"entity_id": ids["order_guest"]}, blocking=True)
    await hass.async_block_till_done()
    body = mocks["create_pass"].await_args.args[0]
    assert (body["type"], body["subType"], body["passes"][0]["fullName"]) == (2, 1, "Тест Гостевой")
    assert hass.states.get(ids["guest_name"]).state == ""
