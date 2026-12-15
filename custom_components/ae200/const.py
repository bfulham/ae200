"""Constants for the Mitsubishi AE-200 integration."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "ae200"
NAME: Final = "Mitsubishi AE-200"

CONF_NAME: Final = "name"
CONF_UPDATE_INTERVAL: Final = "update_interval"
CONF_TIMEOUT: Final = "timeout"
CONF_VERIFY_WRITES: Final = "verify_writes"
CONF_VERIFY_ATTEMPTS: Final = "verify_attempts"
CONF_WRITE_DELAY: Final = "write_delay"
CONF_MIN_TEMP: Final = "minimum_temperature"
CONF_MAX_TEMP: Final = "maximum_temperature"
CONF_ENABLE_SWING_CONTROL: Final = "enable_swing_control"
CONF_ENABLE_DRY_MODE: Final = "enable_dry_mode"
CONF_ENABLE_FAN_ONLY_MODE: Final = "enable_fan_only_mode"
CONF_POLL_RETRIES: Final = "poll_retries"
CONF_RETRY_DELAY: Final = "retry_delay"
CONF_FAILURE_GRACE: Final = "failed_polls_before_unavailable"

DEFAULT_NAME: Final = "AE-200"
# With the push listener running, polling is only a backstop. A quiet unit
# sends nothing, so a quiet unit and a stalled link look the same.
DEFAULT_UPDATE_INTERVAL: Final = 60
DEFAULT_TIMEOUT: Final = 10
DEFAULT_VERIFY_WRITES: Final = True
DEFAULT_VERIFY_ATTEMPTS: Final = 3
DEFAULT_WRITE_DELAY: Final = 1.0
DEFAULT_MIN_TEMP: Final = 16.0
DEFAULT_MAX_TEMP: Final = 30.0
DEFAULT_ENABLE_SWING_CONTROL: Final = True
DEFAULT_ENABLE_DRY_MODE: Final = False
DEFAULT_ENABLE_FAN_ONLY_MODE: Final = False
DEFAULT_POLL_RETRIES: Final = 2
DEFAULT_RETRY_DELAY: Final = 0.75
DEFAULT_FAILURE_GRACE: Final = 3

# Push channel (see protocol.AE200Listener). The controller drops idle
# sessions after about 10 minutes, so keep the session busy well inside that.
KEEPALIVE_SECONDS: Final = 240
LISTENER_BACKOFF_MIN: Final = 5.0
LISTENER_BACKOFF_MAX: Final = 120.0

# Slower cadences for data that rarely changes, in seconds.
OUTDOOR_POLL_SECONDS: Final = 300
ALARM_HISTORY_POLL_SECONDS: Final = 300

# Address scan range. Nothing exists in addresses 101-200 on the target site.
MAX_SCAN_ADDRESS: Final = 100

MIN_UPDATE_INTERVAL: Final = 5
MAX_UPDATE_INTERVAL: Final = 300

MANUFACTURER: Final = "Mitsubishi Electric"
CONTROLLER_MODEL: Final = "AE-200"
INDOOR_UNIT_MODEL: Final = "AE-200 controlled air-conditioning group"

ATTR_DRIVE: Final = "Drive"
ATTR_MODE: Final = "Mode"
ATTR_MODE_STATUS: Final = "ModeStatus"
ATTR_SET_TEMP: Final = "SetTemp"
ATTR_INLET_TEMP: Final = "InletTemp"
ATTR_AIR_DIRECTION: Final = "AirDirection"
ATTR_FAN_SPEED: Final = "FanSpeed"
ATTR_REMOTE_CONTROL: Final = "RemoCon"
ATTR_FILTER_SIGN: Final = "FilterSign"
ATTR_HOLD: Final = "Hold"
ATTR_ENERGY_CONTROL: Final = "EnergyControl"
ATTR_SCHEDULE: Final = "Schedule"
ATTR_SCHEDULE_AVAILABLE: Final = "ScheduleAvail"
ATTR_ERROR_SIGN: Final = "ErrorSign"
ATTR_CHECK_WATER: Final = "CheckWater"
ATTR_AIR_DIR_ITEM: Final = "AirDirItem"
ATTR_GROUP: Final = "Group"
ATTR_MODEL: Final = "Model"
ATTR_THERMO_STATUS: Final = "ThermoStatus"
ATTR_DEFROST_STATUS: Final = "DefrostStatus"

# Per-group attributes requested on every poll. All of these were accepted by
# 7.68 firmware and carry real data on the target site. Deliberately excluded:
#  * names rejected with Unknown Attribute (0101): DriveStatus, SetTempStatus,
#    AirDirectionStatus, AirDirectionItem (the vane prohibit flag is
#    AirDirItem), FanSpeedStatus, ErrorCode, AISmartStart;
#  * names that were always blank or default: OutdoorTemp, Occupancy,
#    Brightness, RoomHumidity, InletHumidity, Cool/Heat/Auto min and max.
#    Temperature limits come from MnetGroupKind instead.
STATUS_ATTRIBUTES: Final[tuple[str, ...]] = (
    ATTR_DRIVE,
    ATTR_MODE,
    ATTR_MODE_STATUS,
    ATTR_SET_TEMP,
    ATTR_INLET_TEMP,
    ATTR_AIR_DIRECTION,
    ATTR_FAN_SPEED,
    ATTR_REMOTE_CONTROL,
    "DriveItem",
    "ModeItem",
    "SetTempItem",
    "FanSpeedItem",
    ATTR_AIR_DIR_ITEM,
    ATTR_FILTER_SIGN,
    ATTR_HOLD,
    ATTR_ENERGY_CONTROL,
    ATTR_SCHEDULE,
    ATTR_SCHEDULE_AVAILABLE,
    ATTR_ERROR_SIGN,
    ATTR_CHECK_WATER,
)

# Per-address attributes for indoor units. Must be requested for indoor
# addresses only: mixing in outdoor, BC or the system controller makes
# ThermoStatus and others fail for the whole batch.
INDOOR_ADDRESS_ATTRIBUTES: Final[tuple[str, ...]] = (
    ATTR_GROUP,
    ATTR_ERROR_SIGN,
    ATTR_THERMO_STATUS,
)

# Safe for every address type; used to find out what is on the bus.
SCAN_ADDRESS_ATTRIBUTES: Final[tuple[str, ...]] = (
    ATTR_GROUP,
    ATTR_MODEL,
    ATTR_ERROR_SIGN,
)

# Queried one at a time, outdoor units only.
OUTDOOR_ADDRESS_ATTRIBUTES: Final[tuple[str, ...]] = (
    ATTR_ERROR_SIGN,
    ATTR_DEFROST_STATUS,
)

# MnetGroupKind: what each group supports. Unknown names are dropped by the
# controller, so a wrong guess costs a missing value, not a failed request.
GROUP_KIND_ATTRIBUTES: Final[tuple[str, ...]] = (
    "Model",
    "SubModel",
    "GroupType",
    "IcKind",
    "AutoModeSW",
    "DryModeSW",
    "FanModeSW",
    "FanSpeedSW",
    "FanAutoSW",
    "AirStageSW",
    "AirAutoSW",
    "SwingSW",
    "TempDetail",
    "Deadband",
    "TempRange1Low1",
    "TempRange1High1",
    "TempRange1Low2",
    "TempRange1High2",
    "TempRange1Low3",
    "TempRange1High3",
)

WRITABLE_ATTRIBUTES: Final[frozenset[str]] = frozenset(
    {
        ATTR_DRIVE,
        ATTR_MODE,
        ATTR_SET_TEMP,
        ATTR_FAN_SPEED,
        ATTR_AIR_DIRECTION,
    }
)

RAW_MODE_AUTO: Final = "AUTO"
RAW_MODE_AUTO_COOL: Final = "AUTOCOOL"
RAW_MODE_AUTO_HEAT: Final = "AUTOHEAT"
RAW_MODE_COOL: Final = "COOL"
RAW_MODE_HEAT: Final = "HEAT"
RAW_MODE_DRY: Final = "DRY"
RAW_MODE_FAN: Final = "FAN"

AUTO_RAW_MODES: Final[frozenset[str]] = frozenset(
    {RAW_MODE_AUTO, RAW_MODE_AUTO_COOL, RAW_MODE_AUTO_HEAT}
)

KNOWN_FAN_MODES: Final[tuple[str, ...]] = (
    "AUTO",
    "LOW",
    "MID1",
    "MID2",
    "HIGH",
)

KNOWN_AIR_DIRECTIONS: Final[tuple[str, ...]] = (
    "AUTO",
    "HORIZONTAL",
    "MID0",
    "MID1",
    "MID2",
    "VERTICAL",
    "SWING",
)

# Address models reported by the controller.
INDOOR_ADDRESS_MODELS: Final[frozenset[str]] = frozenset({"IC", "AIC"})
OUTDOOR_ADDRESS_MODELS: Final[frozenset[str]] = frozenset({"OC", "OS"})
BC_ADDRESS_MODEL: Final = "BC"

# Text for alarm codes seen on this site (control/js/lang/en.js).
ALARM_CODE_TEXT: Final[dict[str, str]] = {
    "6607": "Communication error - No ACK return",
    "6831": "MA remote controller communication error (no reception)",
    "6834": "MA remote controller communication error (no start bit)",
    "6920": "Communication error - No response",
    "2502": "Drain pump abnormality",
}

PLATFORMS: Final[tuple[str, ...]] = (
    "climate",
    "sensor",
    "binary_sensor",
    "button",
)
