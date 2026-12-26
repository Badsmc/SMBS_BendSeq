"""Validated, portable machine geometry and inventory (mm, degrees).

A profile is a user-entered geometric approximation, not a manufacturer's
capacity certificate. No profile is saved or enabled automatically.
"""
from dataclasses import dataclass, asdict, fields
from math import isfinite
from . import KIND

MAX_STOCK = 128
MAX_WIDTH = 10000.0


def _num(value, low, high, name):
    if type(value) not in (int, float) or not isfinite(value) or not low <= value <= high:
        raise ValueError(f"{name}: {low:g}…{high:g}")
    return float(value)


@dataclass(frozen=True)
class FingerStock:
    length_mm: float
    count: int

    def __post_init__(self):
        _num(self.length_mm, 1, MAX_WIDTH, "finger length")
        if type(self.count) is not int or not 1 <= self.count <= MAX_STOCK:
            raise ValueError("Invalid finger count")


@dataclass(frozen=True)
class FoldingProfile:
    width_mm: float = 1000.
    bed_depth_mm: float = 220.
    bed_height_mm: float = 36.
    finger_depth_mm: float = 45.
    finger_height_mm: float = 65.
    finger_top_setback_mm: float = 25.
    beam_depth_mm: float = 95.
    beam_height_mm: float = 60.
    clamp_opening_mm: float = 40.
    leaf_depth_mm: float = 125.
    leaf_height_mm: float = 28.
    leaf_gap_mm: float = 2.
    pivot_y_mm: float = 0.
    pivot_z_mm: float = 2.5
    frame_width_mm: float = 35.
    frame_height_mm: float = 170.
    max_angle_deg: float = 135.
    nose_radius_mm: float = 1.
    min_grip_mm: float = 10.
    min_flange_mm: float = 8.
    end_overhang_mm: float = 3.
    max_thickness_mm: float = 1.5
    stock: tuple = (FingerStock(10., 4), FingerStock(20., 4), FingerStock(25., 4),
                    FingerStock(50., 4), FingerStock(100., 4), FingerStock(200., 1))

    visual_model: str = "generic"
    geometry_estimated: bool = False

    def __post_init__(self):
        if self.visual_model not in ("generic","native_reference","xws070","section_v2") or type(self.geometry_estimated) is not bool:
            raise ValueError("Invalid folding visual model")
        if self.visual_model in ("native_reference","xws070","section_v2") and not self.geometry_estimated:
            raise ValueError("Reference geometry is not measured")
        _num(self.width_mm, 20, MAX_WIDTH, "width")
        for key in ("bed_depth_mm","bed_height_mm","finger_depth_mm","finger_height_mm",
                    "beam_depth_mm","beam_height_mm","clamp_opening_mm","leaf_depth_mm",
                    "leaf_height_mm","frame_width_mm","frame_height_mm","min_grip_mm",
                    "min_flange_mm"):
            _num(getattr(self,key), .1, MAX_WIDTH, key)
        _num(self.finger_top_setback_mm, 0, self.finger_depth_mm-.001, "finger_top_setback_mm")
        _num(self.leaf_gap_mm, 0, self.leaf_depth_mm, "leaf_gap_mm")
        for key in ("pivot_y_mm", "pivot_z_mm"):
            _num(getattr(self,key), -1000., 1000., key)
        _num(self.max_angle_deg, 1., 179., "max_angle_deg")
        _num(self.nose_radius_mm, 0., 100., "nose_radius_mm")
        _num(self.end_overhang_mm, 0., 100., "end_overhang_mm")
        _num(self.max_thickness_mm, .05, 100., "max_thickness_mm")
        if (not isinstance(self.stock,tuple) or not self.stock or
                not all(isinstance(s,FingerStock) for s in self.stock) or
                sum(s.count for s in self.stock)>MAX_STOCK or
                len({s.length_mm for s in self.stock})!=len(self.stock) or
                any(s.length_mm>self.width_mm for s in self.stock)):
            raise ValueError("Invalid segmented finger inventory")

    def record(self):
        return {"kind":KIND, "version":1, "geometry":dict(asdict(self),stock=[asdict(s) for s in self.stock])}

    @classmethod
    def from_record(cls, data):
        if (not isinstance(data,dict) or set(data)!={"kind","version","geometry"}
                or data["kind"]!=KIND or type(data["version"]) is not int or data["version"]!=1):
            raise ValueError("Invalid folding machine profile")
        row=data["geometry"]
        if isinstance(row,dict) and "capacity_material" in row:
            # Legacy profiles included a material name. Never use or re-save it.
            row=dict(row)
            row.pop("capacity_material")
        new={"visual_model","geometry_estimated"}
        expected={f.name for f in fields(cls)}
        if not isinstance(row,dict) or not expected-new<=set(row)<=expected:
            raise ValueError("Invalid folding profile geometry")
        stock=row["stock"]
        if not isinstance(stock,(list,tuple)) or len(stock)>MAX_STOCK:
            raise ValueError("Invalid segmented finger inventory")
        try:
            result=cls(**dict(row,stock=tuple(FingerStock(**item) for item in stock)))
            if result.visual_model=="native_reference":
                from .models.reference import profile
                native=profile()
                fixed=("width_mm","bed_depth_mm","bed_height_mm","finger_depth_mm",
                       "finger_height_mm","finger_top_setback_mm","beam_depth_mm",
                       "beam_height_mm","leaf_depth_mm","leaf_height_mm","leaf_gap_mm",
                       "frame_width_mm","frame_height_mm")
                if any(abs(getattr(result,k)-getattr(native,k))>1e-6 for k in fixed):
                    raise ValueError("Reference profile geometry must match bundled CAD")
            return result
        except (TypeError,KeyError,OverflowError) as exc:
            raise ValueError("Invalid folding machine profile") from exc


def is_folding_record(data):
    return isinstance(data,dict) and data.get("kind")==KIND
