# Manual workbench variant

The `dev-manual` branch keeps the FAST implementation in the repository but
does not expose it in the FreeCAD workbench by default.

Feature switches are stored in:

`freecad/bendseq/resources/manual_mode_settings.ini`

The default is:

```ini
[features]
fast-search = false
```

Set `fast-search = true` to register the FAST command and add it to the
workbench toolbar. Restart FreeCAD after changing this file because feature
switches are read when the workbench module is imported. Invalid values fail
closed to `false`.

## Manual sequence workflow

The operator-assigned operation order is authoritative. Automatic tooling and
segment selection evaluate per-operation assignments against that fixed order.
They do not generate or apply a replacement bend sequence. The native Mesh
collision check runs against the same active operation order and the selected
per-operation tooling. A sampled 2D result remains preliminary; the native
Mesh result is the separate machine-frame collision gate.
