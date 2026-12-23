"""The actual planned F/S/L readings must not follow animation's current pose."""
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import patch

from test_pdf_folded_dimension import _sheet
from freecad.bendseq.core.kinematics2d.backgauge_2d import BackgaugeModel2D
from freecad.bendseq.core.kinematics2d.flange_geometry import local_flange
from freecad.bendseq.core.kinematics2d.panel_kinematics import FoldState
from freecad.bendseq.core.kinematics2d.staged_bends import StagedBendSequenceController
from freecad.bendseq.core.kinematics2d.tooling_25d import ToolingSetup2D
from freecad.bendseq.ui import operation_dimensions as dimensions
from freecad.bendseq.ui.pdf_backgauge import gauge_for_pdf


class OperatorReadings(TestCase):
    def workspace(self, *, stages=False):
        live, _, panels = _sheet(angle=-45., return_angle=45., pitch=7.61507440344452,
                                  edge=17.15484465220045)
        controller = StagedBendSequenceController(live, order=["B01", "B02"])
        if stages:
            controller.add_prebend("B01", -20.)
        flanges = {bid: local_flange(live, panels, bid) for bid in live.bends}
        session = NS(graph=live.graph, fixed_panel=live.fixed_panel, fold_state=live,
                     panel_vertices_xy=panels, controller=controller, part_label="T",
                     local_flanges=flanges, unfold_data=NS(panel_meshes=None))
        return NS(session=session, tooling_setup=ToolingSetup2D(),
                  backgauge_model=BackgaugeModel2D(10,4,{},automatic=True,cad_geometry_enabled=False),
                  _rear_frame_for_preview=lambda i: None)

    def compare_export_path(self, ws, orientations, tools):
        session = ws.session
        readings = dimensions.planned_dimensions(ws, orientations, tools)
        independent = FoldState(session.graph, session.fixed_panel)
        for index, step in enumerate(session.controller.operation_steps):
            setup = tools.get(step.operation_id, ws.tooling_setup)
            before = dimensions.build_sheet_preview_faces(independent, session.panel_vertices_xy,
                step.bend_id, None, machine_placement=dimensions.approach_placement(
                    independent, step.bend_id, setup, orientations.get(step.operation_id, False),
                    None, setup.station_xm_mm))
            pdf = gauge_for_pdf(ws, index, step, before, setup.station_xm_mm,
                                bend_length=25.)
            reading = readings[step.operation_id]
            self.assertEqual(reading.gauge, pdf)
            self.assertTrue(reading.gauge.table_value().endswith("*"))
            independent.set_angle(step.bend_id,step.target_angle_deg)
            outside, _ = dimensions.post_operation_dimension(session, independent, step)
            self.assertEqual(reading.outside_mm, outside)
        return readings

    def test_normal_dimensions_follow_each_operation_not_live_fold(self):
        ws = self.workspace()
        values = self.compare_export_path(ws, {"B01":False,"B02":True}, {})
        self.assertEqual(values["B01"].outside_mm, 17.62)
        self.assertTrue(values["B01"].gauge.table_value().endswith("*"))
        # The next operation folds the return, but past B01's planned dimension
        # does not change to 8.54 in the operation table on every animation tick.
        ws.session.fold_state.set_angle("B01", -45.)
        ws.session.fold_state.set_angle("B02", 45.)
        with patch.object(dimensions, "build_sheet_preview_faces", side_effect=AssertionError("cache miss")):
            self.assertIs(values, dimensions.planned_dimensions(ws, {"B01":False,"B02":True}, {}))

    def test_prebend_signed_angle_rotation_and_shift_match_pdf(self):
        ws = self.workspace(stages=True)
        steps = ws.session.controller.operation_steps
        orientations = {op.operation_id: bool(i % 2) for i,op in enumerate(steps)}
        tools = {op.operation_id: replace(ws.tooling_setup, station_xm_mm=-100. if i%2 else 100.)
                 for i,op in enumerate(steps)}
        values = self.compare_export_path(ws, orientations, tools)
        self.assertNotEqual(values[steps[0].operation_id].outside_mm, values[steps[1].operation_id].outside_mm)
        self.assertEqual(ws.session.fold_state.angles, {"B01":0.,"B02":0.})
        changed = dict(orientations); changed[steps[0].operation_id] = not changed[steps[0].operation_id]
        updated = self.compare_export_path(ws, changed, tools)
        self.assertIsNot(values, updated)
        self.assertNotEqual(values[steps[0].operation_id].gauge.stop.s_mm,
                            updated[steps[0].operation_id].gauge.stop.s_mm)

    def test_operator_and_techdraw_rows_show_same_nominal_measurement(self):
        from freecad.bendseq.ui.operation_table import operation_table_mixin
        from freecad.bendseq.ui.bend_information import bend_rows
        from freecad.bendseq.ui.localization import tr
        ws = self.workspace()
        orientations = {"B01":False,"B02":True}
        ws._effective_operation_orientation_map = lambda: orientations
        ws.session.local_bend_dimensions_mm = {bid: flange.pitch for bid,flange in ws.session.local_flanges.items()}
        ws.session.canonical_order = tuple(ws.session.fold_state.bends)
        ws.session.active_bend_index = 0
        values = dimensions.planned_dimensions(ws, orientations, {})
        schedule = bend_rows(ws)
        table_type = operation_table_mixin(None, NS(QToolButton=object), None, 2)
        table = table_type()
        table.session = ws.session
        table.tooling_setup = ws.tooling_setup
        table._conditional_bends_status = table._manual_3d_verdicts = table._manual_retract_verdicts = {}
        for index, operation in enumerate(ws.session.controller.operation_steps):
            value = values[operation.operation_id]
            row, _ = table._format_operation_row(index+1, ws.session.fold_state.bends[operation.bend_id], {}, {}, value)
            self.assertEqual(row[6], schedule[index][4])
            self.assertEqual(row[5], schedule[index][5])
            self.assertIn(tr("pdf_contact_unconfirmed"), row[7])
