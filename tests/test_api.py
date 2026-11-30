import importlib.util
from datetime import datetime, timedelta
from pathlib import Path
from types import MappingProxyType
import unittest
from unittest.mock import AsyncMock, patch

path = Path(__file__).resolve().parents[1] / "custom_components/domyland_ha/api.py"
spec = importlib.util.spec_from_file_location("domyland_ha_test_api", path)
api = importlib.util.module_from_spec(spec)
spec.loader.exec_module(api)

ICONS = "https://static.domyland.ru/img/"


def config():
    return {"domyland_token": "fixture-d-token", "x_token": "fixture-y-token",
            "customer_ext_id": "fixture-ext", "place_id": "100", "building_id": "200",
            "app_name": "superdom-android"}


def item(pass_id, icon, title, status, *events, comment=None):
    fields = [{"title": t, "value": v} for t, v in events]
    if comment:
        fields.append({"title": "Комментарий", "value": comment})
    return {"id": pass_id, "icon": ICONS + icon, "title": title, "subtitle": "Срок действия : 19 Ноября",
            "status": {"title": status, "color": "gray"}, "fields": fields, "entityType": "pass"}


class TestParsing(unittest.TestCase):
    def test_server_time(self):
        value = api.parse_server_time("19 ноября 2026 13:42")
        self.assertEqual((value.year, value.month, value.day, value.hour, value.minute), (2026, 11, 19, 13, 42))
        self.assertEqual(value.utcoffset(), timedelta(hours=3))
        self.assertIsNone(api.parse_server_time("Сегодня"))
        self.assertIsNone(api.parse_server_time("31 февраля 2026 10:00"))

    def test_kinds_from_icons(self):
        cases = [("vendors/yandex_delivery.png", "Курьер · Яндекс Доставка", "courier", "Яндекс Доставка", "yandex_delivery"),
                 ("vendors/default/delivery.png", "Курьер · ВкусВилл", "courier", "ВкусВилл", None),
                 ("v4/customer-api/icons/android/courier.png", "Курьер · Самокат", "courier", "Самокат", None),
                 ("v4/customer-api/icons/android/car_default.png", "Kia Rio · А123БВ777", "car", None, None),
                 ("v4/customer-api/icons/android/person.png", "Иванов Иван", "guest", None, None)]
        for icon, title, kind, service, vendor in cases:
            parsed = api.parse_pass(item(1, icon, title, "Отбыл"))
            self.assertEqual((parsed["kind"], parsed["service"], parsed["vendor"]), (kind, service, vendor), icon)
            self.assertEqual(parsed["title"], title)

    def test_history_comment_active_and_icon_origin(self):
        parsed = api.parse_pass(item(7, "v4/customer-api/icons/android/courier.png", "Курьер", "Принят",
                                     ("Создан", "19 ноября 2026 13:42"), ("Принят", "19 ноября 2026 13:43"),
                                     comment="Позвонить"))
        self.assertTrue(parsed["active"])
        self.assertEqual([h["type"] for h in parsed["history"]], ["created", "accepted"])
        self.assertEqual(parsed["comment"], "Позвонить")
        self.assertEqual(parsed["created"], "2026-11-19T13:42:00+03:00")
        foreign = item(8, "x.png", "Курьер", "Отбыл")
        foreign["icon"] = "https://evil.invalid/x.png"
        self.assertIsNone(api.parse_pass(foreign)["icon"])
        self.assertFalse(api.parse_pass(foreign)["active"])
        self.assertIsNone(api.parse_pass({"id": "not-a-number"}))


class TestEvents(unittest.TestCase):
    now = datetime(2026, 11, 19, 13, 50, tzinfo=api.SERVER_TZ)

    def passes(self, *events):
        return [api.parse_pass(item(5, "v4/customer-api/icons/android/courier.png", "Курьер", "Прибыл", *events))]

    def test_seed_fires_nothing_then_new_events_fire_once(self):
        first = self.passes(("Создан", "19 ноября 2026 13:42"))
        events, seen, _ = api.detect_events({}, first, seed=True, now=self.now)
        self.assertEqual(events, [])
        second = self.passes(("Создан", "19 ноября 2026 13:42"), ("Прибыл", "19 ноября 2026 13:49"))
        events, seen, arrival = api.detect_events(seen, second, seed=False, now=self.now)
        self.assertEqual([e["entry"]["type"] for e in events], ["arrived"])
        self.assertEqual(arrival["when"].minute, 49)
        events, _, _ = api.detect_events(seen, second, seed=False, now=self.now)
        self.assertEqual(events, [])

    def test_stale_events_recorded_but_not_fired(self):
        old = self.passes(("Создан", "18 ноября 2026 09:00"), ("Прибыл", "18 ноября 2026 09:30"))
        events, seen, arrival = api.detect_events({}, old, seed=False, now=self.now)
        self.assertEqual(events, [])
        self.assertEqual(len(seen["5"]), 2)
        self.assertEqual(arrival["when"].day, 18)

    def test_seen_map_is_bounded(self):
        seen = {str(i): ["Создан|x"] for i in range(300)}
        _, seen, _ = api.detect_events(seen, [], seed=False, now=self.now)
        self.assertEqual(len(seen), 200)
        self.assertIn("299", seen)


