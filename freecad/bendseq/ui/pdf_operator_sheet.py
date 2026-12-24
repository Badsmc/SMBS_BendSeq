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
            self.items[key] = PrintWarning(key[0],key[1])
        entry = self.items[key]
        if operation not in entry.operations:
            entry.operations.append(operation)
        return entry

    def blocks(self, all_ids):
        entries=list(self.items.values())
        for start in range(0,len(entries),5):
            html=f'<h2>{escape(tr("pdf_print_warnings"))}</h2>'
            for e in entries[start:start+5]:
                ops=tr("pdf_print_all_operations") if set(e.operations)==set(all_ids) else ", ".join(e.operations)
                color="#a12419" if e.confirmed else "#804500"
                html+=f'<p><b style="color:{color}">{escape(ops)}</b> — {escape(e.text)}</p>'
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
    tool_cells: dict = field(default_factory=dict)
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


def _table(headers, rows, widths, *, row_offset=0):
    html='<table width="100%" cellspacing="0" cellpadding="3"><tr>'
    for title,w in zip(headers,widths):
        html+=f'<th width="{w}%" align="center" style="font-size:11px">{title}</th>'
    html+='</tr>'
    for i,cells in enumerate(rows,row_offset):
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
            record.tool_cells[kind] = tuple(codes)
            result.extend(codes or ["—"])
        return tuple(result)



def _segment_summary(record, kind, options):
    """Use actual stock sizes and the existing 3D segment colour key.

    Orientation, end cutouts and coordinates remain in the detailed card.
    Do not merge identical lengths: each physical section has its own swatch.
    """
    from .pdf_tooling_layout import _mm
    from .tool_segment_display import segment_color
    setup=record.setup
    stack=getattr(setup,"station_layout",None)
    pieces=(p.length for p in stack.layout.active(kind)) if stack else (a for a,_,_ in _stock_parts(setup,kind,record.axis))
    values=[]
    for index,length in enumerate(pieces):
        token=escape(_mm(length))
        if getattr(options,kind+"_segments"):
            color="#%02x%02x%02x" % tuple(round(c*255) for c in segment_color(kind,index))
            token=f'<span style="color:{color}">■</span>{token}'
        values.append(token)
    return " + ".join(values) or "—"


@dataclass(frozen=True)
class SummaryTable:
    title: str
    headers: tuple
    rows: tuple
    widths: tuple

    def html(self, start=0, end=None):
        # The heading belongs to the logical table, never to the tooling
        # configuration or a fixed-size batch of rows.
        heading=f'<h2>{self.title}</h2>' if start==0 else ""
        return heading+_table(self.headers,self.rows[start:end],self.widths,row_offset=start)


