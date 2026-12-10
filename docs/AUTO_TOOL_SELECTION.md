# Auto Tool Selection

Experimental tooling-selection and multi-station workflows for the loaded
part. This document covers the integrated implementation in `Dev-0.2.1`;
the historical "Next increments" list from the initial prototype is superseded
by the implementation sections below.

- Read the existing ToolingCatalog and segment inventory without modifying files.
- Use the segment assembly planner with full punch coverage and operation-specific
  requirements; preserve manual assignments and report incomplete inventories.
- Include the current shared-stroke span where available.
- Rank tooling alternatives using feasibility, flange advisories, segment count,
  excess length and sequence/tool-change costs as described below.
- Missing or insufficient stock, failed clamp layout and search limits are explicit.
- A known short flange may receive a nominal V/2 advisory or be rejected where
  the declared die opening makes support impossible. Unknown flange dimensions
  remain unknown and keep the candidate unverified; they are not proof of fit.
  The full V opening remains unchanged for force and forming calculations.
- Results remain candidates, not a clearance or process certificate.
- Cooperative search budgets are checked between operations/pairs; individual
  native planner and CAD calls can overrun them.

The integrated workflows remain experimental. Validate them in native FreeCAD
with the actual machine, tooling library and representative parts before release.
No version bump is implied by this development documentation.

## FAST integration and diagnostics

Review up to five inventory candidates with independent FoldState, real selected
profiles and a common physical assembly. Each review uses the existing FAST
(4 s) and sampled Stage B (2 s); ranking preserves uncertain and obstructed
candidates. The 40 s overall target is cooperative, not a hard deadline.
Only the pair and its verified source-CAD layout are applied, not the FAST
sequence. The operator can rerun the normal FAST workflow before Mesh.
Native Qt/CAD work is performed on the GUI thread between event-loop turns;
Stop takes effect between pairs. Inventory work runs off the GUI thread.

Existing Desktop journal, when enabled: AUTO_TOOL_START*, INVENTORY_FILTER,
PAIR_STARTED, PAIR_LAYOUT, PAIR_ERROR, SHORTLIST, REVIEW_STARTED, PROFILE_LOADED,
FAST_STARTED/RESULT, 2D_STARTED/RESULT, REVIEW_RESULT/ERROR, FINISHED,
CANCEL_REQUESTED, STALE and APPLY_*; one run_id connects the events. Reports
include rejected pairs, timings, tracebacks, stock and machine inputs. No upload.

Native span verification and application are logged before and after the CAD load and layout change. Staged bends use physical bend lengths, not synthetic operation IDs. UI acceptance is pending.

## Apply complete candidate and optional Mesh

The selected candidate's operation IDs, locked orientations and actual shared
stroke coverage are checked against its own sequence, not the original order.
Apply commits the tool pair, source-CAD-verified physical layout, and exact
FAST operation order/orientations via the normal FAST application path after
the contextual page closes. Mesh (checked by default, user can disable) starts
only if the same identity is still active. The standard Mesh budget and overlap
preferences are reused. Mesh reports remain sampled and may be incomplete.
No automatic substitution of another pair after a collision; the user can
rerun selection. AUTO_TOOL_APPLY_REQUESTED/STARTED/SEQUENCE_STARTED/RESULT,
FAST_LAYOUT_COVERAGE/REJECTED, APPLY_ERROR/TOOLING_ROLLBACK/ROLLBACK_ERROR and
MESH_STARTED/OPERATION/RESULT/FINISHED/SKIPPED/ERROR share the same run_id.
Earlier description of pair-only application is superseded by this increment.

## Bounded Mesh alternatives

Opt in with the new checkbox before applying. Try the selected pair first,
then at most two other FAST-reviewed pairs, in rank order. Retry only on a
confirmed collision in the current sequence; incomplete, conditional, failed
or sampled-clear reports stop the chain. A collision does not prove the tool
itself cannot be used with another order. The total application/Mesh target
is 120 seconds, with individual Mesh limits capped by the remaining budget;
native calls are cooperative and may overrun. A failed application stops,
and the last applied setup remains visible (no silent restoration after a
collision). User input/part/library/settings changes invalidate the chain.
The existing Mesh result and collision display are used for the last attempt.
All attempts are correlated with the same run_id and attempt index, including
RETRY_ATTEMPT_STARTED, RETRY_DECISION, RETRY_FINISHED and RETRY_ERROR.
Runtime UI validation remains required; no continuous safety certificate.

