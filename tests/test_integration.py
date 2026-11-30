"""Integration tests on a real Home Assistant core; Yandex/Domyland network is mocked."""
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.domyland_ha import api
from custom_components.domyland_ha.const import DOMAIN

CF = "custom_components.domyland_ha.config_flow"
LINK = "https://passport.yandex.ru/am/push/qrsecure?track_id=fixture"
ACCOUNT = "test.user@yandex.ru"
IDENTITY = {"display_login": "test.user", "normalized_display_login": "test-user",
            "native_default_email": ACCOUNT}
OTHER = {"display_login": "other.user", "native_default_email": "other.user@yandex.ru"}
SESSION = {"domyland_token": "fixture-d", "x_token": "fixture-y", "customer_ext_id": "fixture-ext",
           "place_id": "100", "building_id": "200", "app_name": "superdom-android"}
PLACE = {"id": 100, "buildingId": 200, "appName": "superdom-android", "placeTypeTitle": "Квартира",
         "address": "ул. Тестовая, 1, кв. 1"}
MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября",
          "октября", "ноября", "декабря"]


def stamp(dt: datetime) -> str:
    dt = dt.astimezone(api.SERVER_TZ)
    return f"{dt.day} {MONTHS[dt.month - 1]} {dt.year} {dt:%H:%M}"


def raw_item(pass_id, icon, title, status, *events):
    return {"id": pass_id, "icon": "https://static.domyland.ru/img/" + icon, "title": title,
            "subtitle": "Срок действия : Сегодня", "status": {"title": status, "color": "gray"},
            "fields": [{"title": t, "value": v} for t, v in events]}


def passes(*raw):
    result = [api.parse_pass(r) for r in raw]
    return sorted(result, key=lambda p: int(p["id"]), reverse=True)


@pytest.fixture
def qr():
    async def fake_start(self):
        self.link = LINK
        return LINK

    check = AsyncMock(return_value=None)
    with patch(f"{CF}.YandexQrLogin.start", fake_start), patch(f"{CF}.YandexQrLogin.check", check), \
         patch(f"{CF}.YandexQrLogin.expired", new=property(lambda self: self.link is None)), \
         patch(f"{CF}.YandexQrLogin.account", IDENTITY):
        yield check


async def start_user_flow(hass, account=ACCOUNT):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert result["step_id"] == "user"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"account": account})
    assert result["step_id"] == "qr"
    return result


@pytest.fixture
async def moscow(hass: HomeAssistant):
    await hass.config.async_set_time_zone("Europe/Moscow")


async def test_qr_form_serializes_and_creates_entry(hass, hass_client, qr, moscow):
    assert await async_setup_component(hass, "config", {})
    client = await hass_client()
    resp = await client.post("/api/config/config_entries/flow", json={"handler": DOMAIN})
    assert resp.status == 200, await resp.text()
    body = await resp.json()
    assert body["step_id"] == "user" and body["data_schema"][0]["name"] == "account"
    flow_id = body["flow_id"]
    resp = await client.post(f"/api/config/config_entries/flow/{flow_id}", json={"account": " a b "})
    body = await resp.json()
    assert body["step_id"] == "user" and body["errors"] == {"account": "invalid_account"}
    assert qr.await_count == 0
    resp = await client.post(f"/api/config/config_entries/flow/{flow_id}", json={"account": ACCOUNT})
    assert resp.status == 200, await resp.text()
    body = await resp.json()
    assert body["step_id"] == "qr"
    assert body["data_schema"][0]["selector"]["qr_code"]["data"] == LINK
    assert body["description_placeholders"] == {"link": LINK, "account": ACCOUNT}

    result = await hass.config_entries.flow.async_configure(flow_id, {})
    assert result["type"] is FlowResultType.FORM and result["errors"] == {"base": "not_confirmed"}

    qr.return_value = "fixture-y"
    with patch(f"{CF}.exchange_yandex_token", AsyncMock(return_value="fixture-d")) as ex, \
         patch(f"{CF}.fetch_places", AsyncMock(return_value=[PLACE])), \
         patch("custom_components.domyland_ha.api.DomylandClient.fetch_passes", AsyncMock(return_value=[])):
        result = await hass.config_entries.flow.async_configure(flow_id, {})
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert ex.await_count == 1
    entry = result["result"]
    assert entry.unique_id == "place_100" and entry.version == 2
    assert set(entry.data) == set(SESSION) | {"place_title", "account"}
    assert entry.data["account"] == ACCOUNT
    assert entry.data["place_id"] == "100" and entry.data["domyland_token"] == "fixture-d"
    assert entry.state is ConfigEntryState.LOADED


