"""Public Auto Tooling and Mesh commands use different tool selection contracts."""
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch

from freecad.bendseq.commands import auto_tooling as auto, workspace_commands
from freecad.bendseq.commands.mesh_review import mesh_review_mixin
from freecad.bendseq.core.kinematics2d.tooling_assembly import ToolAssembly
from freecad.bendseq.core.kinematics2d.mesh_sequence_screen import run_inline


class IndependentModes(TestCase):
    def setUp(self):
        self.steps = [NS(operation_id=b,bend_id=b) for b in ("B01","B02")]
        self.session = NS(controller=NS(operation_steps=self.steps,has_stages=False),
                          bend_order=("B01","B02"),
                          fold_state=NS(bends={b:NS(axis_xyz=((0,0,0),(50,0,0))) for b in ("B01","B02")}))
        def profile(name, kind):
            return NS(tool_id=name,name=name,kind=kind,validation_status=auto.ValidationStatus.GEOMETRY_VERIFIED)
        self.old = auto.ToolingSetup2D(punch=profile("old_P",auto.ToolKind.PUNCH),
            die=profile("old_D",auto.ToolKind.DIE),match_active_bend_length=False,
            station_xm_mm=100.,length_override_mm=90.,die_length_override_mm=120.,
            tool_assembly=ToolAssembly(50.,((50.,150.),),((0.,200.),),()),
            virtual_segments=(),station_layout=NS(original=True))
        self.punch, self.die = profile("new_P",auto.ToolKind.PUNCH),profile("new_D",auto.ToolKind.DIE)
        self.new = auto.ToolingSetup2D(punch=self.punch,die=self.die,match_active_bend_length=True,
             active_bend_length_mm=50.,virtual_segments=(((50.,"",0.),),((50.,"",0.),)))
        cls = mesh_review_mixin(None,None,None,Mock(),Mock(),Mock())
        p = self.panel = cls()
        p.session = self.session
        p.tooling_setup = self.old
        p.tool_library = NS(list_tools=lambda:(self.punch,self.die))
        p._operation_overrides = {"B01":self.old,"B02":self.old}
        p._auto_plan = None
        p._automatic_loading = {}
        p._manual_operation_orientation_overrides = {}
        p._manual_orientation_overrides = {}
        p._fast_advisory_orientation_keys = set()
        p._manual_sequence_prefix = self.session.bend_order
        p._effective_operation_orientation_map = lambda: {"B01":False,"B02":False}
        p._tool_plan_key = lambda: "stable"
        p._station_tools = p._operation_tools  # avoid implicit global station on synthetic rows
        p._virtual_clamps = lambda:None
        p._backgauge_preview_cache = {}
        p.backgauge_model = None
        p.status = Mock()
        p.status.text.return_value = "checking"
        p._set_collision_views = Mock()
        p._set_task_result = Mock()
        p._publish_mesh_evidence = Mock()
        p._mesh_collision_identity = "evidence"
        p._update_operations_visual_state = Mock()
        p._update_3d_preview = Mock()
        p._program_pages = ()
        p._task_progress_busy = False
        p.timer = NS(isActive=lambda:False)
        self.cycle = NS(tooling=self.old,manual_tooling=self.old,
                        loading_orientation_by_bend={"B01":False,"B02":False},
                        assisted_retract_preview_bends={"B01","B02"},
                        bind_operation_tools=Mock())
        p._ensure_press_cycle_controller = lambda:self.cycle

    def test_public_actions_start_distinct_handlers(self):
        with patch.object(workspace_commands,"_loaded_workspace",return_value=self.panel),              patch.object(self.panel,"_run_auto_tooling") as pick,              patch.object(self.panel,"_run_mesh_sequence_check") as check:
            workspace_commands.AutoToolingCommand().Activated()
            pick.assert_called_once_with()
            check.assert_not_called()
            workspace_commands.MeshCheckCommand().Activated()
            check.assert_called_once_with()
            self.assertEqual(pick.call_count,1)

    def test_auto_run_rejects_stale_source_not_previous_missing_pair(self):
        from freecad.bendseq.bcode import workspace
        box=Mock()
        with patch.object(workspace,"assignments",side_effect=ValueError("old tool missing")) as previous,              patch("freecad.bendseq.commands.screen_job.start_screen_job") as start,              patch("freecad.bendseq.commands.collision_identity.verify_source") as verify:
            auto.run(self.panel,None,NS(QMessageBox=box))
            previous.assert_not_called()
            verify.assert_called_once_with(self.panel)
            start.assert_called_once()
            verify.side_effect = ValueError("source changed")
            auto.run(self.panel,None,NS(QMessageBox=box))
            self.assertEqual(start.call_count,1)
            box.warning.assert_called_once()

    def run_selection(self, *, reject_second=False, abort=False, steps=None):
        screened=[]
        def build(base,punch,die,length,*args,**kwargs):
            self.assertIsNone(base.punch)
            self.assertIsNone(base.die)
            self.assertIsNone(base.tool_assembly)
            self.assertIsNone(base.station_layout)
            self.assertIsNone(base.length_override_mm)
            self.assertEqual(base.station_xm_mm,0.)
            self.assertTrue(base.match_active_bend_length)
            self.assertEqual((punch,die),(self.punch,self.die))
            return replace(self.new)
        def screen(session,cycle,ops,operation_tools,**kwargs):
            op,=ops
            screened.append((op,operation_tools[op]))
            self.assertIs(operation_tools[op].punch,self.punch)
            self.assertFalse(cycle.assisted_retract_preview_bends)
            yield None
            hits=[dict(tool="punch",operation=op,bend=op,phase="BENDING")] if reject_second and op=="B02" else []
            return dict(samples=15,pending=[],unresolved=[],unassigned=[],findings=hits,conditional_findings=[],reason="")
        job=Mock()
        if abort:
            job.before_commit.side_effect=ValueError("changed/cancelled")
        with patch.object(auto,"candidate_setup",side_effect=build),              patch.object(auto,"mesh_steps",side_effect=screen),              patch("freecad.bendseq.core.kinematics2d.virtual_segments.inventory",return_value=("NO_SIDECAR","",())),              patch("freecad.bendseq.commands.collision_identity.catalogue_revision",return_value="catalogue"),              patch("freecad.bendseq.ui.mesh_preferences.mesh_defaults",return_value=(60,.001)),              patch("freecad.bendseq.ui.mesh_preferences.shortfall_limits",return_value=(0.,0.)),              patch("freecad.bendseq.bcode.checkpoint.checkpoint"):
            gen=auto._run_selection(self.panel,NS(Qt=NS(PlainText=1)),NS(QMessageBox=Mock()),
                                    "Auto",self.steps if steps is None else steps,job)
            if abort:
                with self.assertRaisesRegex(ValueError,"changed/cancelled"):
                    run_inline(gen)
            else:
                run_inline(gen)
        return screened

    def test_full_search_replaces_pinned_tools_and_checks_each_operation(self):
        screened=self.run_selection()
        self.assertEqual({op for op,_ in screened},{"B01","B02"})
        self.assertFalse(self.panel._operation_overrides)
        self.assertEqual({op:s.punch.tool_id for op,s in self.panel._operation_tools().items()},
                         {"B01":"new_P","B02":"new_P"})
        self.assertTrue(all(v[0]=="clear" for v in self.panel._operation_checks.values()))
        self.assertEqual(self.panel._set_task_result.call_args.args[1],"done")
        self.assertFalse(self.cycle.assisted_retract_preview_bends)
        self.assertIs(self.panel.tooling_setup,self.old)  # global selector unchanged

    def test_existing_library_pair_is_a_candidate_not_a_constraint(self):
        old_p, old_d = self.old.punch, self.old.die
        tested=[]
        def screen(session,cycle,ops,operation_tools,**kwargs):
            setup=operation_tools[ops[0]]
            tested.append((setup.punch.tool_id,setup.die.tool_id))
            blocked=(setup.punch is old_p or setup.die is old_d)
            return dict(samples=15,pending=[],unresolved=[],unassigned=[],
                        findings=[dict(tool="punch")] if blocked else [],conditional_findings=[])
        with patch.object(auto,"screen_mesh_sequence",side_effect=screen):
            selected,blocked,errors=auto.select_tools(self.session,self.cycle,self.steps,
                (old_p,self.punch,old_d,self.die),30,.001,lambda *_:None,
                search_base=auto.independent_search_base(self.old))
        self.assertIn(("old_P","old_D"),tested)
        self.assertIn(("new_P","new_D"),tested)
        self.assertFalse(blocked or errors)
        self.assertTrue(all(s.punch is self.punch and s.die is self.die for s in selected.values()))
        self.assertTrue(all(s.station_layout is None and s.tool_assembly is None for s in selected.values()))

    def test_partial_failure_retains_manual_pair_with_warning_not_clear_or_collision(self):
        self.run_selection(reject_second=True)
        self.assertEqual(set(self.panel._operation_overrides),{"B02"})
        self.assertIs(self.panel._operation_tools()["B02"],self.old)
        self.assertEqual(self.panel._operation_tools()["B01"].punch.tool_id,"new_P")
        self.assertEqual(self.panel._operation_checks["B01"][0],"clear")
        self.assertEqual(self.panel._operation_checks["B02"][0],"warning")
        self.assertEqual(self.panel._set_task_result.call_args.args[1],"warning")
        self.assertEqual(self.cycle.assisted_retract_preview_bends,{"B02"})

    def test_cancel_or_changed_inputs_leave_pins_and_plan_untouched(self):
        original=self.panel._operation_overrides
        self.run_selection(abort=True)
        self.assertIs(self.panel._operation_overrides,original)
        self.assertIsNone(self.panel._auto_plan)
        self.assertEqual(self.cycle.assisted_retract_preview_bends,{"B01","B02"})

    def test_failed_search_without_winners_keeps_existing_plan_exactly(self):
        existing=("stable",{"B01":self.new},{"B01":self.new})
        self.panel._auto_plan=existing
        original=self.panel._operation_overrides
        retained=auto.commit_independent_selection(self.panel,self.cycle,self.steps,{}, {}, {}, set())
        self.assertEqual(retained,{"B01","B02"})
        self.assertIs(self.panel._auto_plan,existing)
        self.assertIs(self.panel._operation_overrides,original)

    def test_plain_mesh_uses_current_assignment_without_auto_selection(self):
        # The real native Mesh entry passes applied tools to mesh_steps,
        # not to the library search; do not mutate the plan to make a check.
        tools=dict(self.panel._operation_overrides)
        calls=[]
        def screen(*args,**kwargs):
            calls.append(kwargs["operation_tools"])
            yield None
        with patch("freecad.bendseq.bcode.workspace.assignments",return_value=tools) as assigned,              patch("freecad.bendseq.commands.collision_identity.verify_source"),              patch("freecad.bendseq.ui.mesh_preferences.mesh_defaults",return_value=(60,.001)),              patch("freecad.bendseq.core.kinematics2d.mesh_sequence_screen.mesh_steps",side_effect=screen),              patch.object(auto,"_selection_steps") as select:
            with patch.object(self.panel,"_current_mesh_evidence",return_value=False):
                gen=self.panel._mesh_check_steps(Mock())
                next(gen)
                gen.close()
        assigned.assert_called_once_with(self.panel,verify=True)
        select.assert_not_called()
        self.assertEqual(calls,[tools])
        self.assertIs(self.panel._operation_overrides["B01"],self.old)
        self.assertIs(self.panel._operation_overrides["B02"],self.old)


    def test_auto_and_mesh_use_same_existing_noncanonical_sequence(self):
        # A reordered or restored plan may have no explicit flat-view prefix.
        # Neither command may require clicking all bend lines a second time.
        from freecad.bendseq.commands.operation_scope import selected_operations
        self.session.controller.operation_steps = list(reversed(self.steps))
        self.session.bend_order = ("B02", "B01")
        for prefix,expected in (((),("B02","B01")),(("B02",),("B02",)),(("B02","B01"),("B02","B01"))):
            with self.subTest(prefix=prefix):
                self.panel._manual_sequence_prefix = list(prefix)
                box=Mock()
                with patch("freecad.bendseq.commands.collision_identity.verify_source"), \
                     patch("freecad.bendseq.commands.screen_job.start_screen_job") as start, \
                     patch.object(auto,"_run_selection") as search:
                    auto.run(self.panel,None,NS(QMessageBox=box))
                    start.assert_called_once()
                    self.assertEqual(start.call_args.args[4],len(expected))
                    start.call_args.args[5](Mock())
                    self.assertEqual(tuple(s.operation_id for s in search.call_args.args[4]),expected)
                    box.warning.assert_not_called()
                calls=[]
                def screen(session,cycle,operations,**kwargs):
                    calls.append(operations)
                    yield None
                with patch("freecad.bendseq.bcode.workspace.assignments",return_value=self.panel._operation_overrides), \
                     patch("freecad.bendseq.commands.collision_identity.verify_source"), \
                     patch("freecad.bendseq.ui.mesh_preferences.mesh_defaults",return_value=(60,.001)), \
                     patch("freecad.bendseq.core.kinematics2d.mesh_sequence_screen.mesh_steps",side_effect=screen), \
                     patch.object(self.panel,"_current_mesh_evidence",return_value=False):
                    gen=self.panel._mesh_check_steps(Mock())
                    next(gen)
                    gen.close()
                self.assertEqual(calls,[expected])
                self.assertEqual(tuple(self.panel._manual_sequence_prefix),prefix)
                self.assertEqual(self.session.bend_order,("B02","B01"))
                self.assertEqual(tuple(s.operation_id for s in selected_operations(self.session,prefix)),expected)

    def test_partial_auto_keeps_unsearched_assignments_and_no_false_all_clear(self):
        # The second row is an earlier automatic assignment rather than a pin.
        other=replace(self.old)
        self.panel._operation_overrides={"B01":self.old}
        self.panel._auto_plan=("stable",{"B02":other},{"B02":other})
        self.panel._manual_sequence_prefix=["B01"]
        screened=self.run_selection(steps=self.steps[:1])
        self.assertEqual({op for op,_ in screened},{"B01"})
        self.assertIs(self.panel._operation_tools()["B02"],other)
        self.assertIs(self.panel._operation_tools(playback=True)["B02"],other)
        self.assertEqual(tuple(self.panel._operation_checks),("B01",))
        self.assertEqual(self.panel._set_task_result.call_args.args[1],"warning")
        self.assertIn("1",self.panel._set_task_result.call_args.args[2])
        self.assertIn("2",self.panel._set_task_result.call_args.args[2])
        self.assertEqual(self.panel._manual_sequence_prefix,["B01"])

    def test_staged_order_authoritative_and_stale_prefix_rejected(self):
        from freecad.bendseq.commands.operation_scope import selected_operations
        self.session.controller.operation_steps=[NS(operation_id="B01.1",bend_id="B01"),
                                                 NS(operation_id="B02",bend_id="B02"),
                                                 NS(operation_id="B01.2",bend_id="B01")]
        self.session.controller.has_stages=True
        self.assertEqual([s.operation_id for s in selected_operations(self.session,("B02",))],
                         ["B01.1","B02","B01.2"])
        self.session.controller.has_stages=False
        self.session.controller.operation_steps=self.steps
        self.panel._manual_sequence_prefix=["B02"]
        box=Mock()
        with patch("freecad.bendseq.commands.collision_identity.verify_source"), \
             patch("freecad.bendseq.commands.screen_job.start_screen_job") as start:
            auto.run(self.panel,None,NS(QMessageBox=box))
            start.assert_not_called()
            box.warning.assert_called_once()
        with self.assertRaises(ValueError):
            selected_operations(self.session,("B02",))

    def test_nonempty_sequence_draft_committed_without_reselection(self):
        self.panel._manual_selection_enabled=True
        self.panel._manual_sequence_prefix=["B01"]
        def apply():
            self.panel._manual_selection_enabled=False
        self.panel._apply_sequence_edit_controls=Mock(side_effect=apply)
        box=Mock()
        with patch("freecad.bendseq.commands.collision_identity.verify_source"), \
             patch("freecad.bendseq.commands.screen_job.start_screen_job") as start:
            auto.run(self.panel,None,NS(QMessageBox=box))
            self.panel._apply_sequence_edit_controls.assert_called_once()
            self.assertEqual(start.call_args.args[4],1)
            box.warning.assert_not_called()
            self.assertEqual(self.panel._manual_sequence_prefix,["B01"])
            self.panel._manual_selection_enabled=True
            self.panel._manual_sequence_prefix=[]
            auto.run(self.panel,None,NS(QMessageBox=box))
            self.assertEqual(start.call_count,1)
            self.panel._apply_sequence_edit_controls.assert_called_once()
            box.warning.assert_called_once()

    def test_impossible_clamp_minimum_refuses_without_hypothetical_mesh(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from freecad.bendseq.core.geometry_backend.io.clamp_validator import ClampConfig
        from freecad.bendseq.core.kinematics2d.segment_assembly_planner import write_inventory
        with TemporaryDirectory() as root:
            for profile in (self.punch,self.die):
                path = Path(root) / profile.kind.value.lower() / (profile.tool_id + '.FCStd')
                path.parent.mkdir(parents=True,exist_ok=True)
                path.touch()
                profile.source_file = str(path)
                write_inventory(path,[dict(length_mm=100,quantity=2)])
            self.panel._virtual_clamps = lambda: ClampConfig.from_defaults((-200.,0.,200.))
            with patch.object(auto,"mesh_steps") as screen, \
                 patch("freecad.bendseq.commands.collision_identity.catalogue_revision",return_value="catalogue"), \
                 patch("freecad.bendseq.ui.mesh_preferences.mesh_defaults",return_value=(60,.001)), \
                 patch("freecad.bendseq.ui.mesh_preferences.shortfall_limits",return_value=(0.,0.)), \
                 patch("freecad.bendseq.bcode.checkpoint.checkpoint"):
                run_inline(auto._run_selection(self.panel,NS(Qt=NS(PlainText=1)),NS(QMessageBox=Mock()),
                                              "Auto",self.steps,Mock()))
            screen.assert_not_called()
            self.assertEqual(self.panel._operation_overrides,{"B01":self.old,"B02":self.old})
            self.assertTrue(all(state=="warning" for state,note in self.panel._operation_checks.values()))
            self.assertTrue(all(auto.tr("minimum_clamps_under_a_segment") in note
                                for state,note in self.panel._operation_checks.values()))

    def test_shared_time_budget_reaches_later_operations_and_preserves_checked_winner(self):
        clock=[0.]
        budgets=[]
        def screen(session,cycle,ops,operation_tools,**kwargs):
            budgets.append((ops[0],kwargs["budget_seconds"]))
            clock[0]+=3.
            return dict(samples=15,pending=[],unresolved=[],unassigned=[],findings=[],conditional_findings=[],reason="")
        with patch.object(auto,"perf_counter",side_effect=lambda:clock[0]), \
             patch.object(auto,"candidate_setup",side_effect=lambda *a,**k:replace(self.new)), \
             patch.object(auto,"screen_mesh_sequence",side_effect=screen), \
             patch("freecad.bendseq.core.kinematics2d.virtual_segments.inventory",return_value=("NO_SIDECAR","",())):
            selected,blocked,errors=auto.select_tools(self.session,self.cycle,self.steps,
                (self.punch,self.die),5,.001,lambda *_:None,
                search_base=auto.independent_search_base(self.old),deadline=5.)
        self.assertEqual([op for op,_ in budgets],["B01","B02"])
        self.assertLessEqual(budgets[0][1],2.5)
        self.assertLessEqual(budgets[1][1],2.)
        self.assertEqual(set(selected),{"B01","B02"})
        self.assertFalse(blocked or errors)

    def test_expired_global_search_retains_only_completed_operations(self):
        clock=[0.]
        screened=[]
        def screen(session,cycle,ops,operation_tools,**kwargs):
            screened.extend(ops)
            clock[0]=6. # unavoidable single native kernel call outlasted the limit
            return dict(samples=15,pending=[],unresolved=[],unassigned=[],findings=[],conditional_findings=[],reason="")
        with patch.object(auto,"perf_counter",side_effect=lambda:clock[0]), \
             patch.object(auto,"candidate_setup",side_effect=lambda *a,**k:replace(self.new)), \
             patch.object(auto,"screen_mesh_sequence",side_effect=screen), \
             patch("freecad.bendseq.core.kinematics2d.virtual_segments.inventory",return_value=("NO_SIDECAR","",())):
            selected,blocked,errors=auto.select_tools(self.session,self.cycle,self.steps,
                (self.punch,self.die),5,.001,lambda *_:None,
                search_base=auto.independent_search_base(self.old),deadline=5.)
        self.assertEqual(screened,["B01"])
        self.assertEqual(set(selected),{"B01"})
        self.assertIn("B02",errors)
        self.assertFalse(blocked)
