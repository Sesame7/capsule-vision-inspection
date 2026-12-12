# Field UI validation

## Preflight

Confirm the revision, shortcut and unlocked session with the owner. Check for
another instance, saved language, sources and Web/Status enablement. **Get site
authorization before launch** if startup could open a listener or contact a PLC.
Use the installed runtime and actual paths.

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

Keep results outside the checkout. Omit hostnames, accounts, internal paths and
credentials from shared evidence. Startup can checkpoint SQLite and expire
History detail. Preserve databases and sidecars. Compare configuration hashes
separately.

## Interactive desktop and normal launch

1. Use the desktop or an approved viewer. For SSH, verify the host fingerprint
   and check `quser`. Session 0 cannot show desktop state. If needed use a unique,
   limited Interactive task for the logged-in user and confirm its session ID.
2. Open the unchanged shortcut. Match the maximized window to its Python PID
   and children, including any venv redirector. Record READY, UNCONFIGURED or
   FAULT and warnings.
3. Visit all five workspaces, inspect controls and Records, and switch theme.
   Leave language, drafts and services unchanged. Exclude Start, Connect,
   Capture, PLC commands and cache preparation.
4. Hold process handles for exit codes. Close normally, record prompts and
   delays, and verify child exit and listener shutdown. Preserve diagnostics
   and process evidence if Close stalls.
5. Recheck Git status and hashes. Repeat a clean cycle where practical. Remove
   only completed tasks from this run. Record pass, failure or missing evidence
   by revision and display profile.

## Native screenshots and geometry

| Profile | Physical pixels | Windows scaling | Logical display |
| --- | --- | --- | --- |
| Portrait | 1080 × 1920 | 100% | 1080 × 1920 |
| Landscape | 3840 × 2160 | 200% | 1920 × 1080 |

Keep installed fonts, display and Qt scaling. Record work area, pixel ratio,
maximized state and window/client bounds on the actual screen. Check the
captured PNG from the desktop or `QScreen.grabWindow(0)`. Viewer dimensions
cannot establish client size.

Check both themes, Chinese, English and a long or complex script on each
profile. Inspect table headers and values, action positions, equipment order
and keyboard access. Check catalog coverage for every locale.

For isolated previews use synthetic data and a disposable checkout without
engine, hardware or PLC access. `uv run --no-sync python app.py --window-size 1080x1920`
requests a non-maximized logical client size (whole pixels, 880 × 720 minimum,
16777215 maximum per axis, subject to widget minimums). Label previews and
list any checks requiring desktop access.
