"""Low-level WebSocket/XML protocol for Mitsubishi AE-200 controllers."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import logging
import re
import time
from typing import Awaitable, Callable, Iterable, Mapping
from urllib.parse import urlparse
import xml.etree.ElementTree as ET

from aiohttp import (
    ClientConnectionError,
    ClientError,
    ClientSession,
    ClientWSTimeout,
    WSMsgType,
)

from .const import (
    ALARM_CODE_TEXT,
    ATTR_AIR_DIRECTION,
    ATTR_DRIVE,
    ATTR_FAN_SPEED,
    ATTR_MODE,
    ATTR_SET_TEMP,
    AUTO_RAW_MODES,
    GROUP_KIND_ATTRIBUTES,
    KEEPALIVE_SECONDS,
    KNOWN_AIR_DIRECTIONS,
    KNOWN_FAN_MODES,
    LISTENER_BACKOFF_MAX,
    LISTENER_BACKOFF_MIN,
    RAW_MODE_COOL,
    RAW_MODE_DRY,
    RAW_MODE_FAN,
    RAW_MODE_HEAT,
    STATUS_ATTRIBUTES,
    WRITABLE_ATTRIBUTES,
)

_LOGGER = logging.getLogger(__name__)

_ATTRIBUTE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_.:-]*")

DISCOVERY_REQUEST = """<?xml version="1.0" encoding="UTF-8" ?>
<Packet>
  <Command>getRequest</Command>
  <DatabaseManager>
    <ControlGroup>
      <MnetList />
    </ControlGroup>
  </DatabaseManager>
