# Runtime architecture

## Execution and ownership

| Owner | Responsibility |
| --- | --- |
| Configuration | Validate, persist and resolve saved definitions. |
| Inference | Expose typed synchronous results. Only the ViMo adapter imports SmartMore or holds its objects. |
| Inspection | Associate frames with cycles and derive camera/channel evidence and judgments synchronously. |
| Runtime | Serialize collection and inference, bound queues and deliver terminal results. |
| Application | Own source connections, candidate preparation, Run activation, accounting, storage and shutdown. |
| Communication | Own protocol clients, reporting attribution and writes. |
| Qt and Web | Present observations from those owners. Localization supplies exact language identities and text. |

The domain, runtime and application layers are Qt-independent. One serial worker
constructs, uses and closes the native inference engine on its own thread. One
Basler owner accesses pypylon and owns the camera resources. Qt receives queued
completions. It never runs inference, hashes Model artifacts, waits on an
unfinished `Future.result()` or joins a live worker. Worker callbacks never
mutate widgets.

## Application and shutdown

Normal startup can open an UNCONFIGURED shell for setup. Configuration Save,
Production selection, candidate preparation and Start are separate operations.
Start freezes reporting and the initiating account, checks saved dependencies
before opening equipment, and warms a disposable session. Warm-up admits no
production Cycles, counts, reports or archive images. Only successful Start
promotes the candidate and admits frames. Failed activation preserves the prior
active identity and returns to READY only after safe cleanup. Recipes with
process overrides also require verified PLC application.
[Editing and persistence](configuration.md#editing-and-persistence) · [Process parameter application](communication.md#process-parameter-application)

Stop closes admission, settles admitted Cycles and rejects unclaimed work.
Claimed native calls finish naturally. A valid Basler connection survives Stop.
Stopping an unfinished automatic connection requests its cleanup. Source loss or
unsafe cleanup retains the failure and the original owner for explicit recovery.
Fault Reset requires the relevant runtime and preparation resources to be released.

Normal Close resolves unsaved changes, fences new commands and revokes the
session. Qt stays responsive while Application settles inspection and reporting,
disconnects sources, drains accepted storage work and joins the owners. Launcher
construction failure also cleans up resources already acquired. A timeout leaves
ownership with the worker. Close succeeds only after actual thread exit and safe
native cleanup. A failed Close leaves the fault visible and permits recovery.

## Inference

Input is a nonempty `uint8` array of shape `H × W × 3` in OpenCV **BGR** order.
File inputs use the stored raster, ignoring EXIF/TIFF orientation. Coordinates
start at its top left. Preserve pixels, Model thresholds and ROIs. Noncontiguous
input can be normalized without changing shape or channel order. All aliases
of a borrowed input must stay immutable until its task completes or cancels.

The adapter loads one segmentation module with `max_batch_size=1`. Implicit
selection requires a unique segmentation module. Preserve the exported
thresholds, ROI and mask operations. Require mask and region output with
area, side lengths, rectangles and contours. Score maps stay disabled.
Managed loads verify SHA-256
before and after native initialization, load the managed artifact in place and
use its adjacent SDK cache. Linked paths and adjacent `vimo_params.json` overlays
are rejected. Explicit-path engineering loads stage the Model separately under
`outputs/vimo_cache/<sha256>/`. Prepare TensorRT cache uses the managed loading
path on its own serial worker and excludes Start until cleanup and worker exit.
Cache file presence alone cannot establish readiness.

Results own their read-only mask and typed regions after subsequent calls and
cleanup. Only a final singleton mask dimension `(H,W,1)` may be squeezed.
Preserve mask IDs and coordinates. `label_map` maps labels to mask IDs,
`regions_per_label` counts regions, and `has_defects` reports whether the SDK
returned any regions. Inspection decides product acceptance.

## Cycles and sources

Every admitted Cycle receives one terminal result or explicit runtime exception.
The collector uses CycleId, CameraId and complete FrameId, delivering results in
configured order. It rejects duplicate, unknown and late frames. Frame
admission neither returns pixel ownership nor guarantees completed inspection.
Commands, backlogs, results and pixel storage are bounded. Overload and loss
are observable. Deadlines use the host monotonic clock.

**Folder Replay.** Cameras have independent deterministic file cursors. Loop
preloads a reusable immutable dataset before engine creation when memory
telemetry and the reserve permit it. Otherwise replay falls back visibly to
on-demand decoding. Non-loop and explicit fixed inputs decode on demand. Stop
preserves a reusable cache and Close releases it. Pause finishes a claimed group,
Step produces one formal result and Resume continues the Run. Full-group
collection has a 30-second composition deadline. An incomplete group does not
run the full-cycle algorithms.

**Basler.** Connect explicitly in Cameras or let Start connect the saved serials.
Start may reuse a matching armed connection. It validates ROIs against actual
dimensions and warms the engine with black BGR inputs twice per distinct shape.
Bind at an idle, complete capture boundary before external triggering. Production
is passive and never commands W10.7. Connected idle cameras retrieve and release
frames. A requested idle preview uses the existing connection without admitting
a production Cycle.

Start and manual Connect identify affected CameraIds from the saved serial
mapping used for that attempt. Status details give the observed discovery,
control-access or initialization failure, configured serials and recovery
steps. Disconnect retains the feedback until a connection reaches ARMED.

Connection-lifetime ImageNumber ordinals determine membership. Consecutive
BlockID and ImageNumber are checked per serial. A new ordinal before the
previous capture group completes, an observed gap or ambiguous metadata stops
the source. These observations cannot detect a trigger missed by every camera.
Copy pixels before releasing the SDK buffer. Each admitted frame enters serial
inspection immediately. At 100 ms from first valid admission, keep completed
cameras, report missing or unfinished ones conservatively and discard late
results. The Basler player exposes Start, Stop and applicable Fault Reset.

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

A Batch is identified on this IPC by its trimmed, nonempty, case-sensitive label
and stable UUID. In READY, selecting a previous label resumes its Batch and
totals, even after End. End records an event and clears selection. Batch information
(product, specification and notes) and selection commit together outside a Run.
Startup restores the selected Batch and waits for explicit Start. A Recipe
change preserves totals.

Each successful Start has a distinct Run, including a zero-Cycle Run. A named
Batch requires durable Run admission before RUNNING. Unbatched Basler inspection
can continue with a visible warning when recording fails. Its records never
accrue to a later Batch. Unbatched Folder Replay records Cycles without opening
a durable Run. Stop records the end after cleanup. On recovery, an abandoned
open Run is marked interrupted and uncertain.

A durable Run commits the Start Account and an immutable configuration manifest
together. It captures saved Recipe, layout and sources, effective values and
process catalog, verified Model ID/hash and frozen reporting selection. Exact
confirmed Audit revisions may be linked by identity, bytes and digest. A
missing match stays explicit. Later changes never rewrite a Run’s evidence.
Full manifest review verifies content hashes and requires Engineer access.

One SQLite owner handles bounded reads, writes and retention. One Cycle record
captures camera/slot/channel identities, business and technical results,
findings, measured areas and reasons. Eligible groups store the actual one or
four member CycleIds in slot order and join by Run/Cycle in either arrival order.
Deduplicate group facts and update Run and named Batch summaries together.
Group totals count each channel position once. Per-Cycle, disabled-reporting
and Folder counts measure occurrences. Stop, failed Start and draft reporting
edits retain the effective counting basis. Confirmed Clear Statistics in READY
without a named Batch clears in-memory counters and indications only.

Cycle, group, archive-link and alarm detail expire incrementally after 30 days.
Batch/Run identities, summaries, configuration and classification coverage survive
detail expiry. Preserve incomplete, interrupted, expired and unavailable evidence.
Infer no missing Run total from a Batch balance. Storage failures and queue loss
stay visible without changing inspection results. Image bytes live outside SQLite.

Records filters by exact Batch association and local calendar dates. The end
date includes its entire local day. Cycles use completion time, NG uses group
observation, Audit uses operation time and Alarms use observation time.
Browsing Records leaves Production selection alone.

- **Cycles** shows the stored camera/channel matrix, independent technical errors
  and reasons. Open Image follows the selected camera’s recorded link and shows
  stored findings only on matching geometry.
- **NG** uses four distinct stored members and the frozen Run layout to show a
  channel’s four exposures in slot order. NG lists final rejections. Filtered
  lists final-OK channels with a recorded Mask Area exclusion. Missing photos
  leave gaps. Label sorting uses the largest recorded area for that label across
  the four exposures, smallest first.
- **Alarms** retains observed state changes, signal labels and definition
  provenance, source/address and available Batch association. Software
  FAULT and Reset have their own source. A communication gap leaves the last
  observation stale. [Status service](communication.md#plc-status-service-and-alarm-monitoring)

### Manual reports

Production and Defect PDFs are manual exports of the whole persisted Batch,
including its Runs. Select a Batch in Batches or a rejected capsule with a
stored Batch association in NG. Filtered final-OK rows cannot start an export.
Cycles and portable Records are review-only.

In Records → Batches, Engineers and Administrators can review a named Batch once all its Runs have settled. The dialog presents the Production summary, including uncertain counts and unavailable values. Signing means “Batch inspection summary reviewed”. Production, configuration and ordinary export remain independent of review.
Inspected is OK + NG, excluding EMPTY. Pass Rate is OK / Inspected and is
unavailable for a zero denominator. Defect classification requires evidence
from every member of the attributed group (one or four). A final-NG position
counts once per distinct effective ViMo or Length/Color category and may count
in several categories. Missing coverage stays unavailable.
Audit and Alarm PDFs use the selected date, Batch and historical account or alarm
category, independent of pagination.

Export captures scope, language and session before the Save dialog. `zh`
produces Simplified Chinese, other locales produce English. A cancellable
worker uses dated owner snapshots and rechecks authorization before atomic
publication. Audit and History each freeze their own evidence independently.
Cancellation or failure preserves the destination. Customer PDFs
omit credentials, internal IDs, endpoints, technical paths and hashes. The
workstation label identifies the exporting installation. A report reference or
paper signature field supplies no electronic approval. A Production PDF includes the latest verified electronic review matching its exact business content alongside the handwritten fields.
[Permissions](configuration.md#local-accounts) · [Portable review](configuration.md#portable-history-review)

All four reports can carry an invisible device certification signature. The export
worker signs the rendered PDF, verifies the complete file and its no-changes
permission, then rechecks session and cancellation before atomic publication.
Signing or timestamp failure preserves the destination. The device certificate
identifies the exporting workstation. Personal Batch review retains its own
signer, meaning and time. [Provisioning and offline verification](configuration.md#pdf-certification)

## Audit Trail

A separate append-only SQLite owner records protected changes. Before mutating
accounts or Batch information, publishing configuration, managing Models or
writing PLC registers, commit intent with actor, target, requested change and
operation ID. Recheck session revision at admission and append the actual
outcome. A possible send with no validated response is uncertain. An intent
without a completion is unresolved. Preserve both distinctions.

For changed Recipe JSON, MachineLayout, CameraSources and the complete
Communication file, the intent transaction stores the proposed bytes and SHA-256
alongside the source observed for that Save. It retains the source bytes and
SHA-256 when readable, including an invalid file supplied for repair. First
publication and an unavailable prior configuration have distinct states. An
unchanged definition creates no revision. If intent fails, publication stops.
If confirmation fails after publication, retain the file and unresolved intent.
External edits and reads receive no author attribution.

Records verifies the stored hashes and compares the selected operation's
configuration fields, using recorded Recipe, camera, channel and parameter
identities. Success shows After. Other outcomes show Requested. A missing or
unreadable source is identified beside the available values. Operations without
a configuration revision use their recorded summary. Audit PDFs use the bounded
summary fields for configuration changes. Revisions and Audit records have no automatic expiry.

Each electronic review verifies the current personal account’s username and password without signing in. History rechecks the displayed summary at admission. Audit atomically records the canonical versioned summary, its SHA-256, the account ID, username, full name, time and fixed review meaning with its successful operation. Batch details match the current content. Audit retains every signed snapshot after later Runs, account edits or detail expiry and can export its business fields.

Each schema 5 store has a random identity. Its SHA-256 chain starts with that
identity and orders facts by append sequence. An intent covers every operation
field and the presence and full contents of its configuration revision or signed Batch review. A
completion adds its operation ID, time, outcome and detail. Each link includes
the previous digest and uses versioned, typed, length-prefixed fields. The owner
commits each fact and the chain head in one SQLite transaction. On open it
verifies the full chain, revision hashes and associations before serving requests.
A failed check uses the existing Audit-unavailable behavior.

An independently retained checkpoint anchors a verified prefix. A consistent
rollback or rewrite can pass local verification alone. Changes made while the
store is open are checked by the next full verification. Signing and review lookups also reverify after an external database commit.
[Offline verification](configuration.md#offline-audit-verification)

Authentication, actual Start/Stop, Batch selection, statistics clearing and Recipe
selection submit bounded best-effort observations. Audit loss stays visible.
Keep credentials and unsuccessful login targets out of review. Batch-scoped
review uses recorded identities and explicit associations. Historical actor
selection uses recorded account identity and name. Ordinary navigation, reads
and automatic PLC traffic generate no operation entries.

## Image archiving

Only a successfully started Basler session archives original, unannotated
full-camera PNGs. Retain immutable pixels through write or drop. Match generation,
CycleId, CameraId, complete FrameId and dimensions before using a result.
The camera code is `1` for any definite NG, then `2` for technical ERROR, `0`
for at least one OK with the rest OK or confirmed EMPTY, or `3` for six
confirmed EMPTY. UNKNOWN cannot qualify as OK or EMPTY.

In four-Cycle mode `save_ng` requests all four actual exposures of a camera with
a final-NG channel or a final-OK channel with a recorded Mask Area exclusion.
Other switches use the individual camera result. Overlapping requests share one
PNG per Run/Cycle/camera. Missing originals or capacity loss stay observable.
The bounded archive worker encodes and publishes outside inspection and PLC
delivery. Stop and Close drain admitted writes.

The filename under the chosen root is
`YYYY-MM-DD/<CameraId>/<code>_HHmmssSSS_<CycleId>_<CameraId>_<RunId>.png`.
It uses local observation time and the individual camera code, or `group` if the
group qualifies an otherwise unclassified original. Flush and fsync a
same-directory partial file and publish without overwriting existing images.
Retain collision suffixes. Only successful publication can supply an absolute
History link for a durable Run. Either the link or Cycle can arrive first.
Failure to record a link leaves the PNG intact. History expiry never deletes it.

## Display and Web

Qt and Web consume bounded latest observations. Accounting and terminal delivery
proceed independently of display speed. Bind frame-specific timing, channel
judgments and images to the same generation, Cycle, full FrameId and dimensions.
A changed source or incompatible identity invalidates the pair. Inspect shows
unannotated pixels. Retained/reference images without matching results have
neutral indicators.

Single-Cycle groups show the matching image and six ordinary indicators per
camera. In four-Cycle mode the reporting owner supplies progress for the 2 × 2
channel tiles in exposure order and an eligible fourth-frame identity. Only
that frame can replace the camera image. Clear a camera missing its matching
fourth frame. The next group can advance the tiles while the prior eligible
image retains its own timing. No viewer assembles groups from consecutive IDs.

The optional Web service runs independently of Production. Power persists
enablement before starting or stopping. Saving network settings alone does not
rebind the listener. The control owner joins the serial HTTP and publisher
threads before releasing the socket or replacing the service. HTTP is read-only
and unauthenticated on an explicitly bound trusted interface.

`/` serves the observer, `/api/snapshot` serves latest metadata and `/health`
reports service state. Fetch only the returned camera JPEG URL. It binds the
publisher, image epoch, frame identity, revision and geometry. The server keeps
the current and at most one compatible previous JPEG per camera. The browser
polls at 500 ms, fetches changed images serially and checks freshness again
after decoding. `X-Publication-Age-Ms` and the monotonic request start bound
freshness to six seconds. Expired or disconnected observations neutralize
judgments. Snapshot returns 503 before first publication. Retired JPEGs return
410, unknown cameras 404 and malformed queries 400.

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
