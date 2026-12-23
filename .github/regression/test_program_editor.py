"""Form edits and operator-side coordinates use the same portable records as playback."""
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import patch

from freecad.bendseq.bcode import Operation, Piece, Program, Station, dumps, loads
from freecad.bendseq.bcode.editing import decimal, move, update
from freecad.bendseq.bcode.placement import centered
from freecad.bendseq.core.geometry_backend.io.clamp_validator import ClampConfig


class ProgramEdit(TestCase):
    def setUp(self):
        self.steps = (Operation("B01.1","B01",25.,"PREBEND",axes={"X":12.5,"R":0}),
                      Operation("B02","B02",-45.,collision="OK",gauge_sample={"X":13.4}),
                      Operation("B01.2","B01",90.,"FINISH"))
        self.plan = Program(self.steps)
        self.cfg = ClampConfig.from_defaults((-300,-100,100,300))
        self.layout = Station("A",0.,self.cfg.centres_mm,(
            Piece("punch","P1",0.,100.,True,"right",10.,5.,35.),
            Piece("punch","P1",0.,100.,True,"left",10.,5.,35.),
            Piece("die","D",0.,500.)))

    def test_numeric_fields_and_stale_results(self):
        value = decimal("32,5123456789","angle")
        edited = update(self.plan,0,{"angle":value},{},"Steel","OFFLINE")
        self.assertEqual(value,32.5123456789)
        self.assertEqual(edited.operations[0].axes,self.steps[0].axes)
        self.assertEqual(edited.operations[1].collision,"UNCHECKED")
        self.assertFalse(edited.operations[1].gauge_sample)
        self.assertEqual(loads(dumps(edited)),edited)
        for text in ("nan","infinity","01,2.3"):
            with self.assertRaises(ValueError):
                decimal(text,"X")

    def test_invalid_operation_cannot_replace_draft(self):
        for fields in ({"angle":91.},{"axes":{"X":12.}},{"axes":{"R":1.}},
                       {"axes":{"SPEED":-1}},{"punch":"P"}):
            with self.assertRaises(ValueError):
                update(self.plan,0,fields,{},"","OFFLINE")
        self.assertEqual(self.plan.operations,self.steps)

    def test_move_retains_ids_and_protects_prebend(self):
        changed = move(self.plan,0,1)
        self.assertEqual([o.id for o in changed.operations],["B02","B01.1","B01.2"])
        with self.assertRaises(ValueError):
            move(changed,1,1)

    def test_station_hands_and_detaching(self):
        layout = centered(self.layout,self.cfg,900.)
        self.assertEqual([p.side for p in layout.row("punch")],["left","right"])
        edited = update(self.plan,1,{"station":"A"},{"A":layout},"","OFFLINE")
        self.assertEqual(edited.stations,(layout,))
        op = edited.operations[1]
        self.assertTrue(op.pinned and op.reverse and not op.virtual)
        self.assertEqual((op.punch,op.die),("P1","D"))
        changed = update(edited,1,{"station":"","virtual":True,"length":170.},{"A":layout},"","OFFLINE")
        self.assertFalse(changed.stations)
        self.assertEqual(changed.operations[1].length,170.)

    def test_new_profile_discards_only_its_obsolete_stock(self):
        op = replace(self.steps[0],punch="P",die="D",segments={"punch_layout":{"segments":[]}})
        program = replace(self.plan,operations=(op,*self.steps[1:]))
        self.assertEqual(update(program,0,{"rotate":180},{},"","OFFLINE").operations[0].segments,op.segments)
        self.assertFalse(update(program,0,{"punch":"P2"},{},"","OFFLINE").operations[0].segments)

    def test_detached_window_keeps_single_draft_and_operator_view(self):
        try:
            import FreeCAD
            import FreeCADGui
        except ImportError:
            self.skipTest("FreeCAD GUI")
        from freecad.bendseq.commands.workspace_runtime import _qt
        from freecad.bendseq.ui.program_tabs import install_pages
        from freecad.bendseq.ui.program_window import open_program, hide_editors
        from freecad.bendseq.ui.station_view import create_view
        C,G,W = _qt()
        app = W.QApplication.instance() or W.QApplication([])
        panel = W.QWidget()
        self.addCleanup(panel.deleteLater)
        panel._program_root = W.QVBoxLayout(panel)
        panel._sequence_strip = W.QWidget()
        panel._program_root.addWidget(panel._sequence_strip)
        tabs = panel._viewer_tabs = W.QTabWidget()
        panel._program_root.addWidget(tabs)
        panel._flat_view = W.QWidget()
        tabs.addTab(panel._flat_view,"Flat")
        panel.session = NS(part_label="Test",controller=NS(active_index=0,operation_steps=self.steps))
        panel._program_pages = install_pages(panel,tabs,C,G,W)
        hide_editors(panel)
        panel._task_progress_busy = panel.playing = panel._manual_selection_enabled = False
        panel.tool_library = NS(list_tools=lambda:[])
        panel.backgauge_model = None
        panel._fast_advisory_orientation_keys = set()
        panel._virtual_clamps = lambda:self.cfg
        panel._operation_tools = panel._effective_operation_orientation_map = lambda:{}
        with patch("freecad.bendseq.ui.program_editor.generate",return_value=self.plan):
            open_program(panel,C,G,W)
            win = panel._program_window
            self.assertTrue(win.isWindow())
            page = panel._program_pages[1]
            tabs.setCurrentWidget(page)
            angle = page.findChild(W.QLineEdit,"BCode_angle")
            angle.setText("35,25")
            rows = page.findChild(W.QListWidget,"BCode_operations")
            rows.setCurrentRow(1)
            toggle = page.findChild(W.QPushButton,"BCode_switch")
            # File operations sit together; committing and playing are still
            # explicit buttons. Native form/text toggle stays unchanged.
            from freecad.bendseq.ui.localization import tr
            file = next(b for b in page.findChildren(W.QPushButton)
                        if b.text() == tr("file"))
            self.assertEqual([a.text() for a in file.menu().actions()],
                             [tr("import"), tr("save")+" .bcode", tr("save")+" .json"])
            self.assertTrue(any(b.text() == tr("save_to_fcstd")
                                for b in page.findChildren(W.QPushButton)))
            toggle.click()
            text = page.findChild(W.QPlainTextEdit)
            self.assertEqual(loads(text.toPlainText()).operations[0].angle,35.25)
            text.setPlainText(text.toPlainText().replace("ANGLE 35.25","ANGLE 40.1"))
            toggle.click()
            rows.setCurrentRow(0)
            self.assertEqual(angle.text(),"40.1")
            win.close()
            self.assertEqual(tabs.count(),1)
            open_program(panel,C,G,W)
            self.assertIs(panel._program_window,win)
            self.assertEqual(angle.text(),"40.1")
            win.close()
        view = create_view(C,G,W,lambda *_:None,lambda *_:None)
        view.render_layout(self.layout,900.,self.cfg)
        self.assertLess(view.mapFromScene(100.,0.).x(),view.mapFromScene(-100.,0.).x())
        self.assertEqual(view.layout_data("A"),self.layout)
        view.deleteLater()
