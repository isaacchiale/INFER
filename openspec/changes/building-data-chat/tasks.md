## 1. Question matching

- [x] 1.1 Match each question to one operation in this process. Do not call a language model.
- [x] 1.2 A question the files cannot answer returns the fixed no-answer sentence.
- [x] 1.3 The chat setup docs describe that matching. No model server to install.

## 2. Lookups

- [x] 2.1 Implement `list_storeys`, `find_spaces`, `find_by_name`, and `element` over `entities.json` and `footprints.json`, returning ids, names, walk method, and height span
- [x] 2.2 Assert the lookup payloads contain no polygon rings and no walk polylines
- [x] 2.3 Implement `ifc_props` for one GlobalId from a process-cached local IFC open, and assert the file bytes are unchanged

## 3. Deterministic route and heal answers

- [x] 3.1 Implement `route_explain` by calling `find_shortest_path` with the request's variant and removed ids, and render each hop's edge id and method
- [x] 3.2 Test that the hop list equals the route API for the same origin, destination, variant, and removed ids
- [x] 3.3 Implement `heal_explain` for one door, one space pair, and one stair by calling the same pickers `build_geometry_graph` uses, and return candidates plus the winner
- [x] 3.4 Test that the winner matches the stored geometry-graph edge, and that a disagreement is reported rather than overwritten

## 4. Reply rendering

- [x] 4.1 Render each tool result with a fixed template in application code. The model receives no second turn
- [x] 4.2 Test the renderer with a tool result and no model process: ids, methods, and counts in the reply match the tool result exactly
- [x] 4.3 When the model names no tool or a tool returns nothing, the reply says the data does not contain an answer

## 5. Chat endpoint

- [x] 5.1 Add `POST /models/{id}/chat` taking the message, graph variant, excluded node ids, excluded edge ids, and optional route endpoints
- [x] 5.2 Pass that snapshot into `route_explain` unchanged. A test with one removed room returns the path that excludes it
- [x] 5.3 Assert a chat request leaves the IFC and the derived JSON byte-for-byte unchanged

## 6. Popup

- [x] 6.1 Add a floating chat popup on the existing temporary frontend that posts the open model, the variant on screen, the removed ids, and the current route endpoints
- [x] 6.2 The popup collapses to a handle and can be dragged. Collapsing keeps the messages. Dragging does not add the position to the request
- [x] 6.3 Show the structured reply, including the local-model-unavailable error, without sending polygons or walk paths
