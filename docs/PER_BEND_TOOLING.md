# Per-Bend Tooling Assignment

## Goal

Make the bend operation list the authoritative source for the punch and die used by each operation. The same resolved assignment must be consumed by sequence search, playback/simulation, native 3D collision checks, Mesh screening, and bend reports.

This is an operation-level model keyed by the stable `operation_id`, not by the visible row number. Ordinary bends have one operation. A staged PREBEND/FINISH pair may have separate rows and can therefore carry separate tooling assignments when the operator needs that.

## Operation table

Add the following columns to the existing operations tree:

- Punch: selected or resolved punch tool ID/name.
- Die: selected or resolved die tool ID/name.
- Tool mode: Automatic or Manual.
- Tool status: Pending, Resolved, Incompatible, or Unverified.

The tool columns must not change the existing operation ordering, drag/drop, angle, orientation, gauge, station, or stage behavior. Editing a tool cell must not reorder the row.

Manual mode pins the chosen punch and die for that operation. Automatic mode runs the existing compatibility and tooling-library selection for that operation and stores the resulting IDs as the current resolution. A failed or inconclusive automatic result must remain visible and must not silently fall back to another operation's tools.

## Single source of truth

Introduce an operation-keyed assignment book owned by the loaded part session/workspace and persisted with the FCStd project. It stores:

- `operation_id` and `bend_id`;
- assignment mode (`AUTO` or `MANUAL`);
- requested/resolved `punch_tool_id` and `die_tool_id`;
- resolution status and diagnostic reason;
- a tooling/library identity stamp so stale assignments can be detected.

The current global tooling selection remains the default seed for newly created operations and for backward compatibility. Once an operation has an explicit assignment, all downstream consumers must use its resolved pair instead of reading the global pair.

## Existing engine integration

The press-cycle controller already accepts `operation_setup` and switches its active `ToolingSetup2D` by operation index. Reuse this contract to avoid a second simulation architecture.

Extend the operation-setup builder so it creates one tooling setup per operation from the assignment book, including each tool's orientation, segment layout, virtual-length policy, offsets/spans, and bend-specific alignment. The operation table and active simulation state must both display the same resolved IDs.

The current Mesh sequence screen has a per-operation tooling path coupled to `station_ids`. Generalize it so different tooling setups can be supplied per operation without requiring a multi-station transfer. Preserve the existing station path and its validation. Each operation's native punch/die meshes must be loaded from that operation's assigned pair; collision attribution must include operation ID and tool IDs.

FAST must use the same assignment model:
- Manual assignments are fixed constraints for their operations.
- Automatic assignments may be optimized from the local library.
- FAST may update only AUTO assignments; it must never overwrite a MANUAL assignment.
- A candidate is not applied if any operation has unresolved or incompatible tooling.
- Sequence ranking and collision review must use the same per-operation tool mapping.

## Invalidation and persistence

Changing an operation's punch, die, mode, orientation, segment layout, or virtual-length setting invalidates the affected operation's collision evidence and all sequence-level evidence that depends on it. Recheck the edited operation and any later operations whose folded workpiece state changes.

When operations are added, removed, split, merged, or reordered, reconcile assignments by stable operation ID. A new staged operation may inherit the physical bend's previous assignment as a starting value, but it must remain editable and must not overwrite an existing distinct PREBEND/FINISH assignment. Removed operation IDs must be pruned.

Legacy FCStd documents without the assignment book must migrate from the current global punch/die selection as AUTO defaults. Do not mutate the shared tooling library while migrating a document.

## Acceptance criteria

