# Changelog

## Unreleased — experimental manual folding brake

- Document the existing offline B-Code 1.0 interchange contract, CNC/manual extensions, versioning and evidence rules in BS-BCODE-001 (English and Russian). Add a canonical JSON schema and checked examples; no wire format or runtime change.

- Add a manual segmented folding brake mode using the same single simulation viewport, bend-program editor, operation table, profile manager and preference layout as CNC.
- Keep machine-specific tool catalogues, profile storage, collision engines and motion settings separate; share the part geometry, applied bend order and operator workflow.
- Import or generate manual fingers with independent segment inventories, assign layouts per bend, and inspect explicit collision and automatic-tooling rejection evidence.
- Store machine snapshots and setups in B-Code and FCStd, including protection against stale collision evidence and legacy-model migration.
- Recover folding drafts separately from CNC, roll back failed B-Code imports or writes, and validate imported finger mounting on generic as well as native reference machines.
- Retire numeric workers and queued rankings safely when checks are cancelled; preserve the exact native collision confirmation path.
- Add Quick, Adaptive, Extended and Diagnostic trajectory review for CNC and folding. Extended review includes available machine obstacles, self-interference, rigid withdrawal and reinsertion, and sampled gauge/animated transfers. Use exact native solid bounds without duplicate mesh generation; reuse negative rigid-subtree checks and keep only current-pose confirmation solids. Invalidate results after machine CAD or motion input changes. Forming remains sampled; unresolved intervals are not certified clear.
- Add configurable display-only part-edge and machine colors, sidewall transparency and native PDF reporting for the folding mode.
- Include one neutral drawing-based reference machine (unmeasured); independent physical verification remains required. No controller transport or certified clearance is provided.

## 0.3.4 — 2026-12-21 (development)

- Open Sequence, Stations and offline B-Code from the Bending program toolbar action.
- Place clamps and verified library sections along machine X. Assign a layout to one or more passes.
- Share the station model across playback, collision sampling, PDF, FCStd and recovery.
- Validate machine travel where known, supports, joints, available stock, handed cutouts and working spans.
- Report formed-bend overlap height on die approach. Recheck all imported operations locally.
- Bind generated B-Code and native operation assignments to matching tool profile, CAD and stock fingerprints; reject modified or missing assets instead of silently substituting geometry. Original native CAD files are still required.
- Reuse numeric backgauge projections for unchanged preceding fold states; edits invalidate dependent projections without treating old collision evidence as clearance.
- Keep sampled collision traversal exact while rejecting disjoint component/chunk bounding boxes before triangle tests. Bound retained numeric poses and PDF mesh resources.
- Reuse validated stock metadata and die-length layouts; report the rejection reasons for alternate operation orientations.
- Share cutout bounds between DXF and Unfold grouping, retaining exact material-gap checks, and cover a 52-hole regression.
- Add a repeatable performance probe for startup imports, numeric Mesh, stock selection, and partial backgauge recalculation. The probe checks identical outcomes, not unstable wall-time thresholds.
- Stabilize FCStd restoration of independent Unfold plans; preflight staged timelines, embedded JSON/B-Code and explicit gauge/station bindings before modifying a live plan. Protect unapplied drafts and failed recovery on close or part change.
- Show planned F/S/L consistently in operator tables, TechDraw and PDF (nominal backgauge readings retain their unconfirmed marker).
- Bind collision evidence and check jobs to current source geometry, tooling revisions, inventory, clamps, gauge, cycle settings and tolerances. Stale or cancelled jobs cannot publish old clearance.
- Retire workspace-local Qt listeners, rollback failed opt-in diagnostic installation, and localize new recovery messages in all 13 catalogs.
- Check the clean archive and default deferred startup; add a native standalone document/playback/PDF memory soak. Supported-version interactive Addon Manager and Coin3D testing still require the native release checklist.
- Use adaptive, display-only tessellation while the part or camera moves and restore full detail at rest. Collision, machine/tool CAD and PDF calculations are unchanged.
- Dispatch sufficiently large disjoint numeric mesh scans to up to two verified standalone Python workers; preserve exact OCC confirmation in the owning thread and fall back to serial processing if the worker backend is unavailable. Correct the case-insensitive tool profile alias handling.
- Strengthen hierarchical Auto Tooling with validated compatibility and stock filters, deterministic candidate ordering, and reuse only complete certified numerical/native screening results.
- Add an optional per-Unfold portable FCStd tooling snapshot, bounded to 64 MiB, containing matched tool CAD, profile and stock data without overwriting the user's shared tool library.
- Add named offline machine configurations for clamps, backgauge travel and cycle settings. Apply to the current project, validate pinned tooling, and invalidate previous collision evidence.
- Stabilize versioned B-Code and native CAD geometry fingerprints across FreeCAD save/reopen; restore compatible legacy embedded plans only after validation, including explicit confirmation where the prior source BRep fingerprint changed. Historical collision checks remain unverified.
- Keep the operation table's hidden horizontal scrollbar range at zero after vertical scrollbar layout and window resizing.
- Reject impossible clamp-supported Auto Tooling combinations before diagnostic Mesh proposals, and reuse measured native stock coverage for the same mounted setup without skipping collision checks for other workpiece orientations.

