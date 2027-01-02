import os
import unittest
from unittest.mock import patch
from freecad.bendseq.core.kinematics2d.worker_budget import choose_workers, automatic_workers, available_cpus
from freecad.bendseq.core.kinematics2d.parallel_mesh import NumericMeshPool
from freecad.bendseq.folding_brake.numeric import _possible_pairs

GiB=1024**3

class TestAdaptive(unittest.TestCase):
    def test_capacity(self):
        for cpu,ram,expected in [(1,32,1),(2,32,1),(4,1,1),(4,2,1),(4,4,2),(8,8,5),(16,32,6)]:
            with self.subTest(cpu=cpu,ram=ram):
                self.assertEqual(choose_workers(20,cpus=cpu,available_bytes=ram*GiB,native=True),expected)
        self.assertEqual(choose_workers(1,cpus=32,available_bytes=32*GiB),1)
        self.assertEqual(choose_workers(10,cpus=32,available_bytes=None),1)
        self.assertEqual(choose_workers(10,cpus=8,available_bytes=8*GiB,cap=3),3)

    def test_affinity(self):
        if hasattr(os,"sched_getaffinity"):
            with patch("os.sched_getaffinity",return_value={0}):
                self.assertEqual(available_cpus(),1)

    def test_actual_box_batches(self):
        boxes=tuple((i*.2,0.,0.,i*.2+1.,1.,1.) for i in range(320))
        expected=tuple(_possible_pairs(boxes,0,len(boxes)))
        with patch("freecad.bendseq.core.kinematics2d.parallel_mesh.automatic_workers",return_value=1):
            pool=NumericMeshPool()
            try:
                self.assertIsNone(pool.box_pairs(boxes,0,len(boxes),lambda:False))
                self.assertFalse(pool.worker_pids)
            finally:pool.close()
        if automatic_workers(6)<2:
            self.skipTest("Insufficient real resources")
        for count in (2,min(6,automatic_workers(6))):
            with patch("freecad.bendseq.core.kinematics2d.parallel_mesh.automatic_workers",return_value=count):
                pool=NumericMeshPool()
                try:
                    actual=pool.box_pairs(boxes,0,len(boxes),lambda:False)
                    self.assertEqual(actual,expected)
                    self.assertEqual(len(pool.worker_pids),count)
                finally:pool.close()

if __name__=="__main__":
    unittest.main()
