"""Config flow: Yandex account -> QR login -> Domyland token -> place selection.

The same account/QR steps are used for adding the integration, for reauth and
for "Configure -> Sign in again" in the options menu.
"""
from __future__ import annotations

from collections.abc import Mapping
import secrets
from typing import Any

try:  # Home Assistant 2026.x schemas
    import probatio as vol
except ImportError:  # older cores
    import voluptuous as vol

from homeassistant.config_entries import (SOURCE_REAUTH, ConfigEntry, ConfigFlow,
                                          ConfigFlowResult, OptionsFlowWithReload)
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.selector import (NumberSelector, NumberSelectorConfig,
                                            NumberSelectorMode, QrCodeSelector,
                                            QrCodeSelectorConfig, QrErrorCorrectionLevel,
                                            SelectOptionDict, SelectSelector,
                                            SelectSelectorConfig, TextSelector,
                                            TextSelectorConfig, TextSelectorType)

from .api import (DEFAULT_APP_NAME, ApiError, QrExpired, YandexQrLogin, account_label,
                  account_matches, exchange_yandex_token, fetch_places, find_place,
                  normalize_account, place_label)
from .const import (CONF_ACCOUNT, CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL, DOMAIN,
                    MAX_SCAN_INTERVAL, MIN_SCAN_INTERVAL)

ACCOUNT_SCHEMA = vol.Schema({vol.Required(CONF_ACCOUNT): TextSelector(
    TextSelectorConfig(type=TextSelectorType.TEXT, autocomplete="username"))})