class TestClient(unittest.IsolatedAsyncioTestCase):
    async def test_mapping_proxy_config_accepted(self):
        client = api.DomylandClient(None, MappingProxyType({**config(), "place_title": "x"}))
        self.assertIsInstance(client.config, dict)
        self.assertNotIn("place_title", client.config)
        with self.assertRaises(api.ApiError):
            api.validate_config(["not", "a", "mapping"])

    async def test_header_injection_rejected(self):
        data = config()
        data["domyland_token"] += "\r\nInjected: value"
        with self.assertRaises(api.ApiError):
            api.validate_config(data)

    async def test_unexpected_endpoint_rejected_before_network(self):
        client = api.DomylandClient(None, config())
        with self.assertRaises(api.ApiError):
            await client.get("https://untrusted.invalid/")

    async def test_fetch_passes_sorted_newest_first_single_page(self):
        client = api.DomylandClient(None, config())
        page = {"items": [item(3, "x/person.png", "A", "Отбыл"), item(9, "x/person.png", "B", "Ожидание")],
                "nextRow": 10}
        with patch.object(client, "get", AsyncMock(return_value=page)) as get:
            passes = await client.fetch_passes()
        self.assertEqual([p["id"] for p in passes], ["9", "3"])
        get.assert_awaited_once_with("/v2/pass", {"fromRow": 0})

    async def test_qr_link_origin_checked(self):
        self.assertTrue(api.checked_qr_url("https://passport.yandex.ru/am/push/qrsecure?track_id=x"))
        for bad in ("http://passport.yandex.ru/x", "https://evil.invalid/x", "https://u:p@yandex.ru/", None):
            with self.assertRaises(api.ApiError):
                api.checked_qr_url(bad)

    async def test_exchange_without_token_is_scenario_error(self):
        with patch.object(api, "_request", AsyncMock(return_value={"data": {"payload": {"screen": {}}}})):
            with self.assertRaises(api.ApiError) as ctx:
                await api.exchange_yandex_token(None, "y", "ext")
        self.assertEqual(str(ctx.exception), "domyland_scenario_required")

    async def test_account_validation_and_matching(self):
        for good in ("test.user", " Test-User@yandex.ru ", "x@example.com", "+70000000000"):
            self.assertEqual(api.normalize_account(good), good.strip())
        for bad in ("", "a b", "a@b", "x" * 101, None):
            with self.assertRaises(ValueError):
                api.normalize_account(bad)
        identity = {"display_login": "test.user", "native_default_email": "test.user@yandex.ru"}
        for same in ("test.user", "TEST-USER", "test.user@ya.ru", "test-user@yandex.ru"):
            self.assertTrue(api.account_matches(same, identity), same)
        for other in ("test_user", "test.user@example.com", "testuser"):
            self.assertFalse(api.account_matches(other, identity), other)
        self.assertIsNone(api.account_matches("test.user", {}))
        self.assertEqual(api.account_label(identity), "test.user@yandex.ru")

    async def test_qr_check_keeps_only_login_fields(self):
        login = api.YandexQrLogin(type("S", (), {"cookie_jar": []})())
        login.link, login.created = "https://passport.yandex.ru/x", api.time.monotonic()
        login._auth, login._headers = {"track_id": "t"}, {}
        info = {"status": "ok", "uid": 1, "display_login": "test.user", "firstname": "Иван",
                "native_default_email": "test.user@yandex.ru", "avatar_url": "https://x"}
        replies = [{"state": "otp_auth_finished", "trackId": "t2"}, "", {"access_token": "xt"}, info]
        with patch.object(api, "_request", AsyncMock(side_effect=replies)):
            self.assertEqual(await login.check(), "xt")
        self.assertEqual(dict(login.account), {"display_login": "test.user",
                                               "native_default_email": "test.user@yandex.ru"})
        self.assertEqual(api.YandexQrLogin.account, {})


