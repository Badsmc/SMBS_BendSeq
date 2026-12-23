"""Dimensioned local sections of the sheet at the controlling backgauge finger."""
from math import hypot, isfinite
from .localization import tr
from .pdf_cross_section import face_segments
from ..core.kinematics2d.gauge_preview import gauge_rear_envelope_from_faces


def stop_section(faces, gauge):
    if gauge.stop is None or not isfinite(gauge.stop.s_mm) or gauge.stop.s_mm <= 0:
        return None
    samples = [(edge[0], x, edge[1]) for x in gauge.stations
               if (edge := gauge_rear_envelope_from_faces(faces, x)) is not None]
    if not samples:
        return None
    reach, station, z = max(samples)
    # The CAD stop Z is its face centre, often well above the sheet.
    # Anchor the witness at the material only for a coincident S plane.
    end_z = z if abs(reach - gauge.stop.s_mm) <= 1e-5 else gauge.stop.z_mm
    if getattr(gauge, "contact_z", None) is not None:
        end_z = gauge.contact_z
    lines = [pair for face in faces for pair in face_segments(face, station)]
    if not lines:
        return None
    # The origin is the bend axis, the target is the stop face (including any gap).
    heights = [za - a*(zb-za)/(b-a) for (a, za), (b, zb) in lines
               if a*b <= 0 and abs(b-a) > 1e-8]
    if heights:
        z = (min(heights) + max(heights)) / 2
    return lines, gauge.stop.s_mm, z, end_z


def flange_section(faces, placement, reference, length):
    """Rotate the actual bottom section so the dimension runs along the flange."""
    corner, along, edge = reference
    _, y0, z0 = placement.apply(corner)
    x, y1, z1 = placement.apply(edge)
    _, dy, dz = (sum(a*b for a, b in zip(row, along)) for row in placement.rotation)
    if abs(hypot(dy, dz) - 1.) > 1e-5:
        return None

    def local(s, z):
        y = -s - y0
        return y*dy + (z-z0)*dz, (z-z0)*dy - y*dz

    end, height = local(-y1, z1)
    if not isfinite(end) or end <= 0 or abs(end - length) > .00501:
        return None
    lines = [(local(*a), local(*b)) for face in faces for a,b in face_segments(face, x)]
    return (lines, end, 0., height) if lines else None


def dimension_image(core, gui, setup, folded, nominal, *, compact=False):
    """Draw extension lines, arrowheads and endpoints on two independent detail views."""
    if compact:
        return _compact_dimensions(core, gui, setup, folded, nominal)
    image = gui.QImage(1280, 288, gui.QImage.Format_RGB32)
    image.fill(gui.QColor("#ffffff"))
    painter = gui.QPainter(image)
    try:
        painter.setRenderHint(gui.QPainter.Antialiasing)
        painter.scale(2, 2)
        for i, section in enumerate((setup, folded)):
            painter.save()
            painter.translate(i*320, 0)
            painter.fillRect(core.QRectF(1, 0, 318, 144), gui.QColor("#f3f6fa"))
            code = "L" if i else "S"
            ink = gui.QColor("#006854" if i else "#844100" if nominal else "#105fb7")
            font = gui.QFont("sans-serif")
            font.setPixelSize(15)
            font.setBold(True)
            painter.setFont(font)
            painter.setPen(ink)
            if not section:
                painter.drawText(core.QRectF(0, 0, 320, 144), core.Qt.AlignCenter,
                                 code + "  ·  " + tr("section_unavailable"))
                painter.restore()
                continue
            lines, end, start_z, end_z = section
            scale = min(190/end, 57/max(abs(end_z-start_z), .01))
            origin = 160 - end*scale/2
            mid = (start_z+end_z)/2
            def point(x, z):
                return core.QPointF(origin+x*scale, 50-(z-mid)*scale)
            def line(a, b):
                painter.drawLine(core.QPointF(*a), core.QPointF(*b))
            painter.setClipRect(5, 6, 310, 87)
            painter.setPen(gui.QPen(gui.QColor("#354b60"), 1.65))
            for a,b in lines:
                painter.drawLine(point(*a), point(*b))
            painter.setClipping(False)
            start, finish = point(0, start_z), point(end, end_z)
            painter.setPen(gui.QPen(ink, 1.1, core.Qt.DashLine))
            for p in (start, finish):
                line((p.x(), 6 if not i and p is start else p.y()), (p.x(), 112))
            if not i:
                painter.setPen(gui.QPen(ink, 3, core.Qt.DashLine if nominal else core.Qt.SolidLine))
                line((finish.x()+1.5, finish.y()-10), (finish.x()+1.5, finish.y()+10))
            painter.setPen(gui.QPen(ink, 1.6))
            painter.setBrush(ink)
            line((start.x(), 105), (finish.x(), 105))
            for p, sign in ((start, 1), (finish, -1)):
                painter.drawEllipse(p, 2.4, 2.4)
                dx = sign * min(7, end*scale/3)
                for h in (-3, 3):
                    line((p.x(),105), (p.x()+dx,105+h))
            caption = f"{code} = {end:.2f} {tr('unit_mm')}"
            if not i and nominal:
                caption += " *"
            painter.drawText(core.QRectF(0, 112, 320, 28), core.Qt.AlignCenter, caption)
            painter.restore()
    finally:
        painter.end()
    return image


