# PLC diagnostics and result reporting

Connections has independent targets for Production reporting, manual Diagnostics
and the auxiliary Status service. A saved reporting selection is frozen at Start.
Restoration and warm-up send no results. Disabled reporting performs no automatic
result I/O or group attribution. [Saved endpoint and address settings](configuration.md#communication-preferences)

## Clients and endpoints

Each client has one serial owner and a bounded deadline. Validate the entire
range before I/O. All wire words are unsigned 16-bit, big-endian.

| Transport | Addressing and operations | Response validation |
| --- | --- | --- |
| FINS/UDP | DM D0–D32767 and WR W0–W511. Read up to 999 words, write up to 997. Explicit source and destination routing. | Match SID, route, command, end code and payload length. |
| FINS/TCP | Same DM/WR commands. Negotiate nodes for each connection. | Also validate TCP envelope, command and error fields. |
| Modbus TCP | Zero-based Holding Registers 0–65535. FC03 reads 1–125, FC06 writes one, FC16 writes 2–123. No 40001 offset. | Match MBAP transaction, protocol, length, Unit ID, function and payload or echo. |

Timeout, malformed response and PLC rejection retain distinct outcomes.
A validated ACK confirms a protocol operation. A lost ACK can leave a write
executed with no confirmation. Never implicitly replay a write. Mechanical
actuation and PLC scan consumption require separate evidence.

## First-station registers

Use the original ChannelId, independent of camera arrival or screen order.
Require one business status for every channel in the configured 30 or 36.
A set bit requests rejection. Unused high bits are zero.

| Address | Default FINS | Value |
| --- | --- | --- |
| `base` | W49 | Per-Cycle attempt sequence, or the retained PLC counter in group mode |
| `base+1` | W50 | CH1–CH16 in bits 0–15 |
| `base+2` | W51 | CH17–CH30 in bits 0–13, or CH17–CH32 in bits 0–15 |
| `base+3` | W52 | 36 channels only, CH33–CH36 in bits 0–3. A 30-channel write leaves this word untouched. |

OK clears its bit. NG and UNKNOWN set it. EMPTY clears a bit only on a normally
completed Cycle with an observed frame and valid shape for every configured
camera, no collection failure, confirmed EMPTY in both channel views, no forced
reject and no error in any enabled channel check. Disabled checks and Length/Color
skipped for confirmed absence are neutral. An EMPTY label alone sets the reject
bit. Overlapping findings can reject another occupied channel independently.
[Inspection evidence](architecture.md#inspection-and-results)

### Per-Cycle reporting (Merge 0)

One worker owns a bounded FIFO (eight waiting plus one active by default).
For each attributable Cycle:

1. On first use, read `base` once, then seed the sequence at that value plus one,
   modulo 65536. Reserve a new sequence for every valid attempt, even if the
   bitmap is unchanged or the attempt subsequently fails.
2. Write exactly two or three bitmap words at `base+1` in one request. On its
   validated ACK, recheck source attribution and write the reserved sequence at
   `base`. Modbus uses FC03, FC16 and FC06 in that order.
3. Record a commit only after the sequence ACK. There is no readback. A staged
   bitmap, a sequence gap or an uncertain commit can survive failure. Only a
   later new Cycle may reconnect, retaining the seeded sequence progression.

Basler can submit an attributable partial Cycle with at least one observed
frame. Missing channels reject and EMPTY remains conservative. An ambiguous
Cycle cannot commit. Basler Stop drains accepted reports in order. Folder Stop
settles the active attempt and explicitly skips pending reports. Queue/state
rejection requests Application Stop. A network failure is reported separately
from inspection results and counters.

<a id="four-cycle-reporting"></a>

## PLC group reporting

Merge 1 (`single_cycle`) and Merge 4 (`four_cycle`) require Basler and FINS/TCP
when enabled. The counter at `base−1` identifies the physical group only with
known initial phase. A 16-bit PLC counter is reusable and cannot identify a
group across Runs.

| Commit | Counter read | 30-channel bitmap | 36-channel bitmap |
| --- | --- | --- | --- |
| W49 | W48 | W50–W51 | W50–W52 |
| W149 | W148 | W150–W151 | W150–W152 |

1. Reach RUNNING before the first trigger of a new group. The PLC must advance
   its counter before that trigger and hold it through the required one or four
   triggers and report settlement. Every trigger must reach all cameras, without
   an unobserved counter reset or reuse. Counter skips and 65535 → 0 between
   groups are permitted. A repeated value for the next group loses phase.
2. On first Cycle admission, read and retain the counter. This read must finish
   before a second Cycle is admitted. Collect the required distinct terminal
   reports in their attributable group and OR their reject bitmaps. Recheck the
   retained counter and source before writing.
3. At that check, publish the **eligible inspection completion** once. A set OR
   bit counts NG, including conservative rejection. A clear bit counts EMPTY
   only when every member is verified EMPTY, otherwise OK. Group time runs from
   first Cycle admission until the last required terminal result arrives.
   Neither write latency nor ACK enters that duration or the inspection count.
4. Write the bitmap once. After bitmap ACK, recheck counter and source, then
   write the retained counter at `base`. A commit already in flight cannot be
   recalled. Later delivery failure or attribution loss never retracts an
   eligible inspection completion.

A late read, stale/changed counter, gapped or duplicate membership, missing
evidence, mixed layout, ambiguous source or a new group before settlement
latches phase loss for that generation. Suppress further commits, neutralize
unconfirmed progress and keep previous eligible completions. Recover with Stop
and a new known-phase Start. Group reporting rejects Pause, Resume and Step.
Stop drains complete admitted groups and records incomplete ones locally.
Only actual owner exit releases the socket and protected words.

Commission each IPC’s counter phase/hold, camera order and trigger spacing,
register ownership and PLC consumption, and the worst-case completion/write/ACK
margin. Camera ordinals, loopback responses and software timings cannot certify
physical tracking or ejection.

<a id="plc-alarm-monitoring"></a>

## PLC status service and alarm monitoring

The enabled service owns a separate serial FINS/TCP connection, including while
Production is idle or the user is Guest. Each pass writes the current Application
FAULT flag (1 in FAULT, otherwise 0), writes the heartbeat only after the fault
ACK, then reads the alarm word. Wait one second after the pass. The heartbeat
starts at 1 and advances modulo 65536 on every scheduled attempt. No catch-up,
failed-write replay or final clearing write occurs. The PLC watchdog owns loss
of heartbeat and equipment safety.

A validated PLC write rejection still permits an alarm read on a usable socket.
Transport/protocol failure retires the connection until a later pass.
Write and read health are independent. A failed read leaves the previous word,
active signals and observation time stale. On recovery record observed changes
without inventing transition times. An unchanged input and frozen definition
retain the event baseline across output-address or timeout changes. A different
input or definition, disable/re-enable or restart starts a fresh baseline.
A Running-only address change preserves the active connection. The periodic
service never reads or writes Running.

Verify the PLC can sustain independent connections and meet reporting deadlines
with Status enabled. Confirm watchdog timing and fault/heartbeat consumption on
the equipment. [Status settings and defaults](configuration.md#communication-preferences) · [Alarm definitions](configuration.md#alarm-definitions)

## Process parameter preview

Hold **View PLC** in Recipe as Engineer to read mapped DINTs from the **saved
Status FINS/TCP endpoint**, including when Status is disabled. Preview uses a
separate diagnostic client. The entire catalog’s DM ranges are checked before
I/O. Each signed 32-bit value occupies two words, low word first. Each read
covers at most 999 words and keeps both words together. Multiple reads are
sequential. One failed read invalidates the observation. Release cancels further
reads and late presentation. There are no writes or changes to the draft.

## Process parameter application

Explicit Production selection of a saved Recipe with overrides admits one
application for Operator or higher. Validate the override plan before connecting
to the saved Status endpoint. Preview checks the entire catalog, while application
checks the selected pairs. Although the catalog format permits higher addresses,
a two-word FINS DM value must start at D0–D32766 for either operation.

Read the configured Running word once (default W16). Proceed only with bit 1
clear. Write each explicit signed DINT low word first, then read back and compare
that pair before the next write. Omitted values perform no I/O. Explicit zero is
a value. With no overrides there is no Running read or process connection.

Each write needs durable Audit intent and a current session revision. Preserve
verified, failed and uncertain pairs. A failed read, mismatch, supersession or
incomplete Audit confirmation blocks Start. Earlier writes are not rolled back.
Recipe Save, startup restoration and Start do not apply overrides. Reselect
after restoration or a change to the saved target. Verify known-value DINT word
order, Running timing and connection capacity at the site. A one-time read and
matching readback cannot establish a hardware interlock. [Process catalog](configuration.md#process-parameters)

## Workspace controls

Diagnostics reads, grouped watches and one-shot writes use the verified saved
Diagnostics endpoint and one serialized background owner. Watch groups retain
their address space. An incompatible group blocks the whole pass before I/O.
Reads show DEC/HEX and last successful response time. Failed, unvisited or
retargeted readings remain marked stale. Stop auto-read on failure. Session
changes fence subsequent admissions.

Manual writes need Engineer access and committed Audit intent for the target,
range and all requested words. Check reservations before sending. Distinguish
proven pre-send failure, PLC rejection, possible execution without ACK and
validated ACK. Manual reads and automatic traffic create no write Audit entry.

- A starting or live reporting owner reserves the commit word and its actual
  bitmap range, plus the preceding PLC counter in group modes. FINS matches WR
  host/port across UDP and TCP. Modbus matches Holding Registers, host/port and
  Unit ID.
- Status reserves its two exact output words, including retiring targets until
  the old socket closes. New settings cannot bypass an active reservation.
  Independent targets and reads remain available outside Close.
- After an audit confirmation failure on a published Connections Save, Diagnostics
  may adopt the endpoint only if file and recorded revision match the publication
  byte for byte. Otherwise block operations until explicit reload. Reloading
  resolves the effective target and leaves the pending Audit operation open.

## Local simulator and verification

```powershell
uv run --no-sync python scripts/run_fins_simulator.py --trace-first-station
```

Select FINS/UDP and `127.0.0.1:9600` in an isolated Diagnostics installation.
The simulator uses routing 0/2/0, seeds D100 with 1234 and W0–W511 with zero.
Read D100 to check the connection. The trace prints accepted writes to W49,
the actual W50–W52 bitmap and set channels. It can exercise per-Cycle Folder
reporting. TCP and attributed Basler group modes require different peers.
Use `--port 0` to allocate a local port, `--max-requests N` to bound datagrams,
or Ctrl+C to close.
