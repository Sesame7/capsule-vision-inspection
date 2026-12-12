# Capsule Vision Inspection

Inspect capsules on Windows with five or six cameras, six channels each.
Passive Basler acquisition and Folder Replay support mandatory Occupancy,
ViMo segmentation and optional Length and Color checks. Report to a PLC over
FINS/UDP, FINS/TCP or Modbus TCP.

| Workspace | Tasks |
| --- | --- |
| Inspect | Select a saved Recipe and Batch, start inspection and monitor results. |
| Recipe | Manage Models, tune rules on frozen images, set archiving and process overrides. |
| Connections | Configure PLC reporting, status and read-only LAN observation. Read or write diagnostic registers. |
| Records | Review Batches, Runs, Cycles, NG images, Audit and Alarms. Export PDFs. |
| Cameras | Assign sources, inspect reference images and edit channel ROIs. |

## Installation

To set up a development checkout on Windows x64 with Python 3.14.x and `uv`,
run these commands in PowerShell.

```powershell
git clone https://github.com/Sesame7/capsule-vision-inspection.git
cd capsule-vision-inspection
uv python install 3.14
uv sync --locked --inexact --no-python-downloads
```

The lock file covers public dependencies. Inference requires ViMo inference/custom
3.20.0.2, compatible CUDA/TensorRT, vendor authorization and Models. Basler also
requires pylon and pypylon. Preserve the provisioned field environment.

## Launch

```powershell
uv run --no-sync python app.py
uv run --no-sync capsule-vision
```

Choose one launcher. `app.py` locates `data/` beside the script. The installed
`capsule-vision` uses the working directory (shortcut **Start in**). Set up the
first Administrator, configure Cameras, then save and select a Recipe.
[Configuration and account recovery](docs/configuration.md)

Either launcher accepts a [copied History directory](docs/configuration.md#portable-history-review).

```powershell
uv run --no-sync python app.py --history "E:\Copied History"
```

For a normal launch, [diagnostics](docs/architecture.md#runtime-diagnostics)
accept `--diagnostics standard` or `--diagnostics detailed`.
Use the standalone [Report Certificate Manager](docs/report-certificate-provisioning.md#enroll-and-renew-a-workstation)
for offline PDF signing setup.

## Development and validation

Domain, workflow/Qt and isolated startup/Close tests live in `tests/unit`,
`tests/integration` and `tests/lifecycle` respectively.

With a licensed SDK, compare Models on the same original full-camera PNGs.
The visualizer writes masks, overlays, measurements and Model identity to
`outputs/visualization/`. For directories use `--filenames` or `--limit`.

```powershell
uv run --no-sync python scripts/visualize_inference.py MODEL.vimosln IMAGE.png
```

- [Contributor rules and quality gates](AGENTS.md#validation)
- [Architecture and inspection](docs/architecture.md) · [PLC contracts and local simulator](docs/communication.md)
- [Product scope](docs/product-scope.md) · [UI design standard](docs/ui-design-standard.md) · [Windows field validation](docs/field-ui-validation.md)
- [Capsule 3D research handoff and recovery](docs/studies/capsule-3d-handoff.md)

[MIT License](LICENSE). Proprietary SDKs, Models and local assets retain their own licenses.
