"""Domyland cloud client: Yandex QR login, read-only pass list and pass parsing.

This module has no Home Assistant imports so it can be tested offline.
Errors carry fixed, credential-free codes. Nothing here logs request or
response bodies.
"""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
import json
import re
import secrets
import time
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import aiohttp

API_URL = "https://customer-api.domyland.ru"
PASSPORT = "https://passport.yandex.ru"
MOBILE = "https://mobileproxy.passport.yandex.net"
# Public Yandex Passport application pair, as published in AlexxIT/YandexStation
# (MIT, see NOTICE.md). It identifies the client app, not the user.
PASSPORT_CLIENT_ID = "c0ebe342af7d48fbbbfcf2d2eedb8f9e"
PASSPORT_CLIENT_SECRET = "ad0a908f0aa341a182a37ecd75bc319e"

APP_VERSION = "4.26.0"
DEFAULT_APP_NAME = "superdom-android"
SERVER_TZ = ZoneInfo("Europe/Moscow")
MAX_BODY = 1_000_000
QR_TTL = 600
READ_ENDPOINTS = frozenset({"/current-customer/places", "/v2/pass", "/v2/pass/chips"})

EVENT_TYPES = {
    "Создан": "created", "Принят": "accepted", "Прибыл": "arrived",
    "Отбыл": "departed", "Отменён": "cancelled", "Отменен": "cancelled",
}
FINAL_STATUSES = frozenset({
    "Отбыл", "Отменён", "Отменен", "Истёк", "Истек", "Завершён", "Завершен",
    "Удалён", "Удален", "Просрочен", "Аннулирован",
})
KIND_LABELS = {"courier": "Курьер", "car": "Автомобиль", "guest": "Гость", "other": "Пропуск"}
MONTHS = {
    "января": 1, "февраля": 2, "марта": 3, "апреля": 4, "мая": 5, "июня": 6,
    "июля": 7, "августа": 8, "сентября": 9, "октября": 10, "ноября": 11, "декабря": 12,
}
SESSION_KEYS = ("domyland_token", "x_token", "customer_ext_id", "place_id", "building_id", "app_name")


class ApiError(Exception):
    """Fixed, credential-free error code."""


class InvalidAuth(ApiError):
    """The server rejected authorization."""


class QrExpired(ApiError):
    """The QR login session is older than its lifetime."""


async def _request(session: aiohttp.ClientSession, method: str, url: str, *,
                   text: bool = False, **kwargs):
    """One HTTP exchange with bounded body, no redirects and fixed error codes."""
    try:
        async with session.request(method, url, allow_redirects=False,
                                   timeout=aiohttp.ClientTimeout(total=20), **kwargs) as response:
            if response.status == 401:
                raise InvalidAuth("authorization_rejected")
            if response.status != 200:
                raise ApiError(f"http_{response.status}")
            raw = bytearray()
            async for chunk in response.content.iter_chunked(65536):
                raw.extend(chunk)
                if len(raw) > MAX_BODY:
                    raise ApiError("response_too_large")
    except (aiohttp.ClientError, TimeoutError):
        raise ApiError("network_error") from None
    if text:
        try:
            return raw.decode("utf-8")
        except UnicodeError:
            raise ApiError("invalid_text") from None
    try:
        body = json.loads(raw)
    except (ValueError, UnicodeError):
        raise ApiError("invalid_json") from None
    if not isinstance(body, dict):
        raise ApiError("unexpected_json_shape")
    return body


def _clean(value, limit: int = 200) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value[:limit] if value else None


def validate_config(data: Mapping) -> dict:
    """Validate stored session parameters. ConfigEntry.data is a MappingProxyType."""
    if not isinstance(data, Mapping):
        raise ApiError("invalid_session")
    result = {}
    for key in SESSION_KEYS:
        value = data.get(key)
        if not isinstance(value, str) or not value or "\r" in value or "\n" in value:
            raise ApiError("invalid_session")
        result[key] = value
    return result


def domyland_headers(*, token: str | None, x_token: str, customer_ext_id: str,
                     app_name: str = DEFAULT_APP_NAME, place_id: str | None = None,
                     building_id: str | None = None) -> dict:
    headers = {
        "x-yandex-oauth": x_token, "customerExtId": customer_ext_id, "AppName": app_name,
        "OriginalAppName": DEFAULT_APP_NAME, "AppVersion": APP_VERSION,
        "AppTheme": "light", "TimeZone": "Europe/Moscow",
    }
    if token:
        headers["Authorization"] = token
    if place_id and building_id:
        headers["placeId"], headers["buildingId"] = place_id, building_id
    for value in headers.values():
        if "\r" in value or "\n" in value:
            raise ApiError("invalid_header_value")
    return headers


