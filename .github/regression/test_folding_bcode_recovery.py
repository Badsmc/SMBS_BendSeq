"""Both machine snapshots round-trip independently, including local recovery."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch

from freecad.bendseq.bcode import dumps, loads, Operation, Program
from freecad.bendseq.bcode.generator import signature, legacy_signature
from freecad.bendseq.bcode.storage import migrate
from freecad.bendseq.folding_brake import storage
from freecad.bendseq.folding_brake.program import generate, bound
from freecad.bendseq.folding_brake.profile import FoldingProfile
from freecad.bendseq.folding_brake.segments import candidates
from test_folding_brake import session


class FoldingRecovery(TestCase):
    def test_exact_legacy_roundtrip_preserves_setup_but_wrong_kfactor_rejected(self):
        s=session();profile=FoldingProfile();layout=next(candidates(profile,100))
        original=generate(s,"Manual",profile,{"B01":layout})
        old=replace(original,geometry=legacy_signature(s),kfactor=original.kfactor+1e-10)
        upgraded=migrate(loads(dumps(old)),s)
        self.assertEqual(upgraded.geometry,signature(s))
        self.assertEqual(bound(s,upgraded),(profile,{"B01":layout}))
        wrong=replace(old,kfactor=.5)
        self.assertEqual(migrate(wrong,s),wrong)
        with self.assertRaises(ValueError):bound(s,migrate(wrong,s))
        unknown=replace(old,geometry="9"*64)
        self.assertEqual(migrate(unknown,s),unknown)

    def test_explicit_save_failure_does_not_remove_snapshot_protection(self):
        from freecad.bendseq.folding_brake.workspace import FoldingWorkspace
        s=session()
        box=NS(Yes=1,No=2,question=Mock(return_value=1))
        mode=NS(panel=NS(_manual_selection_enabled=False),qt=NS(QMessageBox=box),
                protected_snapshot=True,sync_steps=Mock(),session=s,name="Manual",
                profile=FoldingProfile(),layouts={},virtual=False,pending={},
                obj=object(),dirty=True,fail=Mock())
        with patch("freecad.bendseq.commands.collision_identity.verify_source"), \
             patch("freecad.bendseq.folding_brake.workspace.stage",side_effect=OSError("write failed")) as stage:
            self.assertFalse(FoldingWorkspace.save(mode))
            self.assertTrue(mode.protected_snapshot)
            self.assertTrue(mode.dirty)
            self.assertFalse(FoldingWorkspace.save(mode,quiet=True))
            self.assertEqual(stage.call_count,1)

    def test_failed_import_rolls_back_live_setup_and_prior_results(self):
        from freecad.bendseq.folding_brake.workspace import FoldingWorkspace
        s=session();profile=FoldingProfile();layout=next(candidates(profile,100))
        mode=NS(session=s,name="Manual",profile=profile,layouts={"B01":layout},
                virtual=False,pending={},dirty=False,protected_snapshot=False,
                reports={"B01":"existing proof"},rejected={},index=0,select=Mock(),save=Mock(return_value=False))
        def restore(program):
            mode.profile,mode.layouts=bound(s,program)
            mode.reports.clear();mode.rejected.clear();mode.dirty=False
        mode.restore=restore
        mode.invalidate=lambda:setattr(mode,"dirty",True)
        proposed=generate(s,"Manual",profile,{"B01":replace(layout,part_x_mm=5.,start_x_mm=-45.)})
        with self.assertRaises(ValueError):FoldingWorkspace.apply_program(mode,proposed)
        self.assertEqual(mode.layouts,{"B01":layout})
        self.assertEqual(mode.reports,{"B01":"existing proof"})
        self.assertFalse(mode.dirty)

    def test_native_preference_namespaces_do_not_cross(self):
        try:import FreeCAD as App
        except ImportError:self.skipTest("Native FreeCAD required")
        import uuid
        from freecad.bendseq.folding_brake import preferences as prefs
        parent=App.ParamGet("User parameter:BaseApp/Preferences/Mod")
        name="BendSeqRegression"+uuid.uuid4().hex
        root="User parameter:BaseApp/Preferences/Mod/"+name
        try:
            with patch.object(prefs,"ROOT",root):
                press=App.ParamGet(root+"/Simulation")
                mesh=App.ParamGet(root+"/Mesh")
                press.SetFloat("bend_rate_deg_s",160.)
                mesh.SetInt("BudgetSeconds",210)
                self.assertEqual(prefs.simulation_settings().bend_rate,160.)
                self.assertEqual(prefs.collision_settings().seconds,210)
                prefs.save_simulation(prefs.SimulationSettings(100.,120.,55.))
                prefs.save_collision(prefs.CollisionSettings(90,2.5))
                prefs.save_side_transparency(35)
                self.assertEqual(App.ParamGet(root+"/Simulation").GetFloat("bend_rate_deg_s"),160.)
                self.assertEqual(App.ParamGet(root+"/Mesh").GetInt("BudgetSeconds"),210)
                press.SetFloat("bend_rate_deg_s",80.)
                mesh.SetInt("BudgetSeconds",60)
                self.assertEqual(prefs.simulation_settings(),prefs.SimulationSettings(100.,120.,55.))
                self.assertEqual(prefs.collision_settings(),prefs.CollisionSettings(90,2.5))
                self.assertEqual(prefs.side_transparency(),35)
        finally:parent.RemGroup(name)

    def test_native_mixed_machine_save_reopen_recovery_and_failed_stage(self):
        try:import FreeCAD as App,Part
        except ImportError:self.skipTest("Native FreeCAD required")
        from freecad.bendseq.integration.dxf_manual import build_session, add_flat_pattern
        from freecad.bendseq.commands.part_session import build_part_session
        from freecad.bendseq.integration import fcstd_session_store as native
        from freecad.bendseq.core.kinematics2d.tooling_25d import ToolingSetup2D
        from freecad.bendseq.core.kinematics2d.press_cycle import CycleConfig
        from freecad.bendseq.commands.pressbrake_2d import _SMBSFCStdSaveObserver
        from freecad.bendseq.commands.project_storage import project_storage_mixin
        from freecad.bendseq.commands import plan_recovery
        from freecad.bendseq.bcode.embedded import project

        lines=[((0,0),(240,0)),((240,0),(240,100)),((240,100),(0,100)),((0,100),(0,0)),
               ((60,0),(60,100)),((150,0),(150,100))]
        s=build_session("Example",lines,{4:90,5:-90},1.5,2.,.4)
        doc=App.newDocument()
        with TemporaryDirectory() as folder:
            try:
                obj=add_flat_pattern(doc,s)
                name=obj.Name
                doc.recompute()
                # Old native CNC envelope contains no B-Code; preserve it
                # while a separate folding property is saved on the Unfold.
                prior=native.build_snapshot(s,doc,ToolingSetup2D(),CycleConfig(),
                                             "FULL_CYCLE",operation_weights={"flip":17.5})
                native.write_included_json(doc,prior)
                cnc_rev=plan_recovery.revision(doc,name)
                profile=FoldingProfile()
                layouts={step.operation_id:next(candidates(profile,100.)) for step in s.controller.operation_steps}
                original=generate(s,"Manual",profile,layouts)
                storage.stage(obj,s,original)
                saved_base=storage.revision(obj)
                filename=str(Path(folder)/"both.FCStd");doc.saveAs(filename)
                first=s.controller.operation_steps[0].operation_id
                changed=dict(layouts);changed[first]=replace(layouts[first],part_x_mm=5.,start_x_mm=-45.)
                edited=generate(s,"Manual",profile,changed)
                # Disable native Undo; an interrupted property verification
                # must still roll back both strings rather than corrupting
                # the previously saved folding program.
                doc.UndoMode=0
                with patch.object(storage,"read",side_effect=ValueError("injected")):
                    with self.assertRaises(ValueError):storage.stage(obj,s,edited)
                self.assertEqual(storage.revision(obj),saved_base)
                self.assertEqual(dumps(storage.read(obj,s)),dumps(original))
                storage.stage(obj,s,edited)
                self.assertEqual(plan_recovery.revision(doc,name),cnc_rev)
                panel=project_storage_mixin(None)()
                panel._activated_unfold=obj;panel.session=s
                panel._folding_recovery_base=saved_base;panel._folding_recovery=None
                with patch.object(plan_recovery,"freecad_user_directory",return_value=Path(folder)):
                    path=storage.recovery_path(doc,name)
                    panel._autosave_folding(doc)
                    record=storage.read_recovery(path)
                    previous=path.read_bytes()
                    with patch.object(storage.os,"replace",side_effect=OSError("interruption")):
                        with self.assertRaises(OSError):storage.write_recovery(path,dict(record,bcode=dumps(original)))
                    self.assertEqual(path.read_bytes(),previous)
                    self.assertEqual(len(list(path.parent.iterdir())),1)
                # Simulate closing without saving after automatic recovery.
                App.closeDocument(doc.Name);doc=App.openDocument(filename)
                obj=doc.getObject(name);r=build_part_session(doc,[obj])
                old=native.read_included_json(doc,name)
                native.validate_restore(old,r,doc)
                self.assertEqual(old["simulation"]["operation_weights"]["flip"],17.5)
                self.assertEqual(storage.revision(obj),saved_base)
                self.assertEqual(dumps(storage.read(obj,r)),dumps(original))
                recovered=storage.recovery_program(obj,r,record)
                self.assertEqual(bound(r,recovered)[1],changed)
                # Recovered folding data can be committed by native Save
                # from CNC without overwriting the CNC legacy snapshot.
                class Panel:pass
                host=Panel();host.session=r;host._activated_unfold=obj
                host._smbs_allow_auto_embed=False;host._smbs_document_name=doc.Name
                host._folding_recovery=record;host.status=Mock()
                observer=_SMBSFCStdSaveObserver(host)
                with patch("freecad.bendseq.commands.collision_identity.verify_source"):
                    App.addDocumentObserver(observer)
                    try:doc.save()
                    finally:App.removeDocumentObserver(observer)
                self.assertIsNone(host._folding_recovery)
                self.assertEqual(host._folding_recovery_base,storage.revision(obj))
                self.assertIsNone(storage.recovery_program(obj,r,record))
                # Cross-mode B-Code injection into the native press
                # attachment must be rejected before modifying the old plan.
                with self.assertRaises(native.EmbeddedSessionError):
                    native.write_included_json(doc,dict(old,bcode=dumps(recovered)))
                self.assertEqual(plan_recovery.revision(doc,name),cnc_rev)
                press=Program(tuple(Operation(step.operation_id,step.bend_id,step.target_angle_deg,
                                              stage=step.kind,pinned=False)
                                    for step in r.controller.operation_steps),
                              material="DC01",geometry=signature(r),options={"operation_weights":{"flip":27.5}})
                native.write_included_json(doc,dict(old,bcode=dumps(press)))
                self.assertEqual(bound(r,storage.read(obj,r))[1],changed)
                doc.save()
                App.closeDocument(doc.Name);doc=App.openDocument(filename)
                obj=doc.getObject(name);r=build_part_session(doc,[obj])
                snapshot=native.read_included_json(doc,name)
                native.validate_restore(snapshot,r,doc)
                self.assertEqual(project(snapshot,r)["simulation"]["operation_weights"]["flip"],27.5)
                self.assertEqual(bound(r,storage.read(obj,r))[1],changed)
                # An incompatible/tampered current snapshot cannot be
                # silently overwritten by an older local recovery file.
                obj.BendSeqFoldingSHA256="0"*64
                self.assertIsNone(storage.recovery_program(obj,r,record))
                with self.assertRaises(ValueError):storage.read(obj,r)
            finally:App.closeDocument(doc.Name)
