# Analytic native bend geometry (experimental development branch)

The native bend-zone solid is constructed from the authoritative BendZone
section as circular inner/outer arcs and straight tangent segments, extruded
along the actual bend axis. It uses the same angle, radii, thickness, K-factor,
bend allowance, fixed panel transform, and motion sampling parameters.
The previous 64-section polygon is the validated fallback when an analytic
arc is degenerate or cannot be constructed and qualified.

The analytic face is validated against the annular-sector area plus tangent
rectangles; its extrusion must remain one valid closed positive-volume solid.
The native collision engine, physical overlap thresholds, unresolved handling,
and sample spacing are unchanged. The geometry is nevertheless different:
chord artefacts in the prior polygonal radius can disappear and native
intersection volumes/geometry can change. Do not equate old and new native
collision evidence; recheck saved plans after changing to this model.
The evidence identity identifies the analytic model separately from plan
retention. The B-Code file format is unchanged.

This is an experimental development build, not authorization for use on an
unverified physical machine. Discrete checking does not prove continuous
deformation clearance or establish real tooling dimensions. No new modes,
processes, or background workers are enabled.
