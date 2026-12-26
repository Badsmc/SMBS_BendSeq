"""Offline shop document for this distinct machine type; shared print settings.

No fabricated press backgauge, punch, die, or CNC instructions. All statuses
are preliminary and displayed even if visual layers are disabled.
"""
from pathlib import Path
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


def export(path,session,steps,profile,name,layouts,reports,options,core,gui,*,pending=None,preview_layouts=None):
    from ..ui.bend_instructions_pdf import _flat_pattern_image
    path=Path(path)
    name=neutral_reference_name(name,profile)
    if name==REFERENCE_NAME:name=tr("folding_xws070_reference")
    render_layouts={**layouts,**(preview_layouts or {})}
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
        def txt(x,y,width,height,s,size=10,bold=False,color=black,*,top_align=False):
            f=gui.QFont(family);f.setPixelSize(max(8,round(size*options.text_scale/100)));f.setBold(bold)
            p.setFont(f);p.setPen(gui.QColor(color))
            p.drawText(core.QRectF(x,y,width,height),core.Qt.AlignLeft|(core.Qt.AlignTop if top_align else core.Qt.AlignVCenter)|core.Qt.TextWordWrap,str(s))
        def box(x,y,width,height):
            p.setPen(gui.QPen(gui.QColor("#cfd6dd"),1));p.setBrush(gui.QColor("#ffffff"))
            p.drawRoundedRect(core.QRectF(x,y,width,height),8,8)
        top=round(124*options.text_scale/100)
        def header():
            txt(4,0,w-8,round(34*options.text_scale/100),tr("folding_title")+" · "+session.part_label,18,True,accent)
            thickness=getattr(session.unfold_data,"thickness_mm",None)
            thickness_text=f"{thickness:.2f}" if isinstance(thickness,(float,int)) else "-"
            txt(4,round(35*options.text_scale/100),w-8,round(26*options.text_scale/100),
                name+" · "+tr("thickness_mm")+": "+thickness_text+
                " · "+tr("pdf_operations")+": "+str(len(steps)),10)
            yy=round(62*options.text_scale/100)
            txt(4,yy,w-8,top-yy-4,tr("folding_warning"),10,True)
        def footer():
            txt(4,h-44,w-8,40,tr("folding_transfer_unchecked"),9)
        def newpage():
            writer.newPage();header();footer()
        def missing(key):
            return tr("folding_finding_no_fingers" if key in (pending or {}) else "folding_finding_unassigned")
        def measurements(i):
            op=steps[i];f=getattr(session,"local_bend_dimensions_mm",{}).get(op.bend_id)
            l=dimension(session,steps,i,profile,render_layouts.get(op.operation_id),render_layouts) if options.includes("folded_edge_length") else None
            return ("F "+(f"{f:.2f}" if f is not None else "—")+" mm  ·  L "+(f"{l:.2f}" if l is not None else "—")+" mm")
        header();footer();y=top
        if options.includes("flat_pattern"):
            flat=_flat_pattern_image(session,steps,core,gui,include_legend=False)
            if isinstance(flat,tuple):flat=flat[0]
            if isinstance(flat,gui.QImage) and not flat.isNull():
                flat=image_for(flat,gui,options)
                hh=min(h*.31,w*flat.height()/max(1,flat.width()))
                scaled=flat.scaled(int(w-16),int(hh),core.Qt.KeepAspectRatio,core.Qt.SmoothTransformation)
                p.drawImage(core.QPointF((w-scaled.width())/2,y),scaled);y+=hh+8
        if options.includes("reference"):
            for i,op in enumerate(steps):
                row_height=max(46,round(46*options.text_scale/100))
                if y+row_height>h-44:newpage();y=top
                box(4,y,w-8,row_height-3)
                layout=render_layouts.get(op.operation_id)
                marker=" · "+tr("folding_finding_virtual_tooling") if layout and layout.virtual else ""
                txt(12,y,w*.36,row_height-3,f"{i+1:02d} · {op.operation_id} · {op.target_angle_deg:+.1f}°"+marker,12,True,accent)
                txt(w*.37,y,w*.32,row_height-3,measurements(i),10)
                txt(w*.72,y,w*.26,row_height-3,status(reports.get(op.operation_id)) if layout else missing(op.operation_id),10,True)
                y+=row_height
        if options.includes("cards"):
            # Never split an operation card. At larger font sizes reduce the
            # number per page instead of clipping the drawing or warnings.
            count=min(options.positions_per_page,4 if not options.landscape else 2,
                      3 if options.text_scale>115 else 4)
            count=max(1,count);height=(h-top-44)/count
            for i,op in enumerate(steps):
                if i%count==0 and (i or options.includes("reference") or options.includes("flat_pattern")):newpage()
                y=top+(i%count)*height
                box(4,y,w-8,height-4)
                layout=render_layouts.get(op.operation_id);report=reports.get(op.operation_id)
                heading_color=ink("#a12419",options) if report and report.status=="COLLISION" else accent
                txt(12,y+4,w-24,29,f"{i+1:02d}/{len(steps):02d} · {op.operation_id} · {op.target_angle_deg:+.2f}°   |   {status(report)}",13,True,heading_color)
                lines=[measurements(i),tr("folding_bend_length")+f": {bend_length(session,op.bend_id):.2f} mm"]
                if layout is not None:
                    if layout.virtual and not any(f.code=="VIRTUAL_TOOLING" for f in getattr(report,"findings",())):
                        lines.append(tr("folding_finding_virtual_tooling"))
                    tool=getattr(layout,"tool",None)
                    if tool is not None:
                        lines.append(tr("punch")+": "+tool.name)
                    if layouts.get(op.operation_id)!=layout:
                        lines.append(tr("suggested_segment_layout_visual_only"))
                    if options.includes("segment_text"):
                        lines.append(tr("folding_fingers")+": "+" + ".join(f"{v:g}" for v in layout.lengths_mm)+" mm")
                    lines.append("X: "+f"{layout.part_x_mm:+.2f} mm · "+tr("folding_opposite" if layout.opposite else "folding_normal"))
                elif not any(f.code in ("NO_FINGERS","UNASSIGNED") for f in getattr(report,"findings",())):
                    lines.append(missing(op.operation_id))
                if report and report.findings:lines.append(details(report))
                text_width=w*.34
                txt(12,y+39,text_width-12,height-49,"\n".join(lines),10,top_align=True)
                finding=next((f for f in getattr(report,"findings",()) if f.pose is not None and
                              f.code in ("COLLISION","FRAME_CONTACT")),None) if options.shows("collision") else None
                if layout and (options.includes("before") or options.includes("after") or options.includes("tool_layout") or finding):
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
                                diagram=image(core,gui,rows_for_geometry(g,pose,options),720,300,options)
                            iw=(w-text_width-20)/len(poses);ih=height-62
                            txt(text_width+8+j*iw,y+32,iw,18,caption,9,True)
                            scaled=diagram.scaled(int(iw),int(ih),core.Qt.KeepAspectRatio,core.Qt.SmoothTransformation)
                            p.drawImage(core.QPointF(text_width+8+j*iw+(iw-scaled.width())/2,y+50),scaled)
                    except (ValueError,RuntimeError,TypeError,AttributeError) as exc:
                        if enabled():emit("PDF_IMAGE_ERROR",operation_id=op.operation_id,error=str(exc))
                        txt(text_width,y+34,w-text_width-16,height-42,tr("folding_finding_geometry_unverified"),10)
        p.end()
        del writer
        if not Path(tmp).stat().st_size>100:raise RuntimeError("Empty folding PDF")
        os.replace(tmp,path)
    finally:
        if p.isActive():p.end()
        if tmp and os.path.exists(tmp):os.unlink(tmp)
