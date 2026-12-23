from unittest import TestCase
from types import SimpleNamespace as NS
from freecad.bendseq.integration.flat_input import Drawing, active_input, layer_angle


class FlatInput(TestCase):
    def test_explicit_layer_angles(self):
        for layer,value in (("BEND_UP_90",90),("BEND_DOWN_45,5",-45.5),
                            ("Body_Unfold_Sketch_Bends_DOWN_60",-60),("Bends001",None),
                            ("Fold -30°",-30),("B01",None),("90",None),
                            ("BEND_UP_-90",None),("BEND_180",None)):
            self.assertEqual(layer_angle(layer),value)

    def test_table(self):
        try:
            import FreeCAD, FreeCADGui
        except ImportError:
            self.skipTest("FreeCAD required")
        from freecad.bendseq.commands.workspace_runtime import _qt
        from freecad.bendseq.ui.flat_table import build_table
        C,G,W = _qt()
        app = W.QApplication.instance() or W.QApplication([])
        scene = W.QGraphicsScene()
        items = [scene.addLine(i,0,i,10) for i in range(2)]
        drawing = Drawing([((i,0),(i,10)) for i in range(2)],["a","b"],{0:90,1:-30})
        hidden = set()
        table,sync = build_table(C,G,W,drawing,items,hidden,lambda:None,
                                 lambda:sync(),lambda layer:True)
        sync()
        table.item(0,0).setCheckState(C.Qt.Unchecked)
        self.assertEqual(hidden,{0})
        spin = table.cellWidget(1,3)
        spin.setValue(-60)
        spin.editingFinished.emit()
        self.assertEqual(drawing.angles[1],-60)
        self.assertEqual(table.item(1,1).text(),"B01")
        table.close()

    def test_filtered_to_program(self):
        try:
            import FreeCAD, Part
        except ImportError:
            self.skipTest("FreeCAD required")
        from freecad.bendseq.integration.dxf_manual import build_session
        from freecad.bendseq.core.kinematics2d.tooling_25d import ToolingSetup2D
        from freecad.bendseq.bcode.generator import generate
        from freecad.bendseq.bcode.serializer import dumps
        from freecad.bendseq.bcode.parser import loads
        corners = [(0,0),(80,0),(80,50),(0,50),(0,0)]
        lines = list(zip(corners,corners[1:])) + [((x,0),(x,50)) for x in (20,40,60)]
        drawing = Drawing(lines,["cut"]*4+["bend","off","bend"],{4:90,5:30,6:-55})
        geometry,angles,profiles = active_input(drawing,{"cut","bend"},{4})
        session = build_session("part",geometry,angles,1.5,1.5,.4,profiles=profiles)
        panel = NS(session=session,tooling_setup=ToolingSetup2D(),backgauge_model=None,
                   _operation_tools=dict,_operation_overrides={},_effective_operation_orientation_map=dict,
                   _manual_operation_orientation_overrides={},_manual_orientation_overrides={},
                   _fast_advisory_orientation_keys=set())
        program = loads(dumps(generate(panel)))
        self.assertEqual([(o.bend,o.angle) for o in program.operations],[("B01",-55)])

        import tempfile
        from pathlib import Path
        from freecad.bendseq.integration.dxf_manual import add_flat_pattern
        from freecad.bendseq.integration import fcstd_session_store as store
        from freecad.bendseq.commands.part_session import build_part_session
        from freecad.bendseq.bcode.embedded import project
        from freecad.bendseq.core.kinematics2d.press_cycle import CycleConfig
        with tempfile.TemporaryDirectory() as folder:
            doc = FreeCAD.newDocument()
            try:
                group = add_flat_pattern(doc, session)
                doc.recompute()
                from freecad.bendseq.commands.project_storage import project_storage_mixin
                from freecad.bendseq.core.kinematics2d.press_cycle import CycleExecutionMode
                from freecad.bendseq.bcode.workspace import sync_views, current
                from unittest.mock import Mock
                panel.__dict__.update(
                    _recovery_ready=True, playing=False, _smbs_document_name=doc.Name,
                    _selected_operation_weights=lambda: NS(to_dict=dict), _operation_weights={},
                    _manual_sequence_prefix=list(session.bend_order), _manual_orientation_selection=lambda _: {},
                    _manual_orientation_by_bend={}, _manual_orientation_order=(),
                    _last_manual_sequence_report=None, _embedded_diagnostics_history=None,
                    _current_clamp_config=lambda: None, _virtual_clamps=lambda: None,
                    _project_clamp_config=None, retract_warning_checkbox=NS(isChecked=lambda: False),
                    _saved_full_sequences=[], cycle_config=CycleConfig(),
                    execution_mode=CycleExecutionMode.FULL_CYCLE)
                page = NS(editor=True, session=session, dirty=False, isVisible=lambda: True,
                          revision=None, guard=lambda f: f(), refresh=Mock(), kind="B-Code")
                panel._program_pages = [page]
                sync_views(panel)
                first = current(panel)
                sync_views(panel)
                page.refresh.assert_called_once()
                self.assertIs(current(panel), first)
                page.dirty = True
                panel._operation_weights["flip"] = 17.5
                panel._program_meta = {"material": "DC01"}
                sync_views(panel)
                page.refresh.assert_called_once()
                self.assertNotEqual(first, current(panel))
                snapshot = project_storage_mixin(None)._plan_snapshot(panel, doc)
                self.assertEqual(loads(snapshot["bcode"]), current(panel))
                snapshot["tooling"]["program_meta"] = {"material":"stale"}
                store.write_included_json(doc, snapshot)
                name = group.Name
                path = str(Path(folder) / "manual.FCStd")
                doc.saveAs(path)
                FreeCAD.closeDocument(doc.Name)
                doc = FreeCAD.openDocument(path)
                restored = build_part_session(doc, [doc.getObject(name)])
                saved = store.read_included_json(doc, name)
                result = store.decode_snapshot(store._json_bytes(project(saved, restored)))
                store.validate_restore(result, restored, doc)
                self.assertEqual(result["simulation"]["operation_weights"]["flip"], 17.5)
                self.assertEqual(result["tooling"]["program_meta"]["material"], "DC01")
                self.assertEqual(result["order"]["operation_steps"], [program.operations[0].step()])
                with self.assertRaises(ValueError):
                    project(dict(saved, bcode="BROKEN"), restored)
            finally:
                FreeCAD.closeDocument(doc.Name)
