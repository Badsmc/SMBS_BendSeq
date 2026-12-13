# Portability and workbench audit — dev-manual

Audit target: `dev-manual` (baseline for `dev-manual-fixes`).
Scope: source inspection only. Findings below are confirmed by reading the referenced files; unverified review hypotheses are explicitly left open.

## Confirmed findings

### A. Author-machine / writable-data coupling

1. `freecad/bendseq/core/kinematics2d/developer_debug_log.py` is still explicitly a Desktop journal. `desktop_directory()` resolves Desktop locations (including Windows registry and XDG), and `DesktopDebugJournal.__init__()` defaults to `Desktop/SMBS_debug_log.json`. The module docstring, diagnostics tooltip and status text in `commands/pressbrake_2d.py` also describe/use the Desktop path. This conflicts with the requested per-user `BendSeq/logs` storage and rotation.
2. `freecad/bendseq/paths.py` already defines a per-user `BendSeq` data root and subdirectories, but its `diagnostics()` location is not used by the Desktop journal. This is a partial implementation, not proof that every writer uses it.
3. `freecad/bendseq/manual_mode_config.py` reads `resources/manual_mode_settings.ini` from the installed add-on directory. It is read-only in the inspected implementation, but it is a shipped author-controlled feature switch rather than a user preference. Whether it must be migrated to ParamGet is a product decision; current behavior is confirmed.
4. The scanned `pressbrake_2d.py` contains no hard-coded Windows drive path, home-directory username, or author name match. This is not a repository-wide clean bill: other files and tests remain to be scanned.

### B. Confirmed review items

1. Literal backslash-n: `pressbrake_2d.py` contains a literal `"\\\\n"` at approximately line 1307. `workbench.py` contains the same issue in the manufacturing-warning console fallback. The latter is a warning fallback, so the warning itself must be retained while fixing the line break.
2. Command visibility: `workbench.py` registers Load Part, Sequence Catalog, Backgauge, Bend Information and Bend Instructions PDF, but its initialized menu/toolbar only exposes DXF, Tooling, PressBrake2D, Manual, Mesh and Settings (plus optional FAST). The registered commands are therefore not all discoverable through the configured workbench surface.
3. Hidden UI: `pressbrake_2d.py` contains 52 `.hide()` calls and 6 `setParent(self)` calls. At least one confirmed group is hidden by `order_card.hide()` at approximately line 2574. The typed-order UI and its consumers need a full ownership/lifecycle audit before deciding whether to expose or remove it; not every `.hide()` call is dead code.
4. Status classification: the workspace imports `classify_status` and classifies the displayed message text at approximately line 2903. This confirms text-based status inference in the UI path.
5. Localization: `localization.py` calls `interface_language()` from each native `tr()` invocation; there is no explicit cached active-language value or language-change invalidation in this module. The catalog cache is keyed by language. Full translation completeness, hash-suffixed keys, and double-translation call sites require repository-wide tests/search.
6. Monolith: `pressbrake_2d.py` is 568,245 characters and contains the workspace UI implementation; it is still a large single command module. Extraction is a confirmed architectural task, but should be incremental.
7. Startup imports: `workbench.py` imports native preferences, localization, the 568 KB command module, tooling commands, and DXF integration at module import time. This confirms eager imports.
8. Broad exception handling: the scanned `pressbrake_2d.py` has 6 bare `except Exception:` clauses (the larger count in the review may refer to repository-wide scope). Each must be inspected individually; blanket replacement is not appropriate.
9. `TOOLING_TOOLBAR` and `_TOOLING_ACTIONS` are defined in `workbench.py`; the inspected file does not use them in its active menu/toolbar construction.

### C. Not yet established

The following have not been verified by this first pass and must not be treated as confirmed defects or as already supported behavior:

- Whether all file writes outside the Desktop journal use the per-user FreeCAD data/config directories.
- Whether demo tooling is generated on a clean install, and whether missing machine resources degrade gracefully.
- Whether tests depend on files outside the repository or contain author-specific FCStd/DXF fixtures.
- Whether SheetMetal object discovery is independent of object names, labels and UI language; handling of multiple Body objects; and behavior for unsupported conical bends.
- DXF encoding/version/units/entity/block/polyline/spline/ellipse coverage, layer-role editing, annotations, and repeated-import document cleanup.
- FCStd session schema migration, foreign/corrupt session rejection, and explicit-write safeguards.
- Cancellation, time budgets, progress reporting and UI responsiveness for FAST/Mesh.
- Windows/Linux/macOS and Qt5/Qt6 behavior, PDF font embedding, long/reserved filenames, case-sensitive assets, disabled add-on handling, duplicate prevention, and Coin3D-absent operation.
- CI matrix coverage and clean-install FreeCADCmd/GUI smoke tests.
- RU/EN catalog key parity, literal `\\n` across catalogs, missing translation keys, and TS-to-QM CI rebuild.
- The complete 45-exception repository-wide inventory, all 52 hide sites and 6 reparent sites, and the proposed bend-radius rule.

