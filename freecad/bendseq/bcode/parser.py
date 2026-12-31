"""Bounded, data-only parser for B-Code 1.0 and its JSON representation."""
import json

from .model import Program, Operation, Station
from .serializer import FIELDS, HEADER
from .validator import AXES, require, validate, number

LIMIT = 4 * 1024 * 1024
_STRINGS = {"id", "bend", "version", "units", "machine", "geometry", "material",
            "stage", "punch", "die", "station", "collision", "direction"}


def _unique(items):
    result = {}
    for key, value in items:
        require(key not in result, "Duplicate key " + key)
        result[key] = value
    return result


def _json(text):
    def checked(value):
        result = float(value)
        require(number(result), "Invalid number")
        return result
    return json.loads(text, object_pairs_hook=_unique, parse_constant=checked, parse_float=checked)


def _records(text):
    result = {"stations": [], "operations": []}
    current = None
    ended = False
    for i, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith(";"):
            continue
        key, *tail = line.split(maxsplit=1)
        key = key.upper()
        error = f"#{i} · {key}"
        require(not ended, error)
        if key == "END_PROGRAM":
            require(current is None and not tail, error)
            ended = True
            continue
        if key == "END_BEND":
            require(current is not None and not tail and "angle" in current, error)
            direction = current.pop("direction", None)
            if direction is not None:
                require(direction in ("UP", "DOWN") and number(current["angle"])
                        and current["angle"] > 0, error)
                if direction == "DOWN":
                    current["angle"] *= -1
            current.setdefault("bend", current["id"])
            result["operations"].append(current)
            current = None
            continue
        require(tail, error)
        raw = tail[0].strip()
        if current is None and key == "LAYOUT":
            result["stations"].append(_json(raw))
            continue
        if current is None and key == "BEND":
            current = {"axes": {}}
            dest, name = current, "id"
        elif current is None:
            dest, name = result, HEADER.get(key)
        elif key in AXES:
            dest, name = current["axes"], key
        else:
            dest, name = current, ("direction" if key == "DIRECTION" else FIELDS.get(key))
        require(name and name not in dest, error)
        dest[name] = raw if name in _STRINGS and not raw.startswith('"') else _json(raw)
    require(ended, "Missing END_PROGRAM")
    return result


def loads(raw, *, session=None, validated_native_geometry=False):
    from .migration import migrate, normalize
    try:
        if isinstance(raw, bytes):
            require(len(raw)<=LIMIT, "B-Code > 4 MiB")
            raw = raw.decode("utf-8-sig")
        require(isinstance(raw, str) and len(raw.encode()) <= LIMIT, "B-Code > 4 MiB")
        raw = raw.removeprefix("\ufeff")
        data = _json(raw) if raw.lstrip().startswith("{") else _records(raw)
        require(isinstance(data, dict) and isinstance(data.get("operations"), list)
                and isinstance(data.get("stations", []), list), "Invalid B-Code records")
        layouts = tuple(Station.from_dict(row) for row in data.pop("stations", ()))
        steps = tuple(Operation(**row) for row in data.pop("operations"))
        program = Program(steps, layouts, **data)
        if session is None:
            return normalize(validate(program))
        return migrate(program, session, validated_native_geometry=validated_native_geometry)
    except (RecursionError, KeyError, TypeError, AttributeError, OverflowError) as exc:
        raise ValueError(f"Invalid B-Code · {exc}") from exc
