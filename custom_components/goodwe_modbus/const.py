"""Constants for the GoodWe Modbus integration."""

from __future__ import annotations

from typing import Final

from homeassistant.const import Platform

DOMAIN: Final = "goodwe_modbus"
PLATFORMS: Final = [Platform.SENSOR]
CONTROL_PLATFORMS: Final = [
    Platform.BUTTON,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SWITCH,
]

MANUFACTURER: Final = "GoodWe"

CONF_PROTOCOL: Final = "protocol"  # "udp" | "tcp"
CONF_FAMILY: Final = "family"  # "auto" | "et" | "es" | "dt"
CONF_COMM_ADDR: Final = "comm_addr"  # int, 0 = library default
CONF_DETECTED_FAMILY: Final = "detected_family"  # family found during setup
CONF_SCAN_INTERVAL: Final = "scan_interval"  # seconds
CONF_TIMEOUT: Final = "timeout"  # seconds, library per-request timeout
CONF_RETRIES: Final = "retries"
CONF_FILTER_ENABLED: Final = "filter_enabled"
CONF_STRICTNESS: Final = "strictness"  # "relaxed" | "normal" | "strict"
CONF_MIDNIGHT_WINDOW: Final = "midnight_window"  # minutes
CONF_RATED_POWER: Final = "rated_power"  # kW, 0 = auto
CONF_GRID_MAX_POWER: Final = "grid_max_power"  # kW, 0 = auto
CONF_GRACE_PERIOD: Final = "grace_period"  # seconds
CONF_ZERO_POWER_WHEN_OFFLINE: Final = "zero_power_when_offline"  # bool
# Names, state classes and icons as in the classic goodwe integration (migration).
CONF_LEGACY_COMPAT: Final = "legacy_compat"  # bool
# Writable inverter settings (number/select/switch/button). Off by default: the
# integration is read-only unless the user opts in.
CONF_CONTROLS_ENABLED: Final = "controls_enabled"  # bool
# EMS mode lease: a forced EMS mode (anything but auto) that nobody renews within
# this many minutes is switched back to auto. 0 = off (the mode stays until changed).
CONF_EMS_LEASE: Final = "ems_lease"  # minutes
# Entry data: classic goodwe config entry whose entities this entry takes over.
CONF_LEGACY_ENTRY_ID: Final = "legacy_entry_id"

PROTOCOL_UDP: Final = "udp"
PROTOCOL_TCP: Final = "tcp"
PROTOCOLS: Final = (PROTOCOL_UDP, PROTOCOL_TCP)
UDP_PORT: Final = 8899
DEFAULT_PORT: Final = {PROTOCOL_UDP: 8899, PROTOCOL_TCP: 502}

FAMILY_AUTO: Final = "auto"
FAMILIES: Final = (FAMILY_AUTO, "et", "es", "dt")
DEFAULT_COMM_ADDR: Final = 0

STRICTNESS_LEVELS: Final = ("relaxed", "normal", "strict")

DEFAULT_SCAN_INTERVAL: Final = 10  # min 5, max 300
MIN_SCAN_INTERVAL: Final = 5
MAX_SCAN_INTERVAL: Final = 300
DEFAULT_TIMEOUT: Final = 2  # 1..10
MIN_TIMEOUT: Final = 1
MAX_TIMEOUT: Final = 10
DEFAULT_RETRIES: Final = 3  # 0..10
MIN_RETRIES: Final = 0
MAX_RETRIES: Final = 10
DEFAULT_FILTER_ENABLED: Final = True
DEFAULT_STRICTNESS: Final = "normal"
DEFAULT_GRACE_PERIOD: Final = 300  # 30..3600
MIN_GRACE_PERIOD: Final = 30
MAX_GRACE_PERIOD: Final = 3600
DEFAULT_MIDNIGHT_WINDOW: Final = 30  # 5..180
MIN_MIDNIGHT_WINDOW: Final = 5
MAX_MIDNIGHT_WINDOW: Final = 180
DEFAULT_RATED_POWER: Final = 0.0  # kW, 0 = auto
MAX_RATED_POWER: Final = 200.0
DEFAULT_GRID_MAX_POWER: Final = 0.0  # kW, 0 = auto
MAX_GRID_MAX_POWER: Final = 500.0
DEFAULT_ZERO_POWER_WHEN_OFFLINE: Final = False
DEFAULT_LEGACY_COMPAT: Final = False
DEFAULT_CONTROLS_ENABLED: Final = False
DEFAULT_EMS_LEASE: Final = 0  # minutes, 0 = off
MAX_EMS_LEASE: Final = 1440

STORAGE_VERSION: Final = 1
STORAGE_KEY: Final = f"{DOMAIN}.validator"  # Store key: f"{STORAGE_KEY}.{entry_id}"
STORE_SAVE_DELAY: Final = 60  # seconds

# Repairs: more than this many rejections within MANY_REJECTIONS_WINDOW raise an issue.
MANY_REJECTIONS_THRESHOLD: Final = 50
MANY_REJECTIONS_WINDOW: Final = 3600  # seconds

KEY_REJECTED_READINGS: Final = "rejected_readings"
KEY_LAST_SUCCESSFUL_POLL: Final = "last_successful_poll"

ISSUE_RATED_POWER_UNKNOWN: Final = "rated_power_unknown"
ISSUE_COUNTER_REBASED: Final = "counter_rebased"
ISSUE_MANY_REJECTIONS: Final = "many_rejections"

README_URL: Final = "https://github.com/Developer089/goodwe-modbus-ha#readme"
