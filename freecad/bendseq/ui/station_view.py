"""Front elevation. Horizontal scene units equal real machine millimetres."""
from dataclasses import replace
from .localization import tr


def create_view(C, G, W, selected, changed):
    Qt = C.Qt
    Item = W.QGraphicsItem
    palette = W.QApplication.palette()
    dark = palette.window().color().lightness() < 128
    background = G.QColor("#273544" if dark else "#dde5ed")
    colors = {"clamp":"#97a9be", "punch":"#efac45", "die":"#61b9aa"}

    def readable(label):
        # The operator sees positive machine X on the left. Reflect text
        # around its own centre so it stays legible in the reflected view.
        label.setTransform(G.QTransform(-1,0,0,1,label.boundingRect().width(),0))

    class Block(W.QGraphicsRectItem):
        def __init__(self, view, kind, x, width, piece=None):
            top, height = {"clamp":(-160,54), "punch":(-106,94), "die":(20,66)}[kind]
            super().__init__(-width/2,0,width,height)
            self.kind, self.piece, self.view = kind, piece, view
            self.setBrush(G.QBrush(G.QColor(colors[kind])))
            border = G.QPen(G.QColor("#213245"), 1.2)
            border.setCosmetic(True)
            self.setPen(border)
            self.setPos(x,top)
            self.setFlags(Item.ItemIsMovable | Item.ItemIsSelectable | Item.ItemSendsGeometryChanges)
            self.setCursor(Qt.SizeHorCursor)
            if kind == "punch":
                self.angle = W.QGraphicsSimpleTextItem(self)
                self.angle.setAcceptedMouseButtons(Qt.NoButton)
            self.describe()
            if piece and piece.side:
                notch = W.QGraphicsRectItem(-width/2 if piece.side=="left" else width/2-piece.cut,
                                            height*.35,piece.cut,height*.48,self)
                notch.setBrush(G.QBrush(background))
                notch.setAcceptedMouseButtons(Qt.NoButton)
            title = W.QGraphicsSimpleTextItem((piece.tool)
                                              if piece else str(round(x,2)),self)
            title.setAcceptedMouseButtons(Qt.NoButton)
            font = title.font()
            font.setPixelSize(18)
            title.setFont(font)
            scale = min(1., (width*.9)/max(title.boundingRect().width(),1.))
            title.setScale(scale)
            title.setPos(-title.boundingRect().width()*scale/2, height*.5-11*scale)
            if piece and piece.side:
                title.setText(f"{piece.length:g}")
                title.setScale(1.)
                title.setPos(-title.boundingRect().width()/2, 4)
            title.setVisible(scale > .45 or bool(piece and piece.side and width > 50))
            readable(title)
            self.title = title

        def describe(self):
            name = self.piece.tool if self.piece else tr("clamps")
            info = f"{name} · {self.rect().width():g} mm · X = {self.x():+.3f}"
            if self.kind == "punch":
                angle = "180°" if self.piece.reverse else "0°"
                info += " · " + angle
                self.angle.setText(angle)
                readable(self.angle)
                w = self.angle.boundingRect().width()
                scale = min(1.6, self.rect().width()*.88/max(w,1.))
                self.angle.setScale(scale)
                self.angle.setPos(-w*scale/2, 63)
            self.setToolTip(info)

        def mousePressEvent(self, event):
            if event.button()==Qt.LeftButton:
                self.scene().clearSelection()
                self.setSelected(True)
            super().mousePressEvent(event)

        def travel(self):
            limit = max(0., (self.view.width_mm-self.rect().width())/2)
            lo, hi = -limit, limit
            if self.kind == "clamp":
                pitch = self.rect().width()
                for other in self.view.blocks:
                    if other is self or other.kind != "clamp":
                        continue
                    if other.x() < self.x():
                        lo = max(lo, other.x()+pitch)
                    else:
                        hi = min(hi, other.x()-pitch)
            return (lo, hi) if lo <= hi else (self.x(), self.x())

        def itemChange(self, what, value):
            if what == Item.ItemPositionChange and self.scene():
                x = value.x()
                if self.view.snap and self.piece:
                    radius = 7/max(.001,abs(self.view.transform().m11()))
                    targets = [self.view.origin]
                    for item in self.view.blocks:
                        if item is not self and item.kind == self.kind:
                            d = (item.rect().width()+self.rect().width())/2
                            targets.extend((item.x()-d,item.x()+d))
                    near = min(targets,key=lambda t:abs(t-x))
                    if abs(near-x)<radius:
                        x = near
                lo, hi = self.travel()
                return C.QPointF(max(lo,min(x,hi)), self.y())
            if what == Item.ItemPositionHasChanged and self.scene():
                self.describe()
                if not self.piece:
                    self.title.setText(str(round(self.x(),2)))
                    readable(self.title)
                    self.title.setX(-self.title.boundingRect().width()*self.title.scale()/2)
                selected(self)
                changed(self)
            return super().itemChange(what,value)

    class Front(W.QGraphicsView):
        def __init__(self):
            super().__init__()
            self.setScene(W.QGraphicsScene(self))
            self.scale(-1.,1.)
            self.setRenderHint(G.QPainter.Antialiasing)
            self.setTransformationAnchor(W.QGraphicsView.AnchorUnderMouse)
            self.setDragMode(W.QGraphicsView.ScrollHandDrag)
            self.setMinimumSize(250,220)
            self.setBackgroundBrush(G.QBrush(background))
            self.scene().selectionChanged.connect(self._selection_changed)
            self.blocks, self.snap, self.origin = [], True, 0.

        @C.Slot()
        def _selection_changed(self):
            selected(self.current())

        def current(self):
            return next(iter(self.scene().selectedItems()),None)

        def render_layout(self, layout, width, cfg):
            self.blocks.clear()
            self.scene().clear()
            self.width_mm = width
            self.config = cfg
            scene = self.scene()
            scene.setSceneRect(-width*.55,-320,width*1.1,560)
            for y in (-255,86):
                scene.addRect(-width/2,y,width,95,G.QPen(G.QColor("#27394a")),
                              G.QBrush(G.QColor("#4c6986")))
            for n in range(-int(width/200),int(width/200)+1):
                x = n*100
                scene.addLine(x,181,x,196,G.QPen(G.QColor("#526882"),2))
                label = scene.addSimpleText(str(x))
                label.setBrush(G.QBrush(G.QColor("#e2ecf6" if dark else "#243447")))
                readable(label)
                label.setScale(1.35)
                label.setPos(x-label.boundingRect().width()*.675,196)
            for x in layout.clamps:
                self.block("clamp", x, cfg.width_mm)
            for p in layout.pieces:
                self.block(p.kind,p.x,p.length,p)
            pen = G.QPen(G.QColor("#0071e3"),2,Qt.DashLine)
            pen.setCosmetic(True)
            self.marker = scene.addLine(0,-267,0,180,pen)
            self.marker.setAcceptedMouseButtons(Qt.NoButton)
            self.marker.setZValue(3)
            self.mark(layout.origin)
            self.fit()

        def mark(self,x):
            self.origin = x
            if hasattr(self,"marker"):
                self.marker.setX(x)

        def block(self,kind,x,width,piece=None):
            item = Block(self,kind,x,width,piece)
            self.blocks.append(item)
            self.scene().addItem(item)
            return item

        def layout_data(self,name):
            from ..bcode import Station
            return Station(name,self.origin,tuple(sorted(i.x() for i in self.blocks if not i.piece)),
                           tuple(replace(i.piece,x=i.x()) for i in self.blocks if i.piece))

        def fit(self):
            self.fitInView(self.sceneRect(), Qt.KeepAspectRatio)

        def wheelEvent(self,event):
            factor = 1.2 if event.angleDelta().y()>0 else 1/1.2
            if .015 < abs(self.transform().m11())*factor < 32:
                self.scale(factor,factor)
            event.accept()

    return Front()
