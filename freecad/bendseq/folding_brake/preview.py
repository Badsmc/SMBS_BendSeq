"""Rotatable Qt projection of working geometry and optional reference assembly."""
from math import cos,sin,radians

from .kinematics import _dot

COLORS={"sheet":"#d4a84e","bed":"#66788a","finger":"#4fa6d9",
        "clamp_beam":"#357eae","folding_leaf":"#52996f","frame":"#8291a3"}


SECTION_COLORS=dict(COLORS,bed="#45934f",clamp_beam="#45934f",
                    finger="#c74b39",folding_leaf="#e4c03d")


def _layer(kind,colors):
    if colors is SECTION_COLORS and kind in ("finger","clamp_beam"):
        return "punch" if kind=="finger" else "clamps"
    return {"sheet":"part","bed":"die","finger":"clamps","clamp_beam":"punch",
            "folding_leaf":"die","frame":"frame"}[kind]


def triangles(sheet,machine,options=None,*,colors=COLORS):
    rows=[]
    for group,objects in (("sheet",sheet),("machine",machine)):
        for name,shape in objects:
            kind="sheet" if group=="sheet" else name.split(":")[0]
            if kind.startswith("frame"):kind="frame"
            if kind.startswith(("reference_",)):
                from .models.reference import STYLES
                color,layer=STYLES[kind]
            else:
                layer=_layer(kind,colors)
                color=colors[kind]
            if options is not None and not options.shows(layer):continue
            vertices,facets=shape.tessellate(.35)
            points=tuple((v.x,v.y,v.z) for v in vertices)
            # Deliberate translucent machine context lets the operator see the
            # sheet behind the leaf. The OCC source is unchanged.
            base={"frame":135,"bed":155,"folding_leaf":115,"clamp_beam":145,"finger":185,
                  "reference_frame":180,"reference_bed":164,"reference_leaf":150,"reference_beam":160,"reference_punch":215}.get(kind,255)
            alpha=base if options is None else round(base*options.alpha(layer)/255)
            rows.extend((tuple(points[i] for i in facet),color,alpha) for facet in facets)
    return tuple(rows)


def rows_for_geometry(geometry,pose,options=None):
    """Reuse a bounded, coarse display mesh for the articulated reference
    model. Native OCC check shapes and thresholds are unaffected.
    """
    sheet,machine=geometry.at(pose)
    colors=SECTION_COLORS if geometry.profile.visual_model=="native_reference" else COLORS
    if geometry.profile.visual_model not in ("native_reference",) or (options is not None and not options.fit_machine):
        # A cropped operation card needs the exact working envelopes, not
        # the decorative estimated reference stand and fittings.
        return triangles(sheet,machine,options,colors=colors)
    from .models.reference import parts,STYLES,pedal_transform
    from .kinematics import Pose
    from ..core.kinematics2d.panel_kinematics import hinge_transform
    p=geometry.profile
    if geometry.visual_mesh_cache is None:
        cached=[]
        for part in parts(p,geometry.layout,geometry.thickness,Pose("CLAMP",0.,0.,0.)):
            custom=(getattr(geometry.layout,"tool",None) is not None and
                    part.name.startswith("Finger"))
            verts,facets=part.shape.tessellate(.35 if custom else 2.0)
            cached.append((part.group,part.style,tuple((v.x,v.y,v.z) for v in verts),tuple(tuple(f) for f in facets)))
        geometry.visual_mesh_cache=tuple(cached)
    leaf=hinge_transform((0.,p.pivot_y_mm,p.pivot_z_mm),
                         (1.,p.pivot_y_mm,p.pivot_z_mm),pose.leaf_angle_deg)
    pedal=pedal_transform(p,pose)
    rows=list(triangles(sheet,(),options))
    for group,style,points,facets in geometry.visual_mesh_cache:
        color,layer=STYLES[style]
        if options is not None and not options.shows(layer):continue
        base={"reference_frame":180,"reference_bed":164,"reference_leaf":150,
              "reference_beam":160,"reference_punch":215}.get(style,255)
        alpha=base if options is None else round(base*options.alpha(layer)/255)
        if group=="folding":points=tuple(leaf.point(v) for v in points)
        elif group=="clamping":points=tuple((x,y,z+pose.clamp_lift_mm) for x,y,z in points)
        elif group=="pedal":points=tuple(pedal.point(v) for v in points)
        rows.extend((tuple(points[i] for i in facet),color,alpha) for facet in facets)
    return tuple(rows)


