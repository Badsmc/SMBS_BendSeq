import unittest
from types import SimpleNamespace as NS
from freecad.bendseq.core.kinematics2d.press_cycle import CyclePhase\nfrom freecad.bendseq.core.kinematics2d.mesh_sequence_screen import MeshBudgetExpired
from freecad.bendseq.core.kinematics2d.station_scene_collision import (
    volume_candidates, transform_components_for_scene,
)

class NativeSceneTests(unittest.TestCase):
    def test_containment_and_clamp_volume_do_not_require_surface_crossing(self):
        solid=NS(BoundBox="sheet")
        objects=[("S2","punch",NS(BoundBox="tool")),("CLAMP-1","clamp",NS(BoundBox="clamp"))]
        results=list(volume_candidates([("A",solid)],objects,phase=CyclePhase.TRANSFER,
            fraction=.5,active_station="S1",active_bend="A",min_overlap=1e-4,
            skip=set(),check_budget=lambda:None,gap=lambda a,b:0,
            common=lambda *a,**k:(1,{"zmin":0,"zmax":1})))
        self.assertEqual([r[0] for r in results],["hit","hit"])
        self.assertEqual([r[1][1] for r in results],["punch","clamp"])

    def test_already_screened_pair_is_not_repeated_and_errors_are_unresolved(self):
        solid=NS(BoundBox="sheet")
        objects=[("S1","punch",NS(BoundBox="tool")),("S2","die",NS(BoundBox="die"))]
        def broken(*a,**k):
            raise ValueError("kernel")
        results=list(volume_candidates([("A",solid)],objects,phase=CyclePhase.APPROACH,
            fraction=0,active_station="S1",active_bend="A",min_overlap=1e-4,
            skip={("S1","punch","A",False)},check_budget=lambda:None,
            gap=lambda a,b:0,common=broken))
        self.assertEqual(len(results),1)
        self.assertEqual(results[0][0],"unresolved")


    def test_component_envelope_screen_skips_only_provably_separated_shapes(self):
        def box(x0, x1, y0=0, y1=1, z0=0, z1=1):
            return NS(XMin=x0, XMax=x1, YMin=y0, YMax=y1, ZMin=z0, ZMax=z1)

        class Shape:
            def __init__(self, bounds):
                self.BoundBox = bounds
            def isNull(self):
                return False

        placement = NS(
            rotation=((1, 0, 0), (0, 1, 0), (0, 0, 1)),
            translation=(0, 0, 0),
        )
        far = Shape(box(100, 110))
        near = Shape(box(0, 2))
        tool = Shape(box(1, 3))

        def gap(a, b):
            dx = max(0, b.XMin-a.XMax, a.XMin-b.XMax)
            dy = max(0, b.YMin-a.YMax, a.YMin-b.YMax)
            dz = max(0, b.ZMin-a.ZMax, a.ZMin-b.ZMax)
            return (dx*dx+dy*dy+dz*dz)**0.5

        transformed = []
        result, stats = transform_components_for_scene(
            (("far", far), ("near", near)), placement,
            (("P1", "punch", tool),),
            lambda shape: transformed.append(shape) or shape,
            lambda: None, gap=gap,
        )
        self.assertEqual([name for name, _shape in result], ["near"])
        self.assertEqual(transformed, [near])
        self.assertEqual(stats, {
            "components": 2, "aabb_rejected": 1,
            "transformed": 1, "proxy_fallbacks": 0,
        })

    def test_component_envelope_screen_falls_back_when_proxy_is_invalid(self):
        class Shape:
            def __init__(self, bounds=None):
                self.BoundBox = bounds
            def isNull(self):
                return False

        placement = NS(
            rotation=((1, 0, 0), (0, 1, 0), (0, 0, 1)),
            translation=(0, 0, 0),
        )
        invalid = Shape()
        target = Shape(NS(XMin=0, XMax=1, YMin=0, YMax=1, ZMin=0, ZMax=1))
        transformed = []
        result, stats = transform_components_for_scene(
            (("uncertain", invalid),), placement, (("P1", "punch", target),),
            lambda shape: transformed.append(shape) or shape,
            lambda: None,
        )
        self.assertEqual([name for name, _shape in result], ["uncertain"])
        self.assertEqual(transformed, [invalid])
        self.assertEqual(stats["aabb_rejected"], 0)
        self.assertEqual(stats["proxy_fallbacks"], 1)


    def test_component_envelope_screen_does_not_swallow_budget_expiration(self):
        class Shape:
            BoundBox = NS(XMin=0, XMax=1, YMin=0, YMax=1, ZMin=0, ZMax=1)
            def isNull(self):
                return False

        placement = NS(
            rotation=((1, 0, 0), (0, 1, 0), (0, 0, 1)),
            translation=(0, 0, 0),
        )
        shape = Shape()
        def expired():
            raise MeshBudgetExpired()

        with self.assertRaises(MeshBudgetExpired):
            transform_components_for_scene(
                (("component", shape),), placement, (("P1", "punch", shape),),
                lambda value: value, expired,
            )
