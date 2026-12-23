"""Operator-facing axial tooling diagram from the applied operation setup.

X is *machine X*, positive on the operator's left, as in the Stations editor.
Virtual stock partitions are display-only, never reported as verified physical
segments. The diagram does not constitute a collision or mounting certificate.
"""
from dataclasses import dataclass
from math import isfinite

from .localization import tr


@dataclass(frozen=True)
class Segment:
    kind: str
    tool: str
    start: float
    end: float
    active: bool = True
    reverse: bool = False
    cut_side: str = ""
    cut_mm: float = 0.
    stock_mm: float | None = None
    other_cut_mm: float = 0.

    @property
    def length(self):
        return self.end - self.start

    @property
    def centre(self):
        return (self.end + self.start)/2


@dataclass(frozen=True)
class ToolLayout:
    segments: tuple
    clamps: tuple
    bend_span: tuple
    station: float
    ram_width: float
    virtual: bool
    nominal: bool
    unsupported: bool = False


def _span(a,b):
    if not all(isinstance(v,(int,float)) and not isinstance(v,bool) and isfinite(v) for v in (a,b)) or b <= a:
        raise ValueError("Invalid machine-X span")
    return float(a),float(b)


def collect_layout(setup, bend_length, clamps=(), ram_width=0., native_meshes=()):
    """Read the real station or assembly first; fall back only to labelled nominal geometry."""
    centre = float(getattr(setup,"station_xm_mm",0.))
    bend = _span(centre-bend_length/2,centre+bend_length/2)
    stack = getattr(setup,"station_layout",None)
    assembly = getattr(setup,"tool_assembly",None)
    virtual = bool(getattr(setup,"match_active_bend_length",False))
    nominal = False
    pieces = []
    if assembly is not None:
        clamps = assembly.clamp_spans_xm
    if stack is not None:
        if abs(stack.layout.origin-centre)>1e-6:
            raise ValueError("Station origin disagrees with the applied bend centre")
        # All stations matter, including neighbouring, inactive tools.
        for kind in ("punch","die"):
            active = set(stack.layout.active(kind))
            for p in stack.layout.row(kind):
                pieces.append(Segment(kind,p.tool,*_span(*p.span),p in active,
                                      p.reverse,p.side,p.cut))
        # The compiled station is the authoritative clamp layout as well.
        virtual = False
    else:
        native = {kind:tool for kind,tool,_ in native_meshes}
        parts = getattr(setup,"virtual_segments",()) or ((),())
        for i,kind in enumerate(("punch","die")):
            profile = getattr(setup,kind,None)
            if profile is None:
                continue
            reverse = bool(getattr(profile,"punch_reversed",False)) if kind=="punch" else False
            tool = native.get(kind)
            spans = tuple(getattr(setup, kind+"_section_spans_xm", ()))
            rows = parts[i] if virtual and i < len(parts) else ()
            if spans:
                # A physically compiled assembly overrides any visual stock bands.
                chosen = tuple(_span(*s) for s in spans)
                rows = ()
            elif virtual:
                from ..core.kinematics2d.virtual_segments import preview_spans
                effective = getattr(setup,"effective_"+kind+"_length_mm")(bend_length)
                span = getattr(tool,"span_xm",None)
                if span:
                    a,b = _span(*span)
                    effective, mid = b-a,(a+b)/2
                elif effective and isfinite(effective) and effective>0:
                    mid=centre
                    a,b=_span(mid-effective/2,mid+effective/2)
                else:
                    nominal=True
                    continue
                if rows and any(not isfinite(row[0]) or row[0] <= 0 for row in rows):
                    raise ValueError("Invalid virtual section length")
                chosen = (preview_spans(rows,effective,mid) if rows else ((a,b),))
            elif tool is not None:
                chosen = tuple(_span(*section.span_xm) for section in tool.sections) or (_span(*tool.span_xm),)
            else:
                # Legacy physical offsets are machine-X section centres.
                size = getattr(profile,"length_mm",None)
                if not size or not isfinite(size) or size <= 0:
                    nominal=True
                    continue
                offsets = getattr(setup,kind+"_section_offsets_xm",()) or (0.,)
                chosen = tuple(_span(x-size/2,x+size/2) for x in offsets)
                nominal=True
            ordered = list(chosen)
            for j,(a,b) in enumerate(ordered):
                side,cut,stock,other="",0.,None,0.
                if rows and j < len(rows):
                    stock,side,cut = rows[j]
                    # Keep nominal cutout dimensions; never turn a scaled
                    # visual section into a physically measured notch.
                elif kind=="punch" and assembly is not None and assembly.punch_cutouts_mm:
                    left,right = assembly.punch_cutouts_mm
                    if j==0 and left:
                        side,cut="left",left
                    if j==len(ordered)-1 and right:
                        if side:
                            other=right
                        else:
                            side,cut="right",right
                pieces.append(Segment(kind,profile.tool_id,*_span(a,b),True,reverse,side,cut,stock,other))
    return ToolLayout(tuple(pieces),tuple(sorted(_span(*s) for s in clamps)),bend,centre,
                      float(ram_width or 0.),virtual,nominal,
                      bool(getattr(setup,"station_unsupported",False) or getattr(setup,"preview_clamp_minimum",0)))


