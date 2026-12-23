"""FreeCAD PDF preferences and a compact destination task."""
from dataclasses import asdict, replace
from pathlib import Path
from html import escape
import json
from time import perf_counter
from traceback import format_exc

from freecad.bendseq.icon_theme import set_action_icon
from freecad.bendseq.core.kinematics2d.developer_debug_log import debug_event

from freecad.bendseq.ui.native_preferences import NativePreferences
from freecad.bendseq.ui.localization import tr, tr_message
from freecad.bendseq.ui.pdf_export_options import PdfOptions, LAYERS
from .pdf_appearance import PDF_STYLE, DEFAULT_TEXT, DEFAULT_ACCENT, valid_ink, css_for, html_for, font_pixels


def pdf_options(prefs):
    try:
        current = (prefs.value("pdf/options_v6", "", type=str)
                   or prefs.value("pdf/options_v5", "", type=str))
        previous = prefs.value("pdf/options_v4", "", type=str)
        stored = (current or previous or prefs.value("pdf/options_v3", "", type=str)
                  or prefs.value("pdf/options_v2", "", type=str))
        saved = (PdfOptions.from_saved(json.loads(stored)) if stored else
                 PdfOptions(positions_per_page=max(1,min(10,prefs.value("pdf/positions_per_page",3,type=int))),
                            large_first=prefs.value("pdf/large_first",False,type=bool)))
        # Move the old single-card default to paired sheets. A deliberate
        # choice of one in the new settings must survive subsequent launches.
        if not current and not previous and saved.positions_per_page == 1:
            saved = replace(saved, positions_per_page=2)
        # Migrate the ordinary portrait two-card preset to the denser default.
        # Keep explicit single-card, landscape and large-first layouts.
        if not current and previous and saved.positions_per_page == 2 and not saved.landscape and not saved.large_first:
            saved = replace(saved, positions_per_page=3)
    except (ValueError, TypeError, KeyError):
        saved = PdfOptions()
    return saved