def build_summary_table(records, options, direction, warning_registry, legend=None):
    """One operation per row, ten explicit columns in the normal preset.

    Use the actual mounted section image, tool identity and nominal stock.
    Images are shared resources; a missing profile never invents geometry.
    """
    if not records:
        return
    inks=bend_colors([r.op for r in records])
    columns=[("id","№ / ID",8),("angle",tr("bend_angle"),9),("direction",tr("bend_direction"),12)]
    if options.includes("folded_edge_length"):
        columns.append(("flat","F · "+tr("flat_flange_mm"),10))
    columns.append(("s","S · "+tr("pdf_stop_distance"),12))
    if options.includes("folded_edge_length"):
        columns.append(("folded","L · "+tr("pdf_outside"),10))
    for kind in ("punch","die"):
        if options.includes("tool_details") and options.shows(kind):
            columns.append((kind,tr(kind),11))
    for kind in ("punch","die"):
        if options.includes("segment_text") and options.shows(kind):
            columns.append((kind+"_segments",tr("segments")+"\n"+tr(kind),11))
    weights=sum(n for _,_,n in columns)
    headers=[escape(t).replace("\n","<br>") for _,t,_ in columns]
    widths=[round(100*n/weights,2) for _,_,n in columns]
    profiles={}
    if legend:
        for (_,tool_id,name,angle,_),(code,image) in legend.entries.items():
            label=name if name==tool_id else f"{name} ({tool_id})"
            if angle is not None:
                label+=f" · {angle}°"
            profiles[code]=(image,escape(label))
    rows=[]
    for number,r in enumerate(records,1):
        s,z,x=gauge_values(r.gauge)
        identity=f'<b style="color:{inks[r.op.bend_id]}">■ {number:02d}<br>{escape(r.op.operation_id)}</b>'
        if r.hit_label:
            ink="#a12419" if any(w.confirmed for w in r.warnings) else "#804500"
            identity+=f'<br><b style="color:{ink}">{escape(r.hit_label)}</b>'
        angle=f"{r.op.target_angle_deg:+.2f}°"
        if r.op.kind!="SINGLE":
            angle=f"{r.initial:+.2f}° → {angle}"
        cells={"id":(identity,"left"),"angle":(_number(angle,bold=True),"right"),
               "direction":(escape(direction(r.op.target_angle_deg)),"center"),
               "flat":(_number(_value(r.flat)),"right"),"s":(_number(s,bold=True),"right"),
               "folded":(_number(_value(r.folded),bold=True),"right")}
        for kind in ("punch","die"):
            codes=r.tool_cells.get(kind,())
            labels=[]
            for code in codes:
                img,label=profiles.get(code,("","—"))
                # No duplicate tool reference under the summary. With no
                # operation cards, or when a profile is unavailable, the
                # real tool label is essential to identify the setup.
                labels.append(img+("<br>"+label if img and not options.includes("cards") else "") if img else label)
            # Full identities and clamp coordinates remain in the cards.
            cells[kind]=("<br>".join(labels) or "—","center")
            if options.includes("segment_text") and options.shows(kind):
                cells[kind+"_segments"]=(_segment_summary(r,kind,options),"center")
        rows.append([cells[key] for key,_,_ in columns])
    return SummaryTable(f'{escape(tr("pdf_print_summary"))} · {escape(tr("unit_mm"))}',
                        tuple(headers),tuple(rows),tuple(widths))


def summary_tables(records, options, direction, warning_registry, legend=None):
    """Compatibility iterator: one logical table, independent of tool changes."""
    table=build_summary_table(records,options,direction,warning_registry,legend)
    if table is not None:
        yield table.html()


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


def summary_overview_sheets(blocks,table,width,height,document,style=lambda text:text):
    """Keep a single continuous summary. Split rows only at real page limits.

    Measure styled tables with the actual Qt font and image resources. Keep a
    short table together (even when it must move to the next page); if it is
    longer than a full sheet, continue the same table with column headers
    only. Never print two summary headings or two strips on one page.
    """
    if table is None:
        yield from overview_sheets(blocks,width,height,document)
        return
    tw=width-12
    def measure(html):
        document.setTextWidth(tw)
        document.setHtml("<html><body>"+html+"</body></html>")
        return max(1.,document.size().height())
    def fits(sizes):
        return sum(sizes)*.86+len(sizes)*10 <= height
    prefix=list(blocks)
    prefix_sizes=[measure(html) for html in prefix]
    whole=style(table.html())
    whole_height=measure(whole)
    if fits([*prefix_sizes,whole_height]):
        yield from overview_sheets([*prefix,whole],width,height,document)
        return
    if fits([whole_height]):
        # A single intact table is preferable to an unnecessary page break
        # within a table that fits a sheet by itself.
        yield from overview_sheets(prefix,width,height,document)
        yield from overview_sheets([whole],width,height,document)
        return
    start=0
    count=len(table.rows)
    while start<count:
        # Row heights are monotonic under the fixed column policy. Find the
        # largest complete range that fits this sheet with a readable scale.
        lo,hi,best=start+1,count,start
        while lo<=hi:
            end=(lo+hi)//2
            html=style(table.html(start,end))
            if fits([*prefix_sizes,measure(html)]):
                best=end
                lo=end+1
            else:
                hi=end-1
        if best==start and prefix:
            yield from overview_sheets(prefix,width,height,document)
            prefix,prefix_sizes=[],[]
            continue
        # An exceptionally tall single row must still be printed in full.
        end=max(start+1,best)
        html=style(table.html(start,end))
        yield from overview_sheets([*prefix,html],width,height,document)
        prefix,prefix_sizes=[],[]
        start=end


