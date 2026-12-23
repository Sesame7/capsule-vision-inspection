# Local configuration

## Files and paths

Under the launcher's [`data/` directory](../README.md#launch) use these paths.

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

Use versionless JSON objects. Reject duplicate or unknown keys, obsolete
envelopes and invalid types or ranges. Integer fields exclude booleans and
floats. Loading never repairs files. Save flushes and fsyncs a temporary file
in the same directory before atomic publication. Failure preserves the old
file. Recipe creation must never overwrite an existing identity.

Recipe, Cameras and Connections recheck each observed source at publication.
Reload after an intervening edit. Explicit Connections Save can repair invalid
or unreadable files. [Audit evidence](architecture.md#audit-trail)

`app.json` accepts `last_applied_recipe_id` (nonempty text or null) and `language`.
Defaults are no selection and `zh`. Only explicit language changes and successful
Production candidate installation update preferences. An unsupported language
shows a Chinese fallback and blocks preference writes pending repair. Match all
71 [language codes](../src/capsule_vision/localization/languages.py) exactly,
including region and script. Optional text falls back to English. Preserve user
names, labels, codes and paths. [Coverage](../tests/unit/test_localization.py)

### Language support

The [language lists](../src/capsule_vision/localization/languages.py) set
maintenance priorities based on international use and likely demand at equipment
sites. Primary languages serve broad international or industrial markets.
Regional languages receive additional review for specific destinations.
Basic languages keep the shared workflows available with less specialist review.
Revisit these priorities when a site needs a language for regular operation.

The tiers leave the desktop selector, saved codes and desktop fallback unchanged.
All three tiers include the same 800 maintained desktop strings. These cover
operator actions, recovery, NG filtering, on-screen Batch review, signing
feedback and configuration Audit details. Keep text shown in the desktop
translated even when the same key also appears in an exported file.

| Tier | Language codes | Maintenance and validation |
| --- | --- | --- |
| Primary (18) | zh, en, zh-TW, es, fr, de, pt-BR, pt-PT, ru, ar, ja, ko, it, hi, id, tr, vi, th | Prioritize new workflows, terminology review and layout fixes. Check the review dialog in both themes. |
| Regional (30) | nl, pl, uk, ro, cs, hu, sv, da, fi, nb, sk, bg, hr, sr-Latn, el, ms, fil, sw, bn, ta, te, mr, ne, km, kk, uz, fa, ur, he, my | Prioritize workflows used at the destination site. Check the review dialog in one theme and expand testing for local deployments. |
| Basic (23) | si, am, lt, lv, et, sl, sq, ca, af, zu, ha, mn, so, tk, tg, az-Latn, mg, ky, ka, hy, ti, lzh, lo | Retain current translations and check the shared catalog and NG filter. Additional specialist terminology and visual review can follow demand. |

Use the [operator glossary](terminology.md) for recurring terms and the
[terminology checks](../tests/unit/test_terminology.py) for all 71 languages.
Check placeholders, technical codes and operational distinctions.
Keep regional vocabulary separate. [Field validation](field-ui-validation.md#native-screenshots-and-geometry)
covers the installed fonts and display scaling. Before delivery, review new
terminology with speakers familiar with the equipment.

### Report language

[Production, Defect, Audit and Alarm PDFs](architecture.md#manual-reports)
follow the desktop language at the start of export. All 18 primary languages
have dedicated wording. Regional and basic languages export in English. This
also applies to the suggested filename. To export in another language, switch
the desktop language before opening Save. There is no separate PDF preference.
[Export coverage](../tests/unit/test_report_languages.py)

[Alarm definitions](#alarm-definitions) accept site translations. Reports use
the event’s original Simplified Chinese name for `zh`, otherwise the name stored
for the exact report language or the recorded English name. This works with
older bilingual histories. Built-in application faults have translated captions.
Protocol tokens, stored Model labels, account names and recorded business values
keep their original form. The read-only Web observer continues to use the
browser’s Chinese or English presentation.

### PDF fonts

Before deployment, [sync the locked dependencies](../README.md#installation)
and export a sample with representative product names, labels and reviewer names.
The [PDF renderer](../src/capsule_vision/application/report_fonts.py) embeds
subsets of installed Windows fonts. Its base font is DengXian, Microsoft YaHei,
SimHei or SimSun when available. Systems without Chinese fonts can use Segoe UI,
Arial or Tahoma as a base when the required characters are available.
For other scripts it can use fonts such as Malgun Gothic for
Korean, Segoe UI for Vietnamese and Arabic, Leelawadee UI for Thai and Nirmala UI
for Indic scripts. All four reports support mixed scripts. Arabic pages mirror
the layout, keeping dates, offsets and register values in their recorded order.
If a required character has no supported font, export stops and any existing
destination file is preserved. The operator sees a localized font error.
When available, the technical details include the Unicode code points of the
unsupported character or cluster. Check the report station's installed fonts
and restart the application after installing a missing font.

## PDF certification

Each export reads `%ProgramData%\Capsule Vision Inspection\pdf-signing.json`.
An absent policy or `{"enabled":false}` leaves PDFs unsigned. Give the runtime
account read access and restrict writes to the provisioning administrator.

```json
{"enabled":true,"device_uri":"urn:example:inspection:station-07","trust_anchor":"report-root.cer"}
```

[Provision](report-certificate-provisioning.md) the public CA beside the policy
(DER or PEM), intermediates in `Cert:\LocalMachine\CA` and the device certificate
in `Cert:\LocalMachine\My`. Require the exact stable URI SAN, digitalSignature,
[document-signing EKU](https://www.rfc-editor.org/rfc/rfc9336.html)
`1.3.6.1.5.5.7.3.36` and silent runtime access to a non-exportable CNG RSA key
(≥2048 bits, SHA-256 with PKCS #1 v1.5). Certificate identities are public.

Among valid paths to the configured CA, select the eligible leaf with the
latest validity start. A tie or inaccessible selected key fails export. Records
warns within 180 days of the earliest path expiry and shows the UTC date.

PAdES B-B works offline. For B-T add
`"timestamp":{"url":"https://tsa.example/timestamp","trust_anchor":"tsa-root.cer"}`
and place the TSA root beside the policy. Require a verified RFC 3161 token
with signer and required intermediates. Limit each exchange to five seconds
and 1 MiB. Failure aborts export without downgrade.

### Trust on Windows verification workstations

Copy the [installation script](../scripts/Install-ReportTrust.ps1) and public
root from IT. Obtain the SHA-256 of the DER certificate independently, even
for PEM input. Preview, then omit `-WhatIf` to install.

```powershell
$fingerprint = Read-Host 'Expected SHA-256 from IT'
.\Install-ReportTrust.ps1 -CertificatePath .\report-root.cer -ExpectedSha256 $fingerprint -Scope CurrentUser -WhatIf
```

Use `-Scope LocalMachine` in an elevated shell for all users. Other applications
using the selected Windows Root store may trust this CA. Repeat the preview to
check effective trust, including inherited machine trust. Install a separate TSA
root if needed.

**Optional Acrobat integration.** Close Acrobat first. `-ConfigureAcrobat` enables
**all Windows roots for signatures and certified PDFs** in detected desktop
versions. It sets `iMSStoreTrusted` (DWORD `0x62`) for the invoking user even
with `LocalMachine`. Record the reported path and previous value. The script
skips locked preferences and reports missing or unsupported installations.
For a single CA use **Preferences → Signatures → Identities & Trusted Certificates
→ More → Trusted Certificates** and enable signature and certified-document trust.
[Adobe Windows trust settings](https://www.adobe.com/devnet-docs/acrobatetk/tools/PrefRef/Windows/Security.html) · [Adobe certificate trust](https://helpx.adobe.com/uk/acrobat/desktop/e-sign-documents/manage-digital-signatures/set-certificate-trust.html)

Reopen offline, choose **Signatures → Validate All Signatures**, then check the
device, chain and changes in **Signature Properties**. B-B uses workstation
time. Verified B-T supplies TSA time. Revocation status requires current evidence.

To remove an **Added** root, open `certmgr.msc` (CurrentUser) or elevated
`certlm.msc` (LocalMachine). Match its reported thumbprint under **Trusted Root
Certification Authorities → Certificates** before removal. Close Acrobat and
restore the previous HKCU DWORD, deleting only `iMSStoreTrusted` if originally absent.

## MachineLayout

Use UTF-8 `machine.tsv` with optional BOM, literal tabs and this exact header.
The example includes the first row.

```text
channel	x	y	width	height
1	0	0	176	960
```

Require 30 or 36 unique channels from 1, unsigned ASCII decimals and positive
dimensions. Save by ascending ChannelId. Channel `c` belongs to
`CAM((c - 1) // 6 + 1)`, slot `(c - 1) % 6`. Saved ROIs are authoritative,
may overlap and use original pixels. Check known image or camera bounds
without clamping.

Initialize missing geometry from observed widths at `floor(i * width / 6)`.
Opening the editor or changing reference never resets ROIs. Before first Save
a canonical five- or six-camera source set can supply the count only. CAM1–CAM5
are required. Edit CAM6 only while stopped and disconnected. On a saved machine,
adding it copies CAM5 draft rectangles with new IDs and empty sources. Validate
against CAM6 dimensions.

## CameraSources

`camera_sources.json` accepts sparse assignments, including `{}`.

```json
{
  "CAM1": {"folder": "../images/cam1", "basler_serial": "12345678"},
  "CAM2": {"folder": "E:/Inspection/CAM2"}
}
```

- `mode` defaults to `folder` or may be `basler`. `loop` defaults to true and
  `target_fps` to 8.0. Accept finite positive rates. The editor preserves saved
  values until edited and accepts new integers 1–10.
- `CAM1`–`CAM6` accept `folder` and `basler_serial`. Both default empty and
  survive mode switches. Resolve relative folders beside the JSON. Absolute
  external paths work. Serials use ASCII digits.
- Start requires usable sources. Folder warnings can block Start. Basler needs
  distinct nonempty serials in layout order. Disconnect before remapping.
  Discovery order never assigns cameras.
- Replay, Cameras and tuning sort ASCII digit runs numerically and text
  case-insensitively, breaking ties by original spelling. Imports and frozen
  display frames are temporary. Idle previews reuse the connection. Explicit
  ordered inputs to `application.composition.compose` retain their own mapping.

## Model identity and storage

The immediate Model directory names the Model. `model.json` requires exactly
`display_name`, `expected_sha256` (64 hex digits) and `module_id`. Store
`model.vimosln` and `vimo_trt_cache/` beside it. Normal startup resolves managed
Models only. Explicit engineering loads support root `models/` and arbitrary paths.
[Engine ownership](architecture.md#inference)

Model and Recipe IDs are exact safe Windows filename components independent of
display names. Reject traversal, reserved names, linked metadata and casefold
collisions. Scan immediate entries only. Treat missing directories as empty
and report invalid entries independently.

Import verifies a staged copy, rejects duplicate artifacts and requires module
selection for multiple segmentation modules. Extend the SHA-256 ID prefix on
collision. Rename changes display name only. Delete only confirmed, unreferenced
managed directories after native release. Unreadable or ambiguous Recipe
references block deletion. Preserve imports’ originals and shared images.

## Recipe

The filename stem identifies a Recipe. `{"display_name":"Sample"}` is sufficient
to save. Optional `product_code` is text and `model_id` names an exact managed
Model. Preparation requires resolved dependencies, valid metadata and matching
artifact digest. No Model is implicit.

| Optional section | Fields and omitted defaults |
| --- | --- |
| `defaults.vimo` | `enabled: true`, `required: true`, `disabled_labels: []`. For these three fields null also selects the default. `minimum_areas` maps exact labels to nonnegative integer pixel areas. Missing or zero adds no filter. |
| `capsule.size` | `enabled: false`, `target_length: 1` (positive integer pixels), `length_tolerance: 0` (nonnegative integer pixels). |
| `capsule.color` | `enabled: false`, `target_hue: 0` (0–179), `hue_tolerance: 0` (0–90, circular distance). |
| `process_parameters` | Flat object mapping catalog IDs to explicit integer overrides. An omitted ID leaves the equipment value alone. |
| `image_archive` | `root_directory: ""` and independent booleans `save_ok`, `save_ng`, `save_error`, `save_empty`, all false. A nonempty root must be absolute and is required for any enabled switch. Save validates its syntax without creating it. |

Apply policies to every channel. Occupancy is mandatory. Reject per-camera or
channel overrides and obsolete Size width/height. Omit defaults on Save but
retain hidden settings, disabled checks’ nondefaults and exclusions or minima
for absent labels. Tune drafts on a frozen Folder image, matching Basler frame
or imported image. Length samples use the rounded median of valid views.
[Inspection](architecture.md#inspection-and-results) · [Archiving](architecture.md#image-archiving)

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

1. **Save** publishes definitions independently of Production selection.
   New/Duplicate creates an identity. Rename preserves it. Validate pending
   ROI coordinates before either Cameras write. Publish layout and sources
   separately and report partial success. Sources may save with incomplete
   draft geometry. Confirmed Discard replaces drafts only after validating
   the files on disk.
2. **Select in Inspect** prepares saved Recipe, catalog, verified Model, layout
   and sources off Qt. Material changes to selected Recipe or Vision dependencies
   require reselection. Unchanged or unrelated saves preserve eligibility.
   Never fall back to an older candidate. Protect selected, active and persisted
   applied references from deletion.
3. **Start** rechecks saved Recipe, catalog and Vision definitions before
   connecting or building an engine. Runs use captured definitions. Failures
   preserve prior active evidence. Startup may restore the last-applied ID as
   a stopped candidate. Process overrides require authorized reselection and
   PLC verification. [Lifecycle](architecture.md#application-and-shutdown)

## Communication preferences

`communication.json` requires flat `reporting` and `diagnostic` objects.
`status` and `web` are optional. Absence leaves services disabled without
creating a file. First-use defaults save as follows.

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

Keep Status outputs and alarm input distinct. Running may share only the alarm
input. On the same FINS host/port Running must always avoid the maximum reporting
window, including the preceding group counter. Other Status addresses must avoid
it when both services are enabled.

Save validates the whole draft. During Runs keep reporting unchanged. Reporting
applies at Start and Status on Save. Diagnostics uses the verified saved target.
Web uses saved settings on activation. Invalid files stay on disk. A Status-only
startup error may disable just Status.
Never redirect I/O from unauthorized or unsaved edits. [Communication](communication.md)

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

Start as Guest. An absent or valid empty store permits first Administrator
setup with a personal password. Preserve inaccessible, corrupt or unsupported
stores for recovery. Hold `security.lock` until identity worker exit. File
presence alone cannot establish ownership.

| Minimum role | Normal application permissions |
| --- | --- |
| Guest | Browse workspaces, saved definitions, Batch/NG/Cycle records and current alarm status. Stop and Close. |
| Operator | Select or prepare a saved Recipe, manage Batch selection/information and unbatched statistics, Start, Reset Fault, control Folder playback, connect/disconnect and request idle Basler preview. Review alarm history and export Production, Defect and Alarm PDFs. |
| Engineer | Edit/save Recipes, geometry, sources and Communication. Manage Models and prepare caches, enumerate devices and tune measurements. Operate Diagnostics, PLC preview and Web. Review Run configuration and Audit revisions, review/export Audit records, and electronically sign named Batch inspection summaries. |
| Administrator | Manage accounts and authorize one eligible Operator for startup auto-login. |

Check role, lifecycle and session revision at admission. Failed or cancelled
switches preserve the session. Login, logout, current-account changes and Close
invalidate pending requests. Admitted Runs retain ownership and Start Account.
Commit Last Login before publishing authentication. Store failure returns to Guest.

- Account schema 5 adds optional Full name to schema 4 transactionally, preserving
  credentials and login metadata. UUIDs and usernames are immutable. Usernames
  require 1–64 printable characters without edge whitespace, casefold-unique.
  Full name accepts up to 128 printable characters and is required only to sign.
- Passwords use 1–1024 UTF-8 bytes. PBKDF2-HMAC-SHA256 v1 uses 16-byte salt,
  32-byte digest and 600,000 iterations (accept 100,000–2,000,000). Never log
  passwords. Confirm weak passwords. Administrator-created accounts and
  administrative or offline resets require temporary-password rotation.
- Confirm Administrator creation or promotion. Protect existing Administrators
  from resets, role changes and disabling in Manage Users. Administrators can
  edit non-Administrator names. Verify the current password for self-service
  password or Full name changes in the account menu.
- Authorize startup auto-login for one enabled Operator after password rotation.
  Check once at startup. Disablement, role change or administrative reset revokes
  authorization. Logout ends the session. Shared access depends on local Windows trust.

For offline setup or recovery, close the app. Both tools take its exclusive
lease and target the installation root. Run `capsule-vision-accounts` directly
or through `uv`. The GUI defaults to the working directory and Chinese.
The CLI prompts for secrets. Recovery preserves Administrator ID and role,
enables the account and sets a temporary password.

```powershell
uv run --no-sync capsule-vision-accounts --entry-directory '<entry-directory>' --language en
uv run --no-sync python -m capsule_vision.application.account_maintenance --entry-directory '<entry-directory>' initialize-admin '<username>'
uv run --no-sync python -m capsule_vision.application.account_maintenance --entry-directory '<entry-directory>' recover-admin '<username>'
```

## History storage

History uses SQLite schema 4 with a dedicated writer and possible WAL/SHM
sidecars. Audit accepts only schema 5. A missing Audit file without retained
sidecars starts a new identity. Empty, obsolete or integrity-failing stores
make Audit unavailable. Preserve originals for explicit recovery.
[History retention](architecture.md#production-history) · [Audit evidence](architecture.md#audit-trail)

### Offline Audit verification

Close the application. Use the Audit file or a closed copy with its journals.
Verification leaves the source untouched and interprets journal data on a
temporary copy.

```powershell
uv run --no-sync python -m capsule_vision.audit_verify data/audit.sqlite3
uv run --no-sync python -m capsule_vision.audit_verify data/audit.sqlite3 --checkpoint-out E:/Audit/checkpoint-001.txt
uv run --no-sync python -m capsule_vision.audit_verify data/audit.sqlite3 --against E:/Audit/checkpoint-001.txt
```

Keep checkpoints independently. `--against` checks store identity, sequence and
digest and verifies the remaining chain. Combine it with `--checkpoint-out` and
a new filename to advance. Failure returns nonzero and preserves checkpoints.

### Portable History review

Use [`--history DIRECTORY`](../README.md#launch) with a stationary, closed
`history.sqlite3` at the package root, free of `-wal`, `-shm` and `-journal`.
The viewer verifies schema and integrity, then reads only package Batches,
NG, Cycles and Alarms including older detail. File permissions govern access.
Language is window-local. No login, Audit, export, logging or Production control.

Copy PNGs under the package root with the recorded
`YYYY-MM-DD/<CameraId>/<filename>.png` suffix including collision suffixes.
Portable review ignores the original drive. Live review follows the original
link, including external paths. Missing, invalid or unlinked images stay unavailable.
