"""Polling coordinator: newest passes, new history events, last arrival."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import logging
import re
import time

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (DEFAULT_REG_REGEX, SUBTYPE_KINDS, ApiError, DomylandClient,
                  InvalidAuth, detect_events, request_fingerprint, request_from_chip, utcnow)

CHIPS_REFRESH = 1800
KIND_LABELS_BY_SUBTYPE = {1: "Гость", 2: "Авто", 3: "Курьер", 4: "Доставка на авто", 5: "Такси"}
from .const import (CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL, DOMAIN, DUPLICATE_WINDOW,
                    MAX_CREATES_PER_HOUR, MAX_SCAN_INTERVAL, MIN_SCAN_INTERVAL, STORE_VERSION)

_LOGGER = logging.getLogger(__name__)


def scan_interval(entry: ConfigEntry) -> timedelta:
    value = entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
    try:
        seconds = int(value)
    except (TypeError, ValueError):
        seconds = DEFAULT_SCAN_INTERVAL
    return timedelta(seconds=min(max(seconds, MIN_SCAN_INTERVAL), MAX_SCAN_INTERVAL))


class DomylandCoordinator(DataUpdateCoordinator[dict]):
    """Reads the newest page of passes. Polling, not push."""

    config_entry: ConfigEntry

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(hass, _LOGGER, config_entry=entry, name="Домиленд HA",
                         update_interval=scan_interval(entry))
        self.client = DomylandClient(async_get_clientsession(hass), entry.data)
        # Private store: pass IDs and seen history keys, plus the last arrival.
        self._store: Store[dict] = Store(hass, STORE_VERSION, f"{DOMAIN}.{entry.entry_id}",
                                         private=True, atomic_writes=True)
        self._seen: dict[str, list[str]] = {}
        self._seeded = False
        self.last_arrival: dict | None = None
        # New history events, consumed exactly once by the event entity.
        self.event_queue: list[dict] = []
        # Pass chosen in the "selected pass" select entity (for cancel/repeat buttons).
        self.selected_pass_id: str | None = None
        self._reg_regex: str | None = None
        self._creates: list[tuple[float, str]] = []
        self._write_lock = asyncio.Lock()
        # Previous visitors (the app's suggestions) for the "other" dropdown.
        self.chips: list[dict] = []
        self._chips_at = 0.0
        self.selected_chip_id: str | None = None
        # Dashboard car form (kept in memory; cleared after a successful order).
        self.car_form: dict = {"number": "", "model": "", "type": 1}
        # Dashboard guest form (pedestrian guest by free-text name).
        self.guest_form: dict = {"name": ""}

    async def _async_setup(self) -> None:
        stored = await self._store.async_load() or {}
        seen = stored.get("seen")
        self._seen = seen if isinstance(seen, dict) else {}
        self._seeded = bool(stored.get("seeded"))
        arrival = stored.get("last_arrival")
        self.last_arrival = arrival if isinstance(arrival, dict) else None

    async def _async_update_data(self) -> dict:
        try:
            passes = await self.client.fetch_passes()
        except InvalidAuth:
            raise ConfigEntryAuthFailed("Сессия Домиленд отклонена") from None
        except ApiError as err:
            raise UpdateFailed(str(err)) from None
        now = utcnow()
        events, seen, arrival = detect_events(self._seen, passes, seed=not self._seeded, now=now)
        changed = seen != self._seen or not self._seeded
        self._seen, self._seeded = seen, True
        previous = self.arrival_time(self.last_arrival)
        if arrival and (previous is None or arrival["when"] > previous):
            item = arrival["pass"]
            self.last_arrival = {
                "time": arrival["when"].isoformat(), "time_text": arrival["entry"]["time_text"],
                "pass_id": item["id"], "title": item["title"], "kind": item["kind"],
                "kind_label": item["kind_label"], "service": item["service"],
            }
            changed = True
        if changed:
            await self._store.async_save({"seeded": True, "seen": self._seen,
                                          "last_arrival": self.last_arrival})
        # Bounded in case the event entity is disabled and nobody drains it.
        self.event_queue = (self.event_queue + events)[-50:]
        await self._refresh_chips()
        return {"passes": passes, "received_at": now.isoformat()}

    async def _refresh_chips(self) -> None:
        """Previous visitors; refreshed every 30 min and after each order. Non-fatal."""
        if self._chips_at and time.monotonic() - self._chips_at < CHIPS_REFRESH:
            return
        try:
            items = await self.client.fetch_chips()
        except InvalidAuth:
            raise ConfigEntryAuthFailed("Сессия Домиленд отклонена") from None
        except Exception as err:  # noqa: BLE001 - suggestions are secondary; never break pass updates
            _LOGGER.debug("Suggestions refresh failed: %s", type(err).__name__)
            return  # keep the previous list
        self.chips = [c for c in items if c.get("passSubTypeId") in SUBTYPE_KINDS
                      # Hide the integration's own verification passes ("Тест HA ...").
                      and not str(c.get("title") or "").startswith("Тест HA")]
        self._chips_at = time.monotonic()

    def chip_options(self) -> dict[str, dict]:
        """Unique dropdown label -> chip."""
        options: dict[str, dict] = {}
        for chip in self.chips:
            kind = KIND_LABELS_BY_SUBTYPE.get(chip.get("passSubTypeId"), "Пропуск")
            label = f"{kind}: {chip.get('title') or '—'}"
            if label in options:
                label = f"{label} · #{chip.get('id')}"
            options[label] = chip
        return options

    async def async_order_chip(self, chip: dict, arrive) -> list[str]:
        ids = await self.async_create(lambda regex: request_from_chip(chip, arrive=arrive, reg_regex=regex))
        return ids

    # --- write operations -------------------------------------------------
    # Each call sends at most one POST. Nothing is retried: if the outcome is
    # unknown the user has to look in the app. Guards stop double taps and
    # runaway automations from flooding the guard post with requests.

    async def _place_regex(self) -> str:
        if self._reg_regex is None:
            try:
                place = await self.client.fetch_place()
                rules = place.get("regNumberValidation")
                rule = rules[0] if isinstance(rules, list) and rules and isinstance(rules[0], dict) else {}
                self._reg_regex = rule.get("regex") if isinstance(rule.get("regex"), str) else DEFAULT_REG_REGEX
            except ApiError:
                return DEFAULT_REG_REGEX
        return self._reg_regex

    def _check_guards(self, request: dict) -> str:
        now = time.monotonic()
        self._creates = [(t, f) for t, f in self._creates if now - t < 3600]
        fingerprint = request_fingerprint(request)
        if any(f == fingerprint and now - t < DUPLICATE_WINDOW for t, f in self._creates):
            raise ApiError("duplicate_request")
        if len(self._creates) >= MAX_CREATES_PER_HOUR:
            raise ApiError("rate_limited")
        return fingerprint

    async def async_create(self, build) -> list[str]:
        """build(reg_regex) -> request. Returns created pass IDs."""
        async with self._write_lock:
            request = build(await self._place_regex())
            fingerprint = self._check_guards(request)
            # Recorded before sending: an unknown outcome still blocks a blind repeat.
            record = (time.monotonic(), fingerprint)
            self._creates.append(record)
            try:
                ids = await self._write(self.client.create_pass(request))
            except ApiError as err:
                code = str(err)
                if code in {"api_rejected", "authorization_rejected"} or re.fullmatch(r"http_4\d\d", code):
                    self._creates.remove(record)  # definite rejection: nothing was created
                raise
        self._chips_at = 0.0  # the new visitor appears in suggestions
        await self.async_request_refresh()
        return ids

    async def async_cancel(self, pass_id: str) -> str | None:
        async with self._write_lock:
            status = await self._write(self.client.cancel_pass(pass_id))
        await self.async_request_refresh()
        return status

    async def async_repeat(self, pass_id: str, arrive, comment: str | None) -> list[str]:
        chips = await self._write(self.client.fetch_chips())
        item = next((c for c in chips if str(c.get("id")) == str(pass_id)), None)
        if item is None:
            raise ApiError("pass_not_repeatable")
        return await self.async_create(
            lambda regex: request_from_chip(item, arrive=arrive, comment=comment, reg_regex=regex))

    async def _write(self, awaitable):
        try:
            return await awaitable
        except InvalidAuth:
            self.config_entry.async_start_reauth(self.hass)
            raise

    def find_pass(self, pass_id: str) -> dict | None:
        return next((p for p in (self.data or {}).get("passes", []) if p["id"] == str(pass_id)), None)

    @staticmethod
    def arrival_time(value: dict | None) -> datetime | None:
        if not value:
            return None
        try:
            return datetime.fromisoformat(value["time"])
        except (KeyError, TypeError, ValueError):
            return None
