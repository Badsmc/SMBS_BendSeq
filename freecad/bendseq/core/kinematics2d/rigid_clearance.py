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


def _real_rigid(transform):
    """Require finite proper, near-orthonormal transforms before a proof.

    A general affine matrix could be accepted by OCC with different topology
    handling. Such a matrix must never enter this rigid proof path. The
    tolerance here is tighter than the native geometry path.
    """
    from .panel_kinematics import RigidTransform
    from .workpiece_placement_3d import PlacementTransform3D
    if type(transform) not in (RigidTransform,PlacementTransform3D):
        return False
    r,t = transform.rotation,transform.translation
    if len(r)!=3 or len(t)!=3 or any(len(row)!=3 for row in r):
        return False
    if not all(isfinite(x) for row in (*r,t) for x in row):
        return False
    # Avoid cancellation if two sequential OCC placements each travel
    # unrealistically far in opposite directions, even if they compose near
    # zero. These inputs are outside the machine-scale proof domain.
    if max(map(abs,t))>1e7:
        return False
    if any(abs(_dot(r[i],r[j])-(1. if i==j else 0.))>1e-12
           for i in range(3) for j in range(3)):
        return False
    determinant = _dot(r[0],(r[1][1]*r[2][2]-r[1][2]*r[2][1],
                            r[1][2]*r[2][0]-r[1][0]*r[2][2],
                            r[1][0]*r[2][1]-r[1][1]*r[2][0]))
    return abs(determinant-1.)<=1e-12


class FormingPanelProofs:
    """Only exclude rigid *panel* volume overlaps at a sampled forming pose.

    The source is the very prism used to build the observer's machine solid,
    and the tool is the native loaded CAD before its pure ram translation.
    A projection proves separation of the full solids, not merely their
    surfaces. Never use a formed bend zone, a mesh, or a distance estimate.
    The exact CAD evaluator remains the fallback for every inconclusive pair.
    """
    def __init__(self):
        self.pairs = RigidPairs()
        self.self_pairs = RigidPairs()
        self.pose = None
        self.transforms = {}

    def at(self,state,placement,component,prisms):
        from .panel_kinematics import RigidTransform
        source = prisms.get(component)
        # Bends are deforming bodies, not rigid source panels.
        if source is None or component in state.bends:
            return None,None
        tf = state.transforms.get(component)
        composed = self.transforms.get(component)
        if composed is None:
            if not _real_rigid(tf) or not _real_rigid(placement):
                return None,None
            composed = tf.then(RigidTransform(placement.rotation,placement.translation))
            if not _real_rigid(composed):
                return None,None
            self.transforms[component] = composed
        return source,composed

    def reset_pose(self,state,placement):
        # The FoldState is mutable. Its exact panel transforms plus the exact
        # placement identify its pose; do not cache its identity alone.
        pose = tuple(state.transforms.items()),placement
        if pose!=self.pose:
            self.pose = pose
            self.transforms.clear()

    def excludes(self,state,placement,component,prisms,kind,tool,ram_z):
        from .panel_kinematics import RigidTransform
        try:
            self.reset_pose(state,placement)
            source,tf = self.at(state,placement,component,prisms)
            if source is None or kind not in ("punch","die","clamps"):
                return False
            from .native_tool_loader import LoadedTool
            if type(tool) is not LoadedTool:
                return False
            if kind in ("punch","clamps"):
                if tool.kind!="PUNCH" or not all(isfinite(z) and abs(z)<=1e7 for z in (ram_z,tool.ram_z_mm)):
                    return False
                x,y,z = tf.translation
                # Identical relative translation to set_punch_ram_z; keep the
                # immutable base tool's envelope instead of rebuilding it.
                tf = RigidTransform(tf.rotation,(x,y,z-(ram_z-tool.ram_z_mm)))
            elif tool.kind!="DIE":
                return False
            return self.pairs.excludes(source,tool.machine_shape,tf,1e-7)
        except (AttributeError,ImportError,RuntimeError,ValueError,TypeError,OverflowError,KeyError):
            return False

    def excludes_self(self,state,placement,left,right,prisms):
        """Strict separation of two immutable source panels only.

        Both panels receive the identical later machine placement, so their
        relative coordinate transform is sufficient for a volume proof.
        Validate both transforms and the common machine placement.
        """
        from .panel_kinematics import RigidTransform
        from .workpiece_placement_3d import PlacementTransform3D
        try:
            if left in state.bends or right in state.bends or left==right:
                return False
            a,b = prisms.get(left),prisms.get(right)
            tf_a,tf_b = state.transforms.get(left),state.transforms.get(right)
            if (a is None or b is None or not _real_rigid(tf_a) or
                    not _real_rigid(tf_b) or not _real_rigid(placement)):
                return False
            inverse = PlacementTransform3D(tf_b.rotation,tf_b.translation).inverse()
            relative = tf_a.then(RigidTransform(inverse.rotation,inverse.translation))
            if not _real_rigid(relative):
                return False
            return self.self_pairs.excludes(a,b,relative,1e-7)
        except (AttributeError,ImportError,RuntimeError,ValueError,TypeError,OverflowError,KeyError):
            return False
