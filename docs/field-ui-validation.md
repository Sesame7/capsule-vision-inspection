# Field UI validation

Use a normal launch, navigation and Close to check an installed Windows
workstation. Use an isolated layout check for language, geometry or draft edits.

## Preflight

1. Agree on the installed revision, normal desktop shortcut and unlocked Windows
   session with the site owner. Use the provisioned runtime, assets and display
   settings. Check for an existing instance before launching.
2. Inspect the shortcut target, arguments and **Start in** directory. Record the
   revision, Git status, Python version, process/session IDs and initial hashes
   of protected configuration. Inspect the saved language, source mode and Web
   and Status enablement. Normal startup may open a listener or perform PLC
   status I/O. If that exceeds site authorization, stop before launch.
3. Use a fresh local evidence directory, outside the operational checkout on the
   field PC. Keep hostnames, accounts, internal paths and credentials out of
   shared results. Run these read-only checks on the field host with its actual
   installation path. Repeat the status and hash checks after Close.

```powershell
$repo = '<installed-repository-path>'
$shortcut = Get-Item -LiteralPath '<existing-desktop-shortcut.lnk>'
$link = (New-Object -ComObject WScript.Shell).CreateShortcut($shortcut.FullName)
$link | Select-Object TargetPath, Arguments, WorkingDirectory
git -C $repo rev-parse HEAD
git -C $repo status --short
quser
& "$repo\.venv\Scripts\python.exe" --version
Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" |
    Select-Object ProcessId, ParentProcessId, SessionId, ExecutablePath
Get-ChildItem -LiteralPath (Join-Path $repo 'data') -File -Recurse |
    Where-Object { $_.Extension -in '.json', '.tsv' } |
    Get-FileHash -Algorithm SHA256
```

Normal startup can open SQLite, checkpoint its journal and apply History
retention. Preserve the database and its sidecars. Compare definition hashes
separately from ordinary database activity.

## Interactive desktop and normal launch

1. Use the logged-in desktop directly or through an approved viewer such as Parsec.
   Windows OpenSSH over Tailscale can inspect the host. Verify its fingerprint
   and use `quser` to find the active session. SSH Session 0 cannot establish
   desktop visibility. If a helper is needed, use a uniquely named, limited
   Interactive task for the logged-in user and verify its actual session ID.
   Invoke PowerShell explicitly for remote scripts if SSH uses a different shell.
2. Open the inspected shortcut unchanged. Match the visible, normally maximized
   Qt window to its Python PID and parent chain. A virtual-environment redirector
   can have a separate child. Record initial READY, UNCONFIGURED or FAULT and any
   warnings.
3. Visit Inspect, Recipe, Connections, Records and Cameras. Check results and
   controls, saved engineering views and Records navigation. Switch the
   session-only theme. Leave the saved language, drafts and services alone.
   This smoke run excludes Start, Connect, Capture, PLC reads/writes and cache
   preparation.
4. Hold process handles before Close if exit codes are needed. Use the ordinary
   window Close action. Record prompts, delayed cleanup or failures. Follow the
   identified child processes to actual exit, recording
   exit codes where available, and recheck owned listeners. A disappearing
   window alone cannot confirm shutdown. If Close stalls, retain process and
   diagnostic evidence for the owner.
5. Compare hashes and Git status with preflight. Repeat one clean cycle where
   practical. Remove only the run’s completed temporary tasks, and record which
   cycles passed, failed or lacked evidence. Keep screenshots and observed
   outcomes with the revision and display profile.

## Native screenshots and geometry

| Profile | Physical pixels | Windows scaling | Logical display |
| --- | --- | --- | --- |
| Portrait | 1080 × 1920 | 100% | 1080 × 1920 |
| Landscape | 3840 × 2160 | 200% | 1920 × 1080 |

Capture the actual application in the active session at normal fonts. Record the
screen, available work area, device pixel ratio, window/client bounds and
maximized state. The native frame and taskbar reduce the available client area.
Use native screen capture or Qt’s `QScreen.grabWindow(0)` and confirm the saved
PNG shows the expected window and controls. Leave display, font, Qt scaling and
platform settings as found. A remote viewer’s pixel size cannot supply client
geometry.

For UI changes, exercise Chinese, English and a longer translation or complex
script across the profiles and both themes. Inspect ordinary states, table
headers and values, stable action positions, physical equipment order and
keyboard access. Check catalog coverage across all supported locales.

Use synthetic data and a disposable entry/data root for isolated interaction
and layout work. Keep engine creation, real devices and PLC I/O out of the
preview. In such a checkout, `uv run --no-sync python app.py --window-size 1080x1920`
requests a non-maximized logical client size. The option accepts whole dimensions
from 880 × 720 to 16777215 per axis, subject to the actual widget minimum.
Label previews separately from field observations. If the desktop cannot be
unlocked, captured or controlled, record which steps still require an operator.
