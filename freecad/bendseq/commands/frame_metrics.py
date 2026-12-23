"""Small opt-in rendering performance window, independent of Qt and FreeCAD.

Elapsed rendering includes geometry preparation and scene submission; it is
not GPU utilization. CPU measures the FreeCAD process, not worker subprocesses.
"""
from math import ceil, isfinite
from os import cpu_count
from time import perf_counter, process_time

from .process_memory import memory_sample


class FrameMetrics:
    def __init__(self, *, interval=1., maximum_frames=240):
        self.interval = interval
        self.maximum_frames = maximum_frames
        self.reset()

    def reset(self):
        self._start = self._cpu_start = self._last = None
        self._frames = []
        self._intervals = []
        self._faces_total = self._faces_max = 0
        self._level_counts = {}

    def record(self, *, submitted_ms, face_count, detail="full", now=None, cpu=None):
        now = perf_counter() if now is None else now
        cpu = process_time() if cpu is None else cpu
        if not (isfinite(now) and isfinite(cpu) and isfinite(submitted_ms) and submitted_ms >= 0):
            return None
        if self._last is not None and (now <= self._last or now-self._last > max(2.5, 2*self.interval)):
            # An idle pause or clock discontinuity must not contaminate the
            # next animation window.
            self.reset()
        if self._start is None:
            self._start, self._cpu_start = now, cpu
        elif self._last is not None:
            self._intervals.append((now-self._last)*1000)
        self._last = now
        self._frames.append(submitted_ms)
        self._faces_total += max(0,face_count)
        self._faces_max = max(self._faces_max,face_count)
        self._level_counts[detail] = self._level_counts.get(detail,0)+1
        elapsed = now-self._start
        if elapsed < self.interval and len(self._frames)<self.maximum_frames:
            return None
        if elapsed <= 0:
            self.reset()
            return None

        def summary(values):
            if not values:
                return {}
            sorted_values = sorted(values)
            n = len(sorted_values)
            return dict(mean=round(sum(values)/n,3),p95=round(sorted_values[ceil(n*.95)-1],3),
                        max=round(sorted_values[-1],3))

        count=len(self._frames)
        result = dict(window_ms=round(elapsed*1000,3),frames=count,
                      render_submission_ms=summary(self._frames),frame_interval_ms=summary(self._intervals),
                      rendered_fps=round((count-1)/elapsed,2),
                      freecad_cpu_core_equivalents=round(max(0.,cpu-self._cpu_start)/elapsed,3),
                      logical_cpu_count=cpu_count(),faces_mean=round(self._faces_total/count,1),
                      faces_max=self._faces_max,detail_frames=dict(self._level_counts),
                      **memory_sample())
        self.reset()
        return result
