"""Binary sensor platform for Mitsubishi AE-200."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import (
    ATTR_CHECK_WATER,
    CONF_NAME,
    DEFAULT_NAME,
    ATTR_ENERGY_CONTROL,
    ATTR_ERROR_SIGN,
    ATTR_FILTER_SIGN,
    ATTR_HOLD,
    ATTR_MODE_STATUS,
    ATTR_REMOTE_CONTROL,
    ATTR_SCHEDULE,
    ATTR_DEFROST_STATUS,
    ATTR_SCHEDULE_AVAILABLE,
    OUTDOOR_ADDRESS_MODELS,
)
from .entity import (
    AE200ControllerEntity,
    AE200GroupEntity,
    AE200UnitEntity,
)
from .models import is_on_value, is_problem_value


@dataclass(frozen=True, slots=True)
class BinaryDescription:
    key: str
    name: str
    value_fn: Callable[[dict[str, str]], bool | None]
    device_class: BinarySensorDeviceClass | None = None
    icon: str | None = None
    enabled_default: bool = False
    # Only create the entity when the controller reports this attribute for
    # the group; many attributes are blank on hardware that lacks the feature.
    source_key: str | None = None


def _has_value(value: object) -> bool:
    return str(value or "").strip() not in {"", "*", "--"}


BINARY_SENSORS = (
    BinaryDescription(
        key="error",
        name="Error",
        value_fn=lambda status: is_problem_value(
            status.get(ATTR_ERROR_SIGN)
        ),
        device_class=BinarySensorDeviceClass.PROBLEM,
        enabled_default=True,
    ),
    BinaryDescription(
        key="filter",
        name="Filter service",
        value_fn=lambda status: is_on_value(
            status.get(ATTR_FILTER_SIGN)
        ),
        device_class=BinarySensorDeviceClass.PROBLEM,
        enabled_default=False,
        source_key=ATTR_FILTER_SIGN,
    ),
    BinaryDescription(
        key="check_water",
        name="Check water",
        value_fn=lambda status: is_problem_value(
            status.get(ATTR_CHECK_WATER)
        ),
        device_class=BinarySensorDeviceClass.PROBLEM,
        enabled_default=True,
        source_key=ATTR_CHECK_WATER,
    ),
    BinaryDescription(
        key="schedule",
        name="Schedule active",
        value_fn=lambda status: is_on_value(
            status.get(ATTR_SCHEDULE)
        ),
        icon="mdi:calendar-clock",
        source_key=ATTR_SCHEDULE,
    ),
    BinaryDescription(
        key="hold",
        name="Hold active",
        value_fn=lambda status: is_on_value(
            status.get(ATTR_HOLD)
        ),
        icon="mdi:pause-circle",
        source_key=ATTR_HOLD,
    ),
    BinaryDescription(
        key="energy_control",
        name="Energy control active",
        value_fn=lambda status: is_on_value(
            status.get(ATTR_ENERGY_CONTROL)
        ),
        icon="mdi:leaf",
        source_key=ATTR_ENERGY_CONTROL,
    ),
    BinaryDescription(
        key="remote_control_permitted",
        name="Remote control permitted",
        value_fn=lambda status: is_on_value(
            status.get(ATTR_REMOTE_CONTROL)
        ),
        icon="mdi:remote",
        source_key=ATTR_REMOTE_CONTROL,
    ),
    BinaryDescription(
        key="mode_control_enabled",
        name="Mode control enabled",
        value_fn=lambda status: is_on_value(
            status.get(ATTR_MODE_STATUS)
        ),
        icon="mdi:lock-open-variant",
        source_key=ATTR_MODE_STATUS,
    ),
    BinaryDescription(
        key="schedule_available",
        name="Schedule available",
        value_fn=lambda status: is_on_value(
            status.get(ATTR_SCHEDULE_AVAILABLE)
        ),
        icon="mdi:calendar-check",
        source_key=ATTR_SCHEDULE_AVAILABLE,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up AE-200 binary sensors."""

    coordinator = entry.runtime_data.coordinator
    known_groups: set[str] = set()
    known_units: set[str] = set()

    controller_name = entry.data.get(CONF_NAME, entry.title or DEFAULT_NAME)
    async_add_entities(
        [
            AE200ListenerBinarySensor(
                coordinator, coordinator.uid, controller_name
            )
        ]
    )

    @callback
    def async_add_new_units() -> None:
        entities: list[BinarySensorEntity] = []
        for address, unit in coordinator.data.units.items():
            if address in known_units or (
                unit.model not in OUTDOOR_ADDRESS_MODELS
                and unit.model != "BC"
            ):
                continue
            known_units.add(address)
            entities.append(
                AE200UnitProblemSensor(coordinator, coordinator.uid, unit)
            )
            if unit.model in OUTDOOR_ADDRESS_MODELS:
                entities.append(
                    AE200UnitDefrostSensor(coordinator, coordinator.uid, unit)
                )
        if entities:
            async_add_entities(entities)

    @callback
    def async_add_new_groups() -> None:
        entities = []
        for group_id, group in coordinator.data.groups.items():
            if group_id in known_groups:
                continue
            known_groups.add(group_id)
            status = coordinator.data.statuses.get(group_id, {})
            entities.extend(
                AE200GroupBinarySensor(
                    coordinator,
                    coordinator.uid,
                    group,
                    description,
                )
                for description in BINARY_SENSORS
                if description.source_key is None
                or _has_value(status.get(description.source_key))
            )
        if entities:
            async_add_entities(entities)

    async_add_new_groups()
    async_add_new_units()
    entry.async_on_unload(
        coordinator.async_add_listener(async_add_new_groups)
    )
    entry.async_on_unload(
        coordinator.async_add_listener(async_add_new_units)
    )


