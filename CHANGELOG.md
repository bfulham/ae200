# Changelog

## 1.2.1

- Fix the 1.2.0 serial migration, which never re-keyed entities (the registry
  call was not awaited), leaving every entity duplicated. The migration now
  runs on every start: where a duplicate already exists under the serial-based
  ID it is removed, and the original keeps its entity ID, name and history.

## 1.2.0

Not yet exercised against a live controller; items marked "inferred" are
guesses to confirm on real hardware.

- **Push updates.** A persistent websocket per controller merges `notifyRequest`
  deltas (group- and address-keyed) into state, sends a keepalive every 4
  minutes (the controller drops idle sessions at about 10), and reconnects with
  backoff. Pushes do not reset the poll timer, so the full poll still runs as a
  backstop; its default interval is now 60 s. New **Push connection** diagnostic
  binary sensor shows whether the channel is up.
- **`hvac_action` from `ThermoStatus`.** Indoor addresses are polled separately
  from everything else (mixing address types makes `ThermoStatus` fail for the
  batch). Plain `AUTO` with the unit demanding reports no action, because the
  direction is not reported.
- **Per-unit capabilities from `MnetGroupKind`.** HVAC modes, fan speeds, vane
  positions (including `MID0`–`MID2` and `AUTO`), temperature limits and step
  now come from each unit. Dry and fan-only appear wherever the unit supports
  them; the old dry/fan options only apply when a unit has no capability data.
  Inferred: 3-stage fans are LOW/MID1/HIGH, 4-stage vanes are
  HORIZONTAL/MID0/MID1/VERTICAL, `TempDetail` DISABLE means whole-degree steps,
  and heat/auto limits use the overlap of temperature ranges 2 and 3.
- **Controller identity.** Device model, firmware version and serial come from
  `SystemData`. Unique IDs and device identifiers are now keyed by serial and
  existing entities are migrated automatically. The config flow uses the serial
  as the unique ID.
- Fix the vane-prohibit attribute (`AirDirItem`). Stop requesting attributes
  that are always blank on tested hardware. The humidity, outdoor temperature and
  occupancy entities are removed for the same reason. Optional binary sensors
  are only created for attributes the controller reports.
- **Faults.** New controller sensors for active alarms (with code text) and the
  last alarm from history; error sensors and a defrost sensor per outdoor
  unit / BC controller (own devices); the refrigerant system an indoor unit
  belongs to is exposed as a climate attribute.
- Filter service binary sensor is now disabled by default (most units report it ON). No filter reset button: the write is unconfirmed.
- Manifest `iot_class` is now `local_push`.

## 1.1.1

- Fix the existing config entry **Configure** form returning a 500 error.
- Update the options flow for Home Assistant 2025.12 and newer by using
  the injected `self.config_entry` property.
- Repair the malformed maximum-temperature options schema.
- Prevent the reconfigure flow from combining its update listener with a
  second reload helper.

## 1.1.0

- Fix the existing-entry Configure form on Home Assistant 2025.12 and newer by using the injected `self.config_entry` options-flow property.
- Repair the malformed maximum-temperature field in the options schema.
- Avoid combining a config-entry update listener with the reconfigure reload helper.

- Prepare the integration for publication from `https://github.com/bfulham/ae200`.
- Update HACS metadata, badges, issue links, documentation and release automation for the final repository.
- Retain the existing AE-200 controller functionality and resilience behaviour.
- Include brand assets, HACS validation, Hassfest validation, issue templates and complete installation documentation.

## 0.2.0 — 2026-06-25

- Add HACS-ready repository metadata, required brand assets and validation workflows.
- Add complete installation, migration, diagnostics and support documentation.
- Add issue templates, contribution guidance and release automation.

- Retry failed discovery and status requests before treating a poll as failed.
- Retain the last successful state through short controller/network dropouts.
- Make the number of tolerated failed polls configurable.
- Do not take the integration offline when scheduled group rediscovery fails.
- Preserve previous values when an otherwise valid response omits individual groups.
- Add a diagnostic count of groups currently using cached data.
- Add stale-state and poll-failure details to downloaded diagnostics.
- Increase the default polling interval from 15 to 30 seconds and timeout from 8 to 10 seconds to reduce load on the controller.

## 0.1.0 — 2026-06-24

- Initial hardware-test release.
- UI config flow and host reconfiguration.
- Batched polling of all AE-200 groups.
- Climate control for power, Heat, Cool, Auto, temperature, fan and air direction.
- Correct Auto command/read-back mapping (`AUTO` → `AUTOCOOL` or `AUTOHEAT`).
- Serialized, exact-group writes with selected-group read-back verification.
- Per-group fault, filter, water, schedule, hold, occupancy and control-status diagnostics.
- Controller summary sensors and rediscovery button.
- Config-entry and device diagnostics.
- Legacy YAML import.
- Uses Home Assistant's shared aiohttp session; no additional Python dependency.
- Status request tailored to the supplied 42-group controller dump.
