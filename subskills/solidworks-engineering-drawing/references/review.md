# Review checklist

1. Confirm the native sheet format, paper size, projection, source model, selected configuration, views and scale after reopening. Include every requested orthographic, isometric, section and detail view.
2. Match each dimension by exact ID, view, kind, value, tolerance and datum. Verify the dimension chain. Never accept D10 as evidence of D1.
3. Check every hole or slot by specification, quantity and individual location. A diameter alone cannot prove a thread. Confirm Hole Wizard annotations with `IDisplayDimension.IsHoleCallout`.
4. Accept only a native bill of materials with populated rows and the requested configuration. Verify title block contents separately from the template path. For sheet metal require flat pattern evidence.
5. Confirm native annotations through the view's own entities. Read center marks via `GetFirstCenterMark2` and `GetNext`. For newer tolerance frames, read `GetSymbolXml` using one-based indices. A text note cannot substitute for an associated symbol.
6. Compare native dimension locations with PDF text boxes. A diameter glyph may be vector geometry, so a text match alone does not establish a diameter or count. Inspect preview images for overlapping dimensions, crossed leaders and title block intrusion.

Report confirmed conflicts as failures. Flag estimates and ambiguous associations for review. Block work with missing required inputs, unsupported operations or changed source files. A clean automatic check still requires a design review before release.
