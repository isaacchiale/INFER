## Context

See proposal.md for why. The facts already exist. Routes are `find_shortest_path` in `backend/app/services/routing.py`: every edge weight is 1, blockages are the ids the client sends. Door, space, and stair links on the geometry graph are decided in `build_geometry_graph` (`graph_geometry.py`) and stored on the edge as `method` plus `inferred`. Extracted names live in `entities.json`. Stair centreline method and height live on `footprints.json` `walk_path`. Removed rooms exist only in the viewer until a reheal. The project already forbids public model APIs for IFC content.

## Goals / Non-Goals

**Goals:**

- One read-only HTTP endpoint an external frontend can call later, plus a collapsible, draggable popup on the temporary frontend.
- The question is matched to names in the loaded model. Application code renders the tool result as the reply.
- Route and heal replies are replays of the functions the viewer already uses.

**Non-Goals:**

- Changing path cost, heal rules, or stored JSON.
- A vector index, a transcript store, or a second model provider.

## Decisions

### Python picks the operation and writes the sentence.

Python reads the question against the names already extracted for this model: a room, door, stair, or storey named in the sentence, together with the kind of thing being asked for. One word does not choose the operation. The reply uses the control-panel fields for each hit: level, live or removed, and the rooms or doors it connects. A door heal, space heal, IFC door, or exit is a connection row. A property question, or a name that exists only in the IFC file, is read with ifcopenshell. A whole-graph count is returned only when the question asks how many of something the graph or the building contains and does not name a level. Python runs the operation and renders a fixed record: a short lead sentence from a template, then the ids, methods, and counts the operation returned. That record is the HTTP response.

### Tools call the existing functions, one element at a time.

| Tool | What it returns |
|---|---|
| `list_storeys`, `find_spaces`, `find_by_name` | ids, names, storey, counts from `entities.json` |
| `element` | one entity plus footprint summary: method, area or walk height span, point count. No ring. |
| `route_explain` | `find_shortest_path` on the requested variant with the request's removed ids. Each hop's edge id and `method`. |
| `heal_explain` | For one door, space pair, or stair, the same picker `build_geometry_graph` uses (`_pick_door_spaces_oriented` / `_pick_second_space_oriented`, `_heal_space_space_interfaces`, the stair space pick). Candidates and the winner. |
| `ifc_props` | type, name, property sets for one GlobalId. The file stays open in a process cache. |

`heal_explain` does not rebuild the whole geometry graph. It runs the picker for that one element against the stored footprints. The winner must be the edge already stored. If the picker and the stored edge disagree, the reply says so and shows both. That is the deterministic check.

### The viewer sends the snapshot.

`POST /models/{id}/chat` body: `message`, `graph_variant`, `excluded_node_ids`, `excluded_edge_ids`, and optional `origin_node_id` / `destination_node_id` for the route on screen. The popup reads those from the same state the floorplan uses. The backend does not guess them.

### The chat is a popup, not a pane.

On the temporary frontend the chat is a floating popup. The operator can drag it. Collapsing it reduces it to a handle and keeps the messages already shown. Expanding restores them. Dragging and collapsing do not change the request body. Position can live in component state for the session. It is not sent to the API.

### Nothing leaves the machine.

The chat has no model endpoint and no API key. Operation results are capped (names and ids, never polygons). The IFC is read through the existing ifcopenshell use and never written.

## Risks / Trade-offs

- [A question is worded loosely] → Python matches the sentence to names in this model, including room codes and storey words such as ground floor, and reads the IFC only for a property or a name the extract does not have.
- [Heal picker is awkward to call for one door] → Extract the per-element decision from the existing helpers rather than reimplementing the rule. Disagreement with the stored edge is reported, not papered over.
- [LOWZONE IFC open is slow] → Open once per model id and reuse. Property lookup is the only tool that needs it.

## Migration Plan

Additive. Ship the endpoint and the popup. Removing them leaves routing and heal as they are. No derived-file rewrite.
