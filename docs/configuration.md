# Local configuration

## Files and paths

Paths below are relative to the normal launcher’s `data/` directory. [Launch roots](../README.md#launch)

| Path | Contents |
| --- | --- |
| `app.json` | Optional last-applied Recipe ID and UI language |
| `machine.tsv`, `camera_sources.json` | Equipment geometry and independent source assignments |
| `recipes/<recipe_id>.json` | Product Recipe and its direct Model reference |
| `models/<model_id>/model.json`, `model.vimosln` | Managed Model metadata and artifact in the same directory |
| `process_parameters.json`, `alarm_definitions.json` | Optional device-specific process catalog and alarm definitions |
| `communication.json` | Reporting, Diagnostics, Web and Status preferences |
| `security.sqlite3`, `security.lock` | Local accounts and the exclusive application/maintenance lease |
| `history.sqlite3`, `audit.sqlite3` | Separate History and Audit stores |
| `logs/` | Opt-in [runtime diagnostics](architecture.md#runtime-diagnostics) |

The configuration JSON objects are versionless. Reject duplicate or unknown
keys, invalid types/ranges and obsolete envelopes. Integer fields exclude
booleans and floats. Loading or browsing never repairs a definition. Explicit
Save flushes and fsyncs a same-directory temporary file before atomic publication.
A failed replacement preserves the previous file. A first publication of a new
Recipe must not overwrite an existing identity.

Recipe, Cameras and Connections recheck the observed source immediately before
publication. A detected change stops that file's Save and requires reload.
Connections can still repair an invalid or unreadable file through explicit Save.

`app.json` accepts `last_applied_recipe_id` (nonempty text or null) and
`language`. Missing preferences default to no selection and `zh`. An unsupported
language gives a visible in-memory Chinese fallback and blocks preference writes
pending repair. Only explicit language changes and successful Production
candidate installation update preferences. The 71 supported Qt language codes
are exact, including regional and script variants. Optional text falls back to
English. Authored coverage and its specific exceptions are tested. Preserve
stored user names, labels, codes and paths. [Language registry](../src/capsule_vision/localization/languages.py) · [Catalog coverage](../tests/unit/test_localization.py)

## PDF certification

IT can enable unattended signing for Production, Defect, Audit and Alarm PDFs
in `%ProgramData%\Capsule Vision Inspection\pdf-signing.json`. A missing file
or `{"enabled":false}` selects ordinary export. The application reads this
machine policy on each export. Give the runtime account read access and
restrict writes to the provisioning administrator.

```json
{"enabled":true,"device_uri":"urn:example:inspection:station-07","trust_anchor":"report-root.cer"}
```

Provision a non-exportable CNG RSA key of at least 2048 bits. Give the runtime
account silent access for SHA-256 signing with PKCS #1 v1.5. Install its leaf in
`Cert:\LocalMachine\My` and any issuing intermediates in
`Cert:\LocalMachine\CA`. Put the public CA trust anchor beside the policy in
DER or PEM format. The leaf needs the exact stable device URI in its Subject
Alternative Name, digitalSignature key usage and the document-signing EKU
`1.3.6.1.5.5.7.3.36`. Use certificate identity fields suitable for disclosure
to report recipients. [Document-signing EKU](https://www.rfc-editor.org/rfc/rfc9336.html)

IT's [offline provisioning procedure](report-certificate-provisioning.md) covers
CA custody, workstation enrollment, revocation and recovery.

To renew, install a certificate for the same URI under the configured CA with a
later validity start and give the runtime account access to its key. The newest
currently eligible certificate wins. A tie or an inaccessible selected key
fails the export. The Records status warns when the earliest certificate expiry
in a verified path is within 180 days. Its details include the UTC expiry date.

Default PAdES B-B certification works offline. For PAdES B-T, add
`"timestamp":{"url":"https://tsa.example/timestamp","trust_anchor":"tsa-root.cer"}`
to the policy and provision that public CA alongside it. The configured RFC 3161
service must return a signed timestamp with its signer and any required
intermediates. Each exchange has a five-second timeout and a 1 MiB response
limit. Failure preserves the prior PDF.

### Trust on Windows verification workstations

Obtain the public root CA file from IT and its SHA-256 fingerprint through an
independent trusted channel. The fingerprint covers the certificate's DER bytes
for both DER and PEM files. Copy the [standalone script](../scripts/Install-ReportTrust.ps1)
and CA to the workstation. Preview in PowerShell, then run the same command
without `-WhatIf` to install.

```powershell
$fingerprint = Read-Host 'Expected SHA-256 from IT'
.\Install-ReportTrust.ps1 -CertificatePath .\report-root.cer -ExpectedSha256 $fingerprint -Scope CurrentUser -WhatIf
```

Choose `LocalMachine` in an elevated shell for all users. Other applications
using the selected Windows Root store can also trust this CA. A second preview
confirms its presence, including trust inherited from the machine. Provision a
separate TSA root the same way when required for B-T.

Add `-ConfigureAcrobat` only if IT intends Acrobat/Reader to trust **all Windows
roots for ordinary signatures and certified PDFs**. This sets the invoking
user's `iMSStoreTrusted` DWORD to `0x62` for detected desktop installations,
even with `-Scope LocalMachine`. Close Acrobat before applying. Keep the
reported previous value and registry path. The script skips locked preferences
and reports missing or unsupported installations. For trust limited to a chosen
CA in Acrobat, import it under **Preferences → Signatures → Identities & Trusted
Certificates → More → Trusted Certificates** and enable trust for signatures
and certified documents. [Adobe Windows trust settings](https://www.adobe.com/devnet-docs/acrobatetk/tools/PrefRef/Windows/Security.html) · [Adobe certificate trust](https://helpx.adobe.com/uk/acrobat/desktop/e-sign-documents/manage-digital-signatures/set-certificate-trust.html)

Reopen the PDF offline and choose **Signatures → Validate All Signatures**.
Inspect the certified device, chain and document changes in **Signature
Properties**. B-B records workstation time. A verified B-T token supplies TSA
time. Offline verification without current revocation evidence leaves current
revocation status unknown.

To undo an installation reported as **Added**, open `certmgr.msc` for CurrentUser
or elevated `certlm.msc` for LocalMachine. Under **Trusted Root Certification
Authorities → Certificates**, match the reported Windows thumbprint and remove
that certificate from its original scope. If the script changed Acrobat, close
it and restore the previous DWORD at the reported HKCU path using Registry
Editor. Delete only `iMSStoreTrusted` when its previous value was absent.

## MachineLayout

`machine.tsv` is UTF-8, with or without BOM. Use literal tabs and exactly the
following header. This example shows the first data row only.

```text
channel	x	y	width	height
1	0	0	176	960
```

Supply exactly 30 or 36 unique channels, contiguous from 1, using unsigned ASCII
decimal integers. Width and height are positive. Read by ChannelId and save in
ascending order. Six consecutive channels belong to each camera. For channel
`c` the camera is `CAM((c - 1) // 6 + 1)` and the zero-based slot is
`(c - 1) % 6`. A saved layout is the sole geometry authority. ROIs can overlap.
Coordinates use the original raster and are checked against known image or
connected camera dimensions without clamping.

Cameras can initialize missing geometry from observed dimensions by splitting
the full width at `floor(i * width / 6)`. A reference change or editor entry
never reinitializes saved ROIs. CAM1–CAM5 are required. While stopped and
disconnected, removing or restoring CAM6 edits the draft. On a saved machine,
adding CAM6 copies CAM5’s six draft rectangles with new channel IDs and empty
sources. Validate against CAM6’s dimensions before use. Before first layout Save,
a canonical five- or six-camera source set can supply the count alone.

## CameraSources

`camera_sources.json` uses camera IDs at the root. A sparse file, including
`{}`, is a valid incomplete definition. For example:

```json
{
  "CAM1": {"folder": "../images/cam1", "basler_serial": "12345678"},
  "CAM2": {"folder": "E:/Inspection/CAM2"}
}
```

- `mode` is `folder` (default) or `basler`. `loop` defaults to true. `target_fps`
  defaults to 8.0 and accepts a finite positive number. The editor accepts new
  integer values 1–10 and preserves other valid saved rates until explicitly edited.
- Entries `CAM1` through `CAM6` accept `folder` and `basler_serial`, both empty
  by default. Relative folders resolve against the JSON’s parent. Absolute and
  external paths are supported. Serials are empty or ASCII digit strings.
  Switching modes preserves both fields.
- Start requires usable inputs for the configured layout. Basler requires one
  distinct nonempty serial per configured camera, in layout order. Discovery
  never assigns by enumeration order. Disconnect before changing the mapping.
  An unavailable Folder can remain a preparation warning and still block Start.
- Folder Replay, Cameras references and Recipe tuning order ASCII digit runs
  numerically, other text case-insensitively, with original spelling breaking
  ties. Importing a reference image or freezing a matching display frame is
  temporary. Idle Basler preview uses the existing camera connection. Explicit
  ordered engineering inputs to `application.composition.compose` retain their
  captured mapping independently of the source file.

## Model identity and storage

A Model ID is its immediate directory name. `model.json` requires exactly
`display_name`, `expected_sha256` (64 hex digits) and `module_id`. The artifact is
`model.vimosln` and the SDK cache is `vimo_trt_cache/` beside it. Normal startup
resolves only managed Models. Root `models/` and arbitrary Model paths remain
available to explicit engineering workflows. [Engine ownership](architecture.md#inference)

Model and Recipe IDs are exact, safe Windows filename components, independent
of display names. Reject path traversal, reserved names, linked metadata and
ambiguous casefold collisions. Discovery reads only immediate Model directories
or Recipe JSON files. Missing directories are empty. Report invalid entries
without blocking unrelated valid ones.

Model import verifies a staged copy and requires a module choice for multiple
segmentation modules. New IDs use a SHA-256 prefix, extended on collision.
Duplicate artifacts are refused. Rename changes only the display name. Delete
requires a confirmed, unreferenced managed directory and released native owners.
An unreadable or ambiguous Recipe reference blocks deletion. The selected source
artifact and shared images remain outside managed deletion.

## Recipe

The JSON filename stem is the Recipe ID. `{"display_name":"Sample"}` is a valid
saved definition. Only `display_name` is required. Optional `model_id` selects an
exact managed Model and `product_code` is text. There is no implicit Model.
An incomplete Recipe can be saved and edited. Preparation requires resolvable
dependencies, valid Model metadata and a matching artifact digest.

| Optional section | Fields and omitted defaults |
| --- | --- |
| `defaults.vimo` | `enabled: true`, `required: true`, `disabled_labels: []`. For these three fields null also selects the default. `minimum_areas` maps exact labels to nonnegative integer pixel areas. Missing or zero adds no filter. |
| `capsule.size` | `enabled: false`, `target_length: 1` (positive integer pixels), `length_tolerance: 0` (nonnegative integer pixels). |
| `capsule.color` | `enabled: false`, `target_hue: 0` (0–179), `hue_tolerance: 0` (0–90, circular distance). |
| `process_parameters` | Flat object mapping catalog IDs to explicit integer overrides. An omitted ID leaves the equipment value alone. |
| `image_archive` | `root_directory: ""` and independent booleans `save_ok`, `save_ng`, `save_error`, `save_empty`, all false. A nonempty root must be absolute and is required for any enabled switch. Save validates its syntax without creating it. |

Policies apply to all channels. Occupancy is always on. Camera/channel overrides
and obsolete Size width/height fields are rejected. Save omits defaults and
preserves hidden settings, disabled checks’ nondefault values and saved label
exclusions or minima absent from the current Model catalog. Tuning measures
the frozen Folder, matching Basler display frame or explicitly imported image.
Sampling Length uses the rounded median of valid views. Sampling changes the
draft only. [Inspection and results](architecture.md#inspection-and-results) · [Image archiving](architecture.md#image-archiving)

### Process parameters

An absent `process_parameters.json` selects the built-in DINT catalog.
An invalid file requires correction. The optional top-level sections are
`overrides`, `groups` and `parameters`. A built-in override specifies its `id`
and can change `address`, `minimum`, `maximum` or `labels`. Extensions require
all six fields shown below. New groups and parameters require a nonempty `en`
label and may include other supported languages.

```json
{
  "overrides": [{"id":"running_speed","maximum":120}],
  "groups": {"feeder":{"en":"Feeder"}},
  "parameters": [
    {"id":"feeder_speed","group":"feeder","labels":{"en":"Feed speed"},"address":180,"minimum":0,"maximum":100}
  ]
}
```

IDs match `[a-z][a-z0-9_]{0,63}`. A parameter occupies two consecutive DM
words, starting at 0–65534. Reject overlaps, duplicate IDs, reversed or
out-of-DINT ranges and catalogs over 64 KiB. A changed catalog requires reload
before Save, Duplicate or preparation. Preview and application also enforce the
live FINS DM range. [PLC preview and application](communication.md#process-parameter-preview)

| Built-in parameter | Starting DM word | Value range |
| --- | --- | --- |
| `running_speed`, `rotation_speed` | D102, D108 | 0–150, 0–600 respectively |
| `photo_phase`, `reject_phase` | D114, D122 | 0–36000 |
| `reject_compensation` | D124 | 0–1000 |
| `lift_valve_*`, `drop_valve_*`, `extend_valve_*` | First pair at D130, D138, D146 respectively | In each group, `open_phase` and `close_phase` are at +0 and +2 (0–36000). `open_compensation` and `close_compensation` are at +4 and +6 (0–1000). |

## Editing and persistence

1. **Save** publishes a definition. New/Duplicate creates a separate identity,
   and Rename preserves it. The editor and Production selections are independent.
   Cameras validates pending ROI coordinates before either file write. Layout
   and sources publish independently. Incomplete geometry can stay in the draft
   while sources are saved. Report each file’s outcome, including partial
   success. Confirmed Discard reloads the actual files, replacing drafts only
   after successful validation.
2. **Select in Inspect** prepares the saved Recipe, catalog, verified Model,
   MachineLayout and sources off the GUI thread. A material change to the
   selected Recipe or saved Vision dependencies invalidates Start until explicit
   reselection. An unchanged or unrelated Save leaves eligibility intact.
   Missing, invalid or changed dependencies cannot select an older candidate
   implicitly. Delete protects selected candidate, active and persisted applied
   references.
3. **Start** rechecks saved Recipe, catalog and Vision definitions before camera
   connection or engine construction. Runs use their captured definitions.
   Failed preparation or activation preserves prior active evidence. Only
   successful candidate installation updates the last-applied ID. Startup may
   restore that ID as a stopped candidate. Process overrides require authorized
   reselection and PLC verification. [Lifecycle](architecture.md#application-and-shutdown)

## Communication preferences

`communication.json` requires flat `reporting` and `diagnostic` objects.
`status` and `web` are optional. These are the first-use defaults as saved.
An absent file leaves all services disabled without creating a file.

```json
{
  "reporting": {"enabled": false, "mode": "four_cycle", "protocol": "fins_tcp"},
  "diagnostic": {"protocol": "fins_tcp"}
}
```

| Section | Supported fields and constraints |
| --- | --- |
| Reporting and Diagnostics endpoints | `protocol` is `fins_udp`, `fins_tcp` or `modbus_tcp`. `host` is numeric unicast IPv4 (default `127.0.0.1`), `port` 1–65535 (9600 for FINS, 502 for Modbus), `timeout` 0.05–30 seconds (default 1). |
| FINS/UDP only | Optional `destination` and `source` objects with `network` (0–127), `node` (1–254), `unit` (0–255). Defaults are 0/2/0 and 0/1/0 respectively. FINS/TCP negotiates nodes. |
| Modbus only | `unit_id` is 0–255, default 255. |
| `reporting` | Requires boolean `enabled` and explicit `mode`. `per_cycle` permits any supported protocol. FINS `base_address` defaults to 49, range 0–508. Enabled Modbus requires an explicit base 0–65532. `single_cycle` and `four_cycle` require FINS/TCP and base 49 or 149 even when disabled. |
| `status` | FINS/TCP only. Same endpoint defaults, timeout at most one second. `enabled` defaults to false. `word_address` (alarm) defaults to 18, `heartbeat_address` to 46, `fault_address` to 47 and `running_address` to 16. A **present** Status object must explicitly include `fault_address`. Each address is a WR word, 0–511. |
| `web` | `enabled` defaults to false, `host` to `127.0.0.1` and `port` to 8765. Use loopback or a specific local unicast IPv4. The service checks assignment when binding. |

The two Status outputs and alarm input must be distinct. Running may share the
alarm input but neither output. On the same FINS host/port, Running must avoid
the reporting window even when services are disabled. With both services enabled
the remaining Status addresses must also avoid it. The check covers the maximum
bitmap window and, for group modes, its preceding counter.

Explicit Save validates the whole draft and publishes it atomically. Reporting
changes take effect at the next Start. Saving independent settings during a Run
requires unchanged reporting. Status applies on Save. Diagnostics uses the
verified saved endpoint. Web activation uses its saved settings. Invalid files
remain on disk. A Status-only validation failure at startup can disable Status
while valid sections load. Unauthorized or unsaved edits never redirect I/O.
[Communication](communication.md)

### Alarm definitions

`alarm_definitions.json` replaces the bundled signals as a whole. Only absence
selects the bundled template. Supply `version` and 1–16 `signals` with unique
`id` and `bit` (0–15), a `category` (`equipment`, `interlock`, `startup` or
`software`), and required `zh` and `en` labels. `active_high` defaults to true.
Optional `translations` uses exact language codes, with English fallback.
IDs match `[a-z][a-z0-9_-]{0,63}`. Labels are 1–128 printable characters and the
file limit is 32 KiB. Activation freezes a validated definition and digest.
Disable and re-enable the monitor, or restart it, to load an edited file.
[Bundled signal definitions](../src/capsule_vision/configuration/alarm_definitions.json)

## Local accounts

Normal entry starts as Guest. First Administrator setup is available for an absent
or valid empty account store. The first Administrator chooses their own password.
Preserve an inaccessible, corrupt or unsupported store for explicit recovery.
`security.lock` is held until the identity worker
actually exits. Its presence alone does not indicate ownership.

| Minimum role | Normal application permissions |
| --- | --- |
| Guest | Browse workspaces, saved definitions, Batch/NG/Cycle records and current alarm status. Stop and Close. |
| Operator | Select or prepare a saved Recipe, manage Batch selection/information and unbatched statistics, Start, Reset Fault, control Folder playback, connect/disconnect and request idle Basler preview. Review alarm history and export Production, Defect and Alarm PDFs. |
| Engineer | Edit/save Recipes, geometry, sources and Communication. Manage Models and prepare caches, enumerate devices and tune measurements. Operate Diagnostics, PLC preview and Web. Review Run configuration and Audit revisions, review/export Audit records, and electronically sign named Batch inspection summaries. |
| Administrator | Manage accounts and authorize one eligible Operator for startup auto-login. |

Authorization combines role, lifecycle and current session revision at command
admission. A failed or cancelled switch preserves the valid session. A later
login, logout, current-account change or Close invalidates stale requests.
Already admitted Runs keep their owner and Start Account. New authentication
commits Last Login before publishing the session. Runtime account-store failure
returns to Guest.

Account schema 5 adds optional Full name (up to 128 printable characters) to schema 4 in one transaction, preserving credentials and login metadata. Accounts use immutable UUIDs and usernames (1–64 printable
characters, no edge whitespace, unique under Unicode casefold). Passwords are
1–1024 UTF-8 bytes. PBKDF2-HMAC-SHA256 v1 uses a 16-byte salt and 32-byte
digest. New verifiers use 600,000 iterations and stored verifiers accept
100,000–2,000,000. Passwords never enter logs. Weak passwords
require explicit confirmation. Administrator-created accounts and administrative
or offline resets use temporary credentials that require rotation before normal
privileges. Creating or promoting an Administrator requires confirmation.
Existing Administrators are protected
from administrative resets, role changes and disabling. Self-change verifies the
current password. Administrators can edit other non-Administrator names in Manage Users. Each account can edit its own Full name from the account menu with its current password. Full name is required only for electronic signing.

Auto-login is an explicit authorization for one enabled, password-rotated
Operator. It is checked once at normal startup. Disablement, role change or an
administrative password reset revokes it. Logout ends the session. Shared
Operator access relies on trust in the local Windows installation.

For offline setup or recovery, close the application and point the maintenance
tool at its installation root. Run the installed `capsule-vision-accounts`
directly, or through `uv` in a development checkout. The GUI defaults to the
working directory and Chinese. The independent CLI prompts for secrets. Recovery
preserves an existing Administrator’s ID and role, enables the account and
sets a temporary password. Both tools take the same exclusive lease.

```powershell
uv run --no-sync capsule-vision-accounts --entry-directory '<entry-directory>' --language en
uv run --no-sync python -m capsule_vision.application.account_maintenance --entry-directory '<entry-directory>' initialize-admin '<username>'
uv run --no-sync python -m capsule_vision.application.account_maintenance --entry-directory '<entry-directory>' recover-admin '<username>'
```

## History storage

Normal History uses SQLite schema 4 with its own writer and may have WAL/SHM
sidecars. The separate Audit store accepts schema 5 only. A fresh Audit path
with no retained SQLite sidecars starts a new store identity. An obsolete schema,
an existing empty file or a failed integrity check makes Audit unavailable and
requires explicit recovery.
Keep the original files when rebuilding a test installation.
[History retention and reports](architecture.md#production-history) · [Audit evidence](architecture.md#audit-trail)

### Offline Audit verification

Close the application and use the existing Audit file or a complete, closed
copy. Keep any accompanying SQLite journals with it. The verifier reads the
source without changing it. When a journal holds data, SQLite interprets it on
a temporary copy. These PowerShell examples verify the whole store, write its
verified head to a new file, and check a later store
against that checkpoint.

```powershell
uv run --no-sync python -m capsule_vision.audit_verify data/audit.sqlite3
uv run --no-sync python -m capsule_vision.audit_verify data/audit.sqlite3 --checkpoint-out E:/Audit/checkpoint-001.txt
uv run --no-sync python -m capsule_vision.audit_verify data/audit.sqlite3 --against E:/Audit/checkpoint-001.txt
```

Retain the checkpoint independently of the workstation. Verification checks its
store identity, sequence and digest, then verifies all later entries. To advance
an anchor, combine `--against` with `--checkpoint-out` and a new filename.
Failure returns a nonzero exit code and preserves existing checkpoints.

### Portable History review

Pass `--history DIRECTORY` to either normal entry to open a read-only viewer.
Use a complete, closed copy of `history.sqlite3` at the package root, with no
`-wal`, `-shm` or `-journal` sidecars. Keep the copy stationary during review.
The viewer checks schema and SQLite integrity, reads only the supplied package
and shows its retained Batches, NG, Cycles and Alarms, including older detail.
Access follows file permissions. There is no sign-in, Audit, export, diagnostics
logging or Production control. Language changes stay local to the window.

Place copied PNGs beneath the package root with their exact
`YYYY-MM-DD/<CameraId>/<filename>.png` suffix, including collision suffixes.
The viewer resolves that suffix from the stored archive link regardless of the
original drive. The live application opens the original linked path, including
external directories. An unlinked, missing or invalid file leaves that exposure
unavailable. Neither mode searches for a substitute. [Launch example](../README.md#launch)
