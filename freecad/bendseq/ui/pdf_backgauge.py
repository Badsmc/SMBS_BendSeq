"""Per-operation stop-face dimensions from the sheet just before bending."""
from dataclasses import dataclass
from math import isfinite

from ..core.kinematics2d.backgauge_2d import BackgaugePosition2D
from ..core.kinematics2d.gauge_preview import (
    finger_limits, fingers_overlap, centered_gauge_stations, gauge_rear_envelope_from_faces, visual_gauge_target,
)
from .localization import tr, tr_message


@dataclass(frozen=True)
class PdfGauge:
    stop: BackgaugePosition2D | None = None
    stations: tuple = ()
    note: str = ""
    nominal: bool = True
    draw_cad: bool = False
    from_cad_setup: bool = False
    contact_z: float | None = None

    def table_value(self):
        if self.stop is None:
            return "—"
        return f"{self.stop.s_mm:.2f}" + ("*" if self.nominal else "")

    def card_value(self):
        if self.stop is None:
            return self.note or tr("no_rear_edge_was_found_for_automatic_backgauge_placement")
        value = f"S = {self.stop.s_mm:.2f} {tr('unit_mm')} · Z = {self.stop.z_mm:+.2f} {tr('unit_mm')}"
        if self.stations:
            value += " · X = " + ", ".join(f"{x:+.2f}" for x in self.stations) + " " + tr("unit_mm")
        return " · ".join(filter(None, (value, tr("pdf_calculated") + " · " + tr("pdf_contact_unconfirmed") if self.nominal else "", self.note)))


def _fallback_stations(faces, center, count, spacing, window=None, min_depth=0.):
    # A skewed or curved rear edge may have a single rear-most vertex,
    # not an edge parallel to the brake. Sample the intended finger line;
    # if it misses the sheet, seek a section that actually intersects it.
    xs = sorted({x for face in faces for _, x, _ in face.vertices if isfinite(x)})
    if len(xs) < 2:
        return ()
    pitch = (spacing or (xs[-1] - xs[0]) / 2) if count == 2 else 0.
    probes = (center, *sorted(((a+b)/2 for a,b in zip(xs, xs[1:]) if b-a > 1e-6),
                             key=lambda x: abs(x-center)))
    for x in probes:
        stations = (x-pitch/2, x+pitch/2) if count == 2 else (x,)
        if window and any(not window[0] <= x <= window[1] for x in stations):
            continue
        if all((edge := gauge_rear_envelope_from_faces(faces, station)) is not None
               and edge[0] > min_depth + 1e-5 for station in stations):
            return stations
    return ()


def _clean_note(note):
    return " · ".join(tr_message(part.strip()) for part in (note or "").split(" · ") if part.strip())


def _contact_at_stations(workspace, index, stop, stations, faces):
    """Only mark a CAD setting as seated when every finger meets the sheet."""
    model = workspace.backgauge_model
    if not stations or not model.z_min_mm <= stop.z_mm <= model.z_max_mm:
        return False
    try:
        bounds, (low, high) = workspace._gauge_limit_geometry(index)[:2]
        if fingers_overlap(stations, bounds):
            return False  # Overlapping finger bodies cannot establish a two-point setup.
    except (AttributeError, OSError, ValueError, RuntimeError, TypeError, IndexError, KeyError):
        return False
    for station in stations:
        edge = gauge_rear_envelope_from_faces(faces, station)
        if edge is None or abs(edge[0] - stop.s_mm) > 1e-5:
            return False
        if not low <= edge[1] - stop.z_mm <= high:
            return False
    return True


def gauge_for_pdf(workspace, index, operation, faces, station_xm, *, bend_length=None, ram_width=0.):
    machine = getattr(getattr(workspace, "_preview_3d", None), "_machine", None)
    width = ram_width or getattr(machine, "ram_mount_width", 0.)
    bounds = ()
    if getattr(workspace.backgauge_model, "cad_geometry_enabled", False):
        try:
            bounds = workspace._gauge_limit_geometry(index)[0]
        except (AttributeError, OSError, TypeError, KeyError, ValueError, RuntimeError):
            pass
    limits = finger_limits(width, bounds)
    window = limits
    if bend_length:
        a, b = station_xm-bend_length/2, station_xm+bend_length/2
        window = (max(a, limits[0]), min(b, limits[1])) if limits else (a,b)
    result = _gauge_for_pdf(workspace, index, operation, faces, station_xm, window, bounds)
    if limits and any(not limits[0] <= x <= limits[1] for x in result.stations):
        return PdfGauge(note=tr("workpiece_edge_is_outside_the_backgauge_x_stations"))
    return result


