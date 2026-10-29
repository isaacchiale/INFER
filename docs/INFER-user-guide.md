# INFER user guide

**Word:** [INFER-user-guide.docx](INFER-user-guide.docx)

**Intelligent Navigation and Facility Environment Reasoning**

This guide is for people using the INFER workspace. It describes the **current internship proof-of-concept**, not a finished product.

INFER turns a static building file (IFC or IndoorGML) into something you can **route through**: rooms, doors, stairs, lifts, furniture obstacles, and exits. It does **not** change the original BIM file. Anything the software *guesses* (for example an extra door–room link) stays labelled as inferred.

### How to run a demo (this order)

1. **3D Viewer** — walk the BIM. Do **not** ask for a route yet (no blue tube).
2. **2D Viewer** — floorplan (IFC tab), then Navmesh, then routing (this is when the **3D tube** appears), then evacuation load.
3. **Graph Viewer** — rooms as a network.
4. **Control** — find, select, Remove / restore; Routing line shows Live / Removed / Blocked.

Everyday paths are picked on the **Navmesh** tab, not by clicking Graph nodes.

---

## 1. What you need

- A PC with **Python 3.11+** and **Node 20+**.
- The backend on `http://127.0.0.1:8000`.
- The frontend in a browser (`npm run dev` — typically `http://localhost:5173` or another Vite port).
- An **`.ifc`**, **`.ifczip`**, **`.gml`**, or **`.indoorgml`** file.

Models stay **on this machine** under `data/`. Do not upload facility IFCs to public cloud BIM tools or public AI services.

### Start the two processes

**Backend** (PowerShell):

```powershell
cd backend
.\.venv\Scripts\Activate.ps1
uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

**Frontend:**

```powershell
cd frontend
npm run dev
```

If the page loads but ingest fails, the API is usually not running. Check `http://127.0.0.1:8000/health`.

---

## 2. The workspace

Three panes sit side by side. Open or close them from the pane bar; drag the splits to resize. Closed panes stay mounted (3D and graph keep their engines) so reopening is instant.

| Pane | What it is for |
| --- | --- |
| **3D Viewer** | Orbit or fly the BIM. Optional navmesh overlay. Storey clip is independent of the 2D level (IFC models). |
| **2D Viewer** | One storey at a time: architectural plan (**IFC** tab) or walkable regions (**Navmesh** tab). |
| **Graph Viewer** | Rooms (and stairs/lifts) as a network. Most door nodes are hidden so the picture is readable. |

**Control** (right) starts **collapsed** after you open a model — a thin strip. Open it last in the demo.

**Reload the page** resets pane sizes to equal thirds and **clears the loaded model from memory**. Derived files remain on disk; you still ingest (or re-select) to populate the UI.

Light / dark theme is the sun/moon control on the top bar.

---

## 3. Open a model

1. Top bar → model name (says **No model loaded** until you have one) → **Open model…**. Empty panes also have an **Open model** button.
2. Drop a file or browse. Supported: `.ifc`, `.ifczip`, `.gml`, `.indoorgml`.

INFER then, in order:

1. Loads IFC for 3D (IndoorGML has no BIM mesh — 3D falls back to extruded room footprints).
2. Uploads the file to the backend.
3. Extracts spaces, doors, stairs, lifts, exit candidates.
4. Builds **2D footprints** (room outlines, walls, doors, furniture occupancy).
5. Builds a **connectivity graph**. After ingest the live graph is **Geometry rules** (IFC relations plus healing so sparse exports still connect).

A large building can take **one to several minutes**, especially footprints (furniture meshes). Watch the dialog and the top-bar status line.

When it finishes you should see the building in 3D and spaces on the floorplan, plus a toast with space / link counts.

---

## 4. 3D Viewer (look around first)

Stay on this pane before you pick any route pins. There is **no blue tube** until you ask for a path on the 2D Navmesh tab.

Chrome at the top of the pane:

- **IFC / Navmesh** — real BIM mesh, or a simplified portal / walkable overlay. IndoorGML has no IFC mesh; you get extruded footprints instead.
- **Storey filter** — clip which floors you see in 3D. On **IFC** models this is **independent** of the 2D storey dropdown. On IndoorGML (footprint 3D) picking a storey usually isolates the same floor in both panes.
- **Orbit** — drag to rotate around the building.
- **Fly** — WASD to move, Space up, Shift down, hold **Ctrl** to go faster, drag to look. A hint bar lists these keys.

If 3D is still starting, you will see **Starting 3D viewer…**.

A **blue camera disc** will appear on the 2D plan once you open that pane — it tracks this viewpoint (heading cone while you fly).

---

## 5. 2D Viewer — floorplan (IFC tab)

Pick the **storey** from the dropdown. The 2D plan is **one floor at a time**.

