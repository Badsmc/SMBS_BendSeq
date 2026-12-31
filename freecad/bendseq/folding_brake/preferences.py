"""Profile-independent preferences for a folding machine, stored by FreeCAD.

The CNC and manual settings have separate namespaces. The first read copies
the operator's former shared speed/budget exactly once, without changing the
CNC values. Existing side transparency retains its original key.
"""
from dataclasses import dataclass
from math import isfinite
from ..ui.native_preferences import ROOT


def _group(name):
    import FreeCAD
    return FreeCAD.ParamGet(ROOT + "/" + name)


def _number(value, low, high, default):
    return float(value) if isfinite(value) and low <= value <= high else default


@dataclass(frozen=True)
class SimulationSettings:
    bend_rate: float = 90.
    return_rate: float = 90.
    clamp_rate: float = 60.

    def __post_init__(self):
        if not (1 <= self.bend_rate <= 720 and 1 <= self.return_rate <= 720
                and .5 <= self.clamp_rate <= 500):
            raise ValueError("Invalid manual-folding simulation speed")


@dataclass(frozen=True)
class CollisionSettings:
    seconds: int = 60
    step_deg: float = 5.

    def __post_init__(self):
        if not (type(self.seconds) is int and 1 <= self.seconds <= 3600
                and 1 <= self.step_deg <= 5):
            raise ValueError("Invalid manual-folding collision settings")


def simulation_settings():
    group = _group("FoldingSimulation")
    if not group.GetBool("Initialized", False):
        old = _number(_group("Simulation").GetFloat("bend_rate_deg_s", 90.), 1, 720, 90.)
        group.SetFloat("BendRate", old)
        group.SetFloat("ReturnRate", old)
        group.SetFloat("ClampRate", 60.)
        group.SetBool("Initialized", True)
    return SimulationSettings(*(
        _number(group.GetFloat(key, default), low, high, default)
        for key, low, high, default in (
            ("BendRate", 1, 720, 90.), ("ReturnRate", 1, 720, 90.),
            ("ClampRate", .5, 500, 60.))))


def save_simulation(settings):
    group = _group("FoldingSimulation")
    for key, value in (("BendRate", settings.bend_rate), ("ReturnRate", settings.return_rate),
                       ("ClampRate", settings.clamp_rate)):
        group.SetFloat(key, float(value))
    group.SetBool("Initialized", True)


def collision_settings():
    group = _group("FoldingCollision")
    if not group.GetBool("Initialized", False):
        old = _group("Mesh").GetInt("BudgetSeconds", 60)
        group.SetInt("BudgetSeconds", old if 1 <= old <= 3600 else 60)
        group.SetFloat("StepDeg", 5.)
        group.SetBool("Initialized", True)
    budget = group.GetInt("BudgetSeconds", 60)
    return CollisionSettings(budget if 1 <= budget <= 3600 else 60,
                             _number(group.GetFloat("StepDeg", 5.), 1, 5, 5.))


def save_collision(settings):
    group = _group("FoldingCollision")
    group.SetInt("BudgetSeconds", settings.seconds)
    group.SetFloat("StepDeg", settings.step_deg)
    group.SetBool("Initialized", True)


def side_transparency():
    value = _group("FoldingPreview").GetInt("SideTransparency", 80)
    return value if 0 <= value <= 100 else 80


def save_side_transparency(value):
    if type(value) is not int or not 0 <= value <= 100:
        raise ValueError("Invalid side transparency")
    _group("FoldingPreview").SetInt("SideTransparency", value)
