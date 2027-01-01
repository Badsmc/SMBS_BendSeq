"""Embedded FCStd project state and document binding."""
from __future__ import annotations

import math
from freecad.bendseq.ui.localization import tr
from freecad.bendseq.core.kinematics2d.developer_debug_log import (
    debug_event as _desktop_debug_event,
)
from freecad.bendseq.core.kinematics2d.press_cycle import (
    CycleConfig, CycleExecutionMode, CycleSimulationMode, PressCycleError,
)
from freecad.bendseq.core.kinematics2d.tooling_25d import ToolingError, ToolKind


def project_storage_mixin(_SMBSFCStdSaveObserver):
    class ProjectStorage:
        def _bound_smbs_document(self):
            """Never write SMBS data into a different active FCStd tab."""
            import FreeCAD as App

            if self.session is None or not self._smbs_document_name:
                raise RuntimeError(tr("load_a_sheetmetal_part_first"))
            document = App.getDocument(self._smbs_document_name)
            if document is None:
                raise RuntimeError(tr("the_selected_part_document_is_closed"))
            return document

        def _register_embedded_smbs_observer(self):
            import FreeCAD as App

            if self._smbs_fcstd_observer is not None:
                return
            observer = _SMBSFCStdSaveObserver(self)
            App.addDocumentObserver(observer)
            self._smbs_fcstd_observer = observer

        def _persist_manual_check_to_fcstd(self):
            """Embed manual results, saving the SAME FCStd, never JSON.

                No export dialog is allowed here. For an unsaved FreeCAD
                document, stage the included attachment and rely on native
                File → Save to choose the first FCStd filename.
                """
            document = self._bound_smbs_document()
            if not self._smbs_allow_auto_embed:
                raise RuntimeError(tr("smbs_json_was_not_embedded_in_the_fcstd",
                                      error=self._smbs_auto_embed_error))
            snapshot = self._write_embedded_smbs_json(document)
            self._embedded_diagnostics_history = snapshot["diagnostics"]
            _desktop_debug_event(
                "FCSTD_MANUAL_DIAGNOSTICS_STAGED",
                document_name=getattr(document, "Name", None),
                file_name=getattr(document, "FileName", None),
                manual_status=(
                    self._last_manual_sequence_report or {}
                ).get("status"),
                stored_sections=list(snapshot.get("diagnostics", {}).keys()),
            )
            filename = str(getattr(document, "FileName", "") or "")
            if filename:
                # FreeCAD itself writes PropertyFileIncluded into the
                # native FCStd archive, preserving all other objects.
                if document.save() is False:
                    raise RuntimeError(tr("smbs_json_was_not_embedded_in_the_fcstd", error=filename))
                _desktop_debug_event(
                    "FCSTD_MANUAL_DIAGNOSTICS_SAVED",
                    document_name=getattr(document, "Name", None),
                    path=filename,
                )
                return tr("result_saved_inside_fcstd") + filename
            _desktop_debug_event(
                "FCSTD_MANUAL_DIAGNOSTICS_PENDING_FIRST_SAVE",
                document_name=getattr(document, "Name", None),
            )
            return (
                tr("result_embedded_in_the_open_document_save_it_as")
            )

        def _write_embedded_smbs_json(self, document):
            """Stage a native included attachment without calling save()."""
            from ..integration.fcstd_session_store import write_included_json
            snapshot = self._plan_snapshot(document)
            archive = None
            if getattr(self, "_embed_portable_tools", False):
                from ..bcode.workspace import bindings
                from ..bcode.tool_references import reference, same_reference
                from ..integration.portable_assets import build
                if "bcode" not in snapshot:
                    raise ValueError("Portable tooling · complete the verified B-Code plan first")
                program, tools = bindings(self, verify_proof=True)
                archive, meta = build(program, tools, self.tooling_setup)
                snapshot["portable_assets"] = meta
                # Save a portable global binding only if that exact tool is
                # among the actual program assets. Keep legacy unused defaults.
                for kind in ("punch", "die"):
                    profile = getattr(self.tooling_setup, kind, None)
                    if profile is not None:
                        expected = program.tool_refs.get(kind, {}).get(profile.tool_id)
                        if expected is not None and same_reference(reference(profile), expected):
                            snapshot["tooling"][kind] = expected
                            if kind == "punch":
                                snapshot["tooling"]["global_punch_reversed"] = bool(
                                    getattr(profile, "punch_reversed", False))
                write_included_json(document, snapshot, portable_archive=archive)
            else:
                write_included_json(document, snapshot)
            from ..bcode.checkpoint import checkpoint
            checkpoint(self)
            return snapshot

        def apply_recovery_settings(self, enabled, timed, seconds):
            self._recovery_enabled = enabled
            self._recovery_timer.stop()
            if self._recovery_ready and enabled and timed:
                self._recovery_timer.start(seconds * 1000)

        def _autosave_folding(self, document):
            """Recover staged folding changes independently of CNC edits."""
            from ..folding_brake import storage
            obj=self._activated_unfold
            base=getattr(self,"_folding_recovery_base",None)
            current=storage.revision(obj)
            pending=getattr(self,"_folding_recovery",None)
            key=(base,current,id(pending))
            if key==getattr(self,"_folding_recovery_key",None):
                return
            path=storage.recovery_path(document,obj.Name)
            if path is None:return
            record=storage.recovery_snapshot(obj,self.session,base,pending)
            if record is not None:
                storage.write_recovery(path,record)
                _desktop_debug_event("FOLDING_PLAN_AUTOSAVED",document=document.Name,unfold=obj.Name)
            self._folding_recovery_key=key

        def _autosave_plan(self, *, closing_document=None):
            if (not getattr(self, "_recovery_enabled", True)
                    or not getattr(self, "_recovery_ready", False) or self.session is None
                    or self._task_progress_busy or self._staged_dnd_in_progress):
                _desktop_debug_event("PLAN_AUTOSAVE_SKIPPED",
                    enabled=getattr(self,"_recovery_enabled",True),
                    ready=getattr(self,"_recovery_ready",False),
                    busy=getattr(self,"_task_progress_busy",False),
                    dragging=getattr(self,"_staged_dnd_in_progress",False))
                return
            from . import plan_recovery as recovery
            try:
                key = recovery.edit_key(self)
                doc = closing_document if closing_document is not None else self._bound_smbs_document()
                if self._activated_unfold.Document != doc:
                    raise RuntimeError(tr("wrong_document_for_smbs_data"))
                folding_error=None
                # Do not back up a partial order draft or fail the CNC
                # snapshot merely because the folding recovery failed.
                if not getattr(self,"_manual_selection_enabled",False):
                    try:self._autosave_folding(doc)
                    except (ValueError,RuntimeError,OSError,AttributeError) as exc:folding_error=exc
                if key == self._recovery_key:
                    if folding_error is not None:raise folding_error
                    self._recovery_error = None
                    return
                path = recovery.location(doc, self._activated_unfold.Name)
                if path is None:
                    _desktop_debug_event("PLAN_AUTOSAVE_SKIPPED", reason="NO_FCSTD_PATH")
                    return
                snapshot = self._plan_snapshot(doc)
                recovery.save(path, snapshot, recovery.revision(doc, self._activated_unfold.Name))
                from ..bcode.checkpoint import checkpoint
                checkpoint(self)
                self._recovery_key = key
                self._plan_origin = "plan_backup"
                self._recovery_error = None
                _desktop_debug_event("PLAN_AUTOSAVED", document=doc.Name,
                                     unfold=self._activated_unfold.Name)
                if folding_error is not None:raise folding_error
            except Exception as exc:
                if getattr(self, "_recovery_error", None) != str(exc):
                    self._recovery_error = str(exc)
                    _desktop_debug_event("PLAN_AUTOSAVE_FAILED", error=str(exc))
                    self.status.setText(tr("automatic_json_saving_is_unavailable", error=exc))
                return False

        def _plan_snapshot(self, document):
            from ..integration.fcstd_session_store import build_snapshot

            if document is None or (
                str(getattr(document, "Name", ""))
                != str(self._smbs_document_name)
            ):
                raise RuntimeError(tr("wrong_document_for_smbs_data"))
            weights = self._selected_operation_weights()
            snapshot = build_snapshot(
                session=self.session,
                document=document,
                tooling=self.tooling_setup,
                cycle_config=self.cycle_config,
                execution_mode=self.execution_mode,
                manual_prefix=tuple(self._manual_sequence_prefix),
                orientation_by_bend=self._manual_orientation_selection(
                    self.session.bend_order
                ),
                manual_orientation_overrides=self._manual_orientation_overrides,
                operation_orientation_overrides=(
                    self._manual_operation_orientation_overrides
                ),
                fast_advisory_orientation_ids=(
                    self._fast_advisory_orientation_keys
                ),
                backgauge_model=self.backgauge_model,
                clamp_config=self._current_clamp_config(),
                orientation_source=(
                    "SELECTED_2D_CANDIDATE"
                    if self._manual_orientation_order == tuple(self.session.bend_order)
                    and set(self._manual_orientation_by_bend)
                    == set(self.session.bend_order)
                    else "AUTO_SHORT_REAR"
                ),
                manual_report=(
                    self._last_manual_sequence_report
                    if self._last_manual_sequence_report is not None
                    else (self._embedded_diagnostics_history or {}).get("manual")
                ),
                operation_weights=weights.to_dict(),
                retract_warning=self.retract_warning_checkbox.isChecked(),
                saved_sequences=self._saved_full_sequences,
            )
            from .operation_storage import capture
            snapshot["tooling"]["operations"] = capture(self)
            if getattr(self, "_program_meta", None):
                snapshot["tooling"]["program_meta"] = self._program_meta
            if callable(getattr(self, "_effective_operation_orientation_map", None)):
                from ..bcode.workspace import current
                from ..bcode.serializer import dumps
                try:
                    snapshot["bcode"] = dumps(current(self, verify_proof=True))
                except ValueError as exc:
                    # Incomplete stock must remain recoverable in the native draft.
                    _desktop_debug_event("BCODE_INCOMPLETE_DRAFT", reason=str(exc))
            return snapshot

        def _restore_embedded_smbs_json(self, document):
            """Only apply validated geometry/order; saved passes are history."""
            from freecad.bendseq.integration.fcstd_session_store import (
                EmbeddedSessionError, read_included_json,
                validate_restore, matches_tool_reference, read_portable_assets,
            )

            unfold = getattr(getattr(self, "_activated_unfold", None), "Name", None)
            payload = read_included_json(document, unfold)
            embedded_payload = payload
            self._plan_origin = "plan_file" if payload is not None else "plan_new"
            from . import plan_recovery as recovery
            from ..integration.fcstd_session_store import StaleGeometryError
            if getattr(self, "_activated_unfold", None) is not None:
                try:
                    path = recovery.location(document, self._activated_unfold.Name)
                    draft = recovery.read(path, recovery.revision(document, unfold))
                except (ValueError, OSError, TypeError, KeyError) as exc:
                    _desktop_debug_event("PLAN_RECOVERY_INVALID", error=str(exc))
                    draft = None
                if draft is not None and payload is not None:
                    # Prefer an exact embedded match to an obsolete local draft.
                    try:
                        validate_restore(draft, self.session, document)
                    except EmbeddedSessionError:
                        try:
                            validate_restore(payload, self.session, document)
                        except EmbeddedSessionError:
                            pass
                        else:
                            draft = None
                if draft is not None:
                    payload = draft
                    self._plan_origin = "plan_backup"
                    _desktop_debug_event("PLAN_RECOVERY_FOUND", document=document.Name)
            if payload is None:
                self._smbs_allow_auto_embed = True
                self._embedded_diagnostics_history = None
                return tr("no_saved_smbs_session_in_the_fcstd_file")
            try:
                order, prefix = validate_restore(payload, self.session, document)
            except StaleGeometryError as exc:
                if exc.changed != ("source_brep_sha256",):
                    raise
                from .workspace_runtime import _qt
                box = _qt()[2].QMessageBox
                if box.question(self, "PressBrakeSim", tr("recover_changed_solid"),
                                box.Yes | box.No, box.No) != box.Yes:
                    raise
                order, prefix = validate_restore(payload, self.session, document,
                                                 accept_brep_change=True)
                _desktop_debug_event("PLAN_BREP_CHANGE_ACCEPTED", document=document.Name)
            if "bcode" in payload:
                from ..bcode.embedded import project
                from ..integration.fcstd_session_store import decode_snapshot, _json_bytes
                payload = decode_snapshot(_json_bytes(project(payload, self.session,
                    validated_native_geometry=True)))
                order, prefix = validate_restore(payload, self.session, document,
                                                 accept_brep_change=True)
            # Load and verify the archive only after validating the plan and
            # geometry, before changing the live workspace. A newer recovery
            # draft may still resolve exact refs from its prior saved archive.
            self._portable_assets = read_portable_assets(document, unfold, embedded_payload)
            self._embed_portable_tools = self._portable_assets is not None
            self._compiled_bcode = None
            self._smbs_allow_auto_embed = True
            if self.timer.isActive() or self.playing:
                self._stop_timer()
            # A loaded FoldState must be clean before reordering; neither
            # recorded angles nor stale collision passes are replayed.
            self.session.reset_all_bends()
            self.session.set_bend_order(order)
            saved_steps = payload["order"].get("operation_steps", [])
            if saved_steps:
                self.session.controller.restore_operation_snapshot(saved_steps)
                _desktop_debug_event(
                    "STAGED_BEND_PLAN_RESTORED",
                    steps=self.session.controller.operation_snapshot(),
                )
            self._manual_sequence_prefix = list(prefix)
            saved_orientations = payload["order"].get("orientation_by_bend", {})
            # Old snapshots could contain an arbitrary checkbox override.
            # Recompute those. Preserve only a complete selected 2D pose.
            selected_pose = (
                payload["order"].get("orientation_source")
                == "SELECTED_2D_CANDIDATE"
                and set(saved_orientations) == set(order)
            )
            self._manual_orientation_order = tuple(order) if selected_pose else ()
            self._manual_orientation_by_bend = (
                {bid: saved_orientations[bid] for bid in order}
                if selected_pose else {}
            )
            self._manual_orientation_overrides = dict(
                payload["order"].get("manual_orientation_overrides", {})
            )
            self._manual_operation_orientation_overrides = dict(
                payload["order"].get("operation_orientation_overrides", {})
            )
            self._fast_advisory_orientation_keys = set(
                payload["order"].get("fast_advisory_orientation_ids", [])
            )
            # FCStd is authoritative for document-specific settings, not
            # the last machine options used for an unrelated project.
            saved_tooling = payload["tooling"]
            if "backgauge" in saved_tooling:
                config = saved_tooling["backgauge"]
                if config is None:
                    self.backgauge_model = None
                else:
                    from freecad.bendseq.core.kinematics2d.backgauge_2d import (
                        BackgaugeModel2D,
                    )
                    from dataclasses import replace as dataclass_replace
                    self.backgauge_model = dataclass_replace(
                        BackgaugeModel2D.from_dict(config),
                        part_label=self.session.part_label,
                    )
            if "clamps" in saved_tooling:
                config = saved_tooling["clamps"]
                if config is not None:
                    from freecad.bendseq.core.geometry_backend.io.clamp_validator import (
                        ClampConfig,
                    )
                    self._project_clamp_config = ClampConfig.from_dict(config)
                else:
                    self._project_clamp_config = None
            self._backgauge_preview_cache.clear()
            self._machine_gauge_envelope_cache = None
            self._ergonomic_loading_cache_key = None
            self._manual_preview_unverified = self.session.controller.has_stages
            self._manual_selection_enabled = False
            self._manual_preview_notice.setText(
                tr("prebend_finish_kinematic_simulation_collisions_not_checked")
                if self.session.controller.has_stages else
                tr("manual_preview_collisions_unchecked")
            )
            self._manual_preview_notice.setVisible(self.session.controller.has_stages)
            self._partial_preview_limit = None
            self._preview_only_planar_order = None
            self._last_manual_sequence_report = None
            self._manual_3d_verdicts.clear()
            self._manual_retract_verdicts.clear()
            self._clear_manual_check_feedback()
            self._conditional_bends_status.clear()
            self._embedded_diagnostics_history = payload["diagnostics"]
            self._saved_full_sequences = list(
                payload["order"].get("found_sequences", [])
            )

            warnings = []
            for key, kind in (
                ("punch", ToolKind.PUNCH), ("die", ToolKind.DIE)
            ):
                ref = payload["tooling"].get(key)
                if ref is None:
                    # The explicit saved selection of None is meaningful.
                    profile = None
                else:
                    try:
                        assets = getattr(self, "_portable_assets", None)
                        profile = assets.resolve(ref, kind) if assets is not None and "binding" in ref else None
                        if profile is None:
                            profile = self.tool_library.load_tool(ref["id"], kind, use_cache=False)
                        if key == "punch" and "global_punch_reversed" in payload["tooling"]:
                            from ..core.kinematics2d.punch_orientation import oriented_punch
                            profile = oriented_punch(profile, payload["tooling"]["global_punch_reversed"])
                        if not matches_tool_reference(profile, ref):
                            raise EmbeddedSessionError(
                                "Tool library profile changed: " + ref["id"]
                            )
                    except (ToolingError, EmbeddedSessionError,
                            OSError, KeyError, TypeError, ValueError) as exc:
                        # Never leave an automatically selected *different*
                        # tool looking as if the saved tool was restored.
                        if key == "punch":
                            self.tooling_setup.select_punch(None)
                        else:
                            self.tooling_setup.select_die(None)
                        warnings.append(
                            tr("could_not_be_restored_selection_cleared").format(key, exc)
                        )
                        continue
                try:
                    if key == "punch":
                        self.tooling_setup.select_punch(profile)
                    else:
                        self.tooling_setup.select_die(profile)
                except ToolingError as exc:
                    warnings.append(
                        tr("could_not_be_restored").format(key, exc)
                    )

            config_dict = dict(
                payload["simulation"].get("cycle_config", {})
            )
            try:
                config_dict["simulation_mode"] = CycleSimulationMode(
                    config_dict["simulation_mode"]
                )
                restored_config = CycleConfig(**config_dict)
                self.set_cycle_config(restored_config)
                self.set_cycle_mode(
                    CycleExecutionMode(
                        payload["simulation"]["execution_mode"]
                    )
                )
            except (KeyError, TypeError, ValueError, PressCycleError) as exc:
                warnings.append(tr("cycle_settings_54803e7e") + str(exc))

            opts = payload["tooling"]
            try:
                self.tooling_setup.set_match_active_bend_length(
                    opts.get("match_active_bend_length", True), self._active_bend_length_mm(),
                )
                self.retract_warning_checkbox.setChecked(
                    bool(payload["simulation"]["retract_warning"])
                )
            except (KeyError, TypeError, ValueError, ToolingError) as exc:
                warnings.append(tr("tooling_tolerances") + str(exc))

            if opts.get("segment_assembly_active"):
                try:
                    assembly = self._calculate_common_tool_assembly(prefix or order)
                    self._verify_tool_assembly_geometry(assembly)
                    self.tooling_setup.set_match_active_bend_length(False)
                    self.tooling_setup.set_tool_assembly(assembly)
                except Exception as exc:
                    warnings.append(tr("tool_section_assembly_could_not_be_restored") + str(exc))

            for key, value in payload["simulation"].get(
                "operation_weights", {}
            ).items():
                if key in self._operation_weights:
                    try:
                        number = float(value)
                        if (not math.isfinite(number) or not 0.0 <= number <= 100000.0
                                or (key == "rotation_deadband_deg" and number >= 180)):
                            warnings.append(tr("operation_cost") + str(key))
                            continue
                        # Restored FCStd weights belong to this project only.
                        self._operation_weights[key] = number
                    except (TypeError, ValueError):
                        warnings.append(tr("operation_cost") + str(key))

            self._refresh_tooling_combos()
            from .operation_storage import restore
            self._program_meta = opts.get("program_meta", {})
            restore(self, opts.get("operations", {}), warnings)
            if "bcode" in payload:
                self._automatic_loading.update(payload.get("bcode_loading", {}))
            self._ensure_press_cycle_controller()
            try:
                self._sync_tooling_to_active_bend()
            except (ToolingError, PressCycleError, ValueError) as exc:
                warnings.append(tr("tooling_alignment", error=exc))
            self._populate_operations()
            self._configure_for_active_bend()
            self._draw_flat_pattern(reset_camera=False)
            self.draw()
            self.physical_check_result.setText(
                tr("smbs_history_restored_from_fcstd_run_the_checks_again")
            )
            self._review_history = {}
            if "bcode" in payload and "review_history" in payload["bcode"]:
                from ..bcode.parser import loads
                from ..bcode.review_history import read as read_history
                self._review_history = read_history(loads(payload["bcode"]))
            historic_manual = payload["diagnostics"].get("manual")
            if isinstance(historic_manual, dict):
                historic_3d = historic_manual.get("manual_3d_validation")
                historic_steps = (
                    historic_3d.get("steps", ())
                    if isinstance(historic_3d, dict) else ()
                )
                self._show_manual_check_feedback(
                    "HISTORICAL / UNVERIFIED",
                    tr("the_fcstd_file_contains_a_previous_result_run_the")
                    .format(historic_manual.get("status", "UNVERIFIED")),
                    historic_steps,
                )
                from freecad.bendseq.core.kinematics2d.native_assisted_retract import (
                    historic_lift_candidate,
                )
                historic_hit = historic_lift_candidate(
                    historic_3d,
                    order=self.session.bend_order,
                    punch_id=getattr(self.tooling_setup.punch, "tool_id", ""),
                    die_id=getattr(self.tooling_setup.die, "tool_id", ""),
                    virtual_length=bool(self.tooling_setup.match_active_bend_length),
                    end_zone_allow=bool(self.tooling_setup.allow_end_zone_collision),
                    end_zone_mm=float(self.tooling_setup.end_zone_length_mm),
                    orientation_by_bend=self._manual_orientation_selection(
                        self.session.bend_order
                    ),
                )
                if historic_hit is not None:
                    self._collision_inspection = {
                        "bend_id": historic_hit["bend_id"],
                        "first_blocker": historic_hit["first_blocker"],
                        "retract": historic_hit["retract"],
                        "tooling_identity": self._current_native_tooling_identity(),
                        "historical": True,
                    }
                    self.manual_lift_probe_btn.setEnabled(True)
                    self.manual_lift_probe_hint.setText(
                        tr("historical_from_fcstd_only_alternative_lifting_can_be_checked")
                        .format(historic_hit["bend_id"])
                    )
                    _desktop_debug_event(
                        "MANUAL_ASSISTED_RETRACT_HISTORIC_REPLAY_READY",
                        bend_id=historic_hit["bend_id"],
                        source="EMBEDDED_FCSTD_UNVERIFIED_UNTIL_EXACT_OCC_REPLAY",
                    )
            else:
                self._clear_manual_check_feedback()
            note = (
                tr("sequence_prebend_stages_and_settings_restored_from_fcstd_checks")
                if self.session.controller.has_stages else
                tr("sequence_and_settings_restored_from_fcstd_checks_are_historical")
            )
            if warnings:
                note += tr("limitations") + "; ".join(warnings)
                self._restore_warning = note
            return note

    return ProjectStorage
