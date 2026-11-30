"""Constants for Домиленд HA. No credentials belong in this module."""

DOMAIN = "domyland_ha"
CONF_SCAN_INTERVAL = "scan_interval"
CONF_ACCOUNT = "account"
DEFAULT_SCAN_INTERVAL = 60
MIN_SCAN_INTERVAL = 30
MAX_SCAN_INTERVAL = 3600
EVENT_TYPE_LIST = ["created", "accepted", "arrived", "departed", "cancelled"]
STORE_VERSION = 1
DUPLICATE_WINDOW = 120  # seconds: identical create request is refused
MAX_CREATES_PER_HOUR = 20
MAX_ARRIVE_DAYS = 60
SERVICE_CREATE = "create_pass"
SERVICE_CANCEL = "cancel_pass"
SERVICE_REPEAT = "repeat_pass"
