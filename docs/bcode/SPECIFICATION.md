# BendSeq B-Code — offline bend-program specification

**Document:** BS-BCODE-001 · draft revision 1.0 · 2026-12-31
**Wire format:** B-Code 1.0 · reference implementation: BendSeq `feature/manual-folding-brake`, commit `f260381753a56bd3f155d580d7e32b91125dc326`
[Русская редакция](SPECIFICATION_RU.md) · [JSON schema](bcode-1.0.schema.json) · [Examples](examples/README.md)

## 1. Scope and conformance

B-Code is a project-defined, open, data-only interchange format for **offline** sheet-metal bending programs. It describes the intended sequence, bend geometry identity, workpiece orientation, tooling and setup for CNC press brakes and manual segmented folding brakes. It is not G-code, a machine-control language, a certified safety standard or an ISO/DIN/EN standard. It MUST NOT be sent directly to machinery or interpreted as permission to operate a machine. Physical tooling, loads, allowances, springback, actual clearances and part handling require independent professional verification.

In this specification MUST/MUST NOT denote requirements for a conforming producer or consumer; SHOULD denotes a recommended practice. The documented wire format tracks the reference implementation. The compatibility policy in §10 is a proposed project maintenance rule; it does not advertise an unimplemented format version. A conforming offline plan is not necessarily manufacturable.

Three distinct levels of validation are required:

| Level | Scope | Result |
|---|---|---|
| 1 — interchange | Syntax, declared version, units, field types, limits, timeline and structural references | A decoded `Program`; never a clearance verdict |
| 2 — binding | Match the loaded CAD/unfold, final angles, machine/profile and real local tooling; resolve placements and inventory | Offline setup may be applied transactionally |
| 3 — local evidence | Check the current applied setup using the selected machine's sampled collision engine | Historical or sampled evidence only; not continuous clearance or safety certification |

A successful level 1 result MUST NOT be exposed as level 2 or 3. Importing a program MUST NOT accept its old `COLLISION`, `GAUGE_SAMPLE` or `SETUP_SAMPLE` observations as current proof. Folding setup fields specifically described in §7 are assignments, not evidence.

## 2. File encoding and grammar

Extensions: `.bcode` for line-based text; `.json` for the equivalent JSON program. Both are UTF-8. A decoder accepts a UTF-8 BOM on byte input. Producers SHOULD emit LF, no BOM, no thousands separators, and decimal point `.`. Numbers are JSON numbers, booleans are JSON `true`/`false`; do not use localized words, `1` for a boolean, NaN or Infinity. One file carries one program. The input limit is 4 MiB (4,194,304 bytes) including spaces and comments; safely reject larger files before decoding.

The text format has exactly one record per line. Blank lines and lines whose first non-whitespace character is `;` are ignored, including after the terminator. Inline comments are not supported. Record names are case-insensitive on input; canonical output uses uppercase. String values use unquoted remaining text or a JSON-quoted string (required when a value contains unsafe delimiters such as quotation marks, backslashes, braces or semicolons). JSON objects, numbers and booleans occupy the rest of the same line. JSON object keys and enum values are case-sensitive. Duplicate keys within any JSON object, duplicate records in one scope, unknown records and substantive data after `END_PROGRAM` are rejected.

Portable writer grammar (header and layouts are before operation blocks; the reference parser also permits header/layout records between blocks):

```ebnf
program   = { blank | comment | header | layout }, bend, { bend }, end_program ;
bend      = "BEND", space, id, newline, { blank | comment | field | axis },
            "END_BEND", newline ;
layout    = "LAYOUT", space, json_object, newline ;
header    = header_name, space, value, newline ;
field     = operation_field_name, space, value, newline ;
axis      = axis_name, space, json_number, newline ;
end_program = "END_PROGRAM", [ newline ] ;
```

Every bend block MUST contain one signed `ANGLE`. No nested blocks; `END_BEND`/`END_PROGRAM` take no arguments. Canonical files MUST explicitly declare `VERSION 1.0` and `UNITS MM`; the decoder defaults both in old handwritten files. At most 4,096 operations and 512 layouts are accepted. Top-level JSON must be an object with `operations` (array); its `id`, `bend`, `angle` are required for each operation. Text permits omitted `LINE` and defaults it to the `BEND` ID; equivalent JSON must include `bend`. JSON uses `stations` (array of layout objects), not repeated `LAYOUT` keys. The [JSON schema](bcode-1.0.schema.json) defines the recommended **canonical writer profile**; legacy reader defaults and application-dependent checks are described here. A schema-valid file still requires the reference validator and binding.