## Punch orientation alternatives

Opt in to both normal and reversed 180-degree variants. The top five physical
pairs share the existing cooperative 40 s search budget; not all variants may
be reviewed. Each orientation is an independent FAST/2D result and Mesh retry
identity. Inventory/segment layout is shared; the same physical punch is not
duplicated. Explicit sidecar metadata allow_reverse_punch=false preserves the
library default only. Mounting/force compatibility is not established by this
option. Use session-local profile copies, never save orientation to the library.
FCStd restore accepts the alternate orientation only if the exact saved profile
fingerprint matches; other profile changes still fail closed. Log orientation
request, actual/default values, result and retry orientation under the same
run_id, and restore separately. Native FreeCAD acceptance remains pending.

## Material and preliminary force screening

The Auto Tool Selection task has a user-editable material library (name/grade,
Rm in MPa and required source), explicitly saved in FreeCAD preferences. No
material strength is guessed. Optional nominal machine force is entered in kN.
Thickness and target bend angles come from the bend model. The reference
formula F[kN] = 1.42 Rm t^2 L / (1000 V) is from
https://www.harsle.com/bending-force-calculator/ (air bending, 90 degrees).
Only 90-degree single strokes are screened against declared ratings;
non-90 and staged operations are reference-only. Shared stroke force is the
sum of actually bent lengths, not the outer span including gaps. No force is
inferred from tool length. Optional sidecar metadata keys:
`max_load_kn_per_m` (positive numeric kN/m) and `load_rating_source` (nonempty
manufacturer reference); ambiguous legacy maximum_load is ignored. Unknown
ratings remain warnings. A reference estimate above a declared rating rejects
that candidate, not the tool for every possible job. This is not a press/tool
load certificate: mounting, concentrated/off-center loading, tool geometry,
actual radius, springback, other bending methods remain unverified.
AUTO_TOOL_TECHNOLOGY_PAIR and AUTO_TOOL_TECHNOLOGY_FAST_STROKES record full
inputs, formula, ratings, warnings, estimates and reasons. Material save
and validation errors are recorded too. Per-project technology persistence,
tool rating editor and PDF integration are pending.

## Automatic multi-station draft

Merged the current multi-station feature into the auto-tool branch. Use
Tooling → Stations, enter the machine X bounds and minimum gap, choose a
maximum station count and optionally a saved material and machine force.
Automatic station selection searches a bounded beam of layouts and assigns
all existing operations (including separate stages) without changing order.
The existing station segment planner reserves stock globally, validates
clamp support, machine limits and gaps. Per-operation technology estimates
reuse the single-pair engine. Search prefers fewer stations, then fewer
warnings and transitions; no exhaustive solution guarantee. Existing draft
is replaced only after confirmation and a complete revalidated result.
The station editor can preview the draft with its existing station preview.
Station force for staged operations is reference only. No simultaneous group
forming, adjacent-tool collision verification, mounting height certification,
station-aware FAST, persistence or PDF are claimed. Single-pair Auto Tool
Selection is blocked while a station draft is installed.
AUTO_TOOL_STATION_* events record inputs, per-operation compatibility,
stock rejection, X trials, beam depth, limits, cancellation and application.

Legacy single-pair FAST, Mesh, OCC and PDF entry points refuse a nonempty
station draft; draft edits invalidate prior live evidence. This avoids treating
single-pair results as verification of the installed multi-station layout.

## Station-aware sampled Mesh

Tooling → Stations → Check all mounted station tools (Mesh). Uses the assigned
station cycle and shared Mesh BVH/OCC engine, with fixed X segment coordinates.
All installed tools, including disabled stations, are checked; all punches
share ram Z. Neighboring-tool hits cannot use active forming contact or
conditional end-zone exemptions. Native mount-height mismatch and missing
assignments fail closed. Report labels operation, active and hit station,
component, phase and overlap. STATION_MESH_* events correlate native profile
loading, BVH construction, per-sample pose and hits, errors and full report.
Only sampled approach/forming/retract for individual operations is implemented.
Transfers, simultaneous groups, clamps, gauge, machine body, tool-tool contact,
containment without surface crossing and continuous motion remain unchecked.
The station editor report is not stored as ordinary single-pair Mesh evidence.

