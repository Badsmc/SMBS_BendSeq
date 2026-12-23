"""Editable bend list shared by selected Unfold and ASCII DXF."""
from .localization import tr
from .item_views import click_only_rows
from math import dist


def build_table(C,G,W, drawing, items, excluded, remember, refresh, enabled):
    table = click_only_rows(W.QTableWidget(0,4),C)
    table.setObjectName("FlatBendTable")
    table.setHorizontalHeaderLabels(["✓",tr("bend"),"mm",tr("bend_angle")+" °"])
    table.verticalHeader().hide()
    table.setEditTriggers(W.QAbstractItemView.NoEditTriggers)
    table.setSelectionBehavior(W.QAbstractItemView.SelectRows)
    table.setSelectionMode(W.QAbstractItemView.SingleSelection)
    table.horizontalHeader().setStretchLastSection(True)
    for i,w in enumerate((32,68,74)):
        table.setColumnWidth(i,w)
    table.setMinimumWidth(310)
    table.setMaximumWidth(420)
    keys = []
    def highlight():
        current = table.currentRow()
        for row,index in enumerate(keys):
            for i in drawing.members(index, excluded):
                pen = items[i].pen()
                pen.setColor(G.QColor("#0071e3" if row==current else "#31845e"))
                pen.setWidth(5 if row==current else 3)
                items[i].setPen(pen)
    def toggle(cell):
        if cell.column()==0:
            i = keys[cell.row()]
            remember()
            drawing.exclude(i, excluded, cell.checkState()!=C.Qt.Checked)
            refresh()
    def edit(i,spin):
        value = spin.value()
        if value and round(drawing.angles[i] or 0,spin.decimals())!=value:
            remember()
            drawing.assign(i, value, excluded)
            refresh()
        elif not value:
            spin.setValue(drawing.angles[i] or 0)
    def sync():
        table.blockSignals(True)
        try:
            rows = drawing.rows(excluded)
            if keys != rows:
                keys[:] = rows
                table.setRowCount(0)
                table.setRowCount(len(keys))
                for row,i in enumerate(keys):
                    check = W.QTableWidgetItem()
                    check.setFlags(check.flags() | C.Qt.ItemIsUserCheckable)
                    table.setItem(row,0,check)
                    table.setItem(row,1,W.QTableWidgetItem())
                    table.setItem(row,2,W.QTableWidgetItem())
                    spin = W.QDoubleSpinBox()
                    spin.setDecimals(6)
                    spin.setRange(-179.999999,179.999999)
                    spin.setKeyboardTracking(False)
                    spin.editingFinished.connect(lambda i=i,s=spin:edit(i,s))
                    table.setCellWidget(row,3,spin)
            step = 0
            for row,i in enumerate(keys):
                active = enabled(drawing.layers[i]) and i not in excluded
                step += int(active)
                table.item(row,0).setCheckState(C.Qt.Unchecked if i in excluded else C.Qt.Checked)
                table.item(row,1).setText(f"B{step:02d}" if active else "—")
                count = len(drawing.members(i, excluded))
                table.item(row,1).setToolTip(drawing.layers[i] + (f" · ×{count}" if count > 1 else ""))
                table.item(row,2).setText(f"{dist(*drawing.span(i, excluded)):.2f}")
                spin = table.cellWidget(row,3)
                spin.setEnabled(active)
                spin.setValue(drawing.angles[i] or 0)
                spin.setStyleSheet("" if drawing.angles[i] else "border:1px solid orange")
        finally:
            table.blockSignals(False)
        highlight()
    table.itemChanged.connect(toggle)
    table.itemSelectionChanged.connect(highlight)
    return table,sync
