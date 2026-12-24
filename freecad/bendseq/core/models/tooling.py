"""Tool roles used when inspecting native FCStd metadata."""
from enum import Enum


class ToolingKind(Enum):
    PUNCH = "punch"
    DIE = "die"
    MACHINE_BED = "machine_bed"
    MACHINE_FRAME = "machine_frame"
    RAM = "ram"
    BACKGAUGE = "backgauge"
    CLAMP = "clamp"
