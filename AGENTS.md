# Contributor rules

## Documentation authority

Read the [README](README.md), [Architecture](docs/architecture.md) and the
relevant [Configuration](docs/configuration.md) or [Communication](docs/communication.md)
contract before changing behavior. Work within the authorized phase. Report
material conflicts, preserve other contracts and update the affected contract
after validation. Product Scope records boundaries and open decisions.
[Product scope](docs/product-scope.md)

Keep changes small and testable. Features, architectural redesign, commits,
tags and pushes require authorization. For presentation changes follow the
[UI standard](docs/ui-design-standard.md) and [field guide](docs/field-ui-validation.md).

## Environment and assets

- Use disposable Windows environments built from the lock file. Use the README
  install command for intentional public synchronization and `uv run --no-sync`
  for daily work. Preserve the field installation.
- Changes to GPU dependencies, vendor runtimes, CUDA/TensorRT, licenses, global
  PATH or Model parameters require explicit authorization.
- Protect `data/`, Models, images, licenses, operator History and retained
  evidence. Check references and scope before cleaning even ignored outputs.
  Map retained evidence when renaming or retiring approved fixtures. Never
  regenerate expected results merely to make a regression pass.

## Validation

Use strict Pyright for maintained source, scripts and tests. Keep vendor typing
exceptions local to the adapter and justified. Avoid broad `Any`, global ignores
and weakened diagnostics.

For ordinary changes run Ruff lint, Ruff format check and Pyright on changed
Python files and run focused pytest regressions. Use a **fresh, unique
`--basetemp` for every pytest invocation**, focused or full. The complete gates
below apply to substantial, cross-domain changes, dependency changes, packaging
changes, startup changes, or before committing a release baseline.

```powershell
uv run --no-sync ruff check src tests scripts app.py
uv run --no-sync ruff format --check src tests scripts app.py
uv run --no-sync pyright src tests scripts app.py
$pytestBase = Join-Path "outputs/pytest" ([guid]::NewGuid().ToString("N"))
uv run --no-sync pytest --tb=short --basetemp $pytestBase
git diff --check
```

Run `node --test tests/web/observer.test.cjs` for Web changes. During UI
iteration, exercise the changed interactions, inspect actual Qt screenshots and
correct visual issues before final validation. GPU and hardware checks are
opt-in. For documentation-only changes check links, anchors, commands and
whitespace. Report results and identify skipped checks.
