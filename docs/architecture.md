# Runtime architecture

## Execution and ownership

Configuration validates and persists definitions. Inspection associates frames
with Cycles and derives judgments from synchronous inference. Runtime bounds
queues, serializes collection and inference, and delivers terminal results.
Application owns source connections, preparation, Runs, accounting, storage and
shutdown. Communication owns protocol clients, attribution and writes.

Only the ViMo adapter imports SmartMore or holds its objects. One serial worker
constructs, calls and closes the engine. One Basler owner controls pypylon and
the cameras. These layers are Qt-independent. Qt receives queued completions
and owns widget changes. Keep inference, Model hashing, blocking `Future.result()`
calls and joins of live workers off Qt.

## Application and shutdown

Startup permits UNCONFIGURED setup. Save, Production selection, preparation and
Start are separate. Start freezes reporting and account, checks saved dependencies
before opening equipment, and warms a disposable session without admitting
Cycles, counts, reports or archives. Process overrides require [verified PLC application](communication.md#process-parameter-application).
Only successful activation promotes the candidate and admits frames. Failure
preserves the previous active identity. READY requires safe cleanup.
[Editing and persistence](configuration.md#editing-and-persistence)

Stop closes admission, rejects unclaimed work and settles admitted Cycles.
Claimed native calls finish naturally. Keep a valid Basler connection across
Stop, cancel an unfinished automatic connection and retain the original owner
for explicit recovery on source loss or unsafe cleanup. Fault Reset requires
release of affected runtime and preparation resources.

Close resolves drafts, fences commands and revokes the session. While Qt stays
responsive, Application settles inspection and reporting, disconnects sources,
drains accepted storage work and joins owners. Construction failure also
releases acquired resources. Timeout leaves ownership with the worker. Require
actual thread exit and safe native cleanup for success. A failed Close keeps
the fault visible and allows recovery.

## Inference

Use nonempty `uint8` BGR arrays (`H × W × 3`), top-left origin, stored raster
regardless of EXIF/TIFF orientation. Preserve shape, channels and pixels through
contiguity conversion. Keep all borrowed aliases immutable until completion or
cancellation.

Load one segmentation module (`max_batch_size=1`). Implicit selection requires
a unique match. Preserve exported thresholds, ROI and mask operations. Require
masks and regions with area, side lengths, rectangles and contours. Disable score
maps. Managed loads verify SHA-256 before and after native initialization, use
the adjacent SDK cache and reject links and `vimo_params.json` overlays.
Explicit engineering paths stage under `outputs/vimo_cache/<sha256>/`. Prepare
TensorRT cache uses managed loading on its own serial worker, excluding Start
through cleanup and exit. Cache presence alone cannot establish readiness.

Results own read-only masks and typed regions across calls and cleanup. Squeeze
only `(H,W,1)`, preserving IDs and coordinates. `label_map` maps labels to mask
IDs, `regions_per_label` counts regions and `has_defects` indicates any SDK
region. Inspection decides acceptance.

## Cycles and sources

Each admitted Cycle ends in one result or explicit runtime exception. Match
CycleId, CameraId and complete FrameId, reject duplicate, unknown and late
frames, and deliver in configured order. Admission keeps pixel ownership with
the task. Bound commands, backlogs, results and pixels, expose overload and
loss, and use host monotonic deadlines.

**Folder Replay** uses deterministic per-camera cursors. Loop preloads immutable
pixels before engine creation when memory telemetry and reserve allow. Otherwise
show the fallback to on-demand decoding. Non-loop and fixed inputs always decode
on demand. Stop retains reusable cache, Close releases it. Pause completes
claimed groups, Step produces one formal result and Resume continues the Run.
Allow 30 seconds for collection. Only complete groups run full-cycle algorithms.

**Basler** connects manually in Cameras or automatically at Start. Reuse a
matching armed connection. Validate ROIs against actual dimensions and warm
twice per distinct shape with black BGR frames. Bind at an idle complete capture
boundary before external triggering. Production never commands W10.7. Idle
cameras retrieve and release frames. Preview reuses the connection outside
Production. The player exposes Start, Stop and applicable Fault Reset.

Both Connect and Start identify failures by attempted saved CameraId/serial,
observed discovery, control-access or initialization error and recovery steps.
Feedback survives Disconnect until ARMED.

Group by connection-lifetime ImageNumber ordinal. Require consecutive BlockID
and ImageNumber per serial. Stop the source on gaps, ambiguous metadata or a
new ordinal before group completion. A trigger missed by every camera is
undetectable. Copy before SDK buffer release and inspect each admitted frame
immediately in serial order. At 100 ms from first valid admission retain
completed cameras, conservatively report missing or unfinished ones and discard
late results.

## Inspection and results

Each exposure supplies two optical views within each channel ROI.

- **Occupancy** always measures the centered `max(1, width * 70 // 100)` strip.
  Count pixels with any BGR component above 40 in each view. More than 5%
  foreground means PRESENT. With both views valid, either PRESENT makes the
  channel PRESENT and two EMPTY views confirm EMPTY. Invalid measurement leaves
  occupancy unknown. Confirmed EMPTY skips enabled Length/Color and suppresses
  assigned ViMo defects. Enabled full-camera inference still runs.
- **ViMo** runs once per eligible camera frame when enabled. Assign a finding to
  every channel ROI its box overlaps by at least one pixel under the default
  policy. Touching edges alone do not match. Apply the saved label exclusions.
  Unassigned findings remain camera diagnostics. Per channel, view and exact label, retain
  the largest whole SDK Mask Area, breaking ties by original region order.
  The box center selects the view, with the divider belonging to the lower
  view. Area equal to the Recipe minimum qualifies. Retain below-minimum
  representatives separately for review. They do not request rejection.
- **Length** uses 8-connected foreground components over the whole channel ROI
  with the same pixel threshold. The predominant side of the divider and the
  centroid must agree. Minimum area is `max(12, floor(view_area * 0.005))`.
  A cross-divider component is ambiguous in both views when its minority side
  meets that view’s minimum and has at least 25% of its majority-side pixels.
  A qualifying runner-up at least 25% of the dominant body's area invalidates
  that view. Missing, competing, degenerate or outer-edge-truncated bodies fail.
  Measure the complete body’s vertical pixel-center span (bounding height minus
  one). Both views must meet
  `abs(length - target_length) <= length_tolerance`.
- **Color** measures upper and lower crops separately using HSV pixels with
  saturation and value at least 40. Judge circular Hue against the Recipe target
  and tolerance. Tuning uses the Production measurements on a frozen reference.

Technical SUCCESS, ERROR and DISABLED are separate from judgment OK, NG and
UNKNOWN. A definite NG survives a simultaneous error. A disabled check supplies
no pass. Business status gives precedence to NG, then confirmed EMPTY, then OK
for PRESENT with SUCCESS/OK, otherwise UNKNOWN. A required check failure, or
failure of all enabled checks, yields technical ERROR. A check ERROR is a Cycle
result. Application FAULT describes a lifecycle or infrastructure failure.
PLC rejection uses additional evidence.
[First-station registers](communication.md#first-station-registers)

## Production history

A local Batch has a stable UUID and a trimmed, nonempty, case-sensitive label.
Selecting a previous label in READY resumes totals even after End, which logs
an event and clears selection. Product, specification and notes commit with
selection outside Runs. Startup restores selection and waits for Start.
Recipe changes preserve totals.

Each successful Start creates a distinct Run, even with zero Cycles. Named
Batches require durable admission before RUNNING. Unbatched Basler may continue
with a recording warning. Unbatched Folder Replay records Cycles without a
durable Run. Neither accrues to a later Batch. Stop records termination after
cleanup. Recovery marks abandoned Runs interrupted and uncertain.

Commit Start Account and immutable configuration together for durable Runs.
Capture saved Recipe, layout, sources, effective values, process catalog,
verified Model ID/hash and frozen reporting. Link only confirmed Audit revisions
matching identity, bytes and digest. Show missing matches. Full manifest review
requires Engineer access and hash verification.

One SQLite owner bounds reads, writes and retention. Cycle records include
camera, slot, channel, judgments, technical results, findings, measured areas
and reasons. Store one or four actual member CycleIds in slot order for eligible
groups. Join by Run/Cycle in either arrival order, deduplicate and update Run
and Batch summaries together.

Group totals count channel positions once. Per-Cycle, disabled reporting and
Folder count occurrences. Preserve the effective basis through Stop, failed
Start and reporting drafts. Confirmed Clear Statistics in READY without a
named Batch clears only in-memory counters and indications.
Inspect labels the current totals as groups or Cycles. Repeated inspections of
the same capsule count separately in per-Cycle mode. Hover over a result value
or tap its tile for the effective counting rule. In Batches, hover over or tap
the Inspected, OK or NG column header for the formula and group definition.
F1 opens the same help on each page. Batch records always use stored group
positions. Review and production reports keep the definition visible.
[Operator terminology](terminology.md)

Cycle, group, archive-link and alarm detail expire incrementally after 30 days.
Keep Batch/Run identities, summaries, configuration and classification coverage.
Show interrupted, incomplete, expired or unavailable evidence and storage loss.
Never infer Run totals from Batch balances or change judgments on storage failure.

Records browsing preserves Production selection. Filter by exact Batch
association and inclusive local days using Cycle completion, NG group
observation, Audit operation or alarm observation time.

- **Cycles** shows camera/channel results, errors and reasons. Open Image follows
  the recorded camera link and overlays findings only on matching geometry.
- **NG** shows final rejections. Filtered shows final-OK channels with Mask Area
  exclusions. Use four distinct stored members and frozen Run layout in slot
  order, leaving gaps for missing images. Sort ascending by the largest recorded
  area for the chosen label across exposures.
- **Alarms** records transitions, labels, definition provenance, source/address
  and available Batch links. Software FAULT and Reset have a separate source.
  Gaps leave observations stale. [Status service](communication.md#plc-status-service-and-alarm-monitoring)

### Manual reports

Production and Defect cover the whole persisted Batch and its Runs. Export from
Batches or a Batch-linked rejection in NG. Filtered, Cycles and portable Records
are review-only. Audit and Alarm export every matching page for the selected
dates, Batch and historic account or alarm category.

Inspected = OK + NG, excluding EMPTY. Pass Rate = OK / Inspected, unavailable
at zero. Defect classification requires all one or four group members. Count a
final-NG position once per effective ViMo, Length or Color category. Categories
can overlap. Missing coverage stays unavailable. Both reports explain the count
basis and precautionary rejection. The Defect report also explains why the sum
of category counts can differ from NG.

Capture scope, session and [report language](configuration.md#report-language)
before opening Save. All four reports follow the current primary desktop
language and otherwise use English. Use the same language for the suggested
filename, PDF metadata, page headers, tables, notices and signature fields.
Changing languages with Save open affects only subsequent exports.

A cancellable worker renders dated snapshots frozen independently by History and
Audit. Use the alarm names recorded with each event, including any matching site
translation. Keep the distinction between PLC acknowledgement, matching readback,
unknown execution and missing completion in every supported report language.
Omit credentials, internal IDs, endpoints, technical paths and hashes.
Identify the exporting workstation. Production
keeps handwritten fields and shows only the latest verified personal review
matching the exact business summary, independent of export time and language.

Optional device certification applies to all four reports. Sign invisibly,
verify whole-file coverage and no-changes permission, then recheck authorization
and cancellation before atomic publication. Failure or cancellation preserves
the destination. [Permissions](configuration.md#local-accounts) · [Device certification](configuration.md#pdf-certification) · [Portable review](configuration.md#portable-history-review)

## Audit Trail

A separate append-only SQLite owner commits intent before changing accounts or
Batch information, publishing configuration, managing Models or writing PLC
registers. Record operation ID, actor, target and requested change. Recheck
session revision at admission and append the actual outcome. A possible send
without validated response is uncertain. Missing completion means unresolved.
Failed intent blocks the change. Failed confirmation leaves publication intact.

For changed Recipe JSON, MachineLayout, CameraSources and complete Communication
files, store proposed bytes and SHA-256 with the intent. Before comes only from
the source observed for that Save. Retain its bytes and hash even for readable
invalid files. Distinguish first publication from unavailable prior content.
Unchanged saves add no revision. Reads and external edits have no author.

Records verifies hashes and compares fields by recorded Recipe, camera, channel
and parameter identities. Show missing sources explicitly, After for success
and Requested otherwise. Use stored summaries where revisions are absent and
bounded summaries for configuration changes in PDFs. Audit evidence never expires.

**Batch review** is optional for Engineers and Administrators in Records →
Batches. Require a named Batch with settled Runs. Present the Production
summary including uncertainty and unavailable values. Reverify the current
personal account’s username and password without logging in. History rechecks
the displayed content at admission. Atomically record success, canonical
versioned summary, SHA-256, account ID, username, full name, time and meaning
“Batch inspection summary reviewed”. This grants no release authority. Match
Batch details by current content. Audit retains and exports each signed snapshot
through later Runs, account changes and History expiry.

**Integrity** starts with a random schema 5 store identity. Each SHA-256 link
in append order covers the previous digest and versioned, typed, length-prefixed
fields. Include every operation field, presence and full contents of revisions
or reviews, and each completion’s operation ID, time, outcome and detail. Commit
fact and head together. Verify chain, hashes and associations before serving
requests. Failure makes Audit unavailable. Later edits are checked at the next
verification. Signing and review lookups reverify after external commits. A
consistent rewrite or rollback can pass local checks. Independently retained
[checkpoints](configuration.md#offline-audit-verification) protect the covered prefix.

Authentication, actual Start/Stop, Batch and Recipe selection and statistics
clearing submit bounded best-effort observations. Show Audit loss. Exclude
credentials and failed login targets from review. Filter by explicit Batch
links and recorded actor ID and name. Navigation, reads and automatic PLC
traffic create no operations.

## Image archiving

Only a started Basler session archives original unannotated full-camera PNGs.
Keep pixels immutable until written or dropped. Match generation, CycleId,
CameraId, full FrameId and dimensions. Code in priority order is `1` for any
definite NG, `2` for technical ERROR, `0` for at least one OK with the rest OK
or confirmed EMPTY, `3` for six confirmed EMPTY. UNKNOWN cannot qualify as OK
or EMPTY.

Four-Cycle `save_ng` requests all four actual exposures of cameras with a
final-NG channel or a final-OK Mask Area exclusion. Other switches use camera
results. Share one PNG per Run/Cycle/camera. A bounded worker writes outside
inspection and PLC delivery. Show missing originals and capacity loss. Stop
and Close drain admitted writes.

Use local observation time and the individual code (`group` for otherwise
unclassified group originals) under the chosen root at
`YYYY-MM-DD/<CameraId>/<code>_HHmmssSSS_<CycleId>_<CameraId>_<RunId>.png`.
Flush and fsync a same-directory partial file. Suffix collisions, never overwrite.
Only published PNGs can link by absolute path to durable Runs. Links and Cycles
may arrive in either order. Link failure and History expiry leave PNGs intact.

## Display and Web

Qt and Web consume bounded latest observations independently of accounting and
terminal delivery. Pair timing, judgments and pixels by generation, Cycle,
full FrameId and dimensions. Invalidate on source or identity changes. Inspect
shows unannotated pixels. Unmatched retained or reference images stay neutral.

Single-Cycle groups show six indicators per camera. Four-Cycle tiles follow
reporting-owner progress in 2 × 2 exposure order. Only the eligible matching
fourth frame replaces each image. Clear missing cameras. New tiles may advance
while the previous eligible image retains its timing. Never infer membership
from consecutive IDs.

Web runs independently of Production. Power persists enablement before switching.
Saving settings alone never rebinds. Join the serial HTTP and publisher threads
before socket release or service replacement. Bind explicitly on a trusted LAN
for read-only unauthenticated access.

`/` serves the observer, `/api/snapshot` latest metadata, `/health` service state.
Use returned JPEG URLs binding publisher, image epoch, frame identity, revision
and geometry. Retain current and at most one compatible previous JPEG per camera.
Poll every 500 ms, fetch changes serially and recheck after decoding. Bound
freshness to six seconds using `X-Publication-Age-Ms` and monotonic request
start. Neutralize disconnected or expired judgments. Return 503 before first
snapshot, 410 for retired JPEGs, 404 for unknown cameras and 400 for malformed
queries.

## Runtime diagnostics

Add `--diagnostics standard` to a normal launch for lifecycle, failures,
reporting and persistence. `detailed` adds frame/inspection stages, member
IDs, counter reads and write/ACK timing. Omitting the option leaves logging off.
One bounded writer emits UTF-8 JSON Lines in `data/logs/`, rotating at 10 MiB
and retaining up to ten owned segments. Save incident segments before rotation.

Find the launch `session_id` and activation’s Run/generation, then follow the
Cycle, configured camera and frame sequence. For a group compare eligibility,
counter checks, bitmap ACK and commit ACK. Use monotonic times for durations
and UTC for event correlation. Camera timestamps have their own units. Check
`diagnostics.loss` and writer errors before interpreting gaps. Diagnostic logs
contain no pixels or credentials and cannot establish physical ejection.
