"""Display-only folding setup sketches derived from the active operation.

The X view uses the exact station spans. The end view uses the existing
kinematics and straight-reach limits, not the finished outside dimensions.
Neither view is collision evidence. Native punch geometry is cached only
for the life of the station editor and cannot affect a saved layout.
"""
from dataclasses import dataclass

from ..ui.localization import tr
from ..ui.pressbrake_theme import theme_colors
from ..ui.visual_palette import read_palette
from .kinematics import timeline_state
from .validation import grip_dimensions


@dataclass(frozen=True)
class AxisSketch:
    machine: tuple
    punch: tuple
    bend: tuple
    segments: tuple

    @property
    def covered(self):
        """Length supported by the actual union of contiguous segments."""
        return max(0.,min(self.punch[1],self.bend[1])-max(self.punch[0],self.bend[0]))


def axis_sketch(profile,layout,length):
    return AxisSketch((-profile.width_mm/2,profile.width_mm/2),layout.span,
                      (layout.part_x_mm-length/2,layout.part_x_mm+length/2),layout.spans)


def segment_color(gui,palette,index):
    """Exactly the alternating folding punch shades used in Coin3D."""
    color=gui.QColor(palette["FoldingPunchColor"])
    if index%2:
        color=gui.QColor(round(color.red()*.76),round(color.green()*.76),round(color.blue()*.76))
    return color


def contrast(gui,color):
    return gui.QColor("#ffffff" if .299*color.red()+.587*color.green()+.114*color.blue()<146 else "#15151a")


@dataclass(frozen=True)
class SideSketch:
    clamped_panel: str
    lifted_panel: str
    dimensions: tuple
    panels: tuple
    target: tuple
    thickness: float


def side_sketch(session,steps,index,profile,layout,prior_layouts=None):
    """Project the kinematic section of the selected side at the start.

    Cross_section_2d already expresses geometry in active bend-local (s,z)
    coordinates. Folding's fixed tangent is at machine Y=0, and a negative
    bend turns the sheet over. Both conversions match kinematics.placement.
    Parallel connected panels and zones retain their prior folded pose.
    """
    state=timeline_state(session,steps,index,layout,prior_layouts=prior_layouts)
    op=steps[index]
    bend=state.bends[op.bend_id]
    zone=bend.bend_zone
    subtree=set(bend.moving_subtree)
    thickness=zone.thickness_mm
    def points(row):
        return tuple((s+zone.half_width_mm,z+thickness if zone.fold_angle_deg>0 else -z)
                     for s,z in row)
    def section():
        value=state.cross_section_2d(op.bend_id,session.panel_vertices_xy,segments=16)
        rows=[("clamped",points(value["fixed_polygon"])),
              ("lifted",points(value["moving_polygon"])),("bend",points(value["zone_polygon"]))]
        for pid,poly in value["other_panel_polygons"]:
            rows.append(("lifted" if pid in subtree else "clamped",points(poly)))
        for bid,poly in value["other_zone_polygons"]:
            rows.append(("lifted" if state.bends[bid].moving_panel in subtree else "clamped",points(poly)))
        return tuple(rows)
    dimensions=grip_dimensions(session,steps,index,profile,layout,prior_layouts=prior_layouts)
    try:
        initial=section()
        state.set_angle(op.bend_id,op.target_angle_deg)
        target=tuple(poly for kind,poly in section() if kind in ("lifted","bend"))
    except (ValueError,TypeError,RuntimeError,KeyError,AttributeError):
        # A non-displayable section must not hide successfully measured
        # grip/flange limits, and must never manufacture a silhouette.
        initial=target=()
    return SideSketch(bend.fixed_panel,bend.moving_panel,dimensions,initial,target,thickness)


def _profile_mesh(profile,tool,length):
    """Use the same native finger geometry as the machine, never a guess for CAD."""
    if tool is not None:
        from .tool_library import tool_shape
        solid=tool_shape(tool,0.,length,0.)
    elif profile.visual_model=="native_reference":
        from .models.reference import reference_finger
        solid=reference_finger(0.,length,0.)
    elif profile.visual_model=="generic":
        from .geometry import _prism
        d,h,s=profile.finger_depth_mm,profile.finger_height_mm,profile.finger_top_setback_mm
        solid=_prism(0.,length,((-d,0.),(0.,0.),(-s,h),(-d,h)))
    else:
        raise ValueError("Legacy folding model must be migrated")
    vertices,facets=solid.tessellate(max(.2,min(length,profile.finger_depth_mm,profile.finger_height_mm)*.01))
    if not facets or len(facets)>20000:
        raise ValueError("Folding tool preview unavailable")
    points=tuple((v.x,v.y,v.z) for v in vertices)
    return tuple(tuple(points[i] for i in facet) for facet in facets)


