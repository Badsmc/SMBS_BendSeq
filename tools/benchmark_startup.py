"""Run python tools/benchmark_startup.py from a checkout. No GUI required."""
from pathlib import Path
import statistics
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
PROBE = """
import sys, time
start = time.perf_counter_ns()
import freecad.bendseq.workbench as wb
elapsed = time.perf_counter_ns() - start
if wb.FreeCADGui is not None:
    raise RuntimeError("Use standalone Python without FreeCADGui")
print(elapsed, len([m for m in sys.modules if m.startswith('freecad.bendseq')]))
"""


def main():
    timings = []
    for i in range(31):
        output = subprocess.check_output(
            [sys.executable, "-S", "-c", PROBE], cwd=ROOT, text=True
        )
        ns, modules = map(int, output.split())
        if i:  # discard bytecode warmup
            timings.append(ns / 1e6)
    print(f"Python {sys.version.split()[0]}, headless workbench import, n=30, "
          f"median={statistics.median(timings):.2f} ms, "
          f"p95={sorted(timings)[28]:.2f} ms, BendSeq modules={modules}")


if __name__ == "__main__":
    main()
