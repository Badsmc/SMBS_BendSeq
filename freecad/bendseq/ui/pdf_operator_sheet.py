"""Compact operator-document presentation. Geometry and evidence remain immutable."""
from dataclasses import dataclass, field
from datetime import date
from html import escape
from math import isfinite
from .localization import tr
from .pdf_bend_table import bend_colors, _stock_parts
from .pdf_folded_dimension import folded_length_text


@dataclass
class PrintWarning:
    code: str
    text: str
    confirmed: bool
    operations: list = field(default_factory=list)


class WarningRegistry:
    def __init__(self):
        self.items = {}

    def add(self, operation, text, confirmed=False):
        if not text:
            return None
        key = (str(text), bool(confirmed))
        if key not in self.items:
            self.items[key] = PrintWarning(f"W{len(self.items)+1:02d}",key[0],key[1])
        entry = self.items[key]
        if operation not in entry.operations:
            entry.operations.append(operation)
        return entry

    def markers(self, entries):
        return " ".join(f'<b style="color:{"#a12419" if e.confirmed else "#804500"}">[{e.code}]</b>'
                        for e in {e.code:e for e in entries}.values())

    def blocks(self, all_ids):
        entries=list(self.items.values())
        for start in range(0,len(entries),5):
            html=f'<h2>{escape(tr("pdf_print_warnings"))}</h2>'
            for e in entries[start:start+5]:
                ops=tr("pdf_print_all_operations") if set(e.operations)==set(all_ids) else ", ".join(e.operations)
                color="#a12419" if e.confirmed else "#804500"
                html+=f'<p><b style="color:{color}">[{e.code}] · {escape(ops)}</b> — {escape(e.text)}</p>'
            yield html


@dataclass
class LayoutGroup:
    code: str
    data: object
    operations: list = field(default_factory=list)
    image: tuple | None = None


class LayoutRegistry:
    """Group only identical complete axial layout records; never by bend length alone."""
    def __init__(self):
        self.groups=[]

    def add(self, op, data):
        group=next((x for x in self.groups if x.data==data),None)
        if group is None:
            group=LayoutGroup(f"R{len(self.groups)+1:02d}",data)
            self.groups.append(group)
        group.operations.append(op)
        return group

    def common_clamps(self):
        if self.groups and self.groups[0].data.clamps and all(
                g.data.clamps==self.groups[0].data.clamps for g in self.groups):
            from .pdf_tooling_layout import layout_text
            return layout_text(self.groups[0].data)[-1]
        return ""


@dataclass
class PrintOperation:
    op: object
    setup: object
    gauge: object
    flat: float | None
    folded: float | None
    reverse: bool
    initial: float
    group: LayoutGroup | None = None
    warnings: tuple = ()
    tool_codes: tuple = ()
    tool_details: tuple = ()
    dimension_name: str | None = None
    section_note: str = ""
    options: object = None
    axis: tuple = ()
    hit_label: str = ""


def _value(value):
    return folded_length_text(value)


def gauge_values(gauge):
    if gauge.stop is None:
        return ("—","—","—")
    return (gauge.table_value(),f"{gauge.stop.z_mm:+.2f}",
            ", ".join(f"{x:+.2f}" for x in gauge.stations) or "—")


def _number(value, *, bold=False):
    color="#804500" if value.endswith("*") else "#485e72" if value=="—" else ""
    attr=f' style="color:{color}"' if color else ""
    text=escape(value)
    return f'<b{attr}>{text}</b>' if bold or color else text


def _table(headers, rows, widths):
    html='<table width="100%" cellspacing="0" cellpadding="3"><tr>'
    for title,w in zip(headers,widths):
        html+=f'<th width="{w}%" align="center">{title}</th>'
    html+='</tr>'
    for i,cells in enumerate(rows):
        html+=f'<tr bgcolor="{"#f0f4f9" if i%2==0 else "#ffffff"}">'
        for cell,align in cells:
            html+=f'<td align="{align}" valign="middle">{cell}</td>'
        html+='</tr>'
    return html+"</table>"


def metadata_html(session, drawing, count):
    from freecad.bendseq import __version__
    thickness=getattr(session.unfold_data,"thickness_mm",None)
    metal=f"{thickness:.2f}" if isinstance(thickness,(float,int)) and isfinite(thickness) and thickness>0 else "—"
    # Unfold's MaterialSheet is a K-factor table, not a confirmed material grade.
    material=getattr(session.unfold_data,"material_name",None)
    material=material.strip() if isinstance(material,str) and material.strip() else "—"
    return (f'<h2>{escape(drawing)}</h2><p><b>{escape(tr("thickness_mm"))}: {escape(metal)}</b>'
            f' · {escape(tr("pdf_print_material"))}: {escape(material)} · {escape(tr("pdf_operations"))}: {count}'
            f' · v{escape(__version__)} · {date.today().isoformat()}</p>')


