# CAD asset provenance

## Maintainer confirmation — 2026-11-27

The repository maintainer, Badsmc, explicitly confirmed that all 20 CAD models listed below and their accompanying fixture settings were created by them. This records the author's declaration; it is not an independent provenance audit.

These original non-code resources are distributed under the project's existing **CC-BY-SA-4.0** license; see [LICENSE-Assets](../LICENSE-Assets) and [licensing and attribution](../LICENSE.md). Attribution: Badsmc / SMBS BendSeq contributors.

The previously pending authorship review for these files is resolved by this confirmation.

## CAD models covered by the confirmation

- `freecad/bendseq/resources/default_toollibrary/Backgauge/Backgauge.FCStd`
- `freecad/bendseq/resources/default_toollibrary/Clamp/Clamp.FCStd`
- `freecad/bendseq/resources/default_toollibrary/machine_frame/machine_frame.FCStd`

The historical `presses/cncbender.FCStd` was byte-for-byte identical to the bundled machine frame. It is no longer shipped a second time; existing user libraries can still use the legacy path.

The following original demo parts are optional documentation downloads; they are not shipped with the installed addon. Their names below refer to the [archived demo library](https://github.com/Badsmc/SMBS_BendSeq/tree/b1bacf4cb461516fdc8b8f90ea0d6cbeed863771/demo/parts).

- [`demo/parts/angle-135.FCStd`](https://github.com/Badsmc/SMBS_BendSeq/blob/b1bacf4cb461516fdc8b8f90ea0d6cbeed863771/demo/parts/angle-135.FCStd)
- `demo/parts/box-100-inward-50-outward-expected-blocked.FCStd`
- `demo/parts/box-100-outward-50-inward.FCStd`
- `demo/parts/four-bend-sequence.FCStd`
- `demo/parts/l-profile-30-6-expected-blocked.FCStd`
- `demo/parts/l-profile.FCStd`
- `demo/parts/square-inward-200-25-10.FCStd`
- `demo/parts/square-outward-200-25-10.FCStd`
- `demo/parts/u-profile-10-10-20-expected-blocked.FCStd`
- `demo/parts/u-profile-10-15-10-alternate-punch.FCStd`
- `demo/parts/u-profile-10-30-10.FCStd`
- `demo/parts/u-profile-60deg-30deg.FCStd`
- `demo/parts/u-profile-90deg-90deg.FCStd`
- `demo/parts/z-profile-10-20-10-expected-blocked.FCStd`
- `demo/parts/z-profile-10-20-10.FCStd`
- `demo/parts/z-profile.FCStd`

## Accompanying fixture settings

- `freecad/bendseq/resources/default_toollibrary/Backgauge/Backgauge.tooling.json`
- `freecad/bendseq/resources/default_toollibrary/Clamp/Clamp.tooling.json`
- `freecad/bendseq/resources/default_toollibrary/machine_frame/machine_frame.tooling.json`

The unused historical copies of fixture settings in `demo/legacy-tooling/` were removed during repository cleanup on 2026-11-27. The active settings listed above remain bundled.

## Distribution scope

No punch or die CAD models or tooling sidecars are bundled in the distributed punch/die directories. User-imported tooling remains subject to its own ownership and licensing terms.

Historical punch/die assets and diagnostic scenes were removed from published branch and tag histories. This confirmation applies to the files listed above and does not establish rights in removed third-party content or copies retained outside the current distribution.

For future externally sourced CAD assets, record their source, author, license or redistribution permission, and required attribution before distribution.

Authorship and licensing do not certify machine geometry, collision clearance or manufacturing feasibility.

## Manual folding reference asset

- `freecad/bendseq/folding_brake/models/ManualFoldingBrake.FCStd`: original editable CAD reconstruction created for this project from a public [dimensioned reference drawing](https://www.top-maschinen.de/media/downloads/812921_Metallkraft_Schwenkbiegemaschine_FSBM.pdf) (page 1), with illustrative stand and accessory geometry. No third-party CAD or drawing file is bundled. Unmarked contours, hinge clearance, internal dimensions, material and mounting are not validated. Neutral product name is used in the software.