def build_pdf_preferences():
    from ..commands.workspace_runtime import _qt
    core, gui, qt = _qt()
    prefs = NativePreferences(core)
    page = qt.QWidget()
    page.setWindowTitle("PDF")
    layout = qt.QVBoxLayout(page)
    from .preference_layout import check, group, note, row, scroll_page
    tabs = qt.QTabWidget()
    from .pressbrake_theme import style_tabs, layout_spacing, style_action, theme_surface
    layout_spacing(layout)
    style_tabs(tabs)
    tabs.setElideMode(core.Qt.ElideRight)
    layout.addWidget(tabs)

    def tab(key):
        title = tr(key)
        body, column = scroll_page(qt, title)
        short = {"pdf_scene_layers":"3D", "pdf_document_content":tr("pdf_tab_content")}.get(key,title)
        index = tabs.addTab(body, short)
        tabs.setTabToolTip(index, title)
        return column

    document = tab("pdf_document_content")
    _, sections = group(qt, document, "PDF")
    content = {}
    for key, label in (("flat_pattern", "pdf_content_flat_pattern"),
                       ("reference", "pdf_content_schedule"), ("cards", "bend_instructions")):
        content[key] = check(qt, label)
        sections.addRow(content[key])
    collision = check(qt, "pdf_layer_collision")
    sections.addRow(collision)
    grouped = check(qt, "pdf_group_collisions")
    sections.addRow(grouped)
    empty_notice = note(qt, "pdf_select_section")
    sections.addRow(empty_notice)
    _, details_form = group(qt, document, tr("information"))
    for key in ("folded_edge_length", "tool_details", "segment_text", "tool_layout"):
        content[key] = check(qt, "pdf_content_" + key)
        details_form.addRow(content[key])
    document.addStretch()

    appearance = tab("pdf_appearance")
    _, print_form = group(qt, appearance, tr("pdf_appearance"))
    text_scale = qt.QSpinBox()
    text_scale.setObjectName("pdf_text_scale")
    text_scale.setRange(85, 140)
    text_scale.setSingleStep(5)
    text_scale.setValue(100)
    text_scale.setSuffix(" %")
    row(qt, print_form, "pdf_text_scale", text_scale)
    font_family = qt.QComboBox()
    font_family.setObjectName("pdf_font_family")
    for key, family in (("pdf_font_sans","sans-serif"),("pdf_font_serif","serif"),("pdf_font_mono","monospace")):
        font_family.addItem(tr(key),family)
    row(qt, print_form, "pdf_font_family", font_family)
    def color_button(key, initial):
        button=style_action(qt.QPushButton())
        button.setObjectName(key)
        def set_color(value):
            button.setProperty("pdfInk",value)
            chip=gui.QPixmap(20,16)
            chip.fill(gui.QColor(value))
            button.setIcon(gui.QIcon(chip))
            button.setText(value.upper())
        def choose():
            chosen=qt.QColorDialog.getColor(gui.QColor(button.property("pdfInk")),page,tr(key))
            if not chosen.isValid():
                return
            value=chosen.name()
            if not valid_ink(value):
                qt.QMessageBox.warning(page,tr(key),tr("pdf_ink_contrast"))
                return
            set_color(value)
            update_preview()
        set_color(initial)
        button.clicked.connect(choose)
        row(qt, print_form, key, button)
        return button,set_color
    text_color,set_text_color=color_button("pdf_text_color",DEFAULT_TEXT)
    accent_color,set_accent_color=color_button("pdf_accent_color",DEFAULT_ACCENT)
    monochrome=check(qt,"pdf_monochrome")
    monochrome.setObjectName("pdf_monochrome")
    print_form.addRow(monochrome)
    print_form.addRow(note(qt,"pdf_appearance_hint"))
    _, preview_form = group(qt, appearance, tr("pdf_appearance_preview"))
    preview=qt.QTextBrowser()
    preview.setObjectName("pdf_print_preview")
    preview.setMinimumHeight(155)
    preview.setMaximumHeight(210)
    preview.setOpenLinks(False)
    preview.setStyleSheet("QTextBrowser { background: white; color: #192633; border: 1px solid #c8d3df; }")
    preview_form.addRow(preview)

    paper = appearance
    _, form = group(qt, paper, tr("page_layout") + " · A4")
    landscape = check(qt, "pdf_landscape")
    form.addRow(landscape)
    count = qt.QSpinBox()
    count.setRange(1, 10)
    count.setToolTip(tr("pdf_operations_per_page_hint"))
    row(qt, form, "operations_per_page", count)
    large = check(qt, "large_first_operation_remaining_operations_in_two_columns")
    form.addRow(large)
    _, pictures = group(qt, paper, tr("bend_instructions"))
    for key in ("before", "after", "bend_axis", "part_inset"):
        content[key] = check(qt, "pdf_content_" + key)
        pictures.addRow(content[key])
    right_view = qt.QComboBox()
    right_view.addItem("3D", "3d")
    right_view.addItem("2D — " + tr("cross_section"), "section")
    row(qt, pictures, "mode", right_view)
    fit = check(qt, "pdf_fit_machine")
    pictures.addRow(fit)
    paper.addStretch()

    scene = tab("pdf_scene_layers")
    _, layers = group(qt, scene, tr("pdf_visibility") + " / " + tr("pdf_transparency"))
    layers.addRow(note(qt, "pdf_transparency_hint"))
    checks, alpha = {}, {}
    for key in LAYERS:
        toggle = collision if key == "collision" else check(qt, "pdf_layer_" + key)
        spin = qt.QSpinBox()
        spin.setRange(0, 100)
        spin.setSuffix(" %")
        spin.setAccessibleName(tr("pdf_layer_" + key) + " · " + tr("pdf_transparency"))
        spin.setToolTip(tr("pdf_transparency_hint"))
        checks[key], alpha[key] = toggle, spin
        layers.addRow(note(qt, "pdf_layer_collision") if key == "collision" else toggle, spin)
    _, highlights = group(qt, scene, tr("segments"))
    punch_segments = check(qt, "pdf_punch_segments")
    die_segments = check(qt, "pdf_die_segments")
    highlights.addRow(punch_segments)
    highlights.addRow(die_segments)
    scene.addStretch()
    reset = style_action(qt.QPushButton(tr("reset") + " · PDF"))
    set_action_icon(reset, "btn_pdf_reset.svg")
    layout.addWidget(reset, 0, core.Qt.AlignLeft)

    def values():
        return PdfOptions(visible={k:w.isChecked() for k,w in checks.items()},
            transparency={k:w.value() for k,w in alpha.items()},
            content={**{k:w.isChecked() for k,w in content.items()}, "gauge_text": True},
            positions_per_page=count.value(),large_first=large.isChecked(),
            punch_segments=punch_segments.isChecked(),die_segments=die_segments.isChecked(),
            fit_machine=fit.isChecked(),landscape=landscape.isChecked(),group_collisions=grouped.isChecked(),
            right_view=right_view.currentData(),text_scale=text_scale.value(),
            font_family=font_family.currentData(),text_color=text_color.property("pdfInk"),
            accent_color=accent_color.property("pdfInk"),monochrome=monochrome.isChecked())

    def update_preview(*_):
        options=values()
        text_color.setEnabled(not options.monochrome)
        accent_color.setEnabled(not options.monochrome)
        doc=preview.document()
        font=gui.QFont(options.font_family)
        font.setPixelSize(font_pixels(13,options))
        doc.setDefaultFont(font)
        doc.setDefaultStyleSheet(css_for(PDF_STYLE,options))
        sample=(f'<h2>{escape(tr("bend_instructions"))} · B01</h2>'
                f'<p><b style="font-size:15px;color:#105fb7">S = 20.00 {escape(tr("unit_mm"))}</b> · '
                f'<b style="font-size:15px">L = 21.35 {escape(tr("unit_mm"))}</b></p>'
                f'<p>{escape(tr("pdf_stop_distance"))} · {escape(tr("pdf_outside"))}</p>'
                f'<table width="100%" bgcolor="#fff2d6" cellpadding="3"><tr><td style="color:#804500">'
                f'<b>{escape(tr("pdf_contact_unconfirmed"))}</b></td></tr></table>')
        preview.setHtml(html_for(sample,options))

    def load(options):
        text_scale.setValue(options.text_scale)
        font_family.setCurrentIndex(font_family.findData(options.font_family))
        set_text_color(options.text_color)
        set_accent_color(options.accent_color)
        monochrome.setChecked(options.monochrome)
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
        update_preview()

    def update_controls(*_):
        options = values()
        cards = content["cards"].isChecked()
        table = content["reference"].isChecked()
        images = cards and (content["before"].isChecked() or content["after"].isChecked())
        evidence = options.shows("collision")
        empty_notice.setVisible(not options.has_content())
        grouped.setEnabled(evidence)
        count.setEnabled(cards)
        large.setEnabled(cards and count.value() > 1)
        for key in ("before", "after"):
            content[key].setEnabled(cards)
        content["tool_layout"].setEnabled(cards)
        content["tool_details"].setEnabled(table or cards)
        content["segment_text"].setEnabled(table or (cards and content["tool_details"].isChecked()))
        content["bend_axis"].setEnabled(images or evidence)
        content["part_inset"].setEnabled(images or evidence)
        right_view.setEnabled((images or evidence) and content["part_inset"].isChecked())
        fit.setEnabled(images or evidence)
        for key, toggle in checks.items():
            applicable = images or evidence or (table and key in ("punch", "die"))
            if key != "collision":
                toggle.setEnabled(applicable)
            alpha[key].setEnabled((applicable or key == "collision") and toggle.isChecked())
        for key, toggle in (("punch", punch_segments), ("die", die_segments)):
            toggle.setEnabled((images or evidence) and options.shows(key))

    def reset_pdf():
        load(PdfOptions())
        update_controls()

    reset.clicked.connect(reset_pdf)
    count.valueChanged.connect(update_controls)
    for spin in alpha.values():
        spin.valueChanged.connect(update_controls)
    for w in (*checks.values(), *content.values()):
        w.toggled.connect(update_controls)

    def right_view_selected(*_):
        if right_view.currentData() == "section":
            content["part_inset"].setChecked(True)
        update_controls()
    # activated is user-driven: loading stored options must not override them.
    right_view.activated.connect(right_view_selected)
    text_scale.valueChanged.connect(update_preview)
    font_family.currentIndexChanged.connect(update_preview)
    monochrome.toggled.connect(update_preview)

    def load_settings():
        load(pdf_options(prefs))
        update_controls()

    def save_settings():
        options = values()
        if not options.has_content():
            tabs.setCurrentIndex(0)
            qt.QMessageBox.warning(page, "PDF", tr("pdf_select_section"))
            load_settings()
            return
        prefs.setValue("pdf/options_v6", json.dumps(asdict(options)))

    theme_surface(page)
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
    destination_row = qt.QHBoxLayout()
    destination_row.addWidget(path, 1)
    browse = qt.QPushButton(tr("pdf_choose_file"))
    set_action_icon(browse, "btn_pdf_choose_file.svg")
    destination_row.addWidget(browse)
    layout.addLayout(destination_row)
    def choose():
        filename,_ = qt.QFileDialog.getSaveFileName(workspace,tr("save_bend_instructions_as_pdf"),path.text(),"PDF (*.pdf)")
        if filename:
            path.setText(filename)
    browse.clicked.connect(choose)
    from .pressbrake_theme import style_action
    export = style_action(qt.QPushButton(tr("pdf_generate")), primary=True)
    set_action_icon(export, "btn_pdf_generate.svg")
    layout.addWidget(export)
    feedback = qt.QLabel()
    feedback.setWordWrap(True)
    layout.addWidget(feedback)

    def save(*_):
        if workspace.session is None or workspace._task_progress_busy or workspace.timer.isActive():
            feedback.setText(tr("mesh_load_a_part_and_stop_the_simulation"))
            return
        from .program_window import review_draft
        if review_draft(workspace):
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
