# Configurable PDF operator instructions

Configure PDF output in Edit → Preferences → BendSeq → PDF.
Click Bend plan PDF with a loaded part to choose the destination and generate the file.
The destination is editable directly; the optional Choose button invokes
the native file picker. Existing files require a second explicit Generate click.

- A4 portrait/landscape; 1–10 operations per page; default four compact rounded operation cards; optional large first card. Actual density adapts to keep data and warnings visible.
- Flat pattern and continuous summary share the first sheet. The layout fits the diagram and profile images to the page; exceptional long tables continue with column headers. Tool changes do not create new tables.
- Each card has an individual axial tooling map and separate F/S/L readings. Unconfirmed gauge contact retains its * marker; missing values retain a dash. Adjust font family, size (85–140%), colors and monochrome printing in preferences.
- Overview, flat pattern, bend table, tool sections/names, segment quantities,
  before/after images, separate workpiece inset, bend axis and gauge information.
- Independent visibility and 0–100% transparency for part, punch, die,
  machine frame/ram, clamps, gauge and collision evidence. 100% hides a layer.
- Punch and die segment highlighting is independent: disabling it preserves
  the real section geometry and removes distinct segment colors/seam strokes.
- Working-area crop (default) or full-machine fit. Settings persist in FreeCAD preferences.
  Export does not change live tooling, visibility or motion.
- Collision evidence is optional and comes only from a matching collision check result.
  A separate page reconstructs the recorded sampled workpiece pose and ram Z.
  The last retained exact confirmed intersection can be tessellated; other
  findings show the reported overlap bounding box, explicitly labeled.
  Conditional findings are labeled. No new collision test is run. No matching
  findings is not a clearance verdict. Backgauge is omitted on these pages
  because its exact sample position is not saved.
- Operator sheets and the export panel use the current FreeCAD interface language. Tool names, operation IDs and drawing names are preserved.

The pinned regression suite covers configuration, alpha/visibility, crop, AABB coordinates, stale evidence, native Qt PDF rendering and first-page layout at enlarged text size and landscape orientation. Test results are not a manufacturing or machine-safety certification.

## Grouped collision evidence

The Collision check task offers By bend (default) or Exact sample. Each staged operation is
separate. The grouped reference is the largest confirmed finding, or largest
conditional finding if none confirmed. Recorded AABB corners are transferred
through source and reference panel rigid transforms; changed deformable bend
zones are marked as whole components, not invented exact overlaps. Red is
confirmed, orange conditional. The map is not simultaneous collision geometry.
Part and tool transparency controls affect collision viewing only. PDF export
uses the same grouping by default, lists each finding, and can be switched to
individual samples. The collision checking algorithm is unchanged.
