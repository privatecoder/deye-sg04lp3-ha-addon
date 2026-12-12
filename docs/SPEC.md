# Deye SG04LP3 Monitor — Specification v1

Home Assistant app (formerly "add-on") that polls 1..n Deye SUN-5/6/8/10/12K-SG04LP3 (LV, three-phase) inverters, exposes the values to Home Assistant via MQTT Device Discovery and, only when explicitly enabled per inverter and per setting, can change 41 reviewed settings from the web interface and through Home Assistant entities (§10, write layer, version 0.5.0). **Without that enablement the app is strictly read-only**; live writes are performed exclusively by the owner.

Knowledge base: `KB = <local knowledge base>`, in particular
`KB/.orch/reviewer-codex-6.1-addon-grundlagen.md` (referred to below as **GRUNDLAGEN**, cited with section numbers),
`KB/Modbus/V105.8/registers.json` (register catalog) and `KB/Firmware/Analyse/*.md`.

## 1. Hard limits (non-negotiable)

1. **Read = FC03 only.** Without write enablement, every byte stream to a device (inverter, logger, gateway) is an FC03 read frame (Modbus TCP MBAP, RTU ADU or Solarman V5 request with inner FC03 RTU frame). No mask, broadcast, time, heartbeat-reply, logger-HTTP or restart paths, even with write enablement. No generic `execute(function_code)`.
2. **Guard at the lowest send path:** a single function through which every device transmission runs decodes the frame. Allowed: FC03 (unit 1..247, count 1..125). FC16 (0x10) with **count 1** only through the separate write guard (§10): the register must be in the fixed v1 table, the word must be the one a single-use grant names and only the bits of the register's mask may differ. FC06 never; everything else → exception. Tests check wire bytes, not method names.
3. **No third-party library for device protocols** (no pysolarmanv5, which automatically sends time replies, GRUNDLAGEN §2.2; no pymodbus/ESPHome code). Framing is implemented in-house (small, tested).
4. **MQTT command topics exist only for released write-layer settings (§10.8).** Measurement entities (`sensor`, `binary_sensor`) never have a command topic. The platforms `number`, `switch` and `time` with a command topic exist only as the entities of settings that the owner released for an inverter (per-inverter release plus firmware fingerprint, §10.1), always with `retain: false`, `optimistic: false`, `entity_category: config` and no command template; the app subscribes only to the command topics of entities that exist at that moment (generation-scoped). Without a release there is no command topic and no subscription except the Home Assistant birth topic. (Replaces the 0.3.x/0.4.0-part-A rule “no command topics”, owner decision for part B.)
5. No automatic network scans. Configured targets only.

## 2. Architecture

Python 3.14, asyncio, a single process. Package `deye_monitor` (src layout), fully typed.

| Module | Responsibility |
| --- | --- |
| `config` | Loads `/data/options.json` (or path from env), pydantic v2 models, domain validation (§4). No I/O to devices. |
| `protocol/modbus` | FC03 request construction, RTU CRC16, RTU response parser, MBAP construction/parser, exception responses (0x83). |
| `protocol/solarman_v5` | V5 request construction (header 0xA5, control 0x4510, sequence, logger SN LE, checksum, 0x15) and stream parser (fragmented/coalesced frames, discard heartbeat/foreign frames, sequence/SN check, double-CRC quirk with re-validation). **Never reply** to incoming management/time frames. GRUNDLAGEN §2. |
| `protocol/guard` | Send guard (§1.2): the read guard and the separate single-register write guard with the fixed v1 table (§10). |
| `transport` | `modbus_tcp`, `rtu_over_tcp`, `serial_rtu` (pyserial-asyncio-fast), `solarman_v5_tcp`. Persistent connection, deadline per request (default 5 s), reconnect with exponential backoff + jitter (2..60 s), byte-stream-safe reading. |
| `scheduler` | Per `bus_id` FIFO + lock, max. 1 request in flight per endpoint, short pause between requests (default 50 ms), bounded queue. |
| `profiles` | Curated, versioned register profiles as a data file (YAML) in the package + loader + decoder. Default profile `sg04lp3_lv_v105_8`. |
| `device` | Per inverter: read identity (R0–R28, R65, R336), check expected serial number, poll groups by interval, snapshot with cycle ID/timestamp, freshness/availability, primary/fallback endpoint. |
| `mqtt` | aiomqtt. Device Discovery (`homeassistant/device/<id>/config`, retained), `origin`, availability per device + LWT of the app, HA birth (`homeassistant/status`) → resend discovery, state topics not retained, targeted cleanup of removed components. |
| `diagnostics` | Structured logs, counters (timeouts, CRC errors, quirks, reconnects) as diagnostic sensors, secrets redaction. |
| `app` | Entry point, lifecycle, signal handling, ordered shutdown. |

## 3. Transports and endpoints

Transport enum fixed: `modbus_tcp | rtu_over_tcp | serial_rtu | solarman_v5_tcp` (GRUNDLAGEN §3.1).

- `solarman_v5_tcp`: `host`, `port` (default 8899), `logger_serial` (uint32 ≠ 0). The unit ID is that of the inverter.
- `modbus_tcp` / `rtu_over_tcp`: `host`, `port` (default 502). No auto-detection of the framing.
- `serial_rtu`: `serial_device` (`/dev/serial/by-id/...`), `baudrate` (default 9600), 8N1 fixed.
- Common: `bus_id` (default = canonical endpoint, see §8.1), `timeout_s`, `max_read_registers` (default 60, configurable up to 100 but limited to 80 at runtime, hard upper limit 125), `request_gap_ms`.

Each inverter has exactly one `endpoint` (primary) and optionally a `fallback_endpoint`. Fallback only after N consecutive failures (default 3), and only if the same inverter serial number (R3–R7) is read there; return to the primary path periodically (default 300 s). Never poll both permanently at the same time. Entity IDs depend only on the inverter ID, not on the endpoint.

## 4. Configuration (`config.yaml` options/schema)

```yaml
endpoints:
  - id: gw1
    transport: modbus_tcp        # modbus_tcp|rtu_over_tcp|serial_rtu|solarman_v5_tcp
    host: 192.0.2.54
    port: 502
    # logger_serial: 1234567890   # solarman_v5_tcp only
    # serial_device: /dev/serial/by-id/...  # serial_rtu only
    # baudrate: 9600
    # bus_id, timeout_s, max_read_registers, request_gap_ms optional
inverters:
  - id: deye1                     # [a-z0-9_]+, stabil, Basis der unique_ids
    name: Deye 1 (Master)
    endpoint: gw1
    unit_id: 1
    # fallback_endpoint: logger1
    # expected_serial: "2401234567"
    # profile: sg04lp3_lv_v105_8
    # poll: { fast_s: 10, energy_s: 60, settings_s: 300 }
mqtt:                             # empty → Supervisor MQTT service (mqtt:want)
  # host, port, username, password, tls
  discovery_prefix: homeassistant
  topic_prefix: deye_monitor
log_level: info
```

Domain validation: unique IDs; endpoint references exist; `unit_id` 1..247; ports 1..65535; `logger_serial` only and mandatory for V5; `serial_device` only and mandatory for `serial_rtu`; unique `unit_id` on the same `bus_id`; fallback ≠ primary.

### 4.1 Addendum T14: plant setup in the web interface

Connections (`endpoints`) and inverters (`inverters`) are created and edited **exclusively in the Ingress web interface** (section "Set up plant", wizard on first start). The HA options form cannot offer selection lists of already created connections; the options keep only `mqtt` (incl. TLS), `log_level`, `instance_id`. The models and validations from §4 apply unchanged (`EndpointConfig`, `InverterConfig`, bus uniqueness, fallback, limits); an **empty plant is valid** (the one-inverter requirement from §4 no longer applies, the wizard leads into the setup), `AppConfig` = options + plant.

* **Store.** `/data/plant.a.json` / `plant.b.json`: like the selection (§9.6), two complete slots with `seq` and SHA-256, atomic, the newest valid slot applies, a damaged slot is ignored/reported (copy `*.corrupt` when overwriting); if no slot is valid, the plant is empty and nothing runs until the user sets it up again (fail closed, no migration from the options). Own revision (`If-Match` of every plant change).
* **Migration.** If the options contain `endpoints`/`inverters` and **no** plant file exists, they are taken over once (log + notice in the interface: please remove them from the options). Afterwards the store is authoritative; differing option entries only produce a notice, never a silent overwrite. A plant emptied by the user is not migrated again. The manifest keeps `endpoints`/`inverters` as optional lists (default empty).
* **Interface.** Connections: transport as an explained choice (`modbus_tcp` port 502 = "Gateway (Modbus TCP → RTU)"; `rtu_over_tcp` = "Gateway transparent"; `solarman_v5_tcp` port 8899 with logger serial number *of the stick*; `serial_rtu` with dropdown from `/dev/serial/by-id/*`, listed only, baud rate 9600), fields per transport, Advanced section. Inverter: connection and fallback connection as dropdowns, unit ID (default 1), expected SN, energy resolution, intervals; the ID cannot be changed after creation. `allow_writes` and `enabled_write_operations` are not part of the inverter form or its API (the form keeps them unchanged, and drops them when the connection, unit, fallback or expected serial changes); they are set only by the dedicated release call (§10, display "Writing: off" by default). A connection can be deleted only if no inverter uses it; when deleting an inverter, the identity binding is removed only after explicit confirmation.
* **Connection test (read-only).** Runs exactly the identity blocks of the profile via the normal guarded transport (FC03 only, deadline), via the bus scheduler of the running connection (same target in the running plant) or a temporary transport that is closed afterwards. Result: reachable, serial number (against expected and bound), model/MPPT plausibility, conflicts, typical hints per transport on errors. No change to the plant, one test at a time; the same target with a different connection type is rejected (`endpoint_in_use_by_other_transport`).
* **Live adoption.** validate → adopt (stop the running generation of inverter runtimes, transports, schedulers and MQTT publisher in order, build new ones; discovery cleanup of removed inverters via the existing ledger; selection records of removed inverters are discarded, new inverters start with `awaiting_selection`) → persist durably. If adoption or persisting fails, the previous generation is restored (`adoption_failed` / `persist_failed`; only if that also fails `plant_recovery_failed`). Selection changes never run concurrently (shared lock). Security rules as in §9.5: Supervisor peer, user, CSRF, `If-Match`, strict schemas, no free registers/frames.

## 5. Register profile v1 (`sg04lp3_lv_v105_8`)

Source of all definitions: `KB/Modbus/V105.8/registers.json` + GRUNDLAGEN §1 + REVIEW2 (`KB/.orch/reviewer-codex-6.1-spec-review-2.md`, §4 register mapping, §5 PV/hardware evidence). **Only binding entry schema** (§8.1/§12 take precedence over older wording):

