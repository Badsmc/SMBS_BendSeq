"""Per-stage stop selection and native save lifecycle."""
from collections import namedtuple
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import patch, Mock

from freecad.bendseq.commands.backgauge_preview import backgauge_preview_mixin
from freecad.bendseq.commands import plan_recovery
from freecad.bendseq.core.kinematics2d.backgauge_2d import BackgaugeModel2D
from freecad.bendseq.integration.fcstd_session_store import _validate_backgauge_settings, EmbeddedSessionError
from freecad.bendseq.ui.pdf_backgauge import gauge_for_pdf


class StopSurface(TestCase):
    def setUp(self):
        w = self.w = backgauge_preview_mixin(self.fail)()
        self.step = namedtuple("Step", "operation_id bend_id")("B.2", "B")
        w.session = NS(controller=NS(operation_steps=(self.step,), has_stages=False))
        w._effective_operation_orientation_map = dict
        w._fast_advisory_orientation_keys = ()
        w._backgauge_preview_cache = {}
        w._gauge_tooling = lambda i: NS()
        w._gauge_limit_geometry = lambda *a: ((0,20,-2,2,-1,1),(-1,1),(),())
        w._limit_gauge_height = lambda i,p,*a,**kw: (p,"")
        w._gauge_target_section = lambda *a: ((0,), ((25,15),), ((12,2,8,9),(16,3,7,9)))
        self.choose({})

    def choose(self, surfaces):
        self.w.backgauge_model = BackgaugeModel2D(10,4,{},automatic=True,
            cad_geometry_enabled=True,surfaces=surfaces)
        self.w._backgauge_preview_cache.clear()

    def test_select_independent_of_sort_order(self):
        w = self.w
        self.assertEqual(w._backgauge_preview_position(0)[0].s_mm, 12)
        self.choose({"B.2":w._available_stop_faces(0)[1]})
        self.assertEqual(w._backgauge_preview_position(0)[0].s_mm, 16)
        self.choose({"B.2":()})
        self.assertEqual(w._backgauge_preview_position(0)[0].s_mm, 25)

    def test_no_substitution_on_lost_face(self):
        self.choose({"B.2":(17,3,7)})
        self.assertIsNone(self.w._backgauge_preview_position(0)[0])
        gauge = gauge_for_pdf(self.w,0,self.step,(),0)
        self.assertIsNone(gauge.stop)
        self.assertTrue(gauge.note)

    def test_persistence(self):
        self.choose({"B.2":(16,3,7)})
        data = self.w.backgauge_model.to_dict()
        self.assertEqual(BackgaugeModel2D.from_dict(
            _validate_backgauge_settings(data, {"B.2"})), self.w.backgauge_model)
        with self.assertRaises(EmbeddedSessionError):
            _validate_backgauge_settings(data, {"B"})
        with self.assertRaises(ValueError):
            BackgaugeModel2D.from_dict(dict(data, surfaces={"B.2":[12,8,2]}))

    def test_cache_bound(self):
        for i in range(10000):
            self.w._remember_stop(i, i)
        self.assertEqual(len(self.w._backgauge_preview_cache),128)
        self.assertIn(9999,self.w._backgauge_preview_cache)

    def test_save_finish_matches_document(self):
        from freecad.bendseq.commands.pressbrake_2d import _SMBSFCStdSaveObserver
        panel = Mock(_recovery_ready=True, _smbs_allow_auto_embed=True,
                     _smbs_document_name="A", _recovery_key=b"old", _recovery_error=None,
                     _restore_warning="")
        obs = _SMBSFCStdSaveObserver(panel)
        with patch.object(plan_recovery,"edit_key",return_value=b"new") as key:
            obs.slotStartSaveDocument(NS(Name="A"),"a")
            obs.slotFinishSaveDocument(NS(Name="B"),"b")
            self.assertEqual(plan_recovery.plan_status(panel),"plan_changed")
            obs.slotFinishSaveDocument(NS(Name="A"),"a")
            self.assertEqual(plan_recovery.plan_status(panel),"plan_file")
            key.return_value = b"old"
            self.assertEqual(plan_recovery.plan_status(panel),"plan_changed")
