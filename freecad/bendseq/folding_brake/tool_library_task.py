"""Native editor for the separate manual-folding finger inventory.

Browsing is read-only. Add/edit/remove persist only through explicit user
actions. Choosing a tool returns an immutable snapshot for the active bend.
"""
from dataclasses import replace
from pathlib import Path

from ..icon_theme import set_action_icon
from ..ui.localization import tr
from ..ui.pressbrake_theme import style_action, style_surface, style_table
from .profile import FingerStock, MAX_STOCK, MAX_WIDTH
from .tool_library import create_tool, import_fcstd, tool_shape, _rounded_reference_solid
from .models.reference import D,H,SETBACK,STOCK,punch_outline


def _exec(dialog):
    return (getattr(dialog, "exec", None) or dialog.exec_)()


def _notice(qt, key, parent):
    text = qt.QLabel(tr(key), parent)
    text.setWordWrap(True)
    return text


def _dimension(qt, value, low=.0, high=MAX_WIDTH):
    box = qt.QDoubleSpinBox()
    box.setRange(low, high)
    box.setDecimals(4)
    box.setValue(value)
    box._folding_original = value
    box._folding_displayed = box.value()
    box.setSuffix(" mm")
    return box


def _value(box):
    # Editing a name or count must not round exact stored geometry.
    current = box.value()
    return box._folding_original if current == box._folding_displayed else current


def _count(qt, value=1):
    box = qt.QSpinBox()
    box.setRange(1, MAX_STOCK)
    box.setValue(value)
    return box


def _error(qt, parent, exc):
    qt.QMessageBox.warning(parent, tr("invalid_configuration"),
                           tr("folding_tool_invalid", error=str(exc)))


