"""Rotatable Qt projection of working geometry and optional reference assembly."""
from math import cos,sin,radians

from .kinematics import _dot

COLORS={"sheet":"#d4a84e","bed":"#66788a","finger":"#4fa6d9",
        "clamp_beam":"#357eae","folding_leaf":"#52996f","frame":"#8291a3"}


def triangles(sheet,machine,options=None):
    rows=[]
    for group,objects in (("sheet",sheet),("machine",machine)):
        for name,shape in objects:
            kind="sheet" if group=="sheet" else name.split(":")[0]
            if kind.startswith("frame"):kind="frame"
            if kind.startswith("xws_"):
                from .models.xws070 import STYLES
                color,layer=STYLES[kind]
            else:
                layer={"sheet":"part","bed":"die","finger":"clamps","clamp_beam":"punch",
                       "folding_leaf":"die","frame":"frame"}[kind]
                color=COLORS[kind]
            if options is not None and not options.shows(layer):continue
            vertices,facets=shape.tessellate(.35)
            points=tuple((v.x,v.y,v.z) for v in vertices)
            # Deliberate translucent machine context lets the operator see the
            # sheet behind the leaf. The OCC source is unchanged.
            base={"frame":135,"bed":155,"folding_leaf":115,"clamp_beam":145,"finger":185,
                  "xws_body":180,"xws_bed":164,"xws_leaf":150,"xws_clamp":160,"xws_finger":215}.get(kind,255)
            alpha=base if options is None else round(base*options.alpha(layer)/255)
            rows.extend((tuple(points[i] for i in facet),color,alpha) for facet in facets)
    return tuple(rows)


def rows_for_geometry(geometry,pose,options=None):
    """Reuse a bounded, coarse display mesh for the articulated reference
    model. Native OCC check shapes and thresholds are unaffected.
    """
    sheet,machine=geometry.at(pose)
    if geometry.profile.visual_model!="xws070":
        return triangles(sheet,machine,options)
    from .models.xws070 import parts,STYLES,pedal_transform
    from .kinematics import Pose
    from ..core.kinematics2d.panel_kinematics import hinge_transform
    p=geometry.profile
    if geometry.visual_mesh_cache is None:
        cached=[]
        for part in parts(p,geometry.layout,geometry.thickness,Pose("CLAMP",0.,0.,0.)):
            verts,facets=part.shape.tessellate(2.0)
            cached.append((part.group,part.style,tuple((v.x,v.y,v.z) for v in verts),tuple(tuple(f) for f in facets)))
        geometry.visual_mesh_cache=tuple(cached)
    leaf=hinge_transform((0.,p.pivot_y_mm,p.pivot_z_mm),
                         (1.,p.pivot_y_mm,p.pivot_z_mm),pose.leaf_angle_deg)
    pedal=pedal_transform(p,pose)
    rows=list(triangles(sheet,(),options))
    for group,style,points,facets in geometry.visual_mesh_cache:
        color,layer=STYLES[style]
        if options is not None and not options.shows(layer):continue
        base={"xws_body":180,"xws_bed":164,"xws_leaf":150,
              "xws_clamp":160,"xws_finger":215}.get(style,255)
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


def widget(core,gui,qt,parent=None):
    class Preview(qt.QWidget):
        def __init__(self):
            super().__init__(parent)
            self.rows=()
            self.azimuth=49.;self.elevation=34.;self.zoom=1.;self.last=None;self.focus=True
            self.setMinimumSize(320,220)

        def set_rows(self,rows):
            self.rows=rows;self.update()

        def paintEvent(self,event):
            p=gui.QPainter(self)
            from ..ui.pressbrake_theme import theme_colors
            try:paint(core,gui,p,core.QRectF(self.rect()),self.rows,
                      azimuth=self.azimuth,elevation=self.elevation,zoom=self.zoom,focus=self.focus,
                      background=theme_colors()["base"])
            finally:p.end()

        def mousePressEvent(self,event):
            self.last=event.pos()

        def mouseMoveEvent(self,event):
            if self.last is not None:
                d=event.pos()-self.last;self.last=event.pos()
                self.azimuth+=d.x()*.4;self.elevation=max(-75,min(85,self.elevation+d.y()*.4))
                self.update()

        def mouseReleaseEvent(self,event):
            self.last=None

        def wheelEvent(self,event):
            self.zoom=max(.25,min(4.,self.zoom*(1.12 if event.angleDelta().y()>0 else 1/1.12)))
            self.update()
    return Preview()