async def test_multiple_places_choose_one(hass, qr, moscow):
    qr.return_value = "fixture-y"
    second = {**PLACE, "id": 101, "placeTypeTitle": "Машиноместо"}
    with patch(f"{CF}.exchange_yandex_token", AsyncMock(return_value="fixture-d")), \
         patch(f"{CF}.fetch_places", AsyncMock(return_value=[PLACE, second])), \
         patch("custom_components.domyland_ha.api.DomylandClient.fetch_passes", AsyncMock(return_value=[])):
        result = await start_user_flow(hass)
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        assert result["step_id"] == "place"
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"place": "101"})
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "place_101"


async def test_exchange_failure_aborts_without_retry(hass, qr, moscow):
    qr.return_value = "fixture-y"
    with patch(f"{CF}.exchange_yandex_token", AsyncMock(side_effect=api.ApiError("network_error"))) as ex:
        result = await start_user_flow(hass)
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "exchange_failed"
    assert ex.await_count == 1


async def test_reauth_updates_tokens(hass, qr, moscow):
    entry = MockConfigEntry(domain=DOMAIN, version=2, unique_id="place_100",
                            data={**SESSION, "place_title": "Квартира"})
    entry.add_to_hass(hass)
    qr.return_value = "new-y"
    with patch(f"{CF}.exchange_yandex_token", AsyncMock(return_value="new-d")), \
         patch(f"{CF}.fetch_places", AsyncMock(return_value=[PLACE])), \
         patch("custom_components.domyland_ha.api.DomylandClient.fetch_passes", AsyncMock(return_value=[])):
        result = await entry.start_reauth_flow(hass)
        assert result["step_id"] == "reauth_confirm"
        assert qr.await_count == 0
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"account": ACCOUNT})
        assert result["step_id"] == "qr"
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "reauth_successful"
    assert entry.data["domyland_token"] == "new-d" and entry.data["x_token"] == "new-y"
    assert entry.data["customer_ext_id"] != "fixture-ext" and entry.data["account"] == ACCOUNT


async def test_other_account_needs_explicit_choice(hass, qr, moscow):
    qr.return_value = "fixture-y"
    exchange = AsyncMock(return_value="fixture-d")
    with patch(f"{CF}.YandexQrLogin.account", OTHER), patch(f"{CF}.exchange_yandex_token", exchange), \
         patch(f"{CF}.fetch_places", AsyncMock(return_value=[PLACE])), \
         patch("custom_components.domyland_ha.api.DomylandClient.fetch_passes", AsyncMock(return_value=[])):
        result = await start_user_flow(hass)
        flow_id = result["flow_id"]
        result = await hass.config_entries.flow.async_configure(flow_id, {})
        assert result["type"] is FlowResultType.MENU and result["step_id"] == "account_mismatch"
        assert result["description_placeholders"] == {"account": ACCOUNT, "confirmed": "other.user@yandex.ru"}
        assert exchange.await_count == 0  # nothing sent to Domyland before the choice
        result = await hass.config_entries.flow.async_configure(flow_id, {"next_step_id": "change_account"})
        assert result["step_id"] == "user" and exchange.await_count == 0
        result = await hass.config_entries.flow.async_configure(flow_id, {"account": "other.user"})
        assert result["step_id"] == "qr"
        result = await hass.config_entries.flow.async_configure(flow_id, {})
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY and exchange.await_count == 1
    assert result["result"].data["account"] == "other.user"


async def test_other_account_continue(hass, qr, moscow):
    qr.return_value = "fixture-y"
    with patch(f"{CF}.YandexQrLogin.account", OTHER), \
         patch(f"{CF}.exchange_yandex_token", AsyncMock(return_value="fixture-d")) as ex, \
         patch(f"{CF}.fetch_places", AsyncMock(return_value=[PLACE])), \
         patch("custom_components.domyland_ha.api.DomylandClient.fetch_passes", AsyncMock(return_value=[])):
        result = await start_user_flow(hass)
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": "use_confirmed"})
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY and ex.await_count == 1
    assert result["result"].data["account"] == "other.user@yandex.ru"


