from unittest import TestCase
from types import SimpleNamespace as NS
from freecad.bendseq.integration.flat_input import Drawing, active_input, layer_angle


class FlatInput(TestCase):
    def test_explicit_layer_angles(self):
        for layer,value in (("BEND_UP_90",90),("BEND_DOWN_45,5",-45.5),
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
