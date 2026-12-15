"""Mitsubishi AE-200 integration."""

from __future__ import annotations

from dataclasses import dataclass
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import (
    CONF_NAME,
    CONF_TIMEOUT,
    CONTROLLER_MODEL,
    DEFAULT_NAME,
    DEFAULT_TIMEOUT,
    DOMAIN,
)
from .coordinator import AE200Coordinator
from .entity import controller_device_info
from .protocol import AE200Client

LOGGER = logging.getLogger(__name__)

# Entities that were always blank on real hardware and are no longer created.
REMOVED_ENTITY_KEYS = ("humidity", "outdoor_temperature", "occupancy")


@dataclass(slots=True)
class AE200RuntimeData:
    """Runtime data stored on the config entry."""

    client: AE200Client
    coordinator: AE200Coordinator


AE200ConfigEntry = ConfigEntry[AE200RuntimeData]

PLATFORMS = [
    Platform.CLIMATE,
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
]


async def async_setup(
    hass: HomeAssistant,
    config: dict,
) -> bool:
    """Set up the integration namespace."""

    return True


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AE200ConfigEntry,
) -> bool:
    """Set up an AE-200 config entry."""

    timeout = float(entry.options.get(CONF_TIMEOUT, DEFAULT_TIMEOUT))
    client = AE200Client(
        entry.data[CONF_HOST],
        async_get_clientsession(hass),
        timeout=timeout,
    )
    coordinator = AE200Coordinator(hass, entry, client)

    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = AE200RuntimeData(
        client=client,
        coordinator=coordinator,
    )

    # Key everything by the controller serial so a removed and re-added entry
    # lines up with the same IDs. Stored before the update listener is
    # attached so it does not trigger a reload. The migration is idempotent
    # and runs on every setup, which also repairs entries left half-migrated
    # by 1.2.0.
    serial = str(
        entry.data.get("serial")
        or (coordinator.system_info.serial if coordinator.system_info else "")
        or ""
    )
    if serial:
        if not entry.data.get("serial"):
            hass.config_entries.async_update_entry(
                entry, data={**entry.data, "serial": serial}
            )
        if serial != entry.entry_id:
            await _async_migrate_ids(hass, entry, entry.entry_id, serial)
    else:
        LOGGER.warning(
            "AE-200 %s did not report a serial number; entity IDs stay tied "
            "to the config entry until it does",
            entry.data[CONF_HOST],
        )
    _async_remove_obsolete_entities(hass, entry)

    controller_name = entry.data.get(CONF_NAME, entry.title or DEFAULT_NAME)
    device_info = controller_device_info(
        coordinator, coordinator.uid, controller_name
    )
    dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers=device_info["identifiers"],
        name=controller_name,
        manufacturer=device_info["manufacturer"],
        model=device_info["model"],
        sw_version=device_info.get("sw_version"),
        serial_number=device_info.get("serial_number"),
        configuration_url=device_info.get("configuration_url"),
    )

    entry.async_on_unload(
        entry.add_update_listener(_async_reload_entry)
    )
    await hass.config_entries.async_forward_entry_setups(
        entry,
        PLATFORMS,
    )
    coordinator.async_start_listener()
    return True


async def async_unload_entry(
    hass: HomeAssistant,
    entry: AE200ConfigEntry,
) -> bool:
    """Unload an AE-200 config entry."""

    unloaded = await hass.config_entries.async_unload_platforms(
        entry,
        PLATFORMS,
    )
    if unloaded:
        await entry.runtime_data.coordinator.async_stop_listener()
    return unloaded


async def _async_migrate_ids(
    hass: HomeAssistant,
    entry: AE200ConfigEntry,
    old: str,
    new: str,
) -> None:
    """Re-key unique IDs and device identifiers from entry ID to serial.

    If an entity already exists under the new ID (a duplicate created while
    the old one was not migrated), the duplicate is removed so the original
    keeps its entity ID, name and history.
    """

    registry = er.async_get(hass)
    prefix = f"{old}_"
    for entity in list(
        er.async_entries_for_config_entry(registry, entry.entry_id)
    ):
        if not entity.unique_id.startswith(prefix):
            continue
        target = f"{new}_{entity.unique_id[len(prefix):]}"
        duplicate = registry.async_get_entity_id(
            entity.domain, DOMAIN, target
        )
        if duplicate is not None:
            registry.async_remove(duplicate)
        try:
            registry.async_update_entity(entity.entity_id, new_unique_id=target)
        except ValueError as exc:
            LOGGER.warning("Could not migrate %s to the serial: %s", entity.entity_id, exc)

    device_registry = dr.async_get(hass)
    for device in dr.async_entries_for_config_entry(
        device_registry, entry.entry_id
    ):
        identifiers = set()
        changed = False
        for domain, identifier in device.identifiers:
            if domain == DOMAIN and (
                identifier == old or identifier.startswith(prefix)
            ):
                identifiers.add((domain, new + identifier[len(old):]))
                changed = True
            else:
                identifiers.add((domain, identifier))
        if changed:
            try:
                device_registry.async_update_device(
                    device.id, new_identifiers=identifiers
                )
            except ValueError as exc:
                LOGGER.warning("Could not migrate device %s: %s", device.id, exc)


@callback
def _async_remove_obsolete_entities(
    hass: HomeAssistant,
    entry: AE200ConfigEntry,
) -> None:
    """Drop entities for attributes that are always blank."""

    registry = er.async_get(hass)
    for entity in er.async_entries_for_config_entry(registry, entry.entry_id):
        if any(
            "_group_" in entity.unique_id and entity.unique_id.endswith(f"_{key}")
            for key in REMOVED_ENTITY_KEYS
        ):
            registry.async_remove(entity.entity_id)


async def _async_reload_entry(
    hass: HomeAssistant,
    entry: AE200ConfigEntry,
) -> None:
    """Reload when options change."""

    await hass.config_entries.async_reload(entry.entry_id)
