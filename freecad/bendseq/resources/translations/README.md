# SMBS translations

The interface follows FreeCAD General → Language. The add-on resolves the selected FreeCAD language first and falls back to the Qt system locale when FreeCAD is set to System.

## Supported locales

- English (`en`) — canonical source language
- Russian (`ru`)
- German (`de`)
- French (`fr`)
- Spanish (`es`)
- Italian (`it`)
- Portuguese (`pt`)
- Polish (`pl`)
- Czech (`cs`)
- Dutch (`nl`)
- Chinese (`zh`)
- Japanese (`ja`)
- Korean (`ko`)

Every locale catalog contains the same 1,097 canonical keys as `en/catalog.json`. Missing or not-yet-translated entries intentionally fall back to English; this avoids blank labels and broken format strings while translation work is ongoing.

## Translation progress

The figures below count entries whose text differs from the English source catalog. They are progress indicators, not a claim that every translated string has received native-speaker review.

| Locale | Translated entries |
|---|---:|
| ru | 1096 / 1097 |
| de | 205 / 1097 |
| fr | 205 / 1097 |
| es | 206 / 1097 |
| it | 206 / 1097 |
| pt | 208 / 1097 |
| pl | 208 / 1097 |
| cs | 208 / 1097 |
| nl | 196 / 1097 |
| zh | 208 / 1097 |
| ja | 208 / 1097 |
| ko | 196 / 1097 |

The startup manufacturing disclaimer is translated in all 12 non-English locales. FAST, sequence search, tooling validation and manual workflow terminology are being translated in batches. The catalogs are not yet fully translated.

## Adding translations

Use an English identifier in Python:

```python
tr("simulation_stopped_reason", reason=reason)
```

Add the same key to the English and target-language catalogs. Preserve all formatting placeholders exactly, including their names, ordering where positional placeholders are used, and format specifications (for example `{angle:.1f}`).

`metadata.json` declares locale names accepted from FreeCAD/Qt language preferences. Keep it synchronized with the locale code.

The English and Russian catalogs remain the compatibility sources for canonical and legacy message lookup. Previously stored Russian diagnostics remain readable. Headless core diagnostics use English by default; the UI translates them according to the selected locale.

Restart FreeCAD after editing catalogs. Validate JSON syntax, key parity and formatting placeholders before committing.