| Field | Required | Meaning |
| --- | --- | --- |
| `key`, `name` (de/en) | yes | stable key, display name |
| `addr` or `low`/`high` | yes | decimal, zero-based; 32 bit always explicitly `low` + `high` (never assume `high=low+1`) |
| `type` | yes | `u16, s16, u32, s32, ascii, bitfield, enum, hhmm, raw` |
| `mask`/`shift`/`enum`/`components` | as needed | packed fields |
| `scale`, `raw_offset`, `scale_source` | for numbers | `value = (decoded_raw + raw_offset) * scale`; `scale_source: energy_resolution` for §5.1 |
| `unit`, `device_class`, `state_class`, `entity_category` | for physical values | HA metadata |
| `category`, `tags` | yes | display/search (no logic) |
| `requires` | yes (possibly `{}`) | usage predicate over plant features, `all_of`/`any_of` (§9) |
| `supported_on` + `support_status` | yes | hardware/producer axis: `supported, placeholder, unsupported_for_profile, unverified` |
| `release` | yes | decoding axis: `confirmed, profile_dependent, unresolved` |
| `source`, `confidence` | yes | catalog record/TXT lines, rationale |
| `producer_evidence` | if available | build, image SHA-256, store offset (REVIEW2 §5.3/§5.4) |
| `default_enabled` | yes | part of the template if `requires` is satisfied |
| `internal` | optional | for internal mandatory reads (§9.3), creates no entity |
| `derive` (type `derived`, 0.5.0) | for derived values | `op` (`sum`, `product`, `neg_product`) over `terms` (word, signed, scale, multiplier, optional per-term `requires`). The words must be read by other entries of the **same read group** (one cycle, never a mix of two); a missing word of an active term makes the value unknown. Used for DC input power (only the MPPT inputs the description marks as used), battery power and BMS power (V × I; the direction is not interpreted, the BMS sign is an app convention) |

Only `support_status: supported` **and** `release ∈ {confirmed, profile_dependent}` yield physical sensors. Everything else at most as an explicitly labeled, disabled-by-default raw diagnostic (raw value, no unit, no statistics); `placeholder` is not offered at all.

Groups and default intervals (GRUNDLAGEN §1.2):

| Group | Interval | Content |
| --- | --- | --- |
| `identity` | start + after reconnect, then 3600 s | R0, R1, R2, R3–R7 (ASCII SN), R14–R18, R20/R21, R22 (MPPT high byte / phases low byte), R23, R24 (battery input code), R25–R28, **R65**, R336 |
| `status` | 10 s | R500, R551–R558 (all four fault words raw + known bits) |
| `battery` | 10 s | R586–R588, R590 (raw diagnostic only, factor unresolved), R591, R592. **R589 and R593–R596 are battery 2** and `placeholder` on SG04LP3 (1151/1175 zero-filled) |
| `ac` | 10 s | R598–R600, R603–R619, R621–R638, R640–R646, R650–R655, **R656–R659** (load high words for R650–R653) + required high words from 687..708 per catalog; **never R620/R709 as a pair**; R654/R660 (apparent power) not released |
| `pv` | 10 s | MPPT1: R672 power, R676 voltage, R677 current; MPPT2: R673, R678, R679. R674/R675/R680–R683 (PV3/PV4), R530–R533, R718–R721 = `placeholder` (zero-filled in 1151/1175); PV5–PV10 and AI-Arc R722–R748 = `unverified`/`unresolved`, not offered |
| `settings` | 300 s | R80, R98, R111, R133, R140, R142, R146, R148–R177 (ToU), R178/R179/R341 (reported switch settings), R220–R227 (BMS reports), R344/R345/R347 (grid sensing source), R544 (DRM) — diagnostic sensors only; R166–R171 raw diagnostic only. R140/R142/R146/R344 are also internal hint reads for the installation questions (§9.2) |
| `energy` | 60 s | Only the whitelist of active kWh counters (§5.1); read group ≠ semantic type |

The addresses to be read are **derived from the dependencies of the enabled sensors** (incl. non-adjacent partners), not from fixed ranges. The profile validator requires exactly one low word and one high word for every u32/s32 sensor; excluded sensors do not smuggle in partners.

### 5.1 Energy whitelist (v1)

Active kWh counters with `scale_source: energy_resolution` (REVIEW2 DR2-01):

| Layout | Addresses and meaning |
| --- | --- |
| **one** 16-bit field each (daily values) | R514 battery daily charge; R515 battery daily discharge; R520 daily grid import; R521 daily feed-in; R526 daily load energy; R529 PV daily energy total |
| Low/High, **one** 32-bit entity per pair (total values) | R516/R517 battery charge; R518/R519 battery discharge; R522/R523 grid import; R524/R525 feed-in; R527/R528 load energy; R534/R535 PV energy total |

No pairing of 514/515 or 520/521; R526 is not part of R527/R528. Take low/high roles from the catalog groups (`total_516_517` …). Signedness and release per entity. GEN R536, R537/R538 are a separate catalog decision (GEN port predicate), not automatically R65-scaled. R501 is decided separately (S16, not automatically monotonic). **Not** as R65-scaled kWh: R502/R506/R507 (reactive energy), R503 (grid duration s), R508/R509 (write CRC), R510/R511 (reserved), R512/R513 and R539 (GEN runtime), R536–R538 (GEN energy, GEN is a v1 catalog option, not the default). `state_class` per actual quantity, not per group.

### 5.2 Release classes

Every catalog entry has the mandatory fields `release: confirmed | profile_dependent | unresolved`, `source` and `confidence`. `unresolved` appears at most as a clearly named raw diagnostic (raw value, no physical unit, no statistics). Masks, shifts, enums and component layouts are expressed in the profile. Offset convention: `value = (decoded_raw + raw_offset) * scale`. Explicit conflict cases: R590 (factor 1 W vs. 10 W) and R166–R171 (ToU SOC split) as raw diagnostic only until proven.

Decoding rules (GRUNDLAGEN §1.4–1.6): 32 bit = `(high<<16)|low`, then sign, then scaling. Temperature R586 = `s16/10`, R217/R541 = `(raw-1000)/10`. R336: parallel enable bit0, master bit1, phase bits8–9, SN `(raw>>10)&0x3f`. Fields with `scale: null` in the catalog are not silently set to 1: either explicitly decided in the profile (with rationale in `notes`) or not published. Known placeholders (R647–R649, apparent-power aliases) are not published.

