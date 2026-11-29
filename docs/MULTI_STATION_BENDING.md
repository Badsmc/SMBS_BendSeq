# Multi-Station Bending

Target branch: `feature/multi-station-bending`, based on `Dev-0.2.1` at
`cb64893`. The feature branch includes split-bend playback and segment sizing.
The project version stays 0.2.0.

## Architecture

- `BendingStation` represents an installed pair and its actual local section
  intervals. A station's X datum translates both tools into machine X. The
  intersection of punch and die coverage determines usable longitudinal ranges.
  An inactive station is excluded from assignments but its tools remain mounted.
- `StationSetup` holds machine limits, stations and operation-ID assignments.
  Pre-bend and finish use independent station IDs. The physical fold graph and
  `FoldState` continue to be the source of geometry.
- The existing `machine_station_planner` and `multi_station_screening` modules
  sample cross sections of one pose with one tool pair. These are sampling
  positions, not installed stations. Keep them as consumers of machine geometry.
- Machine pose already accepts a desired machine X midpoint. The station layer
  will select an eligible midpoint from actual tool coverage and pass it through
  this contract, including at both ends of transfers.
- Shared strokes require one station for every member. A continuous tool cannot
  bridge a different bend line in the gap. Grouped forming remains unverified
  until the existing collision engine samples the simultaneous geometry.
- Keep the legacy single-pair path when a session has no station configuration.
  A separate station setup must never be silently discarded to run a legacy check.

## Phases and evidence

| Phase | Scope | Status |
| --- | --- | --- |
| A | Architecture, station and operation-assignment contracts | Implemented and covered by headless regression tests |
| B | Manual tooling, inventory, layout, assignment UI | Layout, stock and session draft editor implemented; native FreeCAD acceptance pending |
| C | Coin3D, station-specific machine pose, transfers and gauge | Machine Pose, native station preview and explicit transfer preview implemented; static backgauge and assigned-station forming preview implemented |
| D | Shared-ram motion and all installed component checks | Sampled sheet vs. installed punches and dies integrated; other machine components pending |
| E | Bounded FAST search with station transitions and cached feasibility | Fixed-order station assignment available; joint FAST search and collision filtering pending |
| F | FCStd snapshots, templates and PDF | FCStd and JSON templates implemented; station PDF report available; annotated views pending |
| G | Synthetic FreeCAD demos, complete regression inventory and 1/2/3/5-station benchmarks | Pending |

Geometry, mounting data, permitted ram stroke and load evidence must be checked
before reporting compatibility. Missing evidence stays unresolved. Sampled states
and unchecked motion intervals must stay distinct. The 30–60 s search target
has not been measured for multi-station search.

### Longitudinal layout

The existing segment planner selects stocked, clamp-supported chains. The
station layer reserves the mounted segments of all other stations before
replanning one pair and requires full coverage for the requested span. Manual
validation rejects an out-of-bounds station, insufficient inventory, insufficient
spacing or an unsupported punch. Auto layout searches fixed-clamp event
positions from left to right in station order. A failed search is evidence about
this layout order, not proof that no arrangement exists. Height compatibility,
tool mounting datums and workpiece clearance require further integration.

Phase A passed 115 headless tests. The Phase B layout backend passed 119.

### Preparing a layout

Load a part, then open **Tooling → Stations**. Enter the press limits in
machine X, the minimum gap and the required span of each pair. Choose tools
from the existing library. **Calculate segments** uses the inventory sidecars
and actual configured clamps. Set X numerically or drag a colored span to a
different location. **Duplicate station at X** reserves a second copy of the
segments, and requires a distinct valid mounting position. Use the operation
selector to assign each step, including staged bends, independently.

The operation table shows the assignments. FCStd saves the station layout
with the part, and the dedicated station cycle uses these assignments.
An installed station layout selects the multi-station FAST path and routes
the Mesh run action to sampled OCC verification of the station cycle. The
layout editor checks longitudinal clamp support. Height, mating datums
and motion clearance are outside the layout check.

The Qt editor was exercised offscreen with two stations, synthetic stock,
duplicating and removing a station, assigning a stage, and auto layout.
The full headless suite passed with 119 tests.

### Machine Pose adapter

`resolve_station_poses` uses the assigned station's usable X intervals and the
existing midpoint generator. It resolves one authoritative Machine Pose frame,
then places the full span at each candidate X coordinate. No candidate is
returned if coverage is insufficient or interrupted. A shared stroke requires
the same enabled station, equal current angles and the existing geometrical
shared-stroke rules. PREBEND and FINISH can resolve independently at different
positions. The returned frame is only a rigid placement. It has no native
contact, gauge or collision verdict.

Three new headless tests cover fixed station coordinates, grouped alignment in
both loading orientations, insufficient coverage across a gap and independent
stage positions. The full suite passed with 122 tests.

### Installed Coin3D preview