async def domyland_get(session, path: str, headers: dict, params=None) -> dict:
    if path not in READ_ENDPOINTS:
        raise ApiError("unsupported_read_endpoint")
    body = await _request(session, "GET", API_URL + path, headers=headers, params=params)
    if body.get("success") is not True:
        raise ApiError("api_rejected")
    if not isinstance(body.get("data"), dict):
        raise ApiError("unexpected_data")
    return body["data"]


class DomylandClient:
    """Read-only client bound to one stored session and one place."""

    def __init__(self, session: aiohttp.ClientSession, config: Mapping):
        self.session = session
        self.config = validate_config(config)

    def _headers(self) -> dict:
        c = self.config
        return domyland_headers(token=c["domyland_token"], x_token=c["x_token"],
                                customer_ext_id=c["customer_ext_id"], app_name=c["app_name"],
                                place_id=c["place_id"], building_id=c["building_id"])

    async def get(self, path: str, params=None) -> dict:
        return await domyland_get(self.session, path, self._headers(), params)

    async def validate_place(self) -> None:
        places = await self.get("/current-customer/places")
        if find_place(places.get("places"), self.config["place_id"],
                      self.config["building_id"]) is None:
            raise ApiError("selected_place_not_available")

    async def fetch_passes(self) -> list[dict]:
        """Newest page of passes (the API returns 10, newest first). No retries."""
        data = await self.get("/v2/pass", {"fromRow": 0})
        items = data.get("items")
        if not isinstance(items, list):
            raise ApiError("invalid_pass_list")
        passes = [p for p in (parse_pass(item) for item in items) if p]
        passes.sort(key=lambda p: int(p["id"]), reverse=True)
        return passes


    async def _post(self, path: str, body: dict | None = None) -> dict:
        """Single POST, never retried. A transport error means the outcome is unknown."""
        if path != "/v2/pass" and not re.fullmatch(r"/v2/pass/\d{1,20}/cancel", path):
            raise ApiError("unsupported_write_endpoint")
        try:
            response = await _request(self.session, "POST", API_URL + path,
                                      headers=self._headers(), json=body or {})
        except InvalidAuth:
            raise
        except ApiError as err:
            if str(err) == "network_error":
                raise ApiError("outcome_unknown") from None
            raise
        if response.get("success") is not True:
            raise ApiError("api_rejected")
        data = response.get("data")
        return data if isinstance(data, dict) else {}

    async def create_pass(self, request: dict) -> list[str]:
        data = await self._post("/v2/pass", request)
        items = data.get("items") if isinstance(data.get("items"), list) else []
        ids = [str(i["id"]) for i in items if isinstance(i, dict)
               and re.fullmatch(r"\d{1,20}", str(i.get("id", "")))]
        if not ids:
            raise ApiError("create_not_confirmed")
        return ids

    async def cancel_pass(self, pass_id: str) -> str | None:
        if not re.fullmatch(r"\d{1,20}", str(pass_id)):
            raise ApiError("invalid_pass_id")
        data = await self._post(f"/v2/pass/{pass_id}/cancel")
        status = data.get("status") if isinstance(data.get("status"), dict) else {}
        return _clean(status.get("title"), 100)

    async def fetch_chips(self) -> list[dict]:
        """Previously used visitors (the app's suggestions), used by 'repeat pass'."""
        data = await domyland_get(self.session, "/v2/pass/chips", self._headers())
        items = []
        for chip in data.get("chips") if isinstance(data.get("chips"), list) else []:
            if isinstance(chip, dict) and isinstance(chip.get("list"), list):
                items.extend(i for i in chip["list"] if isinstance(i, dict))
        return items

    async def fetch_place(self) -> dict:
        places = await self.get("/current-customer/places")
        place = find_place(places.get("places"), self.config["place_id"], self.config["building_id"])
        if place is None:
            raise ApiError("selected_place_not_available")
        return place


# Pass kinds the integration can create: (type, subType) from the Android client
# and the account's own suggestions. guest and car kinds were verified live.
CREATE_KINDS = {"courier": (2, 3), "guest": (2, 1), "car": (1, 2), "delivery_car": (1, 4), "taxi": (1, 5)}
SUBTYPE_KINDS = {sub: kind for kind, (_, sub) in CREATE_KINDS.items()}
DELIVERY_SERVICES = {1: "Яндекс Доставка", 3: "Яндекс Еда", 4: "Яндекс Лавка", 8: "OZON",
                     11: "ВкусВилл", 16: "Купер", 17: "Перекрёсток"}
