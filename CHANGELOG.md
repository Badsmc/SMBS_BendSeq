# Changelog

## Unreleased

- PDF exports always include the bend-line-to-backgauge distance S, even when the 3D gauge is hidden or unavailable. The nominal estimate uses the loading geometry before each operation, including previously formed folds and partial bends; verify the contact and machine setup before production.

- When a centred tool layout is unsupported, Auto Tooling tries real stock at alternate clamp-supported positions. Short bends can move with the punch, die and backgauge instead of forcing the punch into a clamp gap. Clamp positions, clamp support rules and manually assigned pairs are unchanged.
- Simulation, sampled collision checks and PDF diagrams use the same selected bend position. Saved positions are rechecked against current stock and configured clamps before being restored. These previews do not certify machine travel, mounting or clearance over the entire cycle.

## 0.2.1 — 2026-12-16

### Added

- **Auto tooling** searches the library for a punch and die for each bend in your manual sequence. It lists operations for which it could not find a suitable pair.
- **Per-bend tooling** sits next to the pre-bend control. Choose tools by profile and compare the editable tool length with the measured bend line length.
- **PDF bend table** shows angles, directions, backgauge distances, flange dimensions, tool profiles and segment lengths. Matching shades identify repeated segment sets. The flat pattern pairs each bend line with a matching numbered marker.

### Changed

- Simulation, sampled Mesh checks and PDF instructions use the tooling assigned to each operation. Virtual punch layouts check joint positions against clamp locations.
- PDF export works with incomplete or missing tooling. Those operations show the sheet alone. The PDF and the default simulation view now share the same orientation.
- FreeCAD loads the simulator when needed. Global diagnostic hooks are opt-in and are removed when the workspace closes or the workbench is deactivated.

### Removed

- Duplicate **Setup overview**, **Bending sequence** and **Tooling** summaries and their PDF options. The bend table and individual operation cards remain available.
- Internal mesh diagonals on flat surfaces in PDF illustrations. Tool segment boundaries and holes remain visible.
- Bundled demo media and sample parts. See the [examples](README.md#workflow-demonstrations).

**FAST** is hidden by default. To enable the optional sequence search, set `fast-search=true` under `[Features]` in `settings.ini` and restart FreeCAD.

## 0.2.0 — 2026-11-27

Public preview published from `main`.

- Native FreeCAD Tasks integration, document lifetime management and task restoration after minimizing.
- FreeCAD ParamGet preferences, Qt translation catalogs and native toolbar sizing.
- FAST shortlist, pre-bend editing, Mesh controls and configurable PDF instructions in the shared Tasks surface.
- Nonblocking DXF and parametric tooling editors; DXF version and code-page-aware decoding.
- Modern namespace discovery with legacy entrypoint compatibility and duplicate-installation guards.
- Runtime startup and installed interface fingerprints, PDF export and lifecycle diagnostics.
- Regression tests and Windows FreeCAD 1.1.3 smoke checks.

macOS acceptance, clean Addon Manager installation and manufacturing validation remain pending. Sampled collision checks are not continuous safety certification.

## 0.1.0 — 2026-11-25

Initial public preview of the current PressBrakeSim implementation.

- Manual bend ordering, staged pre-bends and finishing operations.
- FAST candidate sequence search and orientation preview.
- Coin3D simulation with selected tooling and backgauge representation.
- Sampled Mesh 3D collision checks, collision export and bend information.
- SheetMetal unfold and ASCII DXF input.
- Tool segmentation, clamp settings and FCStd session persistence.
- English source identifiers and separate English/Russian interface catalogs.
- Addon metadata, runtime version diagnostics and a version consistency test.
- Historical reference data retained separately from the active runtime.

Limitations: full FreeCAD acceptance, continuous machine collision verification,
manufacturing certification and official Addon Manager listing are pending.

- Addon Index preparation: canonical SheetMetal dependency, native Part, FreeCAD Qt wrappers, host-managed import paths and standard-library tooling-set validation.

Licensing: LGPL-2.1-or-later for original code and CC-BY-SA-4.0 for original assets, with full license texts and a separate CAD provenance review.

## Additional 0.2.0 changes

- Confirm maintainer authorship and CC-BY-SA-4.0 licensing for all 20 bundled CAD models and active fixture settings.
- Add DXF, Bend and PDF demonstration media to the README.
- Consolidate documentation, correct resource links, and remove obsolete test transcripts, unused historical fixture settings and the completed one-off media publishing workflow.
- Exclude tests, CI configuration and development scripts from installation ZIP exports.
- Clarify that calculated sequences and collision results may be incorrect and require independent verification.

- Parametric punch and die editor with live dimensioned drawing, DXF and FCStd export, centered punch tip and shank with adjustable body offset.
- Coin3D machine frame: fixed lh/rh/down/up bodies; moving z layer and clamps follow the existing ram trajectory.

- Remove distributed punch/die CAD profiles, sidecars and legacy tooling sets; retain local tooling workflows.
