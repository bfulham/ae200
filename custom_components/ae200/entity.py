"""Shared entity base classes for Mitsubishi AE-200."""

from __future__ import annotations

from typing import Mapping

from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    CONTROLLER_MODEL,
    DOMAIN,
    INDOOR_UNIT_MODEL,
    MANUFACTURER,
)
from .coordinator import AE200Coordinator
from .protocol import AE200Group, AE200Unit

UNIT_KIND_NAMES = {
    "OC": "Outdoor unit",
    "OS": "Outdoor sub unit",
    "BC": "BC controller",
}


def controller_device_info(
    coordinator: AE200Coordinator,
    uid: str,
    controller_name: str,
) -> DeviceInfo:
    """Device info for the controller, filled from SystemData when known."""

    info = coordinator.system_info
    return DeviceInfo(
        identifiers={(DOMAIN, uid)},
        name=controller_name,
        manufacturer=MANUFACTURER,
        model=(info.model if info and info.model else CONTROLLER_MODEL),
        sw_version=info.version if info else None,
        serial_number=info.serial if info else None,
        configuration_url=f"http://{coordinator.client.host}",
    )


class AE200GroupEntity(CoordinatorEntity[AE200Coordinator]):
    """Base entity for one AE-200 group."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: AE200Coordinator,
        entry_id: str,
        group: AE200Group,
        entity_key: str,
    ) -> None:
        super().__init__(coordinator)
        self.group_id = group.group_id
        self.group_name = group.name
        self._attr_unique_id = (
            f"{entry_id}_group_{group.group_id}_{entity_key}"
        )
        self._attr_device_info = DeviceInfo(
            identifiers={
                (DOMAIN, f"{entry_id}_group_{group.group_id}")
            },
            name=group.name,
            manufacturer=MANUFACTURER,
            model=INDOOR_UNIT_MODEL,
            via_device=(DOMAIN, entry_id),
        )

    @property
    def status(self) -> Mapping[str, str]:
        """Return current cached group status."""

        if self.coordinator.data is None:
            return {}
        return self.coordinator.data.statuses.get(self.group_id, {})

    @property
    def data_is_stale(self) -> bool:
        """Return whether this group is using cached data."""

        return (
            self.coordinator.data is not None
            and self.group_id in self.coordinator.data.stale_groups
        )

    @property
    def available(self) -> bool:
        """Return whether the group is available."""

        return super().available and bool(self.status)


class AE200ControllerEntity(CoordinatorEntity[AE200Coordinator]):
    """Base entity attached to the AE-200 controller device."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: AE200Coordinator,
        entry_id: str,
        controller_name: str,
        entity_key: str,
    ) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry_id}_controller_{entity_key}"
        self._attr_device_info = controller_device_info(
            coordinator, entry_id, controller_name
        )


class AE200UnitEntity(CoordinatorEntity[AE200Coordinator]):
    """Base entity for an outdoor unit or BC controller (per M-NET address)."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: AE200Coordinator,
        entry_id: str,
        unit: AE200Unit,
        entity_key: str,
    ) -> None:
        super().__init__(coordinator)
        self.address = unit.address
        self._attr_unique_id = f"{entry_id}_unit_{unit.address}_{entity_key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{entry_id}_unit_{unit.address}")},
            name=f"{UNIT_KIND_NAMES.get(unit.model, unit.model)} {unit.address}",
            manufacturer=MANUFACTURER,
            model=unit.model,
            via_device=(DOMAIN, entry_id),
        )

    @property
    def values(self) -> Mapping[str, str]:
        if self.coordinator.data is None:
            return {}
        return self.coordinator.data.addresses.get(self.address, {})

    @property
    def available(self) -> bool:
        return super().available and bool(self.values)
