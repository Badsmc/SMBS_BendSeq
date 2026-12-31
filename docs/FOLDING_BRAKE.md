# Experimental segmented manual folding brake

This development branch is **not the production release**. It adds a distinct
machine type for a box-and-pan hand brake with a clamping beam and a swivelling
folding leaf. The optional segmented manual folding brake reference preset separates published machine
specifications from illustrative geometry.

## Start here

1. Activate a SheetMetal Unfold or import and commit a DXF part.
2. Choose **CNC press brake** or **Manual folding brake** in the toolbar.
   Until a machine is chosen, simulation, tooling, program and checking
   actions are disabled. The CNC selection restores the existing press
   interface. The folding selection enables the corresponding folding
   actions; CNC-only backgauge, punch/die layout, and FAST are not used.
3. Assign or edit the common bend sequence using the normal bend-program
   window, including planned pre-bends. The sequence belongs to the part,
   not to a duplicate folding dialog.
4. Use **Machine profiles** to select a folding machine profile and **Tooling** to set the real
   finger segments, row/part X and clamped side for each operation. The
   operation table, selection, reset, previous/next, play/pause, slider,
   camera and Fit use the normal Simulation task page and native Coin3D.
5. The toolbar's **Auto Tooling** searches inventory and tests candidate
   clearance independently; **Collision check** tests the assigned
   folding layouts only. Auto Tooling uses one shared configured time budget;
   unfinished operations remain unverified. Unassigned fingers and incomplete evidence
   remain explicitly unverified or blocked. Native OCC collision
   geometry is not replaced by the display approximation. Within one loading
   orientation, a confirmed positive overlap with the full-width extruded
   bed, beam, or folding leaf can reject another lateral offset only when the
   entire offending component stays inside the same uniform X span.
   Rejected automatic trials remain distinct from the user’s assigned setup;
   the operation row displays the rejection and its diagnostic. Switching
   machines invalidates previous collision evidence, not the bend order.
6. Move the normal slider or play the clamp/pickup/fold/return/release
   cycle. The leaf, clamp beam and pedal use persistent Coin3D assembly
   transforms. The part is drawn with the original indexed panel/bend
   meshes and adaptive display-only bend resolution. There is no second
   preview window, software triangle painter or playback timer.
   **Preferences → Simulation → 3D appearance → Sheet edge color**
   highlights true thickness surfaces (including bend ends and cutouts) in
   both CNC and folding previews. The default turquoise is independent of
   lighting; collision highlighting takes precedence. The color is a local
   display preference, not part of the bend program or PDF styling.
7. Save the folding B-Code into the source Unfold's FCStd properties,
   then use native File → Save. Import/export folding B-Code on the
   Tooling page and export the preliminary PDF using the normal
   toolbar. Old collision results are not restored as current proof.

## Neutral segmented folding brake reference model

Select **Manual segmented folding brake — reference (unmeasured)** from the machine list.
The only built-in detailed reference model is the editable
[ManualFoldingBrake.FCStd](../freecad/bendseq/folding_brake/models/ManualFoldingBrake.FCStd).
The native saved bed, clamp beam, folding blade/apron and side housings
are loaded lazily from their BReps, without opening a second document.
The segment inventory is 25, 30, 35, 40, 45, 50, 75, 100, 150, 200 and
270 mm (one of each, total 1020 mm). The colored clamp/table, punch and leaf
retain the authored model's exact sections. Accessories are illustrative.
The source is a drawing-based, unmeasured reference, not OEM manufacturing
CAD. The working width is 1020 mm, clamp lift 47 mm, nominal angle limit
135 degrees and illustrative thickness limit 2.5 mm. The neutral CAD origin is at the working corner; the simulated hinge is an adjustable estimated 2.5 mm above it. This avoids penetration of the rotating leaf into the finite-radius sheet in the sampled reference cases, not a measured physical clearance. See asset provenance.

Earlier saved reference models retain their checksummed data for reading,
but the obsolete machine geometry is removed. Their selected punch
snapshots are retained as pending; old placements and evidence are
invalidated when the new machine is activated. Assign the segments again
and rerun checks. No CNC configuration is migrated or changed.

## Data and architecture

- `freecad/bendseq/folding_brake/` owns only machine-specific functionality.
  Individual modules separate profile/inventory, placement and motion,
  native geometry, sampled clearance, data binding and storage, Coin3D
  scene adapter, PDF, and shared-workspace controller. No import of these solvers during normal workbench startup.