</Packet>
"""


class AE200Error(RuntimeError):
    """Base exception for AE-200 communication errors."""


class AE200ConnectionError(AE200Error):
    """Raised when the controller cannot be reached."""


class AE200ProtocolError(AE200Error):
    """Raised when the controller returns invalid or unusable data."""


class AE200WriteError(AE200Error):
    """Raised when a write is rejected or cannot be verified."""


@dataclass(frozen=True, slots=True)
class AE200Group:
    """One group discovered from the controller."""

    group_id: str
    name: str
    discovery_attributes: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class AE200StatusResult:
    """Parsed status response."""

    statuses: Mapping[str, Mapping[str, str]]
    errors: tuple[Mapping[str, str], ...] = ()
    command: str = ""
    raw_response: str = ""


def clean_host(value: str) -> str:
    """Return a host[:port] value suitable for the AE-200 URL."""

    candidate = value.strip()
    if not candidate:
        raise AE200ProtocolError("The controller host is empty")

    if "://" not in candidate:
        candidate = f"http://{candidate}"

    parsed = urlparse(candidate)
    host = parsed.netloc or parsed.path
    host = host.split("/")[0].strip()
    if not host or any(character.isspace() for character in host):
        raise AE200ProtocolError("The controller host is invalid")
    return host


def build_status_request(
    group_ids: Iterable[str],
    attributes: Iterable[str] = STATUS_ATTRIBUTES,
) -> str:
    """Build one batched, read-only status request."""

    root = ET.Element("Packet")
    ET.SubElement(root, "Command").text = "getRequest"
    database = ET.SubElement(root, "DatabaseManager")

    requested_attributes: dict[str, str] = {}
    for attribute in attributes:
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.:-]*", attribute):
            raise AE200ProtocolError(f"Invalid status attribute: {attribute!r}")
        if attribute == "Group":
            continue
        requested_attributes[attribute] = "*"

    count = 0
    for raw_group_id in group_ids:
        group_id = str(raw_group_id).strip()
        if not group_id:
            raise AE200ProtocolError("A group ID is empty")
        ET.SubElement(
            database,
            "Mnet",
            {"Group": group_id, **requested_attributes},
        )
        count += 1

    if count == 0:
        raise AE200ProtocolError("No groups were supplied")

    return ET.tostring(root, encoding="unicode", xml_declaration=True)


def _normalise_write_value(attribute: str, value: object) -> str:
    text = str(value).strip().upper()

    if attribute == ATTR_DRIVE:
        if text not in {"ON", "OFF"}:
            raise AE200WriteError(f"Unsupported power value: {value!r}")
        return text

    if attribute == ATTR_MODE:
        allowed = {
            *AUTO_RAW_MODES,
            RAW_MODE_COOL,
            RAW_MODE_HEAT,
            RAW_MODE_DRY,
            RAW_MODE_FAN,
        }
        if text not in allowed:
            raise AE200WriteError(f"Unsupported mode value: {value!r}")
        return text

    if attribute == ATTR_FAN_SPEED:
        if text not in KNOWN_FAN_MODES:
            raise AE200WriteError(f"Unsupported fan value: {value!r}")
        return text

    if attribute == ATTR_AIR_DIRECTION:
        if text not in KNOWN_AIR_DIRECTIONS:
            raise AE200WriteError(
                f"Unsupported air-direction value: {value!r}"
            )
        return text

    if attribute == ATTR_SET_TEMP:
        try:
            number = float(str(value))
        except (TypeError, ValueError) as exc:
            raise AE200WriteError(
                f"Invalid temperature value: {value!r}"
            ) from exc
        if not 5.0 <= number <= 40.0:
            raise AE200WriteError(
                f"Temperature {number:g} °C is outside the protocol safety range"
            )
        return f"{number:g}"

    raise AE200WriteError(f"Attribute {attribute!r} is not writable")


def build_set_request(
    group_id: str,
    attributes: Mapping[str, object],
) -> tuple[str, dict[str, str]]:
    """Build a write request for exactly one group."""

    target = str(group_id).strip()
    if not target:
        raise AE200WriteError("The target group ID is empty")
    if not attributes:
        raise AE200WriteError("No attributes were supplied")

    normalised: dict[str, str] = {}
    for key, value in attributes.items():
        if key not in WRITABLE_ATTRIBUTES:
            raise AE200WriteError(f"Attribute {key!r} is not writable")
        normalised[key] = _normalise_write_value(key, value)

    root = ET.Element("Packet")
    ET.SubElement(root, "Command").text = "setRequest"
    database = ET.SubElement(root, "DatabaseManager")
    ET.SubElement(database, "Mnet", {"Group": target, **normalised})

    payload = ET.tostring(root, encoding="unicode", xml_declaration=True)

    # Defensive invariant: every write must address exactly one Mnet node.
    parsed = ET.fromstring(payload)
    nodes = parsed.findall("./DatabaseManager/Mnet")
    if len(nodes) != 1 or nodes[0].get("Group") != target:
        raise AE200WriteError("Unsafe write payload generated")

    return payload, normalised


def parse_discovery(xml_text: str) -> dict[str, AE200Group]:
    """Parse group discovery XML."""

    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise AE200ProtocolError("Discovery response is not valid XML") from exc

    groups: dict[str, AE200Group] = {}
    for node in root.findall(".//MnetRecord"):
        group_id = (node.get("Group") or "").strip()
        if not group_id:
            continue
        name = (
            node.get("GroupNameWeb")
            or node.get("GroupName")
            or f"Group {group_id}"
        ).strip()
        groups[group_id] = AE200Group(
            group_id=group_id,
            name=name,
            discovery_attributes=dict(node.attrib),
        )

    if not groups:
        raise AE200ProtocolError("The controller returned no Mnet groups")
    return groups


def parse_status(xml_text: str) -> AE200StatusResult:
    """Parse an AE-200 status response, preserving protocol errors."""

    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise AE200ProtocolError("Status response is not valid XML") from exc

    command = (root.findtext("./Command") or "").strip()
    statuses: dict[str, dict[str, str]] = {}
    for node in root.findall(".//Mnet"):
        group_id = (node.get("Group") or "").strip()
        if group_id:
            statuses[group_id] = dict(node.attrib)

    errors = tuple(dict(node.attrib) for node in root.findall(".//ERROR"))
    if not statuses:
        message = "; ".join(
            f"{error.get('Point', '?')}: {error.get('Message', 'error')}"
            for error in errors
        )
        raise AE200ProtocolError(
            "The controller returned no status records"
            + (f" ({message})" if message else "")
        )

    return AE200StatusResult(
        statuses=statuses,
        errors=errors,
        command=command,
        raw_response=xml_text,
    )


@dataclass(frozen=True, slots=True)
class AE200Notify:
    """Changed values pushed by the controller (notifyRequest)."""

    groups: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    addresses: Mapping[str, Mapping[str, str]] = field(default_factory=dict)

    @property
    def empty(self) -> bool:
        return not self.groups and not self.addresses


@dataclass(frozen=True, slots=True)
class AE200SystemInfo:
    """Controller identity from SystemData."""

    model: str | None = None
    version: str | None = None
    interface_version: str | None = None
    name: str | None = None
    serial: str | None = None


@dataclass(frozen=True, slots=True)
class AE200Unit:
    """One M-NET address found on the bus."""

    address: str
    model: str
    attributes: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class AE200Alarm:
    """One alarm record, kept raw because attribute names vary by record type."""

    attributes: Mapping[str, str]

    @property
    def address(self) -> str:
        return self.attributes.get("Address", "")

    @property
    def code(self) -> str:
        return self.attributes.get("AlarmCode", "")

    @property
    def text(self) -> str | None:
        return ALARM_CODE_TEXT.get(self.code)

    @property
    def sort_key(self) -> str:
        """Best guess at a start timestamp (record format is unconfirmed)."""

        for name, value in self.attributes.items():
            lowered = name.lower()
            if any(part in lowered for part in ("start", "occur", "date")):
                return str(value)
        return ""


def _request_packet(*fragments: ET.Element) -> str:
    root = ET.Element("Packet")
    ET.SubElement(root, "Command").text = "getRequest"
    database = ET.SubElement(root, "DatabaseManager")
    for fragment in fragments:
        database.append(fragment)
    return ET.tostring(root, encoding="unicode", xml_declaration=True)


def _checked_attributes(attributes: Iterable[str]) -> dict[str, str]:
    checked: dict[str, str] = {}
    for attribute in attributes:
        if not _ATTRIBUTE_NAME.fullmatch(attribute):
            raise AE200ProtocolError(f"Invalid attribute: {attribute!r}")
        checked[attribute] = "*"
    return checked


def build_address_request(
    addresses: Iterable[str],
    attributes: Iterable[str],
) -> str:
    """Build a read-only per-address request (Mnet Address=...)."""

    requested = _checked_attributes(attributes)
    requested.pop("Address", None)
    nodes = []
    for raw in addresses:
        address = str(raw).strip()
        if not address.isdigit():
            raise AE200ProtocolError(f"Invalid address: {raw!r}")
        nodes.append(ET.Element("Mnet", {"Address": address, **requested}))
    if not nodes:
        raise AE200ProtocolError("No addresses were supplied")
    return _request_packet(*nodes)


def build_group_kind_request(group_ids: Iterable[str]) -> str:
    """Build the per-group capability (MnetGroupKind) request."""

    return build_status_request(group_ids, GROUP_KIND_ATTRIBUTES)


def build_system_data_request() -> str:
    # The wrapper element name is taken from the controller's own response
    # fields (Version, Model, VersionIF, Name, Number); parsing is tolerant.
    return _request_packet(
        ET.Element(
            "SystemData",
            {name: "*" for name in ("Version", "Model", "VersionIF", "Name", "Number")},
        )
    )


def build_alarm_status_request() -> str:
    mnet = ET.Element("Mnet")
    ET.SubElement(mnet, "AlarmStatusList")
    return _request_packet(mnet)


def build_alarm_history_request(priority_level: int) -> str:
    alarm = ET.Element("Alarm")
    ET.SubElement(alarm, "AlarmList", {"PriorityLevel": str(int(priority_level))})
    return _request_packet(alarm)


def build_ref_system_request(oc_address: str) -> str:
    address = str(oc_address).strip()
    if not address.isdigit():
        raise AE200ProtocolError(f"Invalid address: {oc_address!r}")
    mnet = ET.Element("Mnet")
    ET.SubElement(mnet, "RefSystemList", {"OcAddress": address})
    return _request_packet(mnet)


def _parse_xml(xml_text: str, what: str) -> ET.Element:
    try:
        return ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise AE200ProtocolError(f"{what} response is not valid XML") from exc


def parse_address_status(xml_text: str) -> dict[str, dict[str, str]]:
    """Parse a per-address response into {address: attributes}."""

    root = _parse_xml(xml_text, "Address")
    return {
        (node.get("Address") or "").strip(): dict(node.attrib)
        for node in root.iter("Mnet")
        if (node.get("Address") or "").strip()
    }


def parse_notify(xml_text: str) -> AE200Notify | None:
    """Parse a pushed notifyRequest frame; None for any other frame."""

    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return None
    if (root.findtext("./Command") or "").strip() != "notifyRequest":
        return None

    groups: dict[str, dict[str, str]] = {}
    addresses: dict[str, dict[str, str]] = {}
    for node in root.iter("Mnet"):
        group = (node.get("Group") or "").strip()
        address = (node.get("Address") or "").strip()
        values = {
            key: value
            for key, value in node.attrib.items()
            if key not in {"Group", "Address"}
        }
        if not values:
            continue
        # An address-keyed frame can also carry Group; Address wins so a
        # per-address value never lands on the group record.
        if address:
            addresses.setdefault(address, {}).update(values)
        elif group:
            groups.setdefault(group, {}).update(values)
    return AE200Notify(groups=groups, addresses=addresses)


def parse_system_data(xml_text: str) -> AE200SystemInfo:
    root = _parse_xml(xml_text, "SystemData")
    for node in root.iter():
        if node.tag.startswith("SystemData") or (
            node.get("Number") and node.get("Version")
        ):
            return AE200SystemInfo(
                model=node.get("Model") or None,
                version=node.get("Version") or None,
                interface_version=node.get("VersionIF") or None,
                name=node.get("Name") or None,
                serial=node.get("Number") or None,
            )
    raise AE200ProtocolError("The controller returned no SystemData")


def parse_alarms(xml_text: str) -> list[AE200Alarm]:
    """Parse AlarmStatusList / AlarmList responses (any *Record element)."""

    root = _parse_xml(xml_text, "Alarm")
    return [
        AE200Alarm(dict(node.attrib))
        for node in root.iter()
        if node.tag.endswith("Record") and node.attrib
    ]


def parse_ref_system(xml_text: str) -> list[str]:
    """Return the addresses listed in a RefSystemList response."""

    root = _parse_xml(xml_text, "RefSystemList")
    return [
        node.get("Address", "").strip()
        for node in root.iter("RefSystemRecord")
        if node.get("Address", "").strip()
    ]


def build_units(records: Mapping[str, Mapping[str, str]]) -> dict[str, AE200Unit]:
    """Turn a scan result into units, dropping empty slots."""

    units: dict[str, AE200Unit] = {}
    for address, attributes in records.items():
        model = (attributes.get("Model") or "").strip().upper()
        if model and model != "NONE":
            units[address] = AE200Unit(address, model, dict(attributes))
    return units


class AE200Client:
    """Asynchronous AE-200 protocol client using Home Assistant's session."""

    def __init__(
        self,
        host: str,
        session: ClientSession,
        timeout: float = 8.0,
    ) -> None:
        self.host = clean_host(host)
        self.session = session
        self.timeout = max(2.0, float(timeout))
        self.websocket_url = f"ws://{self.host}/b_xmlproc/"
        self.origin = f"http://{self.host}"

    def _connect(self, receive_timeout: float | None = ...):
        if receive_timeout is ...:
            receive_timeout = self.timeout
        return self.session.ws_connect(
            self.websocket_url,
            protocols=("b_xmlproc",),
            origin=self.origin,
            compress=0,
            heartbeat=None,
            timeout=ClientWSTimeout(
                ws_receive=receive_timeout,
                ws_close=2.0,
            ),
            max_msg_size=0,
        )

    async def _read_exchange(self, payload: str) -> str:
        try:
            async with self._connect() as websocket:
                await asyncio.wait_for(
                    websocket.send_str(payload),
                    timeout=self.timeout,
                )
                message = await asyncio.wait_for(
                    websocket.receive(),
                    timeout=self.timeout,
                )
        except asyncio.CancelledError:
            raise
        except (TimeoutError, OSError, ClientError) as exc:
            raise AE200ConnectionError(
                f"Unable to communicate with AE-200 at {self.host}: {exc}"
            ) from exc

        if message.type == WSMsgType.TEXT:
            return str(message.data)
        if message.type == WSMsgType.BINARY:
            return bytes(message.data).decode("utf-8", errors="replace")
        if message.type == WSMsgType.ERROR:
            raise AE200ConnectionError(
                f"AE-200 WebSocket failed: {websocket.exception()}"
            )
        raise AE200ProtocolError(
            f"AE-200 closed before returning XML (frame type {message.type})"
        )

    async def async_request(self, payload: str) -> str:
        """Send one read-only request on a short-lived connection."""

        return await self._read_exchange(payload)

    async def async_get_system_data(self) -> AE200SystemInfo:
        return parse_system_data(await self._read_exchange(build_system_data_request()))

    async def async_get_group_kinds(
        self,
        group_ids: Iterable[str],
    ) -> dict[str, dict[str, str]]:
        result = parse_status(
            await self._read_exchange(build_group_kind_request(group_ids))
        )
        return {key: dict(value) for key, value in result.statuses.items()}

    async def async_get_addresses(
        self,
        addresses: Iterable[str],
        attributes: Iterable[str],
    ) -> dict[str, dict[str, str]]:
        return parse_address_status(
            await self._read_exchange(
                build_address_request(addresses, attributes)
            )
        )

    async def async_get_active_alarms(self) -> list[AE200Alarm]:
        return parse_alarms(await self._read_exchange(build_alarm_status_request()))

    async def async_get_alarm_history(self, priority_level: int) -> list[AE200Alarm]:
        return parse_alarms(
            await self._read_exchange(build_alarm_history_request(priority_level))
        )

    async def async_get_ref_system(self, oc_address: str) -> list[str]:
        return parse_ref_system(
            await self._read_exchange(build_ref_system_request(oc_address))
        )

    async def async_discover_groups(self) -> dict[str, AE200Group]:
        """Discover all configured Mnet groups."""

        return parse_discovery(await self._read_exchange(DISCOVERY_REQUEST))

    async def async_get_status(
        self,
        group_ids: Iterable[str],
    ) -> AE200StatusResult:
        """Read one or more groups in a single request."""

        payload = build_status_request(group_ids)
        return parse_status(await self._read_exchange(payload))

    async def async_set_attributes(
        self,
        group_id: str,
        attributes: Mapping[str, object],
    ) -> Mapping[str, str]:
        """Write changed attributes to exactly one group.

        Some AE-200 firmware closes without returning a set response. A clean
        close or short response timeout is therefore accepted; definitive
        success is established by the coordinator's selected-group read-back.
        """

        payload, normalised = build_set_request(group_id, attributes)
        try:
            async with self._connect() as websocket:
                await asyncio.wait_for(
                    websocket.send_str(payload),
                    timeout=self.timeout,
                )

                try:
                    message = await asyncio.wait_for(
                        websocket.receive(),
                        timeout=min(0.75, self.timeout / 2),
                    )
                except TimeoutError:
                    message = None

                if message is not None and message.type in {
                    WSMsgType.TEXT,
                    WSMsgType.BINARY,
                }:
                    response = (
                        str(message.data)
                        if message.type == WSMsgType.TEXT
                        else bytes(message.data).decode(
                            "utf-8", errors="replace"
                        )
                    )
                    try:
                        root = ET.fromstring(response)
                    except ET.ParseError:
                        root = None
                    if root is not None:
                        command = (root.findtext("./Command") or "").strip()
                        errors = [
                            dict(node.attrib)
                            for node in root.findall(".//ERROR")
                        ]
                        if (
                            command in {"setErrorResponse", "getErrorResponse"}
                            or errors
                        ):
                            details = "; ".join(
                                f"{item.get('Point', '?')}: "
                                f"{item.get('Message', item.get('Code', 'error'))}"
                                for item in errors
                            )
                            raise AE200WriteError(
                                details or f"Controller returned {command}"
                            )
                elif message is not None and message.type == WSMsgType.ERROR:
                    raise AE200ConnectionError(
                        f"AE-200 WebSocket failed: {websocket.exception()}"
                    )
                # CLOSE/CLOSING/CLOSED are accepted here; read-back verifies.
        except asyncio.CancelledError:
            raise
        except AE200WriteError:
            raise
        except (TimeoutError, OSError, ClientError) as exc:
            raise AE200ConnectionError(
                f"Unable to write to AE-200 at {self.host}: {exc}"
            ) from exc

        return normalised


