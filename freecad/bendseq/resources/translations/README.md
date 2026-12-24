# SMBS translations

The interface follows FreeCAD General → Language. System uses the Qt system locale.

Use an English identifier in Python:

```python
tr("simulation_stopped_reason", reason=reason)
```

Add the same key to every language catalog. The supported locales are en, ru, de, fr, es, it, pt, pl, cs, nl, zh, ja and ko. Additional locales include offline Argos Translate output with terminology corrections. Review technical messages in context before relying on them.

`en/catalog.json`

```json
{"simulation_stopped_reason": "Simulation stopped. {reason}"}
```

`ru/catalog.json`

```json
{"simulation_stopped_reason": "Симуляция остановлена. {reason}"}
```

Preserve formatting placeholders across languages. Restart FreeCAD after editing catalogs.

English identifiers and source messages are canonical. All 13 UI catalogs have the same keys and format fields. Supplemental `diagnostics.json` in each locale translates core error messages separately and is loaded lazily at the presentation boundary. Supplemental technical translations use offline machine translation with reviewed common tooling, station, B-Code and recovery terminology; technical identifiers and numeric data do not change. Native CAD/OS error details and protocol identifiers may remain in their original form. The Russian QM resource is compiled from the current UI catalog; JSON remains authoritative for Python widgets. The compatibility lookup is generated from catalog values at runtime, so previously saved Russian diagnostics remain readable. Headless core diagnostics use English by default; the UI can translate them into the selected language.
