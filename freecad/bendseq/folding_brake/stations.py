"""Folding station overview and transactional per-operation punch editor."""
from collections import Counter

from ..ui.localization import tr
from ..ui.pressbrake_theme import style_action, style_table, style_surface
from .kinematics import bend_length
from .labels import status, details
from .profile import MAX_STOCK
from .segments import FingerLayout, candidates, validate_layout
from .tool_library_task import _dimension, _value, _exec, manage_library, updated_inventory


def station_page(mode, tabs, *, owner=None):
    """CNC-style station workspace: graphical editor left, operations right.

    The editor below is also used by the per-bend button. The folding geometry
    and single-row finger inventory remain independent from CNC dies/clamps.
    """
    W=mode.qt
    page=W.QWidget(tabs)
    page.setObjectName("SMBS_FoldingStations")
    body=W.QVBoxLayout(page)
    body.setContentsMargins(0,0,0,0)
    middle=W.QHBoxLayout();body.addLayout(middle,1)
    editing=W.QWidget(page)
    editor_layout=W.QVBoxLayout(editing)
    editor_layout.setContentsMargins(0,0,0,0)
    middle.addWidget(editing,1)
    targets=W.QListWidget(page)
    targets.setObjectName("SMBS_FoldingStationRows")
    targets.setMaximumWidth(195)
    targets.setSelectionMode(W.QAbstractItemView.SingleSelection)
    middle.addWidget(targets)
    footer=W.QHBoxLayout();body.addLayout(footer)
    note=W.QLabel(tr("folding_warning"));note.setWordWrap(True);footer.addWidget(note,1)
    from ..ui.program_tabs import button
    refresh_button=button(W,footer,tr("refresh"),lambda:refresh(discard=True),"btn_catalog_refresh.svg")
    widget=None
    current=None
    dirty=False

    def is_dirty():
        return dirty or bool(owner is not None and owner.dirty)

    def set_dirty(value=True):
        nonlocal dirty
        dirty=value
        if owner is not None:
            owner.dirty=value
            owner.status.setText(tr("draft_program") if value else tr("not_checked"))

    def discard_ok():
        return not is_dirty() or W.QMessageBox.question(page,tr("tool_stations"),tr("program_replace"),
               W.QMessageBox.Yes|W.QMessageBox.No,W.QMessageBox.No)==W.QMessageBox.Yes

    def selected_key():
        item=targets.currentItem()
        return item.data(mode.core.Qt.UserRole) if item else None

    def close_editor():
        nonlocal widget
        if widget is not None:
            editor_layout.removeWidget(widget)
            widget.hide();widget.deleteLater();widget=None

    def edit_row(key):
        nonlocal widget,current
        if key is None:
            close_editor();current=None;return
        index=next((i for i,op in enumerate(mode.steps) if op.operation_id==key),None)
        if index is None:return
        close_editor();current=key
        widget,browse=_station_editor(mode,index,editing,mode.layouts.get(key),None,
                                     inline=True,on_dirty=set_dirty,on_apply=applied,on_cancel=cancel)
        editor_layout.addWidget(widget,1)
        set_dirty(False)

    def applied():
        set_dirty(False);refresh(force=True)

    def cancel():
        set_dirty(False);refresh(force=True)

    def refresh(*_,discard=False,force=False):
        if is_dirty() and not force:
            if not discard or not discard_ok():return
            set_dirty(False)
        mode.sync_steps()
        wanted=current or (mode.steps[mode.index].operation_id if mode.steps else None)
        old=targets.blockSignals(True)
        try:
            targets.clear()
            index=-1
            for i,op in enumerate(mode.steps):
                key=op.operation_id
                layout=mode.layouts.get(key)
                report=mode.reports.get(key) or mode.rejected.get(key)
                tool=mode.tool_name(layout.tool if layout else mode.pending.get(key))
                text=f"{key} · {bend_length(mode.session,op.bend_id):.2f} mm"
                if layout:text+=" · "+tool
                item=W.QListWidgetItem(text)
                item.setData(mode.core.Qt.UserRole,key)
                detail=[tool]
                if layout:
                    detail.append(" + ".join(f"{n:g}" for n in layout.lengths_mm))
                    if layout.virtual:detail.append(tr("folding_finding_virtual_tooling"))
                if mode.shortage(key):detail.append("⚠ "+tr("folding_finding_no_fingers"))
                if key in mode.rejected:detail.append(tr("rejected"))
                detail.extend((status(report),details(report,diagnostic=True)))
                item.setToolTip("\n".join(detail))
                targets.addItem(item)
                if key==wanted:index=i
            if targets.count():targets.setCurrentRow(max(0,index))
        finally:
            targets.blockSignals(old)
        edit_row(selected_key())
        available=not(mode.busy or mode.panel._manual_selection_enabled or mode.panel._task_progress_busy)
        editing.setEnabled(available);targets.setEnabled(available);refresh_button.setEnabled(available)

    def select(*_):
        key=selected_key()
        if key==current:return
        if not discard_ok():
            old=targets.blockSignals(True)
            for i in range(targets.count()):
                if targets.item(i).data(mode.core.Qt.UserRole)==current:targets.setCurrentRow(i);break
            targets.blockSignals(old)
            return
        set_dirty(False);edit_row(key)

    targets.currentRowChanged.connect(select)
    page.refresh=refresh
    refresh()
    return page