def _gauge_for_pdf(workspace, index, operation, faces, station_xm, window, bounds=()):
    """Keep legitimate manual settings; otherwise calculate from the loaded pose.

    The CAD toggle controls rendering, not the presence of the dimension. A
    geometric stop does not establish available finger travel or clearance.
    """
    model = workspace.backgauge_model
    state = getattr(workspace.session, "fold_state", None)
    bend = getattr(state, "bends", {}).get(operation.bend_id)
    min_depth = getattr(getattr(bend, "bend_zone", None), "half_width_mm", 0.)
    cad = bool(model is not None and model.cad_geometry_enabled)
    cad_note = ""
    op_id = getattr(operation, "operation_id", operation.bend_id)
    explicit = "X" in getattr(workspace, "_program_meta", {}).get("axes", {}).get(op_id, {})
    face = None if explicit else getattr(model, "surfaces", {}).get(op_id)
    if cad:
        try:
            preview = workspace._backgauge_preview_position(index)
            if preview:
                stop, cad_note = preview
                if stop is not None and isfinite(stop.s_mm) and stop.s_mm > 0 and (
                        explicit or not model.automatic or stop.s_mm - model.edge_clearance_mm > min_depth + 1e-5):
                    stations = tuple(workspace._gauge_stations_for_index(index))
                    if model.automatic and not cad_note and stations:
                        from ..core.kinematics2d.gauge_seating import lower_planes, lower_stop
                        geometry = workspace._gauge_limit_geometry(index)
                        edges = tuple(gauge_rear_envelope_from_faces(faces, x) for x in stations)
                        planes = lower_planes(faces, stations, edges, min_depth, geometry[0])
                        if face is not None:
                            from ..core.kinematics2d.gauge_seating import matching_planes
                            planes = matching_planes(planes, face)
                        seat = lower_stop(planes, stations, model, geometry)
                        if (seat and abs(seat[0].s_mm-stop.s_mm) <= 1e-5
                                and abs(seat[0].z_mm-stop.z_mm) <= 1e-5):
                            return PdfGauge(stop, stations, nominal=False, draw_cad=True,
                                            from_cad_setup=True, contact_z=seat[1])
                    if face:
                        # The requested lower wall no longer agrees with the rendered cut.
                        return PdfGauge(note=cad_note or tr("stop_unavailable"))
                    nominal = bool(cad_note) or not _contact_at_stations(
                        workspace, index, stop, stations, faces)
                    return PdfGauge(stop, stations, _clean_note(cad_note), nominal=nominal, draw_cad=True,
                                    from_cad_setup=True)
        except (OSError, ValueError, RuntimeError, TypeError, AttributeError, KeyError) as exc:
            cad_note = tr("gauge_limit_geometry_unavailable", error=str(exc))

    if explicit or face is not None:
        return PdfGauge(note=cad_note or tr("stop_unavailable"))

    if model is not None and not model.automatic and (
            not model.part_label or model.part_label == workspace.session.part_label):
        try:
            op_id = getattr(operation, "operation_id", operation.bend_id)
            stop, _ = visual_gauge_target(model, op_id if op_id in model.positions else operation.bend_id, ())
            if isfinite(stop.s_mm) and stop.s_mm > 0:
                stations = (model.cad_station_xm_mm,)
                if model.cad_second_station_xm_mm is not None:
                    stations += (model.cad_second_station_xm_mm,)
                return PdfGauge(stop, tuple(x + station_xm for x in stations), _clean_note(cad_note),
                                draw_cad=cad and not cad_note)
        except (ValueError, KeyError):
            pass  # No manual target for this bend: calculate a nominal reading.

    count = 2 if model is not None and model.cad_second_station_xm_mm is not None else 1
    spacing = model.fixed_spacing_mm if model is not None else 0.
    stations = centered_gauge_stations(faces, count, spacing, window=window, min_depth=min_depth, gauge_bounds=bounds)
    envelopes = tuple(gauge_rear_envelope_from_faces(faces, x) for x in stations)
    if not any(edge is not None for edge in envelopes):
        stations = _fallback_stations(faces, station_xm, count, spacing, window, min_depth)
        envelopes = tuple(gauge_rear_envelope_from_faces(faces, x) for x in stations)
    if model is not None and model.automatic:
        stop, note = visual_gauge_target(model, operation.bend_id, envelopes, translate=tr)
    else:
        edge = max((edge for edge in envelopes if edge is not None), default=None)
        stop = BackgaugePosition2D(*edge) if edge is not None else None
        note = "" if stop else tr("no_rear_edge_was_found_for_automatic_backgauge_placement")
    return PdfGauge(stop, stations, _clean_note(" · ".join(filter(None, (cad_note, note)))),
                    draw_cad=False)