def operator_card(number,total,record,colors,direction,registry):
    """User's paired card: metrics, views left, setup right, axial map below.

    Natural-height text is measured before pagination, so long tool names,
    translated warnings and complex assemblies cannot overlap the diagrams.
    """
    from .pdf_tooling_layout import layout_text, layout_notes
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
    marks=""
    if r.hit_label:
        status_ink="#a12419" if any(w.confirmed for w in r.warnings) else "#804500"
        marks=f'<b style="color:{status_ink}">{escape(r.hit_label)}</b>'
    if opt.positions_per_page >= 4 and not opt.landscape:
        return _four_up_card(number,total,r,ink,angle,direction,marks)
    html=(f'<table width="100%" cellspacing="0" cellpadding="4" bgcolor="#eaf3ff"><tr>'
          f'<td><b style="color:{ink};font-size:19px">■ {number:02d}/{total:02d} · {escape(op.operation_id)}</b></td>'
          f'<td align="right"><b style="font-size:19px">{escape(angle)} {escape(direction(op.target_angle_deg))}</b></td></tr></table>')
    s,z,x=gauge_values(r.gauge)
    metrics=[("S",s)]
    if opt.includes("folded_edge_length"):
        metrics.extend((("F",_value(r.flat)),("L",_value(r.folded))))
    metrics.append((tr("part_rotation"),f"{180 if r.reverse else 0}°"))
    html+='<table width="100%" cellspacing="2" cellpadding="3"><tr>'
    for label,value in metrics:
        number_color = "color:#804500;" if value.endswith("*") else "color:#485e72;" if value=="—" else ""
        html+=(f'<td bgcolor="#f1f5f9" align="center"><span class="muted">{escape(label + ", " + tr("unit_mm") if label in ("S","F","L") else label)}</span><br>'
               f'<b style="{number_color}font-size:18px;font-family:monospace">{escape(("S = " if label=="S" else "")+value)}</b></td>')
    html+='</tr></table>'
    captions=["S: "+tr("pdf_stop_distance")]
    if opt.includes("folded_edge_length"):
        captions.extend(("F: "+tr("flat_flange_mm"),"L: "+tr("pdf_outside")))
    html+='<p class="muted">'+escape(" · ".join(captions))+'</p>'
    pictures=[(tr("pdf_content_"+key),f"smbs-{number-1}-{key}.png") for key in ("before","after") if opt.includes(key)]
    left=""
    if pictures:
        width=154 if len(pictures)==2 else 308
        left+='<table width="100%" cellspacing="0" cellpadding="1"><tr>'
        for title,name in pictures:
            left+=f'<td align="center" valign="top"><b>{escape(title)}</b><br><img width="{width}" height="{width*9//20}" src="{name}"></td>'
        left+='</tr></table>'
    if r.dimension_name:
        left+=f'<p align="center"><img width="312" height="88" src="{r.dimension_name}"></p>'
    if r.section_note:
        left+=f'<p class="muted">{escape(r.section_note)}</p>'
    right=""
    if r.group:
        data=r.group.data
        rows=layout_text(data,include_ids=opt.includes("tool_details"))
        for kind,row in zip(("punch","die"),rows[1:3]):
            if opt.shows(kind) and (opt.includes("tool_details") or opt.includes("segment_text")):
                if not opt.includes("segment_text"):
                    row=row.split(": ",1)[0]
                right+=f'<p>{escape(row)}</p>'
        if len(rows)>3 and opt.shows("clamps"):
            right+=f'<p>{escape(rows[3])}</p>'
        if r.tool_details:
            right+='<p>'+" · ".join(f'<b>{escape(label)}:</b> {escape(value)}' for label,value in r.tool_details)+'</p>'
        right+=f'<p><b>{escape(rows[0])}</b> · {escape(r.group.code)}</p>'
        right+=f'<p class="muted">{escape(layout_notes(data))}</p>'
    elif r.tool_details:
        right+='<p>'+" · ".join(f'<b>{escape(label)}:</b> {escape(value)}' for label,value in r.tool_details)+'</p>'
    if r.gauge.nominal and r.gauge.stop is not None:
        right+=f'<p><b style="color:#804500">* {escape(tr("pdf_print_stop_unverified"))}</b></p>'
    if marks:
        right+=f'<p>{marks}</p>'
    if left and right:
        html+=f'<table width="100%" cellspacing="2" cellpadding="1"><tr><td width="49%" valign="top">{left}</td><td width="51%" valign="top">{right}</td></tr></table>'
    else:
        html+=left+right
    if r.group and opt.includes("tool_layout"):
        name,w,h=r.group.image
        display_width=700
        html+=f'<p align="center"><img width="{display_width}" height="{round(h*display_width/w)}" src="{name}"></p>'
    return html