## Transfer sampling and FCStd persistence

The station Mesh engine samples the actual PressCycleController transfer path
with the ram parked at the current operation's upper position. Sampling uses
at least 8 intervals, nominal 25 mm frame translation / 10 degree rotation,
with a 128 interval cap (exceeding it returns incomplete). Rotating workpiece
extremities may move farther than frame translation. Reports include transfer
samples and STATION_MESH_TRANSFER_STARTED/FINISHED. No continuous clearance.
The optional station_draft field in existing FCStd schema 1 stores the machine
bounds, gap, installed sections, orientations and assignments. Strict decoding
rejects invalid dimensions, overlap and stale operation IDs. Existing files
without this field continue in single-pair mode. Restored draft remains
unverified; stock and clamps must be revalidated in the active library.

## Station FAST

The station editor can search sequences for an existing complete assignment.
FAST selects each operation's own proxy tooling and adds an 8-point penalty
for changes of station. The top candidates are validated by building isolated
station cycles (actual stroke and placement), then the operator selects one.
Application uses the normal FAST order/orientation path, with the installed
setup unchanged. Neighbor collisions are NOT eliminated by FAST; run the
station Mesh afterward. The search is bounded, not a joint global optimum over
all station allocations and sequences. STATION_FAST_* logs inputs, report,
rejected candidates and application.

## Station schedule PDF

The Stations editor and standard PDF command (when a station draft exists)
export a native Qt PDF with explicit DRAFT status, actual X intervals, tool
IDs, orientation, machine bounds, gap and current ordered operation-to-station
assignments. This is a schedule, not the legacy diagram-based bend instructions.
No collision pass is embedded or implied. STATION_PDF_* logs export and errors.

## Native sampled machine geometry supplement

In the station editor, Mesh surface-crossing checks are supplemented by
AABB + OCC common volume on every remaining sheet component/tool pair.
Configured clamp boxes move with the ram. If registered machine-frame CAD is
available, fixed bodies and moving beam use exactly the same mount reference
as Coin. Static gauge CAD at resolved approach positions is also checked.
Unavailable CAD and unresolved gauge targets are explicit in the report and
STATION_MESH_SCENE_* events. Dynamic gauge trajectories, tool-tool contacts,
simultaneous shared strokes and continuous movement are still unverified.
Native operations share the cooperative Mesh budget; a timeout is incomplete.

## Shared station assignment, templates and diagram PDF

Integrated the station-specific declared-limit/pose validator and the existing
advanced station PDF pages from the parallel multi-station branch at 72caad9.
The standard PDF Tasks panel selects station mode automatically when a layout
is installed and cannot silently switch to legacy single-pair export.
It includes a scaled station layout, coordinate/segment list and nominal
operation views using Machine Pose; collision evidence is not certified.
Reusable JSON templates omit part-specific operation assignments. FCStd uses
the versioned station_setup field; older auto-tool station_draft files still
restore via the same strict codec. This supersedes the simple table-only PDF.

## Full automatic station planning

Opt in to FAST + Mesh beside Automatic station selection. The bounded stock
search retains up to three complete layouts; FAST reviews each and sampled
Mesh reviews up to three candidates on isolated sessions. The review target
is 90 s plus inventory search, cooperatively enforced. Inspect the ranked
status, tools and order before explicit Apply. Confirmed collisions and
errors cannot be applied here. Incomplete or unchecked candidates remain
unverified. AUTO_TOOL_FULL_* logs all review phases and application. Current
setup remains unchanged during review. No global optimum or continuous
clearance is claimed.

## Release acceptance checklist

The integrated branch remains version 0.2.0. Before merging to develop:

- Test single-pair and station workflows with the actual FreeCAD 1.1.3 runtime.
- Exercise two and three stations with real FCStd punches/dies, known neighbor
  and transfer collisions, and differing mounting heights.
- Check stop/error recovery, original sequence preservation, FCStd reopen,
  template import/export, station operation PDF views and Debug Log.
