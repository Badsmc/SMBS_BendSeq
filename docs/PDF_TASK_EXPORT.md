# Configurable PDF operator instructions (feature/pdf-task-export)

Configure PDF output in Edit → Preferences → BendSeq → PDF.
Click Bend plan PDF with a loaded part to choose the destination and generate the file.
The destination is editable directly; the optional Choose file button invokes
the native file picker. Existing files require a second explicit Generate click.

- A4 portrait/landscape; 1–10 operations per page; optional large first card.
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

Headless tests cover configuration, alpha/visibility, crop, AABB coordinates,
stale evidence and legacy startup. Real FreeCAD/Qt PDF rendering, transparency
appearance, and TaskPanel lifecycle still need interactive acceptance.

## Native print validation

Run PDF acceptance tests in a native FreeCAD/Qt application with a usable font database. On Windows, FreeCAD 26.3's Qt6 offscreen platform may expose no system fonts: placeholder glyphs produce invalid text measurements, missing characters and spurious extra pages. Do not treat those PDFs as acceptance results. Use the native "windows" Qt platform with a hidden test application and isolate FreeCAD/Qt user preferences from the installed workbench. On Linux, offscreen is suitable only when system fonts actually resolve.

After constructing QApplication and before rendering, assert that QFontDatabase.families() is nonempty and QFontInfo(QFont("sans-serif")).family() resolves to an actual font. For Russian, also verify representative Cyrillic glyphs are supported. Validate the real PDF page counts, operation ordering, and text, not just its file header. The 2-/4-card presets are maximum counts; long warnings, larger fonts or complex layouts may need more pages.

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
