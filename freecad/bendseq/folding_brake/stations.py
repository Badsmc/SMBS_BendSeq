"""Folding station overview and transactional per-operation punch editor."""
from collections import Counter

from ..ui.localization import tr
from ..ui.pressbrake_theme import style_action, style_table, style_surface
from .kinematics import bend_length
from .labels import status, details
from .profile import MAX_STOCK
from .segments import FingerLayout, candidates, validate_layout
from .tool_library_task import _dimension, _value, _exec, manage_library, updated_inventory


def station_page(mode, tabs):
    W = mode.qt

    class Stations(W.QWidget):
        def showEvent(self, event):
            super().showEvent(event)
            self.refresh()

        def refresh(self):
            mode.sync_steps()
            program.setEnabled(not mode.panel._manual_selection_enabled and not mode.busy)
            selected = table.currentRow()
            table.setRowCount(len(mode.steps))
            for i, op in enumerate(mode.steps):
                layout = mode.layouts.get(op.operation_id)
                values = [op.operation_id, f"{bend_length(mode.session, op.bend_id):.2f}",
                          "-", "-", "-", "-", "-"]
                if op.operation_id in mode.pending:
                    values[2] = mode.tool_name(mode.pending[op.operation_id])
                if layout:
                    values[2:] = [mode.tool_name(layout.tool),
                                  " + ".join(f"{n:g}" for n in layout.lengths_mm),
                                  f"{layout.start_x_mm:.3f}", f"{layout.part_x_mm:.3f}",
                                  tr("folding_opposite" if layout.opposite else "folding_normal")]
                report = mode.reports.get(op.operation_id) or mode.rejected.get(op.operation_id)
                prefix = tr("rejected")+" · " if op.operation_id in mode.rejected else ""
                if layout and layout.virtual:
                    values[3] = "∞ "+values[3]
                    prefix += tr("folding_finding_virtual_tooling")+" · "
                if mode.shortage(op.operation_id):
                    prefix = "⚠ "+tr("folding_finding_no_fingers")+" · "+prefix
                values.append(prefix+status(report))
                for col, value in enumerate(values):
                    cell = W.QTableWidgetItem(value)
                    cell.setToolTip(value+"\n"+details(report,diagnostic=True) if col == 7 else value)
                    table.setItem(i, col, cell)
            table.selectRow(selected if 0 <= selected < len(mode.steps) else mode.index)
            edit.setEnabled(bool(mode.steps) and not mode.panel._manual_selection_enabled)
            notice.setText(tr("finish_edit") if mode.panel._manual_selection_enabled else tr("folding_warning")+"\n"+tr("folding_transfer_unchecked"))

        def edit_row(self, row):
            if row >= 0 and table.item(row, 0):
                mode.edit_layout(table.item(row, 0).text(), parent=self)
                self.refresh()

    page = Stations(tabs)
    page.setObjectName("SMBS_FoldingStations")
    body = W.QVBoxLayout(page)
    toolbar = W.QHBoxLayout()
    toolbar.addStretch()
    program = style_action(W.QPushButton("B-Code", page), compact=True)
    program.setObjectName("SMBS_FoldingBCode")
    menu = W.QMenu(program)
    for key, callback in (("folding_save_fcstd", mode.save), ("folding_import_bcode", mode.load),
                          ("folding_export_bcode", mode.export_bcode)):
        menu.addAction(tr(key)).triggered.connect(lambda checked=False, call=callback: call())
    program.setMenu(menu)
    toolbar.addWidget(program)
    body.addLayout(toolbar)

    table = W.QTableWidget(0, 8, page)
    table.setObjectName("SMBS_FoldingStationRows")
    table.setHorizontalHeaderLabels([tr(k) for k in ("bend", "folding_bend_length", "punch",
                                     "segments", "folding_segment_start", "folding_part_x",
                                     "folding_clamped_side", "status")])
    table.setEditTriggers(W.QAbstractItemView.NoEditTriggers)
    table.setSelectionMode(W.QAbstractItemView.SingleSelection)
    table.setSelectionBehavior(W.QAbstractItemView.SelectRows)
    table.horizontalHeader().setSectionResizeMode(W.QHeaderView.Stretch)
    table.verticalHeader().hide()
    style_table(table)
    body.addWidget(table, 1)
    edit = style_action(W.QPushButton(tr("edit")+" · "+tr("punch")+" / "+tr("segments")), primary=True)
    edit.clicked.connect(lambda: page.edit_row(table.currentRow()))
    table.cellDoubleClicked.connect(lambda row, column: page.edit_row(row))
    body.addWidget(edit)
    notice = W.QLabel()
    notice.setWordWrap(True)
    body.addWidget(notice)
    page.refresh()
    return page


