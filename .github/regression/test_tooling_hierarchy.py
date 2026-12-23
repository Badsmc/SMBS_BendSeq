"""Conservative candidate tiers must not trade away native collision accuracy."""
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import patch

from freecad.bendseq.commands import auto_tooling as auto
from freecad.bendseq.core.kinematics2d import virtual_segments
from freecad.bendseq.core.geometry_backend.io.clamp_validator import ClampConfig


def complete(op, *, hits=()):
    return dict(samples=15, completed=[op], pending=[], unresolved=[], unassigned=[],
                findings=list(hits), conditional_findings=[], reason="")


def loaded_die_hit(op):
    hit = dict(operation=op, bend=op, tool="die", phase="APPROACH", fraction=0.,
               angle_deg=0., sampled_machine_pose={"angles_deg": {op:0.}},
               occ_overlap_volume_mm3=1., component="panel")
    return dict(complete(op,hits=(hit,)), samples=1, completed=[], pending=[op], reason="FIRST_CONFIRMED_COLLISION")


class ToolingHierarchy(TestCase):
    def setUp(self):
        self.steps=[NS(operation_id=b,bend_id=b) for b in "AB"]
        self.session = NS(fold_state=NS(bends={"A":NS(axis_xyz=((0,0,0),(50,0,0))),
                                               "B":NS(axis_xyz=((0,0,0),(100,0,0)))}),
                          canonical_order=("A","B"), local_bend_dimensions_mm={"A":10.,"B":10.})
        self.base = auto.ToolingSetup2D(match_active_bend_length=True)
        self.cycle=NS(tooling=self.base, loading_orientation_by_bend={"A":False,"B":False})
        self.p1, self.p2, self.d1, self.d2 = [NS(kind=k,tool_id=name,
                validation_status=auto.ValidationStatus.GEOMETRY_VERIFIED)
                for name,k in (("P1",auto.ToolKind.PUNCH),("P2",auto.ToolKind.PUNCH),
                               ("D1",auto.ToolKind.DIE),("D2",auto.ToolKind.DIE))]

    def select(self, tools, screen, *, steps=None, **kwargs):
        with patch.object(auto,"screen_mesh_sequence",screen):
            return auto.select_tools(self.session,self.cycle,steps or self.steps,tools,30,.001,
                                     lambda *_:None,**kwargs)

    def setup_for(self, base, punch, die, length, *args, **kwargs):
        parts=((length,"",0),)
        return replace(base,punch=punch,die=die,active_bend_length_mm=length,
                       virtual_segments=(parts,parts))

    def test_incompatible_flange_excluded_before_stock_solve_but_pin_survives(self):
        self.d1.v_opening_mm=24.
        self.d2.v_opening_mm=12.
        reasons={}; calls=[]
        def screen(session,cycle,ops,operation_tools,**kw):
            op,=ops; calls.append(operation_tools[op].die.tool_id)
            return complete(op)
        stock=([dict(length_mm=100,quantity=2)])
        with patch.object(virtual_segments,"inventory",return_value=("LOADED","",stock)), \
             patch.object(auto,"_die_layouts",wraps=auto._die_layouts) as solve:
            chosen,blocked,errors=self.select([self.p1,self.d1,self.d2],screen,steps=self.steps[:1],reasons=reasons)
        self.assertFalse(blocked or errors)
        self.assertEqual(calls,["D2"])
        self.assertEqual([d.tool_id for d in solve.call_args.args[0]],["D2"])
        self.assertTrue(any("D1" in text for text in reasons["A"]))
        pinned=self.setup_for(self.base,self.p1,self.d1,50.)
        chosen,blocked,errors=self.select([self.p1,self.d1,self.d2],screen,steps=self.steps[:1],pinned={"A":pinned})
        self.assertIs(chosen["A"],pinned)
        self.assertEqual(calls[-1],"D1")

    def test_native_candidate_without_inventory_not_lost_in_mixed_library(self):
        def inv(tool):
            return ("LOADED","",[dict(length_mm=10,quantity=1)]) if tool is self.d1 else ("NO_SIDECAR","",[])
        calls=[]
        def screen(session,cycle,ops,operation_tools,**kwargs):
            op,=ops; calls.append(operation_tools[op].die.tool_id)
            return complete(op)
        reasons={}
        with patch.object(virtual_segments,"inventory",side_effect=inv):
            chosen,blocked,errors=self.select([self.p1,self.d1,self.d2],screen,steps=self.steps[:1],reasons=reasons)
        self.assertFalse(blocked or errors)
        self.assertIs(chosen["A"].die,self.d2)
        self.assertEqual(calls,["D2"])
        self.assertTrue(any("D1" in text for text in reasons["A"]))

    def test_exact_duplicate_candidate_screens_only_once_per_orientation(self):
        calls=[]
        def duplicates(setup,*args):
            yield replace(setup)
            yield replace(setup)
            # Same length/position/profile but different physical sections.
            yield replace(setup,virtual_segments=(((25.,"",0),(25.,"",0)),setup.virtual_segments[1]))
        def screen(session,cycle,ops,operation_tools,**kwargs):
            op,=ops; setup=operation_tools[op]
            calls.append((op,cycle.loading_orientation_by_bend[op],setup.virtual_segments))
            return complete(op)
        with patch.object(auto,"candidate_setup",self.setup_for), patch.object(auto,"_neighbour_layouts",duplicates):
            chosen,blocked,errors=self.select([self.p1,self.d1],screen,selected_orientations={})
        self.assertFalse(blocked or errors)
        self.assertEqual(len(calls),6)
        self.assertEqual(len(set(calls)),6)

    def test_incomplete_duplicate_is_retried_not_reused(self):
        calls=[]
        def duplicates(setup,*args): yield replace(setup)
        def screen(session,cycle,ops,operation_tools,**kwargs):
            op,=ops; calls.append((op,cycle.loading_orientation_by_bend[op]))
            if op=="A" and calls.count((op,False))==1 and not cycle.loading_orientation_by_bend[op]:
                return dict(complete(op),completed=[],pending=[op],reason="TIME_BUDGET")
            return complete(op)
        with patch.object(auto,"candidate_setup",self.setup_for),patch.object(auto,"_neighbour_layouts",duplicates):
            chosen,blocked,errors=self.select([self.p1,self.d1],screen,selected_orientations={})
        self.assertFalse(blocked or errors)
        self.assertEqual(calls.count(("A",False)),2)
        self.assertIn("A",chosen)

    def test_confirmed_approach_die_rejects_repeated_pair_but_keeps_shift_fallbacks(self):
        calls=[]
        def shifted(base,punch,die,length,*args):
            yield replace(self.setup_for(base,punch,die,length),station_xm_mm=-100.)
        def screen(session,cycle,ops,operation_tools,**kwargs):
            op,=ops; s=operation_tools[op]
            calls.append((s.punch.tool_id,s.station_xm_mm))
            if not s.station_xm_mm:
                return loaded_die_hit(op)
            return complete(op,hits=([dict(tool="punch",phase="BENDING")] if s.punch is self.p1 else []))
        with patch.object(auto,"candidate_setup",self.setup_for),patch.object(auto,"_supported_stock_setups",shifted):
            chosen,blocked,errors=self.select([self.p1,self.p2,self.d1],screen,steps=self.steps[:1],
                clamps=ClampConfig.from_defaults((-100.,100.)))
        self.assertFalse(blocked or errors)
        self.assertEqual(calls,[("P1",0.),("P1",-100.),("P2",-100.)])
        self.assertIs(chosen["A"].punch,self.p2)
        self.assertEqual(chosen["A"].station_xm_mm,-100.)

    def test_long_physical_stock_coverage_verified_once_for_two_sheet_loadings(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from freecad.bendseq.core.kinematics2d.segment_assembly_planner import write_inventory
        self.session.fold_state.bends['A'].axis_xyz=((0,0,0),(205,0,0))
        calls=[]
        with TemporaryDirectory() as root:
            for profile in (self.p1,self.p2,self.d1):
                path=Path(root)/profile.kind.value.lower()/(profile.tool_id+'.FCStd')
                path.parent.mkdir(parents=True,exist_ok=True)
                path.touch(); profile.source_file=str(path)
                write_inventory(path,[dict(length_mm=400,quantity=2)])
            def screen(session,cycle,ops,operation_tools,**kwargs):
                op,=ops; setup=operation_tools[op]
                calls.append((setup,cycle.loading_orientation_by_bend[op]))
                self.assertEqual(setup.punch_section_spans_xm,((-200.,200.),))
                self.assertEqual(setup.die_section_spans_xm,((-200.,200.),))
                return complete(op)
            with patch.object(auto,"_stock_covers_bend",return_value=True) as coverage:
                chosen,blocked,errors=self.select([self.p1,self.p2,self.d1],screen,steps=self.steps[:1],
                        selected_orientations={},clamps=ClampConfig.from_defaults((-200.,0.,200.)))
            self.assertFalse(blocked or errors)
            self.assertEqual(len(calls),2)
            self.assertEqual({reverse for _,reverse in calls},{False,True})
            self.assertIs(calls[0][0],calls[1][0])
            coverage.assert_called_once()
            self.assertEqual(chosen['A'].punch_section_spans_xm,((-200.,200.),))