def station_visuals(mode,index,parent,length):
    """One responsive widget. Top and side views update without running Mesh."""
    W,C,G=mode.qt,mode.core,mode.gui
    palette=read_palette()
    theme=theme_colors()
    base=G.QColor(theme["base"])
    ink=G.QColor(theme["text"])
    border=G.QColor(theme["border"])
    clamped=G.QColor(palette["SheetTopColor"])
    lifted=G.QColor(palette["FoldingLeafColor"])
    bend_color=G.QColor(palette["BendOuterColor"])
    danger=G.QColor(theme["danger"])
    accent=G.QColor(theme["accent"])

    def card_text(key):
        label=W.QLabel(tr(key))
        label.setWordWrap(True)
        label.setTextFormat(C.Qt.PlainText)
        return label

    def plain(text=""):
        label=W.QLabel(text)
        label.setWordWrap(True)
        label.setTextFormat(C.Qt.PlainText)
        return label

    def rect_color(painter,rect,color,*,outline=None):
        painter.setBrush(color)
        painter.setPen(C.Qt.NoPen if outline is None else G.QPen(outline,1))
        painter.drawRect(rect)

    class TopView(W.QWidget):
        def __init__(self):
            super().__init__()
            self.setObjectName("SMBS_StationTopView")
            self.setMinimumHeight(110)
            self.axis=None
            self.selected=-1

        def paintEvent(self,event):
            p=G.QPainter(self)
            try:
                p.fillRect(self.rect(),base)
                if self.axis is None:return
                axis=self.axis
                width=max(1.,self.width()-24.)
                def mapper(lo,hi):
                    def x(v):return 12.+(v-lo)*width/max(hi-lo,1.)
                    return x
                def bars(mapx,y,height,*,labels=False):
                    for i,(l,r) in enumerate(axis.segments):
                        color=segment_color(G,palette,i)
                        rect=C.QRectF(mapx(l),y,max(.5,mapx(r)-mapx(l)-1),height)
                        rect_color(p,rect,color,outline=accent if i==self.selected else None)
                        text=f"{r-l:g}"
                        if labels and rect.width()>p.fontMetrics().horizontalAdvance(text)+4:
                            p.setPen(contrast(G,color))
                            p.drawText(rect,C.Qt.AlignCenter,text)
                    a,b=axis.bend
                    # The bend is separate from the punch bar. Uncovered
                    # intervals are explicit; no green 'clear' claim.
                    rect_color(p,C.QRectF(mapx(a),y+height+3,max(.5,mapx(b)-mapx(a)),5.),bend_color)
                    for l,r in ((a,min(axis.punch[0],b)),(max(axis.punch[1],a),b)):
                        if r>l:
                            rect_color(p,C.QRectF(mapx(l),y+height+3,max(.5,mapx(r)-mapx(l)),5.),danger)
                # Overview retains machine zero and usable bed limits, even
                # for a draft whose segment or bend extends past the bed.
                lo=min(axis.machine[0],axis.punch[0],axis.bend[0])
                hi=max(axis.machine[1],axis.punch[1],axis.bend[1])
                x=mapper(lo,hi)
                y=18.
                rect_color(p,C.QRectF(x(lo),y,width,16.),G.QColor(theme["alternate"]),outline=border)
                rect_color(p,C.QRectF(x(axis.machine[0]),y,max(1.,x(axis.machine[1])-x(axis.machine[0])),16.),
                           G.QColor(palette["FoldingBedColor"]),outline=border)
                bars(x,y+3,7.)
                p.setPen(ink)
                p.drawLine(C.QPointF(x(0),15),C.QPointF(x(0),37))
                p.drawText(C.QRectF(x(0)-15,0,30,18),C.Qt.AlignCenter,"0")
                p.drawText(C.QRectF(4,38,self.width()/2.-4,20),C.Qt.AlignLeft,f"{axis.machine[0]:+.0f}")
                p.drawText(C.QRectF(self.width()/2.,38,self.width()/2.-4,20),C.Qt.AlignRight,f"{axis.machine[1]:+.0f}")
                # Enlarged local row. Its independent scale is obvious from
                # the lower row and exact numeric coordinates below it.
                left=min(axis.punch[0],axis.bend[0]);right=max(axis.punch[1],axis.bend[1])
                dx=mapper(left,right)
                bars(dx,66,25.,labels=True)
            finally:p.end()

    class EndView(W.QWidget):
        def __init__(self):
            super().__init__()
            self.setObjectName("SMBS_StationSideView")
            self.setMinimumHeight(158)
            self.side=None
            self.mesh=()

        def paintEvent(self,event):
            p=G.QPainter(self)
            try:
                p.fillRect(self.rect(),base)
                data=self.side
                if data is None or not data.panels:
                    p.setPen(ink)
                    p.drawText(self.rect(),C.Qt.AlignCenter,tr("folding_tool_preview_unavailable"))
                    return
                p.setRenderHint(G.QPainter.Antialiasing)
                tool_rows=tuple(tuple((v[1],v[2]+data.thickness) for v in tri) for tri in self.mesh)
                # Include real start/target contours and tool projection in
                # one coordinate system, and keep the sheet visible in front.
                points=[v for _,poly in data.panels for v in poly]
                points.extend(v for poly in data.target for v in poly)
                points.extend(v for poly in tool_rows for v in poly)
                points.extend(((0.,0.),(-data.dimensions[1],0.),(data.dimensions[3],0.)))
                ys,zs=zip(*points)
                l,r=min(ys),max(ys);b,t=min(zs),max(zs)
                scale=min(max(1.,self.width()-24.)/max(1.,r-l),max(1.,self.height()-22.)/max(1.,t-b))
                cx,cy=self.width()/2.,self.height()/2.
                def xy(yz):
                    return C.QPointF(cx+(yz[0]-(l+r)/2.)*scale,cy-(yz[1]-(b+t)/2.)*scale)
                def polygon(poly):return G.QPolygonF([xy(v) for v in poly])
                # Bed / fixed-tangent indicator. This is the machine axis,
                # not an invented model of its table.
                p.setPen(G.QPen(border,1,C.Qt.DashLine))
                p.drawLine(xy((l,0.)),xy((r,0.)))
                p.drawLine(xy((0.,b)),xy((0.,t)))
                p.setPen(C.Qt.NoPen)
                p.setBrush(G.QColor(palette["FoldingPunchColor"]))
                for poly in tool_rows:p.drawPolygon(polygon(poly))
                p.setBrush(C.Qt.NoBrush)
                p.setPen(G.QPen(lifted.darker(150),1.6,C.Qt.DashLine))
                for poly in data.target:p.drawPolygon(polygon(poly))
                for kind,poly in data.panels:
                    color={"clamped":clamped,"lifted":lifted,"bend":bend_color}[kind]
                    p.setBrush(color)
                    # Preserve thin modeled sheet geometry while drawing a
                    # clearly visible role-coloured outline on small screens.
                    p.setPen(G.QPen(color.darker(125),1.7))
                    p.drawPolygon(polygon(poly))
            finally:p.end()

    class ProfileView(W.QWidget):
        def __init__(self):
            super().__init__()
            self.setObjectName("SMBS_StationPunchPreview")
            self.setMinimumHeight(112)
            self.setMaximumHeight(175)
            self.rows=()

        def paintEvent(self,event):
            from .preview import paint
            p=G.QPainter(self)
            try:
                if self.rows:
                    paint(C,G,p,C.QRectF(self.rect()),self.rows,focus=False,background=theme["base"])
                else:
                    p.fillRect(self.rect(),base);p.setPen(ink)
                    p.drawText(self.rect(),C.Qt.AlignCenter,tr("folding_tool_preview_unavailable"))
            finally:p.end()

    class StationVisuals(W.QWidget):
        def resizeEvent(self,event):
            super().resizeEvent(event)
            # Use two cards on an ordinary desktop dialog; a narrow Tasks
            # panel stacks them without shrinking text or clipping controls.
            rows=getattr(self,"_preview_rows",None)
            if rows is not None:rows.setDirection(W.QBoxLayout.LeftToRight if self.width()>=540 else W.QBoxLayout.TopToBottom)

    root=StationVisuals(parent)
    root.setObjectName("SMBS_StationVisuals")
    box=W.QVBoxLayout(root);box.setContentsMargins(0,0,0,0);box.setSpacing(4)
    box.addWidget(card_text("folding_station_top_view"))
    top=TopView();box.addWidget(top)
    row_label=plain();row_label.setObjectName("SMBS_StationRowSpan");box.addWidget(row_label)
    bend_label=plain();bend_label.setObjectName("SMBS_StationBendSpan");box.addWidget(bend_label)
    coverage=plain();coverage.setObjectName("SMBS_StationCoverage");box.addWidget(coverage)
    previews=W.QVBoxLayout();previews.setSpacing(8);box.addLayout(previews)
    root._preview_rows=previews
    profile_box=W.QWidget();profile_col=W.QVBoxLayout(profile_box);profile_col.setContentsMargins(0,0,0,0)
    profile_col.addWidget(card_text("folding_station_profile_view"))
    preview=ProfileView();profile_col.addWidget(preview,1)
    preview_caption=plain();profile_col.addWidget(preview_caption)
    profile_col.addStretch()
    previews.addWidget(profile_box,1)
    side_box=W.QWidget();side_col=W.QVBoxLayout(side_box);side_col.setContentsMargins(0,0,0,0)
    side_col.addWidget(card_text("folding_station_side_view"))
    fixed=plain();fixed.setObjectName("SMBS_StationClampedPanel");side_col.addWidget(fixed)
    grip=plain();grip.setObjectName("SMBS_StationGrip");side_col.addWidget(grip)
    moving=plain();moving.setObjectName("SMBS_StationLiftedPanel");side_col.addWidget(moving)
    flange=plain();flange.setObjectName("SMBS_StationFlange");side_col.addWidget(flange)
    end=EndView();side_col.addWidget(end,1)
    previews.addWidget(side_box,2)
    box.addWidget(card_text("folding_station_side_hint"))
    box.addWidget(card_text("folding_limit_straight_hint"))
    profile_key=None
    preview_shade=None
    side_key=None
    mesh_cache={}
    prior=dict(getattr(mode,"layouts",{}))
    def recolor(label,color):
        label.setStyleSheet("color: "+color.name()+";")
    def refresh(layout,selected):
        nonlocal profile_key,side_key,preview_shade
        axis=axis_sketch(mode.profile,layout,length)
        top.axis=axis;top.selected=selected;top.update()
        row_label.setText(tr("folding_station_row_span",start=axis.punch[0],end=axis.punch[1],total=sum(layout.lengths_mm)))
        bend_label.setText(tr("folding_station_bend_span",start=axis.bend[0],end=axis.bend[1],length=length))
        coverage.setText(tr("folding_station_coverage",covered=axis.covered,length=length))
        recolor(coverage,danger if axis.covered<length-1e-6 else ink)
        stock=layout.tool.stock if layout.tool is not None else mode.profile.stock
        segment=(layout.lengths_mm[selected] if 0<=selected<len(layout.lengths_mm)
                 else max(stock,key=lambda item:item.length_mm).length_mm)
        available=next((item.count for item in stock if item.length_mm==segment),0)
        preview_caption.setText(tr("parametric_preview_stock",length=segment,quantity=available))
        key=(mode.profile,layout.tool,segment)
        shade=max(0,selected)%2
        if key!=profile_key or shade!=preview_shade:
            profile_key=key
            preview_shade=shade
            if key not in mesh_cache:
                try:mesh_cache[key]=_profile_mesh(mode.profile,layout.tool,segment)
                except (ValueError,TypeError,RuntimeError,ImportError,AttributeError,OSError):mesh_cache[key]=()
                if len(mesh_cache)>6:mesh_cache.pop(next(iter(mesh_cache)))
            end.mesh=mesh_cache[key]
            color=segment_color(G,palette,max(0,selected)).name()
            preview.rows=tuple((poly,color,255) for poly in end.mesh)
            preview.update();end.update()
        key=(mode.profile,layout.tool,layout.opposite)
        if key!=side_key:
            side_key=key
            try:data=side_sketch(mode.session,mode.steps,index,mode.profile,layout,prior)
            except (ValueError,TypeError,RuntimeError,KeyError,AttributeError):data=None
            end.side=data
            if data is None:
                for label in (fixed,grip,moving,flange):label.setText(tr("folding_tool_preview_unavailable"));recolor(label,ink)
            else:
                fixed.setText(tr("folding_station_clamped",panel=data.clamped_panel));recolor(fixed,ink)
                moving.setText(tr("folding_station_lifted",panel=data.lifted_panel));recolor(moving,ink)
                # Matching swatches are backgrounds; use contrast, not
                # status colors alone, to mark the clamped/lifted roles.
                fixed.setStyleSheet("background: "+clamped.name()+"; color: "+contrast(G,clamped).name()+"; padding: 3px;")
                moving.setStyleSheet("background: "+lifted.name()+"; color: "+contrast(G,lifted).name()+"; padding: 3px;")
                actual,minimum,actual_f,min_f=data.dimensions
                grip.setText(tr("folding_station_grip_actual",actual=actual,minimum=minimum))
                flange.setText(tr("folding_station_flange_actual",actual=actual_f,minimum=min_f))
                recolor(grip,danger if actual<minimum-1e-6 else ink)
                recolor(flange,danger if actual_f<min_f-1e-6 else ink)
            end.update()
        return end.side.dimensions if end.side is not None else None
    root.refresh=refresh
    root.segment_color=lambda i:segment_color(G,palette,i)
    root.segment_ink=lambda i:contrast(G,segment_color(G,palette,i))
    return root