1. Every operation row shows its punch, die, mode, and resolution state.
2. Manual changes affect only the selected operation.
3. Automatic assignment uses the existing tool library and compatibility checks.
4. Playback switches punch/die when the active operation changes, including reverse playback and slider seeking.
5. The displayed simulation geometry matches the operation row's assigned tools.
6. Mesh/native collision checks load and test the same tools shown in the row, and reports identify those tool IDs.
7. Changing one operation's tooling invalidates stale collision results; a prior CLEAR result cannot be reused for a different tool pair.
8. FAST respects manual pins and can resolve AUTO rows without changing manual rows.
9. Save/reopen preserves all per-operation assignments.
10. Existing single-tool documents and multi-station workflows remain compatible.
11. Headless tests cover assignment persistence, operation reconciliation, per-operation setup selection, and collision cache identity.
12. Native FreeCAD acceptance tests confirm the actual Coin3D/OCC geometry switches with the active operation. CI success alone is not treated as FreeCAD runtime validation.

## Independent AUTO pairing search

The core now includes a bounded, headless per-operation optimizer in
`operation_tooling_optimizer.py`. It accepts a candidate list for each AUTO
operation, keeps every MANUAL row pinned, and ranks complete assignment maps
using candidate compatibility score, adjacent tool-change penalties, punch
orientation-flip penalties, and a caller-supplied full-sequence review. It
returns at most ten plans and preserves incomplete/error/collision outcomes
instead of treating them as clear.

The FAST engine and sampled 2D shortlist reviewer now accept a complete
operation-keyed tooling map. Each FAST transition selects the proxy for that
operation, and Stage A/Stage B screening uses that same operation's actual
punch/die setup. The map is also preserved through forced-outer-side searches,
coarse collision-avoidance reruns, and feedback-recovery searches; those paths
must not fall back to the workspace-wide common pair. FAST result review also
captures the operation-assignment signature and stops if the assignment book
changes while the result dialog is open. The transition cache includes
operation ID, target angle, tool IDs, punch orientation, segment-assembly
identity, and virtual-length mode, so evidence from a different pair cannot be
reused.

The new `operation_tool_candidate_inventory.py` builds independent candidate
lists for AUTO rows by running the existing library/segment planner against
each operation's own bend length, flange, thickness, and angle. MANUAL rows
are excluded from inventory generation and remain pinned by the optimizer.
Each candidate retains its exact pair-specific segment plan in its payload.
When the planner leaves punch reversal unspecified, the inventory uses the
loaded library profile's actual default orientation; it does not assume a
normal mounting when that orientation is unavailable.

The assignment record now persists that segment plan alongside the tool IDs,
punch reversal and tooling identity. The reviewed-plan application helper
validates complete operation coverage, accepts only sampled-clear full-sequence
results, requires a tooling identity for every AUTO row, and applies changes
atomically without changing MANUAL rows. The press-cycle setup reconstructs
each saved physical segment plan as its own `ToolAssembly`; virtual
active-bend-length plans remain virtual and are not incorrectly converted to
physical sections. It rejects layouts that depend on unconfirmed
movable-clamp repositioning instead of silently reusing the global assembly.
The tooling identity hash includes the exact segment plan, so changing only a
segment boundary invalidates prior collision evidence.

`build_candidate_tooling_map` can now turn a complete optimizer candidate map
into isolated per-operation `ToolingSetup2D` instances for FAST proxy search
and sampled 2D screening. It checks full operation coverage and refuses any
candidate that attempts to replace a MANUAL row.
`review_operation_tooling_map` connects that setup map to the existing FAST
search and Stage A/Stage B 2D review lifecycle, returning the same
`PairFastReview` evidence states as the common-pair path.

The optimizer also recognizes the sampled-clear status names returned by
the existing FAST/2D review lifecycle.

The FAST Auto Tool Selection entry point now invokes the per-operation
workflow. It builds independent AUTO inventories from each operation's bend
requirements, preserves MANUAL rows, loads candidate profiles, derives bend
cross-sections from one fold-state snapshot, and runs bounded complete-sequence
FAST plus sampled 2D reviews for candidate maps. A sampled-clear plan is applied
to AUTO rows with its pair-specific segment plans and profile/plan identity
stamps. The resulting sequence is connected to the existing press-cycle
controller, and active operation setups are checked against the assignment book
before the UI reports success. Invalid library profiles are isolated so they
do not prevent other candidate pairs from being considered.