def _compact_dimensions(core, gui, setup, folded, nominal):
    """Two genuinely redrawn close-ups, with unscaled labels at final print size."""
    image = gui.QImage(870,246,gui.QImage.Format_RGB32)
    image.fill(gui.QColor("white"))
    painter = gui.QPainter(image)
    try:
        painter.scale(3,3)
        painter.setRenderHint(gui.QPainter.Antialiasing)
        font=gui.QFont("sans-serif")
        font.setPixelSize(12)
        font.setBold(True)
        painter.setFont(font)
        for i, section in enumerate((setup,folded)):
            painter.save()
            painter.translate(i*145,0)
            painter.fillRect(core.QRectF(1,0,143,82),gui.QColor("#F3F6FA"))
            code = "L" if i else "S"
            ink=gui.QColor("#006854" if i else "#844100" if nominal else "#105fb7")
            if section:
                lines,end,z0,z1=section
                scale=min(97/max(end,.001),34/max(abs(z1-z0),.01))
                origin=72.5-end*scale/2
                def point(x,z):
                    return core.QPointF(origin+x*scale,25-(z-(z0+z1)/2)*scale)
                painter.setClipRect(4,4,137,48)
                painter.setPen(gui.QPen(gui.QColor("#354b60"),1.35))
                for a,b in lines:
                    painter.drawLine(point(*a),point(*b))
                painter.setClipping(False)
                p,q=point(0,z0),point(end,z1)
                painter.setPen(gui.QPen(ink,1,core.Qt.DashLine))
                for r in (p,q):
                    painter.drawLine(r,core.QPointF(r.x(),58))
                if not i:
                    painter.setPen(gui.QPen(ink,2,core.Qt.DashLine if nominal else core.Qt.SolidLine))
                    painter.drawLine(core.QPointF(q.x(),q.y()-7),core.QPointF(q.x(),q.y()+7))
                painter.setPen(gui.QPen(ink,1.3))
                painter.drawLine(core.QPointF(p.x(),55),core.QPointF(q.x(),55))
                for r,sign in ((p,1),(q,-1)):
                    for dy in (-2.5,2.5):
                        painter.drawLine(core.QPointF(r.x(),55),core.QPointF(r.x()+sign*min(5.,end*scale/3),55+dy))
                caption=f"{code} {end:.2f} {tr('unit_mm')}" + (" *" if not i and nominal else "")
            else:
                caption=code+" —"
            painter.setPen(ink)
            painter.drawText(core.QRectF(0,62,145,20),core.Qt.AlignCenter,caption)
            painter.restore()
    finally:
        painter.end()
    return image