def _station_editor(mode,index,parent,initial=None,opposite=None,*,inline=False,
                    on_dirty=lambda:None,on_apply=lambda:None,on_cancel=lambda:None):
    """Keep edits local until Apply. Preserve exact stock dimensions and X."""
    W, C, G = mode.qt, mode.core, mode.gui
    op = mode.steps[index]
    length = bend_length(mode.session, op.bend_id)
    profile=mode.profile
    prior_layout=mode.layouts.get(op.operation_id)
    prior_pending=mode.pending.get(op.operation_id)
    prior_virtual=mode.virtual
    dialog = W.QWidget(parent) if inline else W.QDialog(parent)
    dialog.setObjectName("SMBS_FoldingStationEditor")
    dialog.setWindowTitle(f"{op.operation_id} · "+tr("punch")+" / "+tr("segments"))
    body = W.QVBoxLayout(dialog)
    body.addWidget(W.QLabel(tr("folding_bend_length")+f"  {length:.3f} mm"))
    if mode.virtual:
        body.addWidget(W.QLabel("∞ "+tr("folding_finding_virtual_tooling")))
    top = W.QHBoxLayout()
    punch = W.QComboBox()
    punch.setObjectName("SMBS_StationPunch")
    top.addWidget(punch, 1)
    library = style_action(W.QPushButton(tr("tooling_library")))
    top.addWidget(library)
    body.addLayout(top)
    stock = W.QComboBox()
    pieces = W.QListWidget()
    pieces.setObjectName("SMBS_StationSegments")
    pieces.setFlow(W.QListView.LeftToRight)
    pieces.setSpacing(3)
    pieces.setMaximumHeight(76)
    pieces.setAlternatingRowColors(True)
    line = W.QHBoxLayout()
    line.addWidget(stock, 1)
    add = W.QPushButton(tr("folding_tool_add_segment"))
    remove = W.QPushButton(tr("remove"))
    left, right = W.QPushButton("←"), W.QPushButton("→")
    for button in (add, remove, left, right):
        line.addWidget(button)
    body.addLayout(line)
    body.addWidget(pieces)
    form = W.QFormLayout()
    row_x = _dimension(W, initial.start_x_mm if initial else 0., -10000., 10000.)
    part_x = _dimension(W, initial.part_x_mm if initial else 0., -10000., 10000.)
    row_x.setObjectName("SMBS_StationStart")
    part_x.setObjectName("SMBS_StationPart")
    side = W.QComboBox()
    side.addItems([tr("folding_normal"), tr("folding_opposite")])
    side.setCurrentIndex(int(opposite if opposite is not None else bool(initial and initial.opposite)))
    form.addRow(tr("folding_segment_start"), row_x)
    form.addRow(tr("folding_part_x"), part_x)
    form.addRow(tr("folding_clamped_side"), side)
    body.addLayout(form)
    lengths = list(initial.lengths_mm if initial else ())
    tools = []

    def tool():
        return tools[punch.currentIndex()]

    def inventory():
        return tool().stock if tool() else profile.stock

    def layout():
        return FingerLayout(tuple(lengths), _value(row_x), _value(part_x), bool(side.currentIndex()), tool(), mode.virtual)

    class Strip(W.QWidget):
        full_width=False
        def paintEvent(self, event):
            painter = G.QPainter(self)
            try:
                current = layout()
                lo, hi = current.span
                a, b = current.part_x_mm-length/2, current.part_x_mm+length/2
                if self.full_width:
                    start,end=min(-profile.width_mm/2,lo,a),max(profile.width_mm/2,hi,b)
                else:
                    start,end=min(lo,a),max(hi,b)
                    pad=max(10.,(end-start)*.08)
                    start,end=start-pad,end+pad
                scale=max(1.,self.width()-24)/max(1.,end-start)
                def x(v):
                    return 12+(v-start)*scale
                mid=max(40,self.height()/2)
                painter.setPen(self.palette().mid().color())
                painter.drawLine(C.QPointF(x(-profile.width_mm/2),mid-34),C.QPointF(x(profile.width_mm/2),mid-34))
                painter.drawLine(C.QPointF(x(0),mid-38),C.QPointF(x(0),mid+40))
                for i, (l, r) in enumerate(current.spans):
                    rect = C.QRectF(x(l),mid-24,max(.5,x(r)-x(l)-1),28)
                    painter.fillRect(rect, G.QColor("#0071e3" if i == pieces.currentRow() else "#466785"))
                    painter.setPen(G.QColor("white"))
                    text = f"{r-l:g}"
                    if rect.width() > painter.fontMetrics().horizontalAdvance(text)+4:
                        painter.drawText(rect, C.Qt.AlignCenter, text)
                painter.fillRect(C.QRectF(x(a),mid+11,x(b)-x(a),6), G.QColor("#ef9932"))
                painter.setPen(self.palette().text().color())
                painter.drawText(C.QRectF(0,mid+23,self.width(),24), C.Qt.AlignCenter,
                                 f"X  {lo:+.3f} … {hi:+.3f} mm     Σ {hi-lo:g} mm")
            finally:
                painter.end()

    strip = Strip()
    strip.setMinimumHeight(145)
    body.insertWidget(3 if mode.virtual else 2,strip,1)
    from ..icon_theme import set_action_icon
    fit=style_action(W.QPushButton(tr("fit"),dialog))
    fit.setCheckable(True)
    fit.setToolTip(tr("show_machine"))
    set_action_icon(fit,"btn_fit_view.svg",compact=True)
    top.addWidget(fit)
    def fit_view(checked):
        strip.full_width=checked
        strip.update()
    fit.toggled.connect(fit_view)
    notice = W.QLabel()
    notice.setWordWrap(True)
    notice.setTextFormat(C.Qt.PlainText)
    body.addWidget(notice)
    buttons = W.QDialogButtonBox(W.QDialogButtonBox.Apply | W.QDialogButtonBox.Cancel)
    apply = buttons.button(W.QDialogButtonBox.Apply)
    body.addWidget(buttons)

    def update(*_):
        i = pieces.currentRow()
        left.setEnabled(i > 0)
        right.setEnabled(0 <= i < len(lengths)-1)
        remove.setEnabled(i >= 0)
        add.setEnabled(stock.currentIndex() >= 0 and len(lengths) < MAX_STOCK)
        strip.update()
        try:
            validate_layout(profile, layout(), length)
        except (ValueError, TypeError) as exc:
            short = not lengths or (not stock.count() and sum(lengths) < length-1e-6)
            notice.setText(op.operation_id+" · "+(tr("folding_finding_no_fingers") if short else str(exc)))
            apply.setEnabled(False)
        else:
            notice.setText(tr("not_checked"))
            apply.setEnabled(True)

    def refresh(index=0):
        used = Counter(lengths)
        stock.clear()
        for row in inventory():
            count = row.count-used[row.length_mm]
            if mode.virtual:
                stock.addItem(f"{row.length_mm:g} mm × ∞", row.length_mm)
            elif count > 0:
                stock.addItem(f"{row.length_mm:g} mm × {count}", row.length_mm)
        old = pieces.blockSignals(True)
        pieces.clear()
        pieces.addItems([f"  {v:g} mm  " for v in lengths])
        pieces.setCurrentRow(min(index, len(lengths)-1))
        pieces.blockSignals(old)
        update()

    def change(delta):
        i = pieces.currentRow()
        centered = abs(_value(row_x)+sum(lengths)/2-_value(part_x)) < 1e-6
        if delta == "add":
            if stock.currentIndex() < 0:
                return
            lengths.append(stock.currentData())
            i = len(lengths)-1
        elif i < 0:
            return
        elif delta == "remove":
            lengths.pop(i)
        elif 0 <= i+delta < len(lengths):
            lengths[i], lengths[i+delta] = lengths[i+delta], lengths[i]
            i += delta
        if centered and delta in ("add", "remove"):
            value = _value(part_x)-sum(lengths)/2
            row_x.setValue(value)
            row_x._folding_original, row_x._folding_displayed = value, row_x.value()
        refresh(i)
        on_dirty()

    def suggest(*_):
        try:
            candidate = next(candidates(profile, length, bool(side.currentIndex()), tool=tool(), virtual=mode.virtual), None)
        except ValueError:
            candidate = None
        lengths[:] = candidate.lengths_mm if candidate else ()
        if candidate:
            for field, value in ((row_x, candidate.start_x_mm), (part_x, candidate.part_x_mm)):
                field.setValue(value)
                field._folding_original, field._folding_displayed = value, field.value()
        refresh()

    def select_tool(*_):
        suggest()
        on_dirty()

    def populate(selected):
        rows = sorted(mode.tool_library.read().values(), key=lambda t: (t.name.casefold(), t.id))
        tools[:] = [None, *rows]
        if selected not in tools:
            tools.append(selected)
        blocked = punch.blockSignals(True)
        punch.clear()
        for t in tools:
            punch.addItem(mode.tool_name(t)+(" · "+tr("folding_embedded_profile") if t and t not in rows else ""))
        punch.setCurrentIndex(tools.index(selected))
        punch.blockSignals(blocked)

    def browse_library():
        current = tool()
        changes = {}
        chosen = manage_library(dialog, W, mode.tool_library, current.id if current else None,
                                stock_updates=changes)
        try:
            revised = updated_inventory(current, changes)
            selected = chosen or revised
            populate(selected)
            if selected != current:
                if selected == revised and lengths:
                    # An inventory edit must not reset a valid custom station.
                    try:
                        validate_layout(profile, layout(), length)
                    except ValueError:
                        pass
                    else:
                        refresh(pieces.currentRow())
                        on_dirty()
                        return
                suggest()
                on_dirty()
        except (ValueError, OSError) as exc:
            notice.setText(str(exc))

    def commit():
        try:
            if mode.busy or mode.panel._task_progress_busy or mode.panel._manual_selection_enabled or mode.panel.playing:
                raise ValueError(tr("finish_edit"))
            if (mode.panel._folding_mode is not mode or mode.profile != profile or
                    tuple(mode.session.controller.operation_steps) != mode.steps or mode.steps[index] != op or
                    mode.layouts.get(op.operation_id)!=prior_layout or mode.pending.get(op.operation_id)!=prior_pending
                    or mode.virtual!=prior_virtual):
                raise ValueError(tr("finish_edit"))
            validated = validate_layout(profile, layout(), length)
        except (ValueError, TypeError, IndexError) as exc:
            notice.setText(str(exc))
            return
        # Mark the inline draft before assignment; refresh callbacks must
        # not destroy the live editor while Apply is executing.
        on_dirty()
        mode.assign(index,validated)
        if inline:on_apply()
        else:dialog.accept()

    populate(initial.tool if initial else mode.pending.get(op.operation_id))
    if initial:
        refresh()
    else:
        suggest()
    for button, delta in ((add, "add"), (remove, "remove"), (left, -1), (right, 1)):
        button.clicked.connect(lambda checked=False, d=delta: change(d))
    punch.currentIndexChanged.connect(select_tool)
    library.clicked.connect(browse_library)
    pieces.currentRowChanged.connect(update)
    def changed(*_):
        update()
        on_dirty()
    row_x.valueChanged.connect(changed)
    part_x.valueChanged.connect(changed)
    side.currentIndexChanged.connect(changed)
    buttons.rejected.connect(on_cancel if inline else dialog.reject)
    apply.clicked.connect(commit)
    style_surface(W, dialog, primary=apply)
    if not inline:dialog.resize(720,520)
    return dialog,browse_library


def edit_station(mode,index,parent,initial=None,opposite=None,*,browse=False):
    """Modal entry from an individual bend uses the same station editor."""
    dialog,browse_library=_station_editor(mode,index,parent,initial,opposite)
    try:
        if browse:browse_library()
        _exec(dialog)
    finally:
        dialog.deleteLater()
