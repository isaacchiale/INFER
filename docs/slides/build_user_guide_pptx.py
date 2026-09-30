"""Build docs/INFER-user-guide.pptx — operator slides with UI / plan figures."""

from __future__ import annotations

from pathlib import Path

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import PP_ALIGN
from pptx.util import Inches, Pt

ROOT = Path(__file__).resolve().parents[2]
ASSETS = ROOT / "docs" / "slides" / "assets"
OUT = ROOT / "docs" / "INFER-user-guide.pptx"

NAVY = RGBColor(0x0F, 0x17, 0x2A)
SLATE = RGBColor(0x33, 0x41, 0x55)
MUTED = RGBColor(0x64, 0x74, 0x8B)
ACCENT = RGBColor(0x1D, 0x4E, 0xD8)
WHITE = RGBColor(0xFF, 0xFF, 0xFF)


def _set_run(run, text: str, *, size: int, bold: bool = False, color=NAVY) -> None:
    run.text = text
    run.font.size = Pt(size)
    run.font.bold = bold
    run.font.color.rgb = color
    run.font.name = "Calibri"


def _blank(prs: Presentation):
    return prs.slides.add_slide(prs.slide_layouts[6])


def _bar(slide, prs) -> None:
    sh = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, prs.slide_width, Inches(0.08))
    sh.fill.solid()
    sh.fill.fore_color.rgb = ACCENT
    sh.line.fill.background()


def _footer(slide, prs, page: str) -> None:
    box = slide.shapes.add_textbox(Inches(0.5), Inches(7.15), Inches(11.5), Inches(0.28))
    p = box.text_frame.paragraphs[0]
    _set_run(p.add_run(), "INFER  ·  internship POC  ·  not for life-safety sign-off", size=11, color=MUTED)
    num = slide.shapes.add_textbox(Inches(12.2), Inches(7.15), Inches(0.7), Inches(0.28))
    np = num.text_frame.paragraphs[0]
    np.alignment = PP_ALIGN.RIGHT
    _set_run(np.add_run(), page, size=11, color=MUTED)


def _title(slide, text: str, top: float = 0.28) -> None:
    box = slide.shapes.add_textbox(Inches(0.5), Inches(top), Inches(12.3), Inches(0.55))
    p = box.text_frame.paragraphs[0]
    _set_run(p.add_run(), text, size=28, bold=True, color=NAVY)


def _sub(slide, text: str, top: float = 0.82) -> None:
    box = slide.shapes.add_textbox(Inches(0.5), Inches(top), Inches(12.3), Inches(0.4))
    p = box.text_frame.paragraphs[0]
    _set_run(p.add_run(), text, size=16, color=SLATE)


def _bullets(slide, items: list[str], left: float, top: float, width: float, height: float, *, size: int = 16) -> None:
    box = slide.shapes.add_textbox(Inches(left), Inches(top), Inches(width), Inches(height))
    tf = box.text_frame
    tf.word_wrap = True
    for i, item in enumerate(items):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.level = 0
        p.space_after = Pt(8)
        _set_run(p.add_run(), item, size=size, color=SLATE)


def _pic(slide, name: str, left, top, width, height) -> None:
    path = ASSETS / name
    if not path.is_file():
        return
    slide.shapes.add_picture(str(path), Inches(left), Inches(top), Inches(width), Inches(height))


def _caption(slide, text: str, left: float, top: float, width: float) -> None:
    box = slide.shapes.add_textbox(Inches(left), Inches(top), Inches(width), Inches(0.32))
    p = box.text_frame.paragraphs[0]
    _set_run(p.add_run(), text, size=12, color=MUTED)


