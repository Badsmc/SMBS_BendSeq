# FreeCAD Addon Index submission preparation

Updated 2026-11-27 against the FreeCAD Addon Academy publishing guide and Index qualities.

- https://freecad.github.io/Addon-Academy/Guides/Publishing/Indexed
- https://freecad.github.io/Addon-Academy/Topics/Addon-Index/Index/Qualities
- https://freecad.github.io/Addon-Academy/Topics/Structuring/Manifest/
- https://freecad.github.io/Addon-Academy/Topics/Dependencies/Allow-List/
- Submission: https://github.com/FreeCAD/Addons/issues/new?template=Addon-Addition.yml

## Runtime dependencies

| Component | Declaration | Purpose |
| --- | --- | --- |
| Part | required internal | Native geometry |
| SheetMetal Workbench | optional addon | SheetMetal unfold; ASCII DXF does not require it |
| TechDraw | optional internal | Drawing export |
| PySide and Pivy/Coin3D | host components | FreeCAD Qt and native viewer; no pip installation |
| PythonOCC | not a runtime requirement | Legacy optional offline reader |
| jsonschema | not required | Tooling-set v1 validation uses Python standard library |

No external Python package is needed for the supported native runtime. Do not add legacy headless dependencies or install packages from the addon. SheetMetal manages its own dependencies.

## Preflight

The repository is public and was created on 2026-10-12. The public preview is `main` (0.2.2); `develop` is used for ongoing development. The manifest declares FreeCAD 1.1.3+ and Python 3.11+. The package uses the `freecad/bendseq` namespace layout with thin legacy entrypoint wrappers; startup uses host-managed paths.

Run Addon preflight and review results. Syntax, import inventory, manifest and headless tests do not prove CAD/GUI compatibility. Test a clean custom-repository installation with and without SheetMetal (DXF), TechDraw export, simulation, tooling, FAST, Mesh and document reopen. Verify other workbenches' UI is unaffected.

## Reviewer follow-up checks for 0.2.2

The four points in [FreeCAD/Addons #218](https://github.com/FreeCAD/Addons/issues/218#issuecomment-7607700086) were rechecked against the 0.2.2 package:

| Review point | Evidence |
| --- | --- |
| Maintainer contact | The install manifest uses the maintainer's regular email, not a GitHub no-reply address. |
| Global diagnostics | The shipped `settings.ini` has `debug=false`. A clean FreeCAD 1.1.3 Linux session did not import the lifecycle probes at startup or with debug disabled. In a separate opt-in installation, native Qt event filters and the Python exception hook were installed and then removed on workbench deactivation or disabling logging. The host's fault-handler state was restored. |
| Distribution size | The 0.2.2 candidate ZIP is about 1.56 MB compressed and 4.28 MB unpacked. The review snapshot `be0ba30` was 9.89 MB ZIP / 30.66 MB unpacked. The candidate contains no bundled demos or development tools and includes only three runtime FCStd assets. The README links to the separate examples. |
| GUI startup | Clean FreeCAD 1.1.3 Linux GUI startup loaded 13 BendSeq modules, without the simulator, DXF importer, native tool geometry or Mesh screen. Executing the workbench activation and saved-document callbacks on a regular FCStd did not load those modules. A corrupt BendSeq attachment was rejected without rewriting the file. The startup observation is an import check, not a GUI startup-time benchmark. |

The packaged build also passed synthetic DXF import, native Qt PDF output and FCStd save/reopen with valid checksum and restore-command dispatch. These tests used a clean ZIP install in an offscreen Linux GUI host. The workbench lifecycle and restore callbacks were invoked directly for the offscreen smoke test; the check does not exercise interactive OpenGL simulation, Windows/macOS, production machine safety, or installation via Addon Manager.

## Licensing status

- Code and original assets are licensed LGPL-2.1-or-later and CC-BY-SA-4.0; full texts and manifest SPDX identifiers are present. On 2026-11-27 maintainer Badsmc confirmed authorship of all 20 inventoried CAD models and accompanying fixture settings; the [asset provenance](ASSET_PROVENANCE.md) inventory records their distribution under CC-BY-SA-4.0.

## Remaining release gates

- Maintainer contact confirmed in `package.xml`: aleksejev.vi@gmail.com. Review repository topics `freecad` and `addon`.
- README links to optional demonstration screenshots, animations, videos and FCStd models hosted outside the installed addon. Record user testing feedback, FreeCAD versions, platforms and outcomes.
- Complete real FreeCAD acceptance; no claims of continuous collision certification.
- Submit Addon - Addition with repository URL and accurate notes. Publish the requested tag/release after review.

## Draft submission notes

SMBS BendSeq (PressBrakeSim) is an independent FreeCAD workbench for sheet-metal press-brake sequence planning, manual bend ordering, automatic tooling selection, Coin3D previews and sampled collision checks. The public branch is `main` (0.2.2); `develop` is used for ongoing development. The ZIP-based Linux smoke checks above are documented; full host and Addon Manager acceptance remains pending. The native runtime uses Part and FreeCAD-provided Qt/Pivy components. SheetMetal Workbench and TechDraw are optional depending on workflow. It is intended for preliminary part assessment. Calculated bend sequences and collision results may be incorrect or incomplete and require independent verification before machine use. It does not certify manufacturing feasibility. Authorship of the remaining bundled CAD models and fixture settings is recorded in the asset provenance inventory. Real FreeCAD test evidence must still be supplied before submitting this draft.