- The existing SheetMetal panel graph and finite-radius input (thickness,
  radius, K-factor, allowance, holes, bend identity and applied order) are
  canonical. The folding-specific deformation approximation anchors the
  fixed tangent and leaves unused arc allowance on the moving side. The
  final radius/allowance and signed absolute targets remain unchanged.
  Re-rooting can accommodate the other clamped side and negative bends
  without reflecting the model. Prior partial folds preserve their forming
  side; a missing prior setup is unverified and opposite-side finishing is
  blocked until that operation is separately modelled/validated.
- Shared machine catalogue API, independent local stores: CNC continues to
  use `machine_profiles.json`; folding profiles use `folding_machine_profiles.json`.
  Older experimental mixed catalogues are split without discarding records:
  manual records are written first, then the original CNC-only catalogue is
  atomically rewritten. Conflicting records are not overwritten. Stable CNC
  builds can therefore read their original catalogue without restoring a stale
  backup. A corrupt file in either separate store does not affect the other.
  Changing a folding profile invalidates collision evidence, preserves valid
  placements on the same model, and retains incompatible selections as pending.
- B-Code 1.0 uses the common Program/Operation records with a strict
  `OPTIONS.folding_brake` extension containing the full named machine
  snapshot. Per-operation `SETUP_SAMPLE.folding_layout` contains real
  finger lengths, positions, part center and clamped side. Press-only
  fields are rejected, and the press interpreter refuses a folding
  program. No controller transport or CNC commands are implemented.
- The machine-specific snapshot lives in the same FCStd, on the activated
  Unfold. It is checksummed, validated against the shared geometry identity
  and operation order, and does not replace the press-brake plan. A saved
  folding program can retain matching layouts after deliberate sequence
  edits, but all clearance evidence is invalidated and must be rerun.
  Portable B-Code import requires the exact current sequence/geometry.
  A local atomic recovery record is independent of the CNC plan and bound to
  the exact previous embedded folding checksum. A native save can commit a
  verified recovered manual draft even when CNC is selected; damaged,
  incompatible or changed-base records cannot silently replace a saved plan.
  The existing timed recovery setting is used; an invalid common CNC plan
  can prevent the shared recovery timer from running until that plan is
  restored. Export important work and save FCStd normally.

- Existing PDF page-size, font, colour, monochrome and supported content
  settings are used. F is the common flat-pattern measure; L is the common
  finished dimension where available. Neither is a CNC gauge setting.
  No fictitious punch, die or backgauge is shown. By default operation cards
  draw the working geometric envelopes without decorative reference-machine
  accessories; enable fit-to-machine to include the full reference model.
  The section view uses native working sections; confirmed collision cards
  include the exact recorded angle and a highlighted overlap section when visible.
  Automatic-tooling rejections are reported separately from assigned-tool
  collision evidence. Long warnings enlarge whole cards rather than being clipped;
  collision-only export includes confirmed collision cards. The exact decimal
  stock search avoids losing feasible fractional lengths and reuses bounded
  combination results for identical inventory and bend length.
  The native viewer caches the rigid machine meshes and updates only changed
  poses; unchanged saved folding snapshots do not dirty the FCStd.

## Engineering limitations

The current machine is a **drawing-based CAD approximation** with simplified
extruded sections and side-frame envelopes, not a fully measured CAD assembly.
The profile's maximum thickness is checked for every operation. This check
does not calculate forming force or structural capacity. Nose radius and forming geometry are preliminary; springback,
overbend calibration, material strength, clamping force, handle/counterweight
travel and true machine stiffness require real measurements and validation.
Extended and Diagnostic reviews test a proposed loading, withdrawal and
repositioning path using the configured lift. Open rigid-motion intervals
remain unverified. The actual operator path and continuous clearance during
forming between samples are **not verified**. Do not treat
a sampled clear result, PDF or B-Code as a machine-ready manufacturing release.
Obtain accurate sections/hinge coordinates and run supervised checks before use.

**Shared geometry limitation (CNC and folding):** when cut-through slots or
openings intersect a grouped bend line, the native curved bend-zone solid is
currently represented by a continuous axial strip. This can add material
where the flat pattern has a gap and cause spurious collision findings or
misrepresent the folded opening. The imported flat pattern retains the
opening. The public Mesh and Auto Tooling reports and PDFs now explicitly
mark this geometry unverified while retaining sampled hits and assignments.
Do not rely on clearance or finished geometry for these interrupted bends
until hole-aware bend-zone reconstruction and preview are validated.
Ordinary panel holes away from the bend zone are retained.


