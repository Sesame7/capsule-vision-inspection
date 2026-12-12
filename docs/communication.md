# PLC diagnostics and result reporting

Reporting, Diagnostics and Status have independent [saved targets](configuration.md#communication-preferences).
Start freezes reporting. Restoration and warm-up send no results. Disabled
reporting performs neither result I/O nor group attribution.

## Clients and endpoints

One serial owner per client. Bound deadlines and validate entire ranges before
I/O. Wire words are unsigned 16-bit big-endian.

| Transport | Addressing and operations | Response validation |
| --- | --- | --- |
| FINS/UDP | DM D0–D32767 and WR W0–W511. Read up to 999 words, write up to 997. Explicit source and destination routing. | Match SID, route, command, end code and payload length. |
| FINS/TCP | Same DM/WR commands. Negotiate nodes for each connection. | Also validate TCP envelope, command and error fields. |
| Modbus TCP | Zero-based Holding Registers 0–65535. FC03 reads 1–125, FC06 writes one, FC16 writes 2–123. No 40001 offset. | Match MBAP transaction, protocol, length, Unit ID, function and payload or echo. |

Distinguish timeout, malformed response and PLC rejection. ACK confirms only
the protocol operation. A lost ACK may follow execution. Never replay writes
implicitly.

## First-station registers

Map one business status per configured ChannelId, independent of camera arrival
and display order. Set bits request rejection. Clear unused high bits.

| Address | Default FINS | Value |
| --- | --- | --- |
| `base` | W49 | Per-Cycle attempt sequence, or the retained PLC counter in group mode |
| `base+1` | W50 | CH1–CH16 in bits 0–15 |
| `base+2` | W51 | CH17–CH30 in bits 0–13, or CH17–CH32 in bits 0–15 |
| `base+3` | W52 | 36 channels only, CH33–CH36 in bits 0–3. A 30-channel write leaves this word untouched. |

OK clears the bit. NG and UNKNOWN set it. EMPTY also rejects unless both conditions hold.

- Normal Cycle completion, no collection failure and a valid observed frame
  and shape for every configured camera.
- Both views confirm EMPTY, no forced reject and no enabled channel check error.

Disabled checks and Length/Color skipped for absence are neutral. Overlapping
findings may independently reject occupied neighbors. [Inspection](architecture.md#inspection-and-results)

### Per-Cycle reporting (Merge 0)

One worker serves a bounded FIFO (default eight waiting plus one active).

1. Read `base` once to seed the sequence at its value plus one modulo 65536.
   Reserve a sequence for each valid attempt, including unchanged bitmaps
   and later failures.
2. Write two or three bitmap words in one request at `base+1`. After ACK
   recheck source attribution and write the sequence at `base`. Modbus uses
   FC03, FC16 and FC06 in order.
3. Commit only on sequence ACK. No readback. Failure may leave a staged bitmap,
   sequence gap or uncertain commit. Reconnect only for a new Cycle, retaining
   sequence progression.

Attributable partial Basler Cycles need at least one observed frame. Reject
missing channels and unverified EMPTY. Ambiguous Cycles cannot commit. Basler
Stop drains accepted reports in order. Folder Stop settles the active attempt
and skips pending reports explicitly. Queue/state rejection requests Stop.
Network failure leaves inspection judgments and counters independent.

<a id="four-cycle-reporting"></a>

## PLC group reporting

Enabled Merge 1 (`single_cycle`) and Merge 4 (`four_cycle`) require Basler and
FINS/TCP. The 16-bit counter at `base−1` identifies a group only in known phase
within a Run.

| Commit | Counter read | 30-channel bitmap | 36-channel bitmap |
| --- | --- | --- | --- |
| W49 | W48 | W50–W51 | W50–W52 |
| W149 | W148 | W150–W151 | W150–W152 |

1. Enter RUNNING before a new group’s first trigger. Advance the PLC counter
   before that trigger and hold through one or four triggers and settlement.
   All cameras must receive every trigger. Exclude unseen resets and reuse.
   Skips and wrap 65535 → 0 are valid between groups. Repetition loses phase.
2. Read and retain the counter on first admission, finishing before a second
   Cycle enters. OR the required distinct attributable terminal bitmaps and
   recheck counter and source before writing.
3. At that check publish **eligible inspection completion** once. A set bit
   counts NG, including conservative rejection. A clear bit counts EMPTY only
   if every member verifies EMPTY, otherwise OK. Measure first admission to
   last required terminal result, excluding writes and ACKs.
4. Write the bitmap once. After ACK recheck counter and source, then write the
   retained counter to `base`. An in-flight commit cannot be recalled. Delivery
   failure or later attribution loss never retracts eligible counts.

Late reads, stale or changed counters, membership gaps or duplicates, missing
evidence, mixed layout, ambiguous source or a new group before settlement latch
phase loss for that generation. Suppress commits and neutralize unconfirmed
progress. Stop drains complete groups and records incomplete ones locally.
Restart in known phase. Pause, Resume and Step are unavailable. Release sockets
and protected words only after owner exit.

Commission each IPC’s counter phase and hold, camera order, spacing, register
ownership, PLC consumption and worst-case completion/write/ACK margin. Verify
physical tracking and ejection separately.

<a id="plc-alarm-monitoring"></a>

## PLC status service and alarm monitoring

When enabled, Status owns a separate serial FINS/TCP connection even while idle
or Guest. Write Application FAULT (1 in FAULT, else 0), write heartbeat only
after fault ACK, then read the alarm word. Wait one second after each pass.
Heartbeat starts at 1 and advances modulo 65536 per scheduled attempt. No
catch-up, failed-write replay or final clear. The PLC watchdog owns heartbeat
loss and equipment safety.

A validated PLC rejection allows alarm reads on a usable socket. Transport or
protocol failure retires it until a later pass. Track read and write health
separately. Mark previous word, signals and time stale on read failure. Record
observed changes on recovery without inferring transition times.

Keep the baseline across timeout and output-address changes. Reset it on a
new input, definition, disable/re-enable or restart. Running-only changes keep
the connection. Periodic Status never reads or writes Running.

Verify connection capacity, reporting deadlines, watchdog timing and output
consumption on equipment. [Settings](configuration.md#communication-preferences) · [Alarm definitions](configuration.md#alarm-definitions)

## Process parameter preview

An Engineer can hold **View PLC** in Recipe to read the entire catalog from
the saved Status FINS/TCP endpoint, even with Status off. Validate all ranges
before using a separate client. Read signed DINT pairs low word first, up to
999 words per sequential read without splitting pairs. One failure invalidates
the observation. Release cancels remaining reads and late display. Preview
never writes or changes the draft.

## Process parameter application

Explicit Production selection by Operator or higher applies saved Recipe
overrides once through the saved Status endpoint. Validate selected pairs
before connecting. Both preview and application require start D0–D32766 for
each two-word DINT, even when the [catalog](configuration.md#process-parameters)
permits higher addresses.

Without overrides skip the connection and Running read. Otherwise read Running
once (default W16) and require bit 1 clear. For each explicit value, including
zero, require durable Audit intent and current session revision. Write signed
DINT low word first, then read back and compare before advancing. Skip omitted
values.

Keep verified, failed and uncertain pairs. Read failure, mismatch, supersession
or incomplete confirmation blocks Start without rolling back earlier writes.
Save, restoration and Start never apply overrides. Reselect after restoration
or target change. Commission DINT word order, Running timing and connection
capacity. Sampled Running and readback provide no hardware interlock.

## Workspace controls

One background owner serializes Diagnostics on the verified saved endpoint.
Watch groups retain address space. Reject an incompatible pass before I/O.
Show DEC/HEX and last success time. Mark failed, unvisited and retargeted
readings stale. Stop auto-read on failure. Session changes fence admissions.

Manual writes require Engineer, committed Audit intent for target, range and
all words, and a reservation check. Distinguish proven pre-send failure, PLC
rejection, possible execution without ACK and validated ACK. Reads and automatic
traffic create no write Audit entry.

- Starting and live reporting reserve commit word, actual bitmap and group
  counter where applicable. Match FINS WR host/port across UDP and TCP, or
  Modbus Holding Registers by host/port and Unit ID.
- Status reserves both outputs through retirement and socket close. New settings
  cannot bypass reservations. Reads and independent targets remain available
  outside Close.
- After publication with failed Audit confirmation, adopt the Diagnostics
  endpoint only if file and recorded revision match published bytes. Otherwise
  require reload. Reload resolves the target and leaves Audit open.

## Local simulator and verification

```powershell
uv run --no-sync python scripts/run_fins_simulator.py --trace-first-station
```

Use isolated FINS/UDP Diagnostics at `127.0.0.1:9600` with route 0/2/0. Check
D100 = 1234. W0–W511 start at zero. Trace shows accepted W49 writes, actual
W50–W52 bitmap and set channels. Supports per-Cycle Folder reporting. TCP and
attributed Basler groups require other peers. Use `--port 0` for an assigned
port, `--max-requests N` to bound datagrams or Ctrl+C to stop.
