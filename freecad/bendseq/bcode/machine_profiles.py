"""Offline coordinates. No controller transport, motion or machine parameters."""
from .validator import require, AXES, number, label


def metadata(data, ids):
    require(isinstance(data, dict) and set(data) <= {"machine","material","axes"}
            and all(label(data.get(k,"")) for k in ("material","machine")), "MACHINE")
    rows = data.get("axes", {})
    require(isinstance(rows, dict) and set(rows) <= set(ids), "BEND · axes")
    for op, axes in rows.items():
        require(isinstance(axes, dict) and all(k in AXES and number(v) for k,v in axes.items()), op)
        if set(axes) & {"X","R","Z1","Z2"}:
            require({"X","R"} <= set(axes) and axes["X"] >= 0 and
                    ("Z2" not in axes or "Z1" in axes and axes["Z1"] < axes["Z2"]),
                    op+" · X / R / Z1 / Z2")
    return data


def gauge_axes(panel, index):
    op = panel.session.controller.operation_at(index).operation_id
    return getattr(panel, "_program_meta", {}).get("axes", {}).get(op, {})
