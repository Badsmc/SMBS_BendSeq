from tempfile import TemporaryDirectory
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock,patch
from types import SimpleNamespace as NS
from dataclasses import replace

from freecad.bendseq.bcode import dumps,loads
from freecad.bendseq.bcode.runtime import bind,playback_gauge,resolve_settings
from freecad.bendseq.bcode.checkpoint import write
from freecad.bendseq.bcode.editing import invalidate
from freecad.bendseq.core.kinematics2d.press_cycle import CycleConfig,CycleExecutionMode
from freecad.bendseq.core.kinematics2d.staged_bends import StagedBendSequenceController
from freecad.bendseq.core.kinematics2d.tooling_25d import ToolingSetup2D
from freecad.bendseq.core.geometry_backend.io.clamp_validator import ClampConfig


class Playback(TestCase):
    def test_prebend_finish_and_machine_roundtrip(self):
        from test_pdf_folded_dimension import _sheet
        state,_,contours = _sheet(angle=90,pitch=30,edge=70)
        ctrl = StagedBendSequenceController(state,order=["B02","B01"])
        ctrl.add_prebend("B01",25,append=True)
        session = NS(controller=ctrl, fold_state=state, panel_vertices_xy=contours,
                     part_label="trial",unfold_data=NS())
        cfg = ClampConfig.from_defaults((-100.,100.))
        cycle = NS(sequence=ctrl,bind_operation_tools=Mock())
        panel = NS(session=session,tooling_setup=ToolingSetup2D(),_operation_tools=dict,
                   _station_tools=dict,_operation_overrides={},_virtual_clamps=lambda:cfg,
                   _effective_operation_orientation_map=lambda:{"B01.1":True},
                   _manual_operation_orientation_overrides={},_manual_orientation_overrides={},
                   cycle_config=CycleConfig(),execution_mode=CycleExecutionMode.FULL_CYCLE,
                   _fast_advisory_orientation_keys=set(),press_cycle=cycle,playing=True,
                   backgauge_model=NS(cad_geometry_enabled=True,to_dict=dict),
                   _backgauge_preview_position=lambda i:(NS(s_mm=10+i,z_mm=2.),""),
                   _gauge_stations_for_index=lambda i:(-40+i,40+i),
                   _operation_checks={"B01.2":("collision","")},
                   _current_mesh_evidence=lambda:True,
                   _mesh_collision_hits=[dict(operation="B01.2",tool="clamps",component="P02",
                                              phase="BENDING",occ_overlap_volume_mm3=.014)])
        p = bind(panel,cycle)
        from freecad.bendseq.bcode.embedded import project
        original = dict(order=dict(bend_ids=["B01","B02"], manual_prefix=[]),
                        simulation={}, tooling={}, bcode=dumps(p))
        projected = project(original, session)
        self.assertEqual(projected["order"]["operation_steps"], list(ctrl.operation_snapshot()))
        self.assertEqual(projected["tooling"]["clamps"], p.clamps)
        self.assertEqual(projected["simulation"]["execution_mode"], panel.execution_mode.value)
        self.assertTrue(projected["bcode_loading"]["B01.1"])
        self.assertNotIn("collision", projected["order"]["operation_steps"][-1])
        restored = loads(dumps(p))
        self.assertEqual(p,restored)
        self.assertEqual(resolve_settings(p),(cfg,panel.execution_mode,panel.cycle_config))
        first,last = [op for op in p.operations if op.bend=="B01"]
        self.assertEqual(first.rotate,180)
        self.assertEqual(last.setup["start_deg"],25.)
        self.assertEqual(last.setup["delta_deg"],65.)
        self.assertEqual(last.setup["contacts"][0]["tool"],"clamps")
        self.assertEqual(first.setup["contacts"],[])
        self.assertEqual(first.setup["clamps"][1]["centre_mm"],100.)
        self.assertEqual(first.setup["fingers"][0]["depth_mm"],first.gauge_sample["X"])
        self.assertEqual(playback_gauge(panel,0)[1],(-40,40))
        self.assertEqual(invalidate(p).operations[0].setup,{})
        with TemporaryDirectory() as folder, patch("freecad.bendseq.bcode.checkpoint.user_data",return_value=Path(folder)):
            path = write(panel,p)
            self.assertEqual(loads(path.read_bytes()),p)
            with self.assertRaises(OSError),patch("os.replace",side_effect=OSError):
                write(panel,replace(p,material="DC01"))
            self.assertEqual(loads(path.read_bytes()),p)

    def test_station_coordinates(self):
        from test_bcode import Mounting
        from freecad.bendseq.bcode.setup_snapshot import sections
        m = Mounting()
        m.setUp()
        setup = m.compile()
        punches = sections(setup,"punch",200,None)
        self.assertEqual([x["centre_mm"] for x in punches],[-50,50,450])
        self.assertEqual([x["rotation_deg"] for x in punches],[180,180,0])
        self.assertEqual(sections(setup,"die",200,None)[1]["tool"],"another die")
