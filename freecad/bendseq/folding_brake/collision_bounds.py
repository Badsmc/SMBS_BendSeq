"""Conservative folding-only bounding hierarchy for native solid components.

Use exact CAD face bounds, not tessellated surfaces: curved faces and
containment must not disappear behind an approximate triangle mesh. This
broad phase can only prove separation; every ambiguous pair goes to OCC.
No CNC caches, configuration, or code are modified.
"""
from dataclasses import dataclass
from math import isfinite


def bounds(box):
    try:
        values=(float(box.XMin),float(box.YMin),float(box.ZMin),
                float(box.XMax),float(box.YMax),float(box.ZMax))
        if all(isfinite(x) for x in values) and all(values[i]<=values[i+3] for i in range(3)):
            return values
    except (AttributeError,TypeError,ValueError,RuntimeError):
        pass
    return None


def separated(a,b,epsilon):
    return any(a[i+3]+epsilon<b[i] or b[i+3]+epsilon<a[i] for i in range(3))


def contains(a,b,epsilon):
    return all(a[i]-epsilon<=b[i] and a[i+3]+epsilon>=b[i+3] for i in range(3))


@dataclass(frozen=True)
class Node:
    box: tuple
    children: tuple = ()
    leaves: tuple = ()


def tree(boxes):
    box=tuple(min(b[i] for b in boxes) if i<3 else max(b[i] for b in boxes)
              for i in range(6))
    if len(boxes)<=4:return Node(box,leaves=tuple(boxes))
    axis=max(range(3),key=lambda i:box[i+3]-box[i])
    rows=sorted(boxes,key=lambda b:b[axis]+b[axis+3])
    half=len(rows)//2
    return Node(box,children=(tree(rows[:half]),tree(rows[half:])))


def face_tree(shape):
    """Only one valid connected solid can use a non-enclosure proof."""
    try:
        if len(shape.Solids)!=1:return None
        faces=shape.Faces
        # Bound work/memory for unusually detailed imported tooling.
        if not 1<=len(faces)<=512:return None
        boxes=tuple(bounds(face.BoundBox) for face in faces)
        if any(b is None for b in boxes):return None
        return tree(boxes)
    except (AttributeError,TypeError,ValueError,RuntimeError):
        return None


def possible_boundary(a,b,epsilon):
    if separated(a.box,b.box,epsilon):return False
    if a.children:
        return any(possible_boundary(c,b,epsilon) for c in a.children)
    if b.children:
        return any(possible_boundary(a,c,epsilon) for c in b.children)
    return any(not separated(x,y,epsilon) for x in a.leaves for y in b.leaves)


def proven_separate(a,b,ta,tb,epsilon):
    # Disjoint boundaries alone are insufficient: one solid can enclose
    # another. Require a strict non-containment witness in both directions.
    return (a is not None and b is not None and ta is not None and tb is not None
            and not contains(a,b,epsilon) and not contains(b,a,epsilon)
            and not possible_boundary(ta,tb,epsilon))



_IDENTITY=((1.,0.,0.),(0.,1.,0.),(0.,0.,1.))


def dot(a,b):
    return sum(x*y for x,y in zip(a,b))


@dataclass(frozen=True)
class OrientedBox:
    center: tuple
    axes: tuple
    half: tuple


def oriented(box,rotation=_IDENTITY,translation=(0.,0.,0.)):
    """Contain the complete native local BRep under a rigid transform."""
    if box is None:return None
    axes=tuple(tuple(rotation[j][i] for j in range(3)) for i in range(3))
    if (not all(isfinite(x) for a in axes for x in a) or
            not all(isfinite(x) for x in translation) or
            any(abs(dot(a,b)-(1. if i==j else 0.))>1e-9
                for i,a in enumerate(axes) for j,b in enumerate(axes))):
        return None
    local=tuple((box[i]+box[i+3])*.5 for i in range(3))
    center=tuple(dot(row,local)+t for row,t in zip(rotation,translation))
    half=tuple((box[i+3]-box[i])*.5 for i in range(3))
    return OrientedBox(center,axes,half)


def projection(box,axis):
    mid=dot(box.center,axis)
    extent=sum(abs(dot(a,axis))*h for a,h in zip(box.axes,box.half))
    return mid-extent,mid+extent


def slab_proof(a,b,*,frame_contact=False):
    """Separating axes and conservative overlap-volume upper bounds.

    The intersection lies within the product of its projected interval
    overlaps along ANY orthonormal frame. Inflate both complete boxes for
    floating-point error; decline marginal and all unknown proofs.
    Frame contact still needs exact distance unless strictly separated.
    """
    if a is None or b is None:return False
    margin=1e-7+max(abs(x) for x in (*a.center,*b.center,*a.half,*b.half))*1e-12
    for axes in (a.axes,b.axes):
        volume=1.
        for axis in axes:
            lo,hi=projection(a,axis)
            other_lo,other_hi=projection(b,axis)
            width=min(hi,other_hi)-max(lo,other_lo)
            if width < -(1e-4 if frame_contact else 1e-7)-2*margin:
                return True
            volume*=max(0.,width+2*margin)
        if not frame_contact and volume < 1e-4:return True
    return False
