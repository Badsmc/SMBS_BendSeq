"""Optional bounded CPU workers for disjoint, numeric-only mesh scans.

FreeCAD is an embedded interpreter: multiprocessing's default spawn executable
may be FreeCAD itself, and fork is unsafe with a Qt/OCC host. Launch only an
existing Python executable, with an isolated script and private subprocess
pipes. Never transfer an OCC object, GUI callback, or session to the workers.
"""
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED, CancelledError
from pathlib import Path
from threading import Lock, Thread, local
from time import perf_counter
import os
import io
import pickle
import platform
import re
import struct
import subprocess
import sys


_MAX_PACKET = 8 * 1024 * 1024
from .worker_budget import MAX_WORKERS as _MAX_WORKERS, automatic_workers
_MIN_WORK = 12000
_LOCAL = local()
_HEADER = struct.Struct("!I")


def _python_executable():
    """Use a real Python interpreter and never launch a FreeCAD executable."""
    version = f"{sys.version_info.major}.{sys.version_info.minor}"
    names = (f"python{version}", "python3", "python", "python.exe")
    candidates = [Path(sys.executable)] if sys.executable else []
    for directory in (Path(sys.executable).parent if sys.executable else Path(sys.prefix),
                      Path(sys.prefix), Path(sys.prefix) / "bin", Path(sys.exec_prefix) / "bin",
                      Path(sys.base_prefix) / "bin", Path(sys.base_prefix), Path(sys.base_prefix) / "Scripts"):
        candidates.extend(directory / name for name in names)
    pattern = r"python(?:\d+(?:\.\d+)?)?(?:\.exe)?"
    for path in candidates:
        if (re.fullmatch(pattern, path.name, re.IGNORECASE) and path.is_file()
                and re.fullmatch(pattern, path.resolve().name, re.IGNORECASE)):
            return str(path)
    return None


def _write_packet(pipe, data):
    payload = pickle.dumps(data, protocol=4)  # Only private, own-process numeric data.
    if len(payload) > _MAX_PACKET:
        raise ValueError("Numeric mesh IPC packet too large")
    pipe.write(_HEADER.pack(len(payload)))
    pipe.write(payload)
    pipe.flush()


class _NumericUnpickler(pickle.Unpickler):
    """The private protocol can reconstruct only the two immutable mesh records."""

    def find_class(self, module, name):
        if (module == "freecad.bendseq.core.kinematics2d.mesh_sequence_screen"
                and name in ("_Node", "_SheetPart")):
            from . import mesh_sequence_screen
            return getattr(mesh_sequence_screen, name)
        raise pickle.UnpicklingError("Non-numeric record in mesh IPC")


def _read_packet(pipe):
    header = pipe.read(_HEADER.size)
    if not header:
        raise EOFError
    size, = _HEADER.unpack(header)
    if size > _MAX_PACKET:
        raise ValueError("Numeric mesh IPC packet too large")
    payload = pipe.read(size)
    if len(payload) != size:
        raise EOFError
    return _NumericUnpickler(io.BytesIO(payload)).load()


def active_pool():
    return getattr(_LOCAL, "pool", None)


def _interpreter_identity():
    # Python 3.12 changed float summation; never mix different arithmetic
    # implementations in one collision report.
    return (sys.implementation.name, tuple(sys.version_info[:3]), platform.machine())


def _exchange(process, parts, deadline):
    _write_packet(process.stdin, (_interpreter_identity(), parts, max(0., deadline-perf_counter())))
    return _read_packet(process.stdout)


def _reap(processes, executor=None):
    """Wait for dead workers and their pipe readers before closing handles.

    On Windows terminating a process during an IPC exchange can invalidate
    a buffered pipe while the reader/writer is still using it. Closing it
    concurrently can raise EINVAL, and must never prevent closing the next
    pipe or reaping the next process. This cleanup runs off the Qt owner.
    """
    for process in processes:
        try:
            process.wait(timeout=.5)
        except subprocess.TimeoutExpired:
            try:
                process.kill()
                process.wait()
            except OSError:
                # The child may have exited between the timeout and kill.
                pass
        except OSError:
            pass
    if executor is not None:
        # Terminated processes now break both directions of their IPC. Join
        # active exchange calls before touching the parent-side handles.
        executor.shutdown(wait=True, cancel_futures=True)
    for process in processes:
        for stream in (process.stdin, process.stdout):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    # An invalid/broken pipe is already unusable.
                    pass


