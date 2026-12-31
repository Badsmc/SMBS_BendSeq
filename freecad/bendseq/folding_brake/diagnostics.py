"""Opt-in manual folding events in the existing local JSON journal."""
from functools import wraps
from time import monotonic, monotonic_ns
from traceback import format_exc
from ..core.kinematics2d.developer_debug_log import debug_event, is_debug_log_enabled

enabled = is_debug_log_enabled


def emit(event, **fields):
    if enabled():
        debug_event("FOLDING_" + event, machine_mode="FOLDING_BRAKE", **fields)


def pose_data(pose):
    if pose is None:
        return None
    return dict(phase=pose.phase, angle_deg=pose.angle_deg,
                leaf_angle_deg=pose.leaf_angle_deg, clamp_lift_mm=pose.clamp_lift_mm)


def layout_data(layout):
    if layout is None:
        return None
    fields=dict(layout.record(), spans_mm=layout.spans)
    tool=getattr(layout,"tool",None)
    if tool is not None:
        # Never duplicate native shape payloads in the opt-in frame journal.
        fields["tool"]={"id":tool.id,"name":tool.name,"imported":bool(tool.brep),
                        "geometry_estimated":tool.geometry_estimated,"section":tool.section,
                        "nose_radius_mm":tool.nose_radius_mm,"finger_height_mm":tool.finger_height_mm,
                        "finger_depth_mm":tool.finger_depth_mm,"finger_top_setback_mm":tool.finger_top_setback_mm,
                        "stock":fields["tool"]["stock"]}
    return fields


def report_data(report):
    if report is None:
        return None
    def findings(rows):
        return [dict(code=f.code, phase=f.phase, angle_deg=f.angle_deg, component=f.component,
                     volume_mm3=f.volume_mm3, pose=pose_data(f.pose),available_mm=f.available_mm,
                     required_mm=f.required_mm,overlap_bbox_mm=f.overlap_bbox_mm) for f in rows]
    result=dict(status=report.status, samples=report.samples, findings=findings(report.findings))
    if getattr(report,"trajectory",None):
        result["trajectory"]=report.trajectory.numeric()
    if report.trials:
        result["trials"]=[dict(tool_name=t.tool_name, opposite=t.opposite, lengths_mm=t.lengths_mm,
                               status=t.status, samples=t.samples, finished=t.finished,
                               findings=findings(t.findings)) for t in report.trials]
    return result


def operation_data(steps, index):
    op=steps[index]
    return dict(operation_id=op.operation_id, bend_id=op.bend_id,
                target_angle_deg=op.target_angle_deg, operation_index=index)


def trace_validation(kind):
    """Trace exact screens and auto search without changing their verdicts."""
    def decorate(fn):
        @wraps(fn)
        def run(session, steps, index, profile, *args, **kwargs):
            if not enabled():
                return fn(session, steps, index, profile, *args, **kwargs)
            started=monotonic()
            job=monotonic_ns()
            try:
                fields=operation_data(steps,index)
                if kind=="SCREEN":
                    fields.update(layout=layout_data(args[0] if args else kwargs.get("layout")))
                else:
                    fields.update(virtual=kwargs.get("virtual",False),
                                  tools=[{"id":tool.id,"name":tool.name} for tool in kwargs.get("tools",())])
                emit(kind+"_START", job_id=job, **fields,
                     profile=profile.record(), step_deg=kwargs.get("step_deg",5.),
                     seconds=kwargs.get("seconds"), deadline=kwargs.get("deadline"))
            except Exception:
                pass
            try:
                result=fn(session, steps, index, profile,*args,**kwargs)
            except Exception:
                emit(kind+"_ERROR",job_id=job,elapsed_s=monotonic()-started,traceback=format_exc())
                raise
            try:
                layout,report=result if kind=="AUTO" else (None,result)
                emit(kind+"_RESULT",job_id=job,elapsed_s=monotonic()-started,
                     selected_layout=layout_data(layout),report=report_data(report),**operation_data(steps,index))
            except Exception:
                pass
            return result
        return run
    return decorate