CAR_TYPES = {1: "Легковой", 2: "Грузовой до 1,5 т.", 3: "Грузовой от 1,5 до 3 т.",
             4: "Грузовой от 3 до 7 т.", 5: "Грузовой свыше 7 т.", 6: "Мотоцикл"}
DEFAULT_REG_REGEX = r"^(?=.*\d)(?!.*\s).+$"


def _required_text(value, code: str, limit: int = 100) -> str:
    text = _clean(value, limit + 1)
    if not text or len(text) > limit or any(c in text for c in "\r\n\t"):
        raise ApiError(code)
    return text


def normalize_reg_number(value, pattern: str = DEFAULT_REG_REGEX) -> str:
    text = re.sub(r"\s+", "", str(value or "")).upper()
    if not text or len(text) > 20:
        raise ApiError("invalid_reg_number")
    try:
        ok = re.fullmatch(pattern, text) is not None
    except re.error:
        ok = re.fullmatch(DEFAULT_REG_REGEX, text) is not None
    if not ok:
        raise ApiError("invalid_reg_number")
    return text


def resolve_service(value) -> dict:
    """Catalog id (by id or name) or the app's free-text 'custom name'."""
    if isinstance(value, int) and not isinstance(value, bool):
        if value in DELIVERY_SERVICES:
            return {"deliveryServiceId": value}
        raise ApiError("unknown_delivery_service")
    text = _required_text(value, "delivery_service_required")
    if text.isdigit() and int(text) in DELIVERY_SERVICES:
        return {"deliveryServiceId": int(text)}
    for service_id, title in DELIVERY_SERVICES.items():
        if title.casefold() == text.casefold():
            return {"deliveryServiceId": service_id}
    return {"deliveryServiceCustomName": text}


def build_pass_request(kind: str, *, arrive: datetime, name=None, service=None, reg_number=None,
                       car_model=None, car_type_id: int = 1, reg_number_type_id: int = 1,
                       need_parking: bool = False, parking_place_id: int | None = None,
                       comment: str | None = None, reg_regex: str = DEFAULT_REG_REGEX,
                       entity_id: str | None = None) -> dict:
    if kind not in CREATE_KINDS:
        raise ApiError("unsupported_pass_kind")
    if arrive.tzinfo is None:
        raise ApiError("arrive_timezone_required")
    visitor: dict = {"entityId": entity_id or secrets.token_hex(16)}
    if kind == "guest":
        visitor["fullName"] = _required_text(name, "guest_name_required")
    elif kind == "courier":
        visitor.update(resolve_service(service))
    elif kind == "delivery_car":
        visitor.update(resolve_service(service))
        visitor["regNumber"] = normalize_reg_number(reg_number, reg_regex)
    elif kind == "taxi":
        visitor["regNumber"] = normalize_reg_number(reg_number, reg_regex)
    else:  # car
        if int(car_type_id) not in CAR_TYPES:
            raise ApiError("unknown_car_type")
        visitor.update(regNumber=normalize_reg_number(reg_number, reg_regex),
                       carModel=_required_text(car_model, "car_model_required", 60),
                       carTypeId=int(car_type_id), regNumberTypeId=int(reg_number_type_id),
                       needParking=bool(need_parking))
        if need_parking:
            if not isinstance(parking_place_id, int):
                raise ApiError("parking_place_required")
            visitor["parkingPlaceId"] = parking_place_id
    pass_type, sub_type = CREATE_KINDS[kind]
    text = _clean(comment, 500) or ""
    return {"type": pass_type, "subType": sub_type, "passes": [visitor],
            "arriveDate": int(arrive.timestamp()), "comment": text}


