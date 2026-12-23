from unittest import TestCase
from unittest.mock import patch
from freecad.bendseq.commands.frame_metrics import FrameMetrics


class FrameMetricsTest(TestCase):
    def test_numeric_window_and_cpu_core_equivalents(self):
        probe=FrameMetrics(interval=1.)
        with patch("freecad.bendseq.commands.frame_metrics.memory_sample",return_value={"rss_bytes":1024}):
            self.assertIsNone(probe.record(submitted_ms=5.,face_count=100,now=1.,cpu=2.,detail="full"))
            self.assertIsNone(probe.record(submitted_ms=10.,face_count=50,now=1.5,cpu=3.,detail="moving"))
            result=probe.record(submitted_ms=15.,face_count=50,now=2.,cpu=4.,detail="moving")
        self.assertEqual(result["frames"],3)
        self.assertEqual(result["freecad_cpu_core_equivalents"],2.)
        self.assertEqual(result["render_submission_ms"],{"mean":10.,"p95":15.,"max":15.})
        self.assertEqual(result["detail_frames"],{"full":1,"moving":2})
        self.assertEqual(result["rss_bytes"],1024)
        self.assertEqual(probe._frames,[])

    def test_pause_invalid_samples_and_frame_bound(self):
        probe=FrameMetrics(interval=3.,maximum_frames=3)
        probe.record(submitted_ms=1.,face_count=1,now=1.,cpu=1.)
        self.assertIsNone(probe.record(submitted_ms=float("nan"),face_count=1,now=2.,cpu=2.))
        # A long idle interval starts a completely fresh window.
        self.assertIsNone(probe.record(submitted_ms=2.,face_count=2,now=20.,cpu=3.))
        self.assertEqual(probe._frames,[2.])
        self.assertIsNone(probe.record(submitted_ms=3.,face_count=2,now=20.1,cpu=3.1))
        result=probe.record(submitted_ms=4.,face_count=2,now=20.2,cpu=3.2)
        self.assertEqual(result["frames"],3)
        self.assertEqual(probe._frames,[])
