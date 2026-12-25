"""Logging is optional and collision reports retain their real evidence."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from freecad.bendseq.folding_brake import diagnostics as d
from freecad.bendseq.folding_brake.profile import FoldingProfile
from freecad.bendseq.folding_brake.segments import FingerLayout
from freecad.bendseq.folding_brake.kinematics import Pose
from freecad.bendseq.folding_brake.validation import Report,Finding

class FoldingDiagnosticsTests(TestCase):
    def test_disabled_does_not_read_inputs_or_write_events(self):
        target=object()
        @d.trace_validation("SCREEN")
        def fn(*args,**kw):return target
        with patch.object(d,"enabled",return_value=False),patch.object(d,"debug_event") as journal:
            self.assertIs(fn(None,None,None,None),target)
            journal.assert_not_called()

    def test_exact_result_and_pose_serialized(self):
        p=FoldingProfile();layout=FingerLayout((100,),-50.,0.)
        pose=Pose("FOLD",-5.,5.,0.)
        result=Report("COLLISION",(Finding("COLLISION","FOLD",-5.,"P01 / folding_leaf",17.906,pose),),6)
        steps=[SimpleNamespace(operation_id="B01",bend_id="B01",target_angle_deg=-90.)]
        @d.trace_validation("SCREEN")
        def fn(*args,**kwargs):return result
        with patch.object(d,"enabled",return_value=True),patch.object(d,"debug_event") as log:
            self.assertIs(fn(None,steps,0,p,layout,"Mild steel"),result)
        start,end=log.call_args_list
        self.assertEqual(start.args[0],"FOLDING_SCREEN_START")
        self.assertEqual(end.args[0],"FOLDING_SCREEN_RESULT")
        self.assertEqual(start.kwargs["machine_mode"],"FOLDING_BRAKE")
        self.assertEqual(start.kwargs["job_id"],end.kwargs["job_id"])
        self.assertEqual(end.kwargs["report"]["findings"][0]["pose"]["angle_deg"],-5.)
        self.assertEqual(end.kwargs["report"]["findings"][0]["volume_mm3"],17.906)
        self.assertEqual(end.kwargs["report"]["samples"],6)

    def test_errors_logged_without_swallowing(self):
        @d.trace_validation("AUTO")
        def fn(*args,**kwargs):raise ValueError("solver error")
        op=SimpleNamespace(operation_id="P01",bend_id="B01",target_angle_deg=90.)
        with patch.object(d,"enabled",return_value=True),patch.object(d,"debug_event") as log:
            with self.assertRaisesRegex(ValueError,"solver error"):fn(None,[op],0,FoldingProfile(),"Steel")
            self.assertEqual(log.call_args.args[0],"FOLDING_AUTO_ERROR")
            self.assertIn("solver error",log.call_args.kwargs["traceback"])