## 3. Header records

Each occurs zero or one time unless explicitly required for canonical writers or machine mode. Nonempty string labels are at most 512 printable characters; IDs are case-sensitive. No machine/UI localization is allowed in record names, keys or enums.

| Text | JSON key | Type / default | Semantics |
|---|---|---|---|
| `VERSION` | `version` | string `1.0` | Required in canonical files; other versions rejected |
| `UNITS` | `units` | string `MM` | Required in canonical files; millimetres, degrees, seconds |
| `MACHINE` | `machine` | string `OFFLINE` | Descriptive machine/profile name, not machine address or controller type |
| `MATERIAL` | `material` | string, empty | Descriptive material label, not a verified material model |
| `THICKNESS` | `thickness` | number > 0 or null | Sheet thickness, mm |
| `KFACTOR` | `kfactor` | number 0..1 or null | ANSI neutral-axis ratio |
| `GEOMETRY` | `geometry` | string, empty | Identity of source geometry (§8), required for generated bound files and manual mode |
| `BACKGAUGE` | `gauge` | object `{}` | CNC gauge model (§6) |
| `CLAMPS` | `clamps` | object `{}` | CNC clamp configuration (§6) |
| `CYCLE` | `cycle` | object `{}` | CNC kinematic preview settings (§6) |
| `OPTIONS` | `options` | object `{}` | CNC weights/retract policy or folding extension (§7) |
| `TOOL_REFS` | `tool_refs` | object `{}` | CNC immutable asset references (§5) |
| `LAYOUT` | `stations` | array `[]` | Repeatable station record, uniquely named, referenced by operation |

Missing `THICKNESS` and `KFACTOR` are permitted for unbound CNC exchange, but generated bound programs include both and the receiving CAD must agree. Radius is per bend in the source CAD, not an independent editable header. A descriptive name never establishes a material, machine or tool's physical identity.

## 4. Operations and coordinates

| Text | JSON key | Type / default | Semantics |
|---|---|---|---|
| `BEND` | `id` | nonempty string, required | Unique operation/pass ID |
| `LINE` | `bend` | nonempty string | Stable source bend-line ID; text defaults to `BEND` |
| `STAGE` | `stage` | `SINGLE` | `SINGLE`, `PREBEND`, `FINISH` |
| `ANGLE` | `angle` | signed number, required | Absolute signed cumulative rotation from flat in degrees: 0 < absolute value ≤ 180 |
| `DIRECTION` | — | `UP` / `DOWN`, text only | Alternative with positive ANGLE; DOWN negates it, never combine with signed negative angle |
| `ROTATE` | `rotate` | integer `0` | CNC workpiece loading, `0` or `180`; not bend angle |
| `LOCK_ROTATION` | `lock_rotation` | bool `false` | Protect explicitly assigned loading orientation |
| `REAR_FRAME` | `rear_frame` | bool `false` | Advisory rear-frame loading flag; requires `LOCK_ROTATION true` |
| `PUNCH` | `punch` | string `""` | CNC upper profile ID |
| `DIE` | `die` | string `""` | CNC lower profile ID |
| `REVERSE` | `reverse` | bool `false` | Reverse punch mounting, not workpiece rotation |
| `STATION` | `station` | string `""` | Named physical layout, not a machine slot index |
| `TOOL_LENGTH` | `length` | positive number or null | Requested upper working length, mm |
| `DIE_LENGTH` | `die_length` | positive number or null | Requested lower working length, mm |
| `PINNED` | `pinned` | bool `true` | Explicit assignment rather than automatic result; not evidence |
| `VIRTUAL` | `virtual` | bool `true` | Virtual tooling; may not represent available physical stock. Manual semantics in §7 |
| `SEGMENTS` | `segments` | object `{}` | CNC legacy layout metadata; §5 |
| `GAUGE_SAMPLE` | `gauge_sample` | object `{}` | Historical observed X, R, Z1, Z2; not commands |
| `COLLISION` | `collision` | string `UNCHECKED` | Historical label; reference accepts descriptive text, not a certification |
| `SETUP_SAMPLE` | `setup` | object `{}` | CNC observations or folding assignment; §5/§7 |
| axis records | `axes` | object `{}` | CNC explicit gauge overrides or annotations (§6) |

