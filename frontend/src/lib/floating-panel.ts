/**
 * Shared style for the small floating control chips overlaid on a viewer
 * canvas (nav-mode toggles, storey/variant dropdowns, the Fit button) —
 * previously copy-pasted identically into FloorplanViewer.tsx,
 * GraphViewer.tsx, and InferModelViewport.tsx.
 */
export const GLASS =
  "rounded-[6px] border border-border bg-background/90 shadow-sm backdrop-blur-[2px]";

/** Sky wash for a row in an entity list. Stronger than the grey panel, so a hover reads. */
export const LIST_ROW_HOVER = "hover:bg-selection/45";