def _four_up_card(number,total,r,ink,angle,direction,marks):
    """Four full-width cards: clear dimensions, three views and one axial map.

    Long setups and enlarged fonts are allowed to take more vertical space;
    the measured page pack never clips an operation to meet the target count.
    """
    from .pdf_tooling_layout import layout_text, layout_notes
    opt=r.options
    op=r.op
    s,_,_=gauge_values(r.gauge)
    metrics=[("S",s)]
    if opt.includes("folded_edge_length"):
        metrics.extend((("F",_value(r.flat)),("L",_value(r.folded))))
    metrics.append((tr("part_rotation"),f"{180 if r.reverse else 0}°"))
    html=(f'<table width="100%" cellspacing="1" cellpadding="1" bgcolor="#eaf3ff"><tr>'
          f'<td width="19%"><b style="color:{ink};font-size:15px">■ {number:02d}/{total:02d} · {escape(op.operation_id)}</b></td>'
          f'<td width="21%" align="center"><b style="font-size:15px">{escape(angle)} {escape(direction(op.target_angle_deg))}</b></td>')
    for label,value in metrics:
        unit=", "+tr("unit_mm") if label in ("S","F","L") else ""
        color="color:#804500;" if value.endswith("*") else ""
        html+=(f'<td width="{60/len(metrics):g}%" bgcolor="#f1f5f9" align="center"><span style="font-size:11px">{escape(label+unit)}</span><br>'
               f'<b style="{color}font-size:16px;font-family:monospace">{escape(value)}</b></td>')
    html+='</tr></table>'
    pictures=[(tr("pdf_content_"+key),f"smbs-{number-1}-{key}.png",.45)
              for key in ("before","after") if opt.includes(key)]
    if r.dimension_name:
        pictures.append(("",r.dimension_name,88/312))
    if pictures:
        # Set the same height rather than shrinking tall images to a tiny strip.
        # Each of the three drawings has its own cell, including S/L profiles.
        width=min(310, 690//len(pictures))
        html+='<table width="100%" cellspacing="1" cellpadding="0"><tr>'
        for title,name,ratio in pictures:
            # S/L preview is wider relative to height than before/after diagrams.
            w=min(width,round(60/ratio))
            label=f'<b style="font-size:12px">{escape(title)}</b><br>' if title else ""
            html+=f'<td align="center" valign="middle">{label}<img width="{w}" height="{round(w*ratio)}" src="{name}"></td>'
        html+='</tr></table>'
    lines=[]
    if r.group:
        data=r.group.data
        rows=layout_text(data,include_ids=opt.includes("tool_details"))
        for kind,row in zip(("punch","die"),rows[1:3]):
            if opt.shows(kind) and (opt.includes("tool_details") or opt.includes("segment_text")):
                lines.append(row if opt.includes("segment_text") else row.split(": ",1)[0])
        if len(rows)>3 and opt.shows("clamps"):
            lines.append(rows[3])
        lines.append(rows[0]+" · "+r.group.code)
        notes=layout_notes(data,include_operator=False)
        if notes:
            lines.append(notes)
    if r.tool_details:
        lines.extend(f"{label}: {value}" for label,value in r.tool_details)
    if r.section_note:
        lines.append(r.section_note)
    if lines:
        html+='<p id="pdf-module" style="font-size:12px">'+" · ".join(escape(line) for line in lines)+'</p>'
    if marks:
        html+=f'<p>{marks}</p>'
    if r.group and opt.includes("tool_layout"):
        name,w,h=r.group.image
        display_width=700
        html+=f'<p align="center"><img width="{display_width}" height="{round(h*display_width/w)}" src="{name}"></p>'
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
