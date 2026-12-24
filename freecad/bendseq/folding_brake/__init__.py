"""Experimental, offline box-and-pan folding brake.

All heavy CAD and Qt imports are deferred to explicit user actions.
The press-brake simulator remains an independent consumer of the same
SheetMetal graph, B-Code records, machine catalogue and geometry primitives.
"""
KIND = "FOLDING_BRAKE"
