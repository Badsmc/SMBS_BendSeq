# BendSeq interface conventions

BendSeq uses Qt widgets, the host font, and the native Tasks surface. Light or
dark mode follows FreeCAD; BendSeq supplies a complete paired colour palette
for its own surfaces, cards, text, controls and selection. Styling is scoped
to owned widgets, never the application or simulation render loop.

- Workflow toolbar: open/activate and simulate; edit the program and tooling;
  automatic selection, collisions and PDF; configuration. The menu exposes the
  same commands and the existing command IDs are unchanged.
- Prefer one primary action for an area (e.g. Check, Apply, Generate, Save).
  Secondary actions use neutral surfaces and a subtle border. Do not style cancel/delete as
  primary, and never rely on colour alone for warnings or verification.
- Layout tokens: 12 px outer/section padding, 8 px gap, 6–10 px corners.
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
  Verify rendered backgrounds and text against conflicting host stylesheets;
  normal text pairs must have at least 4.5:1 contrast. Preserve clear checkmarks
  and spinner arrows in both themes.
  Test collision evidence/plan persistence independently of visible status.

- The flat-pattern editor follows the same theme in its own drawing palette.
  Dashed blue axes remain unnumbered; solid teal numbered badges show the
  assigned order and amber highlights the active/last selection. These colours
  do not represent collision evidence. Labels retain their screen size and
  stagger along crowded axes. Selection uses the nearest axis in viewport pixels
  or an explicit badge. The edit bar exposes the count, Undo, Clear, Cancel,
  Apply and Fit without changing the saved sequence or collision semantics.
