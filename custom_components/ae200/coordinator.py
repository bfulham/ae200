"""Data coordinator for Mitsubishi AE-200."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import timedelta
import logging
import time
from typing import Awaitable, Callable, Mapping, TypeVar

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    ALARM_HISTORY_POLL_SECONDS,
    ATTR_DRIVE,
    ATTR_MODE,
    BC_ADDRESS_MODEL,
    CONF_FAILURE_GRACE,
    CONF_POLL_RETRIES,
    CONF_RETRY_DELAY,
    CONF_UPDATE_INTERVAL,
    CONF_VERIFY_ATTEMPTS,
    CONF_VERIFY_WRITES,
    CONF_WRITE_DELAY,
    DEFAULT_FAILURE_GRACE,
    DEFAULT_POLL_RETRIES,
    DEFAULT_RETRY_DELAY,
    DEFAULT_UPDATE_INTERVAL,
    DEFAULT_VERIFY_ATTEMPTS,
    DEFAULT_VERIFY_WRITES,
    DEFAULT_WRITE_DELAY,
    DOMAIN,
    INDOOR_ADDRESS_ATTRIBUTES,
    INDOOR_ADDRESS_MODELS,
    MAX_SCAN_ADDRESS,
    OUTDOOR_ADDRESS_ATTRIBUTES,
    OUTDOOR_ADDRESS_MODELS,
    OUTDOOR_POLL_SECONDS,
    SCAN_ADDRESS_ATTRIBUTES,
)
from .models import AE200Data, GroupCapabilities
from .protocol import (
    AE200Alarm,
    AE200Client,
    AE200Error,
    AE200Group,
    AE200Listener,
    AE200Notify,
    AE200SystemInfo,
    AE200Unit,
    build_status_request,
    build_units,
    values_match,
)

_LOGGER = logging.getLogger(__name__)

REDISCOVERY_SECONDS = 30 * 60
REDISCOVERY_RETRY_SECONDS = 5 * 60

_T = TypeVar("_T")


class AE200Coordinator(DataUpdateCoordinator[AE200Data]):
    """Coordinate efficient controller-wide polling and serialized writes."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: AE200Client,
    ) -> None:
        self.entry = entry
        self.client = client
        self.groups: dict[str, AE200Group] = {}
        self._last_discovery = 0.0
        self._operation_lock = asyncio.Lock()
        self.last_write_error: str | None = None
        self.last_poll_error: str | None = None
        self.consecutive_poll_failures = 0
        self.using_stale_data = False

        # State that is not part of the group poll. Kept here (not only on
        # AE200Data) so push frames and writes can rebuild data cheaply.
        self.system_info: AE200SystemInfo | None = None
        self.capabilities: dict[str, GroupCapabilities] = {}
        self.units: dict[str, AE200Unit] = {}
        self.addresses: dict[str, dict[str, str]] = {}
        self.ref_systems: dict[str, str] = {}
        self.active_alarms: tuple[AE200Alarm, ...] = ()
        self.last_alarm: AE200Alarm | None = None
        self.listener_connected = False
        self._listener: AE200Listener | None = None
        self._listener_task: asyncio.Task | None = None
        self._listener_ever_connected = False
        self._last_outdoor_poll = 0.0
        self._last_history_poll = 0.0
        self._static_loaded = False

        update_interval = int(
            entry.options.get(
                CONF_UPDATE_INTERVAL,
                DEFAULT_UPDATE_INTERVAL,
            )
        )
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=update_interval),
            always_update=False,
        )

    @property
    def uid(self) -> str:
        """Stable prefix for unique IDs: the controller serial when known."""

        return str(self.entry.data.get("serial") or self.entry.entry_id)

    @property
    def verify_writes(self) -> bool:
        return bool(
            self.entry.options.get(
                CONF_VERIFY_WRITES,
                DEFAULT_VERIFY_WRITES,
            )
        )

    @property
    def verification_attempts(self) -> int:
        return int(
            self.entry.options.get(
                CONF_VERIFY_ATTEMPTS,
                DEFAULT_VERIFY_ATTEMPTS,
            )
        )

    @property
    def write_delay(self) -> float:
        return float(
            self.entry.options.get(
                CONF_WRITE_DELAY,
                DEFAULT_WRITE_DELAY,
            )
        )

    @property
    def poll_retries(self) -> int:
        return int(
            self.entry.options.get(
                CONF_POLL_RETRIES,
                DEFAULT_POLL_RETRIES,
            )
        )

    @property
    def retry_delay(self) -> float:
        return float(
            self.entry.options.get(
                CONF_RETRY_DELAY,
                DEFAULT_RETRY_DELAY,
            )
        )

    @property
    def failure_grace(self) -> int:
        return int(
            self.entry.options.get(
                CONF_FAILURE_GRACE,
                DEFAULT_FAILURE_GRACE,
            )
        )

    async def _async_retry(
        self,
        operation: Callable[[], Awaitable[_T]],
        description: str,
    ) -> _T:
        """Run a controller operation with bounded retries."""

        attempts = max(1, self.poll_retries + 1)
        last_error: AE200Error | None = None

        for attempt in range(attempts):
            try:
                return await operation()
            except asyncio.CancelledError:
                raise
            except AE200Error as exc:
                last_error = exc
                if attempt + 1 >= attempts:
                    break

                delay = self.retry_delay * (attempt + 1)
                _LOGGER.debug(
                    "AE-200 %s failed on attempt %s/%s: %s; "
                    "retrying in %.2f seconds",
                    description,
                    attempt + 1,
                    attempts,
                    exc,
                    delay,
                )
                await asyncio.sleep(delay)

        assert last_error is not None
        raise last_error

    async def _async_update_data(self) -> AE200Data:
        """Fetch all group states while tolerating brief controller dropouts."""

        try:
            async with self._operation_lock:
                await self._async_refresh_groups_if_due()
                result = await self._async_retry(
                    lambda: self.client.async_get_status(self.groups),
                    "status poll",
                )
                await self._async_poll_extras()
        except AE200Error as exc:
            return self._handle_poll_failure(exc)

        previous_statuses = (
            dict(self.data.statuses)
            if self.data is not None
            else {}
        )
        statuses = {
            group_id: dict(status)
            for group_id, status in result.statuses.items()
        }

        missing_groups = set(self.groups) - set(statuses)
        stale_groups: set[str] = set()

        # A partial AE-200 response should not erase otherwise valid
        # entities. Preserve the previous value only for groups omitted
        # from this poll and flag those groups as stale in diagnostics.
        for group_id in missing_groups:
            previous = previous_statuses.get(group_id)
            if previous is not None:
                statuses[group_id] = dict(previous)
                stale_groups.add(group_id)

        if self.consecutive_poll_failures:
            _LOGGER.info(
                "AE-200 communication recovered after %s failed poll(s)",
                self.consecutive_poll_failures,
            )

        self.consecutive_poll_failures = 0
        self.last_poll_error = None
        self.using_stale_data = bool(stale_groups)

        if result.errors:
            _LOGGER.debug(
                "AE-200 returned protocol warnings: %s",
                result.errors,
            )

        return self._build_data(
            statuses=statuses,
            protocol_errors=result.errors,
            stale_groups=frozenset(stale_groups),
        )

    def _build_data(
        self,
        *,
        statuses: Mapping[str, Mapping[str, str]],
        protocol_errors: tuple[Mapping[str, str], ...] = (),
        stale_groups: frozenset[str] = frozenset(),
        consecutive_poll_failures: int = 0,
        last_poll_error: str | None = None,
    ) -> AE200Data:
        return AE200Data(
            groups=dict(self.groups),
            statuses=statuses,
            protocol_errors=protocol_errors,
            stale_groups=stale_groups,
            using_stale_data=bool(stale_groups) or bool(consecutive_poll_failures),
            consecutive_poll_failures=consecutive_poll_failures,
            last_poll_error=last_poll_error,
            addresses={a: dict(v) for a, v in self.addresses.items()},
            capabilities=dict(self.capabilities),
            units=dict(self.units),
            ref_systems=dict(self.ref_systems),
            system_info=self.system_info,
            active_alarms=self.active_alarms,
            last_alarm=self.last_alarm,
            listener_connected=self.listener_connected,
        )

    async def _async_best_effort(
        self,
        operation: Callable[[], Awaitable[_T]],
        description: str,
    ) -> _T | None:
        """Run optional enrichment; a failure must never fail the poll."""

        try:
            return await operation()
        except asyncio.CancelledError:
            raise
        except AE200Error as exc:
            _LOGGER.debug("AE-200 %s unavailable: %s", description, exc)
            return None

    async def _async_poll_extras(self) -> None:
        """Poll per-address and alarm data. Caller holds the operation lock."""

        # Indoor addresses must be queried on their own: mixing in outdoor,
        # BC or the system controller makes ThermoStatus fail for the batch.
        indoor = sorted(
            (
                address
                for address, unit in self.units.items()
                if unit.model in INDOOR_ADDRESS_MODELS
            ),
            key=int,
        ) or sorted(self.groups, key=lambda value: (len(value), value))
        if indoor:
            records = await self._async_best_effort(
                lambda: self.client.async_get_addresses(
                    indoor, INDOOR_ADDRESS_ATTRIBUTES
                ),
                "indoor address poll",
            )
            for address, attributes in (records or {}).items():
                self.addresses.setdefault(address, {}).update(attributes)

        alarms = await self._async_best_effort(
            self.client.async_get_active_alarms,
            "active alarm poll",
        )
        if alarms is not None:
            self.active_alarms = tuple(alarms)

        now = time.monotonic()
        if now - self._last_outdoor_poll >= OUTDOOR_POLL_SECONDS:
            self._last_outdoor_poll = now
            await self._async_poll_outdoor()
        if now - self._last_history_poll >= ALARM_HISTORY_POLL_SECONDS:
            self._last_history_poll = now
            await self._async_poll_alarm_history()

    async def _async_poll_outdoor(self) -> None:
        """Outdoor units and BC controllers, one request per address."""

        for address, unit in sorted(self.units.items(), key=lambda i: int(i[0])):
            if unit.model in OUTDOOR_ADDRESS_MODELS:
                attributes = OUTDOOR_ADDRESS_ATTRIBUTES
            elif unit.model == BC_ADDRESS_MODEL:
                attributes = ("ErrorSign",)
            else:
                continue
            records = await self._async_best_effort(
                lambda a=address, at=attributes: self.client.async_get_addresses(
                    [a], at
                ),
                f"unit {address} poll",
            )
            for key, values in (records or {}).items():
                self.addresses.setdefault(key, {}).update(values)

    async def _async_poll_alarm_history(self) -> None:
        records: list[AE200Alarm] = []
        for level in (0, 2):
            found = await self._async_best_effort(
                lambda lv=level: self.client.async_get_alarm_history(lv),
                f"alarm history level {level}",
            )
            records.extend(found or [])
        if records:
            self.last_alarm = max(records, key=lambda alarm: alarm.sort_key)

    async def _async_refresh_static(self) -> None:
        """Load identity, capabilities, bus layout and refrigerant systems.

        Everything here is best effort; the integration works without it by
        falling back to its previous defaults.
        """

        info = await self._async_best_effort(
            self.client.async_get_system_data, "SystemData"
        )
        if info is not None:
            self.system_info = info

        if self.groups:
            kinds = await self._async_best_effort(
                lambda: self.client.async_get_group_kinds(self.groups),
                "MnetGroupKind",
            )
            if kinds:
                self.capabilities = {
                    group_id: GroupCapabilities(attributes)
                    for group_id, attributes in kinds.items()
                }

        scan = await self._async_best_effort(
            lambda: self.client.async_get_addresses(
                [str(n) for n in range(0, MAX_SCAN_ADDRESS + 1)],
                SCAN_ADDRESS_ATTRIBUTES,
            ),
            "address scan",
        )
        if scan:
            self.units = build_units(scan)
            for address, attributes in scan.items():
                if address in self.units:
                    self.addresses.setdefault(address, {}).update(attributes)

        ref_systems: dict[str, str] = {}
        for address, unit in self.units.items():
            if unit.model not in OUTDOOR_ADDRESS_MODELS:
                continue
            members = await self._async_best_effort(
                lambda a=address: self.client.async_get_ref_system(a),
                f"refrigerant system {address}",
            )
            for member in members or []:
                if member != address:
                    ref_systems[member] = address
        if ref_systems or self.units:
            self.ref_systems = ref_systems
        self._static_loaded = True

    async def _async_refresh_groups_if_due(self) -> None:
        """Rediscover groups without letting a transient failure stop polling."""

        now = time.monotonic()
        if (
            self.groups
            and now - self._last_discovery < REDISCOVERY_SECONDS
        ):
            return

        try:
            discovered = await self._async_retry(
                self.client.async_discover_groups,
                "group discovery",
            )
        except AE200Error:
            if not self.groups:
                raise

            # Keep the known group list and retry discovery in five
            # minutes. Normal status polling can continue meanwhile.
            self._last_discovery = (
                now
                - REDISCOVERY_SECONDS
                + REDISCOVERY_RETRY_SECONDS
            )
            _LOGGER.warning(
                "AE-200 group rediscovery failed; continuing with the "
                "existing %s group(s)",
                len(self.groups),
            )
            return

        self.groups = dict(discovered)
        self._last_discovery = now
        await self._async_refresh_static()

    def _handle_poll_failure(self, exc: AE200Error) -> AE200Data:
        """Keep the last good data during a short communication outage."""

        self.consecutive_poll_failures += 1
        self.last_poll_error = str(exc)

        can_use_cache = (
            self.data is not None
            and bool(self.data.statuses)
            and self.consecutive_poll_failures <= self.failure_grace
        )

        if can_use_cache:
            self.using_stale_data = True
            if self.consecutive_poll_failures == 1:
                _LOGGER.warning(
                    "AE-200 poll failed; retaining the last good state "
                    "for up to %s failed poll(s): %s",
                    self.failure_grace,
                    exc,
                )
            else:
                _LOGGER.debug(
                    "AE-200 poll failure %s/%s; retaining cached state: %s",
                    self.consecutive_poll_failures,
                    self.failure_grace,
                    exc,
                )

            return self._build_data(
                statuses={
                    group_id: dict(status)
                    for group_id, status in self.data.statuses.items()
                },
                protocol_errors=self.data.protocol_errors,
                stale_groups=frozenset(self.data.statuses),
                consecutive_poll_failures=self.consecutive_poll_failures,
                last_poll_error=str(exc),
            )

        self.using_stale_data = False
        raise UpdateFailed(
            "AE-200 communication failed "
            f"{self.consecutive_poll_failures} consecutive time(s): {exc}"
        ) from exc

    async def async_force_rediscovery(self) -> None:
        """Rediscover groups on the next refresh."""

        self._last_discovery = 0.0
        await self.async_request_refresh()

    async def async_set_hvac_mode(
        self,
        group_id: str,
        raw_mode: str | None,
    ) -> None:
        """Set power/mode for exactly one group."""

        async with self._operation_lock:
            try:
                status = self._status_for(group_id)
                expected: dict[str, str] = {}

                if raw_mode is None:
                    await self.client.async_set_attributes(
                        group_id,
                        {ATTR_DRIVE: "OFF"},
                    )
                    expected[ATTR_DRIVE] = "OFF"
                else:
                    if status.get(ATTR_DRIVE, "").upper() != "ON":
                        await self.client.async_set_attributes(
                            group_id,
                            {ATTR_DRIVE: "ON"},
                        )
                        expected[ATTR_DRIVE] = "ON"

                    if not values_match(
                        ATTR_MODE,
                        raw_mode,
                        status.get(ATTR_MODE, ""),
                    ):
                        await self.client.async_set_attributes(
                            group_id,
                            {ATTR_MODE: raw_mode},
                        )
                    expected[ATTR_MODE] = raw_mode
                    expected[ATTR_DRIVE] = "ON"

                await self._async_read_back_locked(
                    group_id,
                    expected,
                )
            except HomeAssistantError:
                raise
            except AE200Error as exc:
                self.last_write_error = str(exc)
                raise HomeAssistantError(str(exc)) from exc

    async def async_set_attributes(
        self,
        group_id: str,
        attributes: Mapping[str, object],
    ) -> None:
        """Write and refresh exactly one group."""

        async with self._operation_lock:
            try:
                sent = await self.client.async_set_attributes(
                    group_id,
                    attributes,
                )
                await self._async_read_back_locked(group_id, sent)
            except HomeAssistantError:
                raise
            except AE200Error as exc:
                self.last_write_error = str(exc)
                raise HomeAssistantError(str(exc)) from exc

    def _status_for(self, group_id: str) -> Mapping[str, str]:
        if self.data is None:
            return {}
        return self.data.statuses.get(group_id, {})

    async def _async_read_back_locked(
        self,
        group_id: str,
        expected: Mapping[str, object],
    ) -> None:
        """Read back the target group and merge it into coordinator data."""

        attempts = self.verification_attempts if self.verify_writes else 1
        latest: Mapping[str, str] | None = None
        error: Exception | None = None

        for attempt in range(max(1, attempts)):
            if self.write_delay > 0:
                await asyncio.sleep(self.write_delay)

            try:
                result = await self.client.async_get_status([group_id])
                latest = result.statuses.get(group_id)
                error = None
            except AE200Error as exc:
                error = exc
                continue

            if latest is None:
                continue

            self._merge_group_status(
                group_id,
                latest,
                result.errors,
            )

            if not self.verify_writes:
                self.last_write_error = None
                return

            if all(
                values_match(key, value, latest.get(key, ""))
                for key, value in expected.items()
            ):
                self.last_write_error = None
                return

            _LOGGER.debug(
                "Write verification attempt %s/%s did not yet match for "
                "group %s. Expected %s, received %s",
                attempt + 1,
                attempts,
                group_id,
                expected,
                latest,
            )

        if error is not None:
            message = f"Unable to read back group {group_id}: {error}"
        else:
            message = (
                f"AE-200 did not confirm the requested values for group "
                f"{group_id}. Expected {dict(expected)}, received "
                f"{dict(latest or {})}"
            )
        self.last_write_error = message
        raise HomeAssistantError(message)

    def _merge_group_status(
        self,
        group_id: str,
        status: Mapping[str, str],
        errors: tuple[Mapping[str, str], ...],
    ) -> None:
        current_statuses = (
            dict(self.data.statuses) if self.data is not None else {}
        )
        current_statuses[group_id] = dict(status)

        current_stale = (
            set(self.data.stale_groups)
            if self.data is not None
            else set()
        )
        current_stale.discard(group_id)

        self.async_set_updated_data(
            self._build_data(
                statuses=current_statuses,
                protocol_errors=errors,
                stale_groups=frozenset(current_stale),
            )
        )

    # ------------------------------------------------------------------
    # Push channel
    # ------------------------------------------------------------------

    def _keepalive_payload(self) -> str | None:
        group_id = next(iter(self.groups), None)
        if group_id is None:
            return None
        return build_status_request([group_id], (ATTR_DRIVE,))

    def async_start_listener(self) -> None:
        """Start the persistent push listener (idempotent)."""

        if self._listener_task is not None and not self._listener_task.done():
            return
        self._listener = AE200Listener(
            self.client,
            self._handle_notify,
            self._keepalive_payload,
            self._handle_listener_state,
        )
        self._listener_task = self.entry.async_create_background_task(
            self.hass,
            self._listener.run(),
            f"ae200 push listener {self.client.host}",
        )

    async def async_stop_listener(self) -> None:
        task, self._listener_task = self._listener_task, None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    @callback
    def _handle_listener_state(self, connected: bool) -> None:
        was_connected_before = self._listener_ever_connected
        self.listener_connected = connected
        if connected:
            self._listener_ever_connected = True
        if self.data is not None:
            self.data = replace(self.data, listener_connected=connected)
            self.async_update_listeners()
        if connected and was_connected_before:
            # Pushes were missed while offline; resync from a full poll.
            self.hass.async_create_task(self.async_request_refresh())

    @callback
    def _handle_notify(self, notify: AE200Notify) -> None:
        """Merge pushed deltas into the current data.

        Deliberately avoids async_set_updated_data: that reschedules the poll
        timer, and pushes arrive every ~10 s, so the backstop poll would never
        run.
        """

        if self.data is None:
            return

        statuses = {k: dict(v) for k, v in self.data.statuses.items()}
        stale = set(self.data.stale_groups)
        for group_id, values in notify.groups.items():
            if group_id in self.groups:
                statuses.setdefault(group_id, {}).update(values)
                stale.discard(group_id)
        for address, values in notify.addresses.items():
            if address in self.addresses or address in self.units or (
                not self.units and address in self.groups
            ):
                self.addresses.setdefault(address, {}).update(values)

        self.data = self._build_data(
            statuses=statuses,
            protocol_errors=self.data.protocol_errors,
            stale_groups=frozenset(stale),
            consecutive_poll_failures=self.data.consecutive_poll_failures,
            last_poll_error=self.data.last_poll_error,
        )
        self.async_update_listeners()