The operating phases and segmented finger selection are consistent with
typical manufacturer documentation, e.g.
[Grizzly G0578 manual](https://cdn1.grizzly.com/manuals/g0578_m.pdf).
That manual is a reference for the type of machine, not a specification of
the specific reference machine.

## Regression checks

`test_folding_brake.py` covers finite-radius anchoring, signed angles,
re-rooting, staged folds, inventory and real coverage, shared catalogue,
portable B-Code, stale geometry/order handling, cancellation, native OCC
positive/negative collision fixtures, FCStd reopen, and native Qt/PDF.
All original press-brake modules retain their previous machine semantics.

The shared-workspace regression additionally verifies the unselected/CNC/folding
command gates, the original single timer and Coin3D scene, row selection,
slider/play/stop, B-Code persistence, return to CNC, interpolated pose
endpoints, and equivalence of cached versus freshly constructed OCC
machine bounds and volume. CPU frame preparation measurements do not
measure actual on-screen GPU frame rate.


## Diagnostics

Use the existing opt-in Debug Log (the installation-level debug feature
must be enabled). It writes to the same local `SMBS_debug_log(...).json`
as CNC; manual events have prefix `FOLDING_` and machine_mode
`FOLDING_BRAKE`. The workspace records profile and operation identity,
assigned segments, sampled poses, exact collision findings/volume, auto
candidate results (including reused proofs), elapsed times, exceptions,
embedded FCStd staging and B-Code/PDF transfers. Playback records phase
changes and at most about one periodic sample per second, not every frame.
No extra file, network telemetry or logging by default.

Simple collision checking tests the committed finger layouts only. An
unassigned operation stays blocked and never obtains a clear result from a
visual-only suggestion. Invalid inventory or line coverage stays blocked
with its concrete reason. Positive collisions remain visible even when
grip/flange limits prohibit forming. Reports show the available and required
straight lengths. A still-flat, parallel, full-span connecting bend between
proven rectangular panels can extend the available reach; a previously formed
bend, a cutout or an unproven bridge cannot. A layout-independent limit
rejects the remaining positions for that punch/loading-side family.
Collision review highlights the actual native intersection bounds rather than
overlapping component bounding boxes. Passive already-formed bend zones
reuse their exact local solid under rigid transforms.

### Folding-only collision performance

The configured time limit applies to the whole check, not an irrevocable
equal allotment per bend. Each operation receives an initial fair slice;
unfinished screens resume from the exact pending pair/sample with unused
time until the global deadline. Auto Tooling also resumes timed-out tool and
loading-side candidates instead of discarding them at the first slice. A
changed earlier automatic assignment invalidates later affected evidence.
Unfinished and cancelled operations retain explicit non-clear statuses.
One native OCC call can overrun a soft deadline; its exact positive finding
remains evidence, not a certificate of a completed plan.

The folding engine uses native component bounds, conservative oriented
bounding volumes and a hierarchy of exact CAD face bounds. A separation
proof cannot discard containment or uncertain surface contact. Ambiguous
positive-volume overlap uses exact OCC Common (same 0.0001 mm3 criterion);
frame contact still uses exact boundary distance. The default 5-degree
sampling, geometry, motion phases, warning and capacity rules are unchanged.
The private bounded caches reuse stationary shapes, unchanged rigid-subtree
self checks and already tested identical poses only within one immutable
screen. They are released at the end of the run and never shared with CNC.
Debug logging includes broad-phase, exact-query and reuse counters and
sample yield/resume events. CNC geometry, collision engine, weights,
preferences and tool assignments are unchanged.

PDF export opens a native Tasks page with Choose/Generate. Unverified or
incomplete evidence is labeled and never assigned as a clear saved program.


### Independent manual punch library

Open **Tooling**, then **Manual folding punch library**. Create a parametric
clamping punch from the new machine mounting template by entering segment lengths/quantities,
or import a saved FCStd containing exactly one closed solid (a single Body or
unambiguous Part feature). Orient the tool length along X, the nose toward +Y,
and the bottom toward -Z before import. The imported BRep is translated to its
reference planes, not rotated, stretched or recomputed. Imported tools retain
their actual segment length; use separate models for non-identical geometry.
New parametric tools use the fixed reference mounting section; older saved tools retain their original section and imported tools retain their exact solids. The beam no longer follows changes in tool dimensions. The selected tool is checked for beam overlap or missing contact. The original template remains an estimated sharp-nose envelope. In the
reference punch editor, explicitly enable **Model nose radius (CAD)** to create
a native cylindrical fillet on the working longitudinal edge. A radius that
cannot fit the section is rejected, not silently reduced. Existing saved
snapshots retain the original shape; imported CAD is never rounded or scaled.
The rounded section's lost flat bearing land is excluded from the grip check.
These models do not certify mounting,
material capacity or real-machine clearance.

For each operation, open its punch cell and choose **Tooling** in the bend
parameters. Select the profile fingers or a library punch, adjust the segments
and position, then **Apply**. The assigned punch snapshot and segments belong to
that operation only. The manual library is stored separately from CNC tooling;
saving segment changes from **Tooling** refreshes matching punches in the
active plan when the library closes. Valid custom rows keep their order and
position. Changes made through a station apply to its draft until **Apply**.
Opening a saved project still uses its embedded snapshots. The common bend order is unchanged. FCStd/B-Code save the geometry
snapshot once per distinct tool version and reference it from each bend.
The collision check uses assigned layouts. An unassigned bend cannot pass.
Auto Tooling searches the manual library independently of the current
choice, falling back to profile stock only if the library is empty. The same
geometry and dimensions drive simulation, native collision sampling and PDF.

### Segment quantities

In **Tooling**, choose a common punch profile to assign all feasible bends.
The simulation and Stations tables identify each bend with insufficient
matching segments. Other bends retain their assignments.

**Ignore segment quantities** permits repeated use of existing segment sizes
without changing the library. Every layout in this mode is marked as virtual,
including in PDF output. The bed width, bend coverage, end overhang, thickness
limit and sampled collision checks still apply. Switching back rechecks each
row against its own punch inventory. FCStd and B-Code retain the mode and
the selected punch for bends still missing a suitable layout.

### Visualization colors

In FreeCAD **Edit → Preferences → BendSeq → Simulation → Visualization colors**,
choose individual colors for sheet faces, bend surfaces, cut edges, collision
and conditional highlights, CNC segments/frame/clamps/backgauge, and the
manual folding machine (including the bed, clamping beam, folding beam and
side assemblies). The three CNC segment colors repeat in order; adjacent
manual fingers retain alternating brightness. The 2D tab also lets you
customize the flat pattern, or follow the FreeCAD light/dark theme. Apply
saves global preferences and recolors current scene materials without
recalculating geometry or changing the camera. Reset restores all defaults.
Collision results, machine profiles, B-Code and PDF colors are unchanged.

### Collision diagnostic evidence

The existing operation results and diagnostic log retain representative
automatic-search rejections for each tool and loading orientation, including
segment lengths, measured versus required straight lengths, sampling count and
whether that tool/side search finished. A rejected candidate is not assigned
tooling and does not prove a collision of the committed setup. A check that
failed before geometry sampling is not a geometric collision. The original
tooling editor, operation tables and simulation controls are unchanged.
Neither CNC validation nor the manual physical limits have been relaxed.

## Workbench preferences

Both machine types use the same native FreeCAD **BendSeq** preference pages.
General recovery/disclaimer options, appearance colors, PDF formatting and
collision-view opacity are shared. The Simulation page has separate CNC
cycle controls and manual folding/return/clamping speeds; sidewall opacity
is linked to the existing manual preview slider. The Collision page provides
a separate folding time budget (for both assigned-tool checks and Auto
Tooling) and angular sampling step. Denser sampling costs more time and is
still not a continuous clearance guarantee. Changing the step invalidates
previous folding collision results but preserves the program and assigned
tooling. CNC cycle and collision defaults are unaffected. The manual machine
uses a fixed overlap tolerance of 0.0001 mm³. Machine profiles and tooling
libraries remain separate, and local preferences are not exported into B-Code.

### Shared operator interface

The existing CNC user interface is the reference for both machines. The
Machine Profiles command opens the same modal catalogue manager (Save current
as / Edit / Delete / Apply / Close). Editing a detached profile does not apply
it; the built-in reference and embedded project snapshots cannot be deleted
as catalogue items. The folding editor has machine-specific geometry tabs.

The Tooling task reuses the CNC card and the same library button. The manual
library uses the shared list/inspector/action layout with only the Punches tab.
The CNC punch/die/clamp/backgauge data and manual finger inventory remain in
independent libraries. The program window has the same Flat Pattern, Stations
and B-Code pages for both modes; the manual station page shows the segment
layout editor and operation list, with local drafts until Apply. The manual
B-Code page shows the actual validated folding snapshot and permits raw edits
only against the identical committed geometry and operation order. Edit the
sequence in the common sequence editor, and tool placements in Stations.
Changing the display or browsing a library does not change validation evidence.