class ToolLegend:
    def __init__(self, diagrams, options, core, gui, colors):
        self.entries={}
        self.diagrams,self.options,self.core,self.gui,self.colors=diagrams,options,core,gui,colors

    def code(self, kind, tool_id, name, setup=None, angle=None):
        profile=getattr(setup,kind,None)
        provenance=(str(getattr(profile,"source_file","")),repr(getattr(profile,"bbox",None)),
                    repr(getattr(profile,"orientation",None))) if profile is not None else ()
        key=(kind,tool_id,name,angle,provenance)
        if key in self.entries:
            return self.entries[key][0]
        code=("P" if kind=="punch" else "D")+f"{1+sum(k[0]==kind for k in self.entries):02d}"
        image=""
        if setup is not None:
            try:
                from .tool_section_preview import draw_tool_section
                outer,holes=getattr(setup,kind+"_polygons_machine")()
                if outer:
                    pix=draw_tool_section((outer,*holes),self.gui.QColor(self.colors[kind]),self.core,self.gui,
                                          opacity=self.options.alpha(kind))
                    filename=f"summary-{code}.png"
                    self.diagrams.append((filename,pix.toImage()))
                    image=f'<img width="58" height="38" src="{filename}">'
            except (AttributeError,TypeError,ValueError,RuntimeError):
                pass
        self.entries[key]=(code,image)
        return code

    def for_operation(self, record):
        if not self.options.includes("tool_details"):
            return ()
        result=[]
        for kind in ("punch","die"):
            if not self.options.shows(kind):
                continue
            profile=getattr(record.setup,kind,None)
            codes=[]
            if profile is not None:
                from ..core.kinematics2d.punch_orientation import punch_angle
                angle=punch_angle(profile) if kind=="punch" else None
                tool_id=str(getattr(profile,"tool_id","") or getattr(profile,"name",""))
                name=str(getattr(profile,"name","") or tool_id)
                codes.append(self.code(kind,tool_id,name,record.setup,angle))
            # Include every distinct active piece and its orientation, not merely the representative profile.
            if record.group:
                for piece in record.group.data.segments:
                    if piece.kind!=kind or not piece.active:
                        continue
                    piece_angle=(180 if piece.reverse else 0) if kind=="punch" else None
                    if profile is not None and piece.tool==getattr(profile,"tool_id",None) and piece_angle==angle:
                        continue
                    code=self.code(kind,piece.tool,piece.tool,angle=piece_angle)
                    if code not in codes:
                        codes.append(code)
            result.extend(codes or ["—"])
        return tuple(result)

    def blocks(self):
        rows=[]
        for (kind,tool_id,name,angle,_),(code,image) in self.entries.items():
            label=name if name==tool_id else f"{name} ({tool_id})"
            if angle is not None:
                label+=f" · {angle}°"
            rows.append((image,f'<b>{code}</b> {escape(label)}'))
        for start in range(0,len(rows),6):
            html=f'<h2>{escape(tr("pdf_print_tools"))}</h2><table width="100%" cellspacing="2" cellpadding="1">'
            group=rows[start:start+6]
            for i in range(0,len(group),2):
                html+='<tr>'+''.join(f'<td width="9%">{img}</td><td width="41%">{txt}</td>' for img,txt in group[i:i+2])+'</tr>'
            yield html+"</table>"


