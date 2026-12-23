"""Lightweight opt-in switch. Load journal serialization only on demand."""
import faulthandler
import sys
import threading

from freecad.bendseq.feature_flags import is_debug_enabled


def __getattr__(name):
    # Preserve the original public journal API for direct callers.
    if name in {"DesktopDebugJournal", "desktop_directory"}:
        from . import debug_journal
        return getattr(debug_journal, name)
    raise AttributeError(name)


def summarize_native_trajectory(result):
    from .debug_journal import summarize_native_trajectory as summarize
    return summarize(result)


_JOURNAL = None
_NATIVE_FAULT_STREAM = None
_LOCK = threading.RLock()


def get_debug_journal():
    global _JOURNAL
    if not is_debug_enabled():
        return None
    with _LOCK:
        if _JOURNAL is None:
            from .debug_journal import DesktopDebugJournal
            _JOURNAL = DesktopDebugJournal(keep_open=True)
        return _JOURNAL


_debug_log_enabled = False


def is_debug_log_enabled():
    """Report the explicit diagnostic preference without creating a journal."""
    return _debug_log_enabled


def _remove_optional_lifecycle_hooks():
    # GUI-only module may not have been imported in a headless FreeCAD session.
    module = sys.modules.get("freecad.bendseq.ui.lifecycle_debug")
    if module is not None:
        module.uninstall()



def set_debug_log_enabled(enabled):
    """Enable both diagnostic writers on one Desktop file, or stop them both."""
    global _debug_log_enabled, _JOURNAL, _NATIVE_FAULT_STREAM
    with _LOCK:
        if not enabled or not is_debug_enabled():
            _remove_optional_lifecycle_hooks()
            _debug_log_enabled = False
            if _NATIVE_FAULT_STREAM is not None:
                faulthandler.disable()
                _NATIVE_FAULT_STREAM.close()
                _NATIVE_FAULT_STREAM = None
            if _JOURNAL is not None:
                journal, _JOURNAL = _JOURNAL, None
                try:
                    journal.close()
                except (OSError, RuntimeError, ValueError):
                    pass
            return not enabled

        if _debug_log_enabled:
            return True
        try:
            journal = get_debug_journal()
        except Exception:
            return False
        _debug_log_enabled = True
        if faulthandler.is_enabled():
            debug_event("NATIVE_FAULT_DIAGNOSTICS", status="ALREADY_ENABLED_BY_HOST")
            return True
        try:
            stream = journal.path.open("ab", buffering=0)
            try:
                faulthandler.enable(file=stream, all_threads=True)
            except Exception:
                stream.close()
                raise
            _NATIVE_FAULT_STREAM = stream
        except (OSError, RuntimeError, ValueError) as exc:
            debug_event("NATIVE_FAULT_DIAGNOSTICS", status="UNAVAILABLE", reason=str(exc))
        else:
            debug_event("NATIVE_FAULT_DIAGNOSTICS", status="ENABLED")
        return True


def debug_event(event, **details):
    """Best-effort diagnostic: never take down FreeCAD or its OCC solver."""
    if not _debug_log_enabled:
        return False
    with _LOCK:
        if not _debug_log_enabled:
            return False
        try:
            return get_debug_journal().emit(event, **details)
        except Exception:
            return False
