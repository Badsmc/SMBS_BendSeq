"""Station pictures describe the same manual-folding plan as the solver."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock,patch

from freecad.bendseq.folding_brake.profile import FoldingProfile,FingerStock
from freecad.bendseq.folding_brake.segments import FingerLayout
from freecad.bendseq.folding_brake.station_visuals import axis_sketch,side_sketch,_profile_mesh
from freecad.bendseq.folding_brake.validation import grip_dimensions,limits
from freecad.bendseq.folding_brake.tool_library import create_tool,ToolLibrary
from test_folding_brake import session


class StationVisuals(TestCase):
    def test_exact_x_spans_coverage_and_empty_draft(self):
        profile=FoldingProfile()
        layout=FingerLayout((25.,50.,25.),-35.,15.)
        result=axis_sketch(profile,layout,100.)
        self.assertEqual(result.machine,(-500.,500.))
        self.assertEqual(result.punch,(-35.,65.))
        self.assertEqual(result.bend,(-35.,65.))
        self.assertEqual(result.segments,((-35.,-10.),(-10.,40.),(40.,65.)))
        self.assertEqual(result.covered,100.)
        short=axis_sketch(profile,replace(layout,part_x_mm=35.),100.)
        self.assertEqual(short.covered,80.)
        self.assertEqual(axis_sketch(profile,replace(layout,lengths_mm=()),100.).covered,0.)

    def test_side_flip_and_solver_exact_agreement(self):
        for angle in (90.,-90.):
            s=session(angle);steps=s.controller.operation_steps
            profile=replace(FoldingProfile(),min_grip_mm=100.,min_flange_mm=100.)
            original=FingerLayout((100.,),-50.,0.)
            a=side_sketch(s,steps,0,profile,original)
            b=side_sketch(s,steps,0,profile,replace(original,opposite=True))
            self.assertEqual(a.clamped_panel,b.lifted_panel)
            self.assertEqual(a.lifted_panel,b.clamped_panel)
            self.assertAlmostEqual(a.dimensions[0],b.dimensions[2])
            self.assertAlmostEqual(a.dimensions[2],b.dimensions[0])
            self.assertTrue(a.panels and a.target)
            self.assertTrue(b.panels and b.target)
            self.assertEqual(s.fold_state.angles["B01"],0.)
            for layout,picture in ((original,a),(replace(original,opposite=True),b)):
                self.assertEqual(picture.dimensions,grip_dimensions(s,steps,0,profile,layout))
                failures={f.code:(f.available_mm,f.required_mm)
                          for f in limits(s,steps,0,profile,layout)}
                self.assertEqual(failures["GRIP_LIMIT"],picture.dimensions[:2])
                self.assertEqual(failures["FLANGE_LIMIT"],picture.dimensions[2:])

    def test_rounded_grip_is_same_reduced_bearing_land(self):
        s=session();steps=s.controller.operation_steps
        from freecad.bendseq.folding_brake.models.reference import profile
        p=profile()
        tool=create_tool("rounded",(FingerStock(100.,1),),section="reference_rounded",nose_radius_mm=1.5)
        layout=FingerLayout((100.,),-50.,0.,tool=tool)
        sketch=side_sketch(s,steps,0,p,layout)
        self.assertLess(sketch.dimensions[0],12.)
        finding=next(f for f in limits(s,steps,0,p,layout) if f.code=="GRIP_LIMIT")
        self.assertEqual((finding.available_mm,finding.required_mm),sketch.dimensions[:2])

    def test_native_station_editor_preview_and_transaction(self):
        try:
            import FreeCAD,Part
            from freecad.bendseq.commands.workspace_runtime import _qt
            C,G,W=_qt()
        except ImportError as exc:self.skipTest(str(exc))
        app=W.QApplication.instance() or W.QApplication([])
        from freecad.bendseq.folding_brake import stations
        from freecad.bendseq.folding_brake.models.reference import profile
        from freecad.bendseq.ui.localization import tr
        panel=W.QWidget()
        self.addCleanup(panel.close)
        s=session(native=True);steps=s.controller.operation_steps
        tool=create_tool("Reference punch",(FingerStock(50.,2),),section="reference")
        initial=FingerLayout((50.,50.),-50.,0.,tool=tool)
        with TemporaryDirectory() as folder:
            library=ToolLibrary(Path(folder)/"manual.json");library.save(tool)
            mode=SimpleNamespace(qt=W,core=C,gui=G,panel=panel,profile=profile(),session=s,steps=steps,
                                 layouts={"B01":initial},pending={},virtual=False,busy=False,
                                 tool_library=library,tool_name=lambda t:t.name if t else "Default",assign=Mock())
            panel._manual_selection_enabled=False;panel.playing=False;panel._folding_mode=mode
            def drive(dialog):
                dialog.show();app.processEvents()
                top=dialog.findChild(W.QWidget,"SMBS_StationTopView")
                end=dialog.findChild(W.QWidget,"SMBS_StationSideView")
                preview=dialog.findChild(W.QWidget,"SMBS_StationPunchPreview")
                self.assertTrue(preview.rows)
                self.assertTrue(end.side.panels and end.side.target)
                self.assertEqual(len(preview.rows),len(_profile_mesh(mode.profile,tool,50.)))
                self.assertEqual(top.axis.covered,100.)
                self.assertEqual(end.side.dimensions,grip_dimensions(s,steps,0,mode.profile,initial))
                grip=dialog.findChild(W.QLabel,"SMBS_StationGrip")
                self.assertEqual(grip.text(),tr("folding_station_grip_actual",actual=end.side.dimensions[0],minimum=end.side.dimensions[1]))
                side=dialog.findChild(W.QComboBox,"SMBS_StationSide")
                previous=end.side.clamped_panel;side.setCurrentIndex(1)
                self.assertEqual(end.side.lifted_panel,previous)
                self.assertEqual(end.side.dimensions,grip_dimensions(s,steps,0,mode.profile,replace(initial,opposite=True)))
                part=dialog.findChild(W.QDoubleSpinBox,"SMBS_StationPart")
                part.setValue(20.)
                self.assertEqual(top.axis.covered,80.)
                apply=dialog.findChild(W.QDialogButtonBox).button(W.QDialogButtonBox.Apply)
                self.assertFalse(apply.isEnabled())
                # The actual station entry point must reflow at narrow
                # widths, rather than hiding controls to the right.
                dialog.resize(380,700);app.processEvents()
                scroll=dialog.findChild(W.QScrollArea)
                self.assertEqual(scroll.horizontalScrollBar().maximum(),0)
                self.assertTrue(dialog.grab().width()>0)
                part.setValue(0.)
                self.assertTrue(apply.isEnabled())
                mode.assign.assert_not_called()
                apply.click()
                mode.assign.assert_called_once_with(0,replace(initial,opposite=True))
                self.assertTrue(app)
            with patch.object(stations,"_exec",side_effect=drive):
                stations.edit_station(mode,0,panel,initial)
