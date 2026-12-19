from math import copysign, radians, tan
from types import SimpleNamespace as NS
from unittest import TestCase

from freecad.bendseq.core.kinematics2d.backgauge_2d import BackgaugeModel2D, BackgaugePosition2D
from freecad.bendseq.core.kinematics2d.bend_zone import bend_parameters, make_bend_zone
from freecad.bendseq.core.kinematics2d.machine_pose_contract import compute_machine_pose
from freecad.bendseq.core.kinematics2d.panel_graph import GraphEdge, PanelGraph
from freecad.bendseq.core.kinematics2d.panel_kinematics import FoldState
from freecad.bendseq.core.kinematics2d.preview_mesh_3d import build_sheet_preview_faces
from freecad.bendseq.ui.pdf_backgauge import PdfGauge, gauge_for_pdf
if __package__:
    from . import gauge_dimension_reference as contact
else:
    import gauge_dimension_reference as contact


def _rectangle(a, b):
    return ((a, -12.5), (b, -12.5), (b, 12.5), (a, 12.5))


def _sheet(t=1.5, k=.31, angle=-60, inner=1., fixed="center", edge=89.5625229793,
           pitch=69.3728010423, return_angle=None):
    if return_angle is None:
        return_angle = -angle
    axes = (("B01", 0., "middle", "center", angle), ("B02", pitch, "end", "middle", return_angle))
    graph_edges, zones = [], []
    for bid, x, a, b, fold in axes:
        axis = ((x, 12.5), (x, -12.5))
        ref = inner if fold > 0 else inner + t
        zone = make_bend_zone(bid, axis, bend_parameters(copysign(180 - abs(fold), fold), ref, t, k))
        graph_edges.append(GraphEdge(bid, a, b, fold, tuple((*pt, 0.) for pt in axis), zone))
        zones.append(zone.half_width_mm)
    patches = {
        "center": _rectangle(-117.8, -zones[0]),
        "middle": _rectangle(zones[0], axes[1][1] - zones[1]),
        "end": _rectangle(axes[1][1] + zones[1], edge),
    }
    return FoldState(PanelGraph(patches, graph_edges), fixed), _rectangle(-117.8, edge), patches


def _gauged_pose(state, outline, panels, bid, *, reverse, model=None):
    zone = state.bends[bid].bend_zone
    placement = compute_machine_pose(state, bid, phase="APPROACH",
                                     support_plane_zm=zone.outer_radius_mm, reverse_axis=reverse)
    faces = build_sheet_preview_faces(state, panels, bid, None, machine_placement=placement)
    workspace = NS(backgauge_model=model, session=NS(part_label="T", controller=NS(has_stages=False)))
    gauge = gauge_for_pdf(workspace, 0, NS(bend_id=bid), faces, 0.)
    return gauge, contact.locate_gauged_edges(state, outline, faces, placement, gauge, model)