def _mm(n, signed=False):
    if abs(n)<.0005:
        n=0.
    s=f"{n:+.3f}" if signed else f"{n:.3f}"
    return s.rstrip("0").rstrip(".")


def layout_text(layout, *, include_ids=True):
    """Printable coordinates even where small sections cannot fit a graphical label."""
    rows = []
    a,b=layout.bend_span
    rows.append(f"X₀ = {_mm(layout.station,True)} {tr('unit_mm')} · {tr('bend')} {_mm(b-a)} {tr('unit_mm')}: {_mm(b,True)} … {_mm(a,True)}")
    for kind in ("punch","die"):
        parts = sorted((p for p in layout.segments if p.kind==kind and p.active),
                       key=lambda p:p.centre,reverse=True)
        if not parts:
            rows.append(tr(kind)+": —")
            continue
        tokens=[]
        for p in parts:
            size = _mm(p.length)
            if p.stock_mm is not None and abs(p.stock_mm-p.length)>1e-6:
                size += f" ({tr('virtual')} / {_mm(p.stock_mm)})"
            value=f"{size} @ {_mm(p.centre,True)}"
            if kind=="punch":
                value+=f" · {180 if p.reverse else 0}°"
            if p.cut_side:
                # Cutout sides are defined in machine X, which is reflected
                # in the operator view. Explicit signs avoid a left/right ambiguity.
                value+=f" · X{'−' if p.cut_side=='left' else '+'} {_mm(p.cut_mm)}"
            if p.other_cut_mm:
                value+=f" · X+ {_mm(p.other_cut_mm)}"
            if len({part.tool for part in parts}) > 1:
                value=p.tool + " · " + value
            tokens.append(value)
        ids=" · "+" / ".join(dict.fromkeys(p.tool for p in parts)) if include_ids else ""
        rows.append(f"{tr(kind)}{ids}: "+" | ".join(tokens))
    if layout.clamps:
        spans=sorted(layout.clamps,reverse=True)
        widths={round(b-a,6) for a,b in spans}
        if len(widths)==1:
            rows.append(f"{tr('clamps')} · {_mm(next(iter(widths)))} {tr('unit_mm')} @ "+", ".join(_mm((a+b)/2,True) for a,b in spans))
        else:
            rows.append(f"{tr('clamps')}: "+" | ".join(f"{_mm(b-a)} @ {_mm((a+b)/2,True)}" for a,b in spans))
    return tuple(rows)


def layout_notes(layout):
    lines = [tr("pdf_layout_operator")]
    if layout.virtual:
        lines.append(tr("pdf_layout_virtual"))
    elif layout.nominal:
        lines.append(tr("pdf_nominal"))
    if not layout.clamps:
        lines.append(tr("pdf_missing_clamps"))
    if layout.unsupported:
        lines.append(tr("no_punch_supported_by_the_specified_clamps"))
    return " · ".join(lines)


