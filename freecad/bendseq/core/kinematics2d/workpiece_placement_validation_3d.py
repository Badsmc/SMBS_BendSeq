"""C1 — validate 3D placement against authoritative FoldState.

Pure Python. Placement checks certify mathematical coordinate consistency only;
NOT tooling support, accessibility, sheet-solid intersections or collisions.
"""
from __future__ import annotations
import math
from .workpiece_placement_3d import _mat_det


class PlacementValidationError(ValueError):
    pass


def validate_rigid_3d(pose, tol=1e-7):
    if not math.isfinite(tol) or tol <= 0:
        raise PlacementValidationError("Tolerance must be positive finite")
    R, t = pose.rotation, pose.translation
    if len(R) != 3 or any(len(row) != 3 for row in R) or len(t) != 3:
        raise PlacementValidationError("Expected 3x3 rotation and XYZ translation")
    if not all(math.isfinite(v) for row in R for v in row) or not all(math.isfinite(v) for v in t):
        raise PlacementValidationError("Non-finite pose")
    if abs(_mat_det(R) - 1.0) > tol:
        raise PlacementValidationError("Improper rotation: determinant != +1")
    for i in range(3):
        for j in range(3):
            dot = sum(R[i][k]*R[j][k] for k in range(3))
            if abs(dot - (1.0 if i == j else 0.0)) > tol:
                raise PlacementValidationError("Rotation is not orthogonal")


def compare_native_placement_matrices(
    preview_pose, native_pose, *,
    translation_tolerance_mm=1e-5,
    rotation_tolerance=1e-8,
):
    """Compare *machine* placements, never camera-relative 2D coordinates.

    This is a mathematical consistency check, not evidence of clearance.
    The native pose must carry its real 3x3 rotation and XYZ translation.
    Missing, malformed or nonfinite numbers return UNVERIFIED, never MATCH.
    """
    if translation_tolerance_mm <= 0 or rotation_tolerance <= 0:
        raise ValueError("positive finite tolerances required")
    if not (math.isfinite(translation_tolerance_mm)
            and math.isfinite(rotation_tolerance)):
        raise ValueError("finite tolerances required")
    try:
        expected_R = preview_pose.rotation
        expected_t = preview_pose.translation
        actual_R = native_pose["rotation"]
        actual_t = native_pose["translation"]
        if (len(expected_R) != 3 or len(actual_R) != 3
                or any(len(row) != 3 for row in expected_R)
                or any(len(row) != 3 for row in actual_R)
                or len(expected_t) != 3 or len(actual_t) != 3):
            raise ValueError("invalid matrix dimensions")
        rotation_values = [
            (float(expected_R[i][j]), float(actual_R[i][j]))
            for i in range(3) for j in range(3)
        ]
        translation_values = [
            (float(expected_t[i]), float(actual_t[i]))
            for i in range(3)
        ]
        # max() must never see a NaN: max(finite, nan) may return finite
        # depending on operand order, yielding a false numeric verdict.
        all_values = [value for pair in (
            rotation_values + translation_values
        ) for value in pair]
        if not all(math.isfinite(value) for value in all_values):
            raise ValueError("nonfinite values")
        r_delta = max(abs(a - b) for a, b in rotation_values)
        t_delta = max(abs(a - b) for a, b in translation_values)
    except (TypeError, ValueError, KeyError, IndexError, AttributeError) as exc:
        return {"status": "UNVERIFIED", "reason": str(exc)}
    return {
        "status": ("MATCH" if r_delta <= rotation_tolerance
                   and t_delta <= translation_tolerance_mm
                   else "POSE_MISMATCH"),
        "max_rotation_delta": r_delta,
        "max_translation_delta_mm": t_delta,
    }