## Safe implementation order

1. Move the diagnostic journal to the FreeCAD user data directory, add rotation, and test that no Desktop path is resolved or written.
2. Fix literal newline handling and add source/catalog regression checks.
3. Complete repository-wide portability and fixture inventory before changing storage paths or test data.
4. Address command exposure, hidden/manual UI ownership and explicit status data.
5. Fix localization and translation validation.
6. Extract UI modules in small behavior-preserving steps.
7. Implement foreign-project/DXF/session robustness, long-operation cancellation/progress, and cross-platform packaging/CI.
8. Revisit the final menu/toolbar and clean-install smoke tests.

No production warning or UNVERIFIED/NOT CHECKED state is to be removed or weakened.


## Second-pass findings: clean-install tooling and test fixtures

The second pass inspected the user-data migration, tooling path resolver, native parametric generator, Coin3D machine loader, and the fixture-oriented tests.

### Confirmed

- `paths.initialized_tool_library()` invokes `migrate_user_data()` and returns the user library root. `ToolLibrary25D()` uses this path when no explicit root is passed. The library's punch/die directories are created on demand.
- The shipped `resources/default_toollibrary/punch` and `die` directories contain only `.gitkeep`; the accompanying README explicitly says no punch/die CAD profiles are distributed.
- Original parametric recipes already exist in `core/kinematics2d/parametric_tool.py`. Native FreeCAD generation exists in `integration/parametric_tool_native.py:create_tool()`, but current call sites are in the interactive parametric-tool dialog. There is no confirmed first-run seed function that creates a demo punch/die set automatically.
- The current starter recipe metadata marks `manufacturing_certified=False`, but does not yet consistently expose the exact user-facing label `demo, not certified`.
- The installation still contains Backgauge, Clamp, machine-frame and press FCStd models plus sidecars. `user_data_migration.py` copies files from `resources/default_toollibrary` into the per-user library as bundled defaults. The README calls these machine assets separate from punch/die profiles and describes the machine frame as user-provided; provenance/licensing for these files still needs explicit confirmation before deleting or redistributing them.
- `coin3d_machine.py` raises `FileNotFoundError` when the machine-frame or backgauge FCStd resource is missing. This module does not itself implement the requested procedural fallback. Caller-level exception handling and the full Coin3D-disabled path still require inspection.
- The inspected tests for machine-frame and clamp geometry create synthetic FCStd-named files and sidecars under `TemporaryDirectory`; they do not depend on a personal CAD file. Parametric-tool tests generate DXF files under temporary directories. The inspected migration tests create their own temporary legacy roots.
- `manual_mode_config.py` reads `resources/manual_mode_settings.ini` from the installation at import time. It does not write to that file, but the FAST feature switch is not stored in FreeCAD ParamGet.

### Remaining audit scope

- The above fixture review covered the machine-frame, DXF editor, FCStd import, parametric tooling, station persistence, migration, startup diagnostics, native preferences, PDF export and station PDF tests. It is not yet a line-by-line audit of all 59 test modules.
- Machine-frame, backgauge, clamp and press CAD asset provenance/licensing has not been established. Do not remove or repackage these files until their status is clarified.
- Missing-resource fallback must be added at a level that leaves 2D tooling, sequence search and non-Coin3D operation usable. A missing frame must disable only the frame preview; a missing backgauge model must use a clearly labelled simplified procedural gauge, not abort the session.
- Demo-tool creation should run only in a real FreeCAD runtime with Part available, be idempotent, never overwrite user tools, and leave the library usable if native CAD generation fails.

### Work completed after the baseline audit

- Diagnostic JSON and faulthandler output now target `FreeCAD/BendSeq/logs`, with startup rotation (5 MiB, five backups).
- Double-escaped newline sequences were corrected in the two Python call sites, the English and Russian JSON catalogs, and one additional native-tool diagnostic.
- Regression tests cover the user log directory, journal rotation and double-escaped newline detection.
- The existing Addon preflight workflow now runs on `dev-manual-fixes`; the latest completed run passed Python 3.11, Python 3.12, Qt PDF tests and Qt translation compilation.
