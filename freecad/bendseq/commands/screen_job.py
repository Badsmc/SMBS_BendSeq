"""Drive Mesh or Auto Tooling on Qt, dispatching numeric work only."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event

from ..ui.localization import tr, tr_message


class _Cancelled(Exception):
    pass


class ScreenJob:
    """One UI-owned job. No Future callback touches the host or its widgets."""

    def __init__(self, panel, core, widgets, title, total, factory, on_finished):
        self.panel = panel
        self.session = panel.session
        self.title = title
        self.on_finished = on_finished
        self.cancelled = Event()
        self.future = None
        self.finished = False
        self.key = self._inputs()
        self.dialog = widgets.QDialog(panel)
        self.dialog.setWindowTitle(title)
        self.dialog.setWindowModality(core.Qt.ApplicationModal)
        self.dialog.setMinimumWidth(360)
        layout = widgets.QVBoxLayout(self.dialog)
        self.label = widgets.QLabel(title, self.dialog)
        self.label.setTextFormat(core.Qt.PlainText)
        self.label.setWordWrap(True)
        self.bar = widgets.QProgressBar(self.dialog)
        self.bar.setRange(0, max(1, total))
        self.bar.setFormat("%v / %m")
        self.bar.setValue(0)
        button = widgets.QPushButton(tr("cancel"), self.dialog)
        button.clicked.connect(self.dialog.reject)
        self.dialog.rejected.connect(self.cancelled.set)
        for widget in (self.label, self.bar, button):
            layout.addWidget(widget)
        from ..ui.pressbrake_theme import style_surface, heading
        heading(self.label)
        style_surface(widgets, self.dialog)
        self.timer = core.QTimer(self.dialog)
        self.timer.setSingleShot(True)
        self.timer.setTimerType(core.Qt.PreciseTimer)
        self.timer.timeout.connect(self._step)
        self.steps = factory(self)
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="BendSeqMesh")
        from ..core.kinematics2d.parallel_mesh import NumericMeshPool
        self.numeric_pool = NumericMeshPool()
        panel.destroyed.connect(self._destroyed)

    def _inputs(self):
        snapshot = getattr(self.panel, "_screen_input_identity", None)
        if snapshot is not None:
            return snapshot()
        return (self.panel._tool_plan_key(), tuple(
            (op, id(tool)) for op, tool in self.panel._operation_overrides.items()
        ))

    def progress(self, index, text, count=None):
        if count is not None:
            self.bar.setMaximum(max(1, count))
        self.bar.setValue(index)
        self.bar.setFormat(f"{index + 1} / %m")
        self.label.setText(text)

    def _live(self):
        return self.panel._playback_alive() and self.panel.session is self.session

    def before_commit(self):
        if self.cancelled.is_set() or not self._live():
            raise _Cancelled
        if self._inputs() != self.key:
            invalidate = getattr(self.panel, "_invalidate_mesh_evidence", None)
            if invalidate is not None:
                invalidate()
            raise ValueError(tr("part_sequence_or_tooling_has_changed"))
        self.bar.setValue(self.bar.maximum())
        self.dialog.hide()

    def _release(self):
        self.finished = True
        self.cancelled.set()
        if self.future is not None:
            self.future.cancel()
            self.future = None
        self.numeric_pool.close()
        self.pool.shutdown(wait=False, cancel_futures=True)
        if not self.steps.gi_running:
            self.steps.close()
        if self.panel._screen_job is self:
            self.panel._screen_job = None

    def _destroyed(self, *_):
        # The QObject may already be invalid. Never call Qt from here.
        if not self.finished:
            self._release()

    def close(self):
        """Stop a retained workspace without waiting for another timer tick."""
        if not self.finished:
            self._finish()

    def _step(self):
        if self.finished:
            return
        try:
            if self.cancelled.is_set() or not self._live():
                raise _Cancelled
            if self.future is None:
                work = self.steps.send(None)
            else:
                if not self.future.done():
                    self.timer.start(2)
                    return
                future, self.future = self.future, None
                error = future.exception()
                work = self.steps.throw(error) if error else self.steps.send(future.result())
            if self.cancelled.is_set() or not self._live():
                raise _Cancelled
            if work is not None:
                self.future = self.pool.submit(self.numeric_pool.run, work, self.cancelled.is_set)
            self.timer.start(0)
        except StopIteration:
            self._finish()
        except _Cancelled:
            self._finish(tr("the_check_is_incomplete"), "warning")
        except Exception as exc:
            self._finish(tr_message(exc) or type(exc).__name__, "error")
        finally:
            # A CAD call can dispatch a close/reject event re-entrantly. If
            # close() ran while the generator was executing, release it now.
            if self.finished and not self.steps.gi_running:
                self.steps.close()

    def _finish(self, message=None, state=None):
        if self.finished:
            return
        self._release()
        panel = self.panel
        if panel._qt_is_valid(self.dialog):
            self.dialog.hide()
            self.dialog.deleteLater()
        if not panel._qt_is_valid(panel):
            return
        try:
            panel.destroyed.disconnect(self._destroyed)
        except (RuntimeError, TypeError):
            pass
        if not panel._playback_alive():
            panel._task_progress_busy = False
            return
        panel._set_task_busy(False)
        if panel.session is not self.session:
            return
        if message:
            panel._set_task_result("Mesh", state, message)
            panel.status.setText(f"{self.title} · {message}")
        if self.on_finished is not None:
            self.on_finished()


def start_screen_job(panel, core, widgets, title, total, factory, on_finished=None):
    if panel._task_progress_busy or getattr(panel, "_screen_job", None) is not None:
        return
    try:
        job = ScreenJob(panel, core, widgets, title, total, factory, on_finished)
        panel._screen_job = job
        panel._set_task_busy(True)
        panel._set_task_result("Mesh", "running", title)
        job.dialog.show()
        job.timer.start(0)
    except Exception as exc:
        if getattr(panel, "_screen_job", None) is not None:
            panel._screen_job._finish(tr_message(exc), "error")
        else:
            panel.status.setText(tr_message(exc))