def _build_editor(parent, qt, save, tool=None, source=None, *, segments_only=False):
    """Edit a saved tool, create a parametric tool, or import a native solid."""
    imported = source is not None or (tool is not None and tool.brep is not None)
    reference = not imported and (tool is None or tool.section in ("reference","reference_rounded"))
    dialog = qt.QDialog(parent)
    dialog.setObjectName("SMBS_FoldingToolEditor")
    dialog.setWindowTitle(tr("edit" if tool is not None else
                             "folding_tool_import" if imported else "folding_tool_create"))
    outer = qt.QVBoxLayout(dialog)
    outer.addWidget(_notice(qt, "folding_warning", dialog))
    if imported:
        outer.addWidget(_notice(qt, "folding_tool_axes_notice", dialog))
    else:
        profile_notice=_notice(qt, "folding_reference_tool_notice" if reference else "folding_tool_parametric_notice", dialog)
        outer.addWidget(profile_notice)

    form = qt.QFormLayout()
    name = qt.QLineEdit(tool.name if tool else Path(source).stem if source else "")
    name.setObjectName("SMBS_FoldingToolName")
    name.setMaxLength(120)
    form.addRow(tr("name"), name)
    radius = _dimension(qt, tool.nose_radius_mm if tool else 1., 0, 100.)
    height = _dimension(qt, tool.finger_height_mm if tool else H if reference else 65., .1)
    depth = _dimension(qt, tool.finger_depth_mm if tool else D if reference else 45., .1)
    setback = _dimension(qt, tool.finger_top_setback_mm if tool else 0. if imported else SETBACK, 0)
    if imported:
        # Imported solid sets its measured height and depth; no UI control
        # can stretch or replace that geometry by entering different sizes.
        if tool is not None:
            height.setReadOnly(True)
            depth.setReadOnly(True)
            form.addRow(tr("folding_field_finger_height_mm"), height)
            form.addRow(tr("folding_field_finger_depth_mm"), depth)
        else:
            path_label = qt.QLineEdit(Path(source).name, dialog)
            path_label.setReadOnly(True)
            path_label.setToolTip(str(source))
            form.addRow(tr("folding_tool_source"), path_label)
    else:
        form.addRow(tr("folding_field_finger_height_mm"), height)
        form.addRow(tr("folding_field_finger_depth_mm"), depth)
    form.addRow(tr("folding_field_nose_radius_mm"), radius)
    form.addRow(tr("folding_field_finger_top_setback_mm"), setback)
    rounded=None
    if reference:
        for field in (height,depth,setback):field.setReadOnly(True)
        rounded=qt.QCheckBox(tr("folding_tool_modeled_nose"),dialog)
        rounded.setObjectName("SMBS_FoldingModeledNose")
        rounded.setChecked(tool is not None and tool.section=="reference_rounded")
        rounded.setToolTip(tr("folding_tool_modeled_nose_hint"))
        def refresh_notice(checked):
            profile_notice.setText(tr("folding_tool_modeled_nose_hint" if checked else "folding_reference_tool_notice"))
        rounded.toggled.connect(refresh_notice)
        refresh_notice(rounded.isChecked())
        form.addRow(rounded)
    outer.addLayout(form)

    quantities = None
    stock_table = None
    if imported:
        if tool is not None:
            length = _dimension(qt, tool.stock[0].length_mm, 1)
            length.setReadOnly(True)
            form.addRow(tr("folding_tool_segment_length"), length)
        quantities = _count(qt, tool.stock[0].count if tool is not None else 1)
        quantities.setObjectName("SMBS_FoldingToolImportQuantity")
        form.addRow(tr("folding_tool_segment_count"), quantities)
    else:
        stock_table = qt.QTableWidget(0, 2, dialog)
        stock_table.setObjectName("SMBS_FoldingToolStock")
        stock_table.setHorizontalHeaderLabels([tr("folding_tool_segment_length"),
                                               tr("folding_tool_segment_count")])
        stock_table.horizontalHeader().setSectionResizeMode(qt.QHeaderView.Stretch)
        stock_table.setSelectionMode(qt.QAbstractItemView.SingleSelection)
        stock_table.setSelectionBehavior(qt.QAbstractItemView.SelectRows)
        stock_table.setMinimumHeight(155)
        style_table(stock_table)
        outer.addWidget(stock_table, 1)
        row_actions = qt.QHBoxLayout()
        add = style_action(qt.QPushButton(tr("folding_tool_add_segment"), dialog))
        remove = style_action(qt.QPushButton(tr("folding_tool_remove_segment"), dialog))
        add.setObjectName("SMBS_FoldingToolAddStock")
        remove.setObjectName("SMBS_FoldingToolRemoveStock")
        row_actions.addWidget(add)
        row_actions.addWidget(remove)
        outer.addLayout(row_actions)

        def add_row(length=100., count=1):
            if stock_table.rowCount() >= MAX_STOCK:
                return
            row = stock_table.rowCount()
            stock_table.insertRow(row)
            stock_table.setCellWidget(row, 0, _dimension(qt, length, 1))
            stock_table.setCellWidget(row, 1, _count(qt, count))
            stock_table.selectRow(row)
            add.setEnabled(stock_table.rowCount() < MAX_STOCK)
            remove.setEnabled(stock_table.rowCount() > 1)

        def add_default():
            used = {stock_table.cellWidget(i, 0).value() for i in range(stock_table.rowCount())}
            length = next(v for v in range(25, 10001, 25) if v not in used)
            add_row(length)

        def remove_row():
            row = stock_table.currentRow()
            if row >= 0 and stock_table.rowCount() > 1:
                stock_table.removeRow(row)
                add.setEnabled(stock_table.rowCount() < MAX_STOCK)
                remove.setEnabled(stock_table.rowCount() > 1)
                stock_table.selectRow(min(row, stock_table.rowCount() - 1))

        add.clicked.connect(add_default)
        remove.clicked.connect(remove_row)
        stock = tool.stock if tool is not None else tuple(FingerStock(w,1) for w in STOCK)
        for item in stock:
            add_row(item.length_mm, item.count)

    if segments_only:
        dialog.setWindowTitle(tr("punch_segments")+" · "+tool.name)
        for field in (name, radius, height, depth, setback):
            field.setReadOnly(True)
        if rounded is not None:rounded.setEnabled(False)
        (quantities if imported else stock_table).setFocus()
    elif not imported:
        # Live side section of the same four vertices used by tool_shape().
        from ..commands.workspace_runtime import _qt
        core, gui, _ = _qt()

        class Section(qt.QWidget):
            def paintEvent(self, event):
                painter = gui.QPainter(self)
                try:
                    d, h, cut = depth.value(), height.value(), setback.value()
                    if cut >= d:
                        painter.drawText(self.rect(), core.Qt.AlignCenter, tr("invalid_configuration"))
                        return
                    scale = min((self.width()-24)/d, (self.height()-12)/h)
                    x, y = (self.width()-d*scale)/2, (self.height()-h*scale)/2
                    if rounded is not None and rounded.isChecked() and radius.value()>0:
                        try:
                            solid=_rounded_reference_solid(100.,_value(radius))
                            end=max((face for face in solid.Faces if face.BoundBox.XLength<1e-6),
                                    key=lambda face:face.Area)
                            points=[(d+float(v.y),h-float(v.z)) for v in end.OuterWire.discretize(Deflection=.03)]
                        except (ValueError,RuntimeError,TypeError):
                            painter.drawText(self.rect(),core.Qt.AlignCenter,tr("invalid_configuration"))
                            return
                    else:
                        points = [(d+y,h-z) for y,z in punch_outline()] if reference else [(0, 0), (d-cut, 0), (d, h), (0, h)]
                    painter.setRenderHint(gui.QPainter.Antialiasing)
                    painter.setPen(self.palette().text().color())
                    painter.setBrush(self.palette().highlight())
                    painter.drawPolygon(gui.QPolygonF([core.QPointF(x+a*scale, y+b*scale)
                                                      for a,b in points]))
                finally:
                    painter.end()
        section = Section(dialog)
        section.setMinimumHeight(98)
        outer.insertWidget(3, section)
        for field in (height, depth, setback,radius):
            field.valueChanged.connect(lambda *_: section.update())
        if rounded is not None:rounded.toggled.connect(lambda *_:section.update())

    buttons = qt.QDialogButtonBox(qt.QDialogButtonBox.Save | qt.QDialogButtonBox.Cancel, dialog)
    outer.addWidget(buttons)
    result = []

    def store():
        try:
            if source is not None:
                saved = import_fcstd(source, name.text().strip(), quantities.value(),
                                     nose_radius_mm=_value(radius),
                                     finger_top_setback_mm=_value(setback))
            elif imported:
                saved = replace(tool, name=name.text().strip(),
                                stock=(FingerStock(tool.stock[0].length_mm, quantities.value()),),
                                nose_radius_mm=_value(radius),
                                finger_top_setback_mm=_value(setback))
            else:
                stock = tuple(FingerStock(_value(stock_table.cellWidget(i, 0)),
                                         stock_table.cellWidget(i, 1).value())
                              for i in range(stock_table.rowCount()))
                fields = dict(name=name.text().strip(), stock=stock,
                              nose_radius_mm=_value(radius), finger_height_mm=_value(height),
                              finger_depth_mm=_value(depth), finger_top_setback_mm=_value(setback))
                if rounded is not None:
                    fields["section"]="reference_rounded" if rounded.isChecked() else "reference"
                saved = create_tool(**fields) if tool is None else replace(tool, **fields)
            # Do not close the editor if validation or atomic persistence fails.
            save(saved, overwrite=tool is not None)
        except (ValueError, TypeError, OSError, RuntimeError) as exc:
            _error(qt, dialog, exc)
            return
        result.append(saved)
        dialog.accept()

    buttons.accepted.connect(store)
    buttons.rejected.connect(dialog.reject)
    style_surface(qt, dialog, primary=buttons.button(qt.QDialogButtonBox.Save))
    dialog.resize(510, 570 if not imported else 380)
    return dialog, result