class FoldedDimensionTest(TestCase):
    def test_same_edge_controls_both_sirmi_toe_operations(self):
        for k, expected in ((.31, (90.24, 20.87)), (.56, (90.04, 20.67))):
            state, outline, panels = _sheet(k=k)
            for i, bid in enumerate(("B01", "B02")):
                gauge, edges = _gauged_pose(state, outline, panels, bid, reverse=(i == 1))
                self.assertAlmostEqual(gauge.stop.s_mm, (89.5625229793, 20.189721937)[i])
                self.assertEqual({panel for panel, _ in edges}, {"end"})
                state.set_angle(bid, state.bends[bid].angle_deg)
                self.assertEqual(contact.folded_edge_length(state, bid, edges), expected[i])

    def test_prior_bend_is_transferred_and_affects_both_dimensions(self):
        state, outline, panels = _sheet()
        state.set_angle("B02", 60.)
        gauge, edges = _gauged_pose(state, outline, panels, "B01", reverse=False)
        self.assertLess(gauge.stop.s_mm, 89.56)
        self.assertEqual({panel for panel, _ in edges}, {"end"})
        state.set_angle("B01", -60.)
        self.assertLess(contact.folded_edge_length(state, "B01", edges), 90.24)

    def test_angle_thickness_radius_and_fixed_side(self):
        for t, inner, angle in ((.8, .4, 27.), (3, 1.5, -90.), (4, 3, 125.)):
            for fixed in ("center", "end"):
                with self.subTest(t=t, angle=angle, fixed=fixed):
                    state, _, _ = _sheet(t=t, inner=inner, angle=angle, fixed=fixed)
                    edges = (("end", (89.5625229793, 0.)),)
                    state.set_angle("B01", angle)
                    phi = radians(abs(angle))
                    want = 89.5625229793 + (inner+t)*tan(phi/2) - (inner+.31*t)*phi/2
                    self.assertEqual(contact.folded_edge_length(state, "B01", edges), round(want, 2))

    def test_partial_stage_uses_current_and_not_final_angle(self):
        state, _, _ = _sheet()
        edges = (("end", (89.5625229793, 0.)),)
        state.set_angle("B01", -30.)
        self.assertEqual(contact.folded_edge_length(state, "B01", edges), 89.85)
        state.set_angle("B01", -60.)
        self.assertEqual(contact.folded_edge_length(state, "B01", edges), 90.24)
        self.assertIsNone(contact.folded_edge_length(state, "B01", ()))

    def test_manual_stop_in_free_space_does_not_invent_length(self):
        state, outline, panels = _sheet()
        model = BackgaugeModel2D(10, 4, {"B01": BackgaugePosition2D(125, .75)})
        gauge, edges = _gauged_pose(state, outline, panels, "B01", reverse=False, model=model)
        self.assertEqual(gauge.stop.s_mm, 120.)
        self.assertFalse(edges)

    def test_automatic_clearance_not_in_folded_edge_length(self):
        state, outline, panels = _sheet()
        model = BackgaugeModel2D(10, 4, {}, automatic=True, edge_clearance_mm=2.)
        gauge, edges = _gauged_pose(state, outline, panels, "B01", reverse=False, model=model)
        self.assertAlmostEqual(gauge.stop.s_mm, 91.5625229793)
        state.set_angle("B01", -60.)
        self.assertEqual(contact.folded_edge_length(state, "B01", edges), 90.24)

    def test_return_first_then_active_bend_gives_22_not_whole_part_width(self):
        # Reproduces the B07 -> B03 section independently of the remote panels.
        pitch = 19.301216618754523
        state, outline, panels = _sheet(angle=90., pitch=pitch, return_angle=90.,
                                        edge=pitch + 8.650608309377262)
        state.set_angle("B02", 90.)
        placement = compute_machine_pose(state, "B01", phase="APPROACH",
                                         support_plane_zm=2.5, reverse_axis=True)
        faces = build_sheet_preview_faces(state, panels, "B01", None, machine_placement=placement)
        model = BackgaugeModel2D(10, 4, {}, automatic=True, cad_geometry_enabled=True)
        s = 20.650608309377262
        gauge = PdfGauge(BackgaugePosition2D(s, 2.), (-5., 5.), nominal=False)
        self.assertFalse(contact.locate_gauged_edges(state, outline, faces, placement, gauge, model))
        extent = contact.gauged_flange_extent(state, "B01", faces, placement, gauge, model)
        self.assertAlmostEqual(extent, s)
        for incorrect in (
            PdfGauge(BackgaugePosition2D(s, 2.), (-5., 5.), nominal=True),
            PdfGauge(BackgaugePosition2D(s, 2.), (-5., 5.), "Z limit", nominal=False),
            PdfGauge(BackgaugePosition2D(s+2., 2.), (-5., 5.), nominal=False),
        ):
            self.assertIsNone(contact.gauged_flange_extent(state, "B01", faces, placement, incorrect, model))
        workspace = NS(backgauge_model=model, session=NS(part_label="T", controller=NS(has_stages=False)),
                       _backgauge_preview_position=lambda i: (BackgaugePosition2D(s, -20.), "Z limit"),
                       _gauge_stations_for_index=lambda i: (-5., 5.))
        warned = gauge_for_pdf(workspace, 0, NS(bend_id="B01"), faces, 0.)
        self.assertTrue(warned.nominal)
        self.assertIn("Z limit", warned.card_value())
        self.assertEqual(warned.table_value(), "20.65*")
        self.assertAlmostEqual(contact.gauged_flange_extent(state, "B01", faces, placement, warned, model), s)
        workspace._backgauge_preview_position = lambda i: (BackgaugePosition2D(s+2., -20.), "Z limit")
        mismatch = gauge_for_pdf(workspace, 0, NS(bend_id="B01"), faces, 0.)
        self.assertIsNone(contact.gauged_flange_extent(state, "B01", faces, placement, mismatch, model))
        state.set_angle("B01", 90.)
        self.assertEqual(contact.formed_flange_extent(state, "B01", extent), 22.)

    def test_three_ten_mm_outside_sizes_from_865_730_865_blank_spans(self):
        # R1, T1.5, K .31, 90 degrees: outside setback minus half BA
        # adds 1.34939169 mm per outside corner.
        edge_span = 8.650608309377262
        pitch = 7.301216618754524
        t = 1.5
        state, _, panels = _sheet(angle=90., pitch=pitch, return_angle=90.,
                                  edge=pitch + edge_span)
        h = state.bends["B01"].bend_zone.half_width_mm
        panels["center"] = _rectangle(-edge_span, -h)
        state.set_angle("B02", 90.)
        self.assertEqual(contact.folded_edge_length(state, "B02", (("end", (pitch+edge_span, 0.)),)), 10.)

        # Once the right return is folded, the stop sees its outside face:
        # the 7.30 flat pitch does not become an S setting of 7.30.
        placement = compute_machine_pose(state, "B01", phase="APPROACH",
                                         support_plane_zm=1.+t, reverse_axis=True)
        faces = build_sheet_preview_faces(state, panels, "B01", None, machine_placement=placement)
        stop = PdfGauge(BackgaugePosition2D(edge_span, 2.), (-5., 5.), nominal=False)
        model = BackgaugeModel2D(10, 4, {}, automatic=True, cad_geometry_enabled=True)
        extent = contact.gauged_flange_extent(state, "B01", faces, placement, stop, model)
        self.assertAlmostEqual(extent, edge_span)
        state.set_angle("B01", 90.)
        self.assertEqual(contact.formed_flange_extent(state, "B01", extent), 10.)
        self.assertEqual(contact.folded_edge_length(state, "B01", (("center", (-edge_span, 0.)),)), 10.)

    def test_return_dimension_lines(self):
        from freecad.bendseq.ui.pdf_dimensions import stop_section, flange_section
        for pitch, expected_s, expected_l in [(7.301216618754524, 8.65, 10.),
                                               (19.301216618754523, 20.65, 22.)]:
            with self.subTest(pitch=pitch):
                state, _, panels = _sheet(angle=90., pitch=pitch, return_angle=90.,
                                          edge=pitch+8.650608309377262)
                state.set_angle("B02", 90.)
                placement = compute_machine_pose(state, "B01", phase="APPROACH",
                                                 support_plane_zm=2.5, reverse_axis=True)
                before = build_sheet_preview_faces(state, panels, "B01", None, machine_placement=placement)
                stop = PdfGauge(BackgaugePosition2D(pitch+1.349391690622738, 2.), (-5., 5.), nominal=False)
                model = BackgaugeModel2D(10, 4, {}, automatic=True, cad_geometry_enabled=True)
                witnesses = []
                extent = contact.gauged_flange_extent(state, "B01", before, placement, stop, model,
                                              witnesses=witnesses)
                state.set_angle("B01", 90.)
                length = contact.formed_flange_extent(state, "B01", extent)
                ref = contact.return_reference(state, "B01", witnesses)
                bottom = compute_machine_pose(state, "B01", phase="BOTTOM",
                                              support_plane_zm=2.5, reverse_axis=True)
                after = build_sheet_preview_faces(state, panels, "B01", None, machine_placement=bottom)
                self.assertEqual(round(stop_section(before, stop)[1], 2), expected_s)
                self.assertEqual(round(flange_section(after, bottom, ref, length)[1], 2), expected_l)

    def test_synthetic_27_42_edge(self):
        from freecad.bendseq.ui.pdf_dimensions import flange_section
        state, outline, panels = _sheet(angle=90., pitch=40., return_angle=90., edge=66.07060830937726)
        gauge, edges = _gauged_pose(state, outline, panels, "B02", reverse=True)
        self.assertAlmostEqual(gauge.stop.s_mm, 26.07060830937726)
        state.set_angle("B02", 90.)
        refs = []
        length = contact.folded_edge_length(state, "B02", edges, references=refs)
        self.assertEqual(length, 27.42)
        bottom = compute_machine_pose(state, "B02", phase="BOTTOM", support_plane_zm=2.5, reverse_axis=True)
        after = build_sheet_preview_faces(state, panels, "B02", None, machine_placement=bottom)
        self.assertEqual(round(flange_section(after, bottom, refs[0], length)[1], 2), 27.42)

    def test_shortest_exposed_step_gives_8_54_and_10(self):
        from freecad.bendseq.core.kinematics2d.loading_orientation_preview import plan_preview_loading_orientations
        from freecad.bendseq.core.kinematics2d.gauge_preview import sequenced_gauge_envelopes
        pitch = 40.
        edge = pitch + 8.54330739107609
        state, _, panels = _sheet(t=1.5, inner=1.5, angle=90, pitch=pitch,
                                  return_angle=90, edge=edge)
        def stepped(left):
            return ((left,-12.5), (edge,-12.5), (edge,0.), (edge+2.,0.),
                    (edge+2.,12.5), (left,12.5))
        panels["end"] = stepped(panels["end"][0][0])
        outline = stepped(-117.8)
        plan, = plan_preview_loading_orientations(state, panels, ["B02"], centered_finger_count=1)
        self.assertAlmostEqual(plan.rear_reach_mm, edge-pitch)
        session = NS(graph=state.graph, fixed_panel=state.fixed_panel, fold_state=state,
                     panel_vertices_xy=panels, bend_order=("B02",))
        stops, errors = sequenced_gauge_envelopes(session, finger_count=1,
                                                  reverse_axis_by_bend={"B02":plan.reverse_axis})
        self.assertFalse(errors)
        gauge, edges = _gauged_pose(state, outline, panels, "B02", reverse=plan.reverse_axis)
        self.assertEqual(stops["B02"][0], gauge.stations)
        self.assertAlmostEqual(stops["B02"][1][0][0], edge-pitch)
        self.assertEqual(gauge.table_value(), "8.54*")
        state.set_angle("B02", 90.)
        self.assertEqual(contact.folded_edge_length(state, "B02", edges), 10.)

    def test_return_flat_pitch_is_distinct_from_stop_and_outside(self):
        from freecad.bendseq.core.kinematics2d.gauge_preview import local_bend_dimension_mm
        state, outline, panels = _sheet(angle=90., inner=1.5, pitch=13.086614782152,
                                  return_angle=90., edge=23.629922173228)
        state.set_angle("B02", 90.)
        placement = compute_machine_pose(state, "B01", phase="APPROACH",
                                         support_plane_zm=3., reverse_axis=True)
        faces = build_sheet_preview_faces(state, panels, "B01", None, machine_placement=placement)
        stop = PdfGauge(BackgaugePosition2D(14.543307391076, 2.), (-5., 5.), nominal=False)
        model = BackgaugeModel2D(10, 4, {}, automatic=True, cad_geometry_enabled=True)
        witnesses = []
        extent = contact.gauged_flange_extent(state, "B01", faces, placement, stop, model, witnesses=witnesses)
        self.assertAlmostEqual(extent, stop.stop.s_mm)
        pitch = local_bend_dimension_mm(state.bends["B01"].bend_zone.axis_xy, outline,
                                        (state.bends["B02"].bend_zone.axis_xy,))
        self.assertEqual(round(pitch, 2), 13.09)
        from freecad.bendseq.ui.pdf_bend_table import gauge_only_tables
        html, = gauge_only_tables([NS(operation_id="B01")], [stop.table_value()], [16.], [pitch])
        for value in ("13.09", "14.54", "16.00"):
            self.assertIn(value, html)
        state.set_angle("B01", 90.)
        self.assertEqual(contact.formed_flange_extent(state, "B01", extent), 16.)

    def test_relief_tangent_is_not_a_flange(self):
        for span, outside in ((10.543307391076, 12.), (8.543307391076, 10.), (168.543307391076, 170.)):
            edge = 40. + span
            state, _, panels = _sheet(angle=90., inner=1.5, pitch=40., edge=edge, return_angle=90.)
            left = panels["end"][0][0]
            panels["end"] = ((left, 0.), (edge, 0.), (edge, 12.5), (left, 12.5))
            outline = ((-117.8,-12.5), (left,-12.5), *panels["end"][:-1], (-117.8,12.5))
            pose = compute_machine_pose(state, "B02", phase="APPROACH", support_plane_zm=3., reverse_axis=True)
            faces = build_sheet_preview_faces(state, panels, "B02", None, machine_placement=pose)
            ws = NS(backgauge_model=None, session=NS(fold_state=state, controller=NS(has_stages=False)))
            gauge = gauge_for_pdf(ws, 0, NS(bend_id="B02"), faces, 0.)
            self.assertAlmostEqual(gauge.stop.s_mm, span)
            edges = contact.locate_gauged_edges(state, outline, faces, pose, gauge, None)
            state.set_angle("B02", 90.)
            self.assertEqual(contact.folded_edge_length(state, "B02", edges), outside)

    def test_local_outside_without_stop(self):
        from freecad.bendseq.core.kinematics2d.flange_geometry import local_flange, outside_dimension
        from freecad.bendseq.ui.pdf_dimensions import flange_section
        for pitch, angle, expected in ((9.30121661875454, -90., 12.),
                                       (22.30121661875452, 90., 25.),
                                       (19.30121661875452, 90., 22.)):
            for fixed in ("center", "end"):
                state, _, panels = _sheet(angle=90., pitch=pitch, return_angle=angle, fixed=fixed)
                flange = local_flange(state, panels, "B01")
                self.assertAlmostEqual(flange.pitch, pitch)
                state.set_angle("B01", 90.)
                self.assertEqual(outside_dimension(state, "B01", flange), (None, None))
                state.set_angle("B02", angle)
                length, ref = outside_dimension(state, "B01", flange)
                self.assertEqual(length, expected)
                for reverse in (True, False):
                    pose = compute_machine_pose(state, "B01", phase="BOTTOM", support_plane_zm=2.5,
                                                reverse_axis=reverse)
                    faces = build_sheet_preview_faces(state, panels, "B01", None, machine_placement=pose)
                    self.assertAlmostEqual(flange_section(faces, pose, ref, length)[1], expected)

    def test_local_prebend_and_free_edge(self):
        from freecad.bendseq.core.kinematics2d.flange_geometry import local_flange, outside_dimension
        for t, inner, k, angle in ((1.5, 1., .31, 90.), (.8, 2., .45, -120.), (3., 4., .4, 65.)):
            state, _, panels = _sheet(t=t, inner=inner, k=k, angle=-angle, pitch=40.,
                                      return_angle=angle, edge=66.07060830937726)
            flange = local_flange(state, panels, "B02")
            self.assertIsNone(flange.neighbour)
            for stage in (angle/2, angle):
                state.set_angle("B02", stage)
                phi = radians(abs(stage))
                want = flange.pitch + (inner+t)*tan(phi/2) - (inner+k*t)*phi/2
                length, _ = outside_dimension(state, "B02", flange)
                self.assertEqual(length, round(want, 2))
                if stage == 90.:
                    self.assertEqual(length, 27.42)

    def test_step_and_skew_need_review(self):
        from freecad.bendseq.core.kinematics2d.flange_geometry import local_flange, outside_dimension
        state, _, panels = _sheet(pitch=40., return_angle=90.)
        state.set_angle("B02", 90.)
        a = panels["end"][0][0]
        for step in ((), ((50., 0.), (55., 0.))):
            panels["end"] = ((a,-12.5), (50.,-12.5), *step, (55.,12.5), (a,12.5))
            flange = local_flange(state, panels, "B02")
            self.assertTrue(flange.variable)
            self.assertEqual(outside_dimension(state, "B02", flange), (None, None))

    def test_short_return_with_chamfers_uses_shared_section(self):
        from freecad.bendseq.core.kinematics2d.flange_geometry import local_flange, outside_dimension
        from freecad.bendseq.commands.part_session import LoadedPartSession
        from freecad.bendseq.core.kinematics2d.flange_die_check import assess_flanges
        pitch = 9.30121661875454
        state, _, panels = _sheet(angle=90., pitch=pitch, return_angle=-90.)
        a, b = panels["middle"][0][0], panels["middle"][1][0]
        panels["middle"] = ((a,-12.5), (b,-6.), (b,6.), (a,12.5))
        session = LoadedPartSession("test", None, None, state.graph, panels, state.fixed_panel, state)
        flange = session.local_flanges["B01"]
        self.assertAlmostEqual(flange.pitch, pitch)
        self.assertEqual(flange.neighbour, "B02")
        check = assess_flanges(session, None)
        self.assertAlmostEqual(check["dimensions_mm"]["B01"], pitch)
        state.set_angle("B02", -90.)
        state.set_angle("B01", 90.)
        self.assertEqual(outside_dimension(state, "B01", flange)[0], 12.)

    def test_return_face_includes_thickness_and_radius_despite_relief(self):
        from freecad.bendseq.core.kinematics2d.gauge_preview import centered_gauge_stations, gauge_rear_envelope_from_faces
        for t, inner, k in ((1.5, 1., .31), (2., .8, .45)):
            pitch = 9.30121661875454
            state, _, panels = _sheet(angle=90., pitch=pitch, return_angle=-90., edge=pitch+8.65,
                                      t=t, inner=inner, k=k)
            left = panels["end"][0][0]
            panels["end"] = ((left,-10.), (pitch+8.65,-10.), (pitch+8.65,10.), (left,10.))
            # The narrow tangent beside a trimmed return is not the seating face.
            state.set_angle("B02", -90.)
            pose = compute_machine_pose(state, "B01", phase="APPROACH",
                                        support_plane_zm=inner+t, reverse_axis=True)
            faces = build_sheet_preview_faces(state, panels, "B01", None, machine_placement=pose)
            stations = centered_gauge_stations(faces, 2, window=(-12.5,12.5))
            self.assertEqual(len(stations), 2)
            for x in stations:
                stop = gauge_rear_envelope_from_faces(faces, x)
                self.assertAlmostEqual(stop[0], pitch-state.bends["B02"].bend_zone.half_width_mm+inner+t)

    def test_slots_do_not_remove_the_outer_dimension(self):
        from freecad.bendseq.core.kinematics2d.flange_geometry import local_flange, outside_dimension
        pitch = 13.301216618754523
        edge = pitch+13.650608309377262
        state, _, panels = _sheet(angle=90., pitch=pitch, return_angle=90., edge=edge)
        def contour(x):
            return ((x,-12.5), (edge,-12.5), (edge,-6.), (edge-7.65,-6.),
                    (edge-7.65,-4.), (edge,-4.), (edge,4.), (edge-7.65,4.),
                    (edge-7.65,6.), (edge,6.), (edge,12.5), (x,12.5))
        panels["end"] = contour(panels["end"][0][0])
        flange = local_flange(state, panels, "B02", outline=contour(-117.8))
        self.assertFalse(flange.variable)
        self.assertEqual(round(flange.pitch, 2), 13.65)
        state.set_angle("B02", 90.)
        self.assertEqual(outside_dimension(state, "B02", flange)[0], 15.)

    def test_numbered_unfold_is_not_replaced_by_another_body(self):
        from freecad.bendseq.commands.part_session import resolve_selected_unfold
        first = NS(Name="Body_Unfold", baseObject=(NS(Name="Body"), ("Face1",)))
        second = NS(Name="Body001_Unfold001", baseObject=(NS(Name="Body001"), ("Face1",)))
        sketch = NS(Name="Body001_Unfold001_Sketch_Bends002")
        doc = NS(Objects=[first,second,sketch])
        for obj in (second, sketch):
            self.assertEqual(resolve_selected_unfold(doc, [obj]), second.Name)

    def test_flat_neighbour_dimension_stops_at_real_edge_in_both_poses(self):
        from freecad.bendseq.core.kinematics2d.flange_geometry import local_flange, outside_dimension
        from freecad.bendseq.ui.pdf_dimensions import flange_section
        state, _, panels = _sheet(angle=-45., return_angle=45., pitch=7.61507440344452,
                                  edge=17.15484465220045)
        flange = local_flange(state, panels, "B01")
        state.set_angle("B01", -45.)
        length, ref = outside_dimension(state, "B01", flange, panels=panels)
        self.assertEqual(length, 17.62)
        for reverse in (False, True):
            pose = compute_machine_pose(state, "B01", phase="BOTTOM", support_plane_zm=2.5,
                                        reverse_axis=reverse, desired_midpoint_xm=-100.)
            faces = build_sheet_preview_faces(state, panels, "B01", None, machine_placement=pose)
            self.assertEqual(round(flange_section(faces, pose, ref, length)[1], 2), length)
        # A missing strip of material cannot be crossed.
        self.assertEqual(outside_dimension(state, "B01", flange,
                                           panels=dict(panels, end=_rectangle(11.,17.))), (None,None))
        state.set_angle("B02", 45.)
        self.assertEqual(outside_dimension(state, "B01", flange, panels=panels)[0], 8.54)

    def test_narrow_corner_relief_does_not_replace_return(self):
        from freecad.bendseq.core.kinematics2d.flange_geometry import local_flange, outside_dimension
        state, _, panels = _sheet(angle=90., pitch=19.30121661875452, return_angle=90.)
        h = state.bends["B01"].bend_zone.half_width_mm
        panels["center"] = ((-1.35,-12.5),(-h,-12.5),(-h,12.5),(-100.,12.5),
                            (-100.,-11.),(-1.35,-11.))
        flange = local_flange(state, panels, "B01")
        self.assertEqual(flange.neighbour, "B02")
        state.set_angle("B02", 90.)
        state.set_angle("B01", 90.)
        self.assertEqual(outside_dimension(state, "B01", flange, panels=panels)[0], 22.)

    def test_stop_witness_tracks_material_not_high_finger_centre(self):
        from freecad.bendseq.ui.pdf_dimensions import stop_section
        state, _, panels = _sheet(angle=90., pitch=40., edge=55., return_angle=90.)
        pose = compute_machine_pose(state, "B02", phase="APPROACH", support_plane_zm=2.5,
                                    reverse_axis=True)
        faces = build_sheet_preview_faces(state, panels, "B02", None, machine_placement=pose)
        for distance, expected in ((15., .75), (17., 7.)):
            gauge = PdfGauge(BackgaugePosition2D(distance, 7.), (-5., 5.))
            self.assertAlmostEqual(stop_section(faces, gauge)[3], expected)