class TestCreateRequests(unittest.TestCase):
    arrive = datetime(2026, 11, 20, 10, 0, tzinfo=api.SERVER_TZ)

    def test_kinds_match_android_pairs_and_fields(self):
        cases = {
            "guest": ({"name": " Тест Гость "}, (2, 1), {"fullName": "Тест Гость"}),
            "courier": ({"service": "яндекс доставка"}, (2, 3), {"deliveryServiceId": 1}),
            "delivery_car": ({"service": "Своя служба", "reg_number": "а 123 бв 77"}, (1, 4),
                             {"deliveryServiceCustomName": "Своя служба", "regNumber": "А123БВ77"}),
            "taxi": ({"reg_number": "X1"}, (1, 5), {"regNumber": "X1"}),
            "car": ({"reg_number": "ТЕСТ001", "car_model": "Тест", "car_type_id": 1}, (1, 2),
                    {"regNumber": "ТЕСТ001", "carModel": "Тест", "carTypeId": 1,
                     "regNumberTypeId": 1, "needParking": False}),
        }
        for kind, (kwargs, pair, expected) in cases.items():
            body = api.build_pass_request(kind, arrive=self.arrive, entity_id="e", **kwargs)
            self.assertEqual((body["type"], body["subType"]), pair, kind)
            self.assertEqual(body["passes"], [{"entityId": "e", **expected}], kind)
            self.assertEqual(body["arriveDate"], int(self.arrive.timestamp()))
            self.assertEqual(body["comment"], "")

    def test_validation(self):
        bad = [("guest", {}), ("courier", {}), ("car", {"reg_number": "ABC", "car_model": "x"}),
               ("car", {"reg_number": "A1", "car_model": "x", "car_type_id": 99}),
               ("taxi", {"reg_number": "ABC"}), ("plane", {})]
        for kind, kwargs in bad:
            with self.assertRaises(api.ApiError, msg=kind):
                api.build_pass_request(kind, arrive=self.arrive, **kwargs)
        with self.assertRaises(api.ApiError):
            api.build_pass_request("taxi", arrive=datetime(2026, 11, 20), reg_number="A1")

    def test_repeat_from_chip(self):
        car_chip = {"id": 5, "passTypeId": 1, "passSubTypeId": 2, "human": "", "regNumber": "A111AA77",
                    "carModel": "Model", "carType": {"id": 1, "title": "Легковой"}, "regNumberType": 1,
                    "needParking": False, "parkingPlace": None, "comment": "old", "deliveryService": None}
        body = api.request_from_chip(car_chip, arrive=self.arrive)
        self.assertEqual((body["type"], body["subType"], body["comment"]), (1, 2, "old"))
        courier_chip = {"id": 6, "passTypeId": 2, "passSubTypeId": 3, "comment": "",
                        "deliveryService": {"id": None, "title": "вода"}}
        body = api.request_from_chip(courier_chip, arrive=self.arrive, comment="new")
        self.assertEqual(body["passes"][0]["deliveryServiceCustomName"], "вода")
        self.assertEqual(body["comment"], "new")
        with self.assertRaises(api.ApiError):
            api.request_from_chip({"passSubTypeId": 9}, arrive=self.arrive)

    def test_fingerprint_ignores_random_entity_id(self):
        a = api.build_pass_request("courier", arrive=self.arrive, service="OZON")
        b = api.build_pass_request("courier", arrive=self.arrive, service="OZON")
        self.assertNotEqual(a["passes"][0]["entityId"], b["passes"][0]["entityId"])
        self.assertEqual(api.request_fingerprint(a), api.request_fingerprint(b))


class TestWrites(unittest.IsolatedAsyncioTestCase):
    async def test_post_allowlist_and_unknown_outcome(self):
        client = api.DomylandClient(None, config())
        for path in ("/v2/pass/1/delete", "/auth/yandex/scenario", "/v2/pass/x/cancel"):
            with self.assertRaises(api.ApiError):
                await client._post(path)
        with patch.object(api, "_request", AsyncMock(side_effect=api.ApiError("network_error"))) as req:
            with self.assertRaises(api.ApiError) as ctx:
                await client.create_pass({"type": 2})
        self.assertEqual(str(ctx.exception), "outcome_unknown")
        self.assertEqual(req.await_count, 1)

    async def test_create_and_cancel_parse(self):
        client = api.DomylandClient(None, config())
        with patch.object(api, "_request", AsyncMock(return_value={"success": True, "data": {"items": [{"id": 42}]}})):
            self.assertEqual(await client.create_pass({}), ["42"])
        with patch.object(api, "_request", AsyncMock(return_value={"success": True, "data": {"items": []}})):
            with self.assertRaises(api.ApiError):
                await client.create_pass({})
        with patch.object(api, "_request", AsyncMock(return_value={"success": True, "data": {"status": {"title": "Отменён"}}})) as req:
            self.assertEqual(await client.cancel_pass("42"), "Отменён")
        self.assertEqual(req.await_args.args[2], api.API_URL + "/v2/pass/42/cancel")


if __name__ == "__main__":
    unittest.main()
