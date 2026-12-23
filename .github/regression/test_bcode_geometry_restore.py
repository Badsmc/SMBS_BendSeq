"""Reproduce the Windows FCStd roundtrip's sub-femtometre coordinate drift."""
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest import TestCase

from freecad.bendseq.bcode import dumps, loads, Operation, Program
from freecad.bendseq.bcode.generator import signature, legacy_signature
from freecad.bendseq.bcode.embedded import project
from freecad.bendseq.bcode.interpreter import prepare_timeline
from freecad.bendseq.core.kinematics2d.panel_graph import GraphEdge, PanelGraph
from freecad.bendseq.core.kinematics2d.panel_kinematics import FoldState
from freecad.bendseq.core.kinematics2d.staged_bends import StagedBendSequenceController
from freecad.bendseq.core.kinematics2d.bend_zone import make_bend_zone, bend_parameters


def session(reopened=False, holes=()):
    y0 = 4e-15 if reopened else 4.052314039881821e-15
    y1 = 0. if reopened else 1.296896922446335e-16
    ya = -1e-15 if reopened else -7.771561172376101e-16
    panels = {"P01": [(104.08407044966678,y0),(104.08407044966674,205),
                       (64.08407044966674,205),(64.08407044966677,y1)],
              "P02": [(0,0),(60,0),(60,205),(0,205)]}
    axis = ((62.04203522483341,ya,0),(62.04203522483336,205,0))
    zone = make_bend_zone("B01",tuple(p[:2] for p in axis),bend_parameters(-90.,3.5,1.5,.4))
    graph = PanelGraph(panels,[GraphEdge("B01","P02","P01",-90.00000000000004,axis,zone)])
    state = FoldState(graph,"P02")
    return NS(panel_vertices_xy=panels,fold_state=state,
              controller=StagedBendSequenceController(state),
              unfold_data=NS(panel_meshes={"P01": (None,(panels["P01"], *holes))} if holes else {}))


class GeometryRestore(TestCase):
    def test_windows_raw_hash_drift_and_validated_legacy_recovery(self):
        old, fresh = session(), session(True)
        self.assertNotEqual(legacy_signature(old), legacy_signature(fresh))
        self.assertEqual(signature(old), signature(fresh))
        b = old.fold_state.bends["B01"]
        z = b.bend_zone
        sample = dict(axis_mm=b.axis_xyz,length_mm=205.,radius_mm=z.inner_radius_mm,
                      kfactor=z.k_factor_ansi,allowance_mm=z.bend_allowance_mm)
        prog = Program((Operation("B01","B01",-90.00000000000004,pinned=False,
                                  setup=sample, collision="clear"),),geometry=legacy_signature(old),
                       thickness=z.thickness_mm,kfactor=z.k_factor_ansi)
        payload = dict(order=dict(bend_ids=["B01"],manual_prefix=[]), simulation={},
                       tooling={},bcode=dumps(prog))
        with self.assertRaisesRegex(ValueError,"GEOMETRY"):
            prepare_timeline(fresh,prog)
        with self.assertRaisesRegex(ValueError,"GEOMETRY"):
            project(payload,fresh)
        migrated = loads(project(payload,fresh,validated_native_geometry=True)["bcode"])
        self.assertEqual(migrated.geometry,signature(fresh))
        self.assertEqual(migrated.operations[0].collision,"UNCHECKED")
        prepare_timeline(fresh,migrated)
        wrong = replace(prog, operations=(replace(prog.operations[0],setup=dict(sample,radius_mm=4.)),))
        with self.assertRaisesRegex(ValueError,"GEOMETRY"):
            project(dict(payload,bcode=dumps(wrong)),fresh,validated_native_geometry=True)
        changed = replace(prog,geometry="v2:"+"0"*64)
        with self.assertRaisesRegex(ValueError,"GEOMETRY"):
            project(dict(payload,bcode=dumps(changed)),fresh,validated_native_geometry=True)

    def test_new_hash_preserves_holes_and_coordinates(self):
        hole = [(70.,20.),(80.,20.),(80.,30.),(70.,30.)]
        orig = session(holes=(hole,))
        self.assertEqual(signature(orig), signature(session(True,holes=(list(reversed(hole)),))))
        self.assertNotEqual(signature(orig), signature(session(holes=())))
        shifted = [(x+0.001,y) for x,y in hole]
        self.assertNotEqual(signature(orig),signature(session(holes=(shifted,))))
        orig.panel_vertices_xy["P02"][0]=(0.001,0.)
        self.assertNotEqual(signature(orig),signature(session(holes=(hole,))))

    def test_native_brep_token_noise_preserves_structure(self):
        from freecad.bendseq.integration.fcstd_session_store import _canonical_brep
        header = b"CASCADE Topology V1, (c) Matra-Datavision\n"
        first = header+b"Vertices 2\n -7.771561e-16 205 1.0000000004979e-07\n+1 2 -0"
        again = header+b"Vertices 2\n -7.8e-16 205 0.0000001\n+1 2 0"
        self.assertEqual(_canonical_brep(first), _canonical_brep(again))
        self.assertNotEqual(_canonical_brep(first), _canonical_brep(again.replace(b"205",b"205.001")))
        self.assertNotEqual(_canonical_brep(first), _canonical_brep(again.replace(b"Vertices 2",b"Vertices 3")))
        self.assertIsNone(_canonical_brep(b"unknown BRep"))