def _preview(tool):
    """Project the actual selected segment, using the existing folding renderer.

    Import uses the same normalized OCC solid as collision checking; a
    failed preview must never substitute an invented silhouette.
    """
    from ..commands.workspace_runtime import _qt
    from ..ui.pressbrake_theme import theme_colors
    from .preview import paint, SECTION_COLORS
    core, gui, _ = _qt()
    length = max(tool.stock, key=lambda row: row.length_mm).length_mm
    solid = tool_shape(tool, 0., length, 0.)
    vertices, facets = solid.tessellate(max(.35, min(length, tool.finger_depth_mm,
                                                      tool.finger_height_mm) * .01))
    if not facets or len(facets) > 20000:
        return None
    points = tuple((v.x, v.y, v.z) for v in vertices)
    rows = tuple((tuple(points[i] for i in facet), SECTION_COLORS["finger"], 255) for facet in facets)
    # Keep a compact fixed projection for the narrow native Tasks layouts.
    width, height = 250, 116
    image = gui.QImage(width, height, gui.QImage.Format_RGB32)
    artist = gui.QPainter(image)
    try:
        paint(core, gui, artist, core.QRectF(0, 0, width, height), rows,
              focus=False, background=theme_colors()["base"])
    finally:
        artist.end()
    return gui.QPixmap.fromImage(image)


