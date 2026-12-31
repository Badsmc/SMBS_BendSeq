"""Bounded deterministic finger combinations and explicit machine-X layout."""
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache
from math import isfinite, ceil

from .profile import FoldingProfile, MAX_STOCK

_TOL = 1e-6
# Stock widths can contain fractional measurements. Exact decimal keys
# avoid discarding a feasible total in favour of a shorter rounded sum.
_MAX_STATES = 16000
_MAX_CANDIDATES = 48


@dataclass(frozen=True)
class FingerLayout:
    lengths_mm: tuple
    start_x_mm: float
    part_x_mm: float
    opposite: bool = False
    tool: object = None  # immutable, portable folding-specific punch snapshot
    virtual: bool = False

    @property
    def span(self):
        return self.start_x_mm,self.start_x_mm+sum(self.lengths_mm)

    @property
    def spans(self):
        out=[]
        start=self.start_x_mm
        for length in self.lengths_mm:
            out.append((start,start+length))
            start+=length
        return tuple(out)

    def record(self):
        row=dict(lengths_mm=list(self.lengths_mm),start_x_mm=self.start_x_mm,
                 part_x_mm=self.part_x_mm,opposite=self.opposite)
        if self.virtual is not False:
            row["virtual"]=self.virtual
        if self.tool is not None:
            row["tool"]=self.tool.record()
        return row

    @classmethod
    def from_record(cls,data):
        required={"lengths_mm","start_x_mm","part_x_mm","opposite"}
        if not isinstance(data,dict) or not required<=set(data)<=required|{"tool","virtual"}:
            raise ValueError("Invalid folding finger layout")
        lengths=data["lengths_mm"]
        if not isinstance(lengths,(list,tuple)) or not 0<len(lengths)<=MAX_STOCK:
            raise ValueError("Invalid folding finger count")
        values=(*lengths,data["start_x_mm"],data["part_x_mm"])
        if any(type(x) not in (float,int) or not isfinite(x) or abs(x)>10000 for x in values):
            raise ValueError("Invalid folding finger dimensions")
        if any(x<=0 for x in lengths) or type(data["opposite"]) is not bool:
            raise ValueError("Invalid folding finger layout")
        if type(data.get("virtual",False)) is not bool:
            raise ValueError("Invalid virtual tooling flag")
        tool=None
        if "tool" in data:
            from .tool_library import FingerTool
            tool=FingerTool.from_record(data["tool"])
        return cls(tuple(lengths),data["start_x_mm"],data["part_x_mm"],data["opposite"],tool,data.get("virtual",False))


def validate_layout(profile, layout, bend_length):
    if not isinstance(profile,FoldingProfile):
        raise ValueError("Invalid folding machine profile")
    if type(bend_length) not in (float,int) or not isfinite(bend_length) or bend_length<=0:
        raise ValueError("Invalid bend length")
    layout=FingerLayout.from_record(layout.record())
    if layout.tool is not None:
        profile=layout.tool.profile(profile)
    inventory={s.length_mm:s.count for s in profile.stock}
    if any(length not in inventory or (not layout.virtual and n>inventory[length])
           for length,n in Counter(layout.lengths_mm).items()):
        raise ValueError("Finger inventory exceeded")
    lo,hi=layout.span
    limit=profile.width_mm/2
    bl,bh=layout.part_x_mm-bend_length/2,layout.part_x_mm+bend_length/2
    if lo < -limit-_TOL or hi > limit+_TOL or bl < -limit-_TOL or bh > limit+_TOL:
        raise ValueError("Folding layout outside usable bed")
    if lo>bl+_TOL or hi<bh-_TOL:
        raise ValueError("Incomplete bend line coverage")
    if max(bl-lo,hi-bh)>profile.end_overhang_mm+_TOL:
        raise ValueError("Folding finger overhang exceeded")
    return layout


def combinations(profile,bend_length,*,virtual=False):
    if not isfinite(bend_length) or bend_length<=0 or bend_length>profile.width_mm+_TOL:
        return ()
    return _combinations(profile.stock,profile.width_mm,profile.end_overhang_mm,bend_length,virtual)


@lru_cache(maxsize=64)
def _combinations(stock,width,overhang,bend_length,virtual):
    upper=min(width,bend_length+2*overhang)
    # Convert decimal input lengths to a common integer scale once. The
    # bounded search does not round measured sizes to a fixed 0.01 mm grid.
    sizes=tuple((item,Decimal(str(item.length_mm))) for item in stock)
    scale=10**max(0,*(-value.as_tuple().exponent for _,value in sizes))
    cap=ceil(Decimal(str(upper+_TOL))*scale)
    states={0:()}
    for item,size in sorted(sizes,key=lambda pair:-pair[0].length_mm):
        units=int(size*scale)
        before=tuple(states.items())
        for base,pieces in before:
            count=MAX_STOCK-len(pieces) if virtual else item.count
            for n in range(1,min(count,(cap-base)//units)+1):
                key=base+units*n
                row=pieces+(item.length_mm,)*n
                if key not in states or (len(row),row)<(len(states[key]),states[key]):
                    states[key]=row
                    if len(states)>_MAX_STATES:
                        raise ValueError("Folding finger search limit")
    rows=[row for row in states.values() if row and
          bend_length-_TOL<=sum(row)<=upper+_TOL]
    return tuple(sorted(rows,key=lambda r:(sum(r)-bend_length,len(r),r))[:_MAX_CANDIDATES])


def candidates(profile,bend_length,opposite=False,*,tool=None,previous=None,weights=None,virtual=False,stop=None):
    if tool is not None and not any(item.length_mm<=profile.width_mm for item in tool.stock):
        return
    effective=tool.profile(profile) if tool is not None else profile
    ranked=[]
    if weights is not None:
        from .priorities import cost
    for lengths in combinations(effective,bend_length,virtual=virtual):
        if previous and previous.tool==tool and Counter(previous.lengths_mm)==Counter(lengths):
            lengths=previous.lengths_mm
        width=sum(lengths)
        extra=max(0.,width-bend_length)
        spare=(effective.width_mm-width)/2
        offsets=(0.,-spare/2,spare/2,-spare,spare)
        if previous:
            offsets=(sum(previous.span)/2,*offsets)
        for x in dict.fromkeys(offsets):
            if stop is not None and stop.is_set():
                from ..core.kinematics2d.numeric_job import JobCancelled
                raise JobCancelled
            if abs(x)>spare+_TOL:continue
            lo=x-width/2
            # Move the part within the continuous row, preserving coverage.
            for left in dict.fromkeys((extra/2,0.,extra)):
                layout=FingerLayout(lengths,lo,lo+left+bend_length/2,opposite,tool,virtual)
                try:
                    valid=validate_layout(profile,layout,bend_length)
                    if weights is None:
                        yield valid
                    else:
                        ranked.append((cost(valid,previous,weights),valid))
                except ValueError:
                    continue
    for _,layout in sorted(ranked,key=lambda pair:pair[0]):
        yield layout
