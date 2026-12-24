# SMBS BendSeq · PressBrakeSim V 0.3.4 · development

**SMBS BendSeq** is a FreeCAD workbench for planning press-brake operations. Start from a SheetMetal unfold or an ASCII DXF flat pattern, set the bend order and select tooling for each operation, and preview the part and tooling in 3D. Use **Collision check** to check the selected sequence for sampled tool collisions.

**Dev-V0.3.4** · Activate an unfold and open **Bending program** to edit the sequence, place sections in **Stations**, and inspect or transfer the plan in **B-Code**. Select multiple passes with Ctrl or Shift. Apply the layout, then rerun Collision check. See the [offline format and station guide](docs/PROGRAM.md).

**Version 0.2.3 — public preview on main.** [Изменения на русском](README_RU.md). Full cross-platform acceptance and manufacturing validation remain pending.

> **Intended use — preliminary assessment only.** This addon helps users explore bend sequences and assess a part before production. Calculated sequences, workpiece orientations, backgauge values and collision results may be incorrect or incomplete. A sequence shown as clear is not a guarantee that the part can be manufactured or that the machine setup is safe. Verify the proposed sequence, tooling, clearances and machine settings independently with a qualified operator before using them on a press brake.

[Workflow demonstrations](#workflow-demonstrations) · [Requirements](#requirements) · [Installation](#installation) · [Quick start](#quick-start) · [Collision checks](#collision-checks) · [Tooling](#tooling)

**Development tools:** named Machine profiles are available from the workbench menu; the B-Code editor has an optional **Include tool CAD in FCStd** switch. Saved tool snapshots are limited to 64 MiB and avoid modifying the shared library. Motion-only 3D detail and numeric-worker selection are automatic. Auto Tooling immediately searches the library and checks collisions regardless of previous assignments; Collision check verifies the currently applied tooling without replacing it. Both use the same committed operation scope (the selected prefix, or the full current order if none is explicitly selected); reselecting bend lines is unnecessary. A nonempty sequence draft is applied when starting either command. Untargeted operations retain their assignments and are explicitly unchecked. The native interface shares consistent spacing, action hierarchy and a unified light/dark palette with paired foreground/background colours and readable controls; the tooling inspector adapts to narrow panels, and B-Code file operations are grouped under **File**. The flat-pattern editor uses a theme-aware canvas, numbered bend badges, screen-space picking and a compact sequence editing bar. Each PDF operation card can show the applied axial tooling layout, machine-X coordinates, clamps, the active bend span and one full-width shared-axis station view; virtual layouts are explicitly labelled. Portrait PDF defaults to four compact operation cards per A4 page, with a full-width label-free axial map and rounded vector frames for cards and their modules; complex setups or enlarged text can use fewer cards per page. Its overview rotates the flat pattern to put the longer side horizontally and uses one continuous table with one row per bend (tool changes never start another table; on overflow only column headings repeat), with signed angle, direction, F/S/L, actual tool profiles and segment lengths. Identical axial layouts receive a shared R-code and image resource, but the applicable diagram is printed in every operation card; different positions, orientations or clamps remain separate. Warnings list affected operation IDs once in the final notes without per-row codes; segment columns use the 3D colour key and stock lengths. The * and — meanings are explained at the end. The selected page density and visibility settings remain configurable. PDF **Appearance** lets you set document text size (85–140%), font family, text/accent colours with a contrast check, monochrome printing, and a live print preview. Larger text can reduce operation density; embedded engineering diagrams keep their original label sizes. See [UI conventions](docs/UI_DESIGN.md).

## V 0.2.3 — release notes

20 December 2026 · [Version history](CHANGELOG.md)

### Added

- **Part activation.** Select a SheetMetal unfold and click **Activate** to load its available plan and enable the other commands. **Simulation** opens the preview without requiring another selection.
- **Pre-bend editing.** Add, edit or remove intermediate passes and place other operations between a pre-bend and its finishing pass.
- **Autosave preferences.** Enable local backups when closing or switching parts and optionally set a timer. The default interval is 120 seconds.
- **Plan status.** Tasks shows the document and unfold. A local backup is separate from the plan in FCStd. Save the document to transfer the plan.
- **Stop surface.** In Tooling → Backgauge, enable automatic CAD placement and save. Reopen the dialog to select Auto, the rear edge or an available lower wall by S and Z interval per operation. If geometry changes, recheck the selected surface. An unavailable wall leaves the setting blank. This does not certify contact or check the complete finger trajectory.

### Tooling and interface improvements

- Auto Tooling evaluates offsets that place short punches under clamps. The workpiece, die and backgauge fingers move with the punch. Clamp locations and mounting requirements stay fixed.
- Click a row to select it. The simulation table fits the width of the Tasks panel even with long status messages.

### PDF instructions and dimensions

- Compact PDF layouts save space on operation and collision pages while retaining dimension diagrams and warnings.
- **F** measures the local flat flange to the edge or the next bend axis. Adjacent bends are measured over their shared span. The die support check uses the same flat dimension.
- **S** is the backgauge setting for the incoming shape. A star means contact is unconfirmed. The gauge can be on the opposite side from the dimensioned flange.
- **L** measures the outside dimension after the operation using the actual bend angles and theoretical corners. A dash means the reference is uncertain, varies across the flange or needs a bend that has not yet been formed. Check the drawing.

### Fixes and performance

- Section calculations retain the specified sheet thickness for rotated parts and pre-bends.
- The workbench updates the plan state when FreeCAD finishes saving the FCStd file. This prevents a skipped backup after reverting to an earlier plan.
- The backgauge preview cache holds up to 128 positions.
- DXF import builds native contours with the FreeCAD compound constructor, including holes. PDF export works with incomplete tooling and marks unverified settings.
- Tests, build scripts and Qt translation sources remain in [Dev-0.2.3](https://github.com/Badsmc/SMBS_BendSeq/tree/Dev-0.2.3). The release includes the runtime translations and user guides.

## What changed in 0.2.2

### Added

- **PDF dimensions S and L.** S is the bend-line-to-backgauge setting for the incoming shape, including earlier folds and partial bends. It is included even without a visible 3D gauge. L is the calculated outside dimension on the gauged side after that operation, including an already formed return where the geometry supports it. A star on S marks an unverified setup; a dash on L means the dimension could not be established.
- **More tooling options.** Auto Tooling can try a reversed punch and real stock at alternate clamp-supported positions. When needed, the tooling, workpiece and backgauge move together. Independent punch and die lengths and per-operation assignments are preserved in FCStd. Optional virtual-tool shortening is off by default and any accepted shortfall remains conditional.
- **General preferences and About BendSeq.** The General page can hide the startup notice popup without removing the text. About shows the version and project link. New and updated interface and PDF labels cover all 13 supported languages.

### Changed

- **Simpler Tasks.** Mesh has one button, **Check for collisions**. Time limit and minimum penetration volume remain shared with Auto Tooling; display grouping, transparency and virtual-tool shortening are also in **Edit → Preferences → BendSeq → Collision check**. Simulation and PDF have separate preference pages.
- **Consistent previews and saved plans.** Simulation, the Mesh collision viewer and PDF use the operation’s tooling, orientation and station. Ordinary FCStd documents do not load the simulator just by opening or activating the workbench. Saved BendSeq plans are checked before loading; an invalid plan is not overwritten.

### Improved

- **More responsive checks.** Mesh and Auto Tooling run as cancellable jobs, reuse matching geometry and skip redundant work. A confirmed collision can stop an automatic tooling trial early without shortening a manual Mesh check.
- **Less repeated work.** Manual bend selection reuses unchanged scene elements; PDF export reuses surfaces, machine geometry and recorded collision poses. The installation ZIP excludes development files and optional demos; examples remain available via links.

### Removed

- The standalone **Save latest collision** button and duplicate settings in Mesh Tasks. Saved bend plans, collision viewing and PDF export remain.

**FAST** is hidden by default. To enable the optional sequence search, set `fast-search=true` under `[Features]` in `settings.ini` and restart FreeCAD.

## Workflow demonstrations

The animations below link to optional documentation media stored in a historical source snapshot; none of these MP4, GIF or PNG files are included in Addon Manager installations. Click an animation or the **Watch full video** link to open the MP4.

### 1. DXF flat pattern

Import an ASCII DXF, choose the relevant drawing layers, assign bend angles in operation order, and set the sheet thickness, inside radius, K factor and outline joining tolerance. Select **Calculate** to generate the folded part.

![DXF — bend-line selection and angle assignment](https://raw.githubusercontent.com/Badsmc/SMBS_BendSeq/b1bacf4cb461516fdc8b8f90ea0d6cbeed863771/docs/media/dxf.png)

[![DXF — workflow demonstration](https://raw.githubusercontent.com/Badsmc/SMBS_BendSeq/b1bacf4cb461516fdc8b8f90ea0d6cbeed863771/docs/media/dxf.gif)](https://github.com/Badsmc/SMBS_BendSeq/blob/b1bacf4cb461516fdc8b8f90ea0d6cbeed863771/docs/media/dxf.mp4)

[▶ Watch full DXF video](https://github.com/Badsmc/SMBS_BendSeq/blob/b1bacf4cb461516fdc8b8f90ea0d6cbeed863771/docs/media/dxf.mp4)

### 2. 3D bending simulation

Preview the selected operation in the FreeCAD viewport with the workpiece, segmented punch and die, clamps and machine geometry. Inspect the setup and workpiece orientation before running sampled collision checks.

![Bend — 3D workpiece and press-brake tooling](https://raw.githubusercontent.com/Badsmc/SMBS_BendSeq/b1bacf4cb461516fdc8b8f90ea0d6cbeed863771/docs/media/bend.png)

[![Bend — bending simulation](https://raw.githubusercontent.com/Badsmc/SMBS_BendSeq/b1bacf4cb461516fdc8b8f90ea0d6cbeed863771/docs/media/bend.gif)](https://github.com/Badsmc/SMBS_BendSeq/blob/b1bacf4cb461516fdc8b8f90ea0d6cbeed863771/docs/media/bend.mp4)

[▶ Watch full Bend video](https://github.com/Badsmc/SMBS_BendSeq/blob/b1bacf4cb461516fdc8b8f90ea0d6cbeed863771/docs/media/bend.mp4)

### 3. PDF bend instructions

Export a workshop instruction sheet with the flat pattern, operation table, bend angle and direction, backgauge values, punch and die profiles, suggested segment layouts and before/after bending illustrations. Verify collision clearance separately; the illustrations are not a clearance certificate.

[![PDF — bend-instruction demonstration](https://raw.githubusercontent.com/Badsmc/SMBS_BendSeq/b1bacf4cb461516fdc8b8f90ea0d6cbeed863771/docs/media/pdf.gif)](https://github.com/Badsmc/SMBS_BendSeq/blob/b1bacf4cb461516fdc8b8f90ea0d6cbeed863771/docs/media/pdf.mp4)

[▶ Watch full PDF video](https://github.com/Badsmc/SMBS_BendSeq/blob/b1bacf4cb461516fdc8b8f90ea0d6cbeed863771/docs/media/pdf.mp4)

Maintainer contact: **aleksejev.vi@gmail.com**. Please report non-sensitive bugs using GitHub Issues; send private security concerns directly by email.

## Requirements

| Component | What it is used for |
| --- | --- |
| **FreeCAD 1.1.x desktop** | Run the **PressBrakeSim** workbench and open or save `.FCStd` files. |
| **Pivy with Coin3D (`pivy.coin`)** | Render the 3D simulation. Use a FreeCAD build that provides Pivy in its own Python environment. |
| **SheetMetal Workbench (optional addon)** | Load a SheetMetal unfold. Install **SheetMetal** from the Addon Manager and use its **Unfold** command to prepare the part. The SMBS ASCII DXF workflow does not require SheetMetal. |
| **TechDraw workbench** | Optional. Required to create a TechDraw page from the bend table. |

To check Pivy, run this in **FreeCAD's Python console**:

```python
from pivy import coin
```

If the import fails, check whether your FreeCAD distribution provides a matching Pivy package or use a FreeCAD build that includes it. Pivy must be available to the Python runtime that FreeCAD uses.

For a tooling-based collision check, select both a punch and a die. Punch and die models are not distributed. Create original demonstration tools using the [parametric editor](docs/PARAMETRIC_TOOL_GENERATOR.md), or import your own compatible models.

## Installation

### Addon Manager

Open **Tools → Addon Manager**. If SMBS BendSeq is available in your configured addon sources, select it and install it. Restart FreeCAD and choose **PressBrakeSim** from the workbench selector.

### Manual installation

1. Download the [0.2.3 ZIP from `main`](https://github.com/Badsmc/SMBS_BendSeq/archive/refs/heads/main.zip). The [`develop` branch](https://github.com/Badsmc/SMBS_BendSeq/tree/develop) is used for ongoing development.
2. Find your user `Mod` directory by running this in FreeCAD's Python console:

   ```python
   from pathlib import Path
   import FreeCAD as App

   print(Path(App.getUserAppDataDir()) / "Mod")
   ```

3. Extract the archive into `Mod/SMBS_BendSeq/`. Keep `package.xml`, the temporary `Init.py` / `InitGui.py` entrypoints and the complete `freecad/` directory inside that folder. The implementation is in `freecad/bendseq`, including its headless `core` and resources. Do not create `freecad/__init__.py`.
4. Restart FreeCAD and select **PressBrakeSim**. The interface and operator PDFs follow the FreeCAD language setting. Supported languages are English, Russian, German, French, Spanish, Italian, Portuguese, Polish, Czech, Dutch, Chinese, Japanese and Korean. Other languages fall back to English.

## Quick start

1. **Load a flat pattern.** Select one SheetMetal Unfold in the model tree and click **Activate**. BendSeq checks the saved FCStd plan against the selected geometry before restoring the order, pre-bends, orientations, tooling and machine settings. Open **Simulation** without selecting the part again. For an ASCII DXF, open **DXF flat pattern**, enable the relevant layers, assign angles to the bend lines, and click **Calculate**.
2. **Set the bend order.** Select the bend lines in order in **Simulation** and review the part orientation at each step.
3. **Choose tooling.** Run **Auto tooling** after completing the sequence, select a common pair under **Tooling**, or assign a pair to an individual bend.
4. **Check the setup.** Run **Collision check** and review the findings. Repeat the check after changing the order, tools or lengths.
5. **Export the PDF.** Choose sections in **Edit → Preferences → BendSeq → PDF**. In **Tasks**, choose the destination and generate the file. You can also export a draft before choosing tools.

Optional sample models are hosted outside the addon installation in the [demo parts archive](https://github.com/Badsmc/SMBS_BendSeq/tree/b1bacf4cb461516fdc8b8f90ea0d6cbeed863771/demo/parts); see the [demo index](https://github.com/Badsmc/SMBS_BendSeq/blob/b1bacf4cb461516fdc8b8f90ea0d6cbeed863771/demo/README.md) for descriptions and collision examples.

## Collision checks

Under **Edit → Preferences → BendSeq**, use **Simulation** to select Bend only or Full cycle and set the motion parameters. Restoring a saved plan restores its cycle settings. **Collision check** and automatic tool selection share the time limit and minimum penetration volume. Set both on the **Collision check** preferences page, along with the 3D collision display mode, transparency and allowable virtual-tool shortening.

Open **Collision check** in FreeCAD's **Tasks** panel and click **Check for collisions**. If the time limit is reached, review which operations were checked and which are still pending.

The PDF preferences page has a **Separate workpiece view** selector: **3D** keeps the existing inset; **2D — Cross-section** slices the placed preview geometry at the middle of the active bend. Enable collision evidence separately to include recorded findings. If the unchanged setup has recorded collision findings, the after-bending inset instead shows a section through a representative actual collision sample, with its phase, angle and machine X coordinate. Confirmed findings are red; conditional findings are orange. Exact retained intersection meshes and recorded overlap bounds are explicitly distinguished. Other findings remain in the collision evidence appendix; disable grouping to obtain one page per sample. A nominal section is not evidence of clearance. The left 3D view remains the nominal pose.

Collision check tests sampled positions of the part against the selected punch and die. Its result applies to the reported samples and tool geometry. Continuous motion, the backgauge, clamps and the machine frame are outside the scope of this check.

## Tooling

- **Segments.** Enter the available lengths and quantities for each punch or die. The tool's `.tooling.json` stores the inventory for reuse across parts.
- **Punch rotation.** Save a 180° rotation for a punch to use that orientation in simulation and checks.
- **Tool layout.** Configure the clamps, calculate the sections for the selected bends, and apply a common layout if needed. Recalculate after changing the available stock or clamps.

## Saving and troubleshooting

For a session linked to a SheetMetal unfold, saving the document in FreeCAD with **Ctrl+S** embeds SMBS session data in the `.FCStd`. Keep the external tooling files available when moving the project to another installation. See [FCStd save and restore](docs/FCSTD_NATIVE_AUTOSAVE.md) for details.

To investigate an error, set `debug=true` under `[Features]` in the installed add-on’s `settings.ini`, restart FreeCAD and activate PressBrakeSim. Reproduce the problem, then restore `debug=false` and restart. This switch overrides saved GUI preferences. Existing logs are preserved and may contain document paths and geometry. The desktop log is named `SMBS_debug_log.json`. Include the FreeCAD version, the SMBS version and commit, and the steps to reproduce the issue when reporting it. [Report an issue](https://github.com/Badsmc/SMBS_BendSeq/issues).

See the [tooling library notes](freecad/bendseq/resources/default_toollibrary/README.md) for local tooling setup.

## Documentation and development

See the [documentation index](docs/README.md) for tooling, PDF export, staged bends, project persistence and development guides.

The release branches are `main` and `develop`. Development snapshots are available in `Dev-0.2.3` and `dev-0.2.2`. See the [changelog](CHANGELOG.md).

Original code is licensed under [LGPL-2.1-or-later](LICENSE-Code); original non-code resources under [CC-BY-SA-4.0](LICENSE-Assets). Bundled CAD authorship is confirmed by maintainer Badsmc. See [licensing](LICENSE.md) and [CAD provenance](docs/ASSET_PROVENANCE.md).

Official Addon Manager listing and full runtime acceptance remain pending.

## Dependencies and privacy

Use FreeCAD's own Python environment. Part, the FreeCAD-provided Qt wrapper and Pivy/Coin3D are host components, not packages to install separately with pip. SheetMetal Workbench is optional for DXF use, required for SheetMetal unfolds; TechDraw is optional for drawing export. The addon does not install Python packages itself. PythonOCC is a legacy optional offline geometry reader, not needed for the native FreeCAD workflow. Named tooling sets use standard-library validation. See [submission preparation](https://github.com/Badsmc/SMBS_BendSeq/blob/Dev-0.2.3/docs/ADDON_INDEX_SUBMISSION.md) and [privacy](PRIVACY.md).

To test through Addon Manager before official indexing, add `https://github.com/Badsmc/SMBS_BendSeq` with branch `main` as a custom repository in Addon Manager preferences. Remove other SMBS installations first. Restart FreeCAD after installation.

## Native package and user data

The 0.2.3 package requires FreeCAD 1.1.3+ and Python 3.11+. Install it into a single addon folder with FreeCAD closed and remove duplicate enabled installations.

Writable tooling, segment inventories, configs, templates and saved sequences are stored under `FreeCAD.getUserAppDataDir()/BendSeq/`. Existing installation data is copied and SHA-256 verified on first library access; original files and existing destination files are preserved. Conflicts are retained for review.

See [data migration, acceptance and rollback](https://github.com/Badsmc/SMBS_BendSeq/blob/Dev-0.2.3/docs/NATIVE_PACKAGE_MIGRATION.md).

## Contributors

- [Badsmc](https://github.com/Badsmc) — project creator and maintainer; CAD models, requirements and practical testing.
- [ChatGPT (OpenAI)](https://chatgpt.com/) — AI assistance with code development, debugging, repository organization and documentation.

[Русская версия предупреждения и отказа от ответственности](README_RU.md).

## Disclaimer & Limitation of Liability

The startup notice is shown once per FreeCAD session by default. To hide only the popup, use **Edit → Preferences → BendSeq → General**. The notice remains readable on that page.

SMBS BendSeq is an **auxiliary engineering and simulation tool for preliminary assessment only**. It is not a certified engineering system, a machine controller, or a substitute for professional engineering judgement.

The software, its documentation, calculations, geometric unfoldings, bend sequences, workpiece orientations, tooling suggestions, backgauge values, collision checks and exported drawings or data are provided **"AS IS"**, without warranties of any kind, express or implied, including accuracy, merchantability or fitness for a particular purpose. Results may be inaccurate, incomplete or unsuitable for a particular material, tooling set, press brake or manufacturing process.

**Mandatory independent verification before manufacturing:** Before any generated sequence, geometry, drawing, tooling arrangement, machine setting or other output is used for prototyping or production, it must be reviewed and validated by a qualified engineer and/or experienced press-brake operator. The responsible specialist must verify material properties, bend allowances, tooling compatibility, clearances, machine limits, workpiece handling and the complete manufacturing procedure. A successful calculation or a collision-free result in SMBS BendSeq does **not** certify that a part can be manufactured safely.

To the maximum extent permitted by applicable law, the authors and copyright holders disclaim liability for loss or damage arising from use of, or inability to use, this software, including material scrap, damaged tooling or machinery, production downtime, data loss, business interruption or personal injury. Nothing in this notice excludes or limits liability where such exclusion or limitation is prohibited by applicable law.

By installing or using this Add-on, you acknowledge that it is an auxiliary tool, that its outputs require independent professional verification, and that you are responsible for decisions made using those outputs.

This notice is not individual legal advice.
