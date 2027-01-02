"""Bounded independent native CNC operation workers.

Owner freezes the same CAD and configuration used by the normal review. Only
private exact BRep snapshots and data records cross a process boundary.
An unsupported input, failed native round trip, worker failure or partial
batch requests the original serial path. No tolerance or sample is changed.
"""
from copy import copy
from dataclasses import fields, is_dataclass, dataclass, asdict, replace
from enum import Enum
from hashlib import sha256
from importlib import import_module
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter, sleep
from types import SimpleNamespace
import os
import re
import subprocess
import shutil
import zipfile
from xml.etree import ElementTree
import sys

from . import native_review_transport as transport
from .path_review import PressReview, gauges, mounted_frame
from ..core.kinematics2d.worker_budget import automatic_workers, available_memory
from ..core.kinematics2d.parallel_mesh import _python_executable
from ..core.kinematics2d.mesh_sequence_screen import (
    _native_tool_trees, native_cutouts, screen_mesh_sequence, run_inline,
)

Unavailable = transport.Unavailable
# Only these explicitly enumerated value records can be reconstructed.
_MODULES = {
    "integration.panel_builder": ("Panel", "PanelConnection", "PanelBuildResult"),
    "core.kinematics2d.axis_matching": ("AxisMatch",),
    "core.kinematics2d.bend_zone": ("BendZone", "BendParameters"),
    "core.kinematics2d.panel_graph": ("GraphEdge", "RootedBend"),
    "core.kinematics2d.tooling_25d": ("ToolingSetup2D", "ToolProfile", "ToolKind",
        "ValidationStatus", "CoordinateSpace", "Transform2D", "LineSegment2D",
        "ArcSegment2D", "Circle2D", "Contour2D", "ProfileGeometry2D",
        "PunchDatums2D", "DieDatums2D", "ToolPerformanceMetrics"),
    "core.kinematics2d.tooling_assembly": ("ToolAssembly",),
    "core.geometry_backend.io.clamp_validator": ("ClampConfig", "PunchSegment"),
    "core.kinematics2d.press_cycle": ("CycleConfig", "CycleSimulationMode", "CycleExecutionMode"),
    "core.kinematics2d.backgauge_2d": ("BackgaugeModel2D","BackgaugePosition2D"),
    "core.kinematics2d.native_tool_loader": ("LoadedTool", "ToolSectionConfig"),
    "bcode.model": ("Piece", "Station"),
    "bcode.stations": ("BoundStation",),
    "commands.path_review": ("Result",),
    "commands.transfer_review": ("Witness",),
}
_ALLOWED = {(f"freecad.bendseq.{module}", name)
            for module, names in _MODULES.items() for name in names}