**Energy resolution (0.5.1):** `energy_resolution: auto|0.1|1` per inverter (default `auto`, in the Supervisor schema). **`auto` is the SG04LP3 profile default, 0.1 kWh per count, on every firmware**; an explicit `0.1` or `1` override wins. Applies only to the whitelist §5.1. **R65 is a diagnostic only** and never selects the factor: the firmware analysis (Codex r65-1, `KB/.orch/reviewer-codex-6.1-r65-1.md`) supports nominal 0.1-kWh scaling for MCU2 1151 and 1175 (producer chain) and found no R65 resolution selector in a bounded search; for 1185 the exports were checked but its timer/integrator chain was not traced. The universal 0.1 kWh default is the owner's profile policy. The earlier V105.8 reading (`R65 <= 0x0104` → 0.1 kWh, otherwise 1 kWh) is retired; it is a possible cause of the 10× symptom a 1151 plant showed (that plant's R65 and override are not known), not a proven root cause. Because the factor is fixed it needs no confirmation and no R65 value: energy values never wait for R65, and a missing or invalid R65 changes nothing. The R65 raw word, the resolution, its source (`profile` = profile default, `override` = the user's choice; `r65` only in records written before 0.5.1) and the generation are published as app/inverter diagnostics and shown on the sensor page ("Energy resolution: … kWh per step, source: …, R65 raw: …"). The rule is the single function `profiles/energy.py:effective_resolution`.

**Plausibility hint (0.5.1):** the daily PV counter (`pv_energy_today`) is compared with the PV power integrated over the same time (`energy_check.py`; in memory). Only **equal, fresh windows** count: the counter rise between two consecutive readings against the power integral of exactly that window; a window with a power gap over 300 s or an unknown value is dropped, never counted on one side; the verdict expires when the counter (3 energy intervals, at least 120 s) or the power (300 s) is stale. It is judged only on a **proven common measuring boundary**: every active MPPT power (`pv1_power` for `mppt1_used`, `pv2_power` for `mppt2_used`) is selected and valid in every sample and `gen_port_mode` is not `ac_coupled`; otherwise it stays `unknown`. A counter restart, a new energy series (number or opaque `energy_series`) or a change of the counted power keys starts over; judged from 2 kWh of integrated energy. A ratio of 6.5..15 or its reciprocal gives `counter_too_high` / `counter_too_low` in the inverter's `energy.plausibility` status; the web interface shows a hint and, where it applies (1 → 0.1 kWh on too high, 0.1 → 1 kWh on too low), a button that changes the override **only when the user clicks it**. Nothing is ever changed automatically.

**Statistics generation (DR2-02):** Per inverter, `{effective_resolution, source: profile|override (r65 in records written before 0.5.1), generation}` is persisted in `/data/energy.json`. A normal reconnect with an unchanged factor changes nothing. If the **effective** factor changes (through an override change, e.g. auto → 1 kWh, or from a series written under the retired R65 rule), `generation` is incremented: energy entities carry the suffix `_g<generation>` (starting at `_g0`) **from the very start** in the component key, `unique_id` **and** `default_entity_id` (the HA recorder uses the entity_id as statistic_id); the state payload contains `energy_generation`, and every energy template returns a value only for a matching generation (otherwise `none`). On a change, the energy entities receive new IDs (new HA statistics series), the old components are removed from discovery (history is retained in HA), diagnostic message + notice in the status view. No reinterpretation of old points, no artificial deltas, no statistics point under the old generation after the change. A restart in the middle of a change resumes it idempotently. **Device replacement:** If a different inverter SN is bound after explicit rebinding, a new generation also begins (even with the same factor); reconnect, switching away and re-checking the same SN change nothing; a simultaneous SN and factor change migrates once. The persisted energy epoch carries the SN. **Persistence fail-closed:** if `identity.json`/`energy.json` is missing, this is a first installation; if an existing file is damaged, unreadable or has an unknown schema, binding or energy publication is blocked (diagnostic) until the user explicitly resets; never silently rebind or reuse `_g0`. The capability cache may be rebuilt after diagnosis. `energy.json` and `energy-generations.json` are evaluated together; only "both missing" is a first installation; damaged or contradictory history blocks energy values (`energy_store_corrupt`/`energy_history_inconsistent`). Next generation = `max(high-water, record)+1`; high-water and reserved transition are written before the record. No time-based substitute: after history loss, the reset starts a random, persisted 8-character namespace at `g0`. **Energy series suffix:** opaque `energy_series` (`g<n>` or `<token>g<n>`, regex `^([a-z0-9]{8})?g[0-9]+$`) for component key, `unique_id`, `default_entity_id` and template guard; a published series never becomes a measurement source again. **Identity reset:** isolated per inverter; if the file as a whole is damaged, global (all inverters offline, epoch +1, re-identification). Energy counters: `device_class: energy`, `state_class: total_increasing`; invalid/missing values → `unknown` (never invent 0).

## 6. MQTT / Home Assistant

**Normative implementation contract:** `KB/.orch/reviewer-codex-6.1-t8-contract.md` (HA Core 2026.10.4, aiomqtt 2.5.1, MQTT 3.1.1) — in case of contradictions it takes precedence over this section.


- Platforms: `sensor` and `binary_sensor` for measurements; `number`, `switch`, `time` and one `event` per inverter only for the write layer (§10.8).
- One HA device per inverter: `identifiers: [deye_<instance_id>_<inverter_id>]`, `serial_number` from R3–R7, `sw_version` decoded from R15/R17–R18, `model` "SUN-…-SG04LP3" (rated power from R20/R21), `via_device` = app device.
- `unique_id` and topics with `instance_id` (§8.1); check `default_entity_id`/`object_id` for compatibility with current HA.
- Availability: app LWT `<topic_prefix>/<instance_id>/status` + per inverter `<topic_prefix>/<instance_id>/<id>/availability`, `availability_mode: all` (§8.1). `expire_after` per group (3× interval).
- State: one JSON payload per inverter and group (`<topic_prefix>/<instance_id>/<inverter_id>/<group>`), sensors via `value_template` without default.
- No bank sums in v1 (no SOC addition or the like).

## 7. Packaging

Repo root = HA app repository: `repository.yaml`, app directory `deye_monitor/` with `config.yaml`, `Dockerfile`, `rootfs/` (s6-overlay v3, `init: false`, service calls `exec python -m deye_monitor`), `translations/en.yaml` + `de.yaml`, `README.md`, `DOCS.md`, `CHANGELOG.md`, `icon.png`/`logo.png` (placeholder ok), `LICENSE` (MIT). Archs: `aarch64`, `amd64`. `stage: experimental`. `services: [mqtt:want]`, `uart: true` static (manifest right, no runtime condition; only configured `serial_device` paths are opened, no device search), no `host_network`, no `full_access`/`privileged`. Ingress for the sensor selection (§9).

**Build layout (binding):** All build inputs live in the app folder `deye_monitor/` (Supervisor build context): `pyproject.toml`, `uv.lock`, `src/deye_monitor/`, profile YAMLs as **package data** under `src/deye_monitor/profiles/`, frontend assets as package data. No `COPY ..`, no runtime dependency on the knowledge base. Root CI works with `working-directory: deye_monitor`. Acceptance: fresh build from the app context only, then in the image import + profile validation + start with a fake configuration. Versions of base image and Python dependencies pinned; before pinning, check the current state at https://contributors.home-assistant.io/apps/.

## 8. Quality

`uv` for dependencies, `ruff` (lint + format), `mypy --strict`, `pytest` + `pytest-asyncio`. GitHub Actions workflow: lint, typecheck, tests, Docker build amd64/aarch64, manifest validation. For test requirements see GRUNDLAGEN §7.2 — in particular wire-level guard tests, stream fragmentation at every byte position, golden decoder values, fake servers (Modbus TCP, RTU-over-TCP, V5) for integration tests, discovery without `command_topic`.

## 8.1 Normative contracts from spec review (SR-03 … SR-13)

**Guard contract (SR-03):** A guard call checks **exactly one complete** frame; all bytes sent belong to it (no leading/trailing bytes, no two ADUs). FC03 PDU exactly 5 bytes; RTU ADU exactly 8 bytes with correct CRC; MBAP: protocol ID 0, correct length field, exact PDU end; V5: correct length/checksum, request control 0x4510, fixed metadata layout, inner RTU CRC, logger SN = configured SN. `0 ≤ start`, `1 ≤ count ≤ min(125, max_read_registers)`, `start+count ≤ 65536`; unit = configured target unit. Exactly the checked immutable bytes are sent (`bytes`, no subsequently modified buffer); replay/reconnect and UART write point run through the same guard. Negative tests: valid read + FC06/0x10 suffix, padding, two FC03 frames, truncated frames, forged MBAP/V5 lengths, wrong CRC/checksum, foreign logger SN, address overflow; plus positive edge cases.

**Snapshots and freshness (SR-04):** A sensor value is formed only from raw words **of the same cycle** (cycle ID). If a word/partner is missing, **that** entity is `unknown` (JSON `null` in the state payload, template without `default(0)`), no carrying over of old values, no statistics point; other values of the group remain valid. Group payload contains cycle ID and timestamp.

**Identity binding (SR-05, SR-09):** Before operating data, only identity is read and normalized (10 printable ASCII characters, otherwise invalid). `expected_serial` takes precedence; otherwise the first valid SN is bound to the logical inverter ID and persisted in `/data/identity.json`. Every reconnect, fallback and failback checks against the binding; deviation → inverter `quarantined` (offline + diagnostic), no operating data. Rebinding only by user action (Ingress button "Rebind identity" or options change). Caches/snapshots are discarded on transport change; never mix words from the primary and fallback path. The unit ID may be overridden per connection (`unit_id` on the inverter, optional `fallback_unit_id`). Canonically identical endpoints (same host:port or same resolved serial path) are put on the **same** bus lock or rejected as a duplicate; the same inverter via two paths is not a double-address error, two devices with the same unit on one bus are. The bus lock covers identity, probes and data.

**Availability (SR-06):** Every component has `availability: [app LWT, inverter availability]` with `availability_mode: all`. App LWT retained `offline`, retained `online` on start. Inverter availability retained, `offline` first on app start, `online` only after identity and data release. After HA birth: discovery, then fresh states.

**Instance ID (SR-10):** Persistent `instance_id` (default: generated on first start, 8 characters, in `/data`, overridable as an option). Discovery topics, `identifiers`, `unique_id` and state topics contain it: `unique_id = deye_<instance_id>_<inverter_id>_<key>`. The app device is itself registered as a device (diagnostic sensors), otherwise no `via_device`. The managed discovery inventory is stored in `/data/discovery.json` so that cleanup deletes only own topics even after a restart.

**Limits (SR-11):** Time values finite and > 0, `request_gap_ms ≥ 0`, poll intervals ≥ 1 s, queue lengths bounded (default 32 per bus), unknown options → error. The request deadline applies to the **entire** request (not per byte). Buffers/frames bound to transport and requested length (V5 max. 512 bytes, RTU max. 5+2·125 bytes). Faulty sources → backoff. All documented as application limits, not as Deye limits.

**RTU resynchronization (SR-12):** After a timeout or error, input data is discarded (clear receive buffer, wait for silence ≥ 3.5 characters or 50 ms, for TCP re-establish the connection if necessary) before the next request is sent; no fictitious transaction IDs for RTU. `serial_rtu` is tested via a PTY pair (partial reads, CRC, timeout, EOF/hot unplug, reopen, guard at the UART send path).

**MQTT acceptance (SR-13):** Unit tests may mock; T12 binding uses a local Mosquitto test broker (Docker or binary, never a plant broker) and checks retain, LWT on hard termination, broker restart, HA birth, cleanup after restart. Discovery payloads are additionally checked against the HA MQTT schema (pinned `homeassistant` version in the test or comparable schema check).

## 9. Hardware profile, plant features and sensor selection (Ingress)

Goal: maximally user-friendly; only what is needed is polled. Four separate layers (REVIEW2 DR2-04/05): **hardware capability** (profile) → **usage** (plant features) → **template** (`default_enabled` + `requires`) → **user selection** (deviations). Templates change only the default selection, never access rights.

### 9.1 Hardware profile `sg04lp3_eu`

- Two MPPTs (manual §3.6.1): 5/6/8 kW 1+1 strings, 10/12 kW 2+1 strings; channel = MPPT, two strings on one MPPT remain one channel. One battery input. GEN port present.
- The user selects the model (rated power 5/6/8/10/12 kW) or it is checked for plausibility from R20/R21; R22 (MPPT/phases), R24 (battery input code), R0/R14 are read and checked against the profile. Contradiction → `capability_conflict` in the status view, **never** automatic enabling of additional channels. R28 is not interpreted as "4 = SG04".
- Capability cache per `(SN, R15/R17/R18 version, profile revision)`; a firmware/identity change invalidates it.
- `placeholder`/`unsupported_for_profile` are enforced server-side: even a manipulated API request cannot enable them as a physical sensor.

### 9.2 Plant features per inverter

| Feature | Values |
| --- | --- |
| `utility_grid` | yes/no (grid operation vs. island) |
| `grid_port_use` | `utility` (the possible source, permanently or at times through a contactor, e.g. charging only; not the relay state), `generator` (R189), `unused` (nothing is ever connected to GRID) |
| `battery` | yes/no; `bms` yes/no (sub-condition) |
| `gen_port_mode` | `unused`, `generator`, `smart_load`, `ac_coupled` (reconcile with R133) |
| `mppt1_used`, `mppt2_used` | yes/no |
| `parallel` | yes/no |
| `export_policy` (0.5.0) | `export_allowed`, `zero_export_load`, `zero_export_external`, `not_applicable`, `unknown` (default) |
| `external_measurement` (0.5.0) | `none`, `ct`, `meter`, `ct_and_second_meter`, `meter_and_second_meter`, `unknown` (default) |
| `external_signal_use` (0.5.0) | `none`, `grid_contactor`, `generator_start`, `shared_grid_and_generator_logic`, `other`, `unknown` (default) |
| `battery_control_basis` (0.5.0) | `voltage`, `soc`, `none`, `unknown` (default) |
| `tou_used` (0.5.0) | yes/no (default no) |

The five 0.5.0 features start as "unknown"/no and select nothing; the EV charger question (`ev_charger`: none / grid_port / load_port / unknown) and the four optional installation numbers (`export_limit_w`, `grid_limit_w`, `generator_capacity_w`, `ev_charger_limit_w`, whole watts) are no sensor predicates: they only gate and cap the matching settings (10.9). **Preselection** is a pure predicate of the saved answers (`default_enabled` plus `requires`); no register value, owner-plant assumption or last use adds a selected entity. Settings read from the device (R142, R344, R140, R111, R146 through the internal hint entries) only produce consistency hints; the UI never applies them. `profiles/setting_presets.py` maps the answers to the operations the release dialog may tick ("Apply suggestion"); it releases nothing.

0.5.2: the signal answer (`external_signal_use`) never influences GRID eligibility, gates or sensor predicates; `_NO_GRID` is unchanged. Presets: R145 only with a confirmed positive `export_limit_w`, R143/R340 not at a 0 W allowance. Sensor template: `inverter_frequency` for `battery OR grid_port_use in {unused,generator}`, `relay_grid` (R552 bit 2) and `grid_internal_power_total` default for `grid_port_use in {utility,generator}`.

0.5.2 preselection audit (task 43): 93 of 314 profile entries are `default_enabled` (16 without a predicate). Predicates: B/B0/BMS (battery, no BMS, BMS), P (parallel), G (`grid_port_use` utility or generator), U (utility), GEN, E (G and an external measurement), M (G and a meter), S (a described `external_signal_use`), T (battery and ToU), TV (T and voltage basis). All DRM entities are opt-in; `drm_status_raw` reads R544 with R178 as state context (§9.3 read plan includes the context address).

`requires` uses predicates (`all_of`/`any_of`) over these features, e.g. GEN power: `gen_port_mode in [generator, smart_load, ac_coupled]`. Register mapping per measurement location according to REVIEW2 §4 (grid_terminal, battery, bms, gen_port, inverter_output, ups_load, pv, parallel, tou, diagnostic). Diagnostics (identity, R65, R80, R98/R111, R133, R336, R500, R551–R558) are **always** available, independent of features. Suggestion of the features from read settings (R111, R133, R189, R336) on first connection, user confirms.

### 9.3 Read plan

`read_set = mandatory_identity_health + selected_sensor_dependencies (+ later active_operation_dependencies)`. Mandatory base reads (identity incl. SN binding, R336 role, R500/R551–R558, R65 only as a diagnostic, if an energy entity is active and `energy_resolution: auto`) run even with an empty selection, but do not automatically create entities. Multi-word sensors pull in exactly their partners. Blocks are formed only over known, readable addresses. **Plan budget:** block count × (response time + gap) is checked against the interval; overload is shown in the UI and fairly coalesced (no endless catch-up loop).

**First start (`awaiting_selection`):** As long as no selection has ever been saved for an inverter (new installation or newly added inverter), its active selection is empty: only the mandatory base reads and the internal hint reads (R111/R133/R189/R336) run, no inverter entities are created, only the app diagnostics. The template is then merely the interface's suggestion. With the first save (any change or an explicit "Apply template") normal polling begins. Selections already saved by older versions count as confirmed; without the enforcement (`require_choice`, always on in the app) the store behaves as before.

### 9.4 Runtime observation (FC03 only, display only)

Per signal: number of responses, zero share, min/max, variability, daylight samples, firmware/SN/profile revision. States `observed_active`, `zero_only_inconclusive`, `known_placeholder`, `read_failed`, `capability_conflict`, `alias_suspected`. Observations **never** silently change `support_status`/`release` and do not switch off sensors; they appear as a hint in the UI ("has been delivering 0 during the day for X days – deselect?"). Weeks of 0 do not prove missing support. No address-space scans, no probes outside the curated catalog.

### 9.5 Ingress UI

- Features per inverter (with suggestion from 9.2), searchable catalog grouped by category/measurement location with checkboxes; deviations from the template marked and individually resettable; hints from 9.4; plan budget display. "Apply to all inverters" with preview and capability check per target device (no transfer of SN binding or write enablements). Status view: connection path, identity (SN, firmware, role from R336), capability conflicts, energy generation, last successful poll, error counters. Action "Rebind identity" with explicit inverter selection.
- **First start:** Card and setup show "Please select sensors" (link to the setup); quick actions in step 2: "Base only" (serial number, operating state, fault words 1–4) and "Deselect all", each as ordinary deviations from the template with preview and save; "Apply template unchanged" ends the state without change.
- Technology: `ingress: true`, internal port, relative URLs, no host port exposure. Lightweight frontend without a build chain (Lit/Preact as vendor files in the package, no CDN requests), backend `aiohttp` in the same process, JSON API, HA look incl. dark mode, DE/EN, keyboard operation.
- **Security (DR2-08):** Connections only from the Supervisor peer `172.30.32.2`, otherwise 403; evaluate `X-Remote-User-*`/Forwarded headers only after this peer check; missing user information does not count as admin. `panel_admin: true`. State-changing calls only via POST/PUT with revision number (`If-Match`-like) and CSRF token; never via GET. Request schema only known catalog keys/features, no free registers/paths/frames. Sensor checkboxes, the setup assistant and "apply to all" cannot set `allow_writes` or `enabled_write_operations`. Rebinding invalidates old snapshots, capabilities and write permits.

### 9.5a Addendum T14

The Ingress UI additionally contains the section "Set up plant" and the setup wizard (§4.1); the navigation (Overview / Set up plant) is in the page header.

Change contract (Review 9): A proposed generation is *provisional* until the durable plant commit: it writes no shared files (`identity.json`: bindings/`expected_serial` only in memory, written only after the commit; at start, expected bindings are derived from the accepted plant) and its publisher does not run (no discovery, no tombstones). If a change is rejected, selection specs and records are reset exactly from the transaction state; if the rollback fails, nothing is operated further (`plant_recovery_failed`, changes locked until restart). Running connection tests belong to the generation and are aborted and awaited before decommissioning. A stale selection record of deleted IDs is removed before any further plant change (and at start); if that is not possible, the plant remains unchanged (fail closed).

### 9.6 Persistence and atomic switch (DR2-07)

`/data/selection.json` with `schema_version` and monotonic `revision`; migration with stable keys, unknown/obsolete keys are reported and discarded. New selection: validate → adopt (runtime/publisher) → durably accept as a two-slot document (`selection.a.json`/`selection.b.json`, each complete with sequence and checksum, atomic tmp + fsync + rename into the slot that does not hold the newest valid state); success is reported only afterwards, any error (adoption or persistence) rolls back the adoption and leaves the accepted state intact; if rollback is not possible, the inverters are locked (`selection_recovery_required`). On load, the newest fully valid slot applies. The revision is bound to plan, cycle and publish job: responses of an old plan are no longer published after an entity is removed/redefined. The discovery inventory (`/data/discovery.json`) is reconciled with the revision; removed components are taken out of the device discovery in a targeted way without deleting others; a restart in any transition is idempotent.

### 9.7 Plant totals (0.2.7)

Totals over the member inverters live on the app device (`deye_<instance>_app_plant_*`, state topic
`<prefix>/<instance>/app/plant`). Members: every inverter except `totals.exclude` in the plant file
(default all; `allow_single` keeps the device for one member; fewer than two members: no plant
entities, they are retired by the normal cleanup). Computation (`totals.py`): newest value per
member, stale after 3 poll intervals of its group, any missing/stale/`null` member value makes the
total `null` (never a partial sum); members without PV entries add 0 to PV. Energy totals are sums of
the members' total counters; the plant series `g<n>` (`/data/plant-totals.json`: generation +
signature of members and their own series) advances when the membership or any member series
changes and is never reused (after a lost file it continues after the highest series in the discovery
inventory; a saved generation behind the discovery high-water mark is never reused either: the next
one above both is allocated and saved first). If saving the generation fails, no plant entities or
states are published for it; the save is retried on each plant cycle and the entities appear once it
succeeds. Battery state comes from the single member whose R336 says parallel master. Battery
power per member is battery voltage x battery current (positive = discharging); the BMS bank view is
`-(BMS voltage x BMS current)` because R216 is positive while charging.

