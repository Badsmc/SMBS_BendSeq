"""Regression of log from U-10-30-10 and distinguish incomplete evidence."""
from unittest import TestCase
from unittest.mock import patch
from pathlib import Path
from freecad.bendseq.folding_brake import validation as v, labels
from freecad.bendseq.folding_brake.diagnostics import report_data
from freecad.bendseq.folding_brake.models.reference import profile
from freecad.bendseq.folding_brake.profile import FingerStock
from freecad.bendseq.folding_brake.tool_library import create_tool

class FoldingResultUi(TestCase):
    def test_log_case_both_sides_without_solving_geometry(self):
        try:import FreeCAD,Part
        except ImportError:self.skipTest("Native FreeCAD unavailable")
        from freecad.bendseq.integration.dxf_manual import build_session
        y=44.60243323750905
        lines=[((0,0),(100,0)),((100,0),(100,y)),((100,y),(0,y)),((0,y),(0,0)),
               ((0,8.650608309377263),(100,8.650608309377263)),((0,35.951824928131785),(100,35.951824928131785))]
        s=build_session('U log',lines,{4:90.,5:90.},1.5,1.,.31)
        p=profile();tool=create_tool('1234',(FingerStock(100,2),),section='reference')
        with patch.object(v,'Geometry',side_effect=AssertionError('unexpected geometry call')):
            for i,op in enumerate(s.controller.operation_steps):
                layout,r=v.auto_layout(s,s.controller.operation_steps,i,p,tools=(tool,),seconds=3.)
                self.assertIsNone(layout);self.assertEqual(r.status,'BLOCKED');self.assertEqual(r.samples,0)
                self.assertEqual(len(r.trials),2)
                self.assertTrue(all(t.finished and t.lengths_mm==(100,) for t in r.trials))
                self.assertEqual([[f.code for f in t.findings if f.available_mm is not None] for t in r.trials],
                                 [['FLANGE_LIMIT'],['GRIP_LIMIT']])
                for t in r.trials:
                    f=next(f for f in t.findings if f.available_mm is not None)
                    self.assertAlmostEqual(f.available_mm,7.5,places=5)
                    self.assertEqual(f.required_mm,12 if t.opposite else 10)
                self.assertEqual(len(report_data(r)['trials']),2)
                for out in (labels.compact(r),labels.details(r,all_trials=True)):
                    self.assertIn('7.50 < 10.00',out);self.assertIn('7.50 < 12.00',out)
                    self.assertIn('1234',out)
                self.assertEqual(labels.badge_state(r),'conditional')

    def test_distinct_statuses_and_no_false_green(self):
        for report,key in ((v.Report('BLOCKED',(v.Finding('UNASSIGNED'),)), 'idle'),
                           (v.Report('BLOCKED',(v.Finding('FLANGE_LIMIT',available_mm=7.5,required_mm=10),)), 'conditional'),
                           (v.Report('UNVERIFIED',(v.Finding('REFERENCE_GEOMETRY'),),27), 'warning'),
                           (v.Report('COLLISION',(v.Finding('COLLISION',phase='FOLD',angle_deg=20.,volume_mm3=1),),7), 'collision'),
                           (v.Report('TIME_LIMIT',samples=7), 'warning'),(v.Report('SAMPLED_CLEAR',samples=54),'clear')):
            self.assertEqual(labels.badge_state(report),key)
        self.assertIn('27',labels.compact(v.Report('UNVERIFIED',(v.Finding('REFERENCE_GEOMETRY'),),27)))
        self.assertNotIn(labels.status(v.Report('SAMPLED_CLEAR')),labels.status(v.Report('UNVERIFIED',(v.Finding('GEOMETRY_UNVERIFIED'),),27)))
        self.assertNotIn(labels.status(v.Report('SAMPLED_CLEAR')),labels.status(v.Report('TIME_LIMIT',samples=27)))

    def test_empty_and_cancelled_families_are_separate(self):
        from test_folding_brake import session
        s=session();p=profile();tool=create_tool('too short',(FingerStock(25,1),),section='reference')
        x,r=v.auto_layout(s,s.controller.operation_steps,0,p,tools=(tool,),seconds=3.)
        self.assertIsNone(x);self.assertEqual(r.status,'BLOCKED');self.assertTrue(all(t.finished and t.findings[0].code=='NO_FINGERS' for t in r.trials))
        x,r=v.auto_layout(s,s.controller.operation_steps,0,p,tools=(tool,),seconds=3.,cancelled=lambda:True)
        self.assertEqual(r.status,'CANCELLED');self.assertTrue(all(not t.finished and t.status=='UNCHECKED' for t in r.trials))

    def test_log_case_135_reference_warning_not_collision(self):
        try:import FreeCAD,Part
        except ImportError:self.skipTest("Native FreeCAD unavailable")
        from freecad.bendseq.integration.dxf_manual import build_session
        y=75.44220631100634
        lines=[((0,0),(200,0)),((200,0),(200,y)),((200,y),(0,y)),((0,y),(0,0)),
               ((0,60.849421686221135),(200,60.849421686221135)),((0,14.59278462478522),(200,14.59278462478522))]
        # Angle mapping by input line; order and signs may be flipped in a
        # DXF import relative to FCStd, so bind the loading side by angle.
        s=build_session('135 log',lines,{4:45.,5:-45.},1.5,1.,.4)
        p=profile();steps=s.controller.operation_steps
        from freecad.bendseq.folding_brake.segments import FingerLayout
        assigned={op.operation_id:FingerLayout((200.,),-100.,0.,op.target_angle_deg<0) for op in steps}
        for i,op in enumerate(steps):
            r=v.screen(s,steps,i,p,assigned[op.operation_id],seconds=60.,prior_layouts=assigned,diagnose_geometry=True)
            self.assertEqual(r.status,'UNVERIFIED',r)
            self.assertGreater(r.samples,0)
            self.assertEqual({f.code for f in r.findings},{'REFERENCE_GEOMETRY'})
            self.assertEqual(labels.badge_state(r),'warning')
            self.assertIn(str(r.samples),labels.compact(r))

    def test_headless_auto_keeps_both_reasons_for_multiple_profiles(self):
        from test_folding_brake import session
        s=session();p=profile()
        full=create_tool('Working stock',(FingerStock(100,1),),section='reference')
        short=create_tool('Other stock',(FingerStock(25,1),),section='reference')
        def reject(*args,**kwargs):
            layout=args[4]
            return v.Report("BLOCKED",(v.Finding("GRIP_LIMIT" if layout.opposite else "FLANGE_LIMIT",
                           available_mm=7.5,required_mm=12 if layout.opposite else 10),))
        with patch.object(v,'screen',side_effect=reject):
            x,r=v.auto_layout(s,s.controller.operation_steps,0,p,tools=(full,short),seconds=3.)
        self.assertIsNone(x);self.assertEqual(len(r.trials),4)
        self.assertTrue(all(t.finished for t in r.trials))
        self.assertIn('7.50 < 10.00',labels.compact(r));self.assertIn('7.50 < 12.00',labels.compact(r))
        self.assertIn('Other stock',labels.details(r,all_trials=True));self.assertIn('Working stock',labels.details(r,all_trials=True))
        from freecad.bendseq.ui.localization import _SUPPORTED
        root=Path(__file__).resolve().parents[1]/'freecad/bendseq/resources/translations'
        if not root.is_dir():root=Path.cwd()/'freecad/bendseq/resources/translations'
        from string import Formatter
        import json
        en=json.loads((root/'en/catalog.json').read_text(encoding='utf-8'))
        keys=[k for k in en if k.startswith('folding_station_')]+['folding_status_limits','folding_samples_checked','folding_geometry_not_checked','folding_auto_trial_examples','folding_auto_no_layout','folding_auto_family_incomplete','folding_selected_setup','folding_all_bends_punch','folding_edit_selected_setup','folding_view_diagnostics']
        for lang in _SUPPORTED:
            data=json.loads((root/lang/'catalog.json').read_text(encoding='utf-8'))
            for k in keys:
                self.assertIn(k,data,(lang,k))
                self.assertEqual({f for _,f,_,_ in Formatter().parse(en[k]) if f},{f for _,f,_,_ in Formatter().parse(data[k]) if f},(lang,k))