**Tooling → Stations → Preview stations in 3D** draws the current station
layout in the existing Coin3D viewer. The installed CAD meshes reuse the
mesh screening loader and fixed machine-X segment spans. Punches share the
existing punch motion node. Dies remain fixed. Disabled stations are still
visible as installed tooling. The selected operation's assigned station is
highlighted, and Machine Pose places the sheet in the state before that
operation. The original session angles are preserved. An unassigned selection
shows the tooling alone. Standard playback uses the existing single-pair
controller. The station preview is a separate static view.

The preview rechecks stock and clamp positions and requires verified native
FCStd geometry. For now, it rejects different punch top or die base heights
measured from the native meshes. This restriction supports a common visual
mount plane. It does not validate mounting datums, force or ram travel.
The static layout preview has no collision overlay. Failures and
preview results are logged as `STATION_LAYOUT_REJECTED` and
`STATION_PREVIEW_*` in the existing debug journal when enabled.

Validation: 124 headless tests and an offscreen Coin3D smoke test using the
available FreeCAD 1.0 runtime. The smoke test changed ram Z without rebuilding
the tool nodes and switched back to the single-pair viewer path. Native CAD
loading for an actual multi-station job and full FreeCAD 1.1 GUI acceptance
remain pending.

### Previewing a transfer

Assign stations to two consecutive operations. In **Tooling → Stations**,
select the first and click **Preview transfer to next operation**. The preview
uses a copy of the fold state after the selected operation and reuses the two
Machine Pose frames. The existing rigid-transfer interpolation moves the sheet
between those frames while the mounted tools stay parked. The destination is
highlighted on arrival. Closing the editor, redrawing the normal scene or
changing the draft stops the preview.

The interpolated path is unchecked and may pass through tooling or machine
components. Grouped strokes and the automatic forming cycle are not integrated
into this preview. The gauge only appears at the destination. Debug events record the source,
destination, duration and explicitly unchecked status. The headless suite
passed 125 tests, including transfer endpoint and fold-state checks.

### Backgauge at a station

The static station preview uses the transformed sheet faces to resolve the
rear edge. In automatic mode the existing finger placement follows the edge
in machine X. Manual X remains absolute. The entire finger envelope must fit
inside the layout X bounds, which are not calibrated finger travel limits.
The shared depth and height must reach both edges. Native CAD envelope checks
apply the configured Z travel and test all installed dies independently,
including disabled stations. Results and rejections go into the debug log.
During transfer the fingers remain hidden and appear at the destination only
if the static calculation succeeds. This does not check swept motion, actual
finger travel in X/S, punch, beam, or collisions with all other components.

### Previewing the assigned forming sequence

After assigning every operation, select **Tooling → Stations → Play / stop
station cycle**. The preview uses a private copy of the fold state and the
existing PressCycleController. Each operation uses the selected native
station's tool datums and a Machine Pose midpoint that fits its span. The
existing transfer interpolation takes the formed sheet to the next operation.
The Coin3D punch group moves with the ram and the dies remain fixed. The
backgauge is drawn only in the approach and contact phases if the existing
static check succeeds. Click the button again to stop, or close the editor.
The standard simulation still uses the single-pair workspace controls.

Missing assignments, insufficient coverage and incomplete tool datums prevent
starting. STATION_CYCLE debug events include the operation, station and phase.
The preview currently plays operations individually. Grouped strokes remain pending.

132 headless tests cover the current branch, including a 30-degree pre-bend
on S1, transfer, and 90-degree finish using a different die on S2. GUI playback
and real CAD assembly have not been exercised on FreeCAD 1.1.3.

### Collision sampling during the station cycle

The forming-cycle preview checks the initial pose, phase/operation changes,
and intermediate poses at roughly 0.15 seconds of simulated motion. It uses
the same native sheet components, Machine Pose and installed tool solids as
the rest of the simulation. An AABB filter precedes the OCC common-volume
calculation. Every mounted punch follows the shared ram, including punches
on disabled stations. Dies remain fixed. The first confirmed penetration
above the numerical volume tolerance freezes the scene and highlights the
tool, workpiece component and available overlap bounds. An OCC calculation
failure stops the preview as unverified. Debug events record phase, component,
tool, station, overlap, and sample count.

The sampler checks the installed punches and dies, loaded CAD frame and moving
beam, the configured or displayed clamp blocks, and the positioned backgauge
fingers during approach and contact. The CAD solids and their placements come
from the same Coin3D geometry and mounting offsets, even when the frame is
hidden. Missing obstacle geometry is listed in the cycle result and debug log.
The backgauge follows the existing static positioning model. Its own motion
between positions is outside this check, as is the isolated transfer preview.
A result without collisions applies only to the sampled positions. FAST uses its own shortlist of tool-solid samples from the same cycle.
The Mesh run action uses the same station cycle and loaded solid components,
honors its time and overlap settings, and reports incompleteness separately.
Station findings are available in the viewer and debug log. The legacy
standalone Mesh BVH report and collision-file exporter are still single-pair
features.

