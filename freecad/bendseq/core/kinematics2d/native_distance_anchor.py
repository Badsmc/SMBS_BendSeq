"""Conservative lower clearance bound from a prior native measured distance.

For rigid source solids only. The Euclidean separation of two compact sets
can shrink by at most the sum of their maximum point displacements. Use
this bound only to prove a candidate cannot improve an existing exact
positive minimum and cannot intersect. Never synthesize a witness.
"""
from dataclasses import dataclass
from math import hypot,isfinite
from .rigid_clearance import _bounds,_real_rigid
from .panel_kinematics import RigidTransform

@dataclass(frozen=True)
class Pose:
    source: object
    tool: object
    transform: RigidTransform
    height: float
    coordinates: tuple
    margin: float
    source_identity: tuple
    tool_identity: tuple

def _identity(s):
    return id(s),s.hashCode(),s.Orientation

def displacement(a,b):
    # For any source point x in the original bounding box,
    # |delta_i| <= sum_j |deltaR_ij| max(|x_j|)+|deltaT_i|.
    delta=tuple(sum(abs(a.transform.rotation[i][j]-b.transform.rotation[i][j])*a.coordinates[j]
                    for j in range(3))+abs(a.transform.translation[i]-b.transform.translation[i])
                for i in range(3))
    return hypot(*delta)+abs(a.height-b.height)+a.margin+b.margin

class DistanceAnchors:
    def __init__(self):
        self.rows={}
        self.sources={}
        self.calls=self.hits=0

    def _source(self,shape):
        key=id(shape)
        old=self.sources.get(key)
        if old is not None and old[0] is shape:return old[1:]
        if shape.ShapeType!="Solid" or not shape.isClosed() or not shape.isValid():
            raise ValueError("Invalid source solid")
        box=_bounds(shape)
        coords=tuple(max(abs(box[i]),abs(box[i+3])) for i in range(3))
        tol=float(shape.getTolerance(1))
        if not isfinite(tol) or not 0<=tol<=1.:raise ValueError("Invalid source tolerance")
        value=(coords,max(1e-4,4*tol),_identity(shape))
        if len(self.sources)<128:self.sources[key]=(shape,*value)
        return value

    def pose(self,state,placement,name,kind,prisms,zones,active,fixed,ram,height):
        try:
            if not _real_rigid(placement):return None
            if name.startswith("bend_zone:"):
                bid=name.split(":",1)[1]
                if bid==active or active not in state.bends or bid not in state.bends:return None
                bend=state.bends[bid]
                local=zones.get((bend.bend_zone,bend.bend_id,bool(bend.moving_left),
                                  float(state.angles[bid]),RigidTransform(),64))
                if local is None:return None
                source=local.shape
                tf=state.transforms[bend.fixed_panel]
            else:
                source=prisms.get(name)
                tf=state.transforms.get(name)
                if source is None:return None
            if not _real_rigid(tf):return None
            combined=tf.then(RigidTransform(placement.rotation,placement.translation))
            if not _real_rigid(combined):return None
            obstacle=ram if kind=="ram" else fixed.get(kind)
            dz=float(height) if kind=="ram" else 0.
            if obstacle is None or not isfinite(dz) or abs(dz)>1e7:return None
            coords,source_margin,sid=self._source(source)
            if _identity(source)!=sid:return None
            _,_,oid=self._source(obstacle)
            if _identity(obstacle)!=oid:return None
            tol=float(obstacle.getTolerance(1))
            if not isfinite(tol) or not 0<=tol<=1.:return None
            # Rigidly translating the obstacle is a proven motion; account
            # for absolute input scale and two sequential CAD transforms.
            scale=max(1.,*coords,*map(abs,tf.translation),*map(abs,placement.translation),abs(dz))
            margin=source_margin+max(1e-4,4*tol)+1e-9*scale
            return Pose(source,obstacle,combined,dz,coords,margin,sid,_identity(obstacle))
        except (ValueError,TypeError,RuntimeError,AttributeError,OverflowError,KeyError):
            return None

    def excludes(self,key,pose,goal):
        self.calls+=1
        if pose is None or not isfinite(goal) or goal<=0:return False
        for prior,gap in self.rows.get(key,()):
            if (prior.source is pose.source and prior.tool is pose.tool and
                    prior.source_identity==pose.source_identity and prior.tool_identity==pose.tool_identity and
                    gap-displacement(prior,pose)>goal):
                self.hits+=1
                return True
        return False

    def remember(self,key,pose,row):
        if pose is None or row is None or row.common is not None or not isfinite(row.gap) or row.gap<=0:return
        entries=self.rows.get(key,[])
        # Latest exact anchor and farthest exact clearance. Never replace
        # an exact measurement with the derived bound from a skipped sample.
        best=max(entries+[(pose,row.gap)],key=lambda x:x[1])
        if len(self.rows)<512 or key in self.rows:self.rows[key]=[(pose,row.gap),best]