def updated_inventory(tool, updates):
    """Only take stock saved here for this exact punch geometry."""
    if tool is not None and tool.id in updates:
        revised = updates[tool.id]
        if replace(tool, stock=revised.stock) == revised:
            return revised
    return tool


def manage_library(parent, qt, library, current_id=None, *, stock_updates=None):
    """Return the chosen punch and report successful stock edits separately.

    Closing the library does not choose a different punch. Callers may apply
    changes to the current plan or to a single draft station.
    """
    dialog = qt.QDialog(parent)
    dialog.setObjectName("SMBS_FoldingToolLibrary")
    dialog.setWindowTitle(tr("tooling_library"))
    from ..ui.pressbrake_theme import style_tabs
    root = qt.QVBoxLayout(dialog)
    tabs = qt.QTabWidget(dialog)
    style_tabs(tabs)
    root.addWidget(tabs)
    punches = qt.QWidget(tabs)
    tabs.addTab(punches, tr("punches_0"))
    outer = qt.QVBoxLayout(punches)
    outer.addWidget(_notice(qt, "folding_tool_inventory_notice", dialog))
    table = qt.QTableWidget(0, 3, dialog)
    table.setObjectName("SMBS_FoldingToolLibraryTable")
    table.setHorizontalHeaderLabels([tr("name"), tr("folding_tool_source"), tr("segments")])
    table.setEditTriggers(qt.QAbstractItemView.NoEditTriggers)
    table.setSelectionMode(qt.QAbstractItemView.SingleSelection)
    table.setSelectionBehavior(qt.QAbstractItemView.SelectRows)
    table.horizontalHeader().setSectionResizeMode(qt.QHeaderView.Stretch)
    style_table(table)
    outer.addWidget(table, 1)
    hint = _notice(qt, "folding_tool_empty", dialog)
    outer.addWidget(hint)
    preview = qt.QLabel(dialog)
    preview.setObjectName("SMBS_FoldingToolPreview")
    from ..commands.workspace_runtime import _qt
    core, _, _ = _qt()
    preview.setAlignment(core.Qt.AlignCenter)
    preview.setMinimumHeight(116)
    outer.addWidget(preview)
    preview_label = qt.QLabel(dialog)
    preview_label.setWordWrap(True)
    preview_label.setAlignment(core.Qt.AlignCenter)
    outer.addWidget(preview_label)
    actions = qt.QGridLayout()
    def action(key, name, icon, row, column):
        button = style_action(qt.QPushButton(tr(key), dialog))
        button.setObjectName("SMBS_FoldingTool" + name)
        set_action_icon(button, icon, compact=True)
        actions.addWidget(button, row, column)
        return button

    import_button = action("folding_tool_import", "Import", "btn_library_punch_import.svg", 0, 0)
    create = action("parametric_create_punch", "Create", "btn_create_punch.svg", 0, 1)
    stock = action("punch_segments", "Segments", "btn_punch_segments.svg", 1, 0)
    remove = action("remove_punch", "Remove", "btn_library_punch_delete.svg", 1, 1)
    edit = style_action(qt.QPushButton(tr("edit"), dialog))
    edit.setObjectName("SMBS_FoldingToolEdit")
    actions.addWidget(edit, 2, 0, 1, 2)
    outer.addLayout(actions)
    bottom = qt.QHBoxLayout()
    use = style_action(qt.QPushButton(tr("folding_tool_use"), dialog), primary=True)
    use.setObjectName("SMBS_FoldingToolUse")
    close = style_action(qt.QPushButton(tr("close"), dialog))
    bottom.addWidget(use, 1)
    bottom.addWidget(close)
    outer.addLayout(bottom)
    rows = []
    result = []
    previewed = [None]

    def selected():
        index = table.currentRow()
        return rows[index] if 0 <= index < len(rows) else None

    def update_buttons():
        tool = selected()
        for button in (edit, remove, stock, use):
            button.setEnabled(tool is not None)
        preview.setVisible(tool is not None)
        preview_label.setVisible(tool is not None)
        if tool == previewed[0]:
            return
        previewed[0] = tool
        preview.clear()
        if tool is None:
            return
        segment = max(tool.stock, key=lambda row: row.length_mm)
        preview_label.setText(tr("parametric_preview_stock", length=segment.length_mm,
                                 quantity=segment.count))
        try:
            pixmap = _preview(tool)
        except (ValueError, TypeError, OSError, RuntimeError, ImportError, AttributeError):
            pixmap = None
        if pixmap is not None:
            preview.setPixmap(pixmap)
        else:
            preview.setText(tr("folding_tool_preview_unavailable"))

    def refresh(preferred_id=None):
        try:
            records = library.read()
        except (ValueError, TypeError, OSError, RuntimeError) as exc:
            _error(qt, dialog, exc)
            # Do not allow stale selections to be applied or persisted
            # after a read failure.
            rows[:] = []
            table.setRowCount(0)
            update_buttons()
            for button in (create, import_button, edit, remove, stock, use):
                button.setEnabled(False)
            return
        rows[:] = sorted(records.values(), key=lambda item: (item.name.casefold(), item.id))
        previous = table.blockSignals(True)
        table.clearContents()
        tabs.setTabText(0, tr("punches", count=len(rows)))
        table.setRowCount(len(rows))
        selected_index = 0 if rows else -1
        for index, tool in enumerate(rows):
            text = (tool.name, tr("folding_tool_imported" if tool.brep is not None else
                                  "folding_tool_parametric"),
                    "; ".join(f"{r.length_mm:g} x {r.count}" for r in tool.stock))
            for col, value in enumerate(text):
                cell = qt.QTableWidgetItem(value)
                cell.setToolTip(value)
                table.setItem(index, col, cell)
            if tool.id == preferred_id:
                selected_index = index
        if selected_index >= 0:
            table.selectRow(selected_index)
        table.blockSignals(previous)
        table.resizeRowsToContents()
        hint.setVisible(not rows)
        create.setEnabled(True)
        import_button.setEnabled(True)
        update_buttons()

    def open_editor(tool=None, source=None, *, segments_only=False):
        editor, saved = _build_editor(dialog, qt, library.save, tool=tool, source=source,
                                      segments_only=segments_only)
        _exec(editor)
        if saved:
            revised = saved[0]
            if stock_updates is not None and tool is not None and tool.stock != revised.stock:
                stock_updates[revised.id] = revised
            refresh(revised.id)
        editor.deleteLater()

    def create_new():
        open_editor()

    def import_native():
        path, _ = qt.QFileDialog.getOpenFileName(dialog, tr("folding_tool_import"), "",
                                                tr("folding_tool_fcstd_filter"))
        if path:
            open_editor(source=path)

    def edit_selected():
        tool = selected()
        if tool is not None:
            open_editor(tool=tool)

    def delete_selected():
        tool = selected()
        if tool is None:
            return
        box = qt.QMessageBox
        if box.question(dialog, tr("remove"), tr("remove_the_selected_model_from_the_library"),
                        box.Yes | box.No, box.No) != box.Yes:
            return
        try:
            library.delete(tool.id)
            if stock_updates is not None:
                stock_updates.pop(tool.id, None)
        except (ValueError, TypeError, OSError, RuntimeError) as exc:
            _error(qt, dialog, exc)
            return
        refresh()

    def choose():
        tool = selected()
        if tool is not None:
            result.append(tool)
            dialog.accept()

    table.currentCellChanged.connect(update_buttons)
    create.clicked.connect(create_new)
    import_button.clicked.connect(import_native)
    edit.clicked.connect(edit_selected)
    stock.clicked.connect(lambda: open_editor(tool=selected(), segments_only=True) if selected() else None)
    remove.clicked.connect(delete_selected)
    use.clicked.connect(choose)
    close.clicked.connect(dialog.reject)
    table.cellDoubleClicked.connect(choose)
    style_surface(qt, dialog, primary=use)
    refresh(current_id)
    dialog.resize(640, 590)
    _exec(dialog)
    dialog.deleteLater()
    return result[0] if result else None
