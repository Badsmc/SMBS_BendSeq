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
punch/die setup. The transition cache includes operation ID, target angle,
tool IDs, punch orientation, segment-assembly identity, and virtual-length
mode, so evidence from a different pair cannot be reused.

This optimizer and map-aware review API are engine primitives, not yet the
live Auto Tool Selection workflow. The current dialog still generates and
reviews common punch/die pairs before applying the selected pair to AUTO rows.
The next integration step is to generate candidate lists independently for
each operation, construct their segment/native setups, and submit complete
maps to the optimizer. Do not present independent AUTO pairing as an already
available one-click feature.

## Safety and evidence

A sampled Mesh CLEAR result remains sampled evidence, not proof of continuous collision-free motion or manufacturing safety. Missing, stale, virtual-only, or incomplete tool geometry must remain explicitly unverified; never convert it into a clear/verified status.


## Implementation boundary

The current branch adds the operation-keyed assignment book, FCStd persistence/migration, editable punch/die/mode columns, shared press-cycle setup construction, FAST proxy inputs, and a per-operation native Mesh/OCC screening path.

AUTO rows inherit the current global pair as a pending starting assignment. The existing Auto Tool Selection flow applies its selected pair to AUTO rows while preserving MANUAL rows. Independent library optimization that can choose a different pair for each AUTO operation is a subsequent step; the current selector still ranks one common pair for the AUTO rows.

Per-operation segment assemblies are not yet stored independently. When an operation uses a different pair from the global pair, the global segment assembly/section layout is deliberately not copied to it; the operation uses its assigned native CAD geometry. A per-operation segment layout editor and persistence format remain outstanding.

The per-operation Mesh report identifies the exact punch/die IDs and tooling identity used for each operation. It samples approach, forming and retract poses; it does not certify continuous motion, clamps, backgauge, machine body, or tool-to-tool clearance. Missing native tool geometry and incomplete checks remain unresolved rather than clear.
