"""PDF-only appearance options; no mutation of the live machine or collision results."""
from dataclasses import dataclass, field
from math import isfinite
from .pdf_appearance import DEFAULT_TEXT, DEFAULT_ACCENT, FONT_FAMILIES, valid_ink

LAYERS = ("part", "punch", "die", "frame", "clamps", "gauge", "collision")
DEFAULT_TRANSPARENCY = dict(part=0, punch=0, die=0, frame=65, clamps=0, gauge=0, collision=30)
DEFAULT_VISIBLE = dict.fromkeys(LAYERS, True)
DEFAULT_VISIBLE["collision"] = False
SECTIONS = ("flat_pattern", "reference", "cards")
CONTENT = SECTIONS + ("tool_details", "segment_text", "tool_layout", "folded_edge_length",
           "before", "after", "part_inset", "bend_axis", "gauge_text")
DEFAULT_CONTENT = dict.fromkeys(CONTENT, True)


@dataclass(frozen=True)
class PdfOptions:
    visible: dict = field(default_factory=lambda: DEFAULT_VISIBLE.copy())
    transparency: dict = field(default_factory=lambda: DEFAULT_TRANSPARENCY.copy())
    content: dict = field(default_factory=lambda: DEFAULT_CONTENT.copy())
    positions_per_page: int = 4
    large_first: bool = False
    punch_segments: bool = True
    die_segments: bool = True
    fit_machine: bool = False
    landscape: bool = False
    group_collisions: bool = True
    right_view: str = "3d"
    text_scale: int = 100
    font_family: str = "sans-serif"
    text_color: str = DEFAULT_TEXT
    accent_color: str = DEFAULT_ACCENT
    monochrome: bool = False

    def __post_init__(self):
        for mapping, keys, predicate in (
            (self.visible, LAYERS, lambda v: type(v) is bool),
            (self.transparency, LAYERS, lambda v: type(v) is int and 0 <= v <= 100),
            (self.content, CONTENT, lambda v: type(v) is bool),
        ):
            if set(mapping) != set(keys) or not all(predicate(v) for v in mapping.values()):
                raise ValueError("Invalid PDF display settings")
        if type(self.positions_per_page) is not int or not 1 <= self.positions_per_page <= 10:
            raise ValueError("Invalid operations per page")
        if type(self.text_scale) is not int or not 85 <= self.text_scale <= 140:
            raise ValueError("Invalid PDF text scale")
        if self.font_family not in FONT_FAMILIES or not valid_ink(self.text_color) or not valid_ink(self.accent_color):
            raise ValueError("Invalid PDF typography or print colour")
        if self.right_view not in ("3d", "section"):
            raise ValueError("Invalid PDF right image mode")
        for key in ("large_first", "punch_segments", "die_segments", "fit_machine", "landscape", "group_collisions", "monochrome"):
            if type(getattr(self, key)) is not bool:
                raise ValueError("Invalid PDF layout flag")

    @classmethod
    def from_saved(cls, data):
        """Preserve the previous overview dependencies when opening v2 settings."""
        if not isinstance(data, dict) or not isinstance(data.get("content"), dict):
            raise ValueError("Invalid saved PDF settings")
        content = data["content"].copy()
        old_table = content.pop("schedule", False)
        overview = content.pop("overview", False)
        if "cards" not in content and "reference" not in content:
            content["flat_pattern"] = overview and content["flat_pattern"]
            content.update(cards=True, reference=overview and old_table)
        content["gauge_text"] = True  # Legacy preference no longer hides the stop distance.
        # The old switch controlled a different measurement (shortest pitch).
        content.pop("calculated_flange", None)
        content.setdefault("folded_edge_length", DEFAULT_CONTENT["folded_edge_length"])
        content.setdefault("tool_layout", DEFAULT_CONTENT["tool_layout"])
        data=dict(data,content=content)
        defaults=cls()
        for key,valid in (
            ("text_scale",lambda v:type(v) is int and 85<=v<=140),
            ("font_family",lambda v:v in FONT_FAMILIES),
            ("text_color",valid_ink),("accent_color",valid_ink),
            ("monochrome",lambda v:type(v) is bool),
        ):
            if key in data and not valid(data[key]):
                data[key]=getattr(defaults,key)
        options = cls(**data)
        if (old_table or overview) and not options.has_content():
            # A saved table-only preset should still produce a useful document.
            content["reference"] = True
        return options

    def has_content(self):
        return (self.shows("collision") or
                any(self.includes(k) for k in ("flat_pattern", "reference", "cards")))

    def shows(self, layer):
        return self.visible[layer] and self.transparency[layer] < 100

    def alpha(self, layer):
        return round(255 * (100 - self.transparency[layer]) / 100)

    def includes(self, key):
        return True if key == "gauge_text" else self.content[key]


def face_layer(face):
    prefix = face.kind.split("_", 1)[0]
    return prefix if prefix in LAYERS else "part"


def visible_faces(faces, options):
    return tuple(face for face in faces if options.shows(face_layer(face)))


def current_collision_evidence(workspace):
    """Fresh, content-verified evidence; an empty hit list is not proof alone."""
    if workspace.session is None or getattr(workspace, "_mesh_collision_identity", None) is None:
        return False
    current = getattr(workspace, "_current_mesh_evidence", None)
    return bool(current(content=True) if current is not None else
                workspace._mesh_collision_identity == workspace._mesh_preview_identity())


def current_collision_hits(workspace):
    """Only evidence from the unchanged current setup; never reuse stale hits."""
    if not current_collision_evidence(workspace):
        return ()
    return tuple(getattr(workspace, "_mesh_collision_hits", ()))


def sampled_operations_clear(workspace, selected_ids):
    """No findings is distinct from a complete, verified sampled-clear check."""
    ids = tuple(selected_ids)
    if not ids or not current_collision_evidence(workspace):
        return False
    checks = getattr(workspace, "_operation_checks", {})
    if any(h.get("operation") in ids for h in getattr(workspace, "_mesh_collision_hits", ())):
        return False
    return all(isinstance(checks.get(op), (tuple, list)) and checks[op]
               and checks[op][0] == "clear" for op in ids)


def collision_box_faces(bounds):
    """Reported overlap AABB in machine XYZ -> preview (-Y, X, Z). Not exact overlap."""
    from freecad.bendseq.core.kinematics2d.preview_mesh_3d import PreviewFace3D
    if not bounds:
        return ()
    try:
        lo = tuple(float(bounds[k+"min"]) for k in "xyz")
        hi = tuple(float(bounds[k+"max"]) for k in "xyz")
    except (KeyError, TypeError, ValueError):
        return ()
    if not all(isfinite(v) for v in (*lo, *hi)) or any(a > b for a,b in zip(lo,hi)):
        return ()
    v = [(-y,x,z) for x in (lo[0],hi[0]) for y in (lo[1],hi[1]) for z in (lo[2],hi[2])]
    return tuple(PreviewFace3D(tuple(v[i] for i in ids), "collision", "overlap_aabb")
                 for ids in ((0,1,3,2),(4,6,7,5),(0,4,5,1),(2,3,7,6),(0,2,6,4),(1,5,7,3)))
