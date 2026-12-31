"""One operations tree for both machines. Draft validation stays in the controller."""
from copy import copy
from math import dist
from .localization import interface_language, tr
from ..commands.operation_state import locks


def label(en):
    from .review_labels import translate
    return translate(en, interface_language())


def available(p):
    return (p.session is not None and not p._closing and not p._task_progress_busy
            and not p.playing and not p.timer.isActive() and not p._manual_selection_enabled
            and not p._staged_dnd_in_progress and not p._staged_dnd_pending)


def editor(p):
    mode = getattr(p, "_folding_mode", None)
    if p.session is None:
        return None
    current = getattr(p, "_operation_editor", None)
    if current is None or current.controller is not p.session.controller or current.mode is not mode:
        current = p._operation_editor = History(p, mode)
    return current


class History:
    def __init__(self, p, mode):
        self.p, self.mode, self.controller = p, mode, p.session.controller
        self.back, self.forward, self.clip = [], [], None

    def snapshot(self):
        p, m = self.p, self.mode
        plan = getattr(p, "_auto_plan", None)
        auto = dict(plan[1]) if plan and plan[0] == p._tool_plan_key() else {}
        return (self.controller.operation_snapshot(), set(locks(p)),
                {name:dict(getattr(p, name, {})) for name in
                 ("_operation_overrides", "_manual_orientation_overrides",
                  "_manual_operation_orientation_overrides", "_automatic_loading")},
                auto, (m.profile, dict(m.layouts), dict(m.pending)) if m else None,
                set(getattr(p, "_fast_advisory_orientation_keys", ())))

    def remember(self):
        self.back.append(self.snapshot())
        del self.back[:-30]
        self.forward.clear()

    def move(self, redo):
        src, dst = (self.forward, self.back) if redo else (self.back, self.forward)
        p, m = self.p, self.mode
        if not src or not available(p):
            return
        steps, protected, fields, auto, folding, advisory = src[-1]
        if m and m.profile != folding[0]:
            raise ValueError(tr("part_sequence_or_tooling_has_changed"))
        from ..commands.staged_operations import _plan_draft
        draft = _plan_draft(self.controller)
        draft.restore_operation_snapshot(steps)
        dst.append(self.snapshot())
        src.pop()
        self.controller.reset()
        self.controller.restore_operation_snapshot(steps)
        for name, value in fields.items():
            setattr(p, name, dict(value))
        p._fast_advisory_orientation_keys = set(advisory)
        current = locks(p)
        current.clear()
        current.update(protected)
        if m:
            m.steps = tuple(self.controller.operation_steps)
            m.layouts, m.pending = dict(folding[1]), dict(folding[2])
            m.invalidate()
        p._on_staged_plan_changed(tr("manual_preview_collisions_unchecked"), retained_tools=auto)
        if m:
            m.sync_from_session()
            m.save(quiet=True)
        elif getattr(p, "_recovery_ready", False):
            p._autosave_plan()

    def copy_from(self, key):
        p, m = self.p, self.mode
        value = m.layouts.get(key) if m else p._station_tools().get(key, p.tooling_setup)
        if value is None or (not m and (not value.punch or not value.die)):
            raise ValueError(tr("select_a_punch_and_die_first"))
        self.clip = copy(value)

    def paste(self, keys):
        p, m = self.p, self.mode
        if self.clip is None:
            return
        # Validate all destinations before changing any of them.
        updates = {}
        for step in self.controller.operation_steps:
            if step.operation_id not in keys:
                continue
            if m:
                from ..folding_brake.segments import validate_layout
                from ..folding_brake.kinematics import bend_length
                row = validate_layout(m.profile, self.clip, bend_length(p.session, step.bend_id))
            else:
                from .operation_tooling import operation_setup
                length = dist(*p.session.fold_state.bends[step.bend_id].axis_xyz)
                row = operation_setup(p.tooling_setup, self.clip.punch, self.clip.die,
                                      length, clamps=p._virtual_clamps())
            updates[step.operation_id] = row
        if not updates:
            return
        if m:
            self.remember()
            for i, step in enumerate(m.steps):
                key = step.operation_id
                if key in updates:
                    prior = m.layouts.get(key)
                    m.layouts[key] = updates[key]
                    m.pending.pop(key, None)
                    m.invalidate(i, prior)
            m.select(m.index)
            m.save(quiet=True)
        else:
            p._set_operation_setups(updates)


def remember(panel):
    if getattr(panel, "_operation_editor_enabled", False) and available(panel):
        editor(panel).remember()