class AE200Listener:
    """Persistent websocket that receives pushed changes.

    The controller pushes ``notifyRequest`` frames (changed values only, in
    batches roughly every 10 s) on any open connection with no subscription
    step. It drops idle sessions after about 10 minutes, so a cheap request is
    sent on a timer measured from our last send; incoming pushes do not count.
    """

    def __init__(
        self,
        client: AE200Client,
        on_notify: Callable[[AE200Notify], None],
        keepalive_payload: Callable[[], str | None],
        on_state: Callable[[bool], None] | None = None,
        keepalive: float = KEEPALIVE_SECONDS,
    ) -> None:
        self._client = client
        self._on_notify = on_notify
        self._keepalive_payload = keepalive_payload
        self._on_state = on_state
        self._keepalive = keepalive
        self.connected = False
        self.last_frame: float | None = None
        self.frames_received = 0

    def _set_connected(self, value: bool) -> None:
        if self.connected != value:
            self.connected = value
            if self._on_state is not None:
                self._on_state(value)

    async def run(self) -> None:
        """Connect, listen and reconnect with backoff until cancelled."""

        backoff = LISTENER_BACKOFF_MIN
        while True:
            started = time.monotonic()
            try:
                await self._session()
            except asyncio.CancelledError:
                raise
            except (TimeoutError, OSError, ClientError, AE200Error) as exc:
                _LOGGER.debug(
                    "AE-200 push listener for %s dropped: %s",
                    self._client.host,
                    exc,
                )
            except Exception:  # noqa: BLE001 - never let the task die silently
                _LOGGER.exception(
                    "Unexpected error in AE-200 push listener for %s",
                    self._client.host,
                )
            finally:
                self._set_connected(False)

            # A session that stayed up for a while earns a fresh backoff.
            if time.monotonic() - started > 60:
                backoff = LISTENER_BACKOFF_MIN
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, LISTENER_BACKOFF_MAX)

    async def _session(self) -> None:
        async with self._client._connect(receive_timeout=None) as websocket:
            self._set_connected(True)
            next_keepalive = time.monotonic() + self._keepalive
            while True:
                wait = max(0.1, next_keepalive - time.monotonic())
                try:
                    message = await websocket.receive(timeout=wait)
                except TimeoutError:
                    message = None

                if time.monotonic() >= next_keepalive:
                    payload = self._keepalive_payload()
                    if payload:
                        await websocket.send_str(payload)
                    next_keepalive = time.monotonic() + self._keepalive

                if message is None:
                    continue
                if message.type in {WSMsgType.TEXT, WSMsgType.BINARY}:
                    self._handle(message)
                else:
                    # CLOSE, CLOSING, CLOSED or ERROR: reconnect.
                    return

    def _handle(self, message) -> None:
        text = (
            str(message.data)
            if message.type == WSMsgType.TEXT
            else bytes(message.data).decode("utf-8", errors="replace")
        )
        self.last_frame = time.monotonic()
        self.frames_received += 1
        notify = parse_notify(text)
        if notify is None or notify.empty:
            return
        try:
            self._on_notify(notify)
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Error handling AE-200 push frame")


def values_match(attribute: str, expected: object, actual: object) -> bool:
    """Compare requested and returned values."""

    if attribute == ATTR_SET_TEMP:
        try:
            return abs(float(str(expected)) - float(str(actual))) < 0.06
        except (TypeError, ValueError):
            return False

    expected_text = str(expected).strip().upper()
    actual_text = str(actual).strip().upper()

    if attribute == ATTR_MODE and expected_text in AUTO_RAW_MODES:
        return actual_text in AUTO_RAW_MODES

    return expected_text == actual_text
