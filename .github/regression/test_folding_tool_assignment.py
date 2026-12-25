"""Operation-local manual punch assignments remain portable and isolated."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from types import SimpleNamespace

from freecad.bendseq.bcode import dumps,loads
from freecad.bendseq.folding_brake.profile import FoldingProfile,FingerStock
from freecad.bendseq.folding_brake.segments import candidates,validate_layout,FingerLayout
from freecad.bendseq.folding_brake.tool_library import create_tool,ToolLibrary
from freecad.bendseq.folding_brake.program import generate,bound,rebase,TOOLS
from test_folding_brake import session


class FoldingToolAssignment(TestCase):
    def test_independent_snapshots_and_deduplication(self):
        s=session();s.controller.add_prebend("B01",30.,append=True)
        first,second=s.controller.operation_steps
        p=FoldingProfile()
        a=create_tool("Manual A",(FingerStock(100.,1),))
        b=create_tool("Manual B",(FingerStock(50.,2),),finger_height_mm=80.)
        la=next(candidates(p,100.,tool=a));lb=next(candidates(p,100.,tool=b))
        assigned={first.operation_id:la,second.operation_id:lb}
        program=generate(s,"Manual",p,assigned,"Mild steel")
        self.assertEqual(len(program.options[TOOLS]),2)
        self.assertEqual(bound(s,loads(dumps(program))),(p,assigned))
        self.assertEqual(FingerLayout.from_record(la.record()),la)
        with self.assertRaises(ValueError):
            validate_layout(p,replace(lb,lengths_mm=(100.,)),100.)
        same=generate(s,"Manual",p,{first.operation_id:la,second.operation_id:la},"Mild steel")
        self.assertEqual(len(same.options[TOOLS]),1)
        a2=replace(a,finger_height_mm=90.)
        revised=next(candidates(p,100.,tool=a2))
        versioned=generate(s,"Manual",p,{first.operation_id:la,second.operation_id:revised},"Mild steel")
        self.assertEqual(len(versioned.options[TOOLS]),2)
        self.assertEqual(bound(s,loads(dumps(versioned)))[1][first.operation_id].tool,a)
        # Local edit or deletion is never dereferenced when restoring a saved operation.
        with TemporaryDirectory() as folder:
            lib=ToolLibrary(Path(folder)/"manual.json")
            lib.save(a);lib.save(b);lib.save(a2,overwrite=True);lib.delete(b.id)
            self.assertEqual(bound(s,loads(dumps(program)))[1],assigned)
            self.assertEqual(lib.read(),{a.id:a2})

    def test_invalid_manual_tool_references_and_cnc_rejected(self):
        s=session();p=FoldingProfile();t=create_tool("Manual",(FingerStock(100,1),))
        layout=next(candidates(p,100.,tool=t));program=generate(s,"Manual",p,{"B01":layout},"Mild steel")
        op=program.operations[0];ref=op.setup['folding_layout']['tool_ref']
        with self.assertRaises(ValueError):
            dumps(replace(program,options={**program.options,TOOLS:{}}))
        altered=dict(program.options[TOOLS][ref],name="Modified")
        with self.assertRaises(ValueError):
            dumps(replace(program,options={**program.options,TOOLS:{ref:altered}}))
        with self.assertRaises(ValueError):
            dumps(replace(program,options={TOOLS:program.options[TOOLS]}))
        with self.assertRaises(ValueError):
            dumps(replace(program,operations=(replace(op,punch="P",die="D"),)))
        legacy=generate(s,"Manual",p,{"B01":next(candidates(p,100.))},"Mild steel")
        self.assertNotIn(TOOLS,legacy.options)
        self.assertEqual(bound(s,loads(dumps(legacy)))[1]["B01"].tool,None)

    def test_rebase_preserves_only_matching_operation_tool(self):
        s=session();p=FoldingProfile();t=create_tool("Manual",(FingerStock(100.,1),))
        layout=next(candidates(p,100.,tool=t));program=generate(s,"Manual",p,{"B01":layout},"Mild steel")
        s.controller.add_prebend("B01",30.,append=True)
        recovered=rebase(s,loads(dumps(program)))
        self.assertNotIn(TOOLS,recovered.options)
        self.assertTrue(all('folding_layout' not in op.setup for op in recovered.operations))