def request_from_chip(item: Mapping, *, arrive: datetime, comment: str | None = None,
                      reg_regex: str = DEFAULT_REG_REGEX) -> dict:
    """Rebuild a request from a chips entry, as the app's 'Повторить пропуск' does."""
    kind = SUBTYPE_KINDS.get(item.get("passSubTypeId"))
    if kind is None:
        raise ApiError("pass_not_repeatable")
    service = item.get("deliveryService") if isinstance(item.get("deliveryService"), dict) else {}
    service_value = service.get("id") if isinstance(service.get("id"), int) else service.get("title")
    car_type = item.get("carType") if isinstance(item.get("carType"), dict) else {}
    parking = item.get("parkingPlace") if isinstance(item.get("parkingPlace"), dict) else {}
    reg_type = item.get("regNumberType")
    return build_pass_request(
        kind, arrive=arrive, name=item.get("human") or item.get("title"), service=service_value,
        reg_number=item.get("regNumber"), car_model=item.get("carModel"),
        car_type_id=car_type.get("id") or 1,
        reg_number_type_id=reg_type if isinstance(reg_type, int) else 1,
        need_parking=bool(item.get("needParking")) and isinstance(parking.get("id"), int),
        parking_place_id=parking.get("id"),
        comment=comment if comment is not None else item.get("comment"), reg_regex=reg_regex)


def request_fingerprint(request: Mapping) -> str:
    """Identity of a create request without the random entityId (for duplicate guard)."""
    visitors = [{k: v for k, v in p.items() if k != "entityId"} for p in request.get("passes", [])]
    return json.dumps({**request, "passes": visitors}, sort_keys=True, ensure_ascii=False)


def find_place(places, place_id: str, building_id: str) -> dict | None:
    for place in places if isinstance(places, list) else []:
        if (isinstance(place, dict) and str(place.get("id")) == place_id
                and str(place.get("buildingId")) == building_id):
            return place
    return None


def place_label(place: Mapping) -> str:
    kind = _clean(place.get("placeTypeTitle"), 60) or "Объект"
    address = _clean(place.get("address"), 160) or _clean(place.get("buildingTitle"), 160) or ""
    return f"{kind} · {address}".strip(" ·")


def parse_server_time(text) -> datetime | None:
    """Parse '19 ноября 2026 13:42' (Europe/Moscow, minute precision)."""
    if not isinstance(text, str):
        return None
    match = re.fullmatch(r"\s*(\d{1,2})\s+([А-Яа-яЁё]+)\s+(\d{4})\s+(\d{1,2}):(\d{2})\s*", text)
    if not match:
        return None
    month = MONTHS.get(match[2].lower())
    if not month:
        return None
    try:
        return datetime(int(match[3]), month, int(match[1]), int(match[4]), int(match[5]),
                        tzinfo=SERVER_TZ)
    except ValueError:
        return None


def _safe_icon(value) -> str | None:
    if not isinstance(value, str) or len(value) > 300:
        return None
    url = urlsplit(value)
    if url.scheme == "https" and url.hostname == "static.domyland.ru" and not url.username:
        return value
    return None


def classify_kind(icon: str | None, title: str | None) -> tuple[str, str | None]:
    """Pass kind from the icon the app shows, plus the vendor slug when present."""
    path = urlsplit(icon).path if icon else ""
    name = path.rsplit("/", 1)[-1].rsplit(".", 1)[0].lower()
    vendor = name if "/vendors/" in path and name not in {"delivery", "default"} else None
    if name.startswith("car") or "car_" in name:
        return "car", vendor
    if name in {"person", "guest", "human"}:
        return "guest", vendor
    if name == "courier" or "/vendors/" in path or "delivery" in name:
        return "courier", vendor
    first = (title or "").split("·", 1)[0].strip()
    if first in {"Курьер", "Доставка"}:
        return "courier", vendor
    return "other", vendor


def parse_pass(item) -> dict | None:
    if not isinstance(item, dict) or not re.fullmatch(r"\d{1,20}", str(item.get("id", ""))):
        return None
    status = item.get("status") if isinstance(item.get("status"), dict) else {}
    title = _clean(item.get("title"))
    icon = _safe_icon(item.get("icon"))
    kind, vendor = classify_kind(icon, title)
    parts = [p.strip() for p in (title or "").split("·")]
    service = parts[1] if kind == "courier" and len(parts) > 1 and parts[1] else None
    history, comment = [], None
    for field in item.get("fields") if isinstance(item.get("fields"), list) else []:
        if not isinstance(field, dict):
            continue
        label, value = field.get("title"), _clean(field.get("value"), 500)
        if label == "Комментарий":
            comment = value
        elif label in EVENT_TYPES and value:
            when = parse_server_time(value)
            history.append({"event": label, "type": EVENT_TYPES[label], "time_text": value,
                            "time": when.isoformat() if when else None})
    status_title = _clean(status.get("title"), 100)
    created = next((h["time"] for h in history if h["type"] == "created"), None)
    return {
        "id": str(item["id"]), "title": title, "subtitle": _clean(item.get("subtitle")),
        "kind": kind, "kind_label": KIND_LABELS[kind], "service": service, "vendor": vendor,
        "icon": icon, "status": status_title, "status_color": _clean(status.get("color"), 60),
        "active": bool(status_title) and status_title not in FINAL_STATUSES,
        "comment": comment, "created": created, "history": history,
    }


