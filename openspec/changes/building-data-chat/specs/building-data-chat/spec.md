## Purpose

Lets an operator ask about the open model and receive the same facts the app already computed: extracted entities, removed rooms, the selected route, and why a door, space, or stair link was healed. The wording of a question is matched in this process. The answer itself is that computation.

## ADDED Requirements

### Requirement: Answers come from the deterministic result
The system MUST answer a question about a stored model from persisted derived data and from the same route and geometry-heal computations the app uses for the viewer. The reply body MUST be produced by application code from those results. The reply MUST be that computation. The system MUST NOT call a language model to write, rewrite, or fill in facts, identifiers, hop lists, costs, or heal decisions.

#### Scenario: Route question matches the router
- **WHEN** a client asks why the current path was chosen and supplies the origin, destination, graph variant, and removed ids that the viewer used
- **THEN** the reply lists the same node sequence the route API returns for that input, and each hop names the stored edge method

#### Scenario: Heal question matches the heal
- **WHEN** a client asks why a door, a space pair, or a stair was linked on the geometry graph
- **THEN** the reply names the candidates the heal considered for that element and the one it kept, using the same rule the geometry graph build uses

#### Scenario: Unknown question stays empty
- **WHEN** no lookup or computation covers the question
- **THEN** the reply says the data does not contain an answer and does not invent one

### Requirement: No language model
Interpreting a question MUST run in this process. The system MUST NOT send the question, the IFC, or any derived JSON to a language model, paid or local.

#### Scenario: A count question
- **WHEN** a client asks how many rooms are in the open model
- **THEN** the reply is the count from the stored spaces, and no model request is made

### Requirement: Viewer snapshot is part of the question
A chat request MUST name the model, the graph variant the viewer is showing, and the node and edge ids the viewer has removed. Route and removal answers MUST use that snapshot. Removal state MUST NOT be read from a default of "nothing removed" when the client sent a non-empty set.

#### Scenario: Removed room changes the path
- **WHEN** the same origin and destination are asked twice, and only the second request lists a room as removed
- **THEN** the second reply is the path computed with that room excluded, and it names the removed id

### Requirement: Lookups stay on derived data and one element
The system MUST be able to answer, for the open model, which storeys, spaces, doors, stairs, and lifts were extracted, and the walk method and height span of a stair. A property-set lookup MUST be by one GlobalId against the stored IFC. Replies MUST cite GlobalIds and MUST NOT include footprint polygons or walk polylines.

#### Scenario: Stair walk summary
- **WHEN** a client asks how a named stair's walking line was produced
- **THEN** the reply includes that stair's GlobalId, its stored walk method, and the height span of the walk, and omits the walk points

#### Scenario: One element from the IFC
- **WHEN** a client asks for the properties of one GlobalId
- **THEN** the reply includes that element's type, name, and property sets from the local IFC, and the source IFC file is unchanged

### Requirement: Chat is a collapsible draggable popup
On the temporary frontend the chat MUST be a floating popup. The operator MUST be able to collapse it to a handle and drag it. Collapsing MUST keep the messages already shown. Dragging and collapsing MUST NOT change the model, graph variant, removed ids, or route endpoints sent with the next question.

#### Scenario: Collapse keeps the thread
- **WHEN** the operator collapses the popup after at least one reply and then expands it
- **THEN** the same messages are still shown

#### Scenario: Drag does not change the question
- **WHEN** the operator drags the popup and then asks a question
- **THEN** the request still carries the model, variant, and removed ids from the viewer, and does not include the popup position

### Requirement: Chat is read-only
A chat request MUST NOT create, modify, or delete the source IFC or any derived file.

#### Scenario: Question does not write
- **WHEN** a client sends any chat question for a model
- **THEN** the stored IFC and the derived JSON for that model are byte-for-byte unchanged