Multiple passes at one line MUST have independent IDs. A bend is either `SINGLE` or one or more `PREBEND` followed by exactly one `FINISH`. Passes can be interleaved with other bends. Targets must increase strictly in absolute magnitude and keep their sign. `FINISH` without a preceding `PREBEND`, repeating a closed line, zero angle, and unfinished staged bends are invalid. The final target for each source line MUST match the receiving CAD. Example: B01.1 = +30°, B02 = -45°, B01.2 = +90°. The final B01 pass rotates another +60°, not +90°. Sign is relative to the source bend axis/kinematic model (`UP` positive, `DOWN` negative); do not infer machine-side positioning from sign alone.

**Coordinate conventions.** Offline station `origin`, piece `x`, clamp centres, `start_x_mm`, `part_x_mm` and `Z1/Z2` are along the signed horizontal machine-X axis (mm). The origin is a setup datum, not a calibrated controller coordinate. Machine cross-section uses feed/depth S and vertical Z in code; explicit B-Code gauge `X` = stop depth S, `R` = gauge height Z; `Z1/Z2` are horizontal finger stations (not the model's vertical Z). `axis_mm` in the setup sample is the CAD-space bend axis, not machine-axis commands. Do not equate workpiece rotation, reversed punch, bend sign, and manual `opposite` loading side.

## 5. CNC station and tooling contracts

A CNC operation specifies either both `PUNCH` and `DIE`, no pair, or a `STATION`. An untooled geometry-bound operation remains explicitly untooled; it must not silently inherit another tool. Station layout takes precedence and conflicts with nonempty `SEGMENTS`, `TOOL_LENGTH`, `DIE_LENGTH`. If legacy punch/die IDs accompany a station, they MUST agree with the active upper/lower run and its punch mounting. Each station is actually used by at least one operation. Applying a station pins it and uses real stock (`virtual=false`).

A `LAYOUT` object contains these fields: `name` (nonempty string), `origin` (number), `clamps` (sorted strictly increasing array of 1..512 centres), `pieces` (array of 1..512 objects). Piece properties:

| Key | Requirement |
|---|---|
| `kind`, `tool` | `punch`/`die`, nonempty catalogue ID |
| `x`, `length` | centre and length in mm, 0 < length ≤ 10,000 |
| `reverse` | bool, default false; only punch may be reversed |
| `side`, `cut`, `low`, `high` | default empty/zero; measured punch relief only: side `left`/`right`, 0 < cut < length, 0 < low < high (mm) |

No overlap in a row beyond 1e-6 mm tolerance. The origin must lie strictly inside one contiguous identically mounted profile run in **each** row. Different adjacent profiles outside an active run are permitted. Physical binding additionally validates real CAD/stock, joints, supports, mounting, machine spans and shortfall limits; syntax alone is insufficient. `SEGMENTS` permits at most one legacy object: `punch_layout` (`station_xm_mm`, `segments`: `[stock_mm, cut_side, cut_mm]` rows), or `supported_stock` (`station_xm_mm`, `punch_spans_xm`, `die_spans_xm` lists of `[start,end]` pairs). These values are revalidated against local inventory, not installed blindly.

`TOOL_REFS` is a nested object keyed by `punch` and/or `die`, then tool ID (≤8,192 references per kind). Each reference has `binding: "BENDSEQ-TOOL-1"`, `id` matching its key, `name`, `profile_sha256`, `cad_sha256`, `stock_sha256` and optional `catalogue_sha256`. SHA-256 fields use 64 lowercase hex characters; optional CAD/stock/catalogue hashes may be empty when absent. Profile hash is required. The normalized profile excludes `source_file`, `metrics`, `brep_filename`, `punch_reversed`, then sorted compact JSON UTF-8 (non-ASCII preserved, nonfinite forbidden) is hashed. CAD and `.tooling.json` hashes address file bytes; `catalogue_sha256`, when present, is the normalized adjacent `.profile25d.json` profile and must equal the bound live profile. Capturing includes adjacent inactive station assets. Missing or modified bound files MUST NOT be replaced by a same-named tool. Legacy unbound references may resolve only on explicit application; their evidence remains invalid.

CNC `SETUP_SAMPLE` documents `start_deg`, `delta_deg`, `flip_required`, `axis_mm`, `length_mm`, `radius_mm`, `kfactor`, `allowance_mm`, `origin_mm`, `clamps`, `punches`, `dies`, `fingers`, `contacts`, optional `check_note`, `motion`, `gauge_note`, `flip_transition`. Sections include tool ID, start/end/centre/length (mm), rotation (degrees), optionally stock and cut data. Contact records may include phase, tool, component, fraction, angle, ram position, overlap (mm³) and bbox (mm). These are descriptive/diagnostic, not independently executable settings. Current locally recomputed observations replace imported evidence.

## 6. CNC machine settings

- `CLAMPS` is `{schema_version:"1.0", clamps:{width_mm,height_mm,depth_mm,gap_between_mm,positions_mm,count,min_clamps_under_punch,repositionable}, punch_chain:{joints_must_be_on_clamps,joint_tolerance_mm,no_gaps_between_punches,end_overhang_ratio}}`. Explicit positions or count define the row. Count and supplied centres limited to 512; physical mounting is checked separately. End overhang ratio is 0..1.
- `BACKGAUGE` includes positive `width_s_mm`, `height_z_mm`; optional `positions` by source/operation ID with `{s_mm,z_mm}`, `surfaces` (`[]` for rear edge or `[S,lowZ,highZ]`), `part_label`, `automatic`, `edge_clearance_mm`, `initial_feed_preview_mm`, `cad_geometry_enabled`, `cad_station_xm_mm`, `cad_second_station_xm_mm` (nullable), `z_min_mm`, `z_max_mm`, `fixed_spacing_mm`, `geometry_evidence` (descriptive). A generated geometry-bound program with an empty gauge explicitly has no gauge; a handwritten unbound program may resolve against local gauge settings.
- `CYCLE` contains `execution_mode` (`BEND_ONLY`,`FULL_CYCLE`), `simulation_mode` (`KINEMATIC_PREVIEW`), `approach_speed_mm_s`, `retract_speed_mm_s` (0.5..500), `bend_rate_deg_s` (1..720), `bend_duration_s` (null or 0.05..120), `initial_clearance_mm` (0.5..200), `preview_stroke_mm` (0.5..150), `bottom_dwell_s` (0..30). These are simulation settings only, not a physical machine cycle or process recipe.
- `OPTIONS` may contain `operation_weights` (nonnegative finite numbers ≤ 100000; `rotation_deadband_deg` < 180; keys supported by receiving workspace) and `retract_warning` (bool). No appearance colors, local logging, timers or PDF preferences belong to the portable format.

Explicit axes `X` and `R` must occur together for an actual gauge override, X > 0, R within configured travel; optional Z1/Z2 select finger stations, Z2 needs Z1 and ascending order, with configured spacing respected. The syntax parser accepts independent finite axis annotations but binding enforces the joint constraints. `X1`, `X2`, `Y1`, `Y2`, `FORCE`, `SPEED`, `DWELL`, `CROWNING`, `FLIP` are retained offline annotations only; do not infer physical units of FORCE/SPEED/CROWNING from their names or turn them into commands. `FLIP` is 0 or 1. X/X1/X2/FORCE/SPEED/DWELL are nonnegative in syntax. Axis values are bounded ±1e9 like other core numbers. GAUGE_SAMPLE is a separate observed dictionary of X/R/Z1/Z2, not a substitute for explicit axes.

## 7. Manual segmented folding brake mode

The presence of `OPTIONS.folding_brake` selects manual folding; `MACHINE` text does not select the mode. It uses the common `Program`/`Operation`, but must not contain CNC press setup. `OPTIONS` contains only `folding_brake` and optional `folding_tools`. Nonempty gauge/clamps/cycle/tool_refs/stations, CNC punch/die/station/segments/length/axes/gauge samples/rotations or mounting flags are forbidden. `COLLISION` must be `UNCHECKED`. Manual mode requires nonempty geometry, machine, thickness and K-factor; a single virtual-inventory mode applies to all operations.

`folding_brake` is `{kind:"FOLDING_BRAKE",version:1,geometry:{...}}`. All lengths are mm; `max_angle_deg` is degrees. Geometry fields: `width_mm`, `bed_depth_mm`, `bed_height_mm`, `finger_depth_mm`, `finger_height_mm`, `finger_top_setback_mm`, `beam_depth_mm`, `beam_height_mm`, `clamp_opening_mm`, `leaf_depth_mm`, `leaf_height_mm`, `leaf_gap_mm`, `pivot_y_mm`, `pivot_z_mm`, `frame_width_mm`, `frame_height_mm`, `max_angle_deg`, `nose_radius_mm`, `min_grip_mm`, `min_flange_mm`, `end_overhang_mm`, `max_thickness_mm`, `stock`, `visual_model`, `geometry_estimated`. Stock is an array of `{length_mm,count}` (distinct lengths ≥1 mm up to working width, positive integer count, total count ≤128). Width 20..10,000 mm; positive dimensions 0.1..10,000; pivot offsets ±1000; max angle 1..179°; radius/overhang 0..100; thickness limit 0.05..100. Setback is ≥0 and < finger depth by at least 0.001; gap 0..leaf depth. Current models `generic`, `native_reference`; legacy `xws070`, `section_v2` are read for migration only. The native reference has fixed dimension fields and must be marked estimated. `geometry_estimated` is not proof of measured geometry when false; no profile is a capacity certificate. Old records may omit `visual_model` and `geometry_estimated`; legacy `capacity_material` is dropped by migration.

Each manual `SETUP_SAMPLE` MUST contain positive `bend_length_mm` and can additionally contain **one** of:

- `folding_layout` object: `lengths_mm` (1..128 positive lengths from inventory, ordered), `start_x_mm` (left/start of contiguous row), `part_x_mm` (centre of the working bend), `opposite` (bool, selection of clamped/forming side), optional `tool_ref`. Row and bend must fit the working bed; coverage required, both end overhangs within limit (1e-6 mm tolerance). `VIRTUAL true` relaxes quantity only, not stock length types or geometry. `PINNED true` denotes assigned setup in generated files.
- `folding_missing`: empty string or a `tool_ref` for an explicitly selected but unassigned tool; `PINNED false`. Absence of either key means no layout yet.

`OPTIONS.folding_tools` deduplicates up to 128 immutable finger snapshots by SHA-256 of their full sorted compact JSON UTF-8 (non-ASCII preserved, NaN forbidden). Key must equal hash; unused snapshots rejected. Each record requires `kind:"folding_finger_tool"`, `version:1`, `id` (ASCII 1..80 chars `[A-Za-z0-9][A-Za-z0-9_-]*`), trimmed printable `name` ≤120, `stock`, `nose_radius_mm`, `finger_height_mm`, `finger_depth_mm`, `finger_top_setback_mm`, `geometry_estimated:true`, `brep` (null or bounded ASCII native BRep string ≤512 KiB, single stock length, contains `CASCADE Topology`), optional `section` (`legacy`, `reference`, `reference_rounded`; default legacy; only legacy can carry BRep, reference dimensions fixed). Native geometry requires separate CAD validation; importing snapshots does not alter a CNC tool library. The layout references the hash rather than embedding a duplicate record, and must not repeat `virtual` or embed `tool` inside `folding_layout`.

Manual binding requires the exact current geometry **and** committed operation IDs, targets, stages and sequence; to reorder use the shared sequence editor. Local recovery can rebase unchanged operation setups on the same geometry after an intentional order edit; recalculation is mandatory. A manual program does not define a die or backgauge. It cannot be applied by the CNC interpreter. CNC and manual configuration, collision engines and tool catalogues remain independent.

## 8. Geometry binding, identity and storage

`GEOMETRY v2:<sha256>` is a SHA-256 of canonical JSON of `[contour,lines,holes]`. `contour`: map panel IDs to 2D closed rings (without duplicated closure), each coordinate rounded to 8 decimals, zero normalized; rotate to lexicographically smallest point and choose lexicographically smaller direction. `lines`: map bend IDs to `[axis_xyz,inner_radius_mm,final_target_deg,thickness_mm,kfactor,bend_allowance_mm]`, all numbers rounded to 8 decimals. `holes`: map panel IDs to sorted canonical inner rings from available panel meshes. JSON `sort_keys=True`, `ensure_ascii=True` (default), separators `(',', ':')`, no nonfinite values, encoded UTF-8 using the reference `generator.signature`. Source identities and axis orientation matter; the hash is not a geometry file or authentication signature. Use the reference generator rather than constructing a guessed digest. Staged order, tools and preferences are not part of this geometry hash. The current native geometry engine may fill slots across grouped bend zones; such geometry is explicitly unverified in public Mesh/Auto/PDF. Do not use the digest as evidence that these volumes are accurately represented.

Legacy 64-hex geometry hashes can migrate only after exact legacy match and thickness/K-factor agreement; a validated FCStd envelope may permit explicit legacy recovery against matching native manifest/measurements (not an arbitrary standalone hash; no inferred mesh-hole migration). Unknown version or mismatched geometry is rejected/protected. After migration, save a new canonical snapshot; old evidence remains historical.

CNC native FCStd stores a B-Code string inside the per-part native session envelope, with optional verified portable tool CAD package bounded to 64 MiB. The optional package is not part of `.bcode` or `.json`. Manual FCStd stores separate `BendSeqFoldingBCode` and `BendSeqFoldingSHA256` properties (UTF-8 B-Code and SHA-256); its recovery sidecar is checksummed, atomic and bound to the exact previous embedded revision. Failed imports and writes must preserve the prior plan, and a damaged attachment is not silently discarded. Native save persists both independent scenarios when valid. Standalone files contain program data, not full source-part CAD. Local logs and display settings are not transmitted. A checksum detects accidental change; do not treat it as a digital signature or permission to trust a sender.

## 9. Reference validation and interoperability

Code entry points: `from freecad.bendseq.bcode import loads, dumps, to_json, Program, Operation, Station, Piece`. The codec is headless; actual binding/simulation requires FreeCAD/OCC and current source data. Parser enforces core finite numeric limits (±1e9), known records, version, units and ordered relationships; model-specific and native constraints are checked later. JSON Schema validates the common data shape and machine extension separation, not cross-record/reference relationships, floating-point/OCC tolerances, hashes, byte size, exact geometry or collision. Always apply the reference validator after schema validation.

Reference tests in `.github/regression/` cover malformed input, staging, tool fingerprinting, actual CAD binding, native FCStd recovery and collision-evidence invalidation. The [examples](examples/README.md) include text/JSON pairs checked by the codec and geometry-bound examples built from an original simple synthetic DXF. They are illustrative, unverified for production. Run `python -m unittest discover -s .github/regression -p test_bcode_spec_examples.py -v` from a checkout using the standard test environment (see the example README for the direct command). No additional runtime dependency is introduced.

## 10. Proposed maintenance and interoperability policy

1. The format version is independent of the add-on release number. Do not repurpose the meaning, unit or coordinate of an existing record inside version 1.0. Major incompatible changes require a new major wire version; additive revisions require explicit version support and documented defaults. The current implementation accepts only `1.0`; older readers reject unsupported versions rather than guess.
2. New fields require a documented type, unit, value range, default and machine scope; define whether they are **identity, assignment, or observation**. No unknown executable fields, implicit coercion or unvalidated extension blocks. Establish parsing and validation rules before UI integration.
3. Keep import transactional and migration explicit/deterministic; preserve unknown or damaged saved data without destructive overwrite. Preserve legacy readers where demonstrably safe, never invent missing geometry or transfer collision approval. Implementers should retain provenance and validation state separately from user annotations.
4. Extend text and JSON codecs together; update schema/specification, Russian guide, positive/negative fixtures, migration and both machines' regression tests in the same change. A release must have repeatable example round trips, unsupported-version rejection, native reopen and evidence invalidation checks. Track spec revision and wire-format changes in the changelog.
5. Any future machine-control format/postprocessor must be a **separate, independently qualified** interface with machine/manufacturer-specific engineering review. B-Code 1.0 is an offline exchange format and must remain non-executable.
