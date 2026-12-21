from unittest import TestCase
from unittest.mock import Mock,patch
from test_pdf_folded_dimension import _sheet
from freecad.bendseq.commands.part_session import LoadedPartSession
from freecad.bendseq.core.kinematics2d.staged_bends import StagedBendSequenceController
from freecad.bendseq.core.kinematics2d.backgauge_2d import BackgaugeModel2D
from freecad.bendseq.ui.localization import tr
from freecad.bendseq.commands.workspace_runtime import _qt

class Restart(TestCase):
 def test_button(self):
    try:
        import FreeCAD
        import FreeCADGui
    except ImportError:
        self.skipTest("FreeCAD GUI")
    host=patch.object(FreeCADGui,"Control",create=True)
    host.start().activeDialog.return_value=True
    self.addCleanup(host.stop)
    from freecad.bendseq.commands.pressbrake_2d import _PreviewPanel
    _,_,W=_qt()
    app=W.QApplication.instance() or W.QApplication([])
    viewer=W.QWidget()
    viewer._available,viewer._native=True,False
    viewer.clear_preview=Mock()
    with patch('freecad.bendseq.ui.coin3d_viewer.create_coin_viewer',return_value=viewer):
        w=_PreviewPanel()
    self.addCleanup(w.deleteLater)
    for k in ('_set_collision_views','_set_task_result','_configure_for_active_bend','_sync_playback_buttons','_clear_manual_check_feedback','_populate_operations','_draw_flat_pattern','_update_operations_visual_state','_stop_timer'):
        setattr(w,k,Mock())
    w._playback_alive=lambda:True
    state,_,_=_sheet(angle=90,pitch=30,edge=70)
    ctrl=StagedBendSequenceController(state,order=['B02','B01'])
    s=LoadedPartSession.__new__(LoadedPartSession)
    s.controller=ctrl
    s.fold_state=state
    s.active_bend_index=0
    w.session=s
    ctrl.add_prebend('B01',30,append=True)
    ctrl.add_prebend('B01',60,append=True)
    ctrl.add_prebend('B02',-45,append=True)
    before=ctrl.operation_snapshot()
    w._operation_overrides={'B01.3':'finish','B02.1':'early'}
    w._manual_operation_orientation_overrides={'B01.3':True}
    w.backgauge_model=BackgaugeModel2D(10,4,{},automatic=True,cad_geometry_enabled=True,surfaces={'B01.3':()})
    w._manual_sequence_prefix=['B02','B01']
    ctrl.select_operation(3)
    def button(name):
        return next(b for b in w.findChildren(W.QAbstractButton) if b.accessibleName()==tr(name))
    choose=button('select_bend_lines_edit_order')
    for cancel in (True,False):
        choose.click()
        self.assertTrue(w._manual_selection_enabled)
        self.assertFalse(ctrl.has_stages)
        self.assertEqual(w._manual_sequence_prefix,[])
        self.assertEqual(w._operation_overrides,{'B01':'finish'})
        self.assertEqual(w.backgauge_model.surfaces,{'B01':()})
        self.assertEqual(w._manual_orientation_overrides,{'B01':True})
        w._select_flat_bend('B01')
        w._select_flat_bend('B02')
        self.assertEqual(w._manual_sequence_prefix,['B01','B02'])
        if cancel:
            button('cancel_editing').click()
            self.assertEqual(ctrl.order,("B02","B01"))
            self.assertEqual(ctrl.operation_snapshot(),before)
            self.assertEqual(w._operation_overrides['B02.1'],'early')
            self.assertEqual(w.backgauge_model.surfaces,{'B01.3':()})
        else:
            choose.click()
            self.assertEqual(ctrl.order,('B01','B02'))
            self.assertFalse(ctrl.has_stages)
        self.assertFalse(w._manual_selection_enabled)
    choose.click()
    self.assertEqual(w._manual_sequence_prefix,[])
    w.session=None