def main() -> None:
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    n = 0

    def next_page() -> str:
        nonlocal n
        n += 1
        return str(n)

    s = _blank(prs)
    bg = s.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, prs.slide_width, prs.slide_height)
    bg.fill.solid()
    bg.fill.fore_color.rgb = NAVY
    bg.line.fill.background()
    accent = s.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, Inches(0.18), prs.slide_height)
    accent.fill.solid()
    accent.fill.fore_color.rgb = ACCENT
    accent.line.fill.background()
    t = s.shapes.add_textbox(Inches(0.7), Inches(2.1), Inches(12), Inches(1))
    _set_run(t.text_frame.paragraphs[0].add_run(), "INFER", size=48, bold=True, color=WHITE)
    st = s.shapes.add_textbox(Inches(0.7), Inches(3.15), Inches(12), Inches(0.6))
    _set_run(
        st.text_frame.paragraphs[0].add_run(),
        "Intelligent Navigation and Facility Environment Reasoning",
        size=20,
        color=RGBColor(0xCB, 0xD5, 0xE1),
    )
    sub = s.shapes.add_textbox(Inches(0.7), Inches(4.0), Inches(11), Inches(1.2))
    _set_run(
        sub.text_frame.paragraphs[0].add_run(),
        "Demo order  ·  3D (no tube) → 2D plan / navmesh / route+tube / evac → graph → Control",
        size=18,
        color=RGBColor(0x94, 0xA3, 0xB8),
    )
    ft = s.shapes.add_textbox(Inches(0.7), Inches(6.6), Inches(11), Inches(0.4))
    _set_run(
        ft.text_frame.paragraphs[0].add_run(),
        "Internship proof-of-concept  ·  internal use",
        size=14,
        color=RGBColor(0x64, 0x74, 0x8B),
    )

    s = _blank(prs)
    _bar(s, prs)
    _title(s, "What INFER does")
    _sub(s, "Run the demo in this order. The blue tube appears only when you ask for a route.")
    _bullets(
        s,
        [
            "1. 3D Viewer — orbit or fly the BIM. No route yet; no tube.",
            "2. 2D Viewer — floorplan, then Navmesh, then routing (tube), then evac heat.",
            "3. Graph Viewer — rooms as a network (not where you pick paths).",
            "4. Control — search, selection, Remove / restore; Routing: Live / Removed / Blocked.",
            "Ingest stays on this PC. Do not treat paths as certified life-safety.",
        ],
        0.55,
        1.4,
        12,
        4.8,
        size=20,
    )
    _footer(s, prs, next_page())

    s = _blank(prs)
    _bar(s, prs)
    _title(s, "The workspace: three panes")
    _pic(s, "ui-workspace.png", 0.5, 1.15, 8.4, 5.5)
    _caption(s, "Real UI (before a model is loaded). Top bar: INFER · model menu · theme.", 0.5, 6.7, 8.4)
    _bullets(
        s,
        [
            "3D first — look around; no tube yet.",
            "2D — IFC drawing, then Navmesh.",
            "Graph — connectivity, not path picks.",
            "Control starts collapsed — open it last.",
            "Refresh clears memory — open the file again.",
        ],
        9.1,
        1.3,
        3.8,
        5.4,
        size=15,
    )
    _footer(s, prs, next_page())

    s = _blank(prs)
    _bar(s, prs)
    _title(s, "Open a model")
    _sub(s, "Top bar → model name → Open model…  ·  or the Open model button on an empty pane.")
    _bullets(
        s,
        [
            "Accepts .ifc, .ifczip, .gml, .indoorgml.",
            "Pipeline: upload → extract → footprints → Geometry-rules graph.",
            "A large building can take minutes (furniture meshes).",
            "Watch the dialog progress and the status line.",
            "Files stay under data/ on this PC — not the cloud.",
        ],
        0.55,
        1.45,
        12,
        4.6,
        size=20,
    )
    _footer(s, prs, next_page())

    s = _blank(prs)
    _bar(s, prs)
    _title(s, "1 · 3D Viewer")
    _sub(s, "Look around first. Do not pick route pins yet — there is no blue tube until Navmesh routing.")
    _bullets(
        s,
        [
            "Orbit — drag around the building. Fly — WASD, Space up, Shift down, Ctrl faster, drag to look.",
            "IFC — real mesh. Navmesh — portals / walkable overlay (still no tube until you route).",
            "Storey filter is independent of the 2D dropdown (IFC). IndoorGML uses extruded footprints.",
            "A camera disc will appear on the 2D plan once you open that pane.",
        ],
        0.55,
        1.45,
        12.2,
        5.0,
        size=18,
    )
    _footer(s, prs, next_page())

    s = _blank(prs)
    _bar(s, prs)
    _title(s, "2 · 2D Viewer — the floorplan")
    _sub(s, "IFC tab. Same footprints the app draws. Example: Trapelo existing-conditions, Floor 2.")
    _pic(s, "plan-floor2-overview.png", 0.45, 1.25, 12.4, 5.55)
    _footer(s, prs, next_page())

    s = _blank(prs)
    _bar(s, prs)
    _title(s, "How to read the floorplan")
    _pic(s, "plan-cubicles-closeup.png", 0.4, 1.15, 8.0, 5.5)
    _bullets(
        s,
        [
            "Grey fill — rooms (walkable space).",
            "Cream — true furniture occupancy, not a convex box.",
            "Chair wells stay empty — you can walk there.",
            "Amber glyphs — IFC doors (swing/slide when known).",
            "Blue disc — 3D camera on this storey.",
            "Legend toggles layers; furniture off ≠ ignored by routing.",
        ],
        8.6,
        1.3,
        4.3,
        5.4,
        size=16,
    )
    _footer(s, prs, next_page())

    s = _blank(prs)
    _bar(s, prs)
    _title(s, "Then switch to Navmesh")
    _pic(s, "plan-spaces-only.png", 0.4, 1.2, 7.6, 5.2)
    _bullets(
        s,
        [
            "Walkable regions + door / heal / exit portals.",
            "This grid is what routing uses — not Graph nodes.",
            "Double-click a portal or a room to block (slash).",
            "N blocked · clear on the status bar.",
            "Wait if it says Recalculating navmesh…",
        ],
        8.2,
        1.35,
        4.7,
        5.3,
        size=16,
    )
    _footer(s, prs, next_page())

    s = _blank(prs)
    _bar(s, prs)
    _title(s, "Then routing — and the 3D tube")
    _sub(s, "This is the first time you should see the blue tube in the 3D Viewer.")
    _bullets(
        s,
        [
            "Route: right-click start, then end (other floor is OK).",
            "Nearest exit: right-click once.",
            "2D coloured line + 3D blue tube = the same path (~40 cm off walls, around desks).",
            "One tube per floor; no stair ramps. Long right-click clears both.",
            "Share (GLB / QR / USDZ) appears on the top bar once a path exists.",
        ],
        0.55,
        1.45,
        12.2,
        5.0,
        size=18,
    )
    _footer(s, prs, next_page())

    s = _blank(prs)
    _bar(s, prs)
    _title(s, "Then evacuation load")
    _bullets(
        s,
        [
            "Still on Navmesh. Every unblocked room walks to its nearest exit.",
            "Heat on doors and stairs; larger rooms count more (area, not a headcount file).",
            "Blocked doors/rooms change the heat; blocked rooms do not generate traffic.",
            "Worst bottlenecks — click a row to jump 2D storey and fly 3D there.",
            "A planning sketch, not a fire-engineer’s model.",
        ],
        0.55,
        1.35,
        12.2,
        5.2,
        size=18,
    )
    _footer(s, prs, next_page())

    s = _blank(prs)
    _bar(s, prs)
    _title(s, "3 · Graph Viewer")
    _sub(s, "Rooms as nodes. Most door nodes are hidden. Everyday paths: you already picked those on Navmesh.")
    _bullets(
        s,
        [
            "Geometry rules (default) — IFC plus healed doors / openings / stairs.",
            "IFC relations — authored links only; often too sparse on real exports.",
            "Those are the only two variants in the dropdown.",
            "Colours: yellow door heal, green opening, purple stair; grey = IFC. Red ring = nested parent.",
            "Right-click node/link to Remove or disable. Not the same as Navmesh block.",
        ],
        0.55,
        1.35,
        12.2,
        5.2,
        size=18,
    )
    _footer(s, prs, next_page())

    s = _blank(prs)
    _bar(s, prs)
    _title(s, "4 · Control panel")
    _sub(s, "Collapsed after ingest — open the strip on the right last.")
    _bullets(
        s,
        [
            "Filter by level / category, search by name, expand a selected row.",
            "Routing on a portal or space: Live, Live · Blocked, Removed, or Removed · Blocked.",
            "Remove / restore — takes the entity out of the live model until you restore it.",
            "Block stays on Navmesh double-click (slash). Do not mix the two up.",
        ],
        0.55,
        1.4,
        12.2,
        5.0,
        size=18,
    )
    _footer(s, prs, next_page())

    s = _blank(prs)
    _bar(s, prs)
    _title(s, "Say this in a demo")
    _bullets(
        s,
        [
            "This is a POC. Do not treat paths or exits as certified life-safety.",
            "IFC quality matters — missing rooms or doors leave gaps.",
            "Refresh loses the UI session; derived files remain on disk.",
            "2D shows one storey; the 3D tube still shows every floor on the path.",
            "If it will not route: IFC tab, missed region, blocked door/room, or IFC-only graph.",
        ],
        0.55,
        1.4,
        12.2,
        5.2,
        size=20,
    )
    _footer(s, prs, next_page())

    s = _blank(prs)
    _bar(s, prs)
    _title(s, "The walkthrough")
    _bullets(
        s,
        [
            "1. Open model… and wait for the toast. Stay in 3D — Orbit or Fly. No pins.",
            "2. 2D IFC tab → storey + Legend. Then Navmesh → regions, optional block.",
            "3. Route or Nearest exit. Point at the blue tube in 3D (one per floor if you used stairs).",
            "4. Evacuation load + bottlenecks. Then Graph Viewer.",
            "5. Open Control last. Share if you want GLB / QR.",
        ],
        0.55,
        1.4,
        12.2,
        5.2,
        size=18,
    )
    _footer(s, prs, next_page())

    try:
        prs.save(OUT)
        print("wrote", OUT)
    except PermissionError:
        fallback = OUT.with_name("INFER-user-guide-updated.pptx")
        prs.save(fallback)
        print(f"Locked {OUT.name}; wrote {fallback}")


if __name__ == "__main__":
    main()
