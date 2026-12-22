"""Read SheetMetal material data without accepting a silent default K."""
import csv
from math import isfinite
from pathlib import Path


def csv_factor(material, thickness, standard):
    import SheetMetalTools
    from SheetMetalLookup import interpolate_csv

    name = material[4:]
    if not name or any(c in name for c in "/\\:"):
        raise ValueError("Invalid material table name")
    directory = SheetMetalTools.get_mds_directory()
    if not directory:
        raise ValueError("SheetMetal material directory is not configured")
    path = Path(directory) / (name + ".csv")
    sizes, factors = [], []
    # SheetMetal's get_k_factor_from_csv returns 0.5 even on read failure.
    # Validate its two input columns first and reuse its native interpolation.
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = csv.reader(stream)
        next(rows, None)
        for row in rows:
            if not any(cell.strip() for cell in row):
                continue
            if len(row) < 2:
                raise ValueError(f"Missing K at line {rows.line_num}")
            size, k = (float(cell.replace(",", ".")) for cell in row[:2])
            if not isfinite(size) or size <= 0 or (sizes and size <= sizes[-1]):
                raise ValueError(f"Invalid thickness order at line {rows.line_num}")
            if not 0 <= k <= (2 if standard == "din" else 1):
                raise ValueError(f"Invalid K at line {rows.line_num}")
            sizes.append(size)
            factors.append(k)
    if not sizes:
        raise ValueError("Empty material table")
    return interpolate_csv(thickness, sizes, factors)


def spreadsheet(document, material):
    sheet = document.getObject(material)
    if sheet is not None:
        return sheet
    matches = document.getObjectsByLabel(material)
    if len(matches) != 1:
        raise ValueError("Missing or ambiguous material spreadsheet")
    return matches[0]
