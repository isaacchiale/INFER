## Why

Questions about a loaded model — what was extracted, which rooms are removed, why a route was chosen, why a door or space was healed — are already answered by the deterministic code that builds the graph and the path. There is no way to ask them. A small chat popup should return those same results in words, without a paid service and without a model inventing a reason the router does not compute.

## What Changes

- Add a localhost chat API for the model that is open in the app. Each question is turned into one or more calls to the existing extract, footprint, graph, heal, and routing code. The reply is that result, rendered by our code.
- Python matches the question to one call and fills its arguments from the sentence. It does not invent the facts, the hop list, or the heal decision.
- The request carries the viewer's graph variant and the removed node and edge ids, so "removed" and "this path" match the screen.
- Explain one route by replaying `find_shortest_path` (hop cost 1, same blockages). Explain one door heal, space heal, or stair link by replaying the same picker the geometry graph uses for that element, and returning the candidates and the winner.
- Add a chat popup on the existing temporary frontend. It collapses to a handle and can be dragged. Collapsing keeps the messages. Dragging does not change the request. The popup sends the question plus that snapshot and shows the structured reply.
- The chat does not call a hosted or local language model.

## Capabilities

### New Capabilities

- `building-data-chat`: On-prem chat over one loaded model's derived data and the same route and heal functions the app already runs. Answers are the deterministic results. No paid or public model API.

### Modified Capabilities

## Impact

- Backend: new read-only chat route beside routing. It loads `entities.json`, `footprints.json`, and the selected graph variant from local derived storage, and calls the existing route and geometry-heal helpers. An IFC file is opened only for a GlobalId property lookup, and it stays cached in-process.
- Frontend: one collapsible, draggable chat popup on the current shell. It sends the open model id, the selected variant, and the current removed ids. It does not send polygons or walk polylines.
- No model server. The question is matched in this process. No IFC bytes leave the machine.
- Security: model content stays on-prem. The chat cannot modify the IFC or the derived files. Inferred edges stay labelled with their existing `method`. The popup is a view of the same localhost API.

## Non-goals

- No paid model API, hosted embeddings, or vector database.
- No cloud upload of IFC or derived JSON. No Autodesk APS.
- No answer text written or paraphrased by the language model.
- No second frontend. No chat that edits the model, compares two models, or stores transcripts off the machine.
- No change to how routes or heals are computed. Chat only reads them.