This is now the live one-click per-operation FAST tooling workflow, but it is
still preliminary sampled evidence. The native Mesh path now builds punch/die
meshes from the assigned operation setups and uses the same bend-specific
alignment and segment assemblies as playback. Actual FreeCAD runtime validation
is still outstanding. Staged PREBEND/FINISH operations remain unsupported by
the current FAST shortlist screen, and Conditional Punch relief geometry is not
implemented. Do not describe the result as a continuous-motion collision
guarantee or manufacturing safety certification.

## Safety and evidence

A sampled Mesh CLEAR result remains sampled evidence, not proof of continuous collision-free motion or manufacturing safety. Missing, stale, virtual-only, or incomplete tool geometry must remain explicitly unverified; never convert it into a clear/verified status.


## Implementation boundary

The branch now contains the assignment model and FCStd persistence, operation-table editing, per-operation press-cycle reconstruction, candidate inventory generation, bounded assignment optimization, and FAST/Stage A/Stage B 2D review primitives. The FAST Auto Tool Selection entry point now uses the independent per-operation optimizer. Mixed AUTO pairs are applied only after a complete sampled-clear FAST/2D review, and MANUAL rows remain pinned.

The candidate-map builder, press-cycle builder, and native Mesh preparation path all use bend-specific alignment. Each operation must receive a cross-section whose bend_id matches its physical bend. Missing or mismatched sections fail closed. Reusing the currently active bend's alignment for all operation-specific setups is not accepted.

Per-operation physical segment plans are persisted and reconstructed as separate assemblies. Virtual active-bend-length plans remain distinct from physical segment layouts. A dedicated per-operation segment-layout editor is still outstanding.

The existing FAST Auto Tool Selection button now loads the library profiles, derives operation-specific cross-sections from one fold-state snapshot, builds up to ten tooling candidates per AUTO operation, and reviews bounded complete-sequence/tool-map combinations. The result chooser expands each reviewed tooling map into its individually screened FAST sequence candidates, ranks complete sequence-plus-tooling solutions, and displays the operation order, per-bend punch/die IDs, FAST cost, proximity risk, and sampled 2D score factors. The operator explicitly selects which complete solution to apply; no candidate is silently applied. The search reviews up to thirty tooling maps within its global time budget and returns only the solutions actually evaluated. It does not fabricate ten results when fewer than ten distinct candidates pass the available screening.

A sampled 2D interference candidate is retained as a distinct NEEDS_3D_REVIEW/POTENTIAL_2D_INTERFERENCE outcome. It may be selected only after an explicit warning and is stored as UNVERIFIED pending native Mesh. Staged PREBEND/FINISH operations remain unsupported by the current FAST shortlist screen. Conditional Punch relief geometry is also not implemented as a physical alternative.

Do not treat the current per-operation Mesh/OCC path as natively accepted. FreeCAD runtime validation is still required to prove that actual native geometry switches with the active operation and that Mesh consumes the exact same per-operation setup. Sampled 2D or Mesh CLEAR evidence is not proof of continuous collision-free motion or manufacturing safety. Missing, stale, virtual-only, or incomplete geometry must remain explicitly unverified.


Bend-specific setup alignment is exposed by build_candidate_tooling_map(..., cross_sections_by_operation=..., clearance_mm=...). The section map must cover every operation and each section must identify the matching physical bend. This prevents a mixed-tool candidate from being screened with a stale alignment inherited from the active bend.
The shared extraction helper is build_operation_cross_sections(fold_state, operations, panel_vertices_xy). It derives each section from the same FoldState snapshot and returns operation-keyed sections plus the matching BendZone objects. Staged PREBEND/FINISH operations that share a physical bend receive separate operation keys but derive their section from that same bend. Missing bend geometry, malformed sections, and missing neutral curves fail closed. The inventory/review workflow and the active press-cycle builder both call this helper so candidate review and playback use bend-specific alignment.
