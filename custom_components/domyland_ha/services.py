"""Actions: create, cancel and repeat passes. Each sends at most one POST."""
from __future__ import annotations

from datetime import datetime, timedelta

try:
    import probatio as vol
except ImportError:
    import voluptuous as vol

from homeassistant.const import ATTR_CONFIG_ENTRY_ID
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv, service
from homeassistant.util import dt as dt_util

from .api import CAR_TYPES, CREATE_KINDS, ApiError, build_pass_request
from .const import DOMAIN, MAX_ARRIVE_DAYS, SERVICE_CANCEL, SERVICE_CREATE, SERVICE_REPEAT

# Problems with the caller's input (shown as validation errors).
VALIDATION_CODES = frozenset({
    "guest_name_required", "delivery_service_required", "unknown_delivery_service",
    "invalid_reg_number", "car_model_required", "unknown_car_type", "parking_place_required",
    "unsupported_pass_kind", "invalid_pass_id", "arrive_out_of_range", "duplicate_request",
    "rate_limited", "pass_not_repeatable", "pass_not_active", "no_pass_selected",
})
KNOWN_CODES = VALIDATION_CODES | {
    "outcome_unknown", "create_not_confirmed", "api_rejected", "authorization_rejected",
    "network_error",
}

PASS_ID = vol.All(cv.string, vol.Match(r"^\d{1,20}$"))
CREATE_SCHEMA = vol.Schema({
    vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string,
    vol.Required("kind"): vol.In(list(CREATE_KINDS)),
    vol.Optional("name"): cv.string,
    vol.Optional("service"): cv.string,
    vol.Optional("reg_number"): cv.string,
    vol.Optional("car_model"): cv.string,
    vol.Optional("car_type", default=1): vol.All(vol.Coerce(int), vol.In(list(CAR_TYPES))),
    vol.Optional("arrive"): cv.datetime,
    vol.Optional("comment"): cv.string,
})
CANCEL_SCHEMA = vol.Schema({vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string,
                            vol.Required("pass_id"): PASS_ID})
REPEAT_SCHEMA = vol.Schema({vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string,
                            vol.Required("pass_id"): PASS_ID,
                            vol.Optional("arrive"): cv.datetime,
                            vol.Optional("comment"): cv.string})


def to_ha_error(err: ApiError) -> HomeAssistantError:
    code = str(err)
    if code in VALIDATION_CODES:
        return ServiceValidationError(translation_domain=DOMAIN, translation_key=code)
    if code in KNOWN_CODES:
        return HomeAssistantError(translation_domain=DOMAIN, translation_key=code)
    return HomeAssistantError(translation_domain=DOMAIN, translation_key="api_error",
                              translation_placeholders={"code": code})


def arrive_time(value: datetime | None) -> datetime:
    now = dt_util.now()
    if value is None:
        return now
    if value.tzinfo is None:
        value = value.replace(tzinfo=dt_util.get_default_time_zone())
    if value < now - timedelta(minutes=10) or value > now + timedelta(days=MAX_ARRIVE_DAYS):
        raise ApiError("arrive_out_of_range")
    return value


def _coordinator(call: ServiceCall):
    entry = service.async_get_config_entry(call.hass, DOMAIN, call.data.get(ATTR_CONFIG_ENTRY_ID))
    return entry.runtime_data


async def _create(call: ServiceCall) -> ServiceResponse:
    coordinator = _coordinator(call)
    data = call.data
    try:
        arrive = arrive_time(data.get("arrive"))
        ids = await coordinator.async_create(lambda regex: build_pass_request(
            data["kind"], arrive=arrive, name=data.get("name"), service=data.get("service"),
            reg_number=data.get("reg_number"), car_model=data.get("car_model"),
            car_type_id=data["car_type"], comment=data.get("comment"), reg_regex=regex))
    except ApiError as err:
        raise to_ha_error(err) from None
    return {"pass_ids": ids, "pass_id": ids[0], "kind": data["kind"], "arrive": arrive.isoformat()}


async def _cancel(call: ServiceCall) -> ServiceResponse:
    coordinator = _coordinator(call)
    try:
        status = await coordinator.async_cancel(call.data["pass_id"])
    except ApiError as err:
        raise to_ha_error(err) from None
    return {"pass_id": call.data["pass_id"], "status": status}


async def _repeat(call: ServiceCall) -> ServiceResponse:
    coordinator = _coordinator(call)
    try:
        arrive = arrive_time(call.data.get("arrive"))
        ids = await coordinator.async_repeat(call.data["pass_id"], arrive, call.data.get("comment"))
    except ApiError as err:
        raise to_ha_error(err) from None
    return {"pass_ids": ids, "pass_id": ids[0], "source_pass_id": call.data["pass_id"],
            "arrive": arrive.isoformat()}


def async_setup_services(hass: HomeAssistant) -> None:
    for name, handler, schema in ((SERVICE_CREATE, _create, CREATE_SCHEMA),
                                  (SERVICE_CANCEL, _cancel, CANCEL_SCHEMA),
                                  (SERVICE_REPEAT, _repeat, REPEAT_SCHEMA)):
        hass.services.async_register(DOMAIN, name, handler, schema=schema,
                                     supports_response=SupportsResponse.OPTIONAL)
