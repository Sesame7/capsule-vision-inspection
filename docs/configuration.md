# Local configuration

Normal [app.py](../app.py) uses `data/` beside the entry file. It can restore a
stopped Recipe candidate from the saved last-applied Recipe ID. Through
[History](architecture.md#production-history), it independently restores any
persisted selected Batch and its cumulative totals. Startup leaves inspection
stopped and the current result empty. A successful Start activates a new Run and
inspection session. Historical records remain separately browsable. No first-file
fallback, automatic repair of saved geometry or fake inference is used for recovery.

## Files and paths

| File | Content |
| --- | --- |
| `data/app.json` | optional `last_applied_recipe_id`, `language` (codes below) |
| `data/communication.json` | optional Production reporting, Diagnostics, Web and PLC status-service preferences |
| `data/alarm_definitions.json` | optional equipment-local replacement for the bundled alarm signal definitions |
| `data/history.sqlite3` | generated internal SQLite Production history; not operator configuration |
| `data/security.sqlite3` | optional local accounts, versioned password verifiers and Operator auto-login authorization, independent of History |
| `data/audit.sqlite3` | append-only application audit records with their own schema and writer |
| `data/logs/` | opt-in, process-lifetime [runtime diagnostic logs](architecture.md#runtime-diagnostics) controlled by the startup argument |
| `data/security.lock` | application/offline-maintenance ownership lock; file presence does not mean it is held |
| `data/models/<model_id>/model.json` | Model definition: `display_name`, `expected_sha256`, `module_id` |
| `data/models/<model_id>/model.vimosln` | Managed Model artifact, verified by SHA-256 |
| `data/models/<model_id>/vimo_trt_cache/` | SDK-owned generated TensorRT artifacts |
| `data/recipes/<recipe_id>.json` | Recipe with an optional direct `model_id` |
| `data/process_parameters.json` | optional device-level DINT process catalog overrides/extensions; no PLC operations |
| `data/machine.tsv` | 30/36 explicit ROI rows keyed by ChannelId; fixed camera/slot mapping |
| `data/camera_sources.json` | Folder/Basler source mapping, Loop and replay FPS |

Each managed Model owns its fixed `model.vimosln` beside `model.json`. Folder
paths resolve relative to `data/camera_sources.json` (the `data/` directory). The
public engine still accepts arbitrary model paths; root `models/` is a separate
engineering input area. Normal startup does not substitute it for `data/models/`.
Model SHA-256 is checked during preparation and again on the SDK owner before
native initialization. Artifact work stays off Qt dispatch. Managed Production
and Prepare TensorRT cache directly load the same authoritative
`data/models/<model_id>/model.vimosln`; the SDK generates/reuses adjacent
`vimo_trt_cache/`, without another runtime model copy. Model content and
`model.json` remain unchanged. Normal SDK TEMP provider/timing-cache writes are
permitted and do not affect Model identity or configuration readiness.
Explicit-path engineering tools retain their default `outputs/vimo_cache/<sha256>/`;
old output caches are neither migrated nor removed automatically.
Obsolete managed `cache/<sha256>/` staging trees are not used or automatically
migrated/deleted.

The JSON definition families are versionless; `schema_version` and obsolete aliases
are unknown fields, not migration inputs. Nothing automatically rewrites existing
files. Parsers reject unknown/duplicate fields, invalid present values, duplicate
IDs and malformed hashes. Incomplete definitions may be saved where documented;
preparation and runtime reject unresolved references. Integers reject booleans/floats. IDs
and labels are exact case-sensitive text, not trimmed aliases. Hashes normalize
to lowercase. Model discovery visits immediate child directories only, reading
`model.json` in each; root-level files and deeper descendants are not managed
entries. Recipe discovery reads immediate `*.json` files. Missing directories
are empty catalogs and discovery creates nothing. Malformed/unreadable entries
remain visible with their paths; unrelated valid entries remain usable. Identities that collide under casefold are all excluded with diagnostics, never
chosen arbitrarily.
Only the selected Recipe and its actual Model/layout/source dependencies govern
candidate readiness. Unrelated catalog issues remain visible after preparation.
Missing required data keeps the shell UNCONFIGURED. A structurally valid candidate
with unavailable Folder inputs can remain READY with a warning but fails Start preflight.
Unreliable saved preferences are not silently overwritten. Invalid optional language
can fall back visibly; required Model/Recipe identities cannot be guessed.

`app.json` may be absent or `{}`: the language defaults to `zh` and no Recipe or
Model is selected. Its only fields are optional `last_applied_recipe_id` (nonempty
text or null) and `language`; there is no global/default Model. Startup never
chooses the first Recipe/Model. A selected Recipe resolves its own exact `model_id`.
Missing preferences do not block the shell or available configuration editors;
other required data still governs editor availability and Production readiness.
An absent last-applied ID is normal first-run setup, not a recovery warning.
A recorded ID that no longer resolves remains a recovery issue. Missing initial
MachineLayout/CameraSources require setup; malformed, inaccessible or conflicting
saved definitions retain their errors. Ordinary setup guidance is scoped to
Production and the relevant editor rather than unrelated page operations.
Only explicit language changes or successful Production candidate installation
write preferences. Recipe and Vision Saves never change the last-applied Recipe
preference.
Malformed files remain unchanged, and unknown fields are errors. An unsupported
language retains the existing visible, in-memory `zh` fallback with writes blocked
until repair; it is never silently persisted.

Language identities, validation, native names and display ordering belong to the
Qt-independent `localization/languages.py`. Static base text/resolution and authored
translations live in `localization/catalog.py` and `localization/translations.py`.
Configuration preferences persist only the selected code and import that identity
contract; visual styling and widgets consume Localization directly. The shared
Qt interface covers 745 maintained keys across 71 locales. This includes
Production and Recipe actions, camera and Model setup, PLC settings and
diagnostics, Records, Batch, Audit, Alarms and report export.
Both the incomplete-selection guidance and unavailable recorded Recipe ID
recovery caption are authored for every locale. General save/select/prepare
guidance applies before selecting a saved Recipe. An incomplete selection shows
the next setup and reselection step in Production, including in the Start tooltip
and on the empty canvas when there are no camera cards.
The 94 English fallback entries cover specific technical explanations in
`am`, `ha`, `km`, `mg`, `si`, `ti`, `tk` and `zu`, and Sinhala
phase/compensation captions. They include group timing, History clock
observations and proven Batch/Audit association.
The exact exceptions are in [localization tests](../tests/unit/test_localization.py).
Authored coverage does not imply native-speaker verification. The full 872-key
catalog also contains optional, dormant and report-output text outside this set.
Missing optional text uses canonical English. An unknown key fails before
fallback. Device and user names, stored identities and paths are shown as supplied.
The UI language at Export determines the PDF language. `zh` selects Simplified
Chinese and every other supported locale selects English.

UI language codes are exact: `zh` (Simplified Chinese), `zh-TW` (Traditional Chinese),
`en` (English), `lzh` (Literary Chinese, 文言), `ja` (Japanese),
`ko` (Korean), `es` (Spanish), `pt-BR` (Brazilian Portuguese), `it` (Italian),
`id` (Indonesian), `fr` (French), `de` (German), `ru` (Russian), `tr` (Turkish),
`nl` (Dutch), `pl` (Polish), `uk` (Ukrainian), `ro` (Romanian), `cs` (Czech),
`hu` (Hungarian), `sv` (Swedish), `da` (Danish), `fi` (Finnish),
`nb` (Norwegian Bokmål), `sk` (Slovak), `bg` (Bulgarian), `hr` (Croatian),
`sr-Latn` (Serbian Latin), `el` (Greek), `pt-PT` (European Portuguese),
`vi` (Vietnamese), `ms` (Malay), `fil` (Filipino), `sw` (Swahili),
`th` (Thai), `hi` (Hindi), `bn` (Bengali), `ta` (Tamil), `te` (Telugu),
`mr` (Marathi), `ne` (Nepali), `si` (Sinhala), `am` (Amharic), `km` (Khmer),
`lt` (Lithuanian), `lv` (Latvian), `et` (Estonian), `sl` (Slovenian),
`sq` (Albanian), `ca` (Catalan), `af` (Afrikaans), `zu` (Zulu),
`ha` (Hausa, Latin/Boko), `kk` (Kazakh Cyrillic), `uz` (Uzbek Latin),
`mn` (Mongolian Cyrillic), `so` (Somali Latin), `tk` (Turkmen Latin),
`tg` (Tajik Cyrillic), `az-Latn` (Azerbaijani Latin), `mg` (Malagasy Latin),
`ky` (Kyrgyz Cyrillic), `ka` (Georgian), `hy` (Armenian), `ti` (Tigrinya, Ethiopic),
`ar` (Modern Standard Arabic), `fa` (Iranian Persian), `ur` (Pakistani Urdu),
`my` (Burmese, မြန်မာဘာသာ), `lo` (Lao, ພາສາລາວ) and `he` (Hebrew, עברית).
Tigrinya has an independent catalog, not Amharic translations.
Afrikaans and Zulu use Latin script;
Hausa preserves ɓ/ɗ/ƙ and Uzbek uses oʻ/gʻ. Alternative scripts are not aliases.
`az-Latn` supports Latin-script Azerbaijani only; `az` and other scripts are not aliases.
The collapsed selector uses compact language labels. In the main window and
portable History, the native popup shows all 71 full names in one column.
It aligns with the selector's right edge in LTR and left edge in RTL, within
the work area of the screen containing the selector. It opens below by
preference, or above when the full list cannot fit below and there is more room
above. The list scrolls when the available space on that side is too short.
The popup groups languages by their declared layout direction. The LTR group
starts with `zh`, `zh-TW` and `en`. The remaining Latin-script native names sort
case/accent-insensitively. Greek, Cyrillic, Armenian, Georgian, Japanese, Korean,
Thai, Lao, Devanagari, Bengali, Tamil, Telugu, Sinhala, Ethiopic, Khmer and Burmese follow,
with stable native-name order within each group. A native, non-selectable
divider precedes the RTL group. Its native-name order is עברית (`he`), اردو (`ur`), العربية
(`ar`), فارسی (`fa`) and 文言 (`lzh`).
Each row aligns its name and globe to the left for an LTR language or to the
right for an RTL language, in either window direction.
This presentation order is independent of saved codes and does not change with
the active language or theme. `pt-PT` and `pt-BR` are distinct.
It saves only the existing language preference;
switching does not save configuration drafts or change an active inspection.
Existing `zh`/`en` and omitted-language files remain compatible. Unknown codes
fall back to Chinese in memory with a warning, preserving the file for repair.
Optional untranslated text uses English. Technical identifiers, model labels and
reason codes are preserved. Visible captions, short states, confirmations and
icon-only action names remain localized. Routine explanations that repeat labels,
states or other controls are omitted. Tooltips identify actions, explain essential
operation limits, or retain elided identities and specific operator-recovery
information. Routine runtime telemetry and diagnostic expansions are omitted.
Each language identity declares its horizontal Qt layout direction. The five RTL
languages use that direction in both window owners. The other 66 use LTR. The
normal application saves the language preference. Portable History keeps its
choice in memory. Burmese, Lao and the five RTL locales each have authored captions for all
745 maintained keys and all seven optional native keys. Burmese and Lao use
standard Unicode text, including combining marks. Qt shapes these scripts,
Arabic, Persian, Urdu and Hebrew using installed system fonts. Lao prefers
Lao UI and Leelawadee UI so compact labels include upper and lower marks. Literary Chinese uses traditional Han
characters in authored order, installed Chinese serif fonts with system fallback,
and the Traditional Chinese calendar locale. Arabic, Persian, Urdu and Hebrew captions keep a
fixed refresh interval, numeric range or image dimension together as an LTR
expression. Technical editors retain the original value, sign, separators and
units. The Web observer retains its own language policy.
Qt visual acceptance uses the normal application fonts
at the [portrait and landscape workstation profiles](field-ui-validation.md#native-screenshots-and-geometry).
Windows must provide fonts for the selected script,
including Arabic-script letters used in Persian and Urdu, Georgian, Armenian,
Vietnamese marks, Thai, Lao, Burmese, Hebrew, Indic scripts, Sinhala, Ethiopic and Khmer.
Qt uses existing Windows font fallback (such as Nirmala UI for Indic scripts and
Sinhala, Ebrima for Ethiopic, Tahoma for Thai and Leelawadee UI for Khmer); fonts
are not downloaded, bundled or converted at runtime.

Normal GUI startup suppresses Info messages in exactly `qt.text.font.db` through
Qt's native logging rules; candidate-font rejection messages do not establish
missing glyphs. Warning/Critical/Fatal and other categories retain their normal
behavior and logging destinations. Explicit `QT_LOGGING_CONF` and
`QT_LOGGING_RULES` settings retain Qt's precedence over this application rule.

## Local accounts

Normal startup owns the Qt-independent `LocalIdentity` service for entry-relative
`data/security.sqlite3`. The initial session is anonymous Guest. Guest has no
account row. When storage is missing or validated as empty,
the normal launcher offers first Administrator setup. Dismiss it to continue as
Guest, or reopen setup from the user menu. Explicit setup creates the chosen
account on the live identity worker and enables ordinary login immediately.
The first Administrator chooses their own password and can log in with it.
Corrupt or inaccessible storage shows an error and never offers setup. The companion `security.lock` is acquired even when the
database is absent and retained until the identity worker actually exits on Close.
Other cooperating application/maintenance owners for the same canonical path are
rejected. The lock file is retained; do not delete it to clear a live owner.

Accounts have immutable UUID identities and usernames, an enabled flag and one of
Operator, Engineer or Administrator. Roles form the fixed hierarchy Guest <
Operator < Engineer < Administrator. Usernames are 1–64 printable characters without
edge whitespace; uniqueness uses Unicode `casefold`, independently of SQLite's
ASCII-only NOCASE. No username renaming or account deletion is provided.

`security.sqlite3` must use account schema version 4. Fresh and previously
upgraded v4 stores use the same validation. Startup and offline maintenance
reject other versions, including 1–3, and leave their files intact. Even an
empty unsupported store is unavailable for first Administrator setup.
The v4 store has one optional auto-login authorization containing the selected
immutable account ID. New stores start with auto login disabled.

The verifier remains PBKDF2-HMAC-SHA256 version 1, with a random 16-byte salt,
32-byte digest and iteration count. New passwords use 600,000 iterations; supported
stored counts are bounded to 100,000–2,000,000. Passwords are nonempty UTF-8 text,
at most 1024 encoded bytes. Verification uses constant-time digest comparison.
Plaintext passwords are not persisted, returned in observations or logged.

In Manage Users an Administrator can set auto login for one enabled account
with the exact Operator role and a completed password rotation. Setting it for
another eligible account replaces the previous authorization. Anyone who can
launch the application in the trusted local Windows environment can use that
shared Operator session. Engineer and Administrator sessions require credentials.
Normal startup checks the saved authorization once on the identity worker. Missing,
invalid or unavailable authorization leaves the session as Guest. A successful
attempt records `session.auto_login` in Audit with the shared Operator's identity.
Disabling the account, changing its role or administratively resetting its
password revokes its authorization in the same account transaction. Disabling
auto login in Manage Users applies on the next launch. Logout ends the current
session and a new login requires credentials until the next launch.

Successful authentication rechecks its attempt identity and session revision,
commits Last Login as UTC ISO 8601 text, and then publishes the immutable
account/session observation with a new revision, including same-account
reauthentication. A timestamp write failure cannot produce a successful login.
Failed, canceled or superseded authentication, Guest, logout, password changes/resets
and account management do not update this value. The UI displays device-local
`YYYY-MM-DD HH:mm`, or an em dash for an account that has never logged in. This
metadata is not an audit trail.

Accounts created by an Administrator and accounts receiving an administrative or
offline reset have a temporary password. Verified temporary credentials commit
Last Login and enter a restricted session. That session permits password
rotation and logout. The new password must differ from the verified temporary
credential. Rotation updates the verifier
and clears the flag together, then publishes the authorized role with a fresh
revision. Cancel returns to Guest. Failures, logout and restart preserve the
durable requirement. Ordinary self-change still verifies the current password.

Administrator authorization covers listing, creation, role changes, enablement,
resets and auto-login authorization. Creating or promoting an Administrator
requires explicit confirmation.
Existing Administrators, including the actor, are protected from administrative
reset, role and enablement changes. Each can change their own password through
verified self-change. The store independently protects the last enabled
Administrator in the update transaction.
All session observations are immutable and carry monotonically increasing
revisions within that owner lifetime. A restart starts a new Guest revision sequence.
A new authentication attempt supersedes an older pending attempt without changing
the active session or its revision. Ordinary authentication rejection (including
wrong credentials, unknown names and disabled target accounts) and cancellation
preserve the otherwise-valid current session. Logout, committed login, current-account
role/enablement/password changes and accepted Application Close invalidate pending
authentication and uncommitted account decisions from an older session revision. Cancellation
and successful login are ordered by the service commit lock: canceling a specific
pending attempt prevents its Last Login write, but cannot undo a login that already
committed.

Close immediately publishes a new Guest revision and blocks new identity requests
whether initiated directly or in the window. The account worker still settles
accepted requests and records their outcomes. Already committed account changes
keep their results. If resource cleanup fails before final identity shutdown,
identity admission reopens for fresh authentication once Close reports failure.
The previous session remains revoked.

Corrupt, unsupported and unwritable stores are never silently replaced. Normal
startup exposes the unavailable storage observation and `Startup.security_error`,
and the launcher prints the error to stderr; Guest has no account privileges.
Failure to acquire the ownership lock rejects startup/maintenance explicitly.
There is no automatic database repair, account creation or privileged fallback.
Runtime security-storage failure returns the session to Guest; dismissing a form
does not restore an earlier session snapshot.
SQLite account data has its own schema/application identity, no History retention
and no audit/event storage. Local filesystem access and the maintenance environment
remain OS-level trust boundaries.

Normal account management records the acting account, target account ID, changed
role or enabled state, and the outcome. Password operations identify the action
without storing passwords or verifier material. Unsuccessful manual login
records the initiating actor and failure classification with the outcome and
an empty target. Local Audit review and customer reports conceal historical
unsuccessful login inputs while preserving the stored records. Engineering
saves record bounded field differences. The
[Audit Trail contract](architecture.md#audit-trail) defines intent, completion,
authorization and observable write loss. Audit records have
no automatic expiry or application deletion API. Online first setup, temporary
password rotation and account mutations require durable audit intent. Offline
setup and recovery use the distinct OS-trusted actor `offline-maintenance` and
the target's stable account ID. An unavailable intent or completion is reported
to the maintenance operator. Emergency recovery stays available. Direct filesystem
and SQLite access are protected by the operating system.

The Audit database uses schema version 2 for new storage. Changed Recipe JSON,
MachineLayout, CameraSources and complete Communication saves retain the exact
published bytes and SHA-256 under stable artifact identities. The existing Audit
owner atomically commits operation intent and pending revision evidence before
publication. Only a successful completion confirms that revision. An unchanged
save creates no duplicate revision; external edits are not silently recorded as a
logged-in user's Save. Earlier Recipe revisions survive later edits and deletion.
Engineering review APIs can retrieve pending/failed/confirmed evidence and verify
its content hash; ordinary status and customer exports do not expose full content.

Unavailable precommit evidence rejects publication. If the file is published but
Audit confirmation fails, Save reports **configuration published; audit confirmation
incomplete**, preserving the file and unresolved evidence. Reload is a read of the
actual file, not confirmation of the earlier operation. No rollback, repeat write,
revision restore or Production activation is implied. Independent Vision saves
can have different outcomes. If the published Recipe change affects the selected
candidate, Start remains unavailable until explicit reselection and preparation,
including when audit confirmation is incomplete.
Old Audit schemas are not migrated or replaced automatically. Preserve operational
databases; an obsolete disposable database requires a separate, verified maintenance
decision before reset. Configuration file formats and the account schema are
unchanged; Run evidence uses the current [History schema](#history-storage).

For offline setup or Administrator recovery, stop the application and select its
installation root. The native Windows launcher defaults to the working directory
and Chinese. Specify a different root or a supported UI language as needed:

```powershell
uv run --no-sync python -m capsule_vision.ui.account_maintenance --entry-directory '<entry-directory>' --language en
# Installed Windows GUI launcher:
capsule-vision-accounts --entry-directory '<entry-directory>'
# Interactive CLI fallback:
uv run --no-sync python -m capsule_vision.application.account_maintenance --entry-directory '<entry-directory>' initialize-admin '<username>'
uv run --no-sync python -m capsule_vision.application.account_maintenance --entry-directory '<entry-directory>' recover-admin '<username>'
```

Both offline interfaces use the same exclusive security lease and account
operations. Setup requires an absent or valid empty store. Recovery preserves the
existing Administrator's ID and role, enables the account and sets a temporary
password. Other accounts and historical references are preserved. The CLI reads
secrets interactively with echo disabled. Weak passwords require explicit
confirmation in both interfaces, as in the normal account forms. The verifier
bounds above still apply.

The navigation's current-user button uses the exact caption `Guest` for anonymous
sessions in every language, or the account's original username when logged in.
Its tooltip and accessible name retain the localized role and any storage status,
without repeating the anonymous identity. Role names elsewhere remain localized.
The signed-in user menu shows one noninteractive line with the full original
username and localized role. During required password change the line shows the
restricted state. Anonymous sessions open directly on their available actions.
The masked sign-in form uses Login or Switch user for its title and primary
action according to the session when the form opened. Opening, canceling or failing
Switch User preserves the otherwise-valid current login; only committed successful
authentication replaces it. Pending dismissal invalidates that specific attempt
in the account service as well as its UI callback. Logout immediately invalidates
pending authentication.
Change Password verifies the current password and confirms the new one. Required
rotation has its own title, Change Password and Log out actions, and one specific
message on temporary-password reuse. Log out, Esc and native Close all return a
still-restricted session to Guest. First setup identifies the first
Administrator in the title and uses Create administrator as its primary action.
The new password field offers password guidance in its tooltip and accessible
description. Weak-password and Administrator-grant acknowledgements appear when
applicable.

The Administrator's resizable Manage Users dialog prefers 850×500 Qt logical pixels,
bounded by the available screen work area on first display. Its read-only,
single-selection table sizes Role, Status and Last Login for their localized
headings and values, including the local date and time to the minute. Username
uses the remaining viewport width. Headers align with their values. Username,
Role and Status use the leading edge. Last Login keeps the date and time
together in LTR. When a selected username is elided, its full original value
appears once above the account actions.
Full cell values are available through tooltips and accessibility. Disabled
accounts remain in the list. Additional accounts scroll within the dialog.
Refresh and language changes preserve selection by account ID.
Status shows Auto login for the authorized Operator, Enabled for other enabled
accounts and Disabled for disabled accounts. The authorized row's tooltip and
accessible text include both enablement and auto-login status. Set Auto authorizes
the selected eligible Operator, replacing any prior authorization. Clear Auto
revokes the selected Operator's authorization. New User and icon-only Refresh
form the general action group. Change Role, Enable/Disable User, Reset Password
and Set/Clear Auto form the selected-account group. This group occupies the trailing side
when it fits, moves below the general actions when needed, and can wrap within
that space. Set and Clear share one button width. Chinese and English use compact
auto-login captions.
Change Role opens a separate role selector with Save/Cancel; unchanged roles
cannot be saved. Disabling requires a confirmation naming the target; enabling
does not. Selecting any existing Administrator disables the account-specific
actions. The service enforces the same restriction regardless of the UI.
Account creation and password reset retain the existing masked forms. Every action
uses the account service's own authorization and validation; there is no delete or
username rename action. Native Close and Esc dismiss the dialog. Dismissal fences
late UI delivery without cancelling already accepted service work or redirecting
it to another selection. Application Close retains its session-revision and actual
worker cleanup rules.
Session changes refresh the menu and role-dependent controls.
Account dialogs close when their actor loses the required identity/role. Close
invalidates UI delivery and waits for the existing Application-owned worker cleanup.
The current-user tooltip distinguishes first setup from unavailable storage. Identity menus, roles, forms,
account management and feedback have native catalog entries in all 71 supported
languages. Open identity dialogs refresh their captions without losing entered
values or selected role identities. Unrelated optional UI entries retain their
English fallback. Passwords are cleared from
fields on submission/dismissal; feedback never echoes credentials or raw errors.

Normal startup restores the saved Production candidate and reporting selection
before the auto-login attempt. Start, Pause, Resume and Step require Operator or
higher in the normal application regardless of source or reporting configuration.
Operator or higher can also select or re-prepare a Recipe, set Batch, Reset Fault
and connect or disconnect configured Basler sources. Changing automatic PLC
reporting requires Engineer or higher. Guest can view existing observations. All
roles can Stop and Close. Identity changes leave admitted Runs and commands
running and invalidate pending interactive Recipe selections.

Vision Connect and Disconnect capture the initiating session revision at
dispatch. The Application checks that revision and Operator access before
admitting the source operation. Queued requests become stale when the revision
changes, including when switching between users with the same role. An admitted
command settles through the existing source owner after a session change.

Engineer or Administrator can save or delete Recipes, save MachineLayout and
CameraSources, inspect and publish Model imports, rename or delete Models, and
prepare their caches. Reading saved definitions and viewing existing status is
available to every role, including the selected Model's complete label catalog.
Device enumeration and new tuning measurements require Engineer. Passive
Vision preview on an existing idle Basler connection requires Operator or higher.

All five pages remain available in every session. On the Recipe page, Guest
and Operator browse saved definitions. The displayed metadata, inspection
settings, Model and label selections follow the chosen saved Recipe. Refresh
reads the catalog again. Browsing leaves the engineering entry, working draft,
Production candidate and last-applied preference intact. Engineer and
Administrator return to the working draft, including any unsaved edits.
Production's saved-Recipe selector is a separate Operator command.

Production and Vision combine the current role with lifecycle, source readiness
and editing constraints. The Production player shows its existing source-specific
controls and disables actions that require a higher role. Vision reference images
and configuration remain viewable while engineering mutations are disabled.

Vision checks each file publication separately. If the session changes between
saves, the first successful file remains saved and the other draft remains
available for review. A staged Model belongs to its initiating session revision.
Cancelling the import can remove its staging directory after logout.

## History storage

Normal startup creates the history owner independently of configuration readiness.
Both Folder and Basler terminal Production results are eligible. The database
uses internal schema version 4 and may have SQLite `-wal`/`-shm` sidecars. Runs
allow a null Batch reference and retain immutable configuration evidence.
Older development History schemas are unsupported; there is no migration or
configuration backfill. Preserve
these files with other local assets; do not copy an active database without its
SQLite consistency requirements. An unsupported schema, corrupt database or
unwritable path is reported as unavailable, never silently reset or replaced.

Each durable Run stores its prepared Recipe/MachineLayout/CameraSources evidence,
Model ID/SHA-256 and frozen reporting selection with the Run transaction. Available
saved bytes retain their exact content hashes; launcher-owned effective values are
distinguished from saved files. Matching CONFIG-REV publication references require
the same resource and exact bytes plus successful confirmation. Missing or unavailable
references remain explicit, and later Saves cannot update the Run. Configured Recipe
process overrides are not evidence of PLC application. See the
[Run capture and query contract](architecture.md#production-history) for admission,
read access, incomplete evidence and retention.

New records capture the active resolved Recipe's display name alongside its stable
ID in the compact detail payload. Renaming a Recipe does not relabel past cycles.
The current detail payload contains channel evidence, camera evidence and an
optional Recipe name. The three-element payload also supports an optional
per-camera extension containing original image dimensions and effective ViMo
findings. Each new finding stores `[label, [x, y, width, height], channels, area]`,
where `area` is the measured Mask Area in px². Older finding entries end at
`channels`. Camera entries without this extension remain readable with their
stored reasons. Former two-element
payloads follow the existing corrupt-record query error behavior. Inspection
displays a null Recipe name as a dash with the stored Recipe ID in its tooltip.

The same database stores the selected Production Batch, Run lifecycle and cumulative
totals. Startup restores the selection by UUID. Labels are unique per IPC after
trimming, with case-sensitive matching. Explicit End clears selection while
preserving the Batch for later continuation. The owner holds the database
exclusively until Close. Use the History page while running and close the
application before offline SQLite access.

Cycle and physical-group detail expire incrementally after 30 days by their host
observations. Batch/Run identities, end events, summaries and completeness flags
persist independently of this window. An optional table in current
History databases associates newly published archive paths with their exact
Run, Cycle and camera. Paths and captured finding details expire with the Cycle.
The [archived PNGs](architecture.md#image-archiving) have separate ownership.
The History owner adds companion tables for durable Run position summaries,
Run start accounts, named Batch
information and observed inspection spans on current stores. Existing
Run rows and Batch identities keep their original values. Old Runs without
account evidence show a dash. New completion observations extend the stored
Batch span independently of detail retention. Product name and specification
each accept up to 96 printable characters, and notes accept up to 384.
Run summaries use the existing eligible-group transaction and survive detail
expiry. Legacy recovery requires complete retained evidence reconciled to the
named Batch's durable totals; missing coverage stays unavailable. This addition
does not reinterpret Cycle counts as physical positions. See the
[accounting contract](architecture.md#production-history) for completeness and
unbatched behavior.
For a four-cycle Run, History stores excluded Mask Area representatives in the
optional `cycle_area_filtered` companion, keyed by Run, Cycle and channel. Each
row identifies the camera, source dimensions, labels, rectangles and measured
areas. The writer creates it on the first exclusion. Its rows expire with the
parent Cycle and are available independently of PNG publication. Group membership
and final outcomes come from the existing PLC group records. An older package
without this companion has an empty Filtered view.

The same owner initializes scalar classification companion tables on supported
current History before retention. Per-Cycle and per-group rows expire with their
parent detail. Batch and Run category counts and coverage persist independently;
Run category counts use the eligible group's transaction and final NG channels.
Traditional customer categories collapse to Length/Color before position counting;
ViMo labels keep their historical Model and artifact identity. Legacy Run recovery
requires complete retained group classification reconciled to an independently
known durable Run summary. Missing coverage stays unavailable, without deriving
Run categories from Batch aggregates or current Models. The manual
[production report](architecture.md#production-history) covers the selected
Batch. NG exports the durable defect classification for every Run belonging to
the selected final-NG capsule's persisted Batch UUID. Both reports cover the complete
Batch regardless of the gallery dates, Batch filter or page. An unbatched NG
capsule or a Filtered selection has no export. Cycles is review-only.

Export opens the native PDF Save dialog with a suggested filename containing
the report title in the output language, the selected Batch label when available
and the local time. The suggestion bounds its length and replaces unsafe
filename characters. Operators can change the destination and confirm an
overwrite. Export captures the scope, session and UI language when clicked.
Workstation and reference metadata use the existing
[report identification rules](architecture.md#production-history).
The first-page **System Generated** mark is fixed presentation. The engineering
renderer can explicitly mark sample PDFs; normal application exports never enable
SAMPLE and there is no customer watermark preference.
Reports do not append
Cycle/group/channel detail or change persisted accounting.
Audit uses the shared PDF action with Engineer-level service authorization.
Its report contains every operation matching the effective
date, exact Batch-association and historical-account filters, not just the visible
page. Audit and necessary History association evidence are frozen by their existing
owners. Empty results do not publish a file; cancellation or a superseded session
cannot replace an existing destination. Export leaves Audit evidence unchanged. See the
[Audit contract](architecture.md#audit-trail) and
[report contract](architecture.md#production-history) for association and publication
limits. The Alarms tab exports every retained event matching its shared dates,
exact persisted Batch association and category filter, with Operator-level
authorization. Its PDF content preserves observed states, transitions and
meaningful recorded details without inferring alarm durations or missing recoveries.
The existing History owner freezes this scope; the same session/cancellation and
safe-publication checks apply. See the [Alarm contract](architecture.md#alarm-monitoring-and-history).
History has no retention settings or JSON preferences. Isolated demonstration
compositions may omit persistence. See
[ownership and bounds](architecture.md#production-history) for shutdown, loss
observations and query limits.

### Portable History review

To review copied equipment records on another Windows computer, supply the
package directory to either application entry point:

```powershell
uv run --no-sync python app.py --history "E:\Copied History"
uv run --no-sync capsule-vision --history "E:\Copied History"
```

The package layout keeps the database and image date directories together:

```text
Copied History/
  history.sqlite3
  2026-11-18/
    CAM2/
      0_123456000_1_CAM2_run.png
```

Use a complete, closed History copy with the supported schema (version 4) and
no SQLite `-wal`, `-shm` or `-journal` sidecars. Keep the package unchanged while
reviewing it. The viewer does not recover incomplete copies or reconstruct
transactions that were never copied. It reports missing files, unsupported
schemas and SQLite integrity problems without opening local application data.

The window identifies the directory and read-only mode. It uses the normal
Records presentation for Batches and Runs, NG, Cycles and Alarms.
The NG, Filtered and All choices use the same membership and final outcomes as
normal Records. The NG sort menu offers Time and the labels with measured Mask
Areas in the selected scope. A label orders capsules by their largest recorded
area for that label, smallest first. The NG tab shows each stored member's full
channel ROI from its linked PNG, using the copied Run layout. The gallery's
Recipe names and Channel camera tooltips come from the copied History evidence.
Each of the four numbered images preserves both optical views.
Cycles and NG display a single representative
per exposure, channel, optical view and exact label. A measured finding shows its
SDK Mask Area. An unmeasured legacy representative shows its label alone.
A missing PNG leaves that image unavailable.
Its tooltip shows the recorded channel status when present. Alarms shows the stored observation time, source,
label, state, Batch and available detail, with date, category and Batch filters.
Cycle, group and Alarm rows still in the copy are visible beyond 30 days. A copy with
no stored alarms shows an empty Alarms page. Sign-in, Audit, report export and
production controls are absent; access is governed by access to the package
files. Language changes apply only to the window. `--diagnostics` is unavailable
in this mode.

Keep the exact `YYYY-MM-DD/<CameraId>/<filename>.png` suffix from the archive,
including any filename collision suffix. For example, a stored link to
`D:\Archive\2026-11-18\CAM2\0_123456000_1_CAM2_run.png` opens the corresponding
PNG under `E:\Copied History`, regardless of the old drive or directory depth.
Unlinked, missing or invalid images cannot be recovered through the viewer.
Without `--history`, startup uses the ordinary local History store and linked
image paths.

## Communication preferences

`data/communication.json` is independent from `app.json`, Recipes, MachineLayout
and CameraSources. **Save settings** on Connections atomically replaces
this file (same-directory temporary write, fsync, replace). The publication
owner applies a changed auxiliary status-service selection after the write.
Other network/reporting fields keep their existing activation boundaries. The Web
header's power action persists only `web.enabled` from the actual validated file,
then requests runtime start/stop using saved Web network settings. It never saves
unrelated drafts or changes effective reporting selection. Replacing an invalid
file requires explicit Save. First-use defaults can establish a missing file.
Unsaved reporting edits never change next-Start admission. Diagnostic requests
use the effective saved endpoint. If verification fails, Diagnostics
requires an explicit reload of the saved file. [Connections workspace controls](communication.md#workspace-controls)

Save and reporting publication are serialized with Start under the existing
Application lock. An unchanged reporting selection permits saving independent
Web, status or diagnostic preferences during Production. Active sessions keep
their frozen settings.

Confirmed Discard reloads the actual file through this codec, without writing or
undoing requests/results. On any reload/validation failure (including a missing
file before the first Save), the complete draft is preserved. Default settings
can be explicitly saved to establish that initial file. Save/Discard feedback
and actions remain outside the scrolling content.

Communication startup-validation warnings remain in the global feedback until a
validated Communication Save or reload succeeds in that window. Failed operations,
unsaved drafts, runtime connectivity and Recipe Save/preparation do not resolve
them. Confirmed resolution refreshes the feedback immediately and clears only the
Communication warning; other startup warnings retain their existing lifecycle.
Recipe's local status and tooltip exclude Communication warnings while preserving
Recipe feedback and relevant setup diagnostics.

Every saved Communication file requires two flat objects. `reporting` specifies
an `enabled` boolean and explicit `mode` and `protocol` strings. `diagnostic` specifies its own
`protocol`. Save always writes these fields, including when Reporting is disabled.
`web` and `status` are optional. Saving the application defaults produces this
versionless definition.

```json
{
  "reporting": {"enabled": false, "mode": "four_cycle", "protocol": "fins_tcp"},
  "diagnostic": {"protocol": "fins_tcp"}
}
```

An empty top-level object, a missing required field, an unknown or duplicate field, or an
invalid type or range fails validation. This includes old `endpoint` envelopes,
`transport` fields and protocol aliases. Startup reports the issue and preserves
the file for explicit recovery.

The flat `status` section replaces the obsolete `alarm` section. It accepts
`enabled` (false), `protocol` (`fins_tcp` only), numeric IPv4 `host`
(127.0.0.1), `port` (9600), `timeout` (1.0 seconds, at most one second),
`word_address` (alarm read, default 18), `heartbeat_address` (default 46),
`fault_address` (default 47 for an absent status section), and
`running_address` (read target, default 16). A present `status`
section must explicitly contain `fault_address`, even when disabled; other
missing fields use their defaults. All four addresses are independent integers
0–511. No address is derived from another. Booleans, null,
invalid types/ranges and unknown fields are rejected. Heartbeat, fault and alarm
must be distinct. Running must not share either status output word; it may share
the read-only alarm word. When both status and automatic FINS reporting are enabled
on the same host/port, their configured ranges must be disjoint (including the group counter
and the maximum reporting window). Disabled services perform no I/O.

Running uses fixed bit **1** of its configured word: 0 is stopped, 1 is running.
It is a read-only target definition, not a status-service output or a live
measurement. Its word must also avoid the configured FINS reporting window on
the same host/port, including W48/W148 for attributed modes, regardless of either
service's enablement. The existing worker does not read Running. Adding or saving
this field initiates no reads or writes; changing it alone preserves the active
Status connection and alarm observations. Configuration remains editable when
Status is disabled. A future returned bit would not itself prove a PLC interlock,
mechanical state or Recipe parameter application.

Old `alarm` sections, `station` fields, aliases and `status` sections without
`fault_address` are rejected; there is no automatic migration or repair. Developers must update
obsolete development configuration manually. Invalid files remain unchanged
and startup exposes recovery feedback. A validation error confined to a new
`status` section disables that service while other valid sections can load.
An obsolete top-level section invalidates the document. An explicit authorized
Save can publish the reviewed new definition.

Save serializes nondefault status selections with explicit `fins_tcp`,
`enabled`, `word_address`, `heartbeat_address`, `fault_address` and `running_address`.
The exact published bytes, including Running, participate in existing configuration
revision evidence. No runtime heartbeat value, FAULT state or observations are
persisted. The existing Engineer/Administrator
Save/Discard authorization and atomic publication remain authoritative. Save
applies status communication independently of Production Start; reporting keeps
its next-Start boundary. Runtime reservations also protect retiring status
writes and frozen active reporting ranges. See the [status service contract](communication.md#plc-status-service-and-alarm-monitoring).

```json
{
  "reporting": {"enabled": false, "mode": "four_cycle", "protocol": "fins_tcp"},
  "diagnostic": {"protocol": "fins_tcp"},
  "status": {
    "enabled": true, "protocol": "fins_tcp", "host": "192.168.251.1",
    "word_address": 18, "heartbeat_address": 46, "fault_address": 47, "running_address": 16
  }
}
```

The Status card provides one common Protocol/IPv4/Port row, then equal-width
Heartbeat/Fault/Alarm/Running address controls in that order. All four are independently
editable; Running shows `W16.1` by default and edits only the word, retaining `.1`.
The connection and address rows reflow independently when actual content requirements
exceed available width.
The alarm signal table alone collapses. All roles retain read-only observations;
only Engineer/Administrator can publish changes. New alarm observations record
the actual address without station identity; stored History/schema are unchanged.

The [bundled JSON template](../src/capsule_vision/configuration/alarm_definitions.json)
maps bits 0–10 of W18/W118 from the approved equipment signal table dated
2026-09-05. Equipment owners can supply `data/alarm_definitions.json` directly.
When the file is absent, preview and monitor activation read the bundled template.
Existing local files are preserved across software updates. Historical Alarm file
creation events retain their action and target labels in Audit.

A local override supplies a complete `version` and `signals` array
with 1–16 definitions. Each signal has a unique stable `id`, unique word `bit`
(0–15), `category` (`equipment`, `interlock`, `startup` or `software`), and
required `zh` and `en` labels. Each signal can add a `translations` object,
for example `"translations": {"zh-TW": "氣壓低", "de": "Luftdruck niedrig"}`.
Keys use the [exact supported language codes](#files-and-paths). Labels contain
1–128 printable characters and must include non-whitespace text. A repeated
`zh` or `en` must agree with its required field. A missing translation uses
the English label, including when another regional variant has a translation.
Optional boolean `active_high` defaults to true.
IDs start with a lowercase ASCII letter and may contain lowercase letters,
digits, underscores and hyphens (64 characters maximum). The asset is limited
to 32 KiB. Each activation captures one validated file and its SHA-256 digest.
An invalid or unreadable local file leaves the monitor unavailable at activation.
To load an edited file, save monitoring off and then on, or restart with
monitoring enabled. Creating or editing the file leaves the active definitions
in place. Direct file edits carry file provenance without in-app actor attribution.

For manual verification in an **isolated development installation**, use
[standard-11.json](../tests/fixtures/alarms/standard-11.json) (the unchanged bundled
11 signals) and [alternate-6.json](../tests/fixtures/alarms/alternate-6.json)
(six signals, noncontiguous bits, renamed labels, active-low signals and German
labels with English fallback). Do not replace a customer installation's file.

1. Open the isolated installation's `data/` directory in the file manager.
   Preserve any existing
   `alarm_definitions.json` under a separate, unused backup filename outside that
   override path; do not overwrite a previous backup.
2. Copy `standard-11.json` into that installation's `data/alarm_definitions.json`.
   With monitoring disabled, expand the card and refresh its local preview.
3. For live verification, use only an approved isolated FINS/TCP test peer and its
   three distinct WR addresses. Enable Status and Save. Check fault-write ACK,
   heartbeat write and alarm read order, plus the 11 frozen alarm observations.
4. Replace only the isolated override with `alternate-6.json` while monitoring is
   active. The displayed/applied definitions must remain the 11-row snapshot.
   Save monitoring off, then Save on: the new activation must show six rows.
   With a raw zero word, `guard_open` and `low_air_pressure` are active; with
   bits 2 and 5 set and all other bits clear, all six signals are inactive.
5. Save monitoring off before restoring the preserved override. If no override
   existed originally, retain the test copy outside the override path so the
   bundled fallback is restored. A restored file applies at the next activation.

These are explicit manual file operations, not an automatic switching facility.
The focused monitor tests exercise both files against a loopback FINS/TCP peer.

The codecs construct the same immutable protocol-specific endpoint values for
Diagnostics and reporting. Reporting's address/capacity belong to its separate
in-memory settings; this does not add an endpoint envelope to the saved format.

For either FINS protocol (`fins_udp` or `fins_tcp`), `host` defaults to
`127.0.0.1`, `port` to 9600 (1–65535), and `timeout` to 1 second (0.05–30).
UDP alone permits `destination`
and `source` objects: defaults are network/node/unit 0/2/0 and 0/1/0 respectively;
individual routing fields may be omitted, with existing FINS ranges enforced.
TCP rejects persisted UDP routing fields and negotiates its nodes internally.
Switching to TCP and saving drops those fields, without retaining a hidden route.

Both sections also accept `protocol: "modbus_tcp"`. Its optional `host`,
`port`, `timeout` and `unit_id` default to `127.0.0.1`, 502, 1 second and 255.
Unit ID must be an integer 0–255; port/timeout retain the ranges above. FINS
`source`/`destination` and all unknown fields are rejected for Modbus. Diagnostics
rejects reporting-only `base_address`/`enabled`. A diagnostic endpoint never
enables reporting or shares its Unit ID implicitly. Explicit Save removes fields
inapplicable to the selected protocol. For example, default port and
Unit ID are omitted:

```json
{
  "reporting": {"enabled": false, "mode": "four_cycle", "protocol": "fins_tcp"},
  "diagnostic": {"protocol": "modbus_tcp", "host": "192.168.1.20"}
}
```

Holding Register addresses are zero-based, independent of FINS DM/WR. Watch
groups remain session-only and are never implicitly converted by a protocol edit.

Reporting accepts `base_address`. Its required `mode` is one of `per_cycle`,
`single_cycle` and `four_cycle`. The Qt Merge choices 0, 1 and 4 map
directly to these values. The other displayed counts are disabled. No numeric
group-count field is persisted. Single- and four-cycle modes are saved explicitly and
require `protocol: "fins_tcp"` with base 49 or 149, even when disabled. Enabled
single-/four-cycle Start additionally requires Basler. Counter reads use base−1, bitmap
writes base+1 and commit writes base. Selecting either group mode never enables reporting
or replaces an endpoint/address automatically. Obsolete `w48_observe` and
`w48_active` values are invalid: no compatibility interpretation, migration or
file replacement occurs on load. Replacement is an explicit stopped-environment
maintenance/recovery action. See the [reporting contract](communication.md#four-cycle-reporting)
for attribution, register ownership and field acceptance.

Per-cycle FINS defaults to 49 (integer 0–508, WR area). Modbus has **no default base**:
it must be explicitly supplied as an integer 0–65532 whenever reporting is enabled.
A disabled Modbus definition may omit it for later completion. Present null,
invalid types and out-of-range bases are rejected. Save always retains an explicit
Modbus base, including 49; it is never interpreted as the FINS default.
Sequence is at base; bitmap words start at
base+1. A 30-channel session writes two bitmap words and never base+3; 36 channels
writes three. The four-register window must fit the protocol's address space.
Modbus initializes through FC03, writes bitmaps through FC16, and commits through
FC06 only after validated bitmap ACK and attribution. Save only changes
future Starts; active settings/address range stay frozen. Queue limits and channel
bit mapping are not settings. Defaults retain W49–W52 behavior.

For example, an enabled Modbus reporting selection with default port/timeout/Unit
ID serializes as:

```json
{
  "reporting": {"enabled": true, "mode": "per_cycle", "protocol": "modbus_tcp", "base_address": 100},
  "diagnostic": {"protocol": "fins_tcp"}
}
```

Save retains nondefault endpoint and service settings even when a service is
disabled. Reporting and Diagnostics may use different protocols.

```json
{
  "reporting": {
    "protocol": "fins_tcp",
    "mode": "per_cycle",
    "host": "192.168.251.1",
    "enabled": true,
    "base_address": 120
  },
  "diagnostic": {
    "protocol": "fins_udp",
    "destination": {"node": 7}
  },
  "web": {"enabled": true}
}
```

`web` accepts only `enabled` (default false), `host` (default 127.0.0.1) and
`port` (default 8765). A file containing the retired `web.interval_ms` fails
validation. Remove that key explicitly to load the file. The host must be
127.0.0.1 or a specific unicast IPv4. Saving/reloading preserves
unavailable adapter addresses; actual service startup checks local assignment and
subnet validity. There is no DNS, wildcard fallback or automatic IP substitution.

A missing file leaves Reporting, Web and Status disabled, without blocking valid
Production startup or creating a file. Connections shows **Defaults · not saved**;
reporting initially selects `four_cycle`, FINS/TCP and W49, disabled. Diagnostics
also initially uses FINS/TCP at 127.0.0.1:9600 with a one-second timeout, as does
the reporting endpoint. Explicit engineering launchers retain their per-cycle
defaults. The initial Web endpoint is 127.0.0.1:8765. These are editing defaults,
not a saved Production destination. Camera source mode never selects a PLC endpoint.
No PLC connection or reporting activity starts merely from loading initial values.
Explicit Save establishes the file; Discard cannot reload a nonexistent file and
preserves the draft with feedback. Valid files restore their exact saved
settings, including enabled Web and PLC status communication, without rewriting them.
Invalid top-level files produce visible recovery feedback and leave Reporting,
Web and Status disabled. An authorized Save can replace the file with reviewed
settings. Diagnostics requires a successful explicit Reload after a startup
validation error. If a saved Web address is no longer assigned or its port
cannot bind, optional service startup fails visibly
without changing the file or invalidating Production readiness.

Restored reporting selection is frozen at the next Production Start, never a
connection or authorization to transmit at startup/warm-up. Runtime observations,
ACKs, watches and current counters are not persisted as Communication settings.
Terminal Production results have separate History storage.

Saving Web network settings leaves the running service in place. Web Power
publishes the enabled flag before requesting a runtime change. A failed write
prevents that request. A failed startup leaves the saved flag intact and the
runtime reports FAILED. The next launch restores saved enablement. Connections
shows the running settings and URL separately from saved and draft values.
[Web recovery and Apply/Restart controls](communication.md#workspace-controls)

## MachineLayout

`data/machine.tsv` is UTF-8 tab-separated text with exactly this header:

```text
channel	x	y	width	height
1	0	0	176	960
```

The example shows one row; a valid table requires exactly 30 or 36 data rows.
Channels must be unique and contiguous 1..30 or 1..36. All five cells are unsigned
ASCII decimal integers; width/height and ChannelId are positive. Headers, column
counts, malformed numbers, blank data rows, duplicate/missing/out-of-range channels
and invalid ROI geometry are rejected. UTF-8 with or without BOM is accepted.
Reads use explicit ChannelIds regardless of row order; Save writes ascending IDs.
The resulting immutable layout is canonical CAM1..CAM5/CAM6 with six slots each:
`camera_index = (channel - 1) // 6 + 1`, `slot = (channel - 1) % 6` and
`camera_id = CAM{camera_index}`. CameraId and slot are not separately persisted.
An in-memory machine definition with a contradictory mapping/order is invalid;
mirrored spatial arrangements use explicit ROI coordinates without remapping IDs.
There is no JSON MachineLayout loader or fallback to `data/machine/machine.json`.

ROI origins are nonnegative integers and sizes positive integers in original
image coordinates. Overlap is allowed; actual reference/input dimensions supply
bounds validation. No silent clamping is performed. Saved MachineLayout is the
sole persisted geometry authority: Recipes cannot override it, and opening or
refreshing Vision never replaces or repairs saved geometry.

With no valid saved MachineLayout, Vision restores five or six selected cameras
only from an explicit, canonical CAM1–CAM5 or CAM1–CAM6 CameraSources set; otherwise
it retains the six-camera default. This selection supplies no ROI geometry and
does not imply readiness. A valid saved MachineLayout remains authoritative.
CAM1–CAM5 are required; removing/restoring CAM6 selects 30/36 channels.
Each new camera initializes once from actual Folder/imported/captured
pixels or observed connected dimensions: boundaries `floor(i*W/6)`, i=0..6,
partition the full width, with y=0 and height H. Width must be at least six pixels.
Without dimensions, geometry stays uninitialized. This is an editable template,
not calibrated geometry; changing references never replaces initialized ROIs.

Vision keeps six configuration positions. An unconfigured CAM6 is not an offline
configured camera. While stopped and disconnected, its minus action confirms
removing CAM6 geometry/source from the draft; explicit Save persists the edit.
Production re-selection prepares the changed camera set. No automatic backup is
created. On an existing saved machine, its plus
action copies only the current CAM5 draft's six ROI rectangles into independent
CAM6 values, preserving slots 0–5
and assigning CH31–CH36. CAM1–CAM5 are unchanged; CAM6's Folder path and Basler
serial remain empty. This is an editable starting template, not verified calibration;
actual CAM6 image/dimension bounds are still validated without clamping. Nothing is
persisted or activated by + alone. Before the first MachineLayout Save, restoring
CAM6 instead leaves geometry uninitialized until its own dimensions are known.
Incompatible channel numbering on removal fails instead of being remapped.
MachineLayout count changes do not depend on unrelated Recipes or Model resolution.
Production preparation still resolves the selected Recipe's Model and verifies its artifact
before replacing the candidate.
Discard reloads actual persisted files, including after partial multi-file saves;
inconsistent saved MachineLayout/CameraSources fail without replacing the draft.

## Model identity and storage

A managed Model's directory name is its sole persistent ID. `model.json` requires
exactly `display_name`, `expected_sha256` (64 hexadecimal digits) and `module_id`.
There are no persisted `model_id` or `model_path` fields. Loading constructs the
existing typed Model identity and absolute artifact path to the owning directory's
`model.vimosln`; missing artifacts/SHA mismatches still fail preparation. Production
preparation reads current saved Model metadata independently of the editor registry.
Recipe catalog Refresh discovers Model/Recipe metadata without choosing a first
entry. Discovery never initializes an engine, copies an artifact or creates a cache. Explicit-path
tools accept any `<model_id>/model.json` using this same contract, without requiring
the normal application's `data/` root. They do not accept the old JSON schema.

Model/Recipe IDs are exact safe single filename components, independent of display
names. Separators, traversal, Windows reserved/invalid names, control characters,
leading/trailing whitespace and trailing dots are rejected, not trimmed or repaired.
Case variants are not aliases; ambiguous casefold collisions cannot be selected.
Metadata-file symlinks and managed Model directory symlinks are rejected.

Recipe's Model row offers Import, Rename and Delete, alongside Prepare TensorRT
cache and its session-only result observation. File-import and acceleration icons
keep those actions distinct; labels remain available through tooltips/accessibility.
Import reads supported segmentation metadata through the SDK adapter without an
engine/GPU module, on the existing background IO slot. It hashes/copies into a
private sibling staging directory, verifies the copy and requires a module choice
when several segmentation modules exist. A single module is selected automatically.
Only a complete validated directory is published. Cancel/failure cleans the owned
unpublished copy; failed cleanup reports its path rather than claiming success.
Import makes the Model selectable without changing an unsaved Recipe or applying it.

New Model IDs use the first 12 lowercase SHA-256 digits. Duplicate full digests or
identical managed artifact bytes are rejected regardless of old ID/module. An
occupied prefix (including invalid entries) extends only the new ID to 16, 20,
etc. digits. Existing IDs/directories are never renamed or overwritten.
Rename changes only `display_name`. Delete requires confirmation, no saved Recipe
reference and no candidate/active reference or unfinished native owner. Deletion
checks each Recipe JSON's root `model_id` independently of full Recipe validation:
an exact matching string blocks deletion even if other fields are invalid;
a different string, absent field or null does not. Unrelated field errors do not
block deletion when that reference is unambiguous. Unreadable/unparseable files,
non-object roots, invalid reference types and duplicate JSON keys block deletion
with the Recipe path reported. All reference checks finish before any Model or
cache removal. Normal catalog discovery and full Recipe validation are unchanged.
Deletion removes only that managed Model directory, including its own cache; the
external imported source and other Models are untouched.

There is no cache inspection or clear action. Cache file presence does not establish
successful initialization. Model file operations reject live native ownership;
Start/preparation cannot race admitted management work, and Close waits for its
actual completion. Recursive
operations reject symlinks/junctions/external paths instead of traversing them.
Model management tooltips and confirmations follow the shared Qt language
coverage and fallback rules above.

## Recipe

The `<recipe_id>.json` filename stem is its sole persisted identity; `recipe_id`
is not a JSON field. Only `display_name` is required. Optional fields are `model_id`,
`product_code`, `defaults`, `capsule`, `process_parameters` and
`image_archive`. A nonempty `model_id` selects that exact Model; there is no global
Model, inheritance or first-Model fallback. Save validates the Recipe's structure
and persistence identity, so a missing or unresolved Model reference can remain
saved. Production preparation rejects it without replacing the current candidate
or active session. Referenced artifacts must still pass path/SHA/module validation.
Persistence and preparation have independent outcomes; preparation failure keeps
the saved definition available for completion. Selection, preparation and
activation are defined under [editing and persistence](#editing-and-persistence).
`camera_overrides` and `channel_overrides` are unknown fields and are rejected,
including empty arrays. They are never ignored or migrated.
Renaming changes only `display_name`, never the ID/path. Save writes the unchanged
selected target; New/Duplicate creates a separate Recipe identity.
New/Duplicate drafts propose `YYYYMMDD-XXXXXXXX` IDs using the local creation date
and eight lowercase Base32 characters from secure random bytes. Case-insensitive
collisions allocate a new suffix. First Save atomically publishes a complete file
without replacement; a late identity collision reallocates only the still-uncreated
generated object. Other IO errors are not retried. Once saved, identity remains
stable across renaming, Model/parameter edits and later Saves. No identity sidecar
is written; old valid Model/Recipe IDs remain supported without migration.
External definition changes, invalid/ambiguous target files and identity conflicts
require explicit reload/repair. Invalid unrelated files do not block Save,
preparation or Delete. Explicit Save may create a missing Recipe directory; atomic
replacement still uses a closed, flushed/fsynced same-directory temporary file.
Delete protects current candidate/active and persisted applied identities and
refuses an externally changed selection. No operation implicitly selects another
Recipe or updates an active session.

Default-valued optional groups/fields are omitted on explicit Save. For example,
`data/recipes/sample.json` containing `{"display_name":"Sample"}` is a complete
saved definition but cannot be prepared without selecting a Model. Default ViMo settings are enabled
and required with no exclusions; Size/Color and archiving default to disabled.
Changed settings remain explicit even when their check is disabled.

Recipe `defaults.vimo` defines one shared policy for every configured camera and
channel. Missing or null `enabled`, `required` and `disabled_labels` fields
default to enabled, required and an empty exclusion list. Optional `minimum_areas` is a
JSON object mapping exact, case-sensitive labels to nonnegative integer pixel
areas, for example `{"Dent":85,"Hair":37}`. An omitted label, an omitted mapping
or a zero value adds no area filter. Save omits zero entries. A null mapping or
a non-integer area is invalid. After label and Occupancy gating, a representative
with SDK Mask Area equal to its minimum qualifies. The active model's native
cutoffs still govern which regions reach Inspection. See
[Inspection and results](architecture.md#inspection-and-results).

`capsule` has uniform product-level Size/Color settings, without camera/channel
overrides or a configurable `required` switch:

| Fields | Values / omitted defaults |
| --- | --- |
| `size.enabled`, `color.enabled` | boolean / false |
| `size.target_length` | positive integer pixels / 1 |
| `size.length_tolerance` | nonnegative integer pixels / 0 |
| `color.target_hue` | integer 0..179 / 0 |
| `color.hue_tolerance` | integer 0..90 circular distance / 0 |

Omitted child objects/fields use these defaults; explicit null objects are invalid.
Enabled Size/Color are required checks, subject to the explicit confirmed-EMPTY
skip. Occupancy is always on and has no persisted switch/threshold fields. Recipe
ROI, old presence/blob and old per-check color fields are rejected. There is no
automatic Recipe migration or threshold fitting.

Size uses a fixed foreground rule over the complete Channel ROI. A pixel is
foreground when any BGR component is strictly greater than 40. Size measures the
selected body's vertical span between its top and bottom pixel centers in the
original image, equal to its bounding height minus one.
Each logical view needs valid evidence and compares that span with Target Length,
inclusively within Length tolerance. Existing saved `target_length` and
`length_tolerance` values apply directly. Body
assignment uses the complete Channel ROI, allowing a small cross-divider tail and
rejecting ambiguous ownership. See the
[inspection contract](architecture.md#inspection-and-results).
Legacy `target_width`, `target_height`, `width_tolerance` and `height_tolerance`
are rejected with explicit guidance, including on disabled Size definitions.
An engineer must explicitly replace these fields with calibrated Length settings;
old W/H targets are never reinterpreted. Loading does not rewrite or delete files.

### Process parameters

Recipe `process_parameters` is an optional flat object of stable parameter IDs to
integer overrides, for example `{"running_speed":120,"reject_compensation":0}`.
Omitted IDs mean no override; an omitted or empty object means none. Explicit zero
is retained. Unknown IDs, booleans, fractions, nulls and values outside the resolved
device catalog's range are rejected. Save stores no address, group, unit, enable
flag or activation mode. These are raw values, with no scaling or unit conversion.
Loading and editing retain immutable configuration values. Explicit Production
selection prepares the saved Recipe and admits the separate
[process application](communication.md#process-parameter-application)
for Operator or higher. Saving a Recipe does not initiate either operation.
Startup candidate restoration is read-only, including with Operator auto login.
Omission never restores a PLC default.

All catalog parameters are signed 32-bit DINT definitions occupying two consecutive
DM words. Addresses below are the first word; the on-demand preview decodes the
low word first, with each individual FINS word in network byte order. Confirm
this device word order with a known-value field test before hardware acceptance.
The built-in catalog has these 17 parameters, in original electrical-address order:

| ID | Group | Starting DM address | Range |
| --- | --- | --- | --- |
| `running_speed` | Speed | D102 | 0..150 |
| `rotation_speed` | Speed | D108 | 0..600 |
| `photo_phase` | Photo | D114 | 0..36000 |
| `reject_phase` | Reject | D122 | 0..36000 |
| `reject_compensation` | Reject | D124 | 0..1000 |
| `lift_valve_open_phase` | Lift valve | D130 | 0..36000 |
| `lift_valve_close_phase` | Lift valve | D132 | 0..36000 |
| `lift_valve_open_compensation` | Lift valve | D134 | 0..1000 |
| `lift_valve_close_compensation` | Lift valve | D136 | 0..1000 |
| `drop_valve_open_phase` | Drop valve | D138 | 0..36000 |
| `drop_valve_close_phase` | Drop valve | D140 | 0..36000 |
| `drop_valve_open_compensation` | Drop valve | D142 | 0..1000 |
| `drop_valve_close_compensation` | Drop valve | D144 | 0..1000 |
| `extend_valve_open_phase` | Extend valve | D146 | 0..36000 |
| `extend_valve_close_phase` | Extend valve | D148 | 0..36000 |
| `extend_valve_open_compensation` | Extend valve | D150 | 0..1000 |
| `extend_valve_close_compensation` | Extend valve | D152 | 0..1000 |

Normal startup resolves the optional `data/process_parameters.json`. Only an absent
file selects the built-ins; an invalid/unreadable file produces a Recipe catalog
diagnostic, without fallback repair or rewriting Recipes. Explicit configuration
APIs default to the built-in catalog and accept a resolved catalog when needed.
The optional catalog has only `overrides`, `parameters` and `groups`:

```json
{
  "overrides": [
    {"id":"running_speed","labels":{"en":"Line speed","zh":"线速度"},"maximum":150}
  ],
  "groups": {"feeder":{"en":"Feeder","zh":"供料"}},
  "parameters": [
    {"id":"feeder_speed","group":"feeder","labels":{"en":"Feeder speed","zh":"供料速度"},"address":180,"minimum":0,"maximum":100}
  ]
}
```

An override targets one built-in ID and may replace `labels`, `address`, `minimum`
or `maximum`; ID and group cannot change. Label entries merge with built-in English
and Chinese. Each parameter has one explicit starting `address`; there is no station
selector or derived second address set.
Each extension requires all six fields shown above. Its group is one of `speed`,
`photo`, `reject`, `lift_valve`, `drop_valve`, `extend_valve`, or a new ID declared in
`groups`. New group/parameter labels require nonempty English and may include any
supported language code; missing languages fall back to English. Built-in editor
captions and preview guidance follow the shared Qt language coverage above. The
feeder illustrates an optional extension to the built-in catalog.

IDs use 1–64 lowercase ASCII letters/digits/underscores, starting with a letter.
Each starting address is an integer 0..65534. The occupied two-word ranges
must not overlap anywhere in the catalog. Ranges must fit DINT and have
minimum <= maximum. Duplicate IDs/JSON keys, unknown override targets/fields,
malformed translations and catalogs larger than 64 KiB are rejected. Built-in slots
retain their original address order after overrides; extensions sort by their
configured address, then ID. No ordering, visibility or widget-layout
fields are supported. Definitions do not authorize machine operations.

The editor retains the catalog snapshot used to load its draft. A changed catalog
requires explicit reload before Save, Duplicate or preparation; invalid saved
values remain errors and are never dropped, clamped or repaired. Production
preparation also verifies that its saved definition/catalog did not change during
preparation. Existing prepared metadata remains unchanged. Catalog files are
external device configuration, not editable or watched by this card.

The collapsible Process Parameters card sits after Image Archive and before
Model information. Its compact header shows **Process** / **工艺参数**, a count
such as **Overrides 3** / **覆盖项 3**, View PLC and a separate disclosure in both
states. The count describes the explicit overrides in the current Recipe draft.
Full meanings remain in tooltips and accessible names. Expansion uses a directional
indicator without a selected header fill; keyboard focus remains visible.

Built-in mechanisms display in Lift, Drop, Extend, Speed, Reject, Photo order.
Concise built-in captions retain full valve/field meanings in tooltips and
accessibility; device-supplied labels remain unchanged.
Fields within each mechanism retain catalog order; additional
mechanisms follow their catalog order. This presentation does not reorder the
device catalog. Mechanism groups use two field columns and reflow with actual
available width/font metrics: ordinarily two group columns at 1080 logical width
and three at 1920. One text field per parameter accepts an integer, including
permitted negatives; blank or a
standalone `-` omits that override, with a subtle dash placeholder. Save rejects
malformed/out-of-range input without clearing it. Tooltips/accessibility expose
the full group/name, range and DM word pair. Engineer/Administrator retain
ordinary Save/Discard/New/Duplicate permissions; other roles can read/copy values.

With the card expanded, an Engineer/Administrator may hold **View PLC** (mouse or
Space) for a fresh background observation. The same value slots temporarily show
read-only PLC readings, distinguished by the held View PLC action and value-slot
styling. Loading/unavailable feedback remains visible; successful readings do not
add a redundant read-only header caption. Full observation meaning and target
details remain in tooltips/accessibility. Original editor text, omitted overrides,
dirty state and Save/Discard
remain independent. Release, focus loss, navigation, collapse, session change or
Close restores the Recipe view immediately; late results cannot reopen it. Failed
reads never substitute a previous observation. There is no polling or readback
into the Recipe, and a successful read does not mean a Recipe was applied.

View PLC and automatic application use the saved Status FINS/TCP endpoint even
when Status is disabled, never an unsaved draft or the Diagnostics endpoint.
No additional endpoint editor is presented in Recipe. The strict configuration
rejects obsolete `process_station` and catalog `addresses` fields; no compatibility
mapping or migration is performed. Historical alarm station evidence and explicit
reporting base addresses are unrelated and remain unchanged.
An absent/unreadable/invalid preferences file or changed process catalog rejects
preview/application without blocking Recipe editing or successful Save. Existing
FINS DM transport limits (0..32767, complete pairs) are validated before requests;
a catalog address outside that supported range cannot be read or applied.
See [preview ownership and limits](communication.md#process-parameter-preview) and
[application admission and verification](communication.md#process-parameter-application).

### Image archive settings

`image_archive` optionally contains `root_directory` (string, omitted default `""`)
and independent booleans `save_ok`, `save_ng`, `save_error`, `save_empty` (all
default false, including a missing `save_empty` in older archive settings).
Existing Recipes therefore record nothing. Any nonempty root must be a valid
absolute directory path; enabling any switch requires one. Saving validates its
syntax without creating directories or certifying permissions/free space. Runtime
write failures are observable separately from inspection and PLC results.
In four-cycle reporting, `save_ng` archives all four actual exposures of a camera
with a final-NG channel or a final-OK channel with a recorded Mask Area exclusion.
An unattributed group supplies no group-based request. Other modes evaluate
`save_ng` per camera/Cycle. OK, ERROR and EMPTY always use the individual
camera result. Overlapping switches share one original PNG.
The Image Archive card edits only this Recipe draft. Its four labeled switches
share a row with the directory and its actions in both workstation profiles.
Label/padding clicks toggle the whole condition control. Browse selects a
directory and Open Folder opens an existing directory without creating it.
Save, Discard and lifecycle editing locks use the ordinary Recipe workflow.
Only the immutable successfully started Basler session records images; Folder
Replay, warm-up, tuning and snapshots never record Production archives.
See [archive ownership and output](architecture.md#image-archiving).

## CameraSources

`data/camera_sources.json` stores camera identities directly at the root:

```json
{
  "CAM1": {"folder": "../images/cam1", "basler_serial": "12345678"},
  "CAM2": {"folder": "../images/cam2"}
}
```

Keys are exact identities, not array positions or enumeration/serial order.
Each row optionally contains `folder` and `basler_serial`, defaulting to empty
strings. Optional `mode` defaults to `folder`, `loop` to true and `target_fps` to
8.0; Save omits default-valued fields. Serials must be empty or ASCII digit text.
Invalid present values, duplicate/unknown keys, arrays, embedded `camera_id`,
`source_type`, the obsolete `cameras` envelope and versioned envelopes are rejected.
There is no fallback to `data/sources/camera_sources.json`.

Missing entries, including `{}`, are valid incomplete saved definitions.
Vision presents missing configured cameras with blank fields. Before the first
valid MachineLayout Save, explicit Vision Save records every selected camera
entry, including empty Folder/serial fields, so the provisional selection is
unambiguous. Successful source publication confirms that selection without
clearing partial ROI edits or creating `machine.tsv`. A subsequent unsaved count
change remains dirty; failed source publication does not confirm it. With a saved
MachineLayout, only an explicit source edit adds a missing camera entry.
Opening/browsing never fills or rewrites sparse or invalid definitions.
References outside the current MachineLayout are rejected when applying it.
Basler preparation/connection/Start requires the complete configured camera set
and distinct nonempty serials, resolved in MachineLayout order. Folder definitions
with missing/unavailable inputs may remain READY with a warning; Start preflight
rejects them before engine creation. Saving is not proof of source readiness.
Vision Save can persist an incomplete Basler mapping. Production preparation and
Connect reject it independently; Save never replaces the previous candidate.

Folder paths resolve relative to the new JSON's parent (`data/`); for example,
`../images/cam1` selects entry-relative `images/cam1`. No old base-directory
substitution is attempted. Folder and serial values survive mode changes, even
when inactive. No automatic scanning, identity inference or mapping repair occurs.

`loop` is boolean; FPS is finite/positive. They pace Folder Replay only. Stored
Folder paths are retained across mode changes but are not shown or used as
independent references in Basler mode. They may be empty. Vision Connect all uses
saved mappings. Production Start connects a DISCONNECTED source using the prepared
candidate's validated captured mapping, or reuses a CONNECTED source only when
camera identities, serials and actual dimensions satisfy that candidate. It then
validates ROIs and warms ViMo with synthetic BGR before activation. Busy connection
states, source FAULT and mismatched connections require explicit recovery, not a
second SDK owner or automatic retry.
Switching mode preserves both folders and serials. Disconnect before changing
source mapping/mode; Recipe/Batch/page changes do not disconnect cameras.
Live source keys are `basler:<serial>`; Folder keys are lexical normalized paths.
Vision preview is temporary and starts only from its Capture button. It reads
the selected camera on the existing connection without changing saved settings.

Loading, browsing and Production Recipe selection do not rewrite source files.
Explicit Vision Save writes the versionless definition atomically. This is source configuration,
not Recipe/ROI data.

## Editing and persistence

Configuration owns the Recipe/Model catalogs and Recipe, MachineLayout and source
drafts. Application coordinates Recipe editing and preparation; Qt presents these
owners without becoming the authority for saved or active configuration.

Recipe stacks Recipe management, Image Archive,
[Process Parameters](#process-parameters), Model information and traditional
Size/Color inspection rules with one shared Image Tuning workspace in the bottom
card. Cards share Communication's surface, border, corner radius,
12-logical-pixel insets and inter-card spacing, with 44-logical-pixel minimum
action rows. Model identity and its existing actions align on one row.
Identity fields are captioned Recipe name and Product code. The archive row uses
Save images and a short Folder placeholder; PNG remains explicit in its tooltip
and accessible description.
New/Duplicate, explicit selection, metadata and
model selection retain their drafts. Reload remains a catalog-refresh action,
including external new/repaired files; it is distinct from Discard. Model selection is explicit even with one registered Model; an unset or unknown
reference remains visibly unavailable until selected. The compact Model selector shows its display name and
configured SHA-256 prefix; its tooltip exposes the full ID/hash, not a runtime
verification claim. Each defect label has a checkable button and an adjacent
field for its minimum SDK Mask Area. A single inline caption, **Min area · px²**
(**最小面积 · px²** in Simplified Chinese), precedes the first pair whenever
area inputs are visible. Each pair wraps together. Each field's tooltip and
accessible name identify its label, measurement and unit.
There is no filter popup, technical-details or
policy-summary panel. The summary cards use their content's natural height;
one enclosing scroll area updates on wrapping/content/language changes and scrolls
only when needed. The bottom inspection card and shared image viewport stay outside
that compact scroll area, use the remaining height and keep Save/Discard accessible.
Tab order follows the displayed sections, including asynchronously loaded labels
and fields rebuilt by an explicit catalog reload. Archive OK/NG/ERROR/EMPTY
buttons remain independent multi-selections in the compact archive row.
Opening Recipe reads the selected segmentation module's complete
`ModuleInfo.features` catalog through the inference adapter, off Qt dispatch.
Changing the selected Model or its registry definition clears the old label
controls immediately. Selection changes within one Qt event-loop turn share a
single pending read. After a busy editor or an earlier reader settles, the
visible page reads the latest selection. Returning to the same Model can reuse
its in-flight read. The page owns one metadata worker and publishes a catalog
only when the request's Model definition still matches the displayed selection.
Metadata IO does not occupy preparation or gate
Start; Close observes actual job termination before detaching delivery. It
hash-checks a memory snapshot before SDK metadata loading; no inference module,
pipeline or cache is created. Missing/invalid metadata reports an error without
offering an inferred catalog. Guest and Operator can read the saved selections
and minima. Engineer and Administrator can edit them in the Recipe draft.
The checkbox controls participation independently of its stored minimum.
Blank or zero restores the default minimum for that label. Previously saved
out-of-catalog exclusions and minima remain available in the tooltip and survive
Save. A failed metadata read preserves the draft policy. Reload or reopening
Recipe retries the read. Recipe Save, Discard, preparation, activation and
runtime editing locks govern these changes. MachineLayout supplies the channel
identities and ROI geometry.

The Model selector row also offers **Prepare TensorRT cache**, independent of
Recipe Save. It submits the selected immutable Model identity to the
[application owner](architecture.md#inference); the UI requests initialization only,
so neither connected cameras nor Folder inputs are needed. The adjacent status icon
shows unknown, preparing, succeeded or failed with localized accessible names.

When the latest failed request matches the selected Model, Engineer and
Administrator see **Model cache preparation failed** beneath the Model selector.
Its tooltip and accessible description retain the full recorded exception type
and message as literal text. The caption remains visible when no detail was recorded.
A retry, a different Model or loss of engineering access clears this feedback.
Returning to Recipe or reselecting the Model shows the failure while it still
matches the current observation.

Preparation can take minutes. Close waits asynchronously for native work and cleanup,
and Start is unavailable while preparation owns resources. Recipe selection and editing
retain their existing stopped-state rules.

Status is a bounded, session-only observation of the latest request, never inferred
from cache files or restored on launch. Success requires initialization and actual
worker cleanup. Preparation performs initialization without sample inference;
it does not certify
permanent cache validity, activate a Recipe or replace Production warm-up. The
operation never saves/discards drafts, changes sources, produces counters/results
or reports to PLC. SDK artifacts remain opaque; no delete/rebuild policy is added.

Occupancy stays always on. Size and Color share one horizontal row, each using
approximately half its width for a checkable title, draft summary and disclosure.
The summary/disclosure opens, switches
or collapses tuning without enabling the check; the title button changes only
enablement. Both checks may be enabled, with only one tuning panel visible and
no second Collapse action or nested tuning card.
Switching panels reuses
the same frozen image and cached measurement ownership. Camera selection, Fit,
Refresh, numeric parameters and image sampling remain draft-only, with no
production admission, counters, source commands or activation. The former separate
Tune page and duplicate enablement controls are removed. Size and Color summaries
use actual draft limits: `L <target> ± <tolerance> px` and
`H <target> ± <tolerance>` for circular Hue. Size places its numeric target,
Sample Length action, numeric tolerance and convenience slider on one row.
Full localized parameter names remain in tooltips and accessibility labels.
Numeric editing preserves the configuration's positive integer target and
nonnegative integer tolerance without imposing a new maximum. The slider expands
to represent existing tolerances; values beyond its native integer range remain
editable numerically without being clamped into the draft.

Color starts its tuning row with the compact numeric H control, followed by the
target swatch, image sampling action, tolerance caption and slider.
It edits draft `color.target_hue` as an integer from 0 to 179, with one-unit
circular stepping (179 to 0 and 0 to 179) and precise typed entry. Manual edits and
successful image sampling synchronize the same control, target swatch, summary
and cached-evidence preview. They leave tolerance, enablement and Size settings
unchanged and never Save or activate the Recipe. Programmatic refresh, language
changes and mode switches do not create draft edits or repeat measurement.

Sample Length uses the median of vertical pixel-center spans from valid views
measured on the current frozen reference with the production Size foreground rule.
It rounds the median to the nearest integer (ties to even), with a minimum
target of one pixel. Failed rows and invalid or
missing views contribute no sample; a valid view does not require its companion
view to be usable. Sampling changes only draft `target_length`, leaving tolerance,
enablement and the saved/active Recipe unchanged. No eligible evidence leaves the
target unchanged with concise feedback. Sampling and threshold edits reuse cached
measurements rather than measuring the image again. These manual edits do not
alter the production requirement to judge both views.

On first selection, Folder tuning reads the camera's first decodable image in the
normal deterministic Folder order. Previous/Next and the image selector browse
that Folder without wrapping; Refresh rereads the selected image, not the next.
Basler tuning instead uses a frozen display frame matching the camera and current
source key, without acquisition or a Folder fallback. Temporary image import is
available in both modes. The image file chooser uses the interface language for
its import caption and image filter label. Each camera retains one selected frozen reference while
tuning remains open; new display publications and switching Size/Color never
replace it. Import/selection/Refresh are explicit changes. Closing tuning releases
its references. IO and measurement share one bounded background job; stale work
cannot attach pixels or measurements to another camera.
The centered image selector reports actual pixel dimensions, `— · W×H` for known
dimensions on a blank canvas, or `ROI ≈` for schematic ROI extents when neither
is available. Short localized image-state descriptions remain accessible;
the tuning canvas retains the detailed standalone-check scope tooltip.
Schematic extents never become measured image bounds or evidence.
Image tools reuse Vision's icons, whole-group wrapping, Fit and 1:1; Recipe
management icons retain localized names/tooltips and the existing confirmations.

Click an upper/lower view in the current image to select its camera, ChannelId
and view. A single detail area beside the parameters shows the measured vertical
Length in whole pixels with configured limits, or actual Hue (`H`) with target
and circular tolerance. View status uses the existing judge's reasons for the
selected check and view. It provides advisory tuning evidence. Image overlays show compact check
judgments, body outlines and a selection highlight without repeated Length
captions. The vertical measurement line joins the top and bottom pixel centers at
the body's horizontal midpoint. It remains visible across the logical divider
while retaining the owning view identity. The control row reserves height for both
modes' localized explanations so the shared viewport remains in place when
switching Size/Color. Target and tolerance edits rejudge cached evidence. Mode
switches retain the selection, while new images or camera changes clear it. Details follow
the selected view of the current frozen reference.
Tune distinguishes disabled checks, unavailable or pending evidence, localized
execution errors and content NG. Scalars show measured values, with `—` marking
missing measurements. Tune does
not collect Occupancy evidence or infer EMPTY from a missing body. Routine
always-on/unavailable explanations are omitted from Qt presentation; actual
production Occupancy state/evidence and technical errors remain available. This
does not change Size/Color judgment or the production EMPTY skip contract.
Routine tuning scope/success and selection-invitation prose is omitted; the scope
and selection instructions remain in static parameter/canvas tooltips. The canvas
does not aggregate changing per-channel diagnostic text. Selected-view judgment
and localized reasons remain visible without raw measurement-error tooltips. Without a selected
view, a disabled check shows its localized short status. Unavailable sample
feedback follows the current language and retains the selected reference and draft.
Selected-view feedback translates existing missing-body, unusable-color
and tolerance reasons; exact evidence remains in the existing preview results. Missing reference,
pending measurement, technical ERROR and disabled checks remain distinct; a valid
image without usable measurement evidence keeps its existing NG and `—` values.

Recipe Discard beside Save confirms reloading the selected Recipe from its
actual saved file. Read/identity/validation failure preserves the current draft;
MachineLayout and sources are independent. Delete requires a confirmation naming
the saved Recipe and ID, refuses active/candidate references and the normal app's
persisted last-applied ID, and fails closed on unreadable preferences. The catalog
only deletes the unchanged selected Recipe file inside its directory. It never
deletes shared models/images. Success clears selection explicitly without choosing
another Recipe or modifying application references. Runtime editing locks apply
again when confirmed, and persistence errors stay observable.
Cameras owns source setup and canvas-first Machine ROI editing. Apply ROI,
Common size and Distribute evenly reject invalid bounds atomically.
Cameras places the source controls at the leading side of the ROI editor when the
landscape workspace has room for a usable source column and the image toolbars.
At 1920×1080 the column is about 420 logical pixels wide. Cards appear in
configured order and scroll vertically when needed. The rounded Folder/Basler
switch stays above the cards and moves its selected thumb without animation.
Loop/FPS or connection/discovery controls align to the trailing edge when they
fit beside the switch and wrap below it otherwise.
Portrait and narrower workspaces keep the cards above the editor in two columns,
or three when at least 1092 logical pixels are available for cards. The layout
is independent of reference image aspect ratio and retains the selected camera,
reference, ROI and pending edits across resizes. Camera headers use the same
icon and numeric identity as Production, with full localized names in accessibility
text and tooltips. Selecting a card header displays that camera. The inline Folder
path, Browse action and device selector edit their own camera's source draft
while preserving the displayed camera.
Basler serials are selected from discovered devices, not entered manually.
Undiscovered saved assignments remain visible and unchanged; discovery never
auto-assigns or clears them. Devices used by another card cannot be assigned twice;
clear the previous assignment explicitly before moving one. Device model/serial,
connection state and actual dimensions are shown only where observed.
Connected serial/model/dimensions come from the application-owned connection
snapshot and survive leaving/reopening Vision. An empty page-local discovery
list means no discovery evidence, never disconnection; only discovered devices
are newly assignable. Actual Disconnect/source FAULT still determines status.
Discovery reads device information off Qt dispatch without opening cameras or
assigning them by enumeration order. Cards show explicit connection state; assignment alone is not
connection status or live preview. Connect all/Disconnect are stopped operations
off Qt dispatch, owned by the application rather than the widget. Source fields
are locked until Disconnect; ROI editing remains subject to inspection locks.
There is no separate source dialog. Folder Loop and an editable integer FPS stepper
are directly accessible on the source toolbar. Explicit FPS edits accept 1–10;
boundary step buttons are disabled. Existing fractional or out-of-range FPS values
remain unchanged, with the full value in a tooltip and stepping disabled until
explicit valid entry. Focus changes never clamp or rewrite them. This UI range does not
change the persisted positive/finite FPS contract. Basler does not use these pacing
settings. Rejected FPS input retains the draft value and shows localized validation
at the FPS control. Connection/discovery actions are compact icons with localized
tooltips;
the connection summary is numeric, with a localized accessible state and no
runtime tooltip.
Source cards do not duplicate device/status details in tooltips; full Folder paths
and selected device identities remain on their fields. Routine prose is omitted;
Vision errors use the existing bottom feedback strip. Specific setup/ROI/source
recovery details remain available there, without duplicating normal runtime state.
That feedback is page-scoped and never supersedes application FAULT or shutdown.
The global strip normally shows the saved source mode rather than repeating READY:
Folder is a source selection, not device connectivity or a continuously verified
camera count. Camera counts come from actual connected CameraId/serial matches.
Unsaved selections do not change that strip. Lifecycle transitions and errors keep
precedence; source availability does not establish full inspection readiness.
One visible Save action sits beside Discard. With the existing editing permissions
and locks, Save is available for draft edits, pending coordinates or the first publication of
CameraSources or a complete MachineLayout. Unchanged drafts with their saved files
leave Save disabled. Once CameraSources are saved, an uninitialized layout with no
pending edits waits for ROI geometry. Cameras updates observed bounds on entry,
when a reference or connection changes, and when saved drafts are reloaded.
Disconnect releases device bounds and keeps the displayed reference's dimensions.
When editing becomes available, connected dimensions can initialize missing ROIs.
A single observation that initializes several cameras is one draft change.
Refreshing the controls only presents that state. A compact status symbol exposes clean,
dirty, saving or failed state through its symbol and localized accessible name,
without a runtime tooltip.
Previous, the image selector, Next and Refresh share the center of the image toolbar.
Import, Runtime and Preview share its leading edge. Fit and 1:1 occupy the other edge.
The selector and arrows browse Folder inputs. Import loads a temporary
image; Use runtime image freezes the latest eligible same-camera/source display
frame, with explicit refresh. Neither tracks live pixels. Fit and 1:1 retain their
canvas transforms. The image toolbar center always describes the current canvas:
real pixels show dimensions and the Folder index where applicable; a blank view
shows known dimensions as `— · W×H`; an unbounded view with ROIs says `ROI ≈`, with
its illustrative meaning in a tooltip. Without dimensions or initialized ROIs it
shows `—`. An empty Folder reference is described as “No reference image”.
ROI editing becomes available once the selected camera has initialized ROIs. The chooser
retains image identity/blank-state meaning; the canvas does not duplicate it.
The preview button describes Start or Stop in its tooltip and accessible name.
Accepted preview pixels are identified as a preview frame in the image selector,
including when retained after Stop. Capture errors use the global feedback strip.
The chooser list is separate from this caption;
source changes and asynchronous image delivery cannot reuse an old schematic caption.
The ROI canvas has a localized accessible name. X/Y/W/H describe the displayed
camera and channel. Apply ROI or Enter previews those coordinates in the draft.
Save, including Save on navigation or Close, first validates pending coordinates
through the same edit. Invalid input stays in the fields for correction and
blocks both writes for that attempt. After validation the two files have independent
publication outcomes. Selecting a different camera or ROI loads its own coordinates.
Changing focus or refreshing the same ROI leaves pending text available.
Mode selection edits the same CameraSources draft and requires explicit Save;
selecting a card never changes saved sources or geometry. Runtime editing locks remain.
Save permits structurally valid ROIs without canvas images; numeric
editing does not require image pixels. Available connected dimensions supply bounds
checks, always repeated before Start. Without pixels, known dimensions display a
blank bounded canvas with the saved/draft ROIs. Without trustworthy dimensions,
ROI extents provide a dashed, explicitly labeled schematic only: they never become
camera dimensions, draft bounds, Frames or persisted data. Selection/Fit/zoom and
numeric editing remain available; real bounds reject incompatible geometry without
repair when an image or connected dimensions become available.
Independent Save does not require Folder availability, a Recipe/Model or an engine.
It saves CameraSources even when other setup is incomplete. MachineLayout is saved
only when every selected camera has complete, valid geometry; partial ROI edits
remain an unsaved draft. Each file has its own outcome: a source Save can succeed
while MachineLayout validation/write fails, or vice versa. Partial-save feedback
identifies the saved definition and the other definition's unresolved outcome.
It survives ROI and reference selection and language changes until a retry
confirms the outcome or a confirmed reload restores the saved definitions.
Each confirmed file Save clears its corresponding startup error. First-use
camera setup guidance remains until both definitions are persisted.
Invalid or externally changed saved files require explicit reload/repair and are
not silently replaced.
Save never prepares/applies a candidate or changes the connected source.

After valid MachineLayout/source Saves, Recipe editing, explicit catalog Refresh
and Production selection are available in the same window/process. No Application,
bridge or frame store is replaced. The selected Recipe must still resolve its Model and
pass artifact/source validation. Only successful preparation installs a candidate;
a successful Start activates it. Saved-but-incomplete setup remains UNCONFIGURED. Folder input
availability is checked at Start, before engine creation. Drawing needs an
actual image; synthetic warm-up images are never published. Images are temporary
canvas content, not independent persisted
reference configuration. Replacing an image never rescales, repairs or saves ROIs.

With Basler connected and inspection stopped, the Capture button toggles passive
preview of the selected camera. The preview listens for external triggers through
the existing SDK owner, with one pending request and no idle deadline. Stopping
keeps the last accepted frame. See [Display and Web](architecture.md#display-and-web)
for cancellation, source identity and delivery boundaries.

Tune preview measures the current draft without Production admission, accounting,
candidate activation or source reconfiguration. Frozen-reference ownership,
camera/mode switching and cache invalidation remain separate from live display.
No matching pixels means no measurement/judgment overlay. Black pixels in a valid
frame are still image evidence: enabled Size/Color can report missing-body/unusable
color NG with unavailable numeric measurements. Tune has no Occupancy fusion and
does not reinterpret that result as Production EMPTY or consume historical NG.

The Recipe **Save** button is enabled only for pending draft changes or a new
Recipe awaiting its first save, subject to the existing permissions and editing
locks. Save persists the definition and audit evidence, including definitions with
incomplete Model references. Invalid Communication settings or incomplete
MachineLayout/source definitions do not block that persistence. Save reports its
publication outcome and does not prepare the Recipe or apply PLC process values.
Dirty navigation/close still offers Save, Discard or Cancel.

Publishing a materially changed definition matching both the selected and candidate
IDs makes that candidate ineligible for Start before the stopped editing slot is
released. This applies even if audit confirmation fails after publication.
Application retains the selected identity and old candidate evidence.
Start stays disabled with explicit reselection guidance. Only successful preparation
replaces the candidate, and only successful Start changes the active configuration.
An unpublished change, unchanged Save or unrelated Recipe Save does not invalidate
the candidate.

Production's compact saved-Recipe selector accepts a valid catalog entry on the
bounded worker. Preparation uses that entry to resolve the MachineLayout, Model and
source dependencies off Qt dispatch. If the saved Recipe or its process catalog no
longer matches the accepted entry, preparation requires explicit reselection even
when the Recipe ID is unchanged. Application retains this session-only selected identity
independently of the prepared candidate. Missing dependencies retain the selection
in UNCONFIGURED, with setup guidance and Start unavailable; invalid dependencies
remain preparation errors. Neither outcome installs a synthetic candidate or admits
PLC process writes. A retained older candidate cannot justify Start for the new
selection, including through Application commands. Completing setup requires explicit
reselection; saving unrelated configuration or merely opening a page cannot apply it.

The catalog refreshes on page entry and through Refresh. Refresh lists
incomplete Recipes and reports invalid/ambiguous files without selecting anything
or replacing the candidate. Missing, invalid or ambiguous definitions cannot become
a new selection. The selector normally reflects the Application-owned selection,
including successful startup candidate restoration. Refreshing a renamed saved
definition does not relabel the selected definition or prepared evidence. An
unavailable catalog entry can remain visible as previous evidence but cannot be
newly selected.

When Recipe Save invalidates the candidate, the selector shows the unselected
placeholder and the dropdown refreshes with current saved Recipe names. The
placeholder stays visible until explicit selection installs a prepared candidate.
While it is visible, the generic reselection instruction stays in tooltips and
accessible feedback, leaving the bottom strip available for other warnings.
The state and optional active/requested identity share the first header row. The
selector and Refresh occupy the second. Pending validation identifies the request
separately. A validated choice normally appears in the selector even if preparation
fails. Failure preserves the old candidate and active evidence without relabeling
either. Selection survives navigation and unrelated editing.
The selector's full tooltip/accessibility retains preparation-failure details even
when an earlier Start warning has priority in the bottom strip.
Recipe editor selection and unsaved drafts remain independent. Reselecting the same ID prepares the latest saved version. While
preparation is pending, conflicting selections and Start are unavailable. Closing,
a changed Production generation/candidate or a failed preparation prevents late
installation; the previous candidate and active configuration remain intact.

Successful candidate installation updates `app.json`'s `last_applied_recipe_id`;
preference write failures remain visible and do not undo candidate installation.
Accepting an unprepared selection never writes this preference or persists a new
selection field; after restart only the established last-applied preference applies.
Startup can restore the latest saved version of that ID as a stopped candidate,
with no automatic fallback or Start. The final dependency checks and saved-content
capture must succeed before startup publishes the candidate. A failure in these
steps leaves Production UNCONFIGURED with its startup issue, saved ID and available
editing context for explicit reselection. Recipe Save invalidation is in memory
and does not bind a version to the preference across restarts. Startup restoration
does not apply PLC overrides. Candidate, active and persisted applied IDs remain
protected from Recipe deletion.

Vision is save-only. MachineLayout and CameraSources retain independent validation
and atomic persistence; a partial save is not a cross-file rollback. Save never
prepares/installs a candidate, changes its Recipe identity or `last_applied_recipe_id`,
or activates a session. Model binaries and source images remain unchanged.
Runtime lifecycle and source-connection locks continue to govern editing.

A prepared candidate retains its saved Recipe (including its process catalog),
MachineLayout and CameraSources definitions and their paths. Successfully saved
or reloaded Vision definitions are compared by parsed value, so unchanged saves
do not invalidate it. A changed Vision dependency requires explicit re-preparation
while retaining the candidate, active identity and saved
Recipe preference. Partial saves observe only the definitions actually persisted.
Production disables Start when this state is known and shows re-selection guidance.
Reselecting the same saved Recipe prepares current dependencies; failed preparation
retains the old candidate and does not clear its re-preparation requirement.

Every Start also parses and compares the saved Recipe and Vision files on the
Application lifecycle worker before automatic camera connection, session
construction or engine creation. External changes, missing or unreadable
dependencies reject Start without activating the candidate. Re-preparation clears
this requirement only on successful installation. Start uses the captured sources
with the captured layout; it never combines newly read sources with an older layout.
Already active sessions keep their immutable definitions. Explicit fixed-image
launchers retain their own image/source ownership and do not adopt CameraSources.
Their dependency snapshots capture the launcher-owned mapping without a source
file path. Whenever a snapshot is present, missing captured sources reject Start;
the factory never substitutes a later disk definition. Launch paths without a
dependency snapshot retain their established source selection.

Vision's Discard action beside Save confirms discarding all unsaved source,
Loop/FPS and machine geometry edits together. It reloads and validates the current
files off Qt dispatch before replacing either draft/baseline, including partially
saved multi-file outcomes. Read/validation failure keeps both drafts and reports
details in the bottom strip. It neither writes files nor prepares/activates a
candidate, commands sources or resets counters. Viewing pixels, selection and zoom
remain temporary viewing state. The action is disabled when clean, editing is locked,
IO is busy or preview is active. Changed saved camera identities/order require
reopening the application; connected sources must be disconnected explicitly before
reloading an externally changed source mapping. Navigation's Discard uses the same
file reload and waits for its completion. If the saved layout is missing, Cameras
can initialize a new draft from connected dimensions on the next entry.

Files use same-directory temporary write, fsync and atomic replace. Failures retain
the previous file where replacement did not succeed, and preserve distinct partial
success feedback across multi-file operations. Do not hand-edit running sessions
or treat a saved candidate as the active session's configuration.
