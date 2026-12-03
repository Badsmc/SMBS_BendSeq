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

Every locale catalog must contain the same 1,095 canonical keys as `en/catalog.json`. Missing or not-yet-translated entries intentionally fall back to English; this avoids blank labels and broken format strings while translation work is ongoing. The non-English catalogs currently contain an initial translation of the most frequently used interface controls. They are not yet fully translated.

## Adding translations

Use an English identifier in Python:

```python
tr("simulation_stopped_reason", reason=reason)
```

Add the same key to the English and target-language catalogs. Preserve all formatting placeholders exactly, including their names, ordering where positional placeholders are used, and format specifications (for example `{angle:.1f}`).

`metadata.json` declares locale names accepted from FreeCAD/Qt language preferences. Keep it synchronized with the locale code.

The English and Russian catalogs remain the compatibility sources for canonical and legacy message lookup. Previously stored Russian diagnostics remain readable. Headless core diagnostics use English by default; the UI translates them according to the selected locale.

Restart FreeCAD after editing catalogs. Validate JSON syntax and key parity before committing.