def _ranges(data):
    all_spans = [data.bend_span,*data.clamps,*((p.start,p.end) for p in data.segments)]
    if data.ram_width > 0:
        all_spans.append((-data.ram_width/2,data.ram_width/2))
    wide=(min(0.,*(s[0] for s in all_spans)),max(0.,*(s[1] for s in all_spans)))
    # Use one continuous machine-X axis. A magnified secondary panel can
    # make the same station look like two different tooling installations.
    return ((tr("tool_layout"),wide),)


def layout_image(core,gui,data,width=640,*,compact=False,height=None):
    """Render one complete axial setup on a shared machine-X scale."""
    height=height if height is not None else (100 if compact else 142)
    image=gui.QImage(width*2,height*2,gui.QImage.Format_ARGB32)
    image.fill(gui.QColor("#FFFFFF"))
    painter=gui.QPainter(image)
    painter.scale(2,2)
    painter.setRenderHint(gui.QPainter.Antialiasing,True)
    base=gui.QFont("sans-serif")
    base.setPixelSize(11 if compact else 12 if height<142 else 13)
    painter.setFont(base)
    ink=gui.QColor("#1F3448")
    from .tool_segment_display import segment_color
    clamp_fill,clamp_edge="#A6B4C4","#627387"
    def active_colors(kind,index):
        rgb=segment_color(kind,index)
        # Match the segment swatches in the summary, but lighten the fill
        # so length labels remain readable even for the darkest colours.
        fill="#%02x%02x%02x" % tuple(round(255*(.45+.55*c)) for c in rgb)
        border="#%02x%02x%02x" % tuple(round(255*c) for c in rgb)
        return fill,border
    label_width=72 if compact else 104
    def sy(v):
        return v*height/142
    yrows={"clamp":(sy(27),sy(16)),"punch":(sy(47),sy(20)),"die":(sy(88),sy(20))}
    labels=(("clamp",tr("clamps"),32),("punch",tr("punch"),54),
            ("axis",tr("bend")+" "+_mm(data.bend_span[1]-data.bend_span[0]),75),("die",tr("die"),95))
    panels=_ranges(data)
    gutter=8
    plot_width=(width-label_width-2-gutter*(len(panels)-1))/len(panels)
    try:
        # Shared row labels and a single measured coordinate frame.
        for _,label,y in labels:
            painter.setPen(ink)
            painter.drawText(core.QRectF(1,sy(y)-6,label_width-6,16),core.Qt.AlignVCenter,
                             painter.fontMetrics().elidedText(label,core.Qt.ElideRight,label_width-6))
        for index,(title,(lo,hi)) in enumerate(panels):
            x0=label_width+index*(plot_width+gutter)
            rect=core.QRectF(x0,3,plot_width,height-6)
            painter.setPen(gui.QPen(gui.QColor("#D1DCE7"),1))
            painter.setBrush(gui.QBrush(gui.QColor("#F6F8FB")))
            painter.drawRoundedRect(rect,5,5)
            painter.setPen(ink)
            painter.drawText(core.QRectF(x0+5,2,plot_width-10,16),core.Qt.AlignCenter,painter.fontMetrics().elidedText(title,core.Qt.ElideRight,int(plot_width-10)))
            left,right=x0+7,x0+plot_width-7
            scale=(right-left)/max(1e-6,hi-lo)
            # Invert the horizontal dimension exactly like the Stations view.
            def px(x):
                return left+(hi-x)*scale
            def bar(a,b,y,h,fill,border,*,virtual=False):
                a,b=max(a,lo),min(b,hi)
                if b<=a:
                    return None
                r=core.QRectF(px(b),y,max(.4,(b-a)*scale),h)
                pen=gui.QPen(gui.QColor(border),.8)
                if virtual:
                    pen.setStyle(core.Qt.DashLine)
                painter.setPen(pen)
                painter.setBrush(gui.QBrush(gui.QColor(fill)))
                painter.drawRect(r)
                return r

            # Shade only the bend span to help the reader trace the same
            # X-range through all four rows. This does not certify support.
            bend_a,bend_b=data.bend_span
            painter.fillRect(core.QRectF(px(bend_b),sy(22),max(.4,(bend_b-bend_a)*scale),sy(88)),
                             gui.QColor("#E2EEFC"))
            for a,b in data.clamps:
                r=bar(a,b,*yrows["clamp"],clamp_fill,clamp_edge)
                label=_mm((a+b)/2,True)
                if r is not None and r.width()>painter.fontMetrics().horizontalAdvance(label)+4 and a>=lo and b<=hi:
                    painter.setPen(ink)
                    painter.drawText(r,core.Qt.AlignCenter,label)
            indices={"punch":0,"die":0}
            for p in data.segments:
                if p.active:
                    fill,border=active_colors(p.kind,indices[p.kind])
                    indices[p.kind]+=1
                else:
                    fill,border="#DDE3EA","#8D99A6"
                r=bar(p.start,p.end,*yrows[p.kind],fill,border,virtual=data.virtual)
                if r is None:
                    continue
                if p.cut_side and p.cut_mm and (p.stock_mm is None or abs(p.stock_mm-p.length)<1e-6):
                    a,b=((p.start,p.start+p.cut_mm) if p.cut_side=="left" else (p.end-p.cut_mm,p.end))
                    bar(max(a,p.start),min(b,p.end),r.y()+r.height()*.48,r.height()*.52,"#F6F8FB",border)
                if p.other_cut_mm:
                    bar(max(p.start,p.end-p.other_cut_mm),p.end,r.y()+r.height()*.48,r.height()*.52,"#F6F8FB",border)
                label=_mm(p.length)
                if p.active and r.width()>painter.fontMetrics().horizontalAdvance(label)+5:
                    painter.setPen(ink)
                    painter.drawText(r,core.Qt.AlignCenter,label)

            # Blue line is the actual bend span, not the full punch width.
            a,b=data.bend_span
            a,b=max(a,lo),min(b,hi)
            if b>a:
                painter.setPen(gui.QPen(gui.QColor("#156CC1"),2.5))
                painter.drawLine(core.QPointF(px(b),sy(76)),core.QPointF(px(a),sy(76)))
                for x in (a,b):
                    painter.drawLine(core.QPointF(px(x),sy(72)),core.QPointF(px(x),sy(80)))
            # Machine zero and selected bend center are separate references.
            for x,color in ((0.,"#738394"),(data.station,"#156CC1")):
                if lo <= x <= hi:
                    pen=gui.QPen(gui.QColor(color),1,core.Qt.DashLine)
                    painter.setPen(pen)
                    painter.drawLine(core.QPointF(px(x),max(19,sy(22))),core.QPointF(px(x),sy(110)))
            painter.setPen(gui.QPen(gui.QColor("#75899D"),1))
            painter.drawLine(core.QPointF(left,sy(116)),core.QPointF(right,sy(116)))
            marks=[hi,lo]
            if lo < data.station < hi:
                marks.append(data.station)
            if lo < 0 < hi and all(abs(px(v)-px(0))>56 for v in marks):
                marks.append(0.)
            used=[]
            for x in marks:
                label=_mm(x,True)
                w=painter.fontMetrics().horizontalAdvance(label)+4
                pos=max(x0+3,min(px(x)-w/2,x0+plot_width-w-3))
                if any(pos < end+3 and pos+w > start-3 for start,end in used):
                    continue
                painter.drawLine(core.QPointF(px(x),sy(113)),core.QPointF(px(x),sy(120)))
                painter.setPen(ink)
                painter.drawText(core.QRectF(pos,sy(121),w,14 if compact else 16),core.Qt.AlignCenter,label)
                used.append((pos,pos+w))
    finally:
        painter.end()
    return image,height