class NumericMeshPool:
    """Bounded adaptive interpreters per screen job, reaped on close."""

    def __init__(self):
        self._processes = []
        self._executor = None
        self._lock = Lock()
        self._disabled = False
        self.parallel_scans = 0
        self.serial_fallbacks = 0
        self.worker_pids = set()
        self._capacity_at = -float("inf")
        self._capacity_limit = 1

    def run(self, work, cancelled):
        previous = active_pool()
        _LOCAL.pool = self
        try:
            return work(cancelled)
        finally:
            _LOCAL.pool = previous

    def _start(self, count=None):
        if self._disabled:
            return False
        if count is None:
            count=self._capacity(_MAX_WORKERS)
        if self._processes:
            return len(self._processes) >= count
        executable = _python_executable()
        if count < 2 or executable is None:
            self._disabled = True
            return False
        processes = []
        try:
            for _ in range(count):
                processes.append(subprocess.Popen(
                    [executable, "-E", "-S", "-u", "-m",
                     "freecad.bendseq.core.kinematics2d.parallel_mesh"],
                    cwd=Path(__file__).resolve().parents[4], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                ))
            executor = ThreadPoolExecutor(max_workers=len(processes), thread_name_prefix="BendSeqNumericIPC")
            with self._lock:
                if not self._disabled:
                    self._processes = processes
                    self._executor = executor
                    self.worker_pids.update(p.pid for p in processes)
                    return True
            self._retire(processes, executor)
            return False
        except (OSError, RuntimeError, ValueError):
            self._disabled = True
        self._retire(processes)
        return False

    @staticmethod
    def _retire(processes, executor=None):
        if executor is not None:
            executor.shutdown(wait=False, cancel_futures=True)
        if not processes and executor is None:
            return
        for process in processes:
            try:
                process.terminate()
            except OSError:
                pass
        Thread(target=_reap, args=(processes, executor), daemon=True, name="BendSeqNumericReaper").start()

    def close(self):
        with self._lock:
            self._disabled = True
            processes, self._processes = self._processes, []
            executor, self._executor = self._executor, None
        self._retire(processes, executor)

    def scan(self, parts, deadline, cancelled):
        """Return complete indexed pairs; None requests the unchanged serial path."""
        from .mesh_sequence_screen import MeshBudgetExpired

        def check():
            if cancelled() or perf_counter() >= deadline:
                raise MeshBudgetExpired

        if self._disabled or deadline-perf_counter() < 1.:
            return None
        groups, weights = {}, {}
        total = vertices = facets = 0
        for entry in parts:
            _, part, active = entry
            work = len(part.facets) * len(active)
            if not work:
                continue
            groups.setdefault(part.component, []).append(entry)
            weights[part.component] = weights.get(part.component, 0) + work
            total += work
            vertices += len(part.points)
            facets += len(part.facets)
        # Avoid startup/pickling overhead on small or one-component scans,
        # and cap IPC memory. Components never straddle worker boundaries.
        if total < _MIN_WORK or len(groups) < 2 or vertices > 80000 or facets > 80000:
            return None
        check()
        # Do not serialise arbitrarily large native BVHs. Count shared trees
        # once and cap the total geometry sent to each interpreter.
        roots = {id(tree): tree for _, _, active in parts for _, tree, _ in active}
        stack = list(roots.values())
        tool_triangles = 0
        while stack:
            check()
            node = stack.pop()
            tool_triangles += len(node.entries)
            if tool_triangles > 30000:
                return None
            stack.extend(node.children)
        count = self._capacity(min(len(groups),max(2,total//_MIN_WORK)))
        if count < 2:
            return None
        while count >= 2:
            batches = [[] for _ in range(count)]
            loads = [0] * count
            for component in sorted(groups,key=weights.get,reverse=True):
                lane=min(range(count),key=loads.__getitem__)
                batches[lane].extend(groups[component])
                loads[lane]+=weights[component]
            if min(loads) >= total/(count*2.5):
                return self._dispatch(batches,deadline,check)
            count-=1
        return None  # Severely imbalanced even with two lanes.

    def box_pairs(self,boxes,first,stop,cancelled):
        """Detached indexed batches. Return None on any incomplete scan."""
        from .mesh_sequence_screen import MeshBudgetExpired
        if self._disabled or stop-first<2 or (stop-first)*(len(boxes)-first)<_MIN_WORK:
            return None
        def check():
            if cancelled():
                raise MeshBudgetExpired
        count = self._capacity(min(stop-first,max(2,(stop-first)*(len(boxes)-first)//_MIN_WORK)))
        if count < 2:
            return None
        # Index i visits len(boxes)-i-1 pairs; balance this triangular
        # workload instead of assigning the same number of rows.
        def work(end):
            n=end-first
            return n*(2*len(boxes)-first-end-1)//2
        total=work(stop)
        bounds=[first]
        for lane in range(1,count):
            low,high=bounds[-1]+1,stop-(count-lane)
            while low<high:
                mid=(low+high)//2
                if work(mid)*count<total*lane:
                    low=mid+1
                else:
                    high=mid
            bounds.append(low)
        bounds.append(stop)
        batches = [("boxes", boxes, a, b) for a,b in zip(bounds,bounds[1:])]
        try:
            rows = self._dispatch(batches,perf_counter()+10.,check)
        except MeshBudgetExpired:
            return None
        if rows is None or sorted(i for i,_ in rows)!=list(range(first,stop)):
            return None
        return tuple(row for _,row in sorted(rows))

    def _capacity(self, tasks):
        now=perf_counter()
        if now-self._capacity_at>=1.:
            self._capacity_limit=automatic_workers(_MAX_WORKERS,cap=_MAX_WORKERS)
            self._capacity_at=now
            if self._capacity_limit<2 and self._processes:
                # A machine that no longer has room for workers should not
                # keep its idle pool resident through the rest of the job.
                self.close()
        count=min(tasks,self._capacity_limit)
        # Do not grow an existing pool or silently omit a batch.
        if self._processes:
            count = min(count, len(self._processes))
        return count

    def _dispatch(self,batches,deadline,check):
        from .mesh_sequence_screen import MeshBudgetExpired
        if not self._start(len(batches)):
            self.serial_fallbacks += 1
            return None
        try:
            check()
            with self._lock:
                if self._disabled:
                    check()
                    return None
                futures = {self._executor.submit(_exchange, p, batch, deadline)
                           for p, batch in zip(self._processes, batches)}
            result = []
            while futures:
                check()
                done, futures = wait(futures, timeout=.015, return_when=FIRST_COMPLETED)
                for future in done:
                    status, payload = future.result()
                    if status == "budget":
                        raise MeshBudgetExpired
                    if status != "ok":
                        raise RuntimeError("Numeric worker failed")
                    result.extend(payload)
            check()
            self.parallel_scans += 1
            return result
        except MeshBudgetExpired:
            self.close()
            raise
        except (OSError, EOFError, ValueError, RuntimeError, TypeError, AttributeError,
                struct.error, CancelledError, pickle.PickleError):
            # Never keep partial findings: restart this exact scan serially
            # if time remains, or let its normal budget check reject it.
            self.close()
            self.serial_fallbacks += 1
            check()
            return None


def _worker_main():
    # Python -E -S -m ignores ambient PYTHONPATH/site-packages; the explicitly
    # selected package directory is the normal module-launch cwd.
    from freecad.bendseq.core.kinematics2d.mesh_sequence_screen import _scan_parts, MeshBudgetExpired
    if any(name.startswith(("FreeCAD", "PySide", "PyQt", "pivy")) or name == "Part"
           for name in sys.modules):
        raise RuntimeError("Numeric worker must not import CAD or GUI bindings")
    inp, out = sys.stdin.buffer, sys.stdout.buffer
    while True:
        try:
            identity, parts, budget = _read_packet(inp)
        except EOFError:
            return
        if identity != _interpreter_identity():
            _write_packet(out, ("version", None))
            continue
        try:
            if isinstance(parts,tuple) and parts and parts[0]=="boxes":
                from freecad.bendseq.folding_brake.numeric import _possible_pairs
                _,boxes,first,stop = parts
                result = tuple(enumerate(_possible_pairs(boxes,first,stop),first))
            else:
                result = _scan_parts(parts, set(), perf_counter()+budget, lambda: False)
        except MeshBudgetExpired:
            status, result = "budget", None
        except Exception:
            status, result = "error", None
        else:
            status = "ok"
        _write_packet(out, (status, result))


if __name__ == "__main__":
    _worker_main()
