"""Independent, portable manual folding-brake finger tools.

CAD assets are read without opening a FreeCAD document or executing its
Python objects. Imported solids are never scaled: each stock item is an
exact-length copy of the saved normalized solid. Generated tools retain the conservative sharp envelope unless the user
explicitly selects a rounded native reference nose. Neither model certifies
actual machine capacity or a measured tool.
"""
from dataclasses import dataclass, fields, replace
from functools import lru_cache
from math import isfinite
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4
from xml.etree import ElementTree
from zipfile import ZipFile, BadZipFile
import json
import os
import re

from .profile import FoldingProfile, FingerStock, MAX_STOCK, MAX_WIDTH

_KIND = "folding_finger_tool"
_MAX_BREP = 512 * 1024
_MAX_LIBRARY = 64 * 1024 * 1024
_MAX_TOOLS = 128
_MAX_FCSTD = 64 * 1024 * 1024
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}\Z")
_TOL = 1e-6


def _dimension(value, low, high, label):
    if (type(value) not in (int, float) or not isfinite(value)
            or not low <= value <= high):
        raise ValueError("Invalid manual finger " + label)
    return float(value)


@dataclass(frozen=True)
class FingerTool:
    id: str
    name: str
    stock: tuple
    nose_radius_mm: float = 1.
    finger_height_mm: float = 65.
    finger_depth_mm: float = 45.
    finger_top_setback_mm: float = 25.
    geometry_estimated: bool = True
    brep: str = None
    section: str = "legacy"

    def __post_init__(self):
        if not isinstance(self.id,str) or not _ID.fullmatch(self.id):
            raise ValueError("Invalid manual finger tool identity")
        if (not isinstance(self.name,str) or self.name.strip()!=self.name
                or not self.name or len(self.name)>120 or not self.name.isprintable()):
            raise ValueError("Invalid manual finger tool name")
        if (not isinstance(self.stock,tuple) or not self.stock
                or not all(isinstance(s,FingerStock) for s in self.stock)
                or sum(s.count for s in self.stock)>MAX_STOCK
                or len({s.length_mm for s in self.stock})!=len(self.stock)):
            raise ValueError("Invalid segmented finger inventory")
        _dimension(self.nose_radius_mm,0.,100.,"nose radius")
        _dimension(self.finger_height_mm,.1,MAX_WIDTH,"height")
        _dimension(self.finger_depth_mm,.1,MAX_WIDTH,"depth")
        _dimension(self.finger_top_setback_mm,0.,self.finger_depth_mm-.001,"top setback")
        # No tool in this catalogue is independently verified against a
        # measured machine mounting interface: preserve the warning.
        if self.geometry_estimated is not True:
            raise ValueError("Manual finger tool mounting geometry is not verified")
        if self.section not in ("legacy","reference","reference_rounded") or (self.section!="legacy" and self.brep is not None):
            raise ValueError("Invalid manual punch section")
        if self.section in ("reference","reference_rounded"):
            from .models.reference import D,H,SETBACK
            if any(abs(a-b)>_TOL for a,b in zip((self.finger_depth_mm,self.finger_height_mm,self.finger_top_setback_mm),(D,H,SETBACK))):
                raise ValueError("Reference punch mounting dimensions are fixed")
        if self.brep is not None:
            if (not isinstance(self.brep,str) or not self.brep.isascii()
                    or not 0<len(self.brep)<=_MAX_BREP or len(self.stock)!=1
                    or "CASCADE Topology" not in self.brep):
                raise ValueError("Invalid imported manual finger solid")

    def record(self):
        row=dict(kind=_KIND,version=1,id=self.id,name=self.name,
                    stock=[dict(length_mm=s.length_mm,count=s.count) for s in self.stock],
                    nose_radius_mm=self.nose_radius_mm,finger_height_mm=self.finger_height_mm,
                    finger_depth_mm=self.finger_depth_mm,
                    finger_top_setback_mm=self.finger_top_setback_mm,
                    geometry_estimated=self.geometry_estimated,brep=self.brep)
        if self.section!="legacy":row["section"]=self.section
        return row

    @classmethod
    def from_record(cls,data):
        expected={f.name for f in fields(cls)}
        if (not isinstance(data,dict) or not (expected-{"section"}|{"kind","version"})<=set(data)<=(expected|{"kind","version"})
                or data["kind"]!=_KIND or type(data["version"]) is not int
                or data["version"]!=1):
            raise ValueError("Invalid manual finger tool record")
        stock=data["stock"]
        if not isinstance(stock,(tuple,list)) or not 0<len(stock)<=MAX_STOCK:
            raise ValueError("Invalid segmented finger inventory")
        try:
            values={k:data[k] for k in expected if k in data}
            values["stock"]=tuple(FingerStock(**item) for item in stock)
            return cls(**values)
        except (TypeError,KeyError,OverflowError) as exc:
            raise ValueError("Invalid manual finger tool record") from exc

    def profile(self,base):
        if not isinstance(base,FoldingProfile):
            raise ValueError("Invalid folding machine profile")
        # Keep thickness limits and machine dimensions; tool replacement
        # changes only the finger envelope, nose radius and available stock.
        compatible=tuple(item for item in self.stock if item.length_mm<=base.width_mm)
        if not compatible:
            raise ValueError("No manual finger segments fit the selected machine")
        return replace(base,stock=compatible,nose_radius_mm=self.nose_radius_mm,
                       finger_height_mm=self.finger_height_mm,
                       finger_depth_mm=self.finger_depth_mm,
                       finger_top_setback_mm=self.finger_top_setback_mm,
                       geometry_estimated=base.geometry_estimated or self.geometry_estimated)


