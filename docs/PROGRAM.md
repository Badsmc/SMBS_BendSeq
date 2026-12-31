# BendSeq offline programs · 1.0

Activate a SheetMetal unfold or load a manual DXF part. Open **Bending program** beside Simulation. Opening the window preserves the current sequence. Starting a new sequence explicitly resets the pass list. Cancel restores the old stages.

## Front view

1. Finish sequence editing and stop playback. Choose **Stations**. A blue vertical line marks the working bend centre X₀. The horizontal axis is machine X in mm. Vertical dimensions and notch markers in this editor are schematic.
2. Select a verified FCStd punch or die in the inventory list and press **Add**. Use **180°** before adding a reversed punch. Left and right cuts use the measured stock definition in machine X. Unmeasured cuts are excluded. When no inventory file exists, one verified full-length source section is available.
3. Drag a clamp or section horizontally. Drag the background to pan, scroll to zoom, or use **Fit**. The X field sets the selected centre precisely without snapping. **Remove** removes the selected tool section from the draft. The clamp count comes from the machine setup.
4. Choose operations on the right, using Ctrl or Shift for multiple rows. **Apply** checks the entire selection before changing it. It pins the full layout to those passes. **Reset** releases the selected station assignments. **Refresh** discards the draft and reads the current plan.
5. For a second working position, load an assigned layout, change the name and X₀, and assign it to other operations. Assignments are independent snapshots. Each continuous working run uses one profile and mounting per row. Other profiles and gaps are allowed outside that run. Use the same stock at different times, never twice in one installation.
6. Rerun **Collision check** after edits. Save the FCStd document to preserve applied settings. Automatic recovery follows the workbench preferences. Unapplied drafts are temporary.

The sampled check uses mounted CAD sections and moving clamp boxes, including adjacent stations. Punches share a top datum and dies share a bed datum. The preview assumes the clamps can be repositioned as shown. Count, spacing, support, joints, end overhang, available quantities and configured shortfall limits are checked. Ram width is checked when available. With no frame width the view uses the configured clamp extent. For mixed lower profiles the backgauge uses a conservative envelope. **Auto Tooling** starts a fresh search through the library, including operations with pinned tooling. It preserves bend order and explicit loading orientation, applies only successfully screened assignments and retains the previous assignment without clearance evidence if no new pair is accepted. **Collision check** checks only the currently applied tooling; it does not search for or replace tools. Station validation measures the active native CAD run (not adjacent stations) and applies the configured shortening limit independently at each end. An allowed shortfall still produces a warning; the mounted geometry must pass the sampled collision screen. Inspect every shortening warning, the actual mounts, machine travel and clearance separately. Sampling cannot certify continuous trajectories or machine safety.

## Portable FCStd projects

In **Bending program → B-Code**, enable **Include tool CAD in FCStd** and choose **Save to FCStd**. This per-part option is off for new projects. The saved plan includes only the verified FCStd tools actually bound to its operations (including inactive neighbouring station pieces), their profile definitions and available stock sidecars in a separate checksummed archive (up to 64 MiB). Machine frame, clamp and finger CAD models remain local machine resources. This is an offline project snapshot, not an export for a press controller.

On reopen, BendSeq extracts a verified matching archive into a private temporary library for that plan without replacing, importing or modifying the user's tool catalogue. New tool choices still use the local catalogue. If contents are missing or do not match the saved program, the archive cannot substitute another profile. Uncheck and save to remove the archive; this requires matching external tools again when reopening the project.

## B-Code and JSON

See the [B-Code 1.0 interchange specification](bcode/SPECIFICATION.md), [Russian edition](bcode/SPECIFICATION_RU.md), [canonical JSON schema](bcode/bcode-1.0.schema.json) and [reference examples](bcode/examples/README.md) for the developer contract, including manual folding-brake mode. This page is the operator workflow guide.

**Refresh** generates the program from the live operation list. Import loads a draft. **Apply** replaces the active plan after validation. Keep the same unfold geometry and install matching verified profiles and stock at the receiving workstation. Imported collision labels and observed gauge positions never grant clearance. Run the checks again. Export writes the editor contents, including edits that have not yet been applied.

A minimal sequence for an unfold with one positive 90° bend named B01 is shown below.

```text
; BendSeq offline
VERSION 1.0
UNITS MM
MATERIAL DC01
THICKNESS 1.5
KFACTOR 0.42
BEND B01
LINE B01
STAGE SINGLE
ANGLE 90
ROTATE 0
END_BEND
END_PROGRAM
```

- The portable Python API exposes `Program`, `Operation`, `Station`, `Piece`, `loads`, `dumps` and `to_json` from `freecad.bendseq.bcode`. The codec requires neither Qt nor FreeCAD. Both formats use UTF-8. Input is limited to 4 MiB. Comments start with a semicolon on a separate line.
- Generated `TOOL_REFS` records bind each punch and die, including adjacent inactive station pieces, to SHA-256 fingerprints of their portable profile, source CAD and inventory (when present). Copy the matching original tool assets to another workstation; filesystem locations and import timing can differ. A missing or modified referenced asset stops application or leaves a restored assignment unavailable instead of substituting the current same-name tool. Full CAD binaries are not embedded. Older handwritten/legacy programs without these records bind to local stock only on explicit application; their collision observations never grant current clearance.
- `GEOMETRY` identifies the unfolded contours and bend axes. Programs generated in the editor include this fingerprint. A handwritten file without the fingerprint still has to match every bend, final angle and supplied material geometry. Material and machine names are descriptive. New programs use a versioned geometry fingerprint at the native manifest's existing eight-decimal precision, so harmless CAD serialization rounding does not invalidate a saved plan. A legacy embedded plan may require one explicit recovery confirmation if the source BRep fingerprint differs. The native geometry manifest and recorded operation measurements must still match; a mismatched standalone program is not automatically migrated. After successful restoration save the FCStd again to update the fingerprint; repeat collision checks before use.
- `BEND` identifies a pass. `LINE` defaults to that same ID. Staged passes use e.g. B01.1 and B01.2 with LINE B01 and STAGE PREBEND then FINISH. Use increasing absolute angles of the same sign. Use signed ANGLE or a positive magnitude with DIRECTION UP or DOWN. ROTATE is the workpiece loading orientation (0 or 180). REVERSE controls the punch.
- `PUNCH`, `DIE`, `TOOL_LENGTH`, `DIE_LENGTH` and `SEGMENTS` describe legacy assignments. A `LAYOUT` JSON record instead defines name, origin, sorted clamp centres and physical pieces with tool ID, kind, centre x, length, mounting and measured relief. `STATION` selects that record. Every layout must be assigned. Installation is checked against local stock. PINNED and LOCK_ROTATION control manual protection.
- `BACKGAUGE` stores the gauge model. `GAUGE_SAMPLE` records observed coordinates. Explicit X and R together request stop depth and height in mm. Optional Z1 and Z2 are absolute finger positions along machine X. These overrides require a configured CAD gauge and remain subject to travel and geometry checks. Remove the explicit commands to restore automatic targeting.
- X1, X2, Y1, Y2, FORCE, SPEED, DWELL, CROWNING and FLIP are retained as offline annotations only. No controller postprocessor, machine motion or force calculation is provided.
