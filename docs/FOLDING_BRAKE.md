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
7. Save the folding B-Code into the source Unfold's FCStd properties,
   then use native File → Save. Import/export folding B-Code on the
   Tooling page and export the preliminary PDF using the normal
   toolbar. Old collision results are not restored as current proof.

## Neutral segmented folding brake reference model

Select **Manual segmented folding brake — reference (unmeasured)** from the machine list.
The default preset again uses the original detailed reference model, with the
clamp beam, folding leaf, stationary frame, segmented fingers, handles,
pedal and counterweight in their sampled positions. The neutral exact BReps
and display meshes remain cached per setup.

Existing projects saved during the short-lived schematic experiment retain
their explicit section_v2 snapshot, so their geometry and tooling remain
readable rather than being silently reinterpreted. To return such a project
to the original machine, select and apply the reference preset in Machine
profiles, reassign tooling and rerun collision checks.

Published specifications:
1020 mm working width; maximum 2.5 mm S235JR; maximum fold angle 135°;
46 mm clamp lift; net mass 285 kg.
See the [official product listing](https://www.ikh.fi/en/box-and-pan-folder-1020mmx2-5mm-steel-w-stand-xws070)
and [operator manual](https://cdn.ikh.fi/products/XWS070/file/liitetiedosto1/original/view).

The eleven illustrative finger widths, beam sections, hinge offsets,
stand and accessory dimensions are not manufacturer CAD data. The reference
preset is always flagged as unverified, even when sampled checks find no
interference. A detailed visual assembly is not a detailed collision model.

For a separate native FCStd model, run in FreeCAD's Python console:

```python
from freecad.bendseq.folding_brake.models.xws070 import make_document
doc = make_document()
Gui.activeDocument().activeView().viewAxonometric()
Gui.activeDocument().activeView().fitAll()
```

Save the generated document with File → Save As. The static, clamping,
folding, and pedal assemblies are separate editable groups.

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
- Same `machine_profiles.json` catalogue, with an explicit
  `FOLDING_BRAKE` record. Press profiles remain unchanged, and each
  machine editor filters the correct type. The original catalogue is backed
  up before introducing the first folding record: older 0.3.4 builds don't
  understand the new record, so test in an isolated FreeCAD profile or restore
  the pre-feature catalogue backup before switching to an older branch.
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
- Existing PDF page-size, font, colour, monochrome and supported content
  settings are used. F is the common flat-pattern measure; L is the common
  finished dimension where available. Neither is a CNC gauge setting.
  No fictitious punch, die or backgauge is shown. By default operation cards
  draw the working geometric envelopes without decorative reference-machine
  accessories; enable fit-to-machine to include the full reference model.
  The section view uses native working sections; confirmed collision cards
  include the exact recorded angle and a highlighted overlap section when visible.
  The native viewer caches the rigid machine meshes and updates only changed
  poses; unchanged saved folding snapshots do not dirty the FCStd.

## Engineering limitations

The current machine is a **parametric approximation** with simplified
extruded sections and side-frame envelopes, not a fully measured CAD assembly.
The profile's maximum thickness is checked for every operation. This check
does not calculate forming force or structural capacity. Nose radius and forming geometry are preliminary; springback,
overbend calibration, material strength, clamping force, handle/counterweight
travel and true machine stiffness require real measurements and validation.
Manual loading, removal, repositioning between operations and continuous
collision clearance between sampled poses are **not verified**. Do not treat
a sampled clear result, PDF or B-Code as a machine-ready manufacturing release.
Obtain accurate sections/hinge coordinates and run supervised checks before use.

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
grip/flange limits prohibit forming.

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
clamping punch by entering the finger dimensions and segment lengths/quantities,
or import a saved FCStd containing exactly one closed solid (a single Body or
unambiguous Part feature). Orient the tool length along X, the nose toward +Y,
and the bottom toward -Z before import. The imported BRep is translated to its
reference planes, not rotated, stretched or recomputed. Imported tools retain
their actual segment length; use separate models for non-identical geometry.
Parametric tools use an estimated sharp-nose envelope; the declared nose radius
is a forming constraint, not a CAD fillet. These models do not certify mounting,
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