async def test_options_menu_relogin(hass, qr, moscow):
    entry = MockConfigEntry(domain=DOMAIN, version=2, unique_id="place_100",
                            data={**SESSION, "account": ACCOUNT})
    entry.add_to_hass(hass)
    qr.return_value = "new-y"
    with patch("custom_components.domyland_ha.api.DomylandClient.fetch_passes", AsyncMock(return_value=[])):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        old_coordinator = entry.runtime_data
        result = await hass.config_entries.options.async_init(entry.entry_id)
        assert result["type"] is FlowResultType.MENU and result["menu_options"] == ["relogin", "polling"]
        result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "relogin"})
        assert result["step_id"] == "relogin"
        key = next(iter(result["data_schema"].schema))
        assert key.description == {"suggested_value": ACCOUNT}  # prefilled from the entry
        result = await hass.config_entries.options.async_configure(result["flow_id"], {"account": ACCOUNT})
        assert result["step_id"] == "qr"
        with patch(f"{CF}.exchange_yandex_token", AsyncMock(return_value="new-d")) as ex, \
             patch(f"{CF}.fetch_places", AsyncMock(return_value=[PLACE])):
            result = await hass.config_entries.options.async_configure(result["flow_id"], {})
            await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "relogin_successful"
    assert ex.await_count == 1
    assert entry.data["domyland_token"] == "new-d" and entry.data["x_token"] == "new-y"
    assert entry.data["place_id"] == "100" and entry.data["account"] == ACCOUNT
    assert entry.state is ConfigEntryState.LOADED and entry.runtime_data is not old_coordinator


async def test_options_relogin_wrong_place_keeps_session(hass, qr, moscow):
    entry = MockConfigEntry(domain=DOMAIN, version=2, unique_id="place_100", data=dict(SESSION))
    entry.add_to_hass(hass)
    qr.return_value = "new-y"
    with patch("custom_components.domyland_ha.api.DomylandClient.fetch_passes", AsyncMock(return_value=[])):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        result = await hass.config_entries.options.async_init(entry.entry_id)
        result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "relogin"})
        result = await hass.config_entries.options.async_configure(result["flow_id"], {"account": ACCOUNT})
        with patch(f"{CF}.exchange_yandex_token", AsyncMock(return_value="new-d")), \
             patch(f"{CF}.fetch_places", AsyncMock(return_value=[{**PLACE, "id": 999}])):
            result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "place_not_available"
    assert entry.data == SESSION


async def test_migration_v1_keeps_button_and_drops_test_sensors(hass, moscow):
    entry = MockConfigEntry(domain=DOMAIN, version=1, unique_id="sha-old",
                            data={**SESSION, "watched_passes": [{"id": "12345678", "label": "Пешеходный тест"}]})
    entry.add_to_hass(hass)
    reg = er.async_get(hass)
    old_sensor = reg.async_get_or_create("sensor", DOMAIN, f"{entry.entry_id}_pass_12345678",
                                         config_entry=entry, suggested_object_id="domilend_ha_peshekhodnyi_test")
    button = reg.async_get_or_create("button", DOMAIN, f"{entry.entry_id}_refresh",
                                     config_entry=entry, suggested_object_id="domilend_ha_obnovit_propuska")
    with patch("custom_components.domyland_ha.api.DomylandClient.fetch_passes", AsyncMock(return_value=[])):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert entry.version == 2 and entry.unique_id == "place_100"
    assert "watched_passes" not in entry.data
    assert reg.async_get(old_sensor.entity_id) is None
    assert hass.states.get(button.entity_id) is not None


