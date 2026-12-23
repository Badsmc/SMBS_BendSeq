"""Portable native project attachments, isolated tool assets and ZIP preflight."""
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch
import io
import json
import zipfile

import test_operation_storage as fixtures
from test_pdf_folded_dimension import _sheet
from freecad.bendseq.bcode import dumps
from freecad.bendseq.bcode.generator import generate
from freecad.bendseq.bcode.embedded import project
from freecad.bendseq.bcode.stations import compile_station, stock
from freecad.bendseq.bcode.model import Station
from freecad.bendseq.commands.operation_storage import restore, capture
from freecad.bendseq.core.kinematics2d.tooling_25d import ToolingSetup2D, ToolKind
from freecad.bendseq.core.kinematics2d.staged_bends import StagedBendSequenceController
from freecad.bendseq.integration import fcstd_session_store as store
from freecad.bendseq.integration import portable_assets as assets
from freecad.bendseq.commands.project_storage import project_storage_mixin


class ArchiveValidation(TestCase):
    def test_reject_traversal_and_duplicate_entries(self):
        for path in ("../outside.FCStd", "/tmp/tool.FCStd", "objects/../../evil"):
            stream = io.BytesIO()
            with zipfile.ZipFile(stream, "w") as archive:
                archive.writestr("manifest.json", b"{}")
                archive.writestr(path, b"x")
            raw = stream.getvalue()
            meta = dict(format=assets.FORMAT, sha256=sha256(raw).hexdigest(),
                        size_bytes=len(raw), tool_count=1)
            with self.assertRaisesRegex(ValueError, "unsafe"):
                assets.inspect(raw, meta)
        for name in ("../P", "CON", "C:Drive", "a\\b", "tool.", "a/b"):
            with self.assertRaises(ValueError):
                assets._safe_id(name)

    def test_size_bound_and_checksummed_manifest(self):
        with self.assertRaises(ValueError):
            assets.validate_metadata(dict(format=assets.FORMAT, sha256="0"*64,
                                          size_bytes=assets.MAX_BYTES+1, tool_count=1))
        with self.assertRaises(ValueError):
            assets.inspect(b"not an archive", dict(format=assets.FORMAT, sha256="0"*64,
                                                 size_bytes=14, tool_count=1))