def install(p, C, W):
    tree = p.operations
    tree.setSelectionMode(W.QAbstractItemView.ExtendedSelection)
    try:
        import FreeCAD as App
        preferences = App.ParamGet("User parameter:BaseApp/Preferences/Mod/BendSeq/OperationTable")
        tree.expanded_fields = preferences.GetBool("Expanded",False)
        tree.hidden_fields = {i for i in range(tree.columnCount()) if i!=1 and
                              preferences.GetBool("Hidden"+str(i),False)}
    except (ImportError,AttributeError,RuntimeError):
        preferences = None
    p._operation_editor_enabled = True
    role = int(C.Qt.UserRole)+1

    def guarded(action):
        if not available(p):
            return
        try:
            action()
        except (ValueError, RuntimeError, OSError, TypeError, ArithmeticError, AttributeError, KeyError) as exc:
            p.status.setText("⚠ " + str(exc))

    def double(item, col):
        if col in (3, 9):
            op = p.session.controller.operation_at(tree.indexOfTopLevelItem(item))
            p._edit_prebend_dialog(op.bend_id, op.operation_id if op.kind=="PREBEND" else None)
        elif col in (1, 10, 12, 13):
            p._edit_operation_tooling(item.data(0, role))

    tree.itemDoubleClicked.connect(lambda item,col: guarded(lambda: double(item,col)))

    def menu(pos):
        item = tree.itemAt(pos)
        if item is None or not available(p):
            return
        key = item.data(0, role)
        items = tree.selectedItems() if item.isSelected() else [item]
        keys = {row.data(0,role) for row in items}
        state = editor(p)
        protected = locks(p)
        popup = W.QMenu(tree)
        def entry(title, fn, enabled=True):
            action = popup.addAction(title)
            action.setEnabled(bool(enabled))
            action.triggered.connect(lambda checked=False: guarded(fn) if editor(p) is state else None)
        entry(tr("tooling"), lambda: p._edit_operation_tooling(key))
        entry(tr("tooling_library"),p.open_full_tooling_library)
        entry(label("Copy tooling")+"  Ctrl+C",lambda: state.copy_from(key))
        entry(label("Apply tooling to selection")+"  Ctrl+V",
              lambda: state.paste(keys),state.clip)
        def toggle():
            state.remember()
            if keys <= protected:
                protected.difference_update(keys)
            else:
                protected.update(keys)
            p._update_operations_visual_state()
        entry(label("Unlock tooling") if keys <= protected else
              label("Lock tooling for this session"), toggle)
        if state.mode is None:
            entry(tr("choose_orientation_automatically"),lambda:p._set_manual_loading_override(item,None))
        popup.addSeparator()
        entry(label("Undo")+"  Ctrl+Z",lambda:state.move(False),state.back)
        entry(label("Redo")+"  Ctrl+Y",lambda:state.move(True),state.forward)
        if getattr(p, "_check_timings", None):
            entry("Debug · ms",lambda:W.QMessageBox.information(tree,"BendSeq",
                  "\n".join(f"{r['machine']}  {r['elapsed_ms']} ms   ↻ {r['reused']}/{r['total']}"
                            for r in p._check_timings)))
        from .inspection import add_actions
        add_actions(p, entry, C, W, key)
        (getattr(popup,"exec",None) or popup.exec_)(tree.viewport().mapToGlobal(pos))
        popup.deleteLater()

    def columns(pos):
        header = tree.header()
        popup = W.QMenu(tree)
        def toggle(col):
            tree.hidden_fields.symmetric_difference_update({col})
            if preferences is not None:
                preferences.SetBool('Hidden'+str(col),col in tree.hidden_fields)
            tree._fit_columns()
        tree.hidden_fields = getattr(tree,"hidden_fields",set())
        compact = popup.addAction(label("Compact"))
        compact.setCheckable(True)
        compact.setChecked(not getattr(tree,"expanded_fields",False))
        def switch(on):
            tree.expanded_fields = not on
            if preferences is not None:
                preferences.SetBool('Expanded',not on)
            tree._fit_columns()
        compact.triggered.connect(switch)
        for col in range(tree.columnCount()):
            if col==1 or (getattr(tree,"_folding_columns",False) and col in (6,8,11,13)):
                continue
            action = popup.addAction(tree.headerItem().toolTip(col) or tree.headerItem().text(col))
            action.setCheckable(True)
            action.setChecked(col not in tree.hidden_fields)
            action.triggered.connect(lambda checked=False,i=col:toggle(i))
        (getattr(popup,"exec",None) or popup.exec_)(header.mapToGlobal(pos))
        popup.deleteLater()

    tree.header().setContextMenuPolicy(C.Qt.CustomContextMenu)
    tree.header().customContextMenuRequested.connect(columns)
    tree.customContextMenuRequested.connect(menu)

    class Keys(C.QObject):
        def eventFilter(self, obj, event):
            if event.type()==C.QEvent.Wheel and event.modifiers() & C.Qt.ControlModifier:
                if available(p):
                    delta = event.angleDelta().y()
                    if delta:
                        p.slider.setValue(p.slider.value() + (1 if delta>0 else -1))
                return True
            if event.type() not in (C.QEvent.ShortcutOverride, C.QEvent.KeyPress):
                return False
            if event.modifiers()!=C.Qt.ControlModifier or not available(p):
                return False
            key = event.key()
            if key not in (C.Qt.Key_Z,C.Qt.Key_Y,C.Qt.Key_C,C.Qt.Key_V):
                return False
            event.accept()
            if event.type()==C.QEvent.KeyPress:
                state = editor(p)
                if key==C.Qt.Key_C and tree.currentItem():
                    guarded(lambda:state.copy_from(tree.currentItem().data(0,role)))
                elif key==C.Qt.Key_V:
                    guarded(lambda:state.paste({row.data(0,role) for row in tree.selectedItems()}))
                elif key in (C.Qt.Key_Z,C.Qt.Key_Y):
                    guarded(lambda:state.move(key==C.Qt.Key_Y))
            return True

    tree.editor_keys = Keys(tree)
    tree.installEventFilter(tree.editor_keys)
    tree.viewport().installEventFilter(tree.editor_keys)