def event_key(entry: Mapping) -> str:
    return f"{entry['event']}|{entry['time_text']}"


def detect_events(seen: dict[str, list[str]], passes: list[dict], *, seed: bool,
                  now: datetime, stale_after: timedelta = timedelta(minutes=30)):
    """Return (new events to fire, updated seen map, newest arrival).

    seed=True records the current history without firing anything (first run).
    Events whose server time is older than stale_after are recorded but not
    fired, so a restart does not replay old arrivals into automations.
    """
    seen = {k: list(v) for k, v in seen.items()}
    events, arrival = [], None
    for item in sorted(passes, key=lambda p: int(p["id"])):
        known = set(seen.get(item["id"], []))
        for entry in item["history"]:
            key = event_key(entry)
            when = datetime.fromisoformat(entry["time"]) if entry["time"] else None
            if entry["type"] == "arrived" and when and (arrival is None or when > arrival["when"]):
                arrival = {"when": when, "pass": item, "entry": entry}
            if key in known:
                continue
            known.add(key)
            if seed or (when is not None and now - when > stale_after):
                continue
            events.append({"pass": item, "entry": entry})
        seen[item["id"]] = sorted(known)
    for old in sorted(seen, key=int)[:-200]:
        del seen[old]
    events.sort(key=lambda e: (e["entry"]["time"] or "", int(e["pass"]["id"])))
    return events, seen, arrival


YANDEX_MAIL_DOMAINS = frozenset({
    "yandex.ru", "ya.ru", "yandex.com", "yandex.by", "yandex.kz", "yandex.ua", "yandex.uz",
    "yandex.com.tr", "yandex.com.am", "yandex.com.ge", "yandex.az", "narod.ru",
})
ACCOUNT_RE = re.compile(r"[^\s@]{1,64}(?:@[^\s@]+\.[^\s@]{2,})?")
IDENTITY_KEYS = ("display_login", "normalized_display_login", "native_default_email")


def normalize_account(value) -> str:
    """Validate the e-mail or Yandex login the user typed; returns it trimmed."""
    if not isinstance(value, str):
        raise ValueError("invalid_account")
    value = value.strip()
    if len(value) > 100 or not ACCOUNT_RE.fullmatch(value):
        raise ValueError("invalid_account")
    return value


def _account_key(value: str) -> str:
    value = value.strip().casefold()
    local, at, domain = value.partition("@")
    if at and domain not in YANDEX_MAIL_DOMAINS:
        return value  # an external e-mail is compared as is
    # Yandex treats dots and hyphens in a login as the same character.
    return (local if at else value).replace(".", "-")


def account_identity(info: Mapping) -> dict[str, str]:
    """Only the login fields of Passport short_info; nothing else is kept."""
    return {k: info[k].strip() for k in IDENTITY_KEYS
            if isinstance(info.get(k), str) and info[k].strip() and len(info[k]) <= 100}


def account_matches(account: str, identity: Mapping) -> bool | None:
    """True/False when the confirmed account can be compared, None when Yandex gave no login."""
    known = {_account_key(v) for v in identity.values() if isinstance(v, str) and v}
    if not known:
        return None
    return _account_key(account) in known


def account_label(identity: Mapping) -> str | None:
    return identity.get("native_default_email") or identity.get("display_login")


def checked_qr_url(value) -> str:
    if not isinstance(value, str):
        raise ApiError("missing_qr_link")
    url = urlsplit(value)
    if url.scheme != "https" or url.hostname not in {
        "passport.yandex.ru", "yandex.ru", "ya.ru", "id.yandex.ru"
    } or url.username or url.password:
        raise ApiError("unexpected_qr_origin")
    return value


