"""Machine-space observations for one operation. Never trust old collision results."""
from math import dist


def sections(setup, kind, length, clamps):
    from ..core.kinematics2d.virtual_segments import layout, preview_spans
    station = getattr(setup, "station_layout", None)
    if station:
        return [dict(tool=p.tool, start_mm=p.span[0], end_mm=p.span[1],
                     centre_mm=p.x, length_mm=p.length, rotation_deg=180 if p.reverse else 0,
                     cut_side=p.side, cut_mm=p.cut) for p in station.layout.row(kind)]
    tool = getattr(setup,kind,None)
    if not tool:
        return []
    spans = getattr(setup,kind+"_section_spans_xm",())
    effective = getattr(setup,"effective_"+kind+"_length_mm",lambda _:None)(length)
    origin = getattr(setup,"station_xm_mm",0.)
    parts = ()
    if not spans and effective:
        if setup.match_active_bend_length:
            saved = getattr(setup,"virtual_segments",())
            upper = kind=="punch"
            parts = (saved[0 if upper else 1] if saved else
                     layout(tool,effective,punch=upper,clamps=clamps if upper else None))
        spans = (preview_spans(parts,effective,origin) if parts else
                 ((origin-effective/2,origin+effective/2),))
    result = []
    for i,(a,b) in enumerate(spans):
        row = dict(tool=tool.tool_id,start_mm=a,end_mm=b,centre_mm=(a+b)/2,length_mm=b-a,
                   rotation_deg=180 if getattr(tool,"punch_reversed",False) else 0)
        if parts:
            row.update(stock_mm=parts[i][0],cut_side=parts[i][1],cut_mm=parts[i][2])
        result.append(row)
    return result


def collision_rows(panel):
    if getattr(panel,"_collision_preview_tools",None):
        return {}
    result = {}
    for hit in getattr(panel,"_mesh_collision_hits",()):
        if not isinstance(hit,dict):
            continue
        row = {k:hit[k] for k in ("phase","tool","component","fraction","angle_deg",
               "ram_z_mm","formed_bend_depth_mm","formed_bend_angle_deg","occ_overlap_volume_mm3","overlap_bbox_xyz_mm","conditional")
               if k in hit}
        result.setdefault(hit.get("operation"),[]).append(row)
    return result


def snapshot(bend, setup, clamps, start, target, gauge, hits):
    zone = bend.bend_zone
    axis = bend.axis_xyz
    length = dist(*axis)
    station = getattr(setup,"station_layout",None)
    config = station.config if station else clamps
    centres = config.centres_mm if config else ()
    fingers = [dict(id=i,station_mm=gauge[k],depth_mm=gauge["X"],height_mm=gauge["R"])
               for i,k in enumerate(("Z1","Z2"),1) if k in gauge]
    return dict(start_deg=start,delta_deg=target-start,flip_required=target<0,
                axis_mm=[list(p) for p in axis],length_mm=length,radius_mm=zone.inner_radius_mm,
                kfactor=zone.k_factor_ansi,allowance_mm=zone.bend_allowance_mm,
                origin_mm=getattr(setup,"station_xm_mm",0.),
                clamps=[dict(id=i,centre_mm=x,width_mm=config.width_mm)
                        for i,x in enumerate(centres,1)],
                punches=sections(setup,"punch",length,config),
                dies=sections(setup,"die",length,config),fingers=fingers,contacts=hits)
