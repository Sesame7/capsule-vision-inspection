# Capsule Vision Inspection

Windows software for inspecting capsules on 30- or 36-channel machines. Each of
five or six cameras images six channels. Inspect uses passive Basler acquisition
or Folder Replay, ViMo segmentation, mandatory Occupancy and optional Length and
Color checks. It can report results to a PLC over Omron FINS/UDP, FINS/TCP or
Modbus TCP. A read-only Web observer is available on a trusted LAN.

| Workspace | What you can do |
| --- | --- |
| Inspect | Select a saved Recipe and Batch, start inspection and follow camera results and counts. |
| Recipe | Manage Models, tune inspection rules on frozen images, select images to archive and set process overrides. |
| Connections | Configure PLC reporting, status monitoring and the Web observer. Read or write diagnostic registers. |
| Records | Review Batches, Runs, Cycles, archived NG exposures, Audit and Alarms. Export authorized PDF reports. |
| Cameras | Assign sources, review reference images and edit channel ROIs. |

## Installation

Use Windows x64, Python 3.14.x and `uv`. To create a development checkout in
PowerShell, run

```powershell
git clone https://github.com/Sesame7/capsule-vision-inspection.git
cd capsule-vision-inspection
uv python install 3.14
uv sync --locked --inexact --no-python-downloads
```

The lock file supplies public dependencies. Provision the ViMo inference/custom
3.20.0.2 runtime, its compatible CUDA/TensorRT components, vendor authorization
and Models separately for inference. Basler acquisition also requires pylon and
pypylon. Keep the existing vendor environment on a field installation.

## Launch

```powershell
uv run --no-sync python app.py
uv run --no-sync capsule-vision
```

Choose either entry. `app.py` uses `data/` beside the script. The installed
`capsule-vision` uses `data/` under its working directory. Set the shortcut’s
**Start in** directory accordingly. On a new installation, set up the first
Administrator, configure Cameras, and save and select a Recipe before starting
inspection. [Configuration and account recovery](docs/configuration.md)

To open a copied History package on another drive, pass its directory to either
entry. To troubleshoot a normal launch, add `--diagnostics standard` or
`--diagnostics detailed`. [Portable History](docs/configuration.md#portable-history-review) · [Runtime diagnostics](docs/architecture.md#runtime-diagnostics)

```powershell
uv run --no-sync python app.py --history "E:\Copied History"
```

Use the standalone [Report Certificate Manager](docs/report-certificate-provisioning.md#enroll-and-renew-a-workstation)
to provision an offline signing workstation.

## Development and validation

Use `tests/unit` for domain contracts, `tests/integration` for workflows and
offscreen Qt, and `tests/lifecycle` for isolated startup and normal Close.

In a licensed SDK environment, compare Models by running the visualizer once per
Model on the same original full-camera PNGs. It writes masks, overlays, measured
regions and Model identity under `outputs/visualization/`. For directory inputs
use `--filenames` or `--limit`.

```powershell
uv run --no-sync python scripts/visualize_inference.py MODEL.vimosln IMAGE.png
```

- [Contributor rules and quality gates](AGENTS.md#validation)
- [Architecture and inspection](docs/architecture.md) · [PLC contracts and local simulator](docs/communication.md)
- [Product scope](docs/product-scope.md) · [UI design standard](docs/ui-design-standard.md) · [Windows field validation](docs/field-ui-validation.md)
- [Capsule 3D research handoff and recovery](docs/studies/capsule-3d-handoff.md)

The project uses the MIT License. Proprietary SDK components, Models and local
assets retain their own licenses. [License](LICENSE)
