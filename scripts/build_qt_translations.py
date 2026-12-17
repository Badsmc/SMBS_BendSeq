"""Generate Qt Linguist catalogs from the existing BendSeq source keys.

Run python scripts/build_qt_translations.py --compile after updating a catalog.
Qt lrelease is a development tool only; the addon installs no dependencies.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import subprocess
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parents[1] / "freecad/bendseq" / "resources/translations"
# Qt Designer uses the form class as its translation context.
UI_KEYS = {
    "Collision check": "collision_check",
    "Default settings": "collision_defaults",
    "Time limit (s)": "time_limit_s",
    "Minimum penetration volume (mm³)": "minimum_penetration_volume_mm",
}


def catalog(language):
    return json.loads((ROOT / language / "catalog.json").read_text(encoding="utf-8"))


def generate():
    english, russian = catalog("en"), catalog("ru")
    if english.keys() != russian.keys():
        raise ValueError("English and Russian catalog keys differ")
    lines = ['<?xml version="1.0" encoding="utf-8"?>', '<!DOCTYPE TS>',
             '<TS version="2.1" language="ru" sourcelanguage="en">',
             '  <context>', '    <name>BendSeq</name>']
    for key in sorted(english):
        lines.extend(['    <message>',
                      '      <source>' + escape(english[key]) + '</source>',
                      '      <comment>' + escape(key) + '</comment>',
                      '      <translation>' + escape(russian[key]) + '</translation>',
                      '    </message>'])
    lines.extend(['  </context>', '  <context>', '    <name>BendSeqMeshPreferences</name>'])
    for source, key in UI_KEYS.items():
        translated = russian[key]
        lines.extend(['    <message>', '      <source>' + escape(source) + '</source>',
                      '      <translation>' + escape(translated) + '</translation>',
                      '    </message>'])
    lines.extend(['  </context>', '</TS>'])
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compile", action="store_true")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--lrelease", help="Path to Qt 6 lrelease")
    args = parser.parse_args()
    ts = ROOT / "BendSeq_ru.ts"
    generated = generate()
    if args.check:
        if ts.read_text(encoding="utf-8") != generated:
            raise SystemExit("BendSeq_ru.ts is outdated; regenerate it")
    else:
        ts.write_text(generated, encoding="utf-8", newline="\n")
    if args.compile:
        executable = args.lrelease or next(
            (path for name in ("lrelease6", "lrelease-qt6", "lrelease")
             if (path := shutil.which(name))), None)
        if not executable:
            raise SystemExit("Qt 6 lrelease not found; provide --lrelease")
        subprocess.run([executable, str(ts), "-qm", str(ts.with_suffix(".qm"))], check=True)


if __name__ == "__main__":
    main()