Native tests cover a neighboring tool strike, shared punch movement, absolute
obstacle offsets and the clamp/beam/finger coordinate mapping. The packaged
frame and gauge files could not be loaded as solid assemblies in the headless
FreeCAD 1.0 installation, so those positions were verified on synthetic solids.
Interactive playback and the packaged CAD models still require verification
under FreeCAD 1.1.3.

### Assign, save and export a station layout

**Tooling → Stations → Suggest stations for current order** retains manual
assignments, fills unassigned operations, and ranks feasible choices first by
number of station changes and then by longitudinal movement. It reuses the
station cycle's angle, available span, tool datum and pose checks. Its result
is a proposal with no collision verdict. Run the station cycle for sampled
checks. The station suggestion keeps the current operation order. The debug log records
the ranked plan and exclusions.

Save the FreeCAD document normally to keep station geometry settings and
assignments by operation ID, including staged operations. Old documents
without this optional data still open in the single-pair mode. **Save layout
template** exports the machine limits and tool layout without project-specific
assignments. Import checks the current segment inventory and clamp layout
before replacing the active plan.

**PDF → Station layout and assignment report** exports a scaled press layout,
numbered stations with installation coordinates, clear gaps, tool IDs and
optional segment ranges. Operation sheets show the assigned station and use
Machine Pose for the nominal setup and bottom-of-stroke views. Backgauge values
use the station preview's static target resolver. Existing PDF settings control
the overview, visible tooling, segment text, views and gauge information.
Incomplete assignments or unavailable geometry leave the setup views out and
give the reason. Station-cycle collision findings are not exported here.

### FAST search across stations

With a loaded station layout, the FAST toolbar action opens the station FAST
search. It can also be run directly from **Tooling → Stations**. The existing
beam search ranks combinations of operation order, loading orientation and
station while retaining explicit station assignments and manual orientation
locks. Stage prerequisites remain mandatory. Tool coverage and forming model
compatibility filter candidate transitions. The extra ranking terms default
to 4 points per station change and 1 point per 100 mm of longitudinal travel.
The search keeps alternatives with different recent stations in its beam.

The native shortlist screen runs the same station cycle as the viewer.
It excludes routes with confirmed tool penetration and retains routes only
after a completed sampled tool check. Each phase boundary and approximately
every 0.5 seconds of simulated motion are checked. The result covers installed
punches and dies at those samples, with the frame, beam, clamps and fingers
available in the separate station cycle preview. Missing inputs, failed
screens and timeouts are logged rather than counted as clear. The overall
search budget allows 30 seconds for the beam and 15 seconds for verification,
in addition to reading and mounting the tool library.

Before enabling shared strokes, a headless FreeCAD 1.0 run on a synthetic 10-bend part used real OCC sheet
solids and out-of-contact proxy solids to measure the tool broad phase. This
does not measure a shop part or complex imported tooling. The shortlist had
eight routes in each configuration. Verification reached its time budget
after the routes below had passed.

| Stations | Beam search (s) | Total search and sampled verification (s) | Routes passed |
|---:|---:|---:|---:|
| 1 | 0.44 | 15.47 | 2 |
| 2 | 0.28 | 15.34 | 2 |
| 3 | 0.26 | 15.29 | 3 |
| 5 | 0.31 | 15.33 | 3 |

### Shared strokes

**Combine compatible coaxial bends** uses the existing geometric grouping
for consecutive full bends assigned to the same station. A single signed
angle, orientation, fixed panel, equivalent bend-zone dimensions, independent
moving panels and continuous punch and die coverage across the full group
are required. The group cannot straddle a different collinear bend. The
cycle, tool sample screen and nominal PDF use the grouped center and common
stroke. Stage assignments stay independent. If the grouped candidate hits
installed tooling during a sampled check, FAST can retry the same route
with separate strokes within its remaining time. Applying the route also
applies the verified grouping setting. The setting persists in FCStd and
layout templates.

All 147 tests passed with the FreeCAD 1.0 and offscreen Qt runtimes and
Python UTF-8 mode. The plain Python run skips five native/OCC tests and
two Qt PDF tests.
The native tests include a two-station preliminary and finish bend with
sampled OCC verification. An offscreen smoke test used native
PropertyFileIncluded to save and reopen FCStd. Real machine/tooling timings,
interactive FreeCAD 1.1.3 acceptance, the multi-station collision-file exporter,
and full technology and force validation remain open. Station screening
rejects geometric tool interference reported by the forming model, mismatched
declared V opening, and a known flange too short even to reach the die
shoulder. The flange check uses an upper bound from the available flat panel
outlines. It neither computes load nor certifies support over the whole bend.
