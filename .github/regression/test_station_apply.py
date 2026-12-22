"""New station drafts must fit real clamp rows before assignment."""
from collections import Counter
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch

from freecad.bendseq.bcode import Piece, Station
from freecad.bendseq.bcode.placement import centered
from freecad.bendseq.core.geometry_backend.io.clamp_validator import ClampConfig
from freecad.bendseq.core.kinematics2d.tooling_25d import ToolingSetup2D
from freecad.bendseq.ui import station_assignment as assignment


class NewStation(TestCase):
    def setUp(self):
        cfg = replace(ClampConfig.from_defaults(), clamp_count=10, repositionable=False)
        self.machine = cfg, 1965.
        pieces = (Piece("punch","P",0.,100.,False,"left",10.,8.,40.),
                  Piece("punch","P",100.,100.,False,"right",10.,8.,40.),
                  Piece("die","V12",0.,835.))
        self.raw = Station("S01",0.,cfg.centres_mm,pieces)
        self.layout = centered(self.raw,*self.machine)
        profiles = {replace(p,x=0.):NS(tool_id=p.tool,source_file=p.tool+".FCStd",
                                         punch_reversed=False) for p in pieces}
        self.stock = profiles, Counter(profiles.keys())
        self.steps = [NS(operation_id=op,bend_id=op[:3]) for op in ("B01.1","B01.2","B02")]
        bends = {op:NS(axis_xyz=((0,0,0),(length,0,0))) for op,length in (("B01",205.),("B02",204.6))}
        self.panel = NS(session=NS(controller=NS(operation_steps=self.steps,active_index=0,
                                                 active_operation_id="B01.1"),
                                   fold_state=NS(bends=bends)),
                        tooling_setup=ToolingSetup2D(), tool_library=None,
                        _task_progress_busy=False,playing=False,_manual_selection_enabled=False,
                        _set_operation_setups=Mock(),_operation_tools=lambda:{})
        for name,value in (("machine",self.machine),("stock",self.stock),("verified_fixed_tool_spans",None)):
            context = patch.object(assignment,name,return_value=value)
            context.start()
            self.addCleanup(context.stop)
        limits = patch("freecad.bendseq.ui.mesh_preferences.shortfall_limits",return_value=(7.5,0.))
        limits.start()
        self.addCleanup(limits.stop)

    def test_pair_and_die_travel_together(self):
        self.assertEqual(self.layout.origin,-50.)
        self.assertEqual([p.x for p in self.layout.pieces],[-100.,0.,-50.])
        updates = assignment.assign(self.panel,self.steps,self.layout)
        self.panel._set_operation_setups.assert_called_once_with(updates)
        self.assertEqual(updates["B01.1"].station_layout.shortfall,(2.5,0.))
        self.assertAlmostEqual(updates["B02"].station_layout.shortfall[0],2.3)
        self.assertEqual(updates["B01.2"].station_xm_mm,-50.)

    def test_explicit_spacing_is_local_to_station(self):
        cfg, width = self.machine
        def moved(x):
            return replace(self.layout, clamps=cfg.centres_mm[:5]+(x,)+cfg.centres_mm[6:])
        for x in (60.74460839954622, 50.):
            layout = moved(x)
            bound = assignment.assign(self.panel,self.steps,layout)["B01.1"].station_layout
            self.assertEqual(bound.config.centres_mm,layout.clamps)
            self.assertEqual(bound.config.gap_between_mm,0.)
            self.assertEqual(cfg.gap_between_mm,50.)
        with self.assertRaisesRegex(ValueError,"CLAMPS"):
            assignment.assign(self.panel,self.steps,moved(49.))

    def test_invalid_last_operation_does_not_change_any_row(self):
        self.panel.session.fold_state.bends["B02"].axis_xyz = ((0,0,0),(220,0,0))
        with self.assertRaisesRegex(ValueError,"B02"):
            assignment.assign(self.panel,self.steps,self.layout)
        self.panel._set_operation_setups.assert_not_called()

    def test_manual_origin_preserved_and_joint_in_gap_blocked(self):
        layout = centered(self.raw,*self.machine,fixed_origin=True)
        self.assertEqual(layout.origin,0.)
        with self.assertRaisesRegex(ValueError,"CLAMPS"):
            assignment.assign(self.panel,self.steps,layout)
        self.panel._set_operation_setups.assert_not_called()

    def test_reorder_tracks_pass_not_row(self):
        timeline = tuple(self.steps)
        targets = NS(row=lambda item:item, selectedItems=lambda:[0])
        self.steps.reverse()
        self.assertEqual(assignment.selected_steps(self.panel,timeline,targets),[timeline[0]])
        self.steps.pop()
        with self.assertRaises(ValueError):
            assignment.selected_steps(self.panel,timeline,targets)

    def test_add_from_blank_and_close_with_selection(self):
        try:
            import FreeCAD
            import FreeCADGui
        except ImportError:
            self.skipTest("FreeCAD GUI")
        from freecad.bendseq.commands.workspace_runtime import _qt
        from freecad.bendseq.ui.program_tabs import install_pages
        from freecad.bendseq.ui.localization import tr
        C,G,W = _qt()
        app = W.QApplication.instance() or W.QApplication([])
        tabs = W.QTabWidget()
        tabs.addTab(W.QWidget(),"Sequence")
        page,_ = install_pages(self.panel,tabs,C,G,W)
        with patch("freecad.bendseq.bcode.stations.machine",return_value=self.machine), \
             patch("freecad.bendseq.bcode.stations.stock",return_value=self.stock), \
             patch("sys.excepthook") as hook:
            tabs.setCurrentWidget(page)
            catalog = next(b for b in page.findChildren(W.QComboBox) if b.count()==3)
            add = next(b for b in page.findChildren(W.QPushButton) if b.text()==tr("add"))
            for index in range(3):
                catalog.setCurrentIndex(index)
                add.click()
            page.findChild(W.QListWidget).selectAll()
            page.findChild(W.QPushButton,"SMBS_ApplyStation").click()
            self.panel._set_operation_setups.assert_called_once()
            updates = self.panel._set_operation_setups.call_args.args[0]
            self.assertEqual(updates["B02"].station_layout.layout,self.layout)
            page.findChild(W.QGraphicsView).blocks[0].setSelected(True)
            tabs.deleteLater()
            C.QCoreApplication.sendPostedEvents(None,C.QEvent.DeferredDelete)
            hook.assert_not_called()

    def test_dragged_horn_pair_and_explicit_recenter(self):
        from freecad.bendseq.bcode.placement import punch_origin
        from freecad.bendseq.bcode.stations import _supports
        pair = tuple(replace(p,x=x) for p,x in zip(self.raw.pieces,
                    (48.743372800523275,148.74337280052328,-50.)))
        draft = replace(self.raw,origin=-50.,pieces=pair)
        with self.assertRaises(ValueError):
            draft.active("punch")
        x = punch_origin(draft)
        self.assertAlmostEqual(x,98.74337280052328)
        moved = replace(draft,origin=x)
        self.assertEqual(moved.active("punch"),pair[:2])
        with self.assertRaisesRegex(ValueError,"CLAMPS"):
            _supports(moved,*self.machine)
        aligned = centered(moved,*self.machine)
        _supports(aligned,*self.machine)
        self.assertEqual(aligned.origin,aligned.row("die")[0].x)
        self.assertEqual([p.side for p in aligned.row("punch")],["left","right"])
        self.assertEqual(len(assignment.prepare(self.panel,self.steps,aligned)),3)
        split = replace(draft,pieces=(pair[0],replace(pair[1],x=300.),pair[2]))
        self.assertIsNone(punch_origin(split))

    def test_dirty_station_prompts_without_opening_editor(self):
        from freecad.bendseq.ui import program_window
        page = NS(session=self.panel.session,dirty=True,status=Mock())
        self.panel._program_pages = [page]
        self.panel._viewer_tabs = Mock()
        box = NS(Yes=1, No=2, question=Mock(return_value=2))
        with patch.object(program_window,"open_program") as show, patch(
                "freecad.bendseq.commands.workspace_runtime._qt",
                return_value=(None,None,NS(QMessageBox=box))):
            self.assertTrue(program_window.review_draft(self.panel))
            box.question.return_value = box.Yes
            self.assertFalse(program_window.review_draft(self.panel))
            page.dirty = False
            self.assertFalse(program_window.review_draft(self.panel))
            self.assertEqual(box.question.call_count, 2)
            self.panel._viewer_tabs.setCurrentWidget.assert_not_called()
            show.assert_not_called()

    def test_drag_updates_marker_and_respects_locked_origin(self):
        try:
            import FreeCAD
            import FreeCADGui
        except ImportError:
            self.skipTest("FreeCAD GUI")
        from freecad.bendseq.commands.workspace_runtime import _qt
        from freecad.bendseq.ui.program_tabs import install_pages
        from freecad.bendseq.ui.localization import tr
        C,G,W = _qt()
        app = W.QApplication.instance() or W.QApplication([])
        tabs = W.QTabWidget()
        tabs.addTab(W.QWidget(),"Sequence")
        page,_ = install_pages(self.panel,tabs,C,G,W)
        with patch("freecad.bendseq.bcode.stations.machine",return_value=self.machine), \
             patch("freecad.bendseq.bcode.stations.stock",return_value=self.stock):
            tabs.setCurrentWidget(page)
            catalog = next(b for b in page.findChildren(W.QComboBox) if b.count()==3)
            buttons = {b.text():b for b in page.findChildren(W.QPushButton)}
            for index in range(3):
                catalog.setCurrentIndex(index)
                buttons[tr("add")].click()
            view = page.findChild(W.QGraphicsView)
            clamps = sorted((i for i in view.blocks if i.kind=="clamp"), key=lambda i:i.x())
            clamps[5].setX(60.74460839954622)
            self.assertAlmostEqual(clamps[5].x(), 60.74460839954622)
            clamps[5].setX(-20.)
            self.assertAlmostEqual(clamps[5].x(), 50.)
            clamps[5].setX(100.)
            clamps[-1].setX(1100.)
            self.assertAlmostEqual(clamps[-1].x(), 907.5)
            clamps[-2].setX(800.)
            self.assertAlmostEqual(clamps[-2].x(), 757.5)
            view.snap = False
            a,b = sorted((i for i in view.blocks if i.kind=="punch"),key=lambda i:i.x())
            a.setX(48.7433728)
            b.setX(148.7433728)
            self.assertAlmostEqual(view.origin,98.7433728)
            field = next(s for s in page.findChildren(W.QDoubleSpinBox) if abs(s.value()-view.origin)<.001)
            field.setValue(-50.)
            b.setX(149.)
            b.setX(148.7433728)
            self.assertEqual(view.origin,-50.)
            buttons[tr("apply")].click()
            self.panel._set_operation_setups.assert_not_called()
            self.assertTrue(page.dirty)
            buttons["X₀ ↔"].click()
            buttons[tr("apply")].click()
            self.panel._set_operation_setups.assert_called_once()
            self.assertFalse(page.dirty)

    def test_single_operation_station_is_scoped_to_clicked_pass(self):
        try:
            import FreeCAD
            import FreeCADGui
        except ImportError:
            self.skipTest("FreeCAD GUI")
        from freecad.bendseq.commands.workspace_runtime import _qt
        from freecad.bendseq.ui.operation_station import open_station
        C,G,W = _qt()
        app = W.QApplication.instance() or W.QApplication([])
        parent = W.QDialog()
        self.panel.timer = NS(isActive=lambda:False)
        self.panel.status = Mock()
        step = self.steps[1]
        setup = assignment.prepare(self.panel,[step],self.layout)[step.operation_id]
        self.panel._operation_overrides = {step.operation_id:setup}
        self.panel._operation_tools = lambda:self.panel._operation_overrides
        with patch("freecad.bendseq.bcode.stations.machine",return_value=self.machine), \
             patch("freecad.bendseq.bcode.stations.stock",return_value=self.stock):
            def start():
                return open_station(parent,self.panel,step,setup,C,G,W)
            page = start()
            view = page.findChild(W.QGraphicsView)
            self.assertEqual(view.layout_data(self.layout.name),self.layout)
            page.reject()
            self.panel._set_operation_setups.assert_not_called()
            page = start()
            view = page.findChild(W.QGraphicsView)
            die = next(b for b in view.blocks if b.kind == "die")
            punches = [b for b in view.blocks if b.kind == "punch"]
            self.assertIn(view.current(), punches)
            angle = page.findChild(W.QComboBox,"StationPunchAngle")
            self.assertEqual(angle.currentIndex(),0)
            angle.setCurrentIndex(1)
            self.assertEqual([b.angle.text() for b in punches], ["180°","180°"])
            angle.setCurrentIndex(0)
            self.assertEqual([b.angle.text() for b in punches], ["0°","0°"])
            angle.setCurrentIndex(1)
            self.assertEqual(view.origin,self.layout.origin)
            view.scene().clearSelection()
            die.setSelected(True)
            self.assertFalse(angle.isEnabled())
            die.setX(25.)
            page.findChild(W.QPushButton,"SMBS_ApplyStation").click()
            self.panel._set_operation_setups.assert_called_once()
            updates = self.panel._set_operation_setups.call_args.args[0]
            self.assertEqual(list(updates),["B01.2"])
            self.assertTrue(updates["B01.2"].punch.punch_reversed)
            self.assertTrue(all(p.reverse for p in updates["B01.2"].station_layout.layout.row("punch")))
            self.assertEqual(updates["B01.2"].station_layout.layout.row("die")[0].x,25.)
            self.assertEqual(setup.station_layout.layout,self.layout)
            page = start()
            self.steps.remove(step)
            page.findChild(W.QPushButton,"SMBS_ApplyStation").click()
            self.panel._set_operation_setups.assert_called_once()
            page.reject()
        parent.deleteLater()

    def test_row_opens_station_directly_and_reset_only_clears_that_pass(self):
        try:
            import FreeCAD
            import FreeCADGui
        except ImportError:
            self.skipTest("FreeCAD GUI")
        from freecad.bendseq.commands.workspace_runtime import _qt
        from freecad.bendseq.commands.mesh_review import mesh_review_mixin
        from freecad.bendseq.ui.localization import tr
        C,G,W = _qt()
        app = W.QApplication.instance() or W.QApplication([])
        parent = W.QWidget()
        self.addCleanup(parent.deleteLater)
        self.panel.operations = W.QTreeWidget(parent)
        self.panel.timer = NS(isActive=lambda:False)
        step = self.steps[1]
        setup = assignment.prepare(self.panel,[step],self.layout)[step.operation_id]
        self.panel._operation_overrides = {"B01.1":setup, "B01.2":setup}
        self.panel._station_tools = lambda:self.panel._operation_overrides
        embed = Mock()
        review = mesh_review_mixin(C,G,W,Mock(),Mock(),embed)
        with patch("freecad.bendseq.bcode.stations.machine",return_value=self.machine), \
             patch("freecad.bendseq.bcode.stations.stock",return_value=self.stock):
            review._edit_operation_tooling(self.panel, "B01.2")
            editor = parent.findChild(W.QDialog, "SMBS_OperationStation")
            self.assertTrue(editor.isVisible())
            self.assertIn("B01.2",editor.windowTitle())
            embed.assert_not_called()
            next(b for b in editor.findChildren(W.QPushButton) if b.text()==tr("reset")).click()
            self.panel._set_operation_setups.assert_called_once_with({"B01.2":None})