- Redesign the operator PDF from the supplied A4 template: horizontally oriented flat pattern, ten-column operation table with actual tooling profiles and segment stock lengths, adjacent before/after and S/L diagrams, and a full-width axial setup map in each card. Preserve configurable content, typography and warning notes. Simplify the overview to coloured stock-size swatches and deduplicate warnings by affected operation IDs, without printed W-codes. Remove the duplicate summary tooling/clamp reference; preserve real tool identities and clamp coordinates on operation cards and real tool labels when exporting the table alone. Draw one full-width machine-X setup diagram per operation with all clamps, colour-matched segments, highlighted bend span and station coordinates. Default to four compact portrait cards per A4 page with an expanded label-free tooling map, keeping exact setup values and common warning notes. Add rounded vector frames to cards, visual modules, overview and notes without altering pagination or geometry. Print a single continuous summary with fixed columns regardless of tool changes; paginate by measured row height and repeat only column headings on continuation pages.

- Keep the collision viewer action visible in Simulation even before a check; enable it only for current published collision evidence, including rejected Auto Tooling trials.

- Reorganize the English and Russian README around the current 0.3.4 workflow, with native FreeCAD 26.3 screenshots, actual operator PDF pages, tested scope and current limitations. Documentation images are linked from the immutable screenshot revision and stay outside both the runtime checkout and the installation archive.

- Remove the retired planar DFS, unused single-pose/transfer qualification paths, disconnected workspace import/playback helpers, the old PythonOCC FCStd reader and unreferenced action icons. Retain the current FAST beam search, native role resolution, planar replay, collision engine, FCStd migrations and B-Code. No change to active geometric tolerances or tooling acceptance.

- Use the workbench logo for the BendSeq Preferences category. Save applied tooling priorities to native FreeCAD preferences for new parts and restarts, while keeping saved project-specific priorities in FCStd/B-Code. Cancel does not change defaults.

- Keep the flat pattern and operation summary together on the first A4 sheet, including landscape, enlarged type and the large-first-card preset. Fit actual profile images and the flat view proportionally before compacting the overview; only an exceptionally long table continues with repeated column headers. Detailed cards and measured values are unchanged.

- Complete the localization audit for all 13 languages: translate remaining operation/evidence states, automatic backgauge choices, program stage tooltips, B-Code validation and dialog errors. Add lazy supplemental catalogs for 804 additional diagnostic messages, preserving technical IDs, numeric values and placeholders; rebuild the Russian Qt catalog without changing program data or collision decisions.

## 0.2.3 — 2026-12-20

- Activate a SheetMetal unfold separately from simulation. Edit pre-bends and finishing passes in the sequence.
- Configure timed local backups and backups on close or part changes.
- Short punches can move to a clamp with the die, workpiece and backgauge fingers.
- Compact PDF layouts retain operation diagrams and warnings. Table rows activate on click.
- Rotated parts and pre-bends retain the specified sheet thickness.
- Development tools and tests stay in Dev-0.2.3. CI runs its pinned suite against the release.

- Tasks shows the active document, unfold and plan state. Local backups are distinct from FCStd saves.
- Automatic CAD backgauge placement supports an explicit rear edge or accessible lower plane per operation. An unavailable pinned plane suppresses the stop reading.
- Backgauge preview keeps up to 128 cached positions. The save observer updates its baseline after native save completion.

- **F** measures the local flat flange to the edge or the next bend axis. Adjacent bends are measured over their shared span. The die support check uses the same flat dimension.
- **S** is the backgauge setting for the incoming shape. A star means contact is unconfirmed. The gauge can be on the opposite side from the dimensioned flange.
- **L** measures the outside dimension after the operation using the actual bend angles and theoretical corners. A dash means the reference is uncertain, varies across the flange or needs a bend that has not yet been formed. Check the drawing.
- DXF import builds native contours with the FreeCAD compound constructor, including holes. PDF export works with incomplete tooling and marks unverified settings.

## 0.2.2 — 2026-12-17

Public preview on `main`, integrated from `develop`. This remains a preliminary-assessment tool, not a production or safety certification.

### Added

- **PDF dimensions S and L.** S is the bend-line-to-backgauge setting for the incoming shape, including earlier folds and partial bends. It is included even without a visible 3D gauge. L is the calculated outside dimension on the gauged side after that operation, including an already formed return where the geometry supports it. A star on S marks an unverified setup; a dash on L means the dimension could not be established.
- **More tooling options.** Auto Tooling can try a reversed punch and real stock at alternate clamp-supported positions. When needed, the tooling, workpiece and backgauge move together. Independent punch and die lengths and per-operation assignments are preserved in FCStd. Optional virtual-tool shortening is off by default and any accepted shortfall remains conditional.
- **General preferences and About BendSeq.** The General page can hide the startup notice popup without removing the text. About shows the version and project link. New and updated interface and PDF labels cover all 13 supported languages.

### Changed

- **Simpler Tasks.** Mesh has one button, **Check for collisions**. Time limit and minimum penetration volume remain shared with Auto Tooling; display grouping, transparency and virtual-tool shortening are also in **Edit → Preferences → BendSeq → Collision check**. Simulation and PDF have separate preference pages.
- **Consistent previews and saved plans.** Simulation, the Mesh collision viewer and PDF use the operation’s tooling, orientation and station. Ordinary FCStd documents do not load the simulator just by opening or activating the workbench. Saved BendSeq plans are checked before loading; an invalid plan is not overwritten.

### Improved

- **More responsive checks.** Mesh and Auto Tooling run as cancellable jobs, reuse matching geometry and skip redundant work. A confirmed collision can stop an automatic tooling trial early without shortening a manual Mesh check.
- **Less repeated work.** Manual bend selection reuses unchanged scene elements; PDF export reuses surfaces, machine geometry and recorded collision poses. The installation ZIP excludes development files and optional demos; examples remain available via links.

### Removed

- The standalone **Save latest collision** button and duplicate settings in Mesh Tasks. Saved bend plans, collision viewing and PDF export remain.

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
