# Development performance checks (Dev-V0.3.4)

This is an offline planning tool. Sampling does not certify continuous trajectories
or machine safety. Recheck edited programs and actual machine setups.

## Reproduce

From the repository root, run:

```bash
PYTHONPATH=. python .github/benchmarks/performance_probe.py
```

The development-only script reports median times and, for the numeric Mesh
representation, additional Python memory over pre-existing vertices and indices.
CI records the same probe in the Linux/Python 3.12 job. It compares exact numeric
results, does not impose a wall-clock threshold, and does not ship with the
installation ZIP. No external files are required. The synthetic Auto Tooling
fixture uses mocked deterministic screening decisions and checks the same selected
die for every operation; it does not measure native collision confirmation.

For a local diagnostic JSON containing `PART_GEOMETRY_LOADED`:

```bash
PYTHONPATH=. python .github/benchmarks/performance_probe.py --log /path/to/debug.json
```

This reconstructs numeric panel outlines and signed bend parameters. It does not
reconstruct missing CAD holes, verified tooling, machine settings, or original
pick order. It is not a replay of a verified production program. The output
contains no source paths or coordinates.

## Native acceptance

Use the same FreeCAD version, input FCStd, tool library, cycle configuration,
operation order, tolerances and machine profile for both revisions. Measure cold
startup and loaded workbench startup separately; the standalone probe measures
imports, not GUI launch. Check all of the following:

- Open a clean ordinary FCStd without simulator imports; then activate BendSeq.
- Load an unfold and a fragmented DXF with holes; confirm closed contours, preserved
  holes and distinct groups for different angles, radii and directions.
- Use the same representative 10- and 12-bend details and recorded stock. Measure
  Auto Tooling and Mesh, recording selected tools, placements, sample counts,
  findings (including pending/unresolved), and time.
- Modify a late operation, a pre-bend and a gauge setting; compare cached and
  fresh results, including the F/S/L operator dimensions. Collision status must
  remain unverified unless checks have been performed on the current revision.
- Export the same PDF twice, including hidden tooling, and compare the measurements.
- Save/reopen FCStd, then test sustained simulation and repeated open/close cycles.
  Record process RSS at comparable checkpoints; Python-only memory is not total RSS.

Keep user models and logs outside the repository. No personal CAD files are
included in the release.

## Native stability soak (disposable FreeCAD Python profile)

The development-only native probe creates a small DXF with a hole, opens and
closes generated FCStd documents, executes signed staged timelines repeatedly,
prepares numeric preview frames, exports operator PDF, and checks that every
temporary document is closed. It records process RSS at comparable checkpoints.

Use a new standalone Python process with FreeCAD's native modules and compatible
PySide on the import path and a **disposable user profile**, not an open CAD project:

```bash
QT_QPA_PLATFORM=offscreen PYTHONPATH="/path/to/FreeCAD/lib:." python .github/benchmarks/native_stability_probe.py --cycles 100
```

This test does not exercise interactive OpenGL/Coin3D or verify a clean Addon
Manager installation. A successful soak is evidence for the tested workload,
not proof that no memory leak can occur. Compare the warmed samples and repeat
on supported FreeCAD versions using the native operator checklist above.

## Opt-in animation performance windows

For a diagnostic run, enable the developer debug feature/log in the development
installation, play a representative sequence, then disable diagnostics. The
new `COIN3D_PERFORMANCE_WINDOW` events report frame interval, scene preparation
and submission latency (including p95), visible face counts, FreeCAD process
CPU core-equivalents and RSS where supported. They do **not** measure GPU
utilization directly or include CPU time of separate worker processes.
Diagnostics remain off by default; no global monitoring is installed for
ordinary users.

Summarize a local diagnostic log without including part names or file paths:

```bash
python .github/benchmarks/performance_log_summary.py /path/to/SMBS_debug_log.json
```

For GPU utilization on Windows, compare the FreeCAD process in Task Manager's
Performance/Details views while replaying the same plan under identical
hardware, display and renderer settings.

## Extended CPU and automatic tooling probes

From the repository root:

```bash
PYTHONPATH=. python .github/benchmarks/parallel_mesh_probe.py
```

This compares a dense numeric mesh fixture with and without the bounded
standalone Python worker backend; findings must be identical. First-run startup,
warm processing and worker availability are reported separately. Use the serial
fallback on small or unsupported hosts. FreeCAD/OCC/Qt objects never enter the
worker processes; exact native confirmation remains on the owning thread.

The hierarchy benchmark uses actual native Part boxes and identical synthetic
screening inputs; with a standalone FreeCAD-capable Python and the baseline
commit present in Git history, run:

```bash
PYTHONPATH="/path/to/FreeCAD/lib:." python .github/regression/benchmark_tooling_hierarchy.py 6c9eac28
```

It measures the number of exact screens, sampled poses, time and selected tools
on a controlled fixture, not a production workpiece or actual machine motion.