class _QrLoginSteps:
    """Steps shared by the config and options flows.

    account form -> qr -> (account_mismatch) -> _async_logged_in().
    Nothing is sent to Domyland until the QR is confirmed by the expected
    account (or the user explicitly continues with the confirmed one).
    """

    _session = None
    _login: YandexQrLogin | None = None
    _account: str | None = None
    _account_step_id = "user"
    _x_token: str | None = None
    _identity: Mapping[str, str] = {}
    _auth: dict | None = None

    @callback
    def async_remove(self) -> None:
        if self._session is not None:
            self._session.detach()
            self._session = None

    async def _async_account_form(self, step_id: str, user_input: dict[str, Any] | None,
                                  default: str | None = None) -> ConfigFlowResult:
        self._account_step_id = step_id
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                self._account = normalize_account(user_input.get(CONF_ACCOUNT))
            except ValueError:
                errors[CONF_ACCOUNT] = "invalid_account"
            else:
                self._login = None  # a new account always gets a fresh QR
                return await self.async_step_qr()
        suggested = user_input or ({CONF_ACCOUNT: default} if default else {})
        return self.async_show_form(
            step_id=step_id, errors=errors,
            data_schema=self.add_suggested_values_to_schema(ACCOUNT_SCHEMA, suggested))

    async def _new_qr(self) -> None:
        if self._session is None:
            # Separate cookie jar: Passport ties the QR steps together with cookies.
            self._session = async_create_clientsession(self.hass, auto_cleanup=False)
        self._session.cookie_jar.clear()
        self._login = YandexQrLogin(self._session)
        await self._login.start()

    async def async_step_qr(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if self._account is None:
            return await getattr(self, f"async_step_{self._account_step_id}")()
        errors: dict[str, str] = {}
        if user_input is not None and self._login is not None and not self._login.expired:
            try:
                x_token = await self._login.check()
            except QrExpired:
                errors["base"] = "qr_expired"
            except ApiError:
                errors["base"] = "cannot_connect"
            else:
                if x_token:
                    self._identity = dict(self._login.account)
                    self._login = None
                    self._x_token = x_token
                    if account_matches(self._account, self._identity) is False:
                        return await self.async_step_account_mismatch()
                    return await self._async_logged_in()
                errors["base"] = "not_confirmed"
        elif user_input is not None:
            errors["base"] = "qr_expired"
        if self._login is None or self._login.expired:
            try:
                await self._new_qr()
            except ApiError:
                return self.async_abort(reason="cannot_connect")
        assert self._login and self._login.link
        schema = vol.Schema({
            vol.Optional("qr"): QrCodeSelector(QrCodeSelectorConfig(
                data=self._login.link, scale=6,
                error_correction_level=QrErrorCorrectionLevel.QUARTILE)),
        })
        return self.async_show_form(step_id="qr", data_schema=schema, errors=errors,
                                    description_placeholders={"link": self._login.link,
                                                              "account": self._account})

    async def async_step_account_mismatch(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        return self.async_show_menu(
            step_id="account_mismatch", menu_options=["use_confirmed", "change_account"],
            description_placeholders={"account": self._account or "",
                                      "confirmed": account_label(self._identity) or "?"})

    async def async_step_use_confirmed(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if self._x_token is None:
            return await self.async_step_qr()
        self._account = account_label(self._identity) or self._account
        return await self._async_logged_in()

    async def async_step_change_account(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        self._x_token, self._identity, self._account = None, {}, None
        return await getattr(self, f"async_step_{self._account_step_id}")()

    async def _async_exchange(self) -> tuple[list[dict], str | None]:
        """Exactly one POST per confirmed QR; never retried automatically."""
        x_token, self._x_token = self._x_token, None
        assert x_token and self._account
        ext_id = secrets.token_urlsafe(24)
        try:
            token = await exchange_yandex_token(self._session, x_token, ext_id)
            places = await fetch_places(self._session, token=token, x_token=x_token,
                                        customer_ext_id=ext_id)
        except ApiError as err:
            return [], ("scenario_required" if str(err) == "domyland_scenario_required"
                        else "exchange_failed")
        self._auth = {"domyland_token": token, "x_token": x_token, "customer_ext_id": ext_id,
                      CONF_ACCOUNT: self._account}
        return places, None

    async def _async_logged_in(self) -> ConfigFlowResult:
        raise NotImplementedError


class DomylandFlow(_QrLoginSteps, ConfigFlow, domain=DOMAIN):
    VERSION = 2

    def __init__(self) -> None:
        self._places: list[dict] = []

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> DomylandOptionsFlow:
        return DomylandOptionsFlow()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return await self._async_account_form("user", user_input)

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        # HA starts reauth in the background; a QR is requested only after this form.
        return await self._async_account_form(
            "reauth_confirm", user_input, default=self._get_reauth_entry().data.get(CONF_ACCOUNT))

    async def _async_logged_in(self) -> ConfigFlowResult:
        places, reason = await self._async_exchange()
        if reason:
            return self.async_abort(reason=reason)
        if self.source == SOURCE_REAUTH:
            entry = self._get_reauth_entry()
            place = find_place(places, entry.data["place_id"], entry.data["building_id"])
            if place is None:
                return self.async_abort(reason="place_not_available")
            return self.async_update_reload_and_abort(
                entry, data_updates={**self._auth, "app_name": _app_name(place)})
        if not places:
            return self.async_abort(reason="no_places")
        self._places = places
        if len(places) == 1:
            return await self._async_create(places[0])
        return await self.async_step_place()

    async def async_step_place(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            for place in self._places:
                if str(place["id"]) == user_input["place"]:
                    return await self._async_create(place)
        options = [SelectOptionDict(value=str(p["id"]), label=place_label(p)) for p in self._places]
        schema = vol.Schema({vol.Required("place"): SelectSelector(
            SelectSelectorConfig(options=options))})
        return self.async_show_form(step_id="place", data_schema=schema)

    async def _async_create(self, place: dict) -> ConfigFlowResult:
        await self.async_set_unique_id(f"place_{place['id']}")
        self._abort_if_unique_id_configured()
        assert self._auth
        data = {**self._auth, "place_id": str(place["id"]),
                "building_id": str(place["buildingId"]), "app_name": _app_name(place),
                "place_title": place_label(place)}
        return self.async_create_entry(title=f"Домиленд · {place_label(place)}", data=data)


def _app_name(place: Mapping) -> str:
    value = place.get("appName")
    return value if isinstance(value, str) and value and "\n" not in value else DEFAULT_APP_NAME


class DomylandOptionsFlow(_QrLoginSteps, OptionsFlowWithReload):
    """Configure: sign in again (account + QR) or change the polling interval."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return self.async_show_menu(step_id="init", menu_options=["relogin", "polling"])

    async def async_step_relogin(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return await self._async_account_form(
            "relogin", user_input, default=self.config_entry.data.get(CONF_ACCOUNT))

    async def _async_logged_in(self) -> ConfigFlowResult:
        places, reason = await self._async_exchange()
        if reason:
            return self.async_abort(reason=reason)
        entry = self.config_entry
        place = find_place(places, entry.data["place_id"], entry.data["building_id"])
        if place is None:
            return self.async_abort(reason="place_not_available")
        self.hass.config_entries.async_update_entry(
            entry, data={**entry.data, **self._auth, "app_name": _app_name(place)})
        self.hass.config_entries.async_schedule_reload(entry.entry_id)
        return self.async_abort(reason="relogin_successful")

    async def async_step_polling(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(
                data={**self.config_entry.options,
                      CONF_SCAN_INTERVAL: int(user_input[CONF_SCAN_INTERVAL])})
        current = self.config_entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        schema = vol.Schema({vol.Required(CONF_SCAN_INTERVAL, default=current): NumberSelector(
            NumberSelectorConfig(min=MIN_SCAN_INTERVAL, max=MAX_SCAN_INTERVAL, step=10,
                                 unit_of_measurement="s", mode=NumberSelectorMode.BOX))})
        return self.async_show_form(step_id="polling", data_schema=schema)