## 10. Write layer (v1 in 0.3.0, v2 part A in 0.4.0)

Accepted contract: Codex' write contract v1 (`reviewer-codex-6.1-write-contract-1.md` with its catalogue evidence) on top of REVIEW2 DR2-09 through DR2-13, with the owner decisions below. Per inverter `allow_writes: false` and `enabled_write_operations: []` are the defaults; without them the behavior is exactly §1. Live writes are performed exclusively by the owner; agents and tests only ever write to fake devices (the E2E and unit harnesses refuse real endpoints). **Writing is a regular feature, not a test phase** (owner decision for 0.4.0); the runbook of the first field write is kept as history. Version 0.4.0 implements the agreed design of the write layer v2 review (`reviewer-codex-6.1-write-v2-debate-1.md`) part A: settings, execution-time guards and the Web path; part B adds Home Assistant MQTT entities as a second transport of the same guarded service (§10.7, §10.8).

### 10.1 Owner decisions (0.3.0, extended in 0.4.0)

- **Whitelist = 128 descriptors in 0.5.0 part B2b (review 32: + R141) (full table in 10.9); 42 descriptors** (0.5.0 part A: 38 of 0.4.0 plus R179, R178 bits 8-9, R341 bit 2 and the R140 select; the first nine of 0.3.0 are R108, R109, R125, R128, R130, R134-R137; table in 10.2). Each must still be enabled per inverter by the owner (`allow_writes` **and** the operation in `enabled_write_operations`).
- **Current envelope per model** replaces the generic 0-185 A of V105.8 for R108/R109/R125/R128 (0.4.0 revision 2; the datasheet-only 150/190 A caps are gone). Two limits: the **application policy** (owner decision) 5K 120 A, 6K 130 A, 8K 185 A, 10K 210 A, 12K 240 A, which is the whole envelope of R125 and R128; and the **retained firmware ceilings** of the direct clamps R108/R109 (MCU2 1175, same initializer branch as the rated power; knowledge base `model-cap-findings`): charge/discharge 5K 125/125, 6K 130/130, 8K 185/185, 10K 220/220, 12K 240/240 A, with a 200 A *charge* ceiling on the 10/12 kW hardware branch (R28 != 5 and hardware word F7B5 == 1). R108/R109 accept the **intersection** (policy and ceiling). The branch is proven by fresh R28/R14 (R28 == 5, or no reading of R14 (nibble, byte, either half) equals 1); an unproven 10/12 kW unit gets the conservative 200 A charge cap. A firmware cap is not an installation or battery limit and never widens the policy. The model comes from the rated power (R20 low word, R21 high word, 0.1 W units; exactly 5/6/8/10/12 kW). An unknown model locks the operation. Source in the descriptor (`write_ops.py`).
- **Excluded** (0.4.0; R142, R160-R165, slot bit 1 and the weekday bits are released in 0.5.0 part B2b, see 10.9): R141/R142 work mode, the slot voltage words R160-R165 and slot bit 1 (generator charge), the ToU weekday bits, the clock, and the full deny list (R81, R91, R92, R22-R24, R98, R111, R147, R336, every bit of R341 except the admitted `0x0004`, R160-R165, R1100-R1121, everything not listed).
- **R80 inverter soft on/off released (owner decision 2026-12-12, Unreleased; descriptor `remote_run`, group `operation`).** Whole word 0 / 1 (`WHOLE_WORD_BOOLS`), per unit: R80 lies in the copied range R65-R209 but is a per-unit stop latch that the master's settings snapshot does not carry (static firmware analysis, unverified on the device), so the descriptor is marked `per_unit` and is writable on a slave as well. OFF stops the unit's power stage by software and isolates nothing electrically; ON releases only this unit's software stop (an independent fault can keep it stopped); in a parallel plant OFF on one member can stop the whole plant (the others can report F41 and LOAD can lose supply; with the grid accepted LOAD may stay fed through the relay, unverified; recovery after ON can take a while), and an OFF on any member can do the same according to the analysis. The UI shows no "master distributes this value" hint for per-unit descriptors. No preconditions on the unit's operating state: ON must stay writable while the unit is stopped or faulted, and a state change after OFF is not a failed write (the read-back checks R80 only). Never part of a suggested set.
- **Two transports** (0.4.0): the Ingress web interface (admin user, CSRF, plant revision, preview and permit) and Home Assistant entities (§10.8, no human preview: the owner's decision; access is controlled by Home Assistant and the broker, the audit records `source=mqtt` and no user). Both enter the same transport-independent service (`submit`, §10.7).
- **No preselected write target** in a parallel plant. UI text: "Writes this inverter only. Other inverters are observed; matching values do not prove synchronization." Peer observation on all other plant members (same / different / unavailable): after 1 s and again after 30 s (`late_observe_delay_s`, read-only, a later observation and not an attribution; the plant write lock is not held while it waits), plus an owner-triggered "read again" (`POST api/writes/operations/<id>/peers`, audit event `peer_reread`). A pending later observation after a restart becomes `interrupted`.
- **Parallel: the master distributes the settings, slaves are locked (0.3.2).** Firmware evidence (Codex, MCU2 V1175 / MCU1 C070): the master transfers 236 settings words (R65-R209, R339-R429) to every slave, all nine v1 registers are in the compared prefix and are copied whole-word, and a slave's divergent value is overwritten by a later master snapshot (checksum mismatch). Field observation: copied values reached the slaves after a delay of seconds (the first peer read can still show the previous value). Not established: a fixed latency or deadline (staged transfer), persistence across a restart (a storage write/readback attempt exists, no durability proof), behaviour of other settings or of a slave write that is not overwritten. Owner decision: **a slave is not written.** The role is read fresh (R336) at the preview and again at the send point; a slave, or a role word that reads but does not decode, is `rejected` with reason `parallel_slave`, an R336 read that fails is `rejected` as `read_failed` (no permit, no FC16); a single inverter or parallel mode off is unaffected; the lock follows the current role. The UI shows the reason with a link to the master and disables the slave's release checkboxes; on the master it says the value is distributed (the slaves take over copied settings after a delay, typically seconds; no latency is guaranteed). "Matching values do not prove synchronization" stays the generic rule.
- **Defaults**: 1 s observation delay, a later peer observation at 30 s, at least 5 s pacing between plant writes, permit 30 s, single-use operation id.
- FC16 with count=1 only through the lowest byte guard; FC06 never; no retry, fallback, rollback or fan-out. Field read-modify-write with mask for every register except R130 and R179, which are whole words: only 0 or 1 is written and any other stored word blocks the write (`unexpected_bits`). Durable audit log, intent before the send, with the DR2-11 statuses.
- **Firmware release (R17-01)**: the release call (`allow_writes` plus operations) stores the firmware fingerprint read at that moment in the inverter config (`write_release_firmware`: hardware profile name and the identity words R11, R14, R15, R17, R18). Releasing needs a fresh successful identity read; without it the release is refused. Preview and the final send point read the current words and require an exact match; a mismatch is `rejected` with reason `firmware_changed` (no permit, no FC16). The release stays stored but is inert until the owner releases again (which replaces the fingerprint). There is no hardcoded firmware allow-list: the owner's acceptance is the release, bound to the fingerprint. Monitoring is unaffected.
- Smart Load descriptors are gated on GEN = Smart Load (R133) and on R111 (voltage thresholds R134/R136 only with R111 = 0, SOC thresholds R135/R137 only with R111 = 1); ON/OFF ordering is application policy; one field per confirmation. The mode is read from R111 at every use, never inferred from `bms` and never changed.

### 10.2 Whitelist

All wire words are unsigned 16-bit, big-endian; engineering values must encode exactly into an integer (no rounding, no silent clamping; fractional and non-finite values are refused).

| Operation key | Register | Encoding / mask | Range | Preconditions |
| --- | --- | --- | --- | --- |
| `battery_charge_current` | R108 | 1 A, `0xFFFF` | 0 to model cap | battery present |
| `battery_discharge_current` | R109 | 1 A, `0xFFFF` | 0 to model cap | battery present; may reduce island support |
| `generator_charge_current` | R125 | 1 A, `0xFFFF` | 0 to model cap | battery present; verified generator charging only |
| `grid_charge_current` | R128 | 1 A, `0xFFFF` | 0 to model cap | battery present |
| `grid_charge_enable` | R130 | whole word 0 or 1 (guard mask `0x0001`) | 0 or 1 | battery present; the fresh word must be 0 or 1, else `unexpected_bits` (the firmware compares the whole word with 1, so foreign bits are not preserved) |
| `smart_load_off_voltage` | R134 | V x 100, `0xFFFF` | 3800-6300 (38.00-63.00 V) | GEN = Smart Load; R111 = 0; OFF < ON |
| `smart_load_off_soc` | R135 | 1 %, `0xFFFF` | 0-100 | GEN = Smart Load; R111 = 1; OFF < ON |
| `smart_load_on_voltage` | R136 | V x 100, `0xFFFF` | 3800-6300 | GEN = Smart Load; R111 = 0; ON > OFF |
| `smart_load_on_soc` | R137 | 1 %, `0xFFFF` | 0-100 | GEN = Smart Load; R111 = 1; ON > OFF |
| `battery_shutdown_soc` | R115 | 1 %, `0xFFFF` | 0-100 | battery present; R111 = 1; shutdown < low (fresh R117) |
| `battery_low_soc` | R117 | 1 %, `0xFFFF` | 0-100 | battery present; R111 = 1; shutdown < low < restart (fresh R115, R116) |
| `battery_restart_soc` | R116 | 1 %, `0xFFFF` | 0-100 | battery present; R111 = 1; restart > low (fresh R117) |
| `grid_charge_start_soc` | R127 | 1 %, `0xFFFF` | 10-90 (firmware clamp) | battery present; R111 = 1 |
| `tou_enable` | R146 bit 0 | `0x0001`, shift 0 | 0 or 1 | battery present; fresh R146 bit 8 (Spain mode) clear, else `spain_mode`; all other bits preserved |
| `tou_slot{n}_start` (n = 1-6) | R147+n | raw HHMM, `0xFFFF` | 00:00-23:55, minutes in steps of 5 | ToU gates; the whole group (all six starts read fresh, each valid HHMM 00:00-23:59 with minutes < 60) must be strictly ascending slot 1..6 after the edit, else `tou_order` / `companion_invalid` |
| `tou_slot{n}_power` | R153+n | 1 W, `0xFFFF` | 0 to the rated power (R20/R21 U32 x 0.1 W; unknown model: `model_unknown`) | ToU gates |
| `tou_slot{n}_soc` | R165+n | 1 %, `0xFFFF` | 0-100 | ToU gates; R111 = 1 |
| `tou_slot{n}_grid_charge` | R171+n bit 0 | `0x0001`, shift 0 | 0 or 1 ("allow GRID charging", not "force") | ToU gates; all other bits (generator charge bit 1, ...) preserved from the fresh word |
| `force_off_grid` | R179 | whole word, mask `0x0001` | ON = 1 force off-grid, OFF = 0 "Auto" (never "on-grid") | no battery or mode gate; incumbent not 0/1 (also `0xFFFF`): `unexpected_bits`; master or single unit |
| `external_signal` (select) | R140 bits 0-1 | `0x0003`; Off 0 / Grid 1 / Gen 2; 3 "Both" is display-only | `new = (old & 0xFFFC) \| field`, one FC16 word, `0xFFFF` in or out: `unexpected_bits`; Gen needs fresh R133 = 0 (`gen_port_not_generator`); description answer `none`: `signal_not_used`; master or single unit |
| `signal_island_mode` | R178 bits 8-9 | `0x0300`, shift 8; ON = pair 11, OFF = pair 10 | `new = (old & 0xFCFF) \| 0x0300 / 0x0200`, other pairs preserved | incumbent `0xFFFF` or result `0xFFFF`: `unexpected_bits`; stored pair 00/01 (unknown, "no action"): `existing_value_outside_range`; master or single unit |
| `mppt_scan` | R341 bit 2 | `0x0004`, shift 2 | 0 or 1 | all other bits (bits 5-6 limiter) preserved; incumbent or result `0xFFFF`: `unexpected_bits`; master or single unit |

The descriptor model is declarative (`write_ops.py`): `requires_r111`, `needs_smart_load`, `tou` (R146 bit 8 gate), `whole_word_bool`, `below` / `above` and `chain` (the whole ordered group a value belongs to, strictly ascending, error key `threshold_order` or `tou_order`), `current_cap` / `power_cap` (model limit in A / W) and the `time` kind (HH:MM, optional `:00` seconds, no timezone). **Groups are validated as a whole** (no neighbour-only mode): at execution all three SOC thresholds (shutdown < low < restart, each 0..100, R111 == 1) and all six ToU starts (start1 < ... < start6, each valid HHMM) are read fresh in the same critical section, every companion must be valid in its own domain (`companion_invalid` otherwise), and the resulting group, with the edited value in place, must be fully valid and strictly ordered (`threshold_order` / `tou_order`; `ordering: group` when the break is elsewhere in the group). A group that is already broken is therefore not edited at all: the owner repairs it on the inverter display or in the cloud, or by edits that each produce a valid group. The same applies to the Smart Load ON/OFF pairs. An edit never rearranges another register. **Incumbent validity is separate from target granularity**: a stored time is valid as any HHMM 00:00-23:59 (minutes < 60), so a stored 23:56-23:59 may be replaced; a new time is a 5-minute step up to 23:55. **Protection envelope (owner policy):** no extra commissioned limits; the domain 0..100, a full valid strict triplet, R111 == 1 and the risk text are the envelope - the commissioned battery limits remain the owner's responsibility. Refusal keys: `soc_mode_required`, `voltage_mode_required`, `gen_not_smart_load`, `spain_mode`, `unexpected_bits`, `model_unknown`, `existing_value_outside_range`, `companion_invalid`, `threshold_order`, `tou_order`, `no_change`.

A stored value outside the accepted range (so that it could not be restored inside the envelope, for instance 210 A on an 8 kW model) locks the operation. The descriptors are released for the hardware profile `sg04lp3_eu` only; the permit binds the full firmware words (R15, R17, R18) read at the preview, so a firmware change voids it. The inverter dialog groups the settings (battery protection, GRID charging, Smart Load, ToU schedule with six slot rows) and shows, read-only, the effective weekday mask (R146 bits 1-7, all zero = every day) and the inverter clock (R62-R64, `(YY<<8)|MM`, `(DD<<8)|hh`, `(mm<<8)|ss`, year + 2000) next to the ToU group (`POST api/inverters/<id>/writes/current` returns them as `info.tou`).

### 10.3 Guard (DR2-09)

`protocol/modbus` builds FC16 with count 1 (byte count 2, PDU 8 bytes, RTU request 11, MBAP request 15 with length field 9, V5 request 39 bytes); echo is RTU 8 / MBAP 12 bytes, exception `0x90` is RTU 5 / MBAP 9. `protocol/guard.guard_write_frame` checks exactly one complete frame against a `WriteGrant` (unit, register, mask, old word, new word): register in the fixed table of 42 registers (the masks are `0xFFFF` except R130, R146, R172-R177 and R179 with `0x0001`, R140 with `0x0003`, R178 with `0x0300` and R341 with `0x0004`; R179 admits only the words 0 and 1, R140, R178 and R341 never the placeholder word `0xFFFF` as old or new word, and R178 only the bit pairs 10 and 11 before and after) (also not in the explicit deny list), mask equal to the register's writable mask, count 1 and byte count 2, unit = configured target (a V5 logger only on inner unit 1), the word equals the grant, bits outside the mask equal the old word, the word differs from the old one, no padding or concatenated frames, V5 envelope and metadata unchanged strict. The read guard still refuses every FC16/FC06 frame. The transport's one write sink (`StreamTransport._write_checked`) runs this guard and sends exactly the bytes it returns. `transport.write_register` returns the echo, raises `ModbusExceptionResponse` for a device exception, `WriteNotSent` if no byte was handed to the stream and `WriteIndeterminate` after a possible transmission; it is never retried.

### 10.4 Flow, permits and serialisation (DR2-12)

1. **Preview** (`POST api/inverters/<id>/writes/preview`, user, CSRF, plant revision): reads the target's context (serial, firmware words, rated power, R336, the register, R133 and the companion threshold) inside one bus critical section on the primary route, snapshots the same register of every other plant inverter with its own bound serial (an unreachable or unidentified peer blocks the preview), validates the value and issues a single-use operation id with a 30 s permit bound to user, boot, plant revision, enablement, inverter, serial, firmware words, role, endpoint, unit, connection epoch, lifecycle epoch, the context words and old/new words. A new preview of the same inverter revokes the older permit.
2. **Confirm** (`POST api/writes/operations/<id>/confirm`): one plant write at a time (own lock), at least `pacing_s` after the previous send; the authorisation is checked again at the final send point; inside the bus critical section the whole context is read again, every gate is evaluated again on these fresh reads (release and firmware fingerprint, identity, R336 role, R111/R133/R146 gates, range, order against the fresh companions or neighbours, old word) and the context must equal the preview's (any change is a conflict, nothing is sent); the audit intent is appended completely (checked write loop, fsync; any failure or zero progress blocks the send; a torn tail line from an interrupted write is terminated before the next record and skipped by the loader with a warning); then exactly one FC16. Double submits, replays and other users are refused. The permit is void after expiry, after a revoke, with a plant change (new generation), with any change of enablement, route, unit, serial, firmware or connection, and after a restart (nothing is queued for later or replayed).
3. **Observe**: after `observe_delay_s` the target and every peer are read back (each with the bound serial read in the same bus section); the bus locks are released during the delays while the write lock is kept. An unanswered write starts the endpoint cooldown; the read-back is retried once after it. A second, read-only peer observation follows at `late_observe_delay_s` (30 s after the write) in its own task without the write lock; closing the generation cancels it. The owner can read the peers again at any time.

The exchange (read-modify-write and acknowledgement) lies in one physical-bus critical section and does not nest the scheduler locks. It excludes competing app traffic, not external cloud/LCD writers: Modbus has no compare-and-swap, so cross-controller atomicity is not promised.

### 10.5 Result and audit (DR2-11)

Statuses: `rejected` (before sending), `sent` (unresolved), `failed` (validated device exception), `readback_confirmed` (valid acknowledgement and the fresh complete word equals the requested one), `outcome_unknown` (possible transmission with timeout, malformed acknowledgement, or inconclusive/mismatching read-back). After a missing acknowledgement a matching later observation is recorded but does not establish attribution (`attribution: not_established`). `/data/write-audit.jsonl` is append-only and fsynced: intent (before the send), result (after the acknowledgement or failure), final result (after the observation), the later peer observation (`late_observation`), owner re-reads (`peer_reread`), owner verification and drift records, each with operation id, user, bindings, route, unit, field, register, mask, old/requested/encoded words, the response and the target/peer observations. Unfinished `sent` entries become `outcome_unknown` at the next start and are never replayed. Telemetry always remains read-derived; peers are reported as same/different/unavailable with baseline, 1 s and 30 s value, never as "propagated". Drift: a later fresh read that differs from the word of the last operation on that register is recorded once (`drift`, never reasserted). It is detected by every fresh read of the released settings: the dialog's `current` read and the periodic settings snapshot of the Home Assistant entities (`poll_settings_s`); the ordinary profile polls do not read these registers.

An acknowledgement plus read-back proves the value in MCU1's settings RAM only, not MCU2 adoption, not persistence and not the effect; the owner's display/effect check is recorded separately.

### 10.6 Tests (fakes only)

Exact RTU/MBAP/V5 frames and parsers, guard rejections, descriptor boundaries/steps/enums/masks/model caps and rated power, the R111/R133/R146 gates, protection-triplet and slot ordering, R130 `unexpected_bits`, foreign-bit preservation on the wire (R146, R172-R177), `submit` with changes between acceptance and send, permits (expiry, revoke, replay, double submit, restart, plant change), audit failure blocks the send, ambiguous acknowledgements with exactly one FC16, pacing, peer observation wording, zero writes while disabled, and a browser end-to-end test of the whole flow on isolated fake inverters. The E2E fakes store FC16 words and fail any acceptance run in which a write arrives unexpectedly.

### 10.7 Second transport (0.4.0)

`WriteService.submit(inverter_id, key, value, source=...)` runs the same guarded core without a human preview: the request is validated and bound (release, identity, role, route, lifecycle, peer baselines) when it is received, but nothing is taken from it except the value; the old word, the new word and every gate come from the fresh reads of the send point inside the plant write lock, followed by the same audit intent before the send, 5 s pacing, exactly one FC16 with count 1, no retry, fallback, fan-out or rollback, and the same observation. The audit records carry `source` (`web`, `mqtt`). A request whose fresh word already equals the requested one is an audited result `noop` (reason `no_change`, no intent, no FC16); the Web path still refuses it before a permit exists. A refusal before the send raises `Refused` and writes nothing; one at the send point is a `rejected` record (no intent is appended). The Web path keeps preview, permit and the extra "context unchanged" conflict check.

### 10.9 Part B2b (0.5.0): contracted settings, special command, per-descriptor role

- **Guard**: `WRITABLE_FIELDS` maps a register to the set of contracted masks (a grant names
  exactly one); `FIELD_DOMAINS` / `TARGET_DOMAINS` are keyed by (register, mask); `TRANSITIONS`
  restricts the whole-word moves of R181 to 0<->1 and 1->2; `WORD_SIGNATURES` requires the R259 low
  byte DD / DE / ED / EE in the old and the new word; R160-R165, R142 and R141 left the deny list (R147
  and the rest stay denied; R141 is the whole word 0 / 1: `FIELD_DOMAINS`, `SENTINEL_REGISTERS`).
- **Special command (R35)**: `WriteGrant.command_word` = 100 with `COMMAND_WORDS {35: 100}`: one
  FC16 with start 35, count 2, data `[target, 100]` (RTU 13, MBAP 17, V5 41 bytes). R35 is not in
  `WRITABLE_FIELDS`, so a scalar write of R35 and every other count-2 frame are refused; the
  target and the incumbent are exactly 0 / 1.
- **Role**: `WriteDescriptor.synchronized` (R65-R209, R339-R429) decides per descriptor in prepare,
  send, `current`, `snapshot`, MQTT exposure and Web release; per-unit descriptors need no master
  role (addressed unit only), an unreadable role locks everything.
- **Dynamic relationships** are checked from both sides (`Bound` plus `BOUND_CHILDREN`), the
  companions bring their own validation inputs (`_dependency_addresses`), the R133 transition
  validates the thresholds of the new mode (`mode_check`), the ON/OFF pairs follow R133
  (`ModeOrder`).
- **Kinds**: `Kind.BUTTON` (R181 clear, HA `button` platform with `payload_press` PRESS, no state),
  weekday switches (`weekday`), `incumbent_range` (R180), `accepted_after` / `fault_probe`
  (button acceptance apart from the fault bit), `equal_hint` (advisory over all units).
- **Contextual guards (review 32)**: a descriptor can name `guards` (evaluated by `WriteService`
  on the fresh words and the installation description at current / snapshot / preview / send:
  `gen_source`, `ev_charger`, `ev_context`, `tou_context`), a target-dependent `transition`
  (`solar_sell`, `spain_on`, `ev_soc`), option guards (`export_target` of the R142 select),
  `context_registers` (read, validated), `report_registers` (read and shown only: R179 beside
  R180, R344 beside R347, R143/R145/R190/R191/R344 beside R142, R133/R189 beside R190) and an
  `envelope`. Every register they name is in `_addresses`, so the snapshot budget counts it
  (20 requests at block 125 and 118 at block 1 with all 129 released; R553 is read for R142).
  - R145 Solar Sell needs fresh R142 in {1, 2}; ON also needs the entered export allowance and a
    valid R143 within it. R98 = 1 gates BMS Err_Stop (no healthy-communication requirement).
  - R142: every target needs R145 as a legal whole word; an unknown R178 (0xFFFF) is unknown, not
    off, and refuses; where an R178 peak-shaving pair is on the armed power R190 / R191 must pass
    its activation check (below); target 0 (or R145 = 1) needs R143 valid within the allowance.
  - **Product policy for target 2 (external zero-export), a contract change (review 34, R34-02):**
    the final R142 contract asks for a fresh *functioning* external CT / meter. The app cannot
    establish function; it admits target 2 only with (a) a described path, (b) the matching R344
    in the layout established for this build (bit 0 meter / CT, bit 1 second meter; any other bit
    is an unestablished layout and refuses, bit 2 is not interchangeable with bit 1), and (c) no
    known measurement failure: the meter communication warning W4 (R553 bit 3) is read fresh at
    preview and send and refuses while active (R553 unreadable refuses too). Functional
    measurement beyond that is not verified and the risk text says so. This is an admission policy,
    not proof that the original functioning-path condition is met. Nothing is repaired.
  - **Activation controls (review 34, R34-03):** whatever arms a parameter validates that
    parameter's *effective* installation envelope and source conditions with fresh words:
    R142 (for each pair that R178 shows on), and the R178 peak-shaving ON pairs (R190 / R191).
    The armed power must be a legal word, within min(model cap, entered generator capacity / grid
    limit) and, for R190, the generator source guard must hold (below). A stored over-limit value
    stays readable and lowerable but cannot be newly armed; OFF is always possible. No hidden
    reduction, repair or fan-out.
  - EV: whole R259 validated first (signature DD/DE/ED/EE and SOC byte 0..100) for every EV
    setting including R260; a described charger (`ev_charger`: none / grid_port / load_port) whose
    port equals the configured location; the SOC threshold needs R111 = 1 and the entered
    **EV off-grid reserve SOC** (`ev_offgrid_reserve_soc`, 0..100 %, installation description;
    without it the setting is unavailable, `ev_reserve_missing`). The target must be at least that
    reserve and, as an additional stated bound, at least the fresh battery low SOC R117. R117 is no
    alias of the reserve. The effective floor is shown in the Web row (`floor`) and as the HA
    number minimum (aligned up to the step) and is rechecked at send; a target is never raised
    silently.
  - **Installation limits** (`Features`, optional whole numbers, "Describe your plant"; a blank is
    "not entered", the approved export allowance may be an explicit 0 and never arms Solar Sell /
    Selling First (`export_allowance_zero`); ratings of sources and chargers are 100..100000 W):
    `export_limit_w` (R143, R340, Solar Sell ON), `grid_limit_w` (R191), `generator_capacity_w`
    (R190), `ev_charger_limit_w` (R260). The effective maximum is min(model cap, documented
    maximum, entered limit), aligned down to the step, in Web, HA `number` maximum and the send
    point; a missing entry locks the setting (`envelope_missing`). A stored value above the limit
    stays readable and can be lowered.
  - R190 needs a generator described on the GEN port, fresh R133 = 0 and fresh R189 = 0 (whole
    word, 1 selects the generator on GRID); R189 = 1 or any other word refuses
    (`gen_source_on_grid`, `gen_source_selector_unknown`). A generator described on the GRID
    terminal stays unavailable (`gen_source_unresolved`: the R190 operating branch with the
    generator on GRID is not proved).
  - ToU: weekday changes and Spain ON need a valid clock (R62-R64: a real Gregorian date, years
    2000..2099, valid time fields; the displayed clock is empty otherwise), battery basis (R111) and
    strictly ascending slot starts; Spain OFF is always possible. The generator-charge flag needs
    a described generator on GEN and fresh R133 = 0.
  - AFCI: transport ACK, observed stored request (`request_stored`) and unknown consumption
    (`consumption_unknown`, status `outcome_unknown`) are separate; R558 bit 14 is read before
    and after: 1 to 0 "no longer reported", 0 to 0 "not reported", unreadable "unknown"; the HA
    result event carries `fault` and `command_state`.
  - Presets (`suggested_operations(features, confirmed)`): only answered questions count.
- **Deferred**: R62-R64 calendar service (part C), R78 (blocked contract), R144 (not offered by
  the contract).

Full table of the 128 descriptors (generated from `write_ops.DESCRIPTORS`):

| Key | Register / mask | Kind | Range / options | Scope | Group |
| --- | --- | --- | --- | --- | --- |
| `battery_charge_current` | R108 `0xFFFF` | scalar | 0..185 A step 1 | master/single | battery |
| `battery_discharge_current` | R109 `0xFFFF` | scalar | 0..185 A step 1 | master/single | battery |
| `battery_shutdown_soc` | R115 `0xFFFF` | scalar | 0..100 % step 1 | master/single | battery |
| `battery_low_soc` | R117 `0xFFFF` | scalar | 0..100 % step 1 | master/single | battery |
| `battery_restart_soc` | R116 `0xFFFF` | scalar | 0..100 % step 1 | master/single | battery |
| `generator_charge_current` | R125 `0xFFFF` | scalar | 0..185 A step 1 | master/single | grid_charge |
| `grid_charge_current` | R128 `0xFFFF` | scalar | 0..185 A step 1 | master/single | grid_charge |
| `grid_charge_enable` | R130 `0x0001` | bit | 0/1 | master/single | grid_charge |
| `grid_charge_start_soc` | R127 `0xFFFF` | scalar | 10..90 % step 1 | master/single | grid_charge |
| `smart_load_off_voltage` | R134 `0xFFFF` | scalar | 41.0..60.0 V step 0.1 | master/single | smart_load |
| `smart_load_off_soc` | R135 `0xFFFF` | scalar | 0..100 % step 1 | master/single | smart_load |
| `smart_load_on_voltage` | R136 `0xFFFF` | scalar | 41.0..60.0 V step 0.1 | master/single | smart_load |
| `smart_load_on_soc` | R137 `0xFFFF` | scalar | 0..100 % step 1 | master/single | smart_load |
| `tou_enable` | R146 `0x0001` | bit | 0/1 | master/single | tou |
| `tou_weekday_mon` | R146 `0x00FE` | bit | 0/1 | master/single | tou |
| `tou_weekday_tue` | R146 `0x00FE` | bit | 0/1 | master/single | tou |
| `tou_weekday_wed` | R146 `0x00FE` | bit | 0/1 | master/single | tou |
| `tou_weekday_thu` | R146 `0x00FE` | bit | 0/1 | master/single | tou |
| `tou_weekday_fri` | R146 `0x00FE` | bit | 0/1 | master/single | tou |
| `tou_weekday_sat` | R146 `0x00FE` | bit | 0/1 | master/single | tou |
| `tou_weekday_sun` | R146 `0x00FE` | bit | 0/1 | master/single | tou |
| `tou_spain_mode` | R146 `0x0100` | bit | 0/1 | master/single | tou |
| `force_off_grid` | R179 `0x0001` | bit | 0/1 | master/single | island |
| `signal_island_mode` | R178 `0x0300` | bit | 2/3 pair | master/single | island |
| `mppt_scan` | R341 `0x0004` | bit | 0/1 | master/single | pv |
| `grid_reconnection_time` | R180 `0xFFFF` | scalar | 10..900 s step 10 | master/single | grid |
| `external_ct_ratio` | R347 `0xFFFF` | scalar | 100..20000 :1 step 100 | master/single | export |
| `bms_loss_fault` | R178 `0x0C00` | bit | 2/3 pair | master/single | battery |
| `afci_enable` | R181 `0xFFFF` | bit | 0/1 | master/single | engineering |
| `afci_clear_fault` | R181 `0xFFFF` | button | press -> 2 | master/single | engineering |
| `low_noise` | R35 `0xFFFF` | bit | 0/1 | per unit | engineering |
| `bypass_fan_minimum_request` | R341 `0x0010` | bit | 0/1 | master/single | pv |
| `external_signal` | R140 `0x0003` | select | 0=off, 1=grid, 2=gen, 3=both | master/single | signal |
| `energy_pattern` | R141 `0xFFFF` | select | 0=batt_first, 1=load_first | master/single | battery |
| `battery_float_voltage` | R101 `0xFFFF` | scalar | 41.0..58.8 V step 0.1 | master/single | battery_curve |
| `battery_absorption_voltage` | R100 `0xFFFF` | scalar | 41.0..58.8 V step 0.1 | master/single | battery_curve |
| `battery_equalization_voltage` | R99 `0xFFFF` | scalar | 41.0..58.8 V step 0.1 | master/single | battery_curve |
| `battery_capacity` | R102 `0xFFFF` | scalar | 1..2000 Ah step 1 | master/single | battery_setup |
| `battery_empty_voltage` | R103 `0xFFFF` | scalar | 41.0..52.0 V step 0.1 | master/single | battery_setup |
| `battery_equalization_interval` | R105 `0xFFFF` | scalar | 0..90 d step 1 | master/single | battery_curve |
| `battery_equalization_duration` | R106 `0xFFFF` | scalar | 0.0..10.0 h step 0.5 | master/single | battery_curve |
| `battery_temperature_compensation` | R107 `0xFFFF` | scalar | -20.0..0.0 mV/°C/cell step 1 | master/single | battery_curve |
| `battery_activation` | R112 `0x0001` | bit | 0/1 | master/single | battery_setup |
| `battery_internal_resistance` | R113 `0xFFFF` | scalar | 1..200 mΩ step 1 | master/single | battery_setup |
| `battery_charge_efficiency` | R114 `0xFFFF` | scalar | 0.1..100.0 % step 0.1 | master/single | battery_setup |
| `battery_shutdown_voltage` | R118 `0xFFFF` | scalar | 41.0..60.0 V step 0.1 | master/single | battery |
| `battery_low_voltage` | R120 `0xFFFF` | scalar | 41.0..60.0 V step 0.1 | master/single | battery |
| `battery_restart_voltage` | R119 `0xFFFF` | scalar | 41.0..60.0 V step 0.1 | master/single | battery |
| `grid_charge_start_voltage` | R126 `0xFFFF` | scalar | 41.0..58.0 V step 0.1 | master/single | grid_charge |
| `generator_max_run_time` | R121 `0xFFFF` | scalar | 0.0..24.0 h step 0.5 | master/single | gen |
| `generator_cooling_time` | R122 `0xFFFF` | scalar | 0.0..24.0 h step 0.5 | master/single | gen |
| `generator_charge_start_voltage` | R123 `0xFFFF` | scalar | 41.0..56.8 V step 0.1 | master/single | gen |
| `generator_charge_soc` | R124 `0xFFFF` | scalar | 10..90 % step 1 | master/single | gen |
| `generator_charge_enable` | R129 `0x0001` | bit | 0/1 | master/single | gen |
| `ac_coupling_upper_frequency` | R131 `0xFFFF` | scalar | 50.5..65.0 Hz step 0.01 | master/single | gen |
| `smart_load_force` | R132 `0x0001` | bit | 0/1 | master/single | gen |
| `gen_port_usage` | R133 `0xFFFF` | select | 0=generator, 1=smart_load, 2=ac_coupled | master/single | gen |
| `generator_peak_shaving_power` | R190 `0xFFFF` | scalar | 500..16000 W step 10 | master/single | peak_shaving |
| `grid_peak_shaving_power` | R191 `0xFFFF` | scalar | 1000..16000 W step 100 | master/single | peak_shaving |
| `export_mode` | R142 `0xFFFF` | select | 0=sell, 1=internal_zero, 2=external_zero | master/single | export |
| `export_max_power` | R143 `0xFFFF` | scalar | 0..12000 W step 100 | master/single | export |
| `pv_sale_enable` | R145 `0xFFFF` | bit | 0/1 | master/single | export |
| `zero_export_bias` | R104 `0xFFFF` | scalar | 20..500  step 10 | master/single | export |
| `pv_sale_max_power` | R340 `0xFFFF` | scalar | 400..12000 W step 100 | master/single | export |
| `microinverter_export_cutoff` | R178 `0x0003` | bit | 2/3 pair | master/single | island |
| `generator_peak_shaving` | R178 `0x000C` | bit | 2/3 pair | master/single | peak_shaving |
| `grid_peak_shaving` | R178 `0x0030` | bit | 2/3 pair | master/single | peak_shaving |
| `on_grid_smart_load_always_on` | R178 `0x00C0` | bit | 2/3 pair | master/single | smart_load |
| `drm_enable` | R178 `0x3000` | bit | 2/3 pair | master/single | island |
| `ev_free_work` | R259 `0x0003` | bit | 1/2 pair | per unit | ev |
| `ev_location` | R259 `0x0030` | select | 1=grid, 2=load | per unit | ev |
| `ev_offgrid_soc` | R259 `0xFF00` | scalar | 0..100 % step 10 | per unit | ev |
| `ev_max_power` | R260 `0xFFFF` | scalar | 0..22000 W step 100 | per unit | ev |
| `unbalanced_load` | R237 `0xFFFF` | bit | 0/1 | per unit | engineering |
| `tou_slot1_start` | R148 `0xFFFF` | time | HH:MM, 5 min | master/single | tou |
| `tou_slot1_power` | R154 `0xFFFF` | scalar | 0..12000 W step 1 | master/single | tou |
| `tou_slot1_soc` | R166 `0xFFFF` | scalar | 0..100 % step 1 | master/single | tou |
| `tou_slot1_voltage` | R160 `0xFFFF` | scalar | 41.0..58.8 V step 0.1 | master/single | tou |
| `tou_slot1_gen_charge` | R172 `0x0002` | bit | 0/1 | master/single | tou |
| `tou_slot1_spain_gm` | R172 `0x0004` | bit | 0/1 | master/single | tou |
| `tou_slot1_spain_bu` | R172 `0x0008` | bit | 0/1 | master/single | tou |
| `tou_slot1_spain_ch` | R172 `0x0010` | bit | 0/1 | master/single | tou |
| `tou_slot1_grid_charge` | R172 `0x0001` | bit | 0/1 | master/single | tou |
| `tou_slot2_start` | R149 `0xFFFF` | time | HH:MM, 5 min | master/single | tou |
| `tou_slot2_power` | R155 `0xFFFF` | scalar | 0..12000 W step 1 | master/single | tou |
| `tou_slot2_soc` | R167 `0xFFFF` | scalar | 0..100 % step 1 | master/single | tou |
| `tou_slot2_voltage` | R161 `0xFFFF` | scalar | 41.0..58.8 V step 0.1 | master/single | tou |
| `tou_slot2_gen_charge` | R173 `0x0002` | bit | 0/1 | master/single | tou |
| `tou_slot2_spain_gm` | R173 `0x0004` | bit | 0/1 | master/single | tou |
| `tou_slot2_spain_bu` | R173 `0x0008` | bit | 0/1 | master/single | tou |
| `tou_slot2_spain_ch` | R173 `0x0010` | bit | 0/1 | master/single | tou |
| `tou_slot2_grid_charge` | R173 `0x0001` | bit | 0/1 | master/single | tou |
| `tou_slot3_start` | R150 `0xFFFF` | time | HH:MM, 5 min | master/single | tou |
| `tou_slot3_power` | R156 `0xFFFF` | scalar | 0..12000 W step 1 | master/single | tou |
| `tou_slot3_soc` | R168 `0xFFFF` | scalar | 0..100 % step 1 | master/single | tou |
| `tou_slot3_voltage` | R162 `0xFFFF` | scalar | 41.0..58.8 V step 0.1 | master/single | tou |
| `tou_slot3_gen_charge` | R174 `0x0002` | bit | 0/1 | master/single | tou |
| `tou_slot3_spain_gm` | R174 `0x0004` | bit | 0/1 | master/single | tou |
| `tou_slot3_spain_bu` | R174 `0x0008` | bit | 0/1 | master/single | tou |
| `tou_slot3_spain_ch` | R174 `0x0010` | bit | 0/1 | master/single | tou |
| `tou_slot3_grid_charge` | R174 `0x0001` | bit | 0/1 | master/single | tou |
| `tou_slot4_start` | R151 `0xFFFF` | time | HH:MM, 5 min | master/single | tou |
| `tou_slot4_power` | R157 `0xFFFF` | scalar | 0..12000 W step 1 | master/single | tou |
| `tou_slot4_soc` | R169 `0xFFFF` | scalar | 0..100 % step 1 | master/single | tou |
| `tou_slot4_voltage` | R163 `0xFFFF` | scalar | 41.0..58.8 V step 0.1 | master/single | tou |
| `tou_slot4_gen_charge` | R175 `0x0002` | bit | 0/1 | master/single | tou |
| `tou_slot4_spain_gm` | R175 `0x0004` | bit | 0/1 | master/single | tou |
| `tou_slot4_spain_bu` | R175 `0x0008` | bit | 0/1 | master/single | tou |
| `tou_slot4_spain_ch` | R175 `0x0010` | bit | 0/1 | master/single | tou |
| `tou_slot4_grid_charge` | R175 `0x0001` | bit | 0/1 | master/single | tou |
| `tou_slot5_start` | R152 `0xFFFF` | time | HH:MM, 5 min | master/single | tou |
| `tou_slot5_power` | R158 `0xFFFF` | scalar | 0..12000 W step 1 | master/single | tou |
| `tou_slot5_soc` | R170 `0xFFFF` | scalar | 0..100 % step 1 | master/single | tou |
| `tou_slot5_voltage` | R164 `0xFFFF` | scalar | 41.0..58.8 V step 0.1 | master/single | tou |
| `tou_slot5_gen_charge` | R176 `0x0002` | bit | 0/1 | master/single | tou |
| `tou_slot5_spain_gm` | R176 `0x0004` | bit | 0/1 | master/single | tou |
| `tou_slot5_spain_bu` | R176 `0x0008` | bit | 0/1 | master/single | tou |
| `tou_slot5_spain_ch` | R176 `0x0010` | bit | 0/1 | master/single | tou |
| `tou_slot5_grid_charge` | R176 `0x0001` | bit | 0/1 | master/single | tou |
| `tou_slot6_start` | R153 `0xFFFF` | time | HH:MM, 5 min | master/single | tou |
| `tou_slot6_power` | R159 `0xFFFF` | scalar | 0..12000 W step 1 | master/single | tou |
| `tou_slot6_soc` | R171 `0xFFFF` | scalar | 0..100 % step 1 | master/single | tou |
| `tou_slot6_voltage` | R165 `0xFFFF` | scalar | 41.0..58.8 V step 0.1 | master/single | tou |
| `tou_slot6_gen_charge` | R177 `0x0002` | bit | 0/1 | master/single | tou |
| `tou_slot6_spain_gm` | R177 `0x0004` | bit | 0/1 | master/single | tou |
| `tou_slot6_spain_bu` | R177 `0x0008` | bit | 0/1 | master/single | tou |
| `tou_slot6_spain_ch` | R177 `0x0010` | bit | 0/1 | master/single | tou |
| `tou_slot6_grid_charge` | R177 `0x0001` | bit | 0/1 | master/single | tou |

### 10.8 Home Assistant entities (part B)

Normative sources: `KB/.orch/reviewer-codex-6.1-write-v2-debate-1.md` §4 and `research-ha-writable-entities-1.md`; schemas of the pinned HA Core 2026.10.4 (`ha-schema-tests`). Implementation: `mqtt_settings.py` (`SettingsPlane`), builders in `ha_discovery.py`, wiring in `mqtt.py`/`app.py`.

- **Exposure.** Per inverter, for every setting that is released (`allow_writes` + operation, firmware fingerprint) and whose release is confirmed by a fresh read (`WriteService.snapshot`: identity, fingerprint, R336 role: master or parallel off; battery present for battery settings): one discovery component `set_<operation>` of the inverter's device: current/SOC/power/voltage settings `number` (`mode: box`, `min`/`max`/`step` from the descriptor and the model limit, `unit_of_measurement`, `device_class` current / battery / power / voltage), the three bit settings `switch`, slot starts `time`; all `entity_category: config`, `optimistic: false`, `retain: false`, no command template, `state_topic` = `<prefix>/<instance>/<inverter>/write/state` (JSON of read-back values), per-setting availability topic (`.../write/available/<operation>`, retained) in addition to the app and inverter availability. Names are the English descriptor names (MQTT discovery has no per-language names). A gated setting (R111 mode, GEN port, ToU Spain mode, unknown model, stored value out of range) is **published unavailable, not omitted** (decision: the entity keeps its Home Assistant customisations and returns with the next fresh read). Withdrawn release (no longer released, other firmware, slave role) removes the components through the existing cleanup ledger; an unreadable unit does not remove anything. Before the first fresh read of a process the persisted components of still released settings are carried over unchanged (unavailable, command topic of a dead generation, not subscribed).
- **Event entity.** One `event` component `write_result` per inverter that has write components (`.../write/result`, not retained), `event_types`: `write_readback_confirmed`, `write_rejected`, `write_failed`, `write_outcome_unknown`, `write_noop`; JSON payload `event_type`, `setting`, `requested_value`, `reason`, `audit_id`, `value` (the read-back).
- **State.** Read-back only: after the discovery, with the settings poll interval (`poll_settings_s`, a fresh guarded read through the same bus scheduler), and after every command; a rejected command is reported with a freshly read value (asynchronously, one read per batch, bounded; `value: null` plus `read_error` when no fresh read is possible - never a cached value) and the state is republished. The registers are read through the write service's context read (one bus critical section), not through the profile read plan, but **the recurring traffic is part of the bus load**: per inverter with released writes, `settings_read_requests` (identity block plus the runs of the released settings and the R28 selector, split at the endpoint's block limit; 20 requests with all 129 released at the default block size) every `poll_settings_s` is added to `bus_utilisation` and listed under `settings_snapshots` in the runtime diagnostics while the entities are active.
- **Command topics.** `<prefix>/<instance>/<inverter>/write/set/<token>/<operation>`; `<token>` = process nonce + counter, renewed at every session and every change of the exposed set. Subscribed (QoS 1) before the discovery that announces them, unsubscribed after the discovery that removes them. A message with the retain flag is dropped. Strict payloads: `number` plain decimal (`-?[0-9]{1,6}(\.[0-9]{1,6})?`, exact for the step), `switch` `ON`/`OFF`, `time` `HH:MM:SS` with seconds `00` and no timezone (then the five-minute rule of §10.2); anything else is `write_rejected` (`invalid_payload`, `value_not_exact`, ...) without a write. MQTT 3.1.1 cannot mark a live retained delivery as retained: generation-scoped topics and broker rules (no retained publishes on `.../write/set/#`) are the second line, documented in DOCS.md.
- **Queue.** One FIFO per plant, bounded to 32 (`queue_full`), no coalescing (OFF -> edit -> ON stays three writes), executed one at a time through `WriteService.submit(..., source="mqtt")`; a command is refused at receipt while its setting or unit is unavailable (the gate's reason, or `unavailable`). An accepted command captures an immutable **binding** (serial, lifecycle and connection epoch, endpoint, unit, role, release revision, firmware fingerprint, plant revision) and the **deadline** `received + 60 s`, and carries a revocation test (session, exposure). `WriteService.submit(..., intent=)` compares all of it again at the **final send point**, after the plant lock, pacing and bus waits, immediately before the audit intent: a change is `superseded_context`, a passed deadline is `expired`, in both cases a `write_rejected` result with zero FC16 (the effective expiry is the minimum of the deadline and the 30 s permit). A session end, an exposure withdrawal or a set change revokes every not-yet-sent intent; a write that was already transmitted keeps its observation and audit. A queued command is also discarded with `superseded_context` when the session, the exposed set, the generation, the plant revision or the restart changes.
- **Result mapping.** `readback_confirmed` -> `write_readback_confirmed`; `failed` -> `write_failed`; `outcome_unknown` -> `write_outcome_unknown`; `noop` (or `no_change` at the send point) -> `write_noop`; any `rejected` or `Refused` -> `write_rejected` with the reason of the closed gate. The fresh state is published before the event.
- **Not claimed.** HA offers no confirmation dialog for MQTT entities; Home Assistant's own permissions decide who may call the entities. A scalar command has no identity, so duplicates within the queue are separate commands. The sequence "OFF, edit, ON" is not atomic; peers can see intermediate states.
- **Tests (fakes and a local broker only).** All four platforms against the pinned HA schemas and entity handlers; golden discovery and cleanup documents; allowlist rejects; exposure only for released settings of a master; removal on revoke, firmware change and role loss; unavailable gates; strict payloads; retained commands (also through a real Mosquitto); FIFO order; expiry; discard on reconnect and context change; no-op; read-back after a reject; the real write service on fake inverters; topics of other generations and instances are not read.

## 11. Not in v1

Bank aggregation; HV battery packs; LV pack registers 10000+; own HA integration.