def create_tool(name,stock,*,nose_radius_mm=1.,finger_height_mm=None,
                finger_depth_mm=None,finger_top_setback_mm=None,section="legacy"):
    if section in ("reference","reference_rounded"):
        from .models.reference import D,H,SETBACK
        defaults=(H,D,SETBACK)
    else:defaults=(65.,45.,25.)
    finger_height_mm,finger_depth_mm,finger_top_setback_mm=tuple(
        default if value is None else value for value,default in zip(
            (finger_height_mm,finger_depth_mm,finger_top_setback_mm),defaults))
    return FingerTool(uuid4().hex,name,tuple(stock),nose_radius_mm,
                      finger_height_mm,finger_depth_mm,finger_top_setback_mm,section=section)


def _solid(brep):
    import Part
    shape=Part.Shape()
    try:
        shape.importBrepFromString(brep)
        if shape.isNull() or len(shape.Solids)!=1 or not shape.isValid():
            raise ValueError("A single valid solid is required")
        solid=shape.Solids[0]
        if (not solid.isClosed() or not solid.isValid()
                or not isfinite(solid.Volume) or solid.Volume<=0):
            raise ValueError("A single closed positive-volume solid is required")
        bounds=solid.BoundBox
        if any(not isfinite(v) for v in (bounds.XMin,bounds.XMax,bounds.YMin,
                                        bounds.YMax,bounds.ZMin,bounds.ZMax)):
            raise ValueError("Invalid imported manual finger bounds")
        return solid
    except (RuntimeError,TypeError,AttributeError) as exc:
        raise ValueError("Cannot read the manual finger solid") from exc


@lru_cache(maxsize=12)
def _normalized_solid(tool):
    shape=_solid(tool.brep)
    box=shape.BoundBox
    if (abs(box.XMin)>_TOL or abs(box.YMax)>_TOL or abs(box.ZMin)>_TOL
            or abs(box.XLength-tool.stock[0].length_mm)>_TOL
            or abs(box.YLength-tool.finger_depth_mm)>_TOL
            or abs(box.ZLength-tool.finger_height_mm)>_TOL):
        raise ValueError("Imported manual finger solid dimensions changed")
    return shape