def edit_station(mode, index, parent, initial=None, opposite=None, *, browse=False):
    """Keep edits local until Apply. Preserve exact stock dimensions and X."""
    W, C, G = mode.qt, mode.core, mode.gui
    op = mode.steps[index]
    length = bend_length(mode.session, op.bend_id)
    profile = mode.profile
    dialog = W.QDialog(parent)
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
        def paintEvent(self, event):
            painter = G.QPainter(self)
            try:
                current = layout()
                lo, hi = current.span
                a, b = current.part_x_mm-length/2, current.part_x_mm+length/2
                start, end = min(lo, a), max(hi, b)
                scale = (self.width()-24)/max(1., end-start)
                def x(v):
                    return 12+(v-start)*scale
                for i, (l, r) in enumerate(current.spans):
                    rect = C.QRectF(x(l), 6, max(.5, x(r)-x(l)-1), 28)
                    painter.fillRect(rect, G.QColor("#0071e3" if i == pieces.currentRow() else "#466785"))
                    painter.setPen(G.QColor("white"))
                    text = f"{r-l:g}"
                    if rect.width() > painter.fontMetrics().horizontalAdvance(text)+4:
                        painter.drawText(rect, C.Qt.AlignCenter, text)
                painter.fillRect(C.QRectF(x(a), 39, x(b)-x(a), 6), G.QColor("#ef9932"))
                painter.setPen(self.palette().text().color())
                painter.drawText(C.QRectF(0, 48, self.width(), 24), C.Qt.AlignCenter,
                                 f"X  {lo:+.3f} … {hi:+.3f} mm     Σ {hi-lo:g} mm")
            finally:
                painter.end()

    strip = Strip()
    strip.setMinimumHeight(78)
    body.addWidget(strip)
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
                        return
                suggest()
        except (ValueError, OSError) as exc:
            notice.setText(str(exc))

    def commit():
        try:
            if mode.busy or mode.panel._manual_selection_enabled or mode.panel.playing:
                raise ValueError(tr("finish_edit"))
            if (mode.panel._folding_mode is not mode or mode.profile != profile or
                    tuple(mode.session.controller.operation_steps) != mode.steps or mode.steps[index] != op):
                raise ValueError(tr("finish_edit"))
            validated = validate_layout(profile, layout(), length)
        except (ValueError, TypeError, IndexError) as exc:
            notice.setText(str(exc))
            return
        mode.assign(index, validated)
        dialog.accept()

    populate(initial.tool if initial else mode.pending.get(op.operation_id))
    if initial:
        refresh()
    else:
        suggest()
    for button, delta in ((add, "add"), (remove, "remove"), (left, -1), (right, 1)):
        button.clicked.connect(lambda checked=False, d=delta: change(d))
    punch.currentIndexChanged.connect(suggest)
    library.clicked.connect(browse_library)
    pieces.currentRowChanged.connect(update)
    row_x.valueChanged.connect(update)
    part_x.valueChanged.connect(update)
    side.currentIndexChanged.connect(update)
    buttons.rejected.connect(dialog.reject)
    apply.clicked.connect(commit)
    style_surface(W, dialog, primary=apply)
    dialog.resize(640, 470)
    try:
        if browse:
            browse_library()
        _exec(dialog)
    finally:
        dialog.deleteLater()