def summary_tables(records, options, direction, warning_registry):
    if not records:
        return
    operations=[r.op for r in records]
    inks=bend_colors(operations)
    # A full row is never broken between sheets; repeated column names on each strip.
    capacity=max(4, int((15 if options.landscape else 12)*min(1.,100/options.text_scale)))
    for start in range(0,len(records),capacity):
        rows=[]
        for number,r in enumerate(records[start:start+capacity],start+1):
            s,z,x=gauge_values(r.gauge)
            angle=f"{r.op.target_angle_deg:+.2f}°"
            orient=f"{180 if r.reverse else 0}°"
            identity=f'<b style="color:{inks[r.op.bend_id]}">■ {number:02d} {escape(r.op.operation_id)}</b>'
            marks=warning_registry.markers(r.warnings)
            if marks:
                identity+=f'<br>{marks}'
            if r.hit_label:
                ink="#a12419" if any(w.confirmed for w in r.warnings) else "#804500"
                identity+=f'<br><b style="color:{ink}">{escape(r.hit_label)}</b>'
            setup=" · ".join(filter(None,(r.group.code if r.group else "", " / ".join(r.tool_codes))))
            if not r.group and options.includes("tool_details"):
                if getattr(r.setup,"station_xm_mm",0.):
                    setup+=f" · X₀={r.setup.station_xm_mm:+g}"
                if options.includes("segment_text"):
                    parts=[]
                    stack=getattr(r.setup,"station_layout",None)
                    for kind in ("punch","die"):
                        if not options.shows(kind):
                            continue
                        if stack:
                            desc=" / ".join(f"{p.tool} {p.length:g} @ {p.x:+g}"+(f" {tr(p.side)} {p.cut:g}" if p.side else "") for p in stack.layout.active(kind))
                        else:
                            # Preserve nominal stock lengths, no fabricated positions.
                            desc=" + ".join(f"{a:g}"+(f" ({tr(b)} {c:g})" if b else "") for a,b,c in _stock_parts(r.setup,kind,r.axis))
                        if desc:
                            parts.append(desc)
                    if parts:
                        setup += " · " + " / ".join(parts)
            row=[(identity,"left"),(f'<b>{escape(direction(r.op.target_angle_deg))} {angle}</b><br>{escape(tr("part_rotation"))}: {orient}',"left")]
            if options.includes("folded_edge_length"):
                row.append((_number(_value(r.flat)),"right"))
            row.extend([(_number(s,bold=True),"right"),(_number(z),"right"),(_number(x),"right")])
            if options.includes("folded_edge_length"):
                row.append((_number(_value(r.folded),bold=True),"right"))
            row.append((escape(setup) or "—","center"))
            rows.append(row)
        headers=["№ / ID",escape(tr("bend_angle"))]
        widths=[17,22]
        if options.includes("folded_edge_length"):
            headers.append("F");widths.append(8)
        headers+=["S","Z","X"];widths += [11,10,12]
        if options.includes("folded_edge_length"):
            headers.append("L");widths.append(8)
        headers.append(escape(tr("tool_layout")));widths.append(12 if options.includes("folded_edge_length") else 28)
        yield f'<h2>{escape(tr("pdf_print_summary"))} · {escape(tr("unit_mm"))}</h2>'+_table(headers,rows,widths)


def layout_block(group, *, common_clamps=False):
    from .pdf_tooling_layout import layout_text,layout_notes
    name,w,h=group.image
    positions=layout_text(group.data,include_ids=True)
    if common_clamps and group.data.clamps:
        positions=positions[:-1]
    return (f'<b>{escape(tr("tool_layout"))} {group.code}</b> · {escape(", ".join(group.operations))}<br>'
            f'<span class="muted">{escape(layout_notes(group.data))}</span><br>'
            f'<img width="{w}" height="{h}" src="{name}"><br>'
            '<span class="muted">'+"<br>".join(escape(row) for row in positions)+'</span>')


def group_blocks(groups, common_clamps):
    repeated=[g for g in groups if len(g.operations)>1]
    for i in range(0,len(repeated),2):
        html=f'<h2>{escape(tr("pdf_print_shared_layouts"))}</h2><table width="100%" cellspacing="2" cellpadding="1"><tr>'
        for g in repeated[i:i+2]:
            html+=f'<td width="50%" valign="top">{layout_block(g,common_clamps=bool(common_clamps))}</td>'
        yield html+"</tr></table>"


def overview_sheets(blocks,width,height,document):
    """Measure whole sections and only shrink modestly; repeat table headers by strip."""
    tw=width-12
    sizes=[]
    for html in blocks:
        document.setTextWidth(tw)
        document.setHtml("<html><body>"+html+"</body></html>")
        sizes.append(max(1,document.size().height()))
    start=0
    while start<len(blocks):
        end=start+1
        while end<len(blocks) and sum(sizes[start:end+1])*.86 + (end-start+1)*10 <= height:
            end+=1
        group=sizes[start:end]
        scale=min(1.,(height-len(group)*10)/sum(group))
        y=0.
        sheet=[]
        for html,h in zip(blocks[start:end],group):
            slot=h*scale+10
            sheet.append((html,(0.,y,width,slot),tw))
            y+=slot
        yield sheet
        start=end


