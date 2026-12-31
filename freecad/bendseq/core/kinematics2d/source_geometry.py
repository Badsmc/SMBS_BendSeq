"""One owner-thread source generation per part. No poses or check results."""
from collections import OrderedDict
from threading import get_ident


class SourceGeometry:
    def __init__(self, build, faces, key):
        self.build = build
        self.faces = faces  # Keep identities alive until this generation retires.
        self.key = key
        self.prisms = {}
        self.mesh = None
        self.machines = OrderedDict()

    def neutral_machine(self, key, build):
        """Keep private templates. Even stationary shapes can be mutated by viewers."""
        if key not in self.machines:
            shapes = build()
            if len(shapes) > 128:
                return shapes
            self.machines[key] = shapes
            while len(self.machines) > 8:
                self.machines.popitem(last=False)
        self.machines.move_to_end(key)
        return tuple((name, shape.copy()) for name, shape in self.machines[key])


def face_revision(faces):
    return tuple((id(face), face.hashCode() if hasattr(face, "hashCode") else None,
                  getattr(face, "Orientation", None)) for face in faces)


def source_geometry(session, thickness):
    build = getattr(session, "panel_build", None)
    faces = tuple(getattr(build, "panel_faces", ()) or ())
    panels = tuple(getattr(build, "panels", ()) or ())
    key = (get_ident(), thickness, tuple(panel.panel_id for panel in panels),
           face_revision(faces))
    old = getattr(session, "_bendseq_sources", None)
    if isinstance(old, SourceGeometry) and old.build is build and old.key == key:
        return old
    source = SourceGeometry(build, faces, key)
    if hasattr(session, "__dict__"):
        vars(session)["_bendseq_sources"] = source
    return source
