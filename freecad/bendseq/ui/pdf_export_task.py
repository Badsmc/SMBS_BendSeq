"""FreeCAD PDF preferences and a compact destination task."""
from dataclasses import asdict
from pathlib import Path
import json
from time import perf_counter
from traceback import format_exc

from freecad.bendseq.icon_theme import set_action_icon
from freecad.bendseq.core.kinematics2d.developer_debug_log import debug_event

from freecad.bendseq.ui.native_preferences import NativePreferences
from freecad.bendseq.ui.localization import tr, tr_message
from freecad.bendseq.ui.pdf_export_options import PdfOptions, LAYERS, CONTENT, SECTIONS


def pdf_options(prefs):
    try:
        current = prefs.value("pdf/options_v3","",type=str)
        stored = current or prefs.value("pdf/options_v2","",type=str)
        saved = (PdfOptions.from_saved(json.loads(stored)) if stored else
                 PdfOptions(positions_per_page=max(1,min(10,prefs.value("pdf/positions_per_page",1,type=int))),
                            large_first=prefs.value("pdf/large_first",False,type=bool)))
    except (ValueError, TypeError, KeyError):
        saved = PdfOptions()
    return saved


def build_pdf_preferences():
    from ..commands.workspace_runtime import _qt
    core, _, qt = _qt()
    prefs = NativePreferences(core)
    page = qt.QWidget()
    page.setWindowTitle("PDF")
    layout = qt.QVBoxLayout(page)
    sections = qt.QGroupBox(tr("pdf_document_content"))
    modes = qt.QVBoxLayout(sections)
    labels = {
        "flat_pattern": tr("pdf_content_flat_pattern"),
        "reference": tr("pdf_content_schedule") + " · " + tr("backgauge") + " / " + tr("punch") + " / " + tr("die"),
        "cards": tr("bend_instructions") + " · " + tr("pdf_content_before") + " / " + tr("pdf_content_after"),
    }
    content = {}
    for key in SECTIONS:
        content[key] = qt.QCheckBox(labels[key].replace(" · ", "\n"))
        modes.addWidget(content[key])
    collision = qt.QCheckBox(tr("pdf_layer_collision"))
    modes.addWidget(collision)
    tabs = qt.QTabWidget()
    layout.addWidget(tabs)
    tabs.addTab(sections, "PDF")
    page_box = qt.QWidget()
    form = qt.QFormLayout(page_box)
    form.setRowWrapPolicy(qt.QFormLayout.WrapLongRows)
    count = qt.QSpinBox()
    count.setRange(1,10)
    large = qt.QCheckBox(tr("large_first_operation_remaining_operations_in_two_columns"))
    landscape = qt.QCheckBox(tr("pdf_landscape"))
    fit = qt.QCheckBox(tr("pdf_fit_machine"))
    for widget in (large, fit):
        words = widget.text().split()
        if len(widget.text()) > 34 and len(words) > 1:
            mid = len(words)//2
            widget.setText(" ".join(words[:mid]) + "\n" + " ".join(words[mid:]))
    form.addRow(tr("operations_per_page"),count)
    for widget in (large,landscape,fit):
        form.addRow(widget)
    right_view = qt.QComboBox()
    right_view.addItem("3D", "3d")
    right_view.addItem("2D — " + tr("cross_section"), "section")
    form.addRow(tr("pdf_content_part_inset"), right_view)
    tabs.addTab(page_box, "A4")
    layers_box = qt.QWidget()
    layers = qt.QGridLayout(layers_box)
    layers.addWidget(qt.QLabel(tr("pdf_visibility")),0,0)
    layers.addWidget(qt.QLabel(tr("pdf_transparency")),0,1)
    checks, alpha = {}, {}
    for i,key in enumerate(LAYERS,1):
        check = collision if key == "collision" else qt.QCheckBox(tr("pdf_layer_"+key))
        spin = qt.QSpinBox()
        spin.setRange(0,100)
        spin.setSuffix(" %")
        spin.setToolTip(tr("pdf_transparency_hint"))
        check.toggled.connect(spin.setEnabled)
        checks[key],alpha[key] = check,spin
        layers.addWidget(qt.QLabel(check.text()) if key == "collision" else check,i,0)
        layers.addWidget(spin,i,1)
    punch_segments = qt.QCheckBox(tr("pdf_punch_segments"))
    die_segments = qt.QCheckBox(tr("pdf_die_segments"))
    layers.addWidget(punch_segments,len(LAYERS)+1,0,1,2)
    layers.addWidget(die_segments,len(LAYERS)+2,0,1,2)
    tabs.addTab(layers_box, "3D")
    grouped = qt.QCheckBox(tr("pdf_group_collisions"))
    layers.addWidget(grouped, len(LAYERS)+3, 0, 1, 2)
    content_box = qt.QWidget()
    content_layout = qt.QVBoxLayout(content_box)
    for key in CONTENT:
        if key in SECTIONS or key == "gauge_text":
            continue
        check = qt.QCheckBox(tr("pdf_content_"+key))
        content[key] = check
        content_layout.addWidget(check)
    tabs.addTab(content_box, tr("information"))
    reset = qt.QPushButton(tr("reset"))
    set_action_icon(reset, "btn_pdf_reset.svg")
    layout.addWidget(reset)
    def values():
        return PdfOptions(visible={k:w.isChecked() for k,w in checks.items()},
            transparency={k:w.value() for k,w in alpha.items()},
            content={**{k:w.isChecked() for k,w in content.items()}, "gauge_text": True},
            positions_per_page=count.value(),large_first=large.isChecked(),
            punch_segments=punch_segments.isChecked(),die_segments=die_segments.isChecked(),
            fit_machine=fit.isChecked(),landscape=landscape.isChecked(),group_collisions=grouped.isChecked(),
            right_view=right_view.currentData())

    def load(options):
        right_view.setCurrentIndex(right_view.findData(options.right_view))
        count.setValue(options.positions_per_page)
        large.setChecked(options.large_first)
        landscape.setChecked(options.landscape)
        grouped.setChecked(options.group_collisions)
        fit.setChecked(options.fit_machine)
        punch_segments.setChecked(options.punch_segments)
        die_segments.setChecked(options.die_segments)
        for k,w in checks.items():
            w.setChecked(options.visible[k])
            alpha[k].setValue(options.transparency[k])
            alpha[k].setEnabled(w.isChecked())
        for k,w in content.items():
            w.setChecked(options.content[k])

    def update_controls(*_):
        grouped.setEnabled(collision.isChecked())
        for k in ("punch","die"):
            (punch_segments if k=="punch" else die_segments).setEnabled(checks[k].isChecked())
        cards = content["cards"].isChecked()
        for widget in (count, large, content["before"], content["after"]):
            widget.setEnabled(cards)
        details = cards or content["reference"].isChecked()
        content["tool_details"].setEnabled(details)
        content["calculated_flange"].setEnabled(content["reference"].isChecked())
        content["segment_text"].setEnabled(content["reference"].isChecked() or
                                           (cards and content["tool_details"].isChecked()))
        content["part_inset"].setEnabled(checks["part"].isChecked() or right_view.currentData()=="section")

    reset.clicked.connect(lambda: (load(PdfOptions()),update_controls()))
    for w in (*checks.values(), *content.values()):
        w.toggled.connect(update_controls)
    def right_view_selected(*_):
        if right_view.currentData() == "section":
            content["part_inset"].setChecked(True)
        update_controls()
    # activated is user-driven: loading stored options must not override them.
    right_view.activated.connect(right_view_selected)

    def load_settings():
        load(pdf_options(prefs))
        update_controls()

    def save_settings():
        options = values()
        if not options.has_content():
            qt.QMessageBox.warning(page, "PDF", tr("pdf_select_section"))
            load_settings()
            return
        prefs.setValue("pdf/options_v3", json.dumps(asdict(options)))

    return page, load_settings, save_settings