def operator_card(number,total,record,colors,direction,registry,shared_layout,common_clamps):
    """Information hierarchy: operation, setup numbers, then illustrations."""
    r=record
    opt=r.options
    op=r.op
    ink=colors[op.bend_id]
    angle=f"{op.target_angle_deg:+.2f}°"
    if abs(r.initial)>1e-8 or op.kind!="SINGLE":
        angle=f"{r.initial:+.2f}° → {angle}"
        stage={"PREBEND":"prebend","FINISH":"finish_bend"}.get(op.kind)
        if stage:
            angle+=" · "+tr(stage)
    marks=registry.markers(r.warnings)
    if r.hit_label:
        status_ink="#a12419" if any(w.confirmed for w in r.warnings) else "#804500"
        marks=f'<b style="color:{status_ink}">{escape(r.hit_label)}</b> '+marks
    group_label=f'{escape(tr("tool_layout"))} {r.group.code}' if r.group else ""
    html=(f'<table width="100%" cellspacing="0" cellpadding="3" bgcolor="#eaf3ff"><tr>'
          f'<td><b style="color:{ink};font-size:18px">■ {number:02d}/{total:02d} · {escape(op.operation_id)}</b></td>'
          f'<td><b style="font-size:17px">{escape(angle)} {escape(direction(op.target_angle_deg))}</b></td>'
          f'<td align="right"><b>{group_label}</b> {marks}</td></tr></table>')
    s,z,x=gauge_values(r.gauge)
    metrics=[(tr("part_rotation"),f"{180 if r.reverse else 0}°"),("S",s),("Z",z),("X",x)]
    if opt.includes("folded_edge_length"):
        metrics.extend((("F",_value(r.flat)),("L",_value(r.folded))))
    html+='<table width="100%" cellspacing="0" cellpadding="3" bgcolor="#f4f7fa"><tr>'
    for label,value in metrics:
        html+=(f'<td align="center"><span class="muted">{escape(label + ", " + tr("unit_mm") if label in ("S","Z","X","F","L") else label)}</span><br>'
               f'<b style="font-size:16px;font-family:monospace">{_number(value)}</b></td>')
    html+='</tr></table>'
    if r.group:
        a,b=r.group.data.bend_span
        html+=f'<p><b>{r.group.code}</b> · X₀ = {r.group.data.station:+g} · {escape(tr("bend"))} {b-a:g} {escape(tr("unit_mm"))}: {b:+g} … {a:+g}'
        if r.tool_codes:
            html+=" · "+escape(" / ".join(r.tool_codes))
        if r.group.data.virtual:
            html+=" · "+escape(tr("virtual"))
        elif r.group.data.nominal:
            html+=" · "+escape(tr("pdf_nominal"))
        html+='</p>'
    elif r.tool_details:
        html+='<p>'+" · ".join(f'<b>{escape(label)}:</b> {escape(value)}' for label,value in r.tool_details)+'</p>'
    # Headings and pictures are separate rows rather than a line break in a cell.
    pictures=[(tr("pdf_content_"+key),f"smbs-{number-1}-{key}.png") for key in ("before","after") if opt.includes(key)]
    def pictures_html(width, *, dimensions=False):
        if not pictures and not (dimensions and r.dimension_name):
            return ""
        nodes=[(label,name,width,width*9//20) for label,name in pictures]
        if dimensions and r.dimension_name:
            nodes.append(("S / L",r.dimension_name,width,round(width*82/290)))
        res='<table width="100%" cellspacing="2" cellpadding="0"><tr>'
        for title,_,_,_ in nodes:
            res+=f'<td align="center" valign="bottom"><b>{escape(title)}</b></td>'
        res+='</tr><tr>'
        for _,name,w,h in nodes:
            res+=f'<td align="center" valign="top"><img width="{w}" height="{h}" src="{name}"></td>'
        return res+'</tr></table>'
    if r.group and not shared_layout:
        axial=layout_block(r.group,common_clamps=bool(common_clamps))
        html+='<table width="100%" cellspacing="2" cellpadding="0"><tr><td width="50%" valign="top">'+axial+'</td>'
        html+='<td width="50%" valign="top">'+pictures_html(166 if len(pictures)==2 else 332)
        if r.dimension_name:
            html+=f'<p align="center"><img width="332" height="94" src="{r.dimension_name}"></p>'
        html+='</td></tr></table>'
    else:
        count=len(pictures)+bool(r.dimension_name)
        html+=pictures_html(220 if count==3 else 325 if count==2 else 430,dimensions=True)
    if r.section_note:
        html+=f'<p class="muted">{escape(r.section_note)}</p>'
    return html


def append_notes(sheets,blocks,width,height,document,*,replace_footer=None):
    """Use unused space after the last operation; otherwise add readable notes pages."""
    if not blocks:
        return
    tw=width-12
    html="".join(blocks)
    document.setTextWidth(tw)
    document.setHtml("<html><body>"+html+"</body></html>")
    h=max(1.,document.size().height())
    last=list(sheets[-1]) if sheets else []
    # The short navigation line already points to these notes; replace only
    # that line (not a collision finding, setup legend or operation).
    if last and replace_footer and last[-1][0]==replace_footer:
        last.pop()
    top=max((slot[1]+slot[3] for _,slot,_ in last),default=0.)
    available=height-top
    if sheets and h*.86+10 <= available:
        last.append((html,(0.,top,width,min(h+10,available)),tw))
        sheets[-1]=last
    else:
        sheets.extend(overview_sheets(blocks,width,height,document))
