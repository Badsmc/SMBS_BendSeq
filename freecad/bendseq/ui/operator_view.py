"""Common right-handed camera for Coin and printed (S, X, Z) scenes."""
from math import atan2, cos, hypot, sin

# S increases away from the operator, toward the backgauge.
_YAW = atan2(-1., -.55)
_TILT = atan2(hypot(1., .55), .623)
_RIGHT = (cos(_YAW), sin(_YAW), 0.)
_UP = (-sin(_YAW)*cos(_TILT), cos(_YAW)*cos(_TILT), sin(_TILT))
EYE = (sin(_YAW)*sin(_TILT), -cos(_YAW)*sin(_TILT), cos(_TILT))


def orientation(coin):
    # Rz(yaw) Rx(tilt), in Coin's quaternion component order.
    c, s = cos(_YAW/2), sin(_YAW/2)
    a, b = cos(_TILT/2), sin(_TILT/2)
    return coin.SbRotation(c*b, s*b, s*a, c*a)


def project(vertex):
    s, x, z = vertex
    return (_RIGHT[0]*s + _RIGHT[1]*x, -(_UP[0]*s + _UP[1]*x + _UP[2]*z))


def depth(vertex):
    s, x, z = vertex
    return EYE[0]*s + EYE[1]*x + EYE[2]*z