def paint(core,gui,painter,rect,rows,*,azimuth=49.,elevation=34.,zoom=1.,monochrome=False,focus=True,
          background="#eef2f6"):
    painter.fillRect(rect,gui.QColor(background))
    if not rows:return
    a,e=radians(azimuth),radians(elevation)
    right=(-sin(a),cos(a),0.)
    up=(-cos(a)*sin(e),-sin(a)*sin(e),cos(e))
    view=(cos(a)*cos(e),sin(a)*cos(e),sin(e))
    def proj(v):return _dot(v,right),-_dot(v,up)
    def lighting(poly):
        a,b,c=poly
        u=tuple(b[i]-a[i] for i in range(3));v=tuple(c[i]-a[i] for i in range(3))
        normal=(u[1]*v[2]-u[2]*v[1],u[2]*v[0]-u[0]*v[2],u[0]*v[1]-u[1]*v[0])
        n=max(1e-12,sum(x*x for x in normal)**.5)
        return .72+.28*abs(_dot(normal,(.35,.35,.868))/n)
    projected=[(tuple(proj(v) for v in poly),
                sum(_dot(v,view) for v in poly)/len(poly),color,alpha,lighting(poly))
               for poly,color,alpha in rows]
    pts=[p for poly,_,color,_,_ in projected if not focus or color==COLORS["sheet"] for p in poly]
    if not pts:pts=[p for poly,_,_,_,_ in projected for p in poly]
    lx,ly=min(p[0] for p in pts),min(p[1] for p in pts)
    hx,hy=max(p[0] for p in pts),max(p[1] for p in pts)
    scale=min(max(1.,rect.width()-24)/(max(hx-lx,1.)),
              max(1.,rect.height()-24)/(max(hy-ly,1.)))*zoom*(.66 if focus else 1.)
    cx,cy=rect.center().x(),rect.center().y()
    painter.setRenderHint(gui.QPainter.Antialiasing)
    for poly,_,color,alpha,light in sorted(projected,key=lambda r:r[1]):
        fill=gui.QColor(color)
        fill=gui.QColor(round(fill.red()*light),round(fill.green()*light),round(fill.blue()*light))
        if monochrome:
            grey=round(.299*fill.red()+.587*fill.green()+.114*fill.blue());fill=gui.QColor(grey,grey,grey)
        fill.setAlpha(alpha)
        painter.setBrush(fill)
        painter.setPen(core.Qt.NoPen)
        painter.drawPolygon(gui.QPolygonF([core.QPointF(cx+(x-(lx+hx)/2)*scale,cy+(y-(ly+hy)/2)*scale) for x,y in poly]))


def image(core,gui,rows,width=960,height=360,options=None):
    out=gui.QImage(width,height,gui.QImage.Format_RGB32)
    artist=gui.QPainter(out)
    try:paint(core,gui,artist,core.QRectF(0,0,width,height),rows,
              monochrome=bool(options and options.monochrome),focus=not (options and options.fit_machine),background="#ffffff")
    finally:artist.end()
    return out