**IFC** is the architectural drawing: rooms, walls, door glyphs (swing/slide when the file provides it), stairs, cream furniture.

### Camera

- **Left-drag** — pan.
- **Scroll** — zoom.
- **Shift + scroll** — rotate the plan.
- **Fit** — frame the current storey.

### Legend

Toggle layers: spaces, walls, doors, stairs, furniture, route, **Names** (room titles on the plan). Turn furniture off if the plan is busy; **routing still treats those shapes as obstacles** when they are in the footprints.

**Left-click** a room or stair on the IFC tab to select it **only if that layer is turned on**. Hidden layers are not pickable. The status bar **N selected · clear** drops the whole selection (IFC and Navmesh) without opening Control.

### How to read the drawing

| You see | Meaning |
| --- | --- |
| Grey room fill | Walkable space from the IFC space (or heal). Holes are voids (atria). |
| Thick wall poché | Wall footprint. Doorways are punched visually. |
| Cream furniture | True occupancy of desks, screens, chairs — **not** a rubber-band box around the cubicle. Chair wells stay empty and walkable. |
| Amber door glyph | IFC door. |
| Dashed stair | Stair overlay (plan hull). |
| Blue camera disc | Where the 3D camera is looking on this storey. |

Tiny fixtures (clocks, frames) are dropped so they do not clutter routing.

---

## 6. 2D Viewer — Navmesh tab

Switch the 2D Viewer from **IFC** to **Navmesh**. You should see walkable **regions**, door / heal / exit **portals**, stairs (Legend → **Stair**, hideable like furniture), and (if the layer is on) furniture. **Names** hides room titles on both tabs.

If the bar says **Recalculating navmesh…**, wait — exclusions and first load rebuild the grids.

Everyday routing runs on this **per-storey walkability grid**, not on Graph nodes.

| You see | Meaning |
| --- | --- |
| Tinted regions | Walkable rooms on this storey. |
| Portal circles | Doors, heals, exits (kind by colour). |
| Pale fill + diagonal slash | **Blocked room** (session what-if). |
| Slash on a portal | **Blocked door / opening**. |
| Dashed / hazard stroke | Unreachable given current blocks and Removals. |

### Selection vs block (do this before or after a route)

- **Left-click** a portal or room — select after a short delay. **Left-click a stair** (when the Stair layer is on) selects it. Stairs are not session-blocked; use Control / Graph **Remove** for that.
- **Double-click a portal** — **block / unblock** that door or opening (slash on the circle).
- **Double-click a space** — **block / unblock** the **whole room** (pale fill + diagonal slash). Routes will not enter it; evacuation treats it as closed. The room is **not** Removed.

The status chip **N blocked · clear** clears all blocked doors and rooms at once. The IFC file is unchanged. **N selected · clear** is a separate chip (also on the IFC tab) and only drops highlights.

---

## 7. Routing (2D pins + 3D blue tube)

Still on **Navmesh**. This is the first time the **blue tube** should appear in 3D.

### Point to point (**Route**)

1. Choose **Route**.
2. **Right-click** a walkable spot — start pin.
3. **Right-click** another spot — end pin (can be on **another storey**; stairs/lifts bridge floors).

The **2D coloured line** and the **3D blue tube** are the same walkable path: through doors, **around furniture**, about **40 cm** off walls so it does not scrape inner corners. In a very narrow pinch it may get closer because there is no wider option.

Look back at the **3D Viewer**:

- The tube floats about **0.7 m** above the slab.
- It stays visible in **both** 3D modes (IFC mesh and 3D Navmesh overlay). Storey clip still hides floors you turned off.
- A **multi-storey** route is **one tube per floor**. Stairs and lifts are **not** drawn as ramps — you see the path on Floor A, then separately on Floor B.
- **Long right-click** on the plan clears pins, the 2D line, and the tube.
- Click **inside** a tinted region. A miss does nothing useful.

### Nearest exit (**Nearest exit**)

1. Choose **Nearest exit**.
2. **Right-click** one point.

INFER searches for the closest reachable **exit**, including via stairs to another floor. Same 2D line + 3D tube.

### Share (once a route exists)

The top bar shows **Share**:

- **GLB** download (the **blue route tube** plus rooms, or live IFC geometry if the 3D pane is open and loaded).
- On **iPhone**, **USDZ** for Quick Look / AR when offered.
- **Short-lived share link + QR** so another device on the same network can open the 3D path without installing INFER.

If the 3D pane is closed, export uses a simpler extruded-plan stand-in, not full BIM materials.

---

## 8. Evacuation load

Still on **Navmesh**, turn on **Evacuation load**.

INFER pretends every **unblocked** room walks to its nearest **building** exit (stairs are hops, not destinations) and **heats only the doors and stairs** that would carry that traffic. Room distance-to-exit is **not** painted on the plan. Larger rooms count for more than tiny ones (~area / 10 m², not a real headcount file). Rooms you **blocked** are omitted (they do not generate traffic).

