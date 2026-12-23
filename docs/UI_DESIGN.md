# BendSeq interface conventions

BendSeq uses the Qt widgets, palette, font and native Tasks surface provided by
FreeCAD. Styling is local to BendSeq's own pages and is applied at construction,
not globally or in the simulation render loop.

- Workflow toolbar: open/activate and simulate; edit the program and tooling;
  automatic selection, collisions and PDF; configuration. The menu exposes the
  same commands and the existing command IDs are unchanged.
- Prefer one primary action for an area (e.g. Check, Apply, Generate, Save).
  Secondary actions retain the native appearance. Do not style cancel/delete as
  primary, and never rely on colour alone for warnings or verification.
- Layout tokens: 12 px outer/section padding, 8 px gap, 6–8 px corners.
  Native font sizes are inherited and controls grow with the font. Use
  `pressbrake_theme` helpers for cards, layouts, tabs, buttons, tables, and forms.
- Use wrapping form labels and accessible names; keep native keyboard focus,
  shortcuts, disabled states and selection. Tables retain their complete data,
  even where narrow docks hide optional columns.
- Keep generation/storage/simulation separate from presentation. File import
  and B-Code format exports share a File menu; Apply and Save to FCStd are
  explicit actions. Warnings and unverified status remain visible in Tasks.
- FreeCAD owns the application theme and Qt modality. Do not set global QSS,
  introduce app-wide event filters, force light mode or replace CAD viewers.
  Preserve existing translations and use the shared catalog for new text.
- Test UI changes at narrow and broad sizes, with light/dark palettes, long
  localized labels, keyboard navigation and a representative native project.
  Test collision evidence/plan persistence independently of visible status.