def import_fcstd(path,name,count=1,*,nose_radius_mm=1.,finger_top_setback_mm=0.):
    """Read exactly one saved Body or unambiguous single solid feature.

    The source longitudinal axis must be +X, the working nose toward +Y,
    and the clamping surface at the bottom (minimum Z). A translation only
    moves these reference planes to the machine origin. Multiple bodies
    require the operator to export the chosen tool as a single-body FCStd.
    """
    import FreeCAD as App
    path=Path(path)
    if path.suffix.casefold()!=".fcstd":
        raise ValueError("Select an FCStd manual finger model")
    if not 0<path.stat().st_size<=_MAX_FCSTD:
        raise ValueError("Manual finger FCStd exceeds the size limit")
    try:
        with ZipFile(path) as archive:
            members=archive.infolist()
            if len(members)>4096 or len({m.filename for m in members})!=len(members):
                raise ValueError("Invalid manual finger FCStd archive")
            xml=archive.getinfo("Document.xml")
            if xml.file_size>4*1024*1024:
                raise ValueError("Manual finger FCStd document exceeds the size limit")
            raw=archive.read(xml)
            if b"<!DOCTYPE" in raw.upper() or b"<!ENTITY" in raw.upper():
                raise ValueError("Invalid manual finger FCStd XML")
            document=ElementTree.fromstring(raw)
            types={obj.get("name"):obj.get("type") for obj in document.findall("./Objects/Object")}
            objects={obj.get("name"):obj for obj in document.findall("./ObjectData/Object")}
            candidates={}
            for key,obj in objects.items():
                part=obj.find("./Properties/Property[@name='Shape']/Part")
                if part is not None and part.get("file"):
                    candidates[key]=part.get("file")
            bodies=[key for key in candidates if types.get(key)=="PartDesign::Body"]
            if len(bodies)==1:
                body=bodies[0]
                children={link.get("value") for link in objects[body].findall(
                    "./Properties/Property[@name='Group']/LinkList/Link")}
                # A Body and its own historical features are one tool, but
                # independent shapes elsewhere in the document are ambiguous.
                if set(candidates)-children-{body}:
                    raise ValueError("Select a model containing one saved tool body")
                member=candidates[body]
            elif not bodies and len(candidates)==1:
                member=next(iter(candidates.values()))
            else:
                raise ValueError("Select a model containing one saved tool body")
            entry=archive.getinfo(member)
            if not 0<entry.file_size<=_MAX_BREP or entry.flag_bits&1:
                raise ValueError("Manual finger solid exceeds the size limit")
            shape=_solid(archive.read(entry).decode("ascii"))
    except (BadZipFile,ElementTree.ParseError,KeyError,UnicodeError,RuntimeError) as exc:
        raise ValueError("Cannot read the saved manual finger FCStd model") from exc
    box=shape.BoundBox
    shape.translate(App.Vector(-box.XMin,-box.YMax,-box.ZMin))
    brep=shape.exportBrepToString()
    if isinstance(brep,bytes):
        brep=brep.decode("ascii")
    tool=FingerTool(uuid4().hex,name,(FingerStock(float(box.XLength),count),),
                    nose_radius_mm,float(box.ZLength),float(box.YLength),
                    finger_top_setback_mm,True,brep)
    _normalized_solid(tool)
    return tool


@lru_cache(maxsize=32)
def _rounded_reference_solid(length,radius):
    """Exact OCC cylindrical fillet on the reference nose longitudinal edge.

    A new explicit snapshot type keeps old sharp envelopes unchanged.
    No imported geometry is modified and no radius is silently reduced.
    """
    from .models.reference import reference_finger
    solid=reference_finger(0.,length,0.)
    if radius==0:return solid
    edges=[]
    for edge in solid.Edges:
        box=edge.BoundBox
        if (abs(box.XLength-length)<_TOL and abs(box.YMin)<_TOL and
                abs(box.YMax)<_TOL and abs(box.ZMin)<_TOL and abs(box.ZMax)<_TOL):
            edges.append(edge)
    if len(edges)!=1:raise ValueError("Reference nose longitudinal edge is ambiguous")
    try:
        rounded=solid.makeFillet(radius,edges)
        if (rounded.isNull() or not rounded.isValid() or not rounded.isClosed() or
                len(rounded.Solids)!=1 or not 0<rounded.Volume<solid.Volume or
                abs(rounded.BoundBox.XLength-length)>_TOL):
            raise ValueError("Invalid reference nose fillet")
        # Require the requested cylindrical radius, not just a successful
        # operation that silently changed some other edge.
        if not any(abs(float(getattr(face.Surface,"Radius",-1.))-radius)<_TOL
                   and abs(getattr(getattr(face.Surface,"Axis",None),"x",0.))>.999
                   for face in rounded.Faces):
            raise ValueError("Requested nose fillet not present")
        return rounded
    except (RuntimeError,ValueError,TypeError) as exc:
        raise ValueError("Requested nose radius does not fit the reference section") from exc