- You may see **computing…** on a big building.
- Blocking a door or a room **changes the heat**.
- **Worst bottlenecks** (bottom-right, above the legend bar): ranked doors/stairs; click a row to **select** that opening, jump 2D storey, and **fly 3D** there.

This is a **planning sketch**, not a certified fire-engineering model.

---

## 9. Graph Viewer

Rooms (and stairs/lifts) as nodes, laid out by storey. **Do not pick everyday paths here** — that was Navmesh right-click.

- **Scroll** — zoom. **Drag background** — pan. **Fit** — whole graph.
- **Left-click** a space or link — select (multi-select is allowed).
- **Right-click a node** — **Remove** or restore that entity from the live graph (soft exclude). The room can still show as a ghost on the plan.
- **Right-click a link** — disable or restore (disabled links look dashed).

**Graph variant** (dropdown) — only these two:

| Variant | What it is |
| --- | --- |
| **Geometry rules** (default after ingest) | IFC plus healed door / opening / stair links. Use this while routing. |
| **IFC relations** | Only explicit IFC space-boundary relations. Often too sparse to connect a real export. |

Healed links are coloured: **yellow** door heal, **green** space opening, **purple** stair. Grey is an authored IFC relation. Nested “parent” rooms can show a **red circle** (a large space that contains smaller ones).

---

## 10. Control panel

Open the **Control** strip on the right (it is collapsed after ingest):

- Filter by **level** and **category** (region, IFC door, door heal, space heal, exit, stair/lift).
- Search names.
- See the current selection. Expand a row for details.
- **Routing** on a portal or space: **Live**, **Live · Blocked**, **Removed**, or **Removed · Blocked**.
- **Remove** or restore (same idea as Graph Viewer right-click).

Use Control when you need a door by name instead of hunting on the plan.

### Remove vs block

| Action | Where | What happens | File |
| --- | --- | --- | --- |
| **Remove** | Control or Graph right-click | Entity leaves the **live** graph / navmesh until you restore it | IFC unchanged |
| **Block** | Navmesh **double-click** | Door or **whole room** stays drawn, with a slash. Routing and evac **skip** it for this session | IFC unchanged |

Block is “this door is locked” or “this room is closed today.” Remove is “treat this stair / door as if it were not in the model.”

---

## 11. Limits (read this before a demo)

- **POC quality.** Paths, heals, and exits are for demonstration. Do not use them as the sole basis for life-safety sign-off.
- **IFC quality matters.** Missing spaces, missing doors, or furniture with no usable mesh leave gaps.
- **Refresh loses the UI session.** Re-open the model.
- **One storey on the 2D plan.** Change the dropdown to see another floor; a multi-storey *route* still draws the 2D piece on the storey you are viewing. The **3D tube** still shows every floor on the path (subject to the 3D storey filter).
- Walls on the IFC plan can still look like simple strips (hulls). Furniture uses true concave occupancy.
- A few odd furniture types may have no extractable plan outline and will not draw or block.

---

## 12. Quick recipes

**Demo run (preferred).**  
Open model → wait for toast → **3D** Orbit/Fly (no route yet) → **2D IFC** storey + Legend → **Navmesh** (regions, portals, optional block) → **Route** or **Nearest exit** (point at the **blue tube** in 3D) → **Evacuation load** → **Graph** → open **Control**.

**“Get me from this desk to the lobby.”**  
Navmesh → **Route** → right-click desk well → switch storey if needed → right-click lobby. Check the **blue tube** in 3D (one tube per floor if you crossed stairs).

**“Nearest way out from here.”**  
Navmesh → **Nearest exit** → right-click.

**“This door is locked” / “This room is closed.”**  
Navmesh → **double-click** the portal or the **space** → re-run the route or refresh evacuation load. Unblock the same way, or **N blocked · clear**.

**“This stair should not exist in the live model.”**  
Control or Graph → **Remove** the stair (not the same as a session block). Restore from Control / Graph.

**“Where would people bunch up?”**  
Navmesh → Evacuation load → read the heat and **Worst bottlenecks**.

**“Why won’t it route?”**  
You are on the IFC tab (no pins). Or the click missed a region. Or start and end are disconnected (blocked door/room, Removed entity, sparse **IFC relations** graph). Switch to **Geometry rules**, unblock, pick points inside rooms.

---

## 13. For developers (short)

| Need | Where |
| --- | --- |
| Run / API | [README.md](../README.md), [backend/README.md](../backend/README.md) |
| Graph variant internals | [graph-variants.md](graph-variants.md) |
| Graph pane internals | [graph-viewer.md](graph-viewer.md) |
| Interactive API | http://127.0.0.1:8000/docs |

---

*INFER is an internal government internship proof-of-concept. Not licensed for external distribution.*