def section_image(core,gui,geometry,pose,options,*,finding=None,width=720,height=300):
    """Native cross-section through the working region at the sampled pose.

    This is a print-only section: full-width decorative solids do not obscure
    the sheet and neither screen tessellation nor the collision oracle changes.
    For a confirmed positive overlap draw its actual section, not a fabricated
    collision box. A contact or a missed section is still reported in text.
    """
    import FreeCAD as App, Part
    sheet,machine=geometry.at(pose)
    x=geometry.layout.part_x_mm
    overlap=None
    if finding is not None and finding.component:
        shapes=dict((*sheet,*machine))
        names=finding.component.split(" / ",1)
        if len(names)==2 and all(n in shapes for n in names):
            a,b=(shapes[n] for n in names)
            first=max(a.BoundBox.XMin,b.BoundBox.XMin)
            last=min(a.BoundBox.XMax,b.BoundBox.XMax)
            if first<=last:x=(first+last)/2.
            if finding.volume_mm3>0:
                try:
                    overlap=a.common(b)
                    if not overlap.isNull() and overlap.Volume>0:
                        bounds=overlap.BoundBox
                        x=(bounds.XMin+bounds.XMax)/2.
                except (RuntimeError,ValueError):pass
    visible=[]
    colors=SECTION_COLORS if geometry.profile.visual_model=="native_reference" else COLORS
    for group,objects in (("machine",machine),("sheet",sheet)):
        for name,shape in objects:
            kind="sheet" if group=="sheet" else name.split(":")[0]
            if kind.startswith("frame"):kind="frame"
            layer=_layer(kind,colors)
            if options.shows(layer):visible.append((shape,colors[kind],options.alpha(layer),kind=="sheet"))
    boxes=[shape.BoundBox for _,shape in sheet]
    # Compare working-region profiles without zooming out to the full stand.
    ymin=min(b.YMin for b in boxes);ymax=max(b.YMax for b in boxes)
    zmin=min(b.ZMin for b in boxes);zmax=max(b.ZMax for b in boxes)
    pad=max(12.,.12*max(ymax-ymin,zmax-zmin,1.))
    ymin-=pad;ymax+=pad;zmin-=pad;zmax+=pad
    if options.fit_machine:
        for shape,_,_,_ in visible:
            bb=shape.BoundBox
            if bb.XMin-1e-6<=x<=bb.XMax+1e-6:
                ymin=min(ymin,bb.YMin);ymax=max(ymax,bb.YMax)
                zmin=min(zmin,bb.ZMin);zmax=max(zmax,bb.ZMax)
    all_bounds=[shape.BoundBox for shape,_,_,_ in visible]
    y0=min([ymin]+[b.YMin for b in all_bounds])-1.
    y1=max([ymax]+[b.YMax for b in all_bounds])+1.
    z0=min([zmin]+[b.ZMin for b in all_bounds])-1.
    z1=max([zmax]+[b.ZMax for b in all_bounds])+1.
    corners=[App.Vector(x,y,z) for y,z in ((y0,z0),(y1,z0),(y1,z1),(y0,z1),(y0,z0))]
    plane=Part.Face(Part.makePolygon(corners))
    out=gui.QImage(width,height,gui.QImage.Format_RGB32);out.fill(gui.QColor("#ffffff"))
    painter=gui.QPainter(out)
    painter.setRenderHint(gui.QPainter.Antialiasing)
    scale=min((width-18)/max(1.,ymax-ymin),(height-18)/max(1.,zmax-zmin))
    def point(v):return core.QPointF(width/2+(v.y-(ymin+ymax)/2)*scale,
                                    height/2-(v.z-(zmin+zmax)/2)*scale)
    def draw(shape,color,alpha,outline):
        bb=shape.BoundBox
        if not (bb.XMin-1e-6<=x<=bb.XMax+1e-6):return
        cross=shape.common(plane)
        path=gui.QPainterPath()
        path.setFillRule(core.Qt.OddEvenFill)
        for face in cross.Faces:
            for wire in face.Wires:
                vertices=wire.discretize(Deflection=.25)
                if len(vertices)<3:continue
                path.moveTo(point(vertices[0]))
                for v in vertices[1:]:path.lineTo(point(v))
                path.closeSubpath()
        c=gui.QColor(color)
        if options.monochrome:
            grey=round(.299*c.red()+.587*c.green()+.114*c.blue())
            c=gui.QColor(grey,grey,grey)
        c.setAlpha(alpha)
        painter.setBrush(c)
        painter.setPen(gui.QPen(gui.QColor("#c5221f" if not options.monochrome else "#222222"),2.2) if color=="#e22b22" else gui.QPen(gui.QColor("#28323a"),1.4) if outline else gui.QPen(gui.QColor("#6b7880"),.8))
        painter.drawPath(path)
    try:
        # Machine underneath, sheet overlaid with a crisp contour.
        for shape,color,alpha,outline in visible:draw(shape,color,alpha,outline)
        if overlap is not None and not overlap.isNull() and options.shows("collision"):
            draw(overlap,"#e22b22",max(165,options.alpha("collision")),True)
    finally:painter.end()
    return out