@skipUnless(fixtures.App, "requires FreeCAD")
class NativePortable(TestCase):
    def test_save_reopen_changed_library_station_and_opt_out(self):
        from freecad.bendseq.core.kinematics2d.parametric_tool import starter_recipes
        from freecad.bendseq.integration.parametric_tool_native import create_tool, ToolLibrary25D
        from freecad.bendseq.core.kinematics2d.segment_assembly_planner import write_inventory
        from freecad.bendseq.core.geometry_backend.io.clamp_validator import ClampConfig
        from freecad.bendseq.core.kinematics2d.verified_tool_spans import verified_fixed_tool_spans
        app = fixtures.App
        doc = app.newDocument()
        isolated = None
        with TemporaryDirectory() as folder:
            try:
                root = Path(folder) / "library"
                paths = {}
                for recipe in starter_recipes():
                    if recipe.tool_id in {"SMBS_DEMO_P88", "SMBS_DEMO_P30",
                                          "SMBS_DEMO_V10", "SMBS_DEMO_V12"}:
                        path = create_tool(recipe, root)
                        write_inventory(path, [dict(length_mm=200, quantity=1)])
                        paths[recipe.tool_id] = path
                library = ToolLibrary25D(root)
                # Exercise a mix of a catalogued profile and legacy FCStd-only tools.
                profile = library.load_tool("SMBS_DEMO_P88", ToolKind.PUNCH)
                library.save_tool(profile, overwrite=True)
                profiles, counts = stock(library)
                cfg = ClampConfig.from_defaults((-600.,-400.,-200.,0.,200.,400.,600.,800.))
                pieces = tuple(replace(piece, x=-300. if piece.tool in {"SMBS_DEMO_P88","SMBS_DEMO_V10"}
                                              else 300.) for piece in counts)
                layout = Station("Station", -300., cfg.centres_mm, pieces)

                state, _, contours = _sheet(angle=90, pitch=30, edge=70)
                ctrl = StagedBendSequenceController(state, order=["B02", "B01"])
                ctrl.add_prebend("B01", 25., append=True)
                session = NS(controller=ctrl, fold_state=state, canonical_order=ctrl.canonical_order,
                             bend_order=ctrl.order, panel_vertices_xy=contours, part_label="Portable")
                doc.addObject("Part::Feature", "Source").Shape = fixtures.Part.makeBox(50, 25, 1)
                for name in ("Unfold", "Unfold001"):
                    doc.addObject("Part::Feature", name).Shape = doc.Source.Shape.copy()
                doc.recompute()

                def source(name):
                    return NS(source_object="Source", unfold_object=name, source_face="Face1",
                              k_factor_standard="ansi", thickness_mm=1.5,
                              bends=[NS(bend_id=k, fold_angle_deg=b.angle_deg,
                                        radius_mm=b.bend_zone.inner_radius_mm,
                                        inner_radius_mm=b.bend_zone.inner_radius_mm,
                                        thickness_mm=b.bend_zone.thickness_mm,
                                        bend_allowance_mm=b.bend_zone.bend_allowance_mm,
                                        length_mm=25., start_xyz=b.axis_xyz[0], end_xyz=b.axis_xyz[1])
                                     for k,b in state.bends.items()])
                session.unfold_data = source("Unfold")
                panel = project_storage_mixin(Mock())()
                panel.session, panel.tool_library, panel.tooling_setup = session, library, ToolingSetup2D()
                panel._virtual_clamps = lambda: cfg
                panel._recovery_enabled = False
                panel._embed_portable_tools = True
                panel.backgauge_model = None
                panel._manual_orientation_overrides = {}
                panel._manual_operation_orientation_overrides = {}
                panel._effective_operation_orientation_map = lambda: {}
                panel._fast_advisory_orientation_keys = set()
                panel._operation_overrides = {
                    step.operation_id: compile_station(panel, step, layout)
                    for step in ctrl.operation_steps
                }
                panel._operation_tools = lambda: panel._operation_overrides
                original = verified_fixed_tool_spans(next(iter(panel._operation_overrides.values())))
                program = generate(panel)

                def snapshot(_document):
                    payload = store.build_snapshot(session, doc, panel.tooling_setup,
                                                    fixtures.CycleConfig(), "FULL_CYCLE")
                    payload["tooling"]["operations"] = capture(panel)
                    payload["bcode"] = dumps(program)
                    return payload
                panel._plan_snapshot = snapshot
                first = panel._write_embedded_smbs_json(doc)
                self.assertEqual(first["portable_assets"]["tool_count"], 4)
                self.assertLessEqual(first["portable_assets"]["size_bytes"], assets.MAX_BYTES)
                session.unfold_data = source("Unfold001")
                panel._embed_portable_tools = False
                second = panel._write_embedded_smbs_json(doc)
                self.assertNotIn("portable_assets", second)
                self.assertNotIn("ToolAssetsZIP", doc.getObject(store.attachment_name(doc, "Unfold001")).PropertiesList)
                filename = str(Path(folder) / "portable.FCStd")
                doc.recompute()
                doc.saveAs(filename)
                app.closeDocument(doc.Name)
                doc = app.openDocument(filename)

                # User library is independently changed while the project stays valid.
                Path(paths["SMBS_DEMO_P88"]).unlink()
                neighbor = Path(paths["SMBS_DEMO_V12"]).with_suffix(".tooling.json")
                neighbor.write_text('{"changed":true}', encoding="utf-8")
                session.unfold_data = source("Unfold")
                payload = store.read_included_json(doc, "Unfold")
                isolated = store.read_portable_assets(doc, "Unfold", payload)
                self.assertIsNotNone(isolated)
                self.assertIsNone(store.read_portable_assets(doc, "Unfold001",
                                   store.read_included_json(doc, "Unfold001")))
                panel._portable_assets = isolated
                panel._operation_overrides = {}
                panel._tool_plan_key = lambda: "key"
                warnings = []
                restore(panel, project(payload, session)["tooling"]["operations"], warnings)
                self.assertFalse(warnings)
                recovered = next(iter(panel._operation_overrides.values()))
                self.assertEqual(recovered.station_layout.layout, layout)
                self.assertTrue(all(Path(path).is_file() and root not in Path(path).parents
                                    for _, path in recovered.station_layout.sources))
                from freecad.bendseq.core.kinematics2d.native_tool_loader import load_native_punch
                actual_native = load_native_punch(recovered.punch.source_file,
                                                  library_root=library.library_root,
                                                  station_stack=recovered.station_layout)
                self.assertEqual(len(actual_native.sections), 2)
                measured = verified_fixed_tool_spans(recovered)
                self.assertEqual(measured.punch_span_xm, original.punch_span_xm)
                self.assertEqual(measured.die_span_xm, original.die_span_xm)
                self.assertFalse(Path(paths["SMBS_DEMO_P88"]).exists())
                self.assertEqual(neighbor.read_text(), '{"changed":true}')
                expected = program.tool_refs["punch"]["SMBS_DEMO_P88"]
                self.assertIsNone(isolated.resolve(dict(expected, profile_sha256="0"*64), ToolKind.PUNCH))
                # Valid outer hash cannot hide a corrupt content-addressed member.
                slot = doc.getObject(store.attachment_name(doc, "Unfold"))
                original_zip = Path(str(slot.ToolAssetsZIP)).read_bytes()
                changed = io.BytesIO()
                with zipfile.ZipFile(io.BytesIO(original_zip)) as src, zipfile.ZipFile(changed, "w") as dst:
                    for member in src.infolist():
                        data = src.read(member)
                        dst.writestr(member.filename, data+b"x" if member.filename.startswith("objects/") else data)
                tampered = changed.getvalue()
                tampered_meta = dict(payload["portable_assets"], sha256=sha256(tampered).hexdigest(),
                                     size_bytes=len(tampered))
                with self.assertRaisesRegex(ValueError, "object checksum mismatch"):
                    assets.inspect(tampered, tampered_meta, program.tool_refs)

                # Unchecking the option removes the native file attachment.
                panel._embed_portable_tools = False
                panel._write_embedded_smbs_json(doc)
                doc.save()
                decoded = store.read_included_json(doc, "Unfold")
                self.assertNotIn("portable_assets", decoded)
                self.assertIsNone(store.read_portable_assets(doc, "Unfold", decoded))
                with zipfile.ZipFile(filename) as saved:
                    self.assertFalse(any(name.endswith("_ToolAssets.zip") for name in saved.namelist()))
            finally:
                if isolated is not None:
                    location = Path(isolated.library.library_root)
                    isolated.close()
                    self.assertFalse(location.exists())
                app.closeDocument(doc.Name)