class YandexQrLogin:
    """Yandex Passport QR login, following AlexxIT/YandexStation (MIT, see NOTICE.md).

    The session must have its own cookie jar; Passport ties the steps together
    with cookies. Nothing is retried automatically. After a confirmed check,
    ``account`` holds only the login fields of the confirmed Yandex account.
    """

    account: Mapping[str, str] = {}

    def __init__(self, session: aiohttp.ClientSession):
        self.session = session
        self.link: str | None = None
        self.created = 0.0
        self._headers: dict | None = None
        self._auth: dict | None = None

    @property
    def expired(self) -> bool:
        return not self.link or time.monotonic() - self.created > QR_TTL

    async def start(self) -> str:
        page = await _request(self.session, "GET", PASSPORT + "/pwl-yandex", text=True)
        match = re.search(r'__CSRF__\s*=\s*"([^"\r\n]+)"', page)
        if not match:
            raise ApiError("passport_page_changed")
        headers = {"X-CSRF-Token": match[1]}
        auth = await _request(self.session, "POST",
                              PASSPORT + "/pwl-yandex/api/passport/auth/password/submit",
                              json={"retpath": PASSPORT + "/"}, headers=headers)
        if not isinstance(auth.get("track_id"), str):
            raise ApiError("missing_auth_track")
        qr = await _request(self.session, "POST",
                            PASSPORT + "/pwl-yandex/api/passport/auth/magic/code",
                            data={"location_id": "0", "magic_track_id": auth["track_id"],
                                  "track_id": ""}, headers=headers)
        self.link = checked_qr_url(qr.get("link"))
        self._headers, self._auth, self.created = headers, auth, time.monotonic()
        return self.link

    async def check(self) -> str | None:
        """One status check. Returns a validated x_token once confirmed, else None."""
        if self.expired or not self._auth:
            raise QrExpired("qr_session_expired")
        status = await _request(self.session, "POST",
                                PASSPORT + "/pwl-yandex/api/passport/auth/magic/code/status",
                                json=self._auth, headers=self._headers)
        if status.get("state") != "otp_auth_finished":
            return None
        if not isinstance(status.get("trackId"), str):
            raise ApiError("missing_confirmed_track")
        await _request(self.session, "POST", PASSPORT + "/pwl-yandex/api/passport/sessions/get_session",
                       data={"track_id": status["trackId"]}, headers=self._headers, text=True)
        cookies = "; ".join(f"{c.key}={c.value}" for c in self.session.cookie_jar
                            if c["domain"].lstrip(".") == "yandex.ru"
                            or c["domain"].endswith(".yandex.ru"))
        token = await _request(self.session, "POST", MOBILE + "/1/bundle/oauth/token_by_sessionid",
                               data={"client_id": PASSPORT_CLIENT_ID,
                                     "client_secret": PASSPORT_CLIENT_SECRET},
                               headers={"Ya-Client-Host": "passport.yandex.ru",
                                        "Ya-Client-Cookie": cookies})
        value = token.get("access_token")
        if not isinstance(value, str) or not value:
            raise ApiError("passport_token_not_issued")
        info = await _request(self.session, "GET",
                              MOBILE + "/1/bundle/account/short_info/?avatar_size=islands-300",
                              headers={"Authorization": "OAuth " + value})
        if info.get("status") != "ok":
            raise ApiError("passport_token_validation_failed")
        self.account = account_identity(info)
        self._auth = self._headers = None
        return value


async def exchange_yandex_token(session, x_token: str, customer_ext_id: str) -> str:
    """Exactly one POST /auth/yandex/scenario. The caller must not retry on errors."""
    headers = domyland_headers(token=None, x_token=x_token, customer_ext_id=customer_ext_id)
    headers.pop("x-yandex-oauth")
    body = {"token": x_token, "deviceVendor": "Home Assistant", "deviceModel": "Домиленд HA",
            "deviceOSName": "Linux", "deviceOSVersion": "Home Assistant"}
    response = await _request(session, "POST", API_URL + "/auth/yandex/scenario",
                              json=body, headers=headers)
    data = response.get("data") if isinstance(response.get("data"), dict) else {}
    payload = data.get("payload") if isinstance(data.get("payload"), dict) else {}
    auth = payload.get("authData") if isinstance(payload.get("authData"), dict) else {}
    token = auth.get("token")
    if not isinstance(token, str) or not token:
        raise ApiError("domyland_scenario_required")
    return token


async def fetch_places(session, *, token: str, x_token: str, customer_ext_id: str) -> list[dict]:
    headers = domyland_headers(token=token, x_token=x_token, customer_ext_id=customer_ext_id)
    data = await domyland_get(session, "/current-customer/places", headers)
    places = data.get("places")
    if not isinstance(places, list):
        raise ApiError("invalid_places_response")
    return [p for p in places if isinstance(p, dict) and p.get("id") is not None
            and p.get("buildingId") is not None]


def utcnow() -> datetime:
    return datetime.now(timezone.utc)
