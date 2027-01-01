"""Conservative separation for a rigid sheet and unchanging CAD obstacles.

Prepare native geometry once on the owner thread. All tests below preparation
operate on detached numbers. A failed proof is always a request for OCC.
"""
from dataclasses import dataclass
from itertools import product
from math import hypot, isfinite

from .trajectory_sampling import separation, transformed_bounds


def _dot(a,b):
    return a[0]*b[0]+a[1]*b[1]+a[2]*b[2]


def _bounds(item):
    b = item.BoundBox
    box = (b.XMin,b.YMin,b.ZMin,b.XMax,b.YMax,b.ZMax)
    if not all(map(isfinite,box)) or any(box[i]>box[i+3] for i in range(3)):
        raise ValueError("Invalid CAD bounds")
    return box


def _corners(box):
    return tuple(product(*zip(box[:3],box[3:])))


@dataclass(frozen=True)
class Envelope:
    box: tuple
    points: tuple
    axes: tuple
    error: float
    children: tuple = ()


def prepare(shape, *, split=True):
    """Bound plane faces by their edges, curved faces by full CAD boxes."""
    try:
        import Part
        box = _bounds(shape)
        tol = float(shape.getTolerance(1))
        if not isfinite(tol) or tol<0:
            return None
        error = max(1e-4,4*tol)+1e-11*max(map(abs,box))
        # Decompose only plain compounds of solids. Stray faces, wires or
        # nested unknown objects must never disappear behind a solids list.
        if split and shape.ShapeType=="Compound":
            items = shape.childShapes()
            if 1<=len(items)<=64 and all(s.ShapeType=="Solid" for s in items) and shape.isValid():
                children = tuple(prepare(s,split=False) for s in items)
                if all(children):
                    return _tree(children)
        if shape.ShapeType!="Solid" or not shape.isClosed() or not shape.isValid():
            return None
        faces = shape.Faces
        if not 1<=len(faces)<=384:
            return None
        points = {tuple(v.Point) for v in shape.Vertexes}
        axes = set()
        for face in faces:
            surface = face.Surface
            if isinstance(surface,Part.Plane):
                axis = tuple(surface.Axis)
                if abs(hypot(*axis)-1.)<1e-10:
                    axes.add(axis)
                for edge in face.Edges:
                    if not isinstance(edge.Curve,Part.Line):
                        points.update(_corners(_bounds(edge)))
            else:
                points.update(_corners(_bounds(face)))
        if not points or len(points)>2048 or not all(isfinite(x) for p in points for x in p):
            return None
        return Envelope(box,tuple(points),tuple(sorted(axes))[:48],error)
    except (AttributeError,ImportError,RuntimeError,ValueError,TypeError,OverflowError):
        return None


def _tree(items):
    if len(items)==1:
        return items[0]
    box = tuple((min if i<3 else max)(s.box[i] for s in items) for i in range(6))
    k = max(range(3),key=lambda j:box[j+3]-box[j])
    rows = sorted(items,key=lambda s:s.box[k]+s.box[k+3])
    mid = len(rows)//2
    return Envelope(box,(),(),max(s.error for s in rows),(_tree(rows[:mid]),_tree(rows[mid:])))


def _gap(a,b,axis):
    x,y,z = axis
    pa = [x*u+y*v+z*w for u,v,w in a]
    pb = [x*u+y*v+z*w for u,v,w in b]
    return max(min(pa)-max(pb),min(pb)-max(pa))


def lower_bound(source,tool,tf,goal=0.):
    """Prove separation on any axis. Project the whole solid, including holes.

    The output is a lower bound, never a measured distance for display.
    Early exit as soon as the requested bound has been proved.
    """
    if source is None or tool is None:
        return 0.
    box = transformed_bounds(source.box,tf)
    margin = source.error+tool.error+1e-11*max(map(abs,box))
    bound = max(0.,separation(box,tool.box)-margin)
    if bound>goal:
        return bound
    if tool.children:
        return min(lower_bound(source,s,tf,goal) for s in tool.children)
    if source.children:
        return min(lower_bound(s,tool,tf,goal) for s in source.children)
    # Testing the transformed local axes first also covers an oriented box.
    moved = tuple(tuple(_dot(r,p)+t for r,t in zip(tf.rotation,tf.translation)) for p in source.points)
    axes = tuple(zip(*tf.rotation))+tool.axes+tuple(tuple(_dot(r,n) for r in tf.rotation) for n in source.axes)
    for axis in dict.fromkeys(axes):
        length = hypot(*axis)
        if not 0.999999<length<1.000001:
            continue
        gap = _gap(moved,tool.points,axis)/length-margin
        if isfinite(gap):
            bound = max(bound,gap)
        if bound>goal:
            break
    return bound


class RigidPairs:
    """Short-lived immutable envelopes and exact relative-pose queries."""
    def __init__(self):
        self.items = {}
        self.memo = {}
        self.tested = self.skipped = self.hits = 0

    def envelope(self,shape):
        key = id(shape)
        if key not in self.items:
            self.items[key] = (shape,prepare(shape))
        return self.items[key][1]

    def excludes(self,source,tool,tf,goal=0.):
        self.tested += 1
        key = id(source),id(tool),tf.rotation,tf.translation,goal
        if key in self.memo:
            self.hits += 1
            result = self.memo[key]
        else:
            result = lower_bound(self.envelope(source),self.envelope(tool),tf,goal)>goal
            if len(self.memo)<4096:
                self.memo[key] = result
        self.skipped += int(result)
        return result
