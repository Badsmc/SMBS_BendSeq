"""Offline shop document for this distinct machine type; shared print settings.

No fabricated press backgauge, punch, die, or CNC instructions. All statuses
are preliminary and displayed even if visual layers are disabled.
"""
from pathlib import Path
from functools import lru_cache
from math import ceil
from tempfile import NamedTemporaryFile
import os

from ..ui.localization import tr
from ..ui.pdf_appearance import ink, image_for
from ..ui.operation_dimensions import post_operation_dimension
from .labels import status, details
from .kinematics import bend_length,Pose
from .geometry import Geometry
from .preview import rows_for_geometry,image,section_image
from .diagnostics import enabled,emit
from .models.reference import REFERENCE_NAME,neutral_reference_name


def dimension(session,steps,index,profile,layout,prior_layouts=None):
    if layout is None:return None
    try:
        g=Geometry(session,steps,index,profile,layout,prior_layouts=prior_layouts)
        g.state.set_angle(g.bid,g.target)
        return post_operation_dimension(session,g.state,steps[index])[0]
    except (ValueError,RuntimeError,AttributeError,TypeError) as exc:
        if enabled():emit("PDF_DIMENSION_ERROR",operation_id=steps[index].operation_id,error=str(exc))
        return None


def export(path,session,steps,profile,name,layouts,reports,options,core,gui,*,pending=None,rejected=None):
    from ..ui.bend_instructions_pdf import _flat_pattern_image
    from ..ui.operation_checks import unrepresented_zone_warning
    geometry_warning=unrepresented_zone_warning(session)
    path=Path(path)
    name=neutral_reference_name(name,profile)
    machine_id=name
    if name==REFERENCE_NAME:name=tr("folding_xws070_reference")
    from ..ui.program_mark import draw,program_id
    from .program import generate
    try:
        mark_id=program_id(generate(session,machine_id,profile,layouts,pending=pending,
                                   virtual=any(row.virtual for row in layouts.values())))
    except (ValueError,TypeError,AttributeError):
        mark_id=None
    render_layouts=layouts
    rejected=rejected or {}
    tmp=None
    with NamedTemporaryFile(dir=path.parent,suffix=".pdf",delete=False) as f:tmp=f.name
    writer=gui.QPdfWriter(tmp)
    writer.setResolution(96)
    page=gui.QPageLayout(gui.QPageSize(gui.QPageSize.A4),gui.QPageLayout.Landscape if options.landscape
                         else gui.QPageLayout.Portrait,core.QMarginsF(9,9,9,9))
    writer.setPageLayout(page)
    p=gui.QPainter()
    try:
        if not p.begin(writer):raise RuntimeError("Cannot create folding PDF")
        w=writer.width();h=writer.height();accent=ink("#105fb7",options);black=ink("#192633",options)
        family={"sans-serif":"Sans Serif","serif":"Serif","monospace":"Monospace"}[options.font_family]
        def font(size,bold=False):
            f=gui.QFont(family);f.setPixelSize(max(8,round(size*options.text_scale/100)));f.setBold(bold)
            return f
        def text_height(s,width,size=10,bold=False):
            return ceil(gui.QFontMetricsF(font(size,bold)).boundingRect(
                core.QRectF(0,0,width,100000.),int(core.Qt.TextWordWrap),str(s)).height())
        def txt(x,y,width,height,s,size=10,bold=False,color=black,*,top_align=False):
            p.setFont(font(size,bold));p.setPen(gui.QColor(color))
            p.drawText(core.QRectF(x,y,width,height),core.Qt.AlignLeft|(core.Qt.AlignTop if top_align else core.Qt.AlignVCenter)|core.Qt.TextWordWrap,str(s))
        def box(x,y,width,height):
            p.setPen(gui.QPen(gui.QColor("#cfd6dd"),1));p.setBrush(gui.QColor("#ffffff"))
            p.drawRoundedRect(core.QRectF(x,y,width,height),8,8)
        top=round(124*options.text_scale/100)
        header_warning=tr("folding_warning")
        if geometry_warning:
            header_warning+="\n"+geometry_warning
            yy=round(62*options.text_scale/100)
            top=max(top,yy+text_height(header_warning,w-8,10,True)+8)
        def header():
            if mark_id:
                draw(p,core,gui,w-51,0,49,mark_id)
            txt(4,0,w-62,round(34*options.text_scale/100),tr("folding_title")+" · "+session.part_label,18,True,accent)
            thickness=getattr(session.unfold_data,"thickness_mm",None)
            thickness_text=f"{thickness:.2f}" if isinstance(thickness,(float,int)) else "-"
            txt(4,round(35*options.text_scale/100),w-62,round(26*options.text_scale/100),
                name+" · "+tr("thickness_mm")+": "+thickness_text+
                " · "+tr("pdf_operations")+": "+str(len(steps))+(" · "+mark_id if mark_id else ""),10)
            yy=round(62*options.text_scale/100)
            txt(4,yy,w-8,top-yy-4,header_warning,10,True)
        def footer():
            txt(4,h-44,w-8,40,tr("folding_transfer_unchecked"),9)
        def newpage():
            writer.newPage();header();footer()
        def missing(key):
            return tr("folding_finding_no_fingers" if key in (pending or {}) else "folding_finding_unassigned")
        def evaluation(key):
            report=reports.get(key)
            if report is not None:
                if geometry_warning and report.status=="SAMPLED_CLEAR":
                    return tr("folding_status_unverified")
                return status(report)
            if key in rejected:return tr("rejected")+" · "+status(rejected[key])
            return status(None) if key in layouts else missing(key)
        @lru_cache(maxsize=None)
        def measurements(i):
            op=steps[i];f=getattr(session,"local_bend_dimensions_mm",{}).get(op.bend_id)
            l=dimension(session,steps,i,profile,render_layouts.get(op.operation_id),render_layouts) if options.includes("folded_edge_length") else None
            result="F "+(f"{f:.2f}" if f is not None else "—")+" mm"
            if options.includes("folded_edge_length"):
                result+="  ·  L "+(f"{l:.2f}" if l is not None else "—")+" mm"
            return result
        summary=[]
        if options.includes("reference"):
            for i,op in enumerate(steps):
                layout=render_layouts.get(op.operation_id)
                marker=" · "+tr("folding_finding_virtual_tooling") if layout and layout.virtual else ""
                title=f"{i+1:02d} · {op.operation_id} · {op.target_angle_deg:+.1f}°"+marker
                verdict=evaluation(op.operation_id)
                row_height=max(46,round(46*options.text_scale/100),
                    8+text_height(title,w*.36,12,True),8+text_height(verdict,w*.26,10,True))
                summary.append((i,title,verdict,row_height))
        header();footer();y=top
        if options.includes("flat_pattern"):
            flat=_flat_pattern_image(session,steps,core,gui,include_legend=False)
            if isinstance(flat,tuple):flat=flat[0]
            if isinstance(flat,gui.QImage) and not flat.isNull():
                flat=image_for(flat,gui,options)
                hh=min(h*.31,w*flat.height()/max(1,flat.width()))
                # Preserve the combined overview at large font sizes and
                # landscape orientation whenever the drawing can still fit
                # at a readable size. Extremely long tables must paginate.
                budget=h-top-44-sum(row[3] for row in summary)-8
                if budget>=90:hh=min(hh,budget)
                scaled=flat.scaled(int(w-16),int(hh),core.Qt.KeepAspectRatio,core.Qt.SmoothTransformation)
                p.drawImage(core.QPointF((w-scaled.width())/2,y),scaled);y+=scaled.height()+8
        for i,title,verdict,row_height in summary:
            if y+row_height>h-44:newpage();y=top
            box(4,y,w-8,row_height-3)
            txt(12,y,w*.36,row_height-3,title,12,True,accent)
            txt(w*.37,y,w*.32,row_height-3,measurements(i),10)
            txt(w*.72,y,w*.26,row_height-3,verdict,10,True)
            y+=row_height
        def collision_finding(report):
            return next((f for f in getattr(report,"findings",()) if f.pose is not None and
                         f.code in ("COLLISION","FRAME_CONTACT")),None) if options.shows("collision") else None
        card_indices=(list(range(len(steps))) if options.includes("cards") else
                      [i for i,op in enumerate(steps) if collision_finding(reports.get(op.operation_id))])
        if card_indices:
            # Four cards is a maximum, not a fixed height that can hide
            # a long warning or a large-font translation. Keep every card
            # whole, enlarging the row and reducing the count when needed.
            count=max(1,min(options.positions_per_page,4 if not options.landscape else 2,
                            3 if options.text_scale>115 else 4))
            available=h-top-44
            base=available/count
            if options.includes("reference") or options.includes("flat_pattern"):newpage()
            y=top
            on_page=0
            for i in card_indices:
                op=steps[i];key=op.operation_id
                layout=render_layouts.get(key);report=reports.get(key)
                heading_color=ink("#a12419",options) if report and report.status=="COLLISION" else accent
                title=f"{i+1:02d}/{len(steps):02d} · {key} · {op.target_angle_deg:+.2f}°   |   {evaluation(key)}"
                lines=[measurements(i),tr("folding_bend_length")+f": {bend_length(session,op.bend_id):.2f} mm"]
                if layout is not None:
                    if layout.virtual and not any(f.code=="VIRTUAL_TOOLING" for f in getattr(report,"findings",())):
                        lines.append(tr("folding_finding_virtual_tooling"))
                    tool=getattr(layout,"tool",None)
                    if tool is not None and options.includes("tool_details"):
                        lines.append(tr("punch")+": "+tool.name)
                    if options.includes("segment_text"):
                        lines.append(tr("folding_fingers")+": "+" + ".join(f"{v:g}" for v in layout.lengths_mm)+" mm")
                    lines.append("X: "+f"{layout.part_x_mm:+.2f} mm · "+tr("folding_opposite" if layout.opposite else "folding_normal"))
                elif not any(f.code in ("NO_FINGERS","UNASSIGNED") for f in getattr(report,"findings",())):
                    lines.append(missing(key))
                if report and report.findings:lines.append(details(report))
                # A rejected automatic trial is NOT a collision of the
                # assigned tool. Print its warning, never draw its pose on
                # another layout or use it as physical clearance evidence.
                if key in rejected:
                    lines.append(tr("rejected")+" · "+details(rejected[key]))
                finding=collision_finding(report)
                has_image=bool(layout and (options.includes("before") or options.includes("after") or options.includes("tool_layout") or finding))
                text_width=w*.34 if has_image else w-12
                body="\n".join(lines)
                title_h=max(29,text_height(title,w-24,13,True)+6)
                text_h=text_height(body,text_width-12)
                height=max(base,title_h+text_h+20,title_h+100 if has_image else 0)
                if height>available:
                    # No truncation of diagnostic text even in an unusually
                    # long record: use a full-width text-only card and keep
                    # the original diagram on its own following card.
                    if not has_image:raise ValueError(tr("pdf_select_section"))
                    text_width=w-12
                    text_h=text_height(body,text_width-12)
                    height=max(base,title_h+text_h+20)
                    if height>available:raise ValueError(tr("pdf_select_section"))
                    separate_image=True
                else:separate_image=False
                if on_page>=count or y+height>h-44+1e-6:
                    newpage();y=top;on_page=0
                box(4,y,w-8,height-4)
                txt(12,y+4,w-24,title_h,title,13,True,heading_color)
                txt(12,y+title_h+10,text_width-12,height-title_h-16,body,10,top_align=True)
                if has_image:
                    if separate_image:
                        newpage();y=top;on_page=0
                        height=available;text_width=0
                        box(4,y,w-8,height-4)
                        txt(12,y+4,w-24,title_h,title,13,True,heading_color)
                    try:
                        g=Geometry(session,steps,i,profile,layout,prior_layouts=render_layouts)
                        poses=[]
                        if options.includes("before"):poses.append((Pose("CLAMP",g.start,0.,0.),tr("pdf_content_before"),None))
                        if options.includes("after") or (not poses and not finding):
                            poses.append((Pose("FOLD",g.target,abs(g.target),0.),tr("pdf_content_after"),None))
                        if finding:
                            poses.append((finding.pose,tr("pdf_evidence")+f" {finding.angle_deg:+.1f}°",finding))
                        for j,(pose,caption,evidence) in enumerate(poses):
                            if options.right_view=="section" or evidence is not None:
                                diagram=section_image(core,gui,g,pose,options,finding=evidence,width=600,height=450)
                            else:
                                diagram=image(core,gui,rows_for_geometry(g,pose,options),720,500,options)
                            iw=(w-text_width-20)/len(poses);ih=height-title_h-33
                            txt(text_width+8+j*iw,y+title_h+3,iw,18,caption,9,True)
                            scaled=diagram.scaled(int(iw),int(ih),core.Qt.KeepAspectRatio,core.Qt.SmoothTransformation)
                            p.drawImage(core.QPointF(text_width+8+j*iw+(iw-scaled.width())/2,y+title_h+22),scaled)
                    except (ValueError,RuntimeError,TypeError,AttributeError) as exc:
                        if enabled():emit("PDF_IMAGE_ERROR",operation_id=key,error=str(exc))
                        txt(text_width,y+title_h+8,w-text_width-16,height-title_h-16,tr("folding_finding_geometry_unverified"),10)
                y+=height;on_page+=1
        elif options.shows("collision") and not (options.includes("reference") or options.includes("flat_pattern")):
            txt(12,top,w-24,64,tr("pdf_no_findings"),12,True)
        p.end()
        del writer
        if not Path(tmp).stat().st_size>100:raise RuntimeError("Empty folding PDF")
        os.replace(tmp,path)
    finally:
        if p.isActive():p.end()
        if tmp and os.path.exists(tmp):os.unlink(tmp)
