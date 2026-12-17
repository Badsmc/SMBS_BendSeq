# Development and releases

## Branches

| Branch | Purpose | Version |
| --- | --- | --- |
| `main` | Public preview and reviewed releases | 0.2.2 |
| `develop` | Current integration and development | 0.2.2 |
| `dev-0.2.2` | 0.2.2 development preview | 0.2.2 |

Start feature and fix branches from `develop`. Promote reviewed versions to `main` and document outstanding acceptance checks accurately. Keep the package version, date, runtime version and changelog consistent. Historical work is available in Git history and archive tags.

## Local checks

Run from the repository root with Python 3.11 or newer:

```sh
python scripts/addon_preflight.py
python scripts/build_qt_translations.py --check
python -m compileall -q freecad scripts tests Init.py InitGui.py
python -m unittest discover -s tests -v
```

CI repeats these checks on Python 3.11 and 3.12 and validates the compiled Qt translation catalog. `scripts/check_core_migration.py` additionally checks the historical migration commits; it requires full Git history, as configured in CI.

## Release acceptance

Automated checks do not exercise the FreeCAD GUI or establish physical clearance. Before promoting a release, verify clean Addon Manager installation, workbench startup, DXF and SheetMetal input, manual/staged operations, FAST, Mesh, simulation, tooling, PDF and FCStd save/reopen. Record platform, FreeCAD version and actual results in the [migration and acceptance checklist](NATIVE_PACKAGE_MIGRATION.md).

See [Addon Index preparation](ADDON_INDEX_SUBMISSION.md), [changelog](../CHANGELOG.md), [licenses](../LICENSE.md) and [security policy](../SECURITY.md).

## Installation archives

Git export archives exclude `tests/`, `scripts/`, `tools/`, `.github/`, the Qt Linguist source (`.ts`) and empty tooling placeholders. They remain in Git where needed for development. The ZIP still contains the compiled Qt catalog, JSON catalogs, runtime CAD models, documentation and licenses. Demo media and sample parts are separate downloads linked in the README, not bundled files.

Check the actual archive with `git archive --format=zip -o bendseq.zip HEAD`. A Git clone includes development files; this ZIP check does not attest to an upstream Addon Manager cache.