def _brep_digest(shape):
    # Compare complete topology, native placements, analytic curves/surfaces
    # and tolerances, not just extrema/mass. OCC can normalize signed zero
    # during binary import. No other numeric rounding is accepted.
    raw=shape.exportBrepToString()
    raw=re.sub(r"(?<!\S)-0(?=\s|$)","0",raw)
    return sha256(raw.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class _ShapeEvidence:
    signature: dict


class _Codec:
    def __init__(self, folder, *, evidence_only=False):
        self.folder = Path(folder)
        self.shapes = []
        self.identities = {}
        self.evidence_only=evidence_only

    def encode(self, value):
        import Part
        if isinstance(value, Enum):
            cls = type(value)
            if (cls.__module__, cls.__name__) not in _ALLOWED:
                raise Unavailable("Unsupported enum")
            return ["enum", cls.__module__, cls.__name__, self.encode(value.value)]
        if value is None or type(value) in (str, bool, int):
            return value
        if type(value) is float:
            if not isfinite(value):
                raise Unavailable("Nonfinite review data")
            return value
        if isinstance(value, Part.Shape):
            if self.evidence_only:
                return ["signature",dict(geometry=transport.shape_signature(value))]
            key = id(value)
            if key not in self.identities:
                index = len(self.shapes)
                if index >= 2048:
                    raise Unavailable("Too many native shapes")
                row = transport._save_shape(value, self.folder, f"shape_{index}")
                # Guard exact shape reconstruction before dispatch.
                row["brep"]=_brep_digest(value)
                restored=transport._load_shape(row,self.folder)
                if _brep_digest(restored)!=row["brep"]:
                    raise Unavailable("Complete BRep changed in detached snapshot")
                self.shapes.append(row)
                self.identities[key] = (value, index)
            return ["shape", self.identities[key][1]]
        if isinstance(value, Path):
            return ["path", str(value)]
        if type(value) in (tuple, list, set, frozenset):
            return [type(value).__name__, [self.encode(v) for v in value]]
        if type(value) is dict:
            return ["dict", [[self.encode(k), self.encode(v)] for k, v in value.items()]]
        cls = type(value)
        if is_dataclass(value) and (cls.__module__, cls.__name__) in _ALLOWED:
            data = {f.name: getattr(value, f.name) for f in fields(value) if f.init}
            if cls.__name__ == "LoadedTool":
                # A process-local identity is not a geometry property. The
                # native-only evaluator doesn't use the mesh-generation cache.
                data.pop("mesh_generation", None)
                data["validity_proof"] = None
            return ["record", cls.__module__, cls.__name__, self.encode(data)]
        raise Unavailable("Unsupported detached record: " + cls.__name__)

    def decode(self, value):
        if not isinstance(value, list):
            return value
        tag = value[0]
        if tag == "signature":
            return _ShapeEvidence(value[1])
        if tag == "shape":
            index = value[1]
            if type(index) is not int or not 0 <= index < len(self.shapes):
                raise Unavailable("Invalid shape slot")
            if index not in self.identities:
                shape=transport._load_shape(self.shapes[index],self.folder)
                if _brep_digest(shape)!=self.shapes[index]["brep"]:
                    raise Unavailable("Complete BRep changed in worker")
                self.identities[index]=shape
            return self.identities[index]
        if tag == "path":
            return Path(value[1])
        if tag in ("tuple", "list", "set", "frozenset"):
            return {"tuple": tuple, "list": list, "set": set, "frozenset": frozenset}[tag](
                self.decode(v) for v in value[1])
        if tag == "dict":
            return {self.decode(k): self.decode(v) for k, v in value[1]}
        if tag in ("enum", "record"):
            module, name = value[1:3]
            if (module, name) not in _ALLOWED:
                raise Unavailable("Unregistered record")
            cls = getattr(import_module(module), name)
            data = self.decode(value[3])
            return cls(data) if tag == "enum" else cls(**data)
        raise Unavailable("Unknown record tag")



def _source_snapshot(panel, build, folder):
    """Alternative for analytic source faces which OCC normalizes on import.

    Only the already selected, saved, self-contained SheetMetal document is
    eligible. A child reconstructs the original panel partition and must
    reproduce the entire original analytic BRep and its exact numeric
    signatures. Unsaved/stale/different source files cannot pass that proof.
    """
    unfold=getattr(panel,"_activated_unfold",None)
    if unfold is None or not getattr(unfold,"baseObject",None):
        raise Unavailable("No saved native source for exact reconstruction")
    source=Path(unfold.Document.FileName).resolve()
    if not source.is_file() or source.suffix.lower()!=".fcstd" or source.stat().st_size>64*1024**2:
        raise Unavailable("Unsupported native source file")
    target=folder/"source.FCStd"
    before=transport._digest(source)
    shutil.copyfile(source,target)
    if transport._digest(target)!=before or transport._digest(source)!=before:
        raise Unavailable("Source changed during copy")
    with zipfile.ZipFile(target) as archive:
        info=archive.getinfo("Document.xml")
        if info.file_size>16*1024**2:
            raise Unavailable("Oversized source metadata")
        root=ElementTree.fromstring(archive.read(info))
        for prop in root.iter("Property"):
            typ=prop.get("type","")
            if "XLink" in typ or "ExternalLink" in typ:
                raise Unavailable("External CAD references")
        for proxy in root.iter("Python"):
            module=proxy.get("module","")
            if module and not module.startswith(("SheetMetal","FreeCAD","Part","Sketcher","TechDraw")):
                raise Unavailable("Unrecognized source proxy")
    def evidence(shapes):
        return [(transport.shape_signature(s),_brep_digest(s)) for s in shapes]
    return dict(sha=before,unfold=unfold.Name,panels=evidence(build.panel_faces),
                zones=evidence(build.bend_zone_faces))


def _restore_source(folder,data):
    if data["source"] is None:
        return data["build"]
    import FreeCAD
    from .part_session import build_part_session,is_sheetmetal_unfold
    record=data["source"]
    path=folder/"source.FCStd"
    if transport._digest(path)!=record["sha"]:
        raise Unavailable("Source snapshot digest changed")
    doc=FreeCAD.openDocument(str(path),True)
    try:
        unfold=doc.getObject(record["unfold"])
        if unfold is None or not is_sheetmetal_unfold(unfold):
            raise Unavailable("Missing saved unfold")
        session=build_part_session(doc,[unfold])
        build=session.panel_build
        if replace(build,panel_faces=(),bend_zone_faces=(),generation_token=0)!=data["build"]:
            raise Unavailable("Reconstructed panel topology differs")
        for shapes,proof in ((build.panel_faces,record["panels"]),(build.bend_zone_faces,record["zones"])):
            actual=[(transport.shape_signature(s),_brep_digest(s)) for s in shapes]
            if actual!=proof:
                raise Unavailable("Reconstructed analytic BRep differs")
        # The partition builder creates independent native panel/zone shapes;
        # Python retains their OCC handles when the temporary document closes.
        return build
    finally:
        FreeCAD.closeDocument(doc.Name)
        if transport._digest(path)!=record["sha"]:
            raise Unavailable("Source snapshot changed during reconstruction")

def _freeze(panel, session, cycle, order, setups, clamps, mode, lift, threshold, folder, tick):
    from ..core.kinematics2d.panel_graph import graph_from_panel_build
    from ..ui.localization import interface_language
    from ..core.kinematics2d.press_cycle import PressCycleController
    folder.mkdir()
    codec = _Codec(folder)
    if getattr(cycle, "sequence", None) is not session.controller:
        raise Unavailable("Cycle sequence differs")
    if tuple(order) != tuple(s.operation_id for s in session.controller.operation_steps):
        raise Unavailable("Parallel review requires complete operation order")
    if graph_from_panel_build(session.panel_build).edges != session.graph.edges:
        raise Unavailable("Panel graph differs from its CAD source")
    if set(order) != set(setups):
        raise Unavailable("Missing tooling")
    frame = mounted_frame(Path(panel.tool_library.library_root))
    gauge_shapes, positions, limits, rear, native = {}, {}, {}, {}, {}
    sequence = copy(cycle.sequence)
    sequence.fold_state = copy(sequence.fold_state)
    sequence.reset()
    local_cycle = PressCycleController(sequence, copy(setups[order[0]]), config=cycle.config)
    local_cycle.loading_orientation_by_bend = dict(getattr(cycle,"loading_orientation_by_bend",{}))
    local_cycle.loading_rear_frame_for_step = getattr(cycle, "loading_rear_frame_for_step", None)
    local_cycle.assisted_retract_preview_bends = set(cycle.assisted_retract_preview_bends)
    # Native geometry is loaded on the owner while its existing library and
    # document context are still available. Children never open a tool CAD.
    cache = {}
    for i, key in enumerate(order):
        tick()
        yield None
        setup = setups[key]
        if setup.die is None or setup.punch is None or (setup.station_unsupported and not setup.preview_clamp_minimum):
            raise Unavailable("Unassigned tooling")
        sequence.seek_staged_operation_start(i)
        local_cycle.tooling = copy(setup)
        local_cycle._sync_bounds_and_orientation_for_active_bend()
        tooling = local_cycle.tooling
        bend = sequence.fold_state.bends[local_cycle.active_bend_id]
        # Match the exact sum/sqrt expression used by the serial evaluator.
        length = sum((a-b)**2 for a,b in zip(*bend.axis_xyz))**.5
        length = tooling.length_override_mm or length
        virtual = length if tooling.match_active_bend_length else None
        cache_key = (setup.station_layout or id(setup), virtual)
        if cache_key not in cache:
            cache[cache_key] = run_inline(_native_tool_trees(tooling, virtual, tick, float("inf"),
                                                          virtual_clamps=clamps,native_only=True))
        native[key] = (cache[cache_key], native_cutouts(tooling,length,virtual,clamps))
        rear[i] = cycle._loading_rear_frame(i)
        try:
            gauge_shapes[i] = (gauges(panel,i,tooling), None)
        except (ValueError, RuntimeError, TypeError, AttributeError, KeyError, IndexError, OSError) as exc:
            gauge_shapes[i] = ((), str(exc))
        positions[i] = panel._coin_backgauge_positions(i,at_collision=True,tooling=tooling)
        if gauge_shapes[i][0]:
            limits[i] = panel._gauge_limit_geometry(i,tooling)
    width = getattr(getattr(getattr(panel,"_preview_3d",None),"_machine",None),"ram_mount_width",0.)
    data = dict(build=session.panel_build, graph_edges=session.graph.edges,
                vertices=session.panel_vertices_xy, fixed=session.fixed_panel,
                steps=session.controller.operation_snapshot(), angles=dict(session.fold_state.angles),
                order=tuple(order), setups=setups, config=cycle.config, clamps=clamps,
                assisted=set(cycle.assisted_retract_preview_bends),
                orientation=dict(getattr(cycle,"loading_orientation_by_bend",{})), rear=rear,
                animate=bool(cycle.animate_workpiece_transfer), mode=mode,lift=lift,threshold=threshold,
                language=interface_language(), frame=frame,gauge_shapes=gauge_shapes,
                positions=positions,limits=limits,gauge_model=getattr(panel,"backgauge_model",None),
                width=width,native=native)
    data["source"]=None
    # Prefer the lightweight exact native BRep snapshot. Source reconstruction
    # is used only if analytic geometry changes during binary import.
    try:
        codec.encode(data["build"])
    except Unavailable:
        for path in folder.glob("shape_*.bin"):
            path.unlink()
        codec=_Codec(folder)
        data["source"]=_source_snapshot(panel,session.panel_build,folder)
        data["build"]=replace(session.panel_build,panel_faces=(),bend_zone_faces=(),generation_token=0)
    encoded = codec.encode(data)
    descriptor = dict(version=1,runtime=transport._runtime(), data=encoded, shapes=codec.shapes)
    identity = sha256(transport._json(descriptor)).hexdigest()
    transport._write(folder/"manifest.json",dict(identity=identity,data=descriptor))
    transport._size(folder)
    return identity,data


class _Panel:
    def __init__(self, session, cycle, data):
        self.session, self.press_cycle = session, cycle
        self.backgauge_model = data["gauge_model"]
        self.data = data

    def _virtual_clamps(self):
        return self.data["clamps"]

    def _coin_backgauge_positions(self,index,**kwargs):
        return self.data["positions"][index]

    def _gauge_limit_geometry(self,index,tooling=None):
        return self.data["limits"][index]

    def _limit_gauge_height(self,index,position,preferred_z,*,stations=None,tooling=None):
        from ..core.kinematics2d.gauge_motion_limits import bounded_gauge_height
        from ..core.kinematics2d.gauge_preview import fingers_overlap, finger_limits
        from ..core.kinematics2d.backgauge_2d import BackgaugePosition2D
        from ..ui.localization import tr
        bounds,span,outline,sections = self._gauge_limit_geometry(index)
        limits = finger_limits(self.data["width"], bounds)
        if not stations or (limits and not all(limits[0]<=x<=limits[1] for x in stations)):
            return None,tr("workpiece_edge_is_outside_the_backgauge_x_stations")
        model=self.backgauge_model
        result=bounded_gauge_height(position.z_mm,preferred_z,model.z_min_mm,model.z_max_mm,
                 s_mm=position.s_mm,stations=stations,gauge_bounds=bounds,face_z_span=span,
                 die_polygon=outline,die_spans=sections)
        if result.z_mm is None:
            return None,tr("gauge_no_safe_z")
        note=tr("gauge_z_contact_unreachable") if not result.contact_possible else ""
        if fingers_overlap(stations,bounds):
            note=" · ".join(filter(None,(note,tr("pdf_contact_unconfirmed"))))
        return BackgaugePosition2D(position.s_mm,result.z_mm),note


class _BoundaryComplete(Exception):
    pass


class _Observer(PressReview):
    def __init__(self,panel,data,index):
        super().__init__(panel,data["mode"],data["lift"],data["threshold"])
        self.frame=data["frame"]
        self.boundary=None
        self.boundary_done=False
        if index:
            self.finished_routes.add(index-1)

    def static_gauges(self,index,setup):
        shapes,error=self.panel.data["gauge_shapes"][index]
        if error is not None:
            raise ValueError(error)
        return shapes

    def __call__(self,index,key,cycle,placement,setup,tools,fraction,check,prisms,**kwargs):
        if index==self.boundary:
            if (cycle.phase.value!="APPROACH" or fraction!=0. or self.previous is None
                    or self.previous[0]!=index-1):
                raise Unavailable("Unexpected successor pose")
            previous=self.previous[1]
            yield from super().__call__(index,key,cycle,placement,setup,tools,fraction,check,prisms,endpoint_only=True)
            from ..ui.operation_editor import label
            # PressReview catches a failed hand-off and attaches the detailed
            # warning to the SUCCESSOR. Our dummy successor will be discarded,
            # so never accept such a partial route as completed independently.
            if label("Transfer path incomplete") in previous.warnings:
                raise Unavailable("Boundary transfer incomplete")
            self.boundary_done=True
            raise _BoundaryComplete()
        yield from super().__call__(index,key,cycle,placement,setup,tools,fraction,check,prisms,**kwargs)


def _calculate(folder, identity, index, seconds, output):
    import FreeCAD
    from ..core.kinematics2d.panel_graph import graph_from_panel_build
    from ..core.kinematics2d.panel_kinematics import FoldState
    from ..core.kinematics2d.press_cycle import PressCycleController
    from .part_session import LoadedPartSession
    from ..core.kinematics2d.trajectory_sampling import collect_paths
    transport._guard()
    manifest=transport._read(folder/"manifest.json")
    descriptor=manifest["data"]
    if (manifest["identity"]!=identity or sha256(transport._json(descriptor)).hexdigest()!=identity
            or descriptor["version"]!=1 or descriptor["runtime"]!=transport._runtime()):
        raise Unavailable("Review input or runtime mismatch")
    codec=_Codec(folder);codec.shapes=descriptor["shapes"]
    data=codec.decode(descriptor["data"])
    FreeCAD.ParamGet("User parameter:BaseApp/Preferences/General").SetString("Language",data["language"])
    data["build"]=_restore_source(folder,data)
    graph=graph_from_panel_build(data["build"])
    if graph.edges!=data["graph_edges"]:
        raise Unavailable("Restored graph differs")
    session=LoadedPartSession("Detached",SimpleNamespace(),data["build"],graph,data["vertices"],
                              data["fixed"],FoldState(graph,data["fixed"]))
    session.controller.restore_operation_snapshot(data["steps"])
    session.fold_state.restore_angles(data["angles"])
    order=data["order"]
    if not 0<=index<len(order):
        raise Unavailable("Invalid operation")
    cycle=PressCycleController(session.controller,copy(data["setups"][order[0]]),config=data["config"])
    cycle.loading_orientation_by_bend=data["orientation"]
    cycle.loading_rear_frame_for_step=data["rear"].__getitem__
    cycle.assisted_retract_preview_bends=data["assisted"]
    cycle.animate_workpiece_transfer=data["animate"]
    panel=_Panel(session,cycle,data)
    observer=_Observer(panel,data,index)
    latest=None
    def capture(hit, component, tool, common):
        nonlocal latest
        latest=hit,component,tool,common
    start=perf_counter()
    def run(i):
        remaining=seconds-(perf_counter()-start)
        if remaining<=0:
            raise Unavailable("Time budget")
        return screen_mesh_sequence(session,cycle,order[i:i+1],start_index=i,budget_seconds=remaining,
              min_overlap_mm3=data["threshold"],operation_tools=data["setups"],virtual_clamps=data["clamps"],
              mode=data["mode"],observer=observer,on_collision=capture,observer_callback_readonly=True,
              detached_tools=data["native"])
    report=run(index)
    if report["pending"] or report["reason"] or report["completed"]!=[order[index]]:
        raise Unavailable("Incomplete operation: "+report["reason"])
    if index+1<len(order):
        observer.boundary=index+1
        saved=latest
        tail=run(index+1)
        latest=saved
        if not observer.boundary_done or not tail["reason"].startswith("_BoundaryComplete:"):
            raise Unavailable("Missing successor route: "+tail["reason"])
        observer.results.pop(order[index+1],None)
        for k in ("findings","unresolved"):
            report[k]=[row for row in report[k] if not row.get("trajectory")]
        report["trajectory"]=collect_paths(observer.results,report["completed"],report["findings"],report["unresolved"])
    report.pop("elapsed_seconds")
    # Keep path ordering and all retained native witness data, never just a
    # clearance flag. Any unsupported witness triggers whole-batch fallback.
    out=_Codec(output,evidence_only=True)
    result=out.encode(dict(report=report,paths=observer.results,latest=latest,
                   negatives=observer.negatives,forming=observer.forming_proof_stats,
                   self_proofs=observer.self_proof_stats,
                   projections={k:getattr(v,"projection_stats",(0,0,0)) for k,v in observer.results.items()}))
    transport._write(output/"result.json",dict(identity=identity,index=index,data=result,shapes=out.shapes))


def _checked_shapes(expected, actual):
    for proof, shape in zip(expected,actual):
        if proof is None:
            if shape is not None:
                raise Unavailable("Unexpected witness shape")
        elif not isinstance(proof,_ShapeEvidence) or shape is None or transport.shape_signature(shape)!=proof.signature["geometry"]:
            raise Unavailable("Native witness replay differs")
    return actual


def _rehydrate(session,preview,data,rows,check):
    """Recreate retained native witnesses from the original owner CAD.

    OCC binary serialization can change extrema at the last floating point
    bit. Recompute just the recorded witnesses and require exact signatures,
    rather than showing an approximate mesh or dropping a collision.
    """
    import FreeCAD as A
    from math import pi
    from . import transfer_review as tr
    from .path_review import shifted
    from ..core.kinematics2d.press_cycle import PressCycleController,CyclePhase
    from ..core.kinematics2d.native_bend_solid_3d import build_multi_bend_sheet_components,_apply_rigid_transform
    from ..core.kinematics2d.native_tool_loader import set_punch_ram_z
    from ..core.kinematics2d.native_collision_3d import _evaluate_common_volume
    from ..core.kinematics2d.workpiece_transfer_3d import build_transfer_3d
    from ..core.kinematics2d.backgauge_2d import BackgaugePosition2D
    from ..core.kinematics2d.gauge_motion_limits import gauge_transfer
    panel=_Panel(session,preview,data)
    order=data["order"]
    motions=[row["report"]["motion_samples"][order[i]] for i,row in enumerate(rows)]
    frames={}
    prisms={}

    def pose(i,motion):
        seq=copy(preview.sequence);seq.fold_state=copy(seq.fold_state)
        if i:seq.seek_staged_operation_start(i)
        else:seq.reset()
        setup=data["setups"][order[i]]
        cycle=PressCycleController(seq,copy(setup),config=data["config"])
        cycle.loading_orientation_by_bend=data["orientation"]
        cycle.loading_rear_frame_for_step=data["rear"].__getitem__
        cycle.assisted_retract_preview_bends=data["assisted"]
        seq.select_operation(i);cycle.tooling=copy(setup)
        cycle._sync_bounds_and_orientation_for_active_bend()
        state=seq.fold_state
        state.set_angle(cycle.active_bend_id,motion["angle_deg"])
        cycle.phase=CyclePhase(motion["phase"]);cycle.ram_z_mm=motion["ram_z_mm"]
        placement=cycle.current_workpiece_placement_3d()
        if transport._json(asdict(placement))!=transport._json(dict(rotation=motion["rotation"],translation=motion["translation_mm"])):
            raise Unavailable("Recorded pose differs")
        tools=data["native"][order[i]][0]
        observer=_Observer(panel,data,i)
        observer.begin(i,order[i],cycle.tooling,tools)
        parts=build_multi_bend_sheet_components(state,session.panel_build,panel_prism_cache=prisms,
                   zone_shape_cache={},active_bend_id=cycle.active_bend_id)
        sheet=tuple((name,_apply_rigid_transform(shape,placement,A)) for name,shape in parts.named_shapes())
        machine=tuple((kind,(tool if kind=="die" else set_punch_ram_z(tool,cycle.ram_z_mm)).machine_shape)
                      for kind,(tool,_) in tools.items())
        extra=observer.fixed
        if observer.ram is not None:
            extra+=(("ram",shifted(observer.ram,0,0,observer.top+cycle.ram_z_mm)),)
        return tr._frame(sheet,machine+extra,state,placement,session.fixed_panel)

    def endpoint(i,outgoing):
        key=i,outgoing
        if key not in frames:
            frames[key]=pose(i,motions[i][-1 if outgoing else 0])
        return frames[key]

    def common(a,b,proof):
        if proof is None:
            return None
        volume,_,solid=_evaluate_common_volume(a,b,include_bbox=True,include_shape=True)
        if volume!=proof.signature["geometry"]["volume"]:
            raise Unavailable("Replayed witness overlap differs")
        return solid

    for i,row in enumerate(rows):
        check()
        key=order[i]
        path=row["paths"][key]
        indexed={(m["phase"],m["fraction"]):m for m in motions[i]}
        for witness_id,w in tuple(path.witnesses.items()):
            check()
            phase=w.phase;t=w.fraction
            if phase in ("APPROACH","BENDING","RETRACT"):
                frame=pose(i,indexed[phase,t])
                shapes=dict(frame.sheet+frame.tools)
                a,b=shapes[w.panel],shapes[w.obstacle]
                c=common(a,b,w.common)
            elif phase in ("Backgauge","TRANSFER"):
                prior=endpoint(i,True);current=endpoint(i+1,False)
                fixed=dict((n,s) for n,s in prior.tools if not n.startswith("gauge:"))
                fingers=tuple((n,s) for n,s in prior.tools if n.startswith("gauge:"))
                target=tuple((n,s) for n,s in current.tools if n.startswith("gauge:"))
                moved={}
                if fingers and len(fingers)==len(target):
                    xs,a0,_=data["positions"][i];ys,b0,_=data["positions"][i+1]
                    bounds,span,outline,sections=data["limits"][i]
                    model=panel.backgauge_model
                    position=gauge_transfer(a0,b0,xs,ys,t,model.z_min_mm,model.z_max_mm,
                          gauge_bounds=bounds,face_z_span=span,die_polygon=outline,die_spans=sections)
                    if position is None:
                        raise Unavailable("Gauge pose unavailable")
                    s,z,stations=position
                    if 0<t<1:
                        pos,note=panel._limit_gauge_height(i,BackgaugePosition2D(s,z),z,stations=stations)
                        if pos is None:
                            raise Unavailable(note)
                        s,z=pos.s_mm,pos.z_mm
                    moved={n:shifted(shape,x-x0,a0[0]-s,z-a0[1]) for (n,shape),x,x0 in zip(fingers,stations,xs)}
                if phase=="Backgauge":
                    a=moved[w.panel]
                else:
                    transfer=build_transfer_3d(prior.anchor,current.anchor,max_linear_mm_s=1.,max_angular_deg_s=1.)
                    tf=prior.anchor.inverse().then(transfer.pose_at(t*transfer.duration_s))
                    a=_apply_rigid_transform(dict(prior.sheet)[w.panel],tf,A)
                b={**fixed,**moved}[w.obstacle]
                c=common(a,b,w.common)
            else:
                initial=phase.startswith("Initial loading / ")
                name=phase.removeprefix("Initial loading / ") if initial else phase
                start=endpoint(i,not initial)
                end=None if initial or i+1==len(order) else endpoint(i+1,False)
                route=list(tr.legs(start,end,data["lift"]))
                if initial:
                    route=[(phase,p1,p0,r1,r0,obstacles) for phase,(_,p0,p1,r0,r1,obstacles)
                           in zip(("IN","SET"),reversed(route[:2]))]
                legs=[v for v in route if v[0]==name]
                if len(legs)!=1:
                    raise Unavailable("Unknown rigid witness phase")
                _,p0,p1,r0,r1,obstacles=legs[0]
                center=tr._bounds(start.sheet).Center
                angle=(r1*r0.inverted()).Angle;angle=min(angle,2*pi-angle)
                pos=p0+(p1-p0)*t
                rot=r0.slerp(r1,t) if angle>0 else r0
                a=tr._placed(dict(start.sheet)[w.panel],A.Placement(pos-rot.multVec(center),rot))
                b=dict(obstacles)[w.obstacle]
                c=None
                if w.common is not None:
                    measured=tr.probe(a,b,name,t,w.panel,w.obstacle,data["threshold"])
                    if measured is None or measured.common is None:
                        raise Unavailable("Rigid overlap unavailable")
                    c=measured.common
            _checked_shapes((w.sheet,w.tool,w.common),(a,b,c))
            path.witnesses[witness_id]=replace(w,sheet=a,tool=b,common=c)
            yield None
        if row["latest"] is not None:
            record,a0,b0,c0=row["latest"]
            frame=pose(i,indexed[record["phase"],record["fraction"]])
            sheet,machine=dict(frame.sheet),dict(frame.tools)
            comp=record["component"]
            a=machine["die"] if comp=="DIE" else sheet.get(comp,sheet.get("bend_zone:"+comp))
            b=machine[record["tool"]]
            c=common(a,b,c0)
            _checked_shapes((a0,b0,c0),(a,b,c))
            row["latest"]=record,a,b,c
            yield None


def _merge(rows, order, mode, elapsed):
    from ..core.kinematics2d.trajectory_sampling import collect_paths
    list_fields=("completed","pending","unassigned","findings","unresolved","forming_contact_slivers","conditional_findings")
    dict_fields=("motion_samples","model_span_mm","transfer_rotations","loading_reach")
    report={k:[] for k in list_fields};report.update({k:{} for k in dict_fields})
    report.update(samples=0,mesh_crossings_without_occ_penetration=0,reason="",elapsed_seconds=elapsed)
    paths={}; latest=None; negatives={};forming={};self_proofs={}
    for i, row in enumerate(rows):
        value=row["report"]
        if value["completed"]!=[order[i]] or value["pending"] or value["reason"] or value["unassigned"]:
            raise Unavailable("Incomplete worker result")
        if list(row["paths"])!=[order[i]] or row["paths"][order[i]].mode!=mode:
            raise Unavailable("Wrong path association")
        for k in list_fields:
            report[k].extend(x for x in value[k] if k not in ("findings","unresolved") or not x.get("trajectory"))
        for k in dict_fields:
            report[k].update(value[k])
        for k in ("samples","mesh_crossings_without_occ_penetration"):
            report[k]+=value[k]
        paths.update(row["paths"])
        negatives.update(row["negatives"]);forming.update(row["forming"]);self_proofs.update(row["self_proofs"])
        if row["latest"] is not None:
            latest=row["latest"]
        for key,stats in row["projections"].items():
            paths[key].projection_stats=stats
    report["trajectory"]=collect_paths(paths,report["completed"],report["findings"],report["unresolved"])
    return report,paths,latest,negatives,forming,self_proofs


def review_steps(panel, session, cycle, order, setups, clamps, observer, *, budget, threshold,
                 cancelled, progress, capture, workers=None):
    """Qt-owned generator; return None for an unchanged serial retry."""
    from ..core.kinematics2d.worker_budget import MAX_WORKERS
    # A worker must have an independently launchable, matching native
    # interpreter. Missing/incompatible portable runtimes fall back.
    if sys.platform not in ("linux","win32","darwin") or observer is None or observer.reference or observer.reuse:
        return None
    if len(order)<2 or len(order)>64 or budget<2.:
        return None
    count=automatic_workers(len(order),native=True,cap=MAX_WORKERS if workers is None else workers)
    if count<2:
        return None
    executable=_python_executable()
    if not executable:
        return None
    began=perf_counter()
    def check():
        if cancelled() or perf_counter()-began>=budget:
            raise Unavailable("Interrupted or time budget exhausted")
    active={}
    from ..core.kinematics2d.developer_debug_log import debug_event
    try:
        transport._guard(owner=True)
        debug_event("CNC_PARALLEL_START",operations=len(order),workers=count)
        with TemporaryDirectory(prefix="bendseq-native-") as directory:
            root=Path(directory);snapshot=root/"snapshot"
            identity,data=yield from _freeze(panel,session,cycle,order,setups,clamps,observer.mode,observer.lift,threshold,snapshot,check)
            yield None
            rows={};pending=list(range(len(order)))
            capacity_checked=-float("inf");cap=count
            try:
                while pending or active:
                    check()
                    now=perf_counter()
                    if now-capacity_checked>=1.:
                        memory=available_memory()
                        if memory is not None and memory<512*1024**2:
                            raise Unavailable("Memory pressure")
                        cap=automatic_workers(len(order),native=True,cap=count)
                        capacity_checked=now
                    for i,(process,output) in list(active.items()):
                        if process.poll() is None:
                            continue
                        if process.returncode:
                            error=output/"error.json"
                            raise Unavailable(transport._read(error)["reason"] if error.exists() else "Native child failed")
                        row=transport._read(output/"result.json")
                        if row["identity"]!=identity or row["index"]!=i:
                            raise Unavailable("Worker association mismatch")
                        transport._size(root)
                        decoder=_Codec(output);decoder.shapes=row["shapes"]
                        rows[i]=decoder.decode(row["data"])
                        active.pop(i)
                        progress(len(rows)-1,len(order),order[i])
                        yield None
                    # Re-evaluate the memory reserve for new work. Never start
                    # nested numeric pools or exceed the initial CPU limit.
                    if pending and not active and cap<2:
                        cap=automatic_workers(len(order),native=True,cap=count)
                        if cap<2:
                            raise Unavailable("Resources no longer permit parallel review")
                    while pending and len(active)<min(count,cap):
                        check()
                        i=pending.pop(0);output=root/f"operation_{i}";output.mkdir()
                        env=dict(os.environ)
                        for key,sub in (("HOME","home"),("XDG_CONFIG_HOME","config"),("XDG_DATA_HOME","data"),
                                        ("XDG_CACHE_HOME","cache"),("FREECAD_USER_HOME","profile")):
                            p=output/sub;p.mkdir();env[key]=str(p)
                        import FreeCAD,Part
                        paths=(str(Path(__file__).resolve().parents[3]),str(Path(FreeCAD.__file__).parent),
                               str(Path(Part.__file__).parent),*sys.path)
                        env["PYTHONPATH"]=os.pathsep.join(dict.fromkeys(str(p) for p in paths if p))
                        if sys.platform=="win32":
                            env["PATH"]=os.pathsep.join((str(Path(FreeCAD.__file__).parent),
                                                        str(Path(Part.__file__).parent),env.get("PATH","")))
                            env["BENDSEQ_NATIVE_DLL_DIRS"]=os.pathsep.join((str(Path(FreeCAD.__file__).parent),str(Path(Part.__file__).parent)))
                        env.update(OMP_NUM_THREADS="1",OPENBLAS_NUM_THREADS="1",MKL_NUM_THREADS="1",QT_QPA_PLATFORM="offscreen")
                        with (output/"worker.log").open("wb") as log:
                            process=subprocess.Popen([executable,"-m",__name__,"--worker",str(snapshot),identity,
                               str(i),str(budget-(perf_counter()-began)),str(output)],env=env,
                               stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,
                               start_new_session=(os.name=="posix"),
                               creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
                        active[i]=process,output
                    if active:
                        # Give the GUI owner a timer turn; don't block it waiting
                        # for native computations in separate processes.
                        yield lambda stop: sleep(.025)
                check()
                ordered=[rows[i] for i in range(len(order))]
                yield from _rehydrate(session,cycle,data,ordered,check)
                if transport._read(snapshot/"manifest.json")["data"]["runtime"]!=transport._runtime():
                    raise Unavailable("Runtime changed during review")
                result=_merge(ordered,order,observer.mode,perf_counter()-began)
            finally:
                for p,_ in active.values():
                    transport._stop(p)
            report,paths,latest,negatives,forming,self_proofs=result
            if latest is not None:
                capture(*latest)
            observer.results=paths;observer.negatives=negatives
            observer.forming_proof_stats=forming;observer.self_proof_stats=self_proofs
            debug_event("CNC_PARALLEL_COMPLETE",operations=len(order),workers=count,
                        elapsed_seconds=report["elapsed_seconds"])
            return report
    except Exception as exc:
        # Never publish half a result or mutate the live observer on failure.
        debug_event("CNC_PARALLEL_FALLBACK",reason=type(exc).__name__+": "+str(exc),
                    elapsed_seconds=perf_counter()-began)
        return None


if __name__=="__main__":
    if len(sys.argv)!=7 or sys.argv[1]!="--worker":
        raise SystemExit("Internal worker only")
    output=Path(sys.argv[6])
    dll_dirs=[]
    if sys.platform=="win32" and hasattr(os,"add_dll_directory"):
        for directory in os.environ.get("BENDSEQ_NATIVE_DLL_DIRS","").split(os.pathsep):
            if directory and Path(directory).is_dir():
                dll_dirs.append(os.add_dll_directory(directory))
    try:
        _calculate(Path(sys.argv[2]),sys.argv[3],int(sys.argv[4]),float(sys.argv[5]),output)
    except Exception as exc:
        transport._write(output/"error.json",dict(type=type(exc).__name__,reason=str(exc)))
        raise
