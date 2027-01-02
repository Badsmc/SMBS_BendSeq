"""Exact nearest-face distance for rigid transfer intervals.

Only use an exact native distance to a subset of a valid solid's faces after
the full Common intersection is empty (or full AABBs are disjoint), and
when the already-retained nearest witness is zero. Every omitted native
face must have a proven greater distance lower bound. On ambiguity or
unsupported geometry call the original complete native shape.
"""
from math import isfinite
from .trajectory_sampling import separation


def _box(shape):
    b=shape.BoundBox
    box=(b.XMin,b.YMin,b.ZMin,b.XMax,b.YMax,b.ZMax)
    if not all(map(isfinite,box)) or any(box[i]>box[i+3] for i in range(3)):
        raise ValueError("Invalid native distance bounds")
    if max(map(abs,box))>1e7:
        raise ValueError("Outside machine scale")
    return box


class NativeDistanceIndex:
    """Short-lived index per immutable rigid route, bounded by tool count."""
    def __init__(self):
        self.faces={}
        self.sources={}
        self.queries=self.full=0
        self.face_queries=self.face_saved=self.face_fallback=0

    def valid_source(self,source):
        if source is None:
            return False
        key=id(source)
        if key in self.sources:
            return self.sources[key][1]
        valid=False
        if len(self.sources)<64:
            try:valid=(source.ShapeType=="Solid" and source.isClosed() and source.isValid()
                       and isfinite(float(source.Volume)) and source.Volume>0)
            except (TypeError,AttributeError,RuntimeError,ValueError,OverflowError):pass
            self.sources[key]=source,valid
        return valid

    def prepare_faces(self,tool):
        key=id(tool)
        if key in self.faces:
            return self.faces[key][1]
        rows=None
        if len(self.faces)<64:
            try:
                if tool.ShapeType=="Solid" and tool.isClosed() and tool.isValid():
                    faces=tuple(tool.Faces)
                    tol=float(tool.getTolerance(1))
                    if 5<=len(faces)<=384 and isfinite(tol) and 0<=tol<=1.:
                        rows=(tuple((face,_box(face)) for face in faces),max(1e-4,4*tol))
            except (TypeError,AttributeError,RuntimeError,ValueError,OverflowError):pass
            self.faces[key]=tool,rows
        return rows

    def boundary_distance(self,part,tool,source):
        """For known-disjoint solids, query only faces that can contain the
        nearest point. Used only when a retained zero witness means no new
        measured clearance could improve it; all omitted faces must have a
        strictly larger conservative distance bound. Never infer containment
        from disjoint boundaries: caller must have checked the full Common
        volume or strictly disjoint full bounds first.
        """
        self.face_queries+=1
        data=self.prepare_faces(tool)
        if not data or not self.valid_source(source):
            return None
        try:
            import Part
            rows,margin=data
            box=_box(part)
            tol=float(part.getTolerance(1))
            if not isfinite(tol) or not 0<=tol<=1.:
                return None
            margin+=max(1e-4,4*tol)+1e-11*max(map(abs,box))
            ranked=sorted((separation(box,cbox),j) for j,(_,cbox) in enumerate(rows))
            lower=ranked[0][0]
            # Query the complete set of nearest-bound faces together. Prefer
            # fallback to near-full duplicate geometry or uncertain bounds.
            chosen=[j for value,j in ranked if value<=lower+margin]
            if len(chosen)>max(1,len(rows)//2):
                return None
            selected=set(chosen)
            omitted=min(value for value,j in ranked if j not in selected)
            targets=[rows[i][0] for i in sorted(selected)]
            subset=targets[0] if len(targets)==1 else Part.Compound(targets)
            gap,pairs,info=result=part.distToShape(subset)
            if pairs and isfinite(gap) and gap>=0 and omitted>gap+margin:
                self.face_saved+=1
                return result
            self.face_fallback+=1
        except (TypeError,AttributeError,RuntimeError,ValueError,OverflowError):
            self.face_fallback+=1
        return None

    def distance(self,part,tool,*,source=None,known_disjoint=False):
        self.queries+=1
        if known_disjoint:
            result=self.boundary_distance(part,tool,source)
            if result is not None:
                return result
        self.full+=1
        return part.distToShape(tool)