async def test_entities_and_events(hass, moscow):
    entry = MockConfigEntry(domain=DOMAIN, version=2, unique_id="place_100",
                            data={**SESSION, "place_title": "Квартира"})
    entry.add_to_hass(hass)
    now = datetime.now(api.SERVER_TZ)
    old = raw_item(10, "vendors/yandex_delivery.png", "Курьер · Яндекс Доставка", "Отбыл",
                   ("Создан", stamp(now - timedelta(days=2))), ("Прибыл", stamp(now - timedelta(days=2, minutes=-20))),
                   ("Отбыл", stamp(now - timedelta(days=2, minutes=-25))))
    car = raw_item(11, "v4/customer-api/icons/android/car_default.png", "Kia Rio · А123БВ777", "Ожидание",
                   ("Создан", stamp(now - timedelta(minutes=5))))
    fetch = AsyncMock(return_value=passes(old, car))
    with patch("custom_components.domyland_ha.api.DomylandClient.fetch_passes", fetch):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        reg = er.async_get(hass)
        ids = {e.translation_key: e.entity_id for e in er.async_entries_for_config_entry(reg, entry.entry_id)}
        last = hass.states.get(ids["last_pass"])
        assert last.state == "Ожидание"
        assert last.attributes["title"] == "Kia Rio · А123БВ777"
        assert last.attributes["kind"] == "car"
        assert last.attributes["entity_picture"].endswith("car_default.png")
        assert hass.states.get(ids["active_passes"]).state == "1"
        assert hass.states.get(ids["passes_today"]).state == "1"
        assert len(hass.states.get(ids["passes_today"]).attributes["recent"]) == 2
        arrival = hass.states.get(ids["last_arrival"])
        assert arrival.state != "unknown" and arrival.attributes["service"] == "Яндекс Доставка"
        event = hass.states.get(ids["pass_event"])
        assert event.state == "unknown"  # first run seeds history, fires nothing

        car_arrived = raw_item(11, "v4/customer-api/icons/android/car_default.png", "Kia Rio · А123БВ777",
                               "Прибыл", ("Создан", stamp(now - timedelta(minutes=5))),
                               ("Принят", stamp(now - timedelta(minutes=4))), ("Прибыл", stamp(now)))
        fetch.return_value = passes(old, car_arrived)
        changes = []
        hass.bus.async_listen("state_changed", lambda e: changes.append(e)
                              if e.data["entity_id"] == ids["pass_event"] else None)
        await hass.services.async_call("button", "press", {"entity_id": ids["refresh"]}, blocking=True)
        await hass.async_block_till_done()
        types = [c.data["new_state"].attributes["event_type"] for c in changes]
        assert types == ["accepted", "arrived"]
        event = hass.states.get(ids["pass_event"])
        assert event.attributes["title"] == "Kia Rio · А123БВ777" and event.attributes["kind"] == "car"
        assert hass.states.get(ids["last_arrival"]).attributes["pass_id"] == "11"

        changes.clear()
        await hass.services.async_call("button", "press", {"entity_id": ids["refresh"]}, blocking=True)
        await hass.async_block_till_done()
        assert changes == []  # no duplicates

    # Restart: stored history prevents replay.
    with patch("custom_components.domyland_ha.api.DomylandClient.fetch_passes", AsyncMock(return_value=passes(old, car_arrived))):
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    assert hass.states.get(ids["pass_event"]).attributes.get("event_type") in (None, "arrived")
    assert hass.states.get(ids["last_arrival"]).attributes["pass_id"] == "11"


async def test_options_change_interval(hass, moscow):
    entry = MockConfigEntry(domain=DOMAIN, version=2, unique_id="place_100", data=dict(SESSION))
    entry.add_to_hass(hass)
    with patch("custom_components.domyland_ha.api.DomylandClient.fetch_passes", AsyncMock(return_value=[])):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        result = await hass.config_entries.options.async_init(entry.entry_id)
        assert result["step_id"] == "init"
        result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "polling"})
        assert result["step_id"] == "polling"
        result = await hass.config_entries.options.async_configure(result["flow_id"], {"scan_interval": 120})
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.runtime_data.update_interval == timedelta(seconds=120)


async def test_401_starts_reauth(hass, moscow):
    entry = MockConfigEntry(domain=DOMAIN, version=2, unique_id="place_100", data=dict(SESSION))
    entry.add_to_hass(hass)
    with patch("custom_components.domyland_ha.api.DomylandClient.fetch_passes",
               AsyncMock(side_effect=api.InvalidAuth("authorization_rejected"))):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = [f for f in hass.config_entries.flow.async_progress()
             if f["context"]["source"] == config_entries.SOURCE_REAUTH]
    # Waits for the user; no QR/network request until they open it.
    assert len(flows) == 1 and flows[0]["step_id"] == "reauth_confirm"
