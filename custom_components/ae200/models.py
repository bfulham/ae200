"""Data models and pure helpers for the Mitsubishi AE-200 integration."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping

from .const import (
    ATTR_DRIVE,
    ATTR_ERROR_SIGN,
    ATTR_FILTER_SIGN,
    ATTR_GROUP,
    ATTR_MODE,
    ATTR_SCHEDULE,
    ATTR_THERMO_STATUS,
    INDOOR_ADDRESS_MODELS,
    KNOWN_AIR_DIRECTIONS,
    KNOWN_FAN_MODES,
)
from .protocol import AE200Alarm, AE200Group, AE200SystemInfo, AE200Unit


def _enabled(value: object) -> bool | None:
    """ENABLE/DISABLE flag -> bool; None when the controller said nothing."""

    text = str(value or "").strip().upper()
    if text == "ENABLE":
        return True
    if text == "DISABLE":
        return False
    return None


def _number(value: object) -> float | None:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


@dataclass(frozen=True, slots=True)
class GroupCapabilities:
    """What one group supports, from MnetGroupKind.

    Every accessor returns None when the controller did not report the
    relevant attribute, so callers can fall back to their own defaults.
    """

    attributes: Mapping[str, str] = field(default_factory=dict)

    @property
    def known(self) -> bool:
        return bool(self.attributes)

    @property
    def auto_mode(self) -> bool | None:
        return _enabled(self.attributes.get("AutoModeSW"))

    @property
    def dry_mode(self) -> bool | None:
        return _enabled(self.attributes.get("DryModeSW"))

    @property
    def fan_mode(self) -> bool | None:
        return _enabled(self.attributes.get("FanModeSW"))

    @property
    def fan_speeds(self) -> tuple[str, ...] | None:
        """Fan speeds, lowest first. 3STAGES is (LOW, MID1, HIGH): inferred."""

        stages = str(self.attributes.get("FanSpeedSW", "")).upper()
        speeds = {
            "2STAGES": ("LOW", "HIGH"),
            "3STAGES": ("LOW", "MID1", "HIGH"),
            "4STAGES": ("LOW", "MID1", "MID2", "HIGH"),
        }.get(stages)
        if speeds is None:
            return None
        if _enabled(self.attributes.get("FanAutoSW")):
            speeds = ("AUTO", *speeds)
        return speeds

    @property
    def air_directions(self) -> tuple[str, ...] | None:
        """Vane positions. The 4-stage set is inferred (MID2 is the fifth)."""

        stages = str(self.attributes.get("AirStageSW", "")).upper()
        positions = {
            "4STAGES": ("HORIZONTAL", "MID0", "MID1", "VERTICAL"),
            "5STAGES": ("HORIZONTAL", "MID0", "MID1", "MID2", "VERTICAL"),
        }.get(stages)
        if positions is None:
            return None
        if _enabled(self.attributes.get("AirAutoSW")):
            positions = ("AUTO", *positions)
        if _enabled(self.attributes.get("SwingSW")):
            positions = (*positions, "SWING")
        return positions

    @property
    def half_degree(self) -> bool | None:
        """TempDetail ENABLE probably means 0.5 degree steps (inferred)."""

        return _enabled(self.attributes.get("TempDetail"))

    def _range(self, index: int) -> tuple[float, float] | None:
        low = _number(self.attributes.get(f"TempRange1Low{index}"))
        high = _number(self.attributes.get(f"TempRange1High{index}"))
        if low is None or high is None or low >= high:
            return None
        return low, high

    def temp_range(self, raw_mode: str) -> tuple[float, float] | None:
        """Setpoint limits for a raw mode.

        Range 1 (19-30 on this site) is cool/dry. The mapping of ranges 2 and
        3 to heat and auto is inferred, so heat and auto use their overlap,
        which is safe whichever way round they really are.
        """

        mode = raw_mode.upper()
        first, second, third = self._range(1), self._range(2), self._range(3)
        if mode in {"HEAT", "AUTO", "AUTOCOOL", "AUTOHEAT"}:
            ranges = [r for r in (second, third) if r is not None]
            if ranges:
                return (
                    max(r[0] for r in ranges),
                    min(r[1] for r in ranges),
                )
            return first
        return first


def hvac_mode_names(
    capabilities: GroupCapabilities,
    *,
    seen_raw_modes: frozenset[str] = frozenset(),
    force_dry: bool = False,
    force_fan: bool = False,
) -> tuple[str, ...]:
    """Modes a group offers, as Home Assistant HVACMode values.

    With a capability record the controller decides. Without one, fall back
    to the legacy behaviour: heat/cool/auto always, dry and fan only when seen
    in use or enabled in the options.
    """

    modes = ["off", "cool", "heat"]
    if capabilities.known:
        if capabilities.auto_mode is not False:
            modes.append("auto")
        if capabilities.dry_mode is not False:
            modes.append("dry")
        if capabilities.fan_mode is not False:
            modes.append("fan_only")
        return tuple(modes)

    modes.append("auto")
    if "DRY" in seen_raw_modes or force_dry:
        modes.append("dry")
    if "FAN" in seen_raw_modes or force_fan:
        modes.append("fan_only")
    return tuple(modes)


def with_current(options: tuple[str, ...], current: str | None) -> list[str]:
    """Make sure the reported value is always one of the offered options."""

    result = list(options)
    if current and current not in result:
        result.append(current)
    return result


def fan_mode_options(
    capabilities: GroupCapabilities, current: str | None
) -> list[str]:
    return with_current(capabilities.fan_speeds or KNOWN_FAN_MODES, current)


def air_direction_options(
    capabilities: GroupCapabilities, current: str | None
) -> list[str]:
    return with_current(
        capabilities.air_directions or KNOWN_AIR_DIRECTIONS, current
    )


def hvac_action_name(
    drive: str,
    raw_mode: str,
    thermo: str | None,
) -> str | None:
    """HVACAction value, using ThermoStatus when the controller gave one.

    Returns None when the real action cannot be told (plain AUTO with the
    compressor demanding, since the heat/cool direction is not reported).
    """

    if drive.upper() != "ON":
        return "off"
    mode = raw_mode.upper()
    if mode == "DRY":
        return "drying"
    if mode == "FAN":
        return "fan"

    if thermo is None or thermo.upper() not in {"ON", "OFF"}:
        # Legacy inference from the mode alone.
        if mode in {"HEAT", "AUTOHEAT"}:
            return "heating"
        if mode in {"COOL", "AUTOCOOL"}:
            return "cooling"
        return "idle"

    if thermo.upper() == "OFF":
        return "idle"
    if mode in {"HEAT", "AUTOHEAT"}:
        return "heating"
    if mode in {"COOL", "AUTOCOOL"}:
        return "cooling"
    return None


@dataclass(frozen=True, slots=True)
class AE200Data:
    """Coordinator data shared by all entities."""

    groups: Mapping[str, AE200Group]
    statuses: Mapping[str, Mapping[str, str]]
    protocol_errors: tuple[Mapping[str, str], ...] = field(default_factory=tuple)
    stale_groups: frozenset[str] = field(default_factory=frozenset)
    using_stale_data: bool = False
    consecutive_poll_failures: int = 0
    last_poll_error: str | None = None
    # Per-address state, keyed by M-NET address.
    addresses: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    capabilities: Mapping[str, GroupCapabilities] = field(default_factory=dict)
    units: Mapping[str, AE200Unit] = field(default_factory=dict)
    # Indoor address -> outdoor unit address of its refrigerant system.
    ref_systems: Mapping[str, str] = field(default_factory=dict)
    system_info: AE200SystemInfo | None = None
    active_alarms: tuple[AE200Alarm, ...] = ()
    last_alarm: AE200Alarm | None = None
    listener_connected: bool = False

    @property
    def group_count(self) -> int:
        return len(self.groups)

    @property
    def running_count(self) -> int:
        return sum(
            1
            for status in self.statuses.values()
            if status.get(ATTR_DRIVE, "").upper() == "ON"
        )

    @property
    def fault_count(self) -> int:
        return sum(
            1
            for status in self.statuses.values()
            if status.get(ATTR_ERROR_SIGN, "").upper() not in {"", "OFF", "0"}
        )

    @property
    def filter_alert_count(self) -> int:
        return sum(
            1
            for status in self.statuses.values()
            if status.get(ATTR_FILTER_SIGN, "").upper() == "ON"
        )

    @property
    def scheduled_count(self) -> int:
        return sum(
            1
            for status in self.statuses.values()
            if status.get(ATTR_SCHEDULE, "").upper() == "ON"
        )

    def addresses_for_group(self, group_id: str) -> tuple[str, ...]:
        """Indoor addresses that belong to a group.

        Uses the Group attribute the controller reports per address. Without
        one, falls back to group N = address N, which holds on this site.
        """

        found = [
            address
            for address, attributes in self.addresses.items()
            if attributes.get(ATTR_GROUP) == group_id
        ]
        if not found and not self.addresses.get(group_id, {}).get(ATTR_GROUP):
            if group_id in self.addresses:
                found = [group_id]
        return tuple(
            address
            for address in found
            if address not in self.units
            or self.units[address].model in INDOOR_ADDRESS_MODELS
        )

    def thermo_status(self, group_id: str) -> str | None:
        """ON if any indoor address in the group is thermo-on, else OFF/None."""

        values = [
            str(self.addresses[address].get(ATTR_THERMO_STATUS, "")).upper()
            for address in self.addresses_for_group(group_id)
        ]
        values = [value for value in values if value in {"ON", "OFF"}]
        if not values:
            return None
        return "ON" if "ON" in values else "OFF"

    @property
    def stale_group_count(self) -> int:
        return len(self.stale_groups)

    @property
    def raw_modes(self) -> tuple[str, ...]:
        return tuple(
            sorted(
                {
                    status.get(ATTR_MODE, "").upper()
                    for status in self.statuses.values()
                    if status.get(ATTR_MODE)
                }
            )
        )


def as_float(value: object) -> float | None:
    """Convert a controller value to float when meaningful."""

    if value is None:
        return None
    text = str(value).strip()
    if not text or text in {"*", "--"}:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def is_on_value(value: object) -> bool:
    """Interpret common AE-200 on/active values."""

    return str(value or "").strip().upper() in {
        "ON",
        "ENABLE",
        "ENABLED",
        "PERMIT",
        "ACTIVE",
        "YES",
        "1",
    }


def is_problem_value(value: object) -> bool:
    """Interpret AE-200 fault-like values."""

    return str(value or "").strip().upper() not in {
        "",
        "OFF",
        "NONE",
        "NORMAL",
        "NO",
        "0",
        "*",
        "--",
    }
