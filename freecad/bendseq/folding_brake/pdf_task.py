"""Folding PDF destination and explicit generation in the shared native Tasks."""
from pathlib import Path
from time import monotonic

from ..ui.localization import tr, tr_message
from ..ui.native_preferences import NativePreferences
from ..ui.pdf_export_task import pdf_options
from ..ui.pressbrake_theme import style_action
from ..icon_theme import set_action_icon

KEY = "folding_pdf_export"


def show_folding_pdf_task(mode):
    from ..commands.workspace_windows import activate_task_dialog, embed_task_dialog
    from ..ui.bend_instructions_pdf import suggested_pdf_path

    panel = mode.panel
    if panel.session is None or panel._task_progress_busy:
        return
    if activate_task_dialog(panel, KEY):
        return
    qt, core, gui = mode.qt, mode.core, mode.gui
    prefs = NativePreferences(core)
    dialog = qt.QDialog(panel)
    layout = qt.QVBoxLayout(dialog)
    suggested = Path(suggested_pdf_path(panel))
    suggested = suggested.with_name(suggested.stem + " - folding.pdf")
    if not suggested.is_absolute():
        suggested = Path.home() / suggested
    path = qt.QLineEdit(str(suggested))
    path.setObjectName("SMBS_FoldingPdfPath")
    path.setAccessibleName(tr("pdf_output_path"))
    layout.addWidget(qt.QLabel(tr("pdf_output_path")))
    row = qt.QHBoxLayout()
    row.addWidget(path, 1)
    browse = qt.QPushButton(tr("pdf_choose_file"))
    browse.setObjectName("SMBS_FoldingPdfChoose")
    set_action_icon(browse, "btn_pdf_choose_file.svg")
    row.addWidget(browse)
    layout.addLayout(row)

    generate = style_action(qt.QPushButton(tr("pdf_generate")), primary=True)
    generate.setObjectName("SMBS_FoldingPdfGenerate")
    set_action_icon(generate, "btn_pdf_generate.svg")
    layout.addWidget(generate)
    feedback = qt.QLabel()
    feedback.setObjectName("SMBS_FoldingPdfFeedback")
    feedback.setWordWrap(True)
    layout.addWidget(feedback)
    dialog._confirmed_path = None

    def choose():
        filename, _ = qt.QFileDialog.getSaveFileName(
            panel, tr("save_bend_instructions_as_pdf"), path.text(), "PDF (*.pdf)")
        if filename:
            path.setText(filename)

    def save():
        # Never use a removed mode or a replaced source part.
        if (getattr(panel, "_folding_mode", None) is not mode or panel.session is not mode.session
                or panel._task_progress_busy or mode.busy or panel.timer.isActive()):
            feedback.setText(tr("mesh_load_a_part_and_stop_the_simulation"))
            return
        from ..ui.program_window import review_draft
        if review_draft(panel) or not panel._apply_typed_manual_order():
            return
        if panel._manual_selection_enabled:
            feedback.setText(tr("auto_tooling_order"))
            return
        target = path.text().strip()
        if not target:
            feedback.setText(tr("pdf_output_path"))
            return
        destination = Path(target).expanduser().absolute()
        if destination.suffix.lower() != ".pdf":
            destination = destination.with_suffix(".pdf")
        if not destination.parent.is_dir():
            feedback.setText(tr("pdf_folder_missing"))
            return
        if destination.exists() and dialog._confirmed_path != str(destination):
            dialog._confirmed_path = str(destination)
            feedback.setText(tr("pdf_confirm_overwrite"))
            return
        dialog._confirmed_path = None
        options = pdf_options(prefs)
        if not options.has_content():
            feedback.setText(tr("pdf_select_section"))
            return
        generate.setEnabled(False)
        browse.setEnabled(False)
        started = monotonic()
        try:
            from ..commands.collision_identity import verify_source
            from .report import export
            from .diagnostics import enabled
            verify_source(panel)
            mode.sync_steps()
            if enabled():
                mode.diagnostic("PDF_STARTED", file=str(destination), operations=len(mode.steps))
            export(str(destination), mode.session, mode.steps, mode.profile, mode.name,
                   mode.layouts, mode.reports, options, core, gui,
                   pending=getattr(mode,"pending",{}), preview_layouts=getattr(mode,"checked_layouts",{}))
            with destination.open("rb") as stream:
                if stream.read(5) != b"%PDF-":
                    raise OSError(tr("pdf_bad_header"))
            if enabled():
                mode.diagnostic("PDF_EXPORTED", file=str(destination), elapsed_s=monotonic()-started)
        except Exception as exc:
            mode.fail(exc)
            feedback.setText(tr_message(exc))
        else:
            feedback.setText(tr("bend_instructions_saved_as_pdf") + " · " + str(destination))
            panel.status.setText(tr("bend_instructions_saved_as_pdf"))
        finally:
            generate.setEnabled(True)
            browse.setEnabled(True)

    def changed(*_):
        dialog._confirmed_path = None
        feedback.clear()

    browse.clicked.connect(choose)
    path.textChanged.connect(changed)
    generate.clicked.connect(save)
    embed_task_dialog(panel, dialog, tr("save_bend_instructions_as_pdf"), KEY)
