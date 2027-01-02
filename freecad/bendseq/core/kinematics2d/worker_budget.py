"""Conservative automatic CPU/RAM limits; no geometry or UI dependencies."""
from pathlib import Path
import os
import sys
import subprocess

_MIB = 1024 * 1024
MAX_WORKERS = 6


def _positive(value):
    try:
        n = int(value)
        return n if n > 0 else None
    except (TypeError, ValueError, OverflowError):
        return None


def _read(path):
    try:
        return Path(path).read_text().strip()
    except OSError:
        return ""


def _cgroup_paths():
    # cgroup v2 and v1, including nested systemd/container groups.
    for line in _read("/proc/self/cgroup").splitlines():
        bits = line.split(":", 2)
        if len(bits) != 3:
            continue
        _, controllers, relative = bits
        names = controllers.split(",") if controllers else [""]
        for name in names:
            if name in ("", "cpu", "memory"):
                root = Path("/sys/fs/cgroup") / name
                child = root / relative.lstrip("/")
                while child == root or root in child.parents:
                    yield name, child
                    if child == root:
                        break
                    child = child.parent
    yield "", Path("/sys/fs/cgroup")


def available_cpus():
    limits = [_positive(os.cpu_count()) or 1]
    count = getattr(os, "process_cpu_count", None)
    if count:
        limits.append(_positive(count()) or 1)
    affinity = getattr(os, "sched_getaffinity", None)
    if affinity:
        try:
            limits.append(max(1, len(affinity(0))))
        except OSError:
            pass
    if sys.platform.startswith("linux"):
        for name, path in _cgroup_paths():
            if name not in ("", "cpu"):
                continue
            quota = _read(path / "cpu.max").split()
            if len(quota) == 2:
                q, period = map(_positive, quota)
            else:
                q = _positive(_read(path / "cpu.cfs_quota_us"))
                period = _positive(_read(path / "cpu.cfs_period_us"))
            if q and period:
                limits.append(max(1, q // period))
    elif sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes
            k = ctypes.windll.kernel32
            process_mask, system_mask = ctypes.c_size_t(), ctypes.c_size_t()
            k.GetCurrentProcess.restype = wintypes.HANDLE
            k.GetProcessAffinityMask.argtypes=(wintypes.HANDLE,ctypes.POINTER(ctypes.c_size_t),ctypes.POINTER(ctypes.c_size_t))
            k.GetProcessAffinityMask.restype=wintypes.BOOL
            if k.GetProcessAffinityMask(k.GetCurrentProcess(),
                                       ctypes.byref(process_mask), ctypes.byref(system_mask)):
                limits.append(max(1, process_mask.value.bit_count()))
        except (OSError, AttributeError, ValueError):
            pass
    return max(1, min(limits))


def available_memory():
    """Bytes immediately available, or None (unknown -> serial)."""
    if sys.platform.startswith("linux"):
        values = []
        for line in _read("/proc/meminfo").splitlines():
            if line.startswith("MemAvailable:"):
                fields = line.split()
                amount = _positive(fields[1]) if len(fields) > 1 else None
                if amount:
                    values.append(amount * 1024)
        for name, path in _cgroup_paths():
            if name not in ("", "memory"):
                continue
            maximum = _positive(_read(path / "memory.max"))
            current = _read(path / "memory.current")
            if maximum is None:
                maximum = _positive(_read(path / "memory.limit_in_bytes"))
                current = _read(path / "memory.usage_in_bytes")
            if maximum is not None and current.isdecimal():
                values.append(max(0, maximum - int(current)))
        return min(values) if values else None
    if sys.platform == "win32":
        try:
            import ctypes
            class Status(ctypes.Structure):
                _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
                    (name, ctypes.c_ulonglong) for name in (
                        "total_physical", "available_physical", "total_page", "available_page",
                        "total_virtual", "available_virtual", "extended_virtual")]
            status = Status()
            status.length = ctypes.sizeof(status)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return int(status.available_physical)
        except (OSError, AttributeError):
            pass
    if sys.platform == "darwin":
        try:
            out = subprocess.check_output(["/usr/bin/vm_stat"], text=True, timeout=1)
            import re
            page = re.search(r"page size of (\d+) bytes", out)
            free = re.search(r"Pages free:\s*(\d+)", out)
            inactive = re.search(r"Pages inactive:\s*(\d+)", out)
            if page and free and inactive:
                return int(page[1]) * (int(free[1]) + int(inactive[1]))
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
    return None


def choose_workers(tasks, *, cpus, available_bytes, native=False, cap=MAX_WORKERS):
    """One means inline/serial. Leave a CPU and memory for the CAD owner/OS."""
    if tasks < 2 or cpus < 3 or available_bytes is None:
        return 1
    per_worker = (768 if native else 256) * _MIB
    reserve = 1024 * _MIB
    slots = max(0, available_bytes - reserve) // per_worker
    cpu_slots = min(cpus - 1, (2 * cpus) // 3) if native else cpus - 1
    return max(1, min(tasks, cap, cpu_slots, slots))


def automatic_workers(tasks, *, native=False, cap=MAX_WORKERS):
    return choose_workers(tasks, cpus=available_cpus(), available_bytes=available_memory(),
                          native=native, cap=cap)