def tool_shape(tool,lo,hi,z):
    """Build the exact manual finger geometry in the selected machine span."""
    import FreeCAD as App
    if not isinstance(tool,FingerTool):
        raise ValueError("Invalid manual finger tool")
    if any(type(v) not in (float,int) or not isfinite(v) for v in (lo,hi,z)):
        raise ValueError("Invalid manual finger placement")
    length=hi-lo
    if length<=0 or not any(abs(length-stock.length_mm)<=_TOL for stock in tool.stock):
        raise ValueError("Manual finger segment is not in the tool inventory")
    if tool.brep is not None:
        shape=_normalized_solid(tool).copy()
        shape.translate(App.Vector(lo,0.,z))
        return shape
    if tool.section=="reference_rounded":
        shape=_rounded_reference_solid(length,tool.nose_radius_mm).copy()
        shape.translate(App.Vector(lo,0.,z))
        return shape
    if tool.section=="reference":
        from .models.reference import reference_finger
        return reference_finger(lo,hi,z)
    from .geometry import _prism
    return _prism(lo,hi,((-tool.finger_depth_mm,z),(0.,z),
                         (-tool.finger_top_setback_mm,z+tool.finger_height_mm),
                         (-tool.finger_depth_mm,z+tool.finger_height_mm)))


def _pairs(items):
    result={}
    for key,value in items:
        if key in result:
            raise ValueError("Duplicate manual finger library field")
        result[key]=value
    return result


class ToolLibrary:
    """Atomic local library; never reads or writes the CNC tool catalogue."""
    def __init__(self,path=None):
        if path is None:
            from .. import paths
            path=paths.user_data()/"folding_toollibrary"/"tools.json"
        self.path=Path(path)

    def read(self):
        try:
            with self.path.open("rb") as stream:
                raw=stream.read(_MAX_LIBRARY+1)
        except FileNotFoundError:
            return {}
        if len(raw)>_MAX_LIBRARY:
            raise ValueError("Manual finger library exceeds the size limit")
        try:
            data=json.loads(raw,object_pairs_hook=_pairs)
        except (UnicodeError,RecursionError) as exc:
            raise ValueError("Invalid manual finger library") from exc
        if (not isinstance(data,dict) or set(data)!={"version","tools"}
                or type(data["version"]) is not int or data["version"]!=1
                or not isinstance(data["tools"],dict) or len(data["tools"])>_MAX_TOOLS):
            raise ValueError("Invalid manual finger library")
        parsed={key:FingerTool.from_record(value) for key,value in data["tools"].items()}
        if (any(key!=tool.id for key,tool in parsed.items())
                or len({tool.name.casefold() for tool in parsed.values()})!=len(parsed)):
            raise ValueError("Duplicate or mismatched manual finger identity")
        return parsed

    def _write(self,tools):
        if len(tools)>_MAX_TOOLS:
            raise ValueError("Manual finger library exceeds the tool limit")
        data=json.dumps(dict(version=1,tools={k:v.record() for k,v in tools.items()}),
                        ensure_ascii=False,allow_nan=False,indent=2).encode("utf-8")
        if len(data)>_MAX_LIBRARY:
            raise ValueError("Manual finger library exceeds the size limit")
        self.path.parent.mkdir(parents=True,exist_ok=True)
        temporary=None
        try:
            with NamedTemporaryFile(dir=self.path.parent,delete=False) as stream:
                temporary=stream.name
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary,self.path)
        finally:
            if temporary and os.path.exists(temporary):
                os.unlink(temporary)

    def save(self,tool,*,overwrite=False):
        if not isinstance(tool,FingerTool):
            raise ValueError("Invalid manual finger tool")
        if tool.brep is not None:
            _normalized_solid(tool)
        if tool.section=="reference_rounded":
            for stock in tool.stock:_rounded_reference_solid(stock.length_mm,tool.nose_radius_mm)
        tools=self.read()
        if tool.id in tools and not overwrite:
            raise ValueError("Manual finger tool already exists")
        if any(key!=tool.id and old.name.casefold()==tool.name.casefold()
               for key,old in tools.items()):
            raise ValueError("Manual finger tool name already exists")
        tools[tool.id]=tool
        self._write(tools)

    def delete(self,id):
        tools=self.read()
        if id not in tools:
            raise ValueError("Unknown manual finger tool")
        del tools[id]
        self._write(tools)