def show_pdf_export_task(workspace, embed):
    from freecad.bendseq.commands.pressbrake_2d import _qt
    from freecad.bendseq.ui.bend_instructions_pdf import export_bend_instructions_pdf, suggested_pdf_path
    from freecad.bendseq.ui.bend_information import bend_rows
    core, gui, qt = _qt()
    prefs = NativePreferences(core)
    dialog = qt.QDialog(workspace)
    layout = qt.QVBoxLayout(dialog)
    path = qt.QLineEdit(suggested_pdf_path(workspace))
    if not Path(path.text()).is_absolute():
        path.setText(str(Path.home() / path.text()))
    path.setAccessibleName(tr("pdf_output_path"))
    layout.addWidget(qt.QLabel(tr("pdf_output_path")))
    layout.addWidget(path)
    browse = qt.QPushButton(tr("pdf_choose_file"))
    set_action_icon(browse, "btn_pdf_choose_file.svg")
    layout.addWidget(browse)
    def choose():
        filename,_ = qt.QFileDialog.getSaveFileName(workspace,tr("save_bend_instructions_as_pdf"),path.text(),"PDF (*.pdf)")
        if filename:
            path.setText(filename)
    browse.clicked.connect(choose)
    export = qt.QPushButton(tr("pdf_generate"))
    set_action_icon(export, "btn_pdf_generate.svg")
    layout.addWidget(export)
    feedback = qt.QLabel()
    feedback.setWordWrap(True)
    layout.addWidget(feedback)

    def save(*_):
        if workspace.session is None or workspace._task_progress_busy or workspace.timer.isActive():
            feedback.setText(tr("mesh_load_a_part_and_stop_the_simulation"))
            return
        if not workspace._apply_typed_manual_order():
            return
        options = pdf_options(prefs)
        target = path.text().strip()
        if not target:
            feedback.setText(tr("pdf_output_path"))
            return
        destination = Path(target).expanduser()
        if destination.suffix.lower() != ".pdf":
            destination = destination.with_suffix(".pdf")
        if not destination.parent.is_dir():
            feedback.setText(tr("pdf_folder_missing"))
            return
        if destination.exists():
            # Keep overwrite confirmation within Tasks, no modal dialogs.
            if getattr(dialog,"_confirmed_path",None) != str(destination):
                dialog._confirmed_path = str(destination)
                feedback.setText(tr("pdf_confirm_overwrite"))
                debug_event("PDF_EXPORT_OVERWRITE_CONFIRMATION", path=str(destination))
                return
        dialog._confirmed_path = None
        export.setEnabled(False)
        started = perf_counter()
        debug_event("PDF_EXPORT_STARTED", path=str(destination),
                    document=getattr(workspace, "_smbs_document_name", None),
                    options=asdict(options))
        try:
            export_bend_instructions_pdf(workspace,str(destination),core,gui,
                                         bend_rows(workspace, include_gauge=False), options=options)
            size = destination.stat().st_size
            if not size:
                raise OSError(tr("pdf_empty"))
            with destination.open("rb") as stream:
                if stream.read(5) != b"%PDF-":
                    raise OSError(tr("pdf_bad_header"))
        except Exception as exc:
            debug_event("PDF_EXPORT_FAILED", path=str(destination),
                        elapsed_seconds=perf_counter()-started,
                        error=str(exc), traceback=format_exc())
            feedback.setText(tr_message(exc))
            workspace.status.setText(tr_message(exc))
        else:
            debug_event("PDF_EXPORT_COMPLETED", path=str(destination),
                        elapsed_seconds=perf_counter()-started, size_bytes=size)
            feedback.setText(tr("bend_instructions_saved_as_pdf")+" · "+str(destination))
            workspace.status.setText(tr("bend_instructions_saved_as_pdf"))
        finally:
            export.setEnabled(True)

    def changed(*_):
        dialog._confirmed_path = None
    path.textChanged.connect(changed)
    export.clicked.connect(save)
    embed(workspace, dialog, tr("save_bend_instructions_as_pdf"), "pdf_export")
