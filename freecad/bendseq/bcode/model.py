"""Immutable records for one program revision. All lengths are mm."""
from dataclasses import dataclass, field, asdict


@dataclass(frozen=True)
class Piece:
    kind: str
    tool: str
    x: float
    length: float
    reverse: bool = False
    side: str = ""
    cut: float = 0.
    low: float = 0.
    high: float = 0.

    @property
    def span(self):
        return self.x-self.length/2, self.x+self.length/2


@dataclass(frozen=True)
class Station:
    name: str
    origin: float
    clamps: tuple
    pieces: tuple

    def row(self, kind):
        return tuple(sorted((p for p in self.pieces if p.kind == kind), key=lambda p:p.x))

    def active(self, kind):
        """One continuous, identically mounted profile under the bend."""
        run = []
        for piece in self.row(kind):
            if run and (abs(piece.span[0]-run[-1].span[1]) > 1e-6 or
                        (piece.tool, piece.reverse) != (run[-1].tool, run[-1].reverse)):
                if run[0].span[0] < self.origin < run[-1].span[1]:
                    return tuple(run)
                run = []
            run.append(piece)
        if run and run[0].span[0] < self.origin < run[-1].span[1]:
            return tuple(run)
        raise ValueError(f"{self.name} · X={self.origin:g} · {kind}")

    @classmethod
    def from_dict(cls, data):
        from .validator import station
        try:
            layout = cls(**{**data, "clamps":tuple(data["clamps"]),
                            "pieces":tuple(Piece(**p) for p in data["pieces"])})
            station(layout)
            return layout
        except (KeyError, AttributeError, TypeError) as exc:
            raise ValueError("Invalid STATION") from exc

    def to_dict(self):
        return asdict(self)


@dataclass(frozen=True)
class Operation:
    id: str
    bend: str
    angle: float
    stage: str = "SINGLE"
    rotate: int = 0
    punch: str = ""
    die: str = ""
    reverse: bool = False
    station: str = ""
    length: float | None = None
    die_length: float | None = None
    pinned: bool = True
    virtual: bool = True
    segments: dict = field(default_factory=dict)
    axes: dict = field(default_factory=dict)
    gauge_sample: dict = field(default_factory=dict)
    collision: str = "UNCHECKED"
    lock_rotation: bool = False
    rear_frame: bool = False

    setup: dict = field(default_factory=dict)

    def step(self):
        return dict(operation_id=self.id, bend_id=self.bend, target_angle_deg=self.angle, kind=self.stage)


@dataclass(frozen=True)
class Program:
    operations: tuple
    stations: tuple = ()
    material: str = ""
    thickness: float | None = None
    kfactor: float | None = None
    geometry: str = ""
    gauge: dict = field(default_factory=dict)
    machine: str = "OFFLINE"
    version: str = "1.0"
    units: str = "MM"
    clamps: dict = field(default_factory=dict)
    cycle: dict = field(default_factory=dict)
    options: dict = field(default_factory=dict)
    tool_refs: dict = field(default_factory=dict)

    def to_dict(self):
        return asdict(self)
