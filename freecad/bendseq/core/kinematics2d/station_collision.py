"""Sampled volumetric checks against installed tools and machine solids."""
from dataclasses import dataclass
from itertools import chain
from math import isfinite

from .mesh_sequence_screen import _is_forming_contact_sliver
from .native_bend_solid_3d import _apply_rigid_transform, build_multi_bend_sheet_components
from .native_collision_3d import _evaluate_common_volume, compute_aabb_gap
from .native_tool_loader import set_punch_ram_z


@dataclass(frozen=True)
class StationCollision:
    station_id: str | None
    tool_kind: str
    tool_id: str
    sheet_component: str
    volume_mm3: float
    bounds: dict | None


def _station_obstacles(meshes, ram_z, move_punch):
    for station_id, kind, tool, _ in meshes:
        # Every punch shares the same ram motion, including inactive stations.
        shape = move_punch(tool, ram_z).machine_shape if kind == "punch" else tool.machine_shape
        yield station_id, kind, tool.tool_id, shape


def _positioned_machine_obstacles(obstacles):
    import FreeCAD as App

    for kind, label, source, offset in obstacles:
        if not source.Solids:
            raise ValueError(f"{kind}/{label}: missing collision solid")
        shape = source.copy()
        shape.translate(App.Vector(*offset))
        yield None, kind, label, shape


def check_station_tool_overlap(components, meshes, ram_z, *, active_station, active_bend,
                               phase, minimum_volume_mm3=1e-4, move_punch=set_punch_ram_z,
                               machine_obstacles=()):
    """Return the first confirmed interference. OCC errors propagate."""
    if not isfinite(ram_z) or not isfinite(minimum_volume_mm3) or minimum_volume_mm3 <= 0:
        raise ValueError("Invalid sampled station collision parameters")
    forming_bends = (active_bend,) if isinstance(active_bend, str) else tuple(active_bend)
    bounded = tuple((name, shape, shape.BoundBox) for name, shape in components)
    obstacles = _station_obstacles(meshes, ram_z, move_punch)
    if machine_obstacles:
        obstacles = chain(obstacles, _positioned_machine_obstacles(machine_obstacles))
    for station_id, kind, tool_id, shape in obstacles:
        box = shape.BoundBox
        for component, sheet, sheet_box in bounded:
            gap = compute_aabb_gap(sheet_box, box)
            if gap is None:
                raise ValueError("Cannot compare station collision bounds")
            if gap > 1e-7:
                continue
            try:
                volume, bounds = _evaluate_common_volume(sheet, shape, include_bbox=True)
            except Exception as exc:
                raise ValueError(f"{station_id}/{kind}/{component}: {exc}") from exc
            if volume <= minimum_volume_mm3:
                continue
            bend = component.removeprefix("bend_zone:")
            if (station_id is not None and station_id == active_station and bend in forming_bends
                    and _is_forming_contact_sliver(
                        kind, phase, bend, bend, volume, bounds,
                        fraction=0.0 if phase.value == "BENDING" else 1.0,
                    )):
                continue
            return StationCollision(station_id, kind, tool_id, component, volume, bounds)
    return None


class StationCollisionSampler:
    """Cache source prisms and folded components for one preview run."""

    def __init__(self, panel_build, meshes, *, minimum_volume_mm3=1e-4):
        if not meshes:
            raise ValueError("No installed station geometry to check")
        self.panel_build = panel_build
        self.meshes = meshes
        self.minimum_volume_mm3 = minimum_volume_mm3
        self.prisms = {}
        self.zones = {}
        self.folded_key = None
        self.folded = ()
        self.samples = 0

    def sample(self, state, placement, ram_z, *, active_station, active_bend, phase,
               machine_obstacles=()):
        import FreeCAD as App

        key = tuple(state.angles.items())
        if key != self.folded_key:
            self.folded = build_multi_bend_sheet_components(
                state, self.panel_build, panel_prism_cache=self.prisms, zone_shape_cache=self.zones,
            ).named_shapes()
            self.folded_key = key
        components = tuple(
            (name, _apply_rigid_transform(shape, placement, App)) for name, shape in self.folded
        )
        result = check_station_tool_overlap(
            components, self.meshes, ram_z, active_station=active_station,
            active_bend=active_bend, phase=phase, machine_obstacles=machine_obstacles,
            minimum_volume_mm3=self.minimum_volume_mm3,
        )
        self.samples += 1
        return result
