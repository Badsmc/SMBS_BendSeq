"""Native Qt PDF for an explicitly unverified multi-station setup."""
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory


def station_schedule_html(part_label, setup, operations, orientations, translate=lambda key:key):
    def e(value):
        return escape(str(value))
    def label(key):
        return e(translate(key))
    def table(headers, rows):
        return ("<table border='1' cellspacing='0' cellpadding='5' width='100%'>"
                +"<tr>"+"".join("<th>"+label(k)+"</th>" for k in headers)+"</tr>"
                +"".join("<tr>"+"".join("<td>"+e(v)+"</td>" for v in r)+"</tr>" for r in rows)
                +"</table>")
    def spans(station, kind):
        return "; ".join(f"{lo:g}–{hi:g} ({hi-lo:g})" for lo,hi in station.spans_xm(kind))
    def orient(station):
        return translate("auto_tool_reversed" if station.punch_reversed else "auto_tool_normal")
    stations=[]
    for s in sorted(setup.stations,key=lambda v:v.x_mm):
        stations.append((s.name, f"{s.x_mm:g}", s.punch_id, s.die_id, orient(s),
                         spans(s,"punch"),spans(s,"die"),
                         translate("enabled") if s.enabled else "—"))
    rows=[]
    for index,op in enumerate(operations,1):
        station=setup.assigned_station(op.operation_id)
        reverse=orientations.get(op.operation_id,orientations.get(op.bend_id))
        rows.append((index,op.operation_id,op.kind,f"{op.target_angle_deg:g}°",
                     station.name if station else "—",
                     "180°" if reverse is True else "0°" if reverse is False else "?"))
    bounds=" – ".join(f"{x:g}" for x in setup.machine_x_mm)
    return ("<html><body><h1>"+label("station_pdf_title")+" · "+e(part_label)+"</h1>"
            +"<p><b>"+label("station_pdf_unverified")+"</b></p>"
            +"<p>"+label("station_mesh_scope")+"</p>"
            +"<p>"+label("stations_machine_left")+" / "+label("stations_machine_right")
            +": "+e(bounds)+" mm; "+label("stations_min_gap")+f": {setup.minimum_gap_mm:g} mm</p>"
            +table(("stations_station","stations_x","punch","die","stations_reverse_punch",
                    "station_pdf_punch_intervals","station_pdf_die_intervals","enabled"),stations)
            +"<h2>"+label("operation")+"</h2>"
            +table(("step_ee899dd5","operation","bend","target","stations_station","stations_reverse_punch"),rows)
            +"</body></html>")


def export_station_schedule_pdf(path, part_label, setup, operations, orientations, core, gui, translate):
    destination=Path(path).absolute()
    with TemporaryDirectory(dir=destination.parent) as folder:
        temporary=Path(folder)/"stations.pdf"
        writer=gui.QPdfWriter(str(temporary))
        writer.setResolution(96)
        writer.setPageLayout(gui.QPageLayout(gui.QPageSize(gui.QPageSize.A4),
            gui.QPageLayout.Landscape,core.QMarginsF(12,12,12,12)))
        writer.setTitle(str(part_label)+" - Stations")
        document=gui.QTextDocument()
        document.setHtml(station_schedule_html(part_label,setup,operations,orientations,translate))
        printer=getattr(document,"print_",None) or getattr(document,"print",None)
        if printer is None:
            raise RuntimeError("Qt document print API unavailable")
        printer(writer)
        del writer
        with temporary.open("rb") as stream:
            if stream.read(5)!=b"%PDF-":
                raise OSError("Station PDF was not written")
        temporary.replace(destination)
    return destination