class AE200GroupBinarySensor(
    AE200GroupEntity,
    BinarySensorEntity,
):
    """One AE-200 diagnostic binary sensor."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self,
        coordinator,
        entry_id,
        group,
        description: BinaryDescription,
    ) -> None:
        super().__init__(
            coordinator,
            entry_id,
            group,
            description.key,
        )
        self.description = description
        self._attr_name = description.name
        self._attr_device_class = description.device_class
        self._attr_icon = description.icon
        self._attr_entity_registry_enabled_default = (
            description.enabled_default
        )

    @property
    def is_on(self) -> bool | None:
        return self.description.value_fn(dict(self.status))


class AE200ListenerBinarySensor(AE200ControllerEntity, BinarySensorEntity):
    """Whether the push channel is up. Off means polling only."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_name = "Push connection"

    def __init__(self, coordinator, entry_id, controller_name) -> None:
        super().__init__(coordinator, entry_id, controller_name, "push_connection")

    @property
    def is_on(self) -> bool:
        return self.coordinator.data.listener_connected


class AE200UnitProblemSensor(AE200UnitEntity, BinarySensorEntity):
    """ErrorSign of an outdoor unit or BC controller."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_name = "Error"

    def __init__(self, coordinator, entry_id, unit) -> None:
        super().__init__(coordinator, entry_id, unit, "error")

    @property
    def is_on(self) -> bool | None:
        value = self.values.get(ATTR_ERROR_SIGN)
        return None if value is None else is_problem_value(value)


class AE200UnitDefrostSensor(AE200UnitEntity, BinarySensorEntity):
    """Defrost state of an outdoor unit."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:snowflake-melt"
    _attr_name = "Defrost"

    def __init__(self, coordinator, entry_id, unit) -> None:
        super().__init__(coordinator, entry_id, unit, "defrost")

    @property
    def is_on(self) -> bool | None:
        value = self.values.get(ATTR_DEFROST_STATUS)
        if not _has_value(value):
            return None
        return is_on_value(value)
