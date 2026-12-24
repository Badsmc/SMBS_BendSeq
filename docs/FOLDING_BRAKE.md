# Experimental segmented manual folding brake

This development branch is **not the production release**. It adds a distinct
machine type for a box-and-pan hand brake with a clamping beam and a swivelling
folding leaf. The optional Steeltec XWS070 reference preset separates published machine
specifications from illustrative geometry.

## Start here

1. Activate a SheetMetal Unfold (or the committed DXF part) in PressBrakeSim.
2. Assign and apply the common bend sequence, including any planned pre-bends.
3. Choose **Manual folding brake** from the PressBrakeSim toolbar/menu.
4. Choose or create a machine profile. The unmeasured example is illustrative.
   Enter measured working width, bed and beam section dimensions, clamp opening,
   leaf setback, physical pivot Y/Z, frame dimensions, maximum opening angle,
   minimum grip/flange, nose radius, material-specific thickness rating and
   the actual segmented finger inventory.
5. For each operation select the real finger lengths and row/part X, or use
   automatic selection. It tries bounded, deterministic inventory combinations,
   both clamped sides and candidate positions. It does not invent fingers or
   change the assigned bend order. Automatic selection tests candidate clearance;
   ordinary collision checks only test the assigned layout. A timeout is not a
   successful result.
6. Move the time slider or play the sampled clamp/pickup/fold/return/release
   cycle. The scene can rotate, zoom and fit the entire machine or the work
   area. Translucent machine context is intentional. Preview and sampled OCC checks share the sheet and working-axis geometry.
   The optional XWS070 visual model adds decorative assembly components;
   these are not independently validated collision envelopes.
7. Save the folding B-Code into the source Unfold's FCStd properties, then use
   native File → Save. Export/import B-Code and export preliminary PDF cards in
   the folding dialog. Old collision results are not restored as current proof.

## Steeltec XWS070 reference model

Select **Steeltec XWS070 — reference (unmeasured)** from the machine list.
The native parametric assembly renders the clamp beam, folding leaf, stationary
frame, segmented fingers, handles, pedal and counterweight in their sampled
positions. Display meshes for the machine are cached separately from the native
working geometry to avoid repeated CAD construction during playback.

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
  native geometry, sampled clearance, data binding and storage, preview,
  PDF, and Qt UI. No import of these solvers during normal workbench startup.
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
  No fictitious punch, die or backgauge is shown.

## Engineering limitations

The current machine is a **parametric approximation** with simplified
extruded sections and side-frame envelopes, not a fully measured CAD assembly.
The profile's rated maximum material thickness is user input, not a force
or structural calculation. Material not matching that rating remains
unverified. Nose radius and forming geometry are preliminary; springback,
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
the XWS070 model.

## Regression checks

`test_folding_brake.py` covers finite-radius anchoring, signed angles,
re-rooting, staged folds, inventory and real coverage, shared catalogue,
portable B-Code, stale geometry/order handling, cancellation, native OCC
positive/negative collision fixtures, FCStd reopen, and native Qt/PDF.
All original press-brake modules retain their previous machine semantics.
