"""Optional process memory counters for developer logs only."""
import sys


def memory_sample():
    try:
        if sys.platform == "win32":
            import ctypes as c
            from ctypes import wintypes as w

            class Counters(c.Structure):
                _fields_ = [("cb", w.DWORD), ("faults", w.DWORD),
                            ("peak", c.c_size_t), ("working", c.c_size_t),
                            ("other", c.c_size_t * 6)]

            process = c.WinDLL("kernel32").GetCurrentProcess
            process.restype = w.HANDLE
            read = c.WinDLL("psapi").GetProcessMemoryInfo
            read.argtypes = [w.HANDLE, c.POINTER(Counters), w.DWORD]
            read.restype = w.BOOL
            counters = Counters()
            counters.cb = c.sizeof(counters)
            if read(process(), c.byref(counters), counters.cb):
                return dict(rss_bytes=counters.working, peak_rss_bytes=counters.peak)
        elif sys.platform.startswith("linux"):
            with open("/proc/self/status", encoding="ascii", errors="replace") as stream:
                values = {line.split(":")[0]: int(line.split()[1])*1024
                          for line in stream if line.startswith(("VmRSS:", "VmHWM:"))}
            return dict(rss_bytes=values["VmRSS"], peak_rss_bytes=values["VmHWM"])
        elif sys.platform == "darwin":
            import resource
            return dict(peak_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    except (ImportError, OSError, AttributeError, KeyError, ValueError, IndexError):
        pass
    return dict(memory_unavailable=True)
