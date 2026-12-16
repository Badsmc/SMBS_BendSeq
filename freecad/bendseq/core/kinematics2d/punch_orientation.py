"""Punch mounting is independent of the sheet loading direction."""
from copy import copy


def oriented_punch(profile, reversed_mount):
    if bool(getattr(profile, "punch_reversed", False)) == reversed_mount:
        return profile
    private = copy(profile)
    private.punch_reversed = reversed_mount
    return private


def punch_angle(profile):
    return 180 if getattr(profile, "punch_reversed", False) else 0


def punch_label(profile):
    return f"{profile.name} · {punch_angle(profile)}°"