- Measure wall-clock budgets on 1/2/3/5 stations and 10/50/100 tool libraries.
- Verify native machine CAD, clamp dimensions and static backgauge positioning.
- Explicitly reject any claim of continuous or grouped forming clearance while
  those scopes remain unsupported. Do not promote unchecked results to PASS.

The final translation/verification workflow on 528a13a's regenerated tree
ran 176 tests (174 passed, two Qt PDF tests skipped); the separate Qt PDF CI
job closes the headless Qt test gap. Interactive FreeCAD and manufacturing
acceptance remain manual gates, not implied by CI.

The manual table/banner, single-pair shortlist and station planner use the
same V/2 helper. FLANGE_DIE_CHECK, AUTO_TOOL_FLANGE_SUPPORT and
AUTO_TOOL_STATION_FLANGE_SUPPORT record the full opening, flat flange and
nominal threshold. A passed geometric screen is not a forming guarantee.

## Segment inventory prerequisite

Automatic single-pair selection requires a declared physical stock inventory for
every punch and die. The FCStd profile and its reference geometry do not prove
how many physical segments are available or their lengths. The selector
therefore does not convert `reference_length_mm`, a parametric recipe length,
or a zero quantity into stock.

Before running Auto Tool Selection, open Tooling, select each punch and die,
and use its Punch Segments / Die Segments inventory editor. Enter each actual
segment length (mm) and available quantity, then save. A monolithic tool is
entered as one segment with its actual usable length and quantity 1. Do not
enter nominal profile length unless it is the real usable segment length.
Tools with absent/empty inventories are rejected as `NO_SEGMENT_INVENTORY`;
the simple Auto Tool Selection result now displays each tool's exact inventory
rejection reason instead of replacing it with a generic no-candidate message.
The search never fabricates stock data.

## FAST operator workflow

Clicking FAST opens the native Task Panel options only; this initial menu is
side-effect-free. It does not inspect the part, run a sequence search, screen
tooling or start the inventory worker.
The panel contains one checkbox, "Auto Tool Selection", and one Search button.

- Checkbox OFF: Search runs the existing FAST sequence search with only the
  punch and die currently selected by the operator. It never substitutes tools
  from the library, including when no sequence is found or the 2D screen fails.
- Checkbox ON: Search starts the automatic tooling workflow. The add-on
  searches compatible punch/die pairs from the local library, reviews each
  candidate with its own tooling profiles, and searches for a bend sequence.
  No second form asks the operator to enter material or machine limits, choose
  a candidate, or press Apply. The first candidate with positive sampled review
  evidence is applied automatically; inconclusive or blocked candidates are
  never applied. Actual press-brake clamp spans are read from the loaded
  machine model when available. The algorithm never invents clamp positions.
- Closing the options page or changing no setting performs no calculation.
  The result stays in the existing native Tasks workflow; no second viewer
  shell is introduced.

The former implicit FAST-to-library fallback and the separate prominent
Auto Tool Selection button on the Simulation page have been removed. The
selected-tool and library workflows are now explicitly chosen by the checkbox.
Multi-station tools remain a separate workflow and are not substituted by the
single-pair search. Native FreeCAD acceptance is still required; sampled 2D
results are not continuous 3D clearance proof. English and Russian startup
warning text is sourced from the runtime translation catalogs.

## Continuous tool-length mode

The FAST options dialog provides a separate option to ignore segment inventory.
When enabled, automatic selection measures each punch and die from its native
FCStd solid in machine coordinates and uses the verified continuous source-CAD
span as the available tool length. The complete punch and die are each treated
as one continuous section; segment counts and sidecar `metadata.segments` are
not consulted.

A pair is length-eligible only when both the measured punch and die spans cover
the longest shared bend stroke. For example, an 800 mm punch can cover a 155 mm
bend line, while a 155 mm punch cannot cover a 156 mm line. This mode does not
stretch or synthesize tools, and it does not infer lengths from filenames or
reference-length fields. If native source geometry or its machine-space span
cannot be verified, that tool is rejected as `TOOL_LENGTH_UNAVAILABLE`.

The normal segment-inventory mode remains unchanged when the checkbox is off.
Continuous length mode still performs clamp-layout checks and the same FAST/2D
review; it does not certify mounting, forming force, or collision-free operation.
