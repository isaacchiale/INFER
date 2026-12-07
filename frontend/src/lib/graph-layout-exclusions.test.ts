import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  LAYOUT_NODE_W,
  blockedEdgeIdsFromExclusions,
  buildGraphLayout,
  graphScopedToLevel,
  levelHopStoreyId,
  toDisplayGraph,
} from "./graph-layout.ts";
import type { ConnectivityGraph } from "../types/graph.ts";

function graph(partial: Partial<ConnectivityGraph> & Pick<ConnectivityGraph, "nodes" | "edges">): ConnectivityGraph {
  return {
    schema_version: "1.0",
    model_id: "t",
    variant: "geometry",
    ...partial,
  };
}

describe("blockedEdgeIdsFromExclusions", () => {
  it("expands viz-door display edges into both space_door legs", () => {
    const g = graph({
      nodes: [
        { id: "space:A", kind: "space", global_id: "A", name: "A", storey_global_id: "S1" },
        { id: "space:B", kind: "space", global_id: "B", name: "B", storey_global_id: "S1" },
        { id: "door:D", kind: "door", global_id: "D", name: "D", storey_global_id: "S1" },
      ],
      edges: [
        {
          id: "space_door:A:D:geom",
          kind: "space_door",
          source: "space:A",
          target: "door:D",
          method: "geom_door_space",
          inferred: true,
        },
        {
          id: "space_door:B:D:geom",
          kind: "space_door",
          source: "space:B",
          target: "door:D",
          method: "geom_door_space",
          inferred: true,
        },
      ],
    });

    const display = toDisplayGraph(g);
    const viz = display.edges.find((e) => e.id.startsWith("viz-door:"));
    assert.ok(viz, "expected collapsed door viz edge");

    const blocked = blockedEdgeIdsFromExclusions(g, new Set([viz.id]));
    assert.ok(blocked.includes("space_door:A:D:geom"));
    assert.ok(blocked.includes("space_door:B:D:geom"));
    assert.equal(blocked.includes(viz.id), false);
  });

  it("blocks direct space_space and shared-door bridges for the same pair", () => {
    const g = graph({
      nodes: [
        { id: "space:A", kind: "space", global_id: "A", name: "A", storey_global_id: "S1" },
        { id: "space:B", kind: "space", global_id: "B", name: "B", storey_global_id: "S1" },
        { id: "door:D", kind: "door", global_id: "D", name: "D", storey_global_id: "S1" },
      ],
      edges: [
        {
          id: "space_space:A:B:opening:O:geom",
          kind: "space_space",
          source: "space:A",
          target: "space:B",
          method: "geom_opening_space",
          inferred: true,
        },
        {
          id: "space_door:A:D:geom",
          kind: "space_door",
          source: "space:A",
          target: "door:D",
          method: "geom_door_space",
          inferred: true,
        },
        {
          id: "space_door:B:D:geom",
          kind: "space_door",
          source: "space:B",
          target: "door:D",
          method: "geom_door_space",
          inferred: true,
        },
      ],
    });

    const blocked = blockedEdgeIdsFromExclusions(
      g,
      new Set(["space_space:A:B:opening:O:geom"]),
    );
    assert.ok(blocked.includes("space_space:A:B:opening:O:geom"));
    assert.ok(blocked.includes("space_door:A:D:geom"));
    assert.ok(blocked.includes("space_door:B:D:geom"));
  });

  it("does not block unrelated door legs", () => {
    const g = graph({
      nodes: [
        { id: "space:A", kind: "space", global_id: "A", name: "A", storey_global_id: "S1" },
        { id: "space:B", kind: "space", global_id: "B", name: "B", storey_global_id: "S1" },
        { id: "space:C", kind: "space", global_id: "C", name: "C", storey_global_id: "S1" },
        { id: "door:D1", kind: "door", global_id: "D1", name: "D1", storey_global_id: "S1" },
        { id: "door:D2", kind: "door", global_id: "D2", name: "D2", storey_global_id: "S1" },
      ],
      edges: [
        {
          id: "space_door:A:D1:geom",
          kind: "space_door",
          source: "space:A",
          target: "door:D1",
          method: "geom_door_space",
          inferred: true,
        },
        {
          id: "space_door:B:D1:geom",
          kind: "space_door",
          source: "space:B",
          target: "door:D1",
          method: "geom_door_space",
          inferred: true,
        },
        {
          id: "space_door:B:D2:geom",
          kind: "space_door",
          source: "space:B",
          target: "door:D2",
          method: "geom_door_space",
          inferred: true,
        },
        {
          id: "space_door:C:D2:geom",
          kind: "space_door",
          source: "space:C",
          target: "door:D2",
          method: "geom_door_space",
          inferred: true,
        },
      ],
    });

    const display = toDisplayGraph(g);
    const ab = display.edges.find(
      (e) =>
        (e.source === "space:A" && e.target === "space:B") ||
        (e.source === "space:B" && e.target === "space:A"),
    );
    assert.ok(ab);

    const blocked = new Set(blockedEdgeIdsFromExclusions(g, new Set([ab.id])));
    assert.ok(blocked.has("space_door:A:D1:geom"));
    assert.ok(blocked.has("space_door:B:D1:geom"));
    assert.equal(blocked.has("space_door:B:D2:geom"), false);
    assert.equal(blocked.has("space_door:C:D2:geom"), false);
  });

  it("emits a separate viz-door edge for every door between the same rooms", () => {
    const g = graph({
      nodes: [
        { id: "space:A", kind: "space", global_id: "A", name: "A", storey_global_id: "S1" },
        { id: "space:B", kind: "space", global_id: "B", name: "B", storey_global_id: "S1" },
        { id: "door:D1", kind: "door", global_id: "D1", name: "D1", storey_global_id: "S1" },
        { id: "door:D2", kind: "door", global_id: "D2", name: "D2", storey_global_id: "S1" },
      ],
      edges: [
        {
          id: "space_door:A:D1",
          kind: "space_door",
          source: "space:A",
          target: "door:D1",
          method: "ifc_rel_space_boundary",
          inferred: false,
        },
        {
          id: "space_door:B:D1",
          kind: "space_door",
          source: "space:B",
          target: "door:D1",
          method: "ifc_rel_space_boundary",
          inferred: false,
        },
        {
          id: "space_door:A:D2",
          kind: "space_door",
          source: "space:A",
          target: "door:D2",
          method: "ifc_rel_space_boundary",
          inferred: false,
        },
        {
          id: "space_door:B:D2",
          kind: "space_door",
          source: "space:B",
          target: "door:D2",
          method: "ifc_rel_space_boundary",
          inferred: false,
        },
      ],
    });

    const display = toDisplayGraph(g);
    const abDoors = display.edges.filter(
      (e) =>
        e.id.startsWith("viz-door:") &&
        ((e.source === "space:A" && e.target === "space:B") ||
          (e.source === "space:B" && e.target === "space:A")),
    );
    assert.equal(abDoors.length, 2);
    const ids = abDoors.map((e) => e.id).sort();
    assert.deepEqual(ids, [
      "viz-door:door:D1:space:A:space:B",
      "viz-door:door:D2:space:A:space:B",
    ]);
  });
});

describe("graphScopedToLevel", () => {
  it("keeps this level and replaces the other level's room with a stair chip", () => {
    const g = graph({
      nodes: [
        { id: "space:A", kind: "space", global_id: "A", name: "A", storey_global_id: "S1" },
        { id: "space:B", kind: "space", global_id: "B", name: "B", storey_global_id: "S2" },
        { id: "stair:ST", kind: "stair", global_id: "ST", name: "Stair", storey_global_id: "S1" },
      ],
      edges: [
        {
          id: "e1",
          kind: "vertical",
          source: "stair:ST",
          target: "space:A",
          method: "geom_stair_space",
          inferred: true,
        },
        {
          id: "e2",
          kind: "vertical",
          source: "stair:ST",
          target: "space:B",
          method: "geom_stair_space",
          inferred: true,
        },
      ],
    });
    const { graph: sliced, hops } = graphScopedToLevel(g, "S1", [
      { id: "S1", label: "Level 1", elevation: 0 },
      { id: "S2", label: "Level 2", elevation: 3 },
    ]);
    assert.deepEqual(
      sliced.nodes.map((n) => n.id).sort(),
      ["space:A", "stair:ST"],
    );
    assert.equal(sliced.edges.length, 1);
    assert.equal(sliced.edges[0]!.target, "space:A");
    assert.equal(hops.length, 1);
    assert.equal(hops[0]!.label, "↑ Level 2");
    assert.equal(levelHopStoreyId(hops[0]!.id), "S2");
  });
});

describe("buildGraphLayout", () => {
  it("packs several groups into one cloud without throwing", () => {
    const spaces = ["A", "B", "C", "D", "E", "F"].map((id) => ({
      id: `space:${id}`,
      kind: "space" as const,
      global_id: id,
      name: id,
      storey_global_id: "S1",
    }));
    const g = graph({
      nodes: [
        ...spaces,
        { id: "stair:ST", kind: "stair", global_id: "ST", name: "Stair", storey_global_id: "S1" },
      ],
      edges: [
        {
          id: "space_space:A:B:opening:O:geom",
          kind: "space_space",
          source: "space:A",
          target: "space:B",
          method: "geom_opening_space",
          inferred: true,
        },
      ],
    });
    const layout = buildGraphLayout(g, [{ id: "S1", label: "Level 1", elevation: 0 }]);
    const rooms = layout.nodes.filter((n) => n.kind === "space");
    const stair = layout.nodes.find((n) => n.kind === "stair");
    assert.equal(rooms.length, 6);
    for (const room of rooms) {
      assert.equal(Number.isFinite(room.x), true);
      assert.equal(Number.isFinite(room.y), true);
    }
    assert.ok(stair);
    const right = Math.max(...rooms.map((n) => n.x));
    assert.ok(stair.x > right);

    const cx = (n: { x: number; w: number }) => n.x + n.w / 2;
    const cy = (n: { y: number; h: number }) => n.y + n.h / 2;
    const pair = rooms.filter((n) => n.id === "space:A" || n.id === "space:B");
    const pairX = pair.reduce((sum, n) => sum + cx(n), 0) / pair.length;
    const allX = rooms.reduce((sum, n) => sum + cx(n), 0) / rooms.length;
    assert.ok(pairX > allX, "largest group sits on the right side of the cloud");
    for (let i = 0; i < rooms.length; i++) {
      for (let j = i + 1; j < rooms.length; j++) {
        const gap = Math.hypot(cx(rooms[i]!) - cx(rooms[j]!), cy(rooms[i]!) - cy(rooms[j]!));
        assert.ok(gap >= LAYOUT_NODE_W - 1, `rooms overlap: ${rooms[i]!.id} ${rooms[j]!.id}`);
      }
    }
  });

  it("fills one circle with the largest group on the right", () => {
    const linked = ["A", "B", "C", "D", "E", "F", "G", "H"];
    const loose = Array.from({ length: 18 }, (_, i) => `I${i}`);
    const spaces = [...linked, ...loose].map((id) => ({
      id: `space:${id}`,
      kind: "space" as const,
      global_id: id,
      name: id,
      storey_global_id: "S1",
    }));
    const edges = linked.slice(0, -1).map((id, i) => ({
      id: `space_space:${id}:${linked[i + 1]}:opening:O:geom`,
      kind: "space_space" as const,
      source: `space:${id}`,
      target: `space:${linked[i + 1]}`,
      method: "geom_opening_space" as const,
      inferred: true,
    }));
    const layout = buildGraphLayout(
      graph({ nodes: spaces, edges }),
      [{ id: "S1", label: "Level 1", elevation: 0 }],
    );
    const rooms = layout.nodes.filter((n) => n.kind === "space");
    const cx = (n: { x: number; w: number }) => n.x + n.w / 2;
    const cy = (n: { y: number; h: number }) => n.y + n.h / 2;
    let minX = Infinity;
    let maxX = -Infinity;
    let minY = Infinity;
    let maxY = -Infinity;
    for (const room of rooms) {
      minX = Math.min(minX, room.x);
      maxX = Math.max(maxX, room.x + room.w);
      minY = Math.min(minY, room.y);
      maxY = Math.max(maxY, room.y + room.h);
    }
    const midX = (minX + maxX) / 2;
    const midY = (minY + maxY) / 2;
    const extents = [maxX - midX, midX - minX, maxY - midY, midY - minY];
    const maxE = Math.max(...extents);
    const minE = Math.min(...extents);
    assert.ok(
      minE > maxE * 0.72,
      `outline not circular: ${extents.map((n) => n.toFixed(0)).join(",")}`,
    );

    const linkedRooms = rooms.filter((n) => linked.some((id) => n.id === `space:${id}`));
    const linkedX = linkedRooms.reduce((sum, n) => sum + cx(n), 0) / linkedRooms.length;
    const allX = rooms.reduce((sum, n) => sum + cx(n), 0) / rooms.length;
    assert.ok(linkedX > allX, "largest group sits on the right side of the circle");

    for (let i = 0; i < rooms.length; i++) {
      for (let j = i + 1; j < rooms.length; j++) {
        const gap = Math.hypot(cx(rooms[i]!) - cx(rooms[j]!), cy(rooms[i]!) - cy(rooms[j]!));
        assert.ok(gap >= LAYOUT_NODE_W - 1, `rooms overlap: ${rooms[i]!.id} ${rooms[j]!.id}`);
      }
      let nearest = Infinity;
      for (let j = 0; j < rooms.length; j++) {
        if (i === j) continue;
        nearest = Math.min(
          nearest,
          Math.hypot(cx(rooms[i]!) - cx(rooms[j]!), cy(rooms[i]!) - cy(rooms[j]!)),
        );
      }
      assert.ok(
        nearest < LAYOUT_NODE_W * 3,
        `room left with a large gap: ${rooms[i]!.id} ${nearest.toFixed(0)}`,
      );
    }
  });

  it("mixes pairs and isolated rooms around the big group", () => {
    const linked = ["A", "B", "C", "D", "E", "F", "G", "H"];
    const pairs = ["P0", "Q0", "P1", "Q1", "P2", "Q2", "P3", "Q3"];
    const loose = Array.from({ length: 12 }, (_, i) => `I${i}`);
    const spaces = [...linked, ...pairs, ...loose].map((id) => ({
      id: `space:${id}`,
      kind: "space" as const,
      global_id: id,
      name: id,
      storey_global_id: "S1",
    }));
    const edges = [
      ...linked.slice(0, -1).map((id, i) => ({
        id: `space_space:${id}:${linked[i + 1]}:opening:O:geom`,
        kind: "space_space" as const,
        source: `space:${id}`,
        target: `space:${linked[i + 1]}`,
        method: "geom_opening_space" as const,
        inferred: true,
      })),
      ...[0, 1, 2, 3].map((i) => ({
        id: `space_space:P${i}:Q${i}:opening:O:geom`,
        kind: "space_space" as const,
        source: `space:P${i}`,
        target: `space:Q${i}`,
        method: "geom_opening_space" as const,
        inferred: true,
      })),
    ];
    const layout = buildGraphLayout(
      graph({ nodes: spaces, edges }),
      [{ id: "S1", label: "Level 1", elevation: 0 }],
    );
    const rooms = layout.nodes.filter((n) => n.kind === "space");
    const cx = (n: { x: number; w: number }) => n.x + n.w / 2;
    const cy = (n: { y: number; h: number }) => n.y + n.h / 2;
    const mean = (list: typeof rooms) => ({
      x: list.reduce((sum, n) => sum + cx(n), 0) / list.length,
      y: list.reduce((sum, n) => sum + cy(n), 0) / list.length,
    });
    const pairRooms = rooms.filter((n) => pairs.some((id) => n.id === `space:${id}`));
    const isoRooms = rooms.filter((n) => loose.some((id) => n.id === `space:${id}`));
    const pairAt = mean(pairRooms);
    const isoAt = mean(isoRooms);
    let minX = Infinity;
    let maxX = -Infinity;
    let minY = Infinity;
    let maxY = -Infinity;
    for (const room of rooms) {
      minX = Math.min(minX, room.x);
      maxX = Math.max(maxX, room.x + room.w);
      minY = Math.min(minY, room.y);
      maxY = Math.max(maxY, room.y + room.h);
    }
    const spanX = maxX - minX;
    const spanY = maxY - minY;
    assert.ok(
      Math.abs(pairAt.x - isoAt.x) < spanX * 0.35,
      `pairs and isolates split left-right: ${(pairAt.x - isoAt.x).toFixed(0)} of ${spanX.toFixed(0)}`,
    );
    assert.ok(
      Math.abs(pairAt.y - isoAt.y) < spanY * 0.35,
      `pairs and isolates split up-down: ${(pairAt.y - isoAt.y).toFixed(0)} of ${spanY.toFixed(0)}`,
    );
  });

  it("keeps a small floor tucked against the main group", () => {
    const linked = ["A", "B", "C", "D", "E"];
    const loose = ["I0", "I1", "I2"];
    const spaces = [...linked, ...loose].map((id) => ({
      id: `space:${id}`,
      kind: "space" as const,
      global_id: id,
      name: id,
      storey_global_id: "S1",
    }));
    const edges = linked.slice(0, -1).map((id, i) => ({
      id: `space_space:${id}:${linked[i + 1]}:opening:O:geom`,
      kind: "space_space" as const,
      source: `space:${id}`,
      target: `space:${linked[i + 1]}`,
      method: "geom_opening_space" as const,
      inferred: true,
    }));
    const layout = buildGraphLayout(
      graph({ nodes: spaces, edges }),
      [{ id: "S1", label: "Level 1", elevation: 0 }],
    );
    const rooms = layout.nodes.filter((n) => n.kind === "space");
    const cx = (n: { x: number; w: number }) => n.x + n.w / 2;
    const cy = (n: { y: number; h: number }) => n.y + n.h / 2;
    for (const id of loose) {
      const room = rooms.find((n) => n.id === `space:${id}`)!;
      let nearest = Infinity;
      for (const other of rooms) {
        if (other.id === room.id) continue;
        nearest = Math.min(nearest, Math.hypot(cx(room) - cx(other), cy(room) - cy(other)));
      }
      assert.ok(
        nearest < LAYOUT_NODE_W * 2.2,
        `${id} is floating ${nearest.toFixed(0)}px from the group`,
      );
    }
  });

  it("rounds a floor that is one linked group into a circle", () => {
    const ids = Array.from({ length: 14 }, (_, i) => `N${i}`);
    const spaces = ids.map((id) => ({
      id: `space:${id}`,
      kind: "space" as const,
      global_id: id,
      name: id,
      storey_global_id: "S1",
    }));
    const edges = ids.slice(0, -1).map((id, i) => ({
      id: `space_space:${id}:${ids[i + 1]}:opening:O:geom`,
      kind: "space_space" as const,
      source: `space:${id}`,
      target: `space:${ids[i + 1]}`,
      method: "geom_opening_space" as const,
      inferred: true,
    }));
    const layout = buildGraphLayout(
      graph({ nodes: spaces, edges }),
      [{ id: "S1", label: "Level 1", elevation: 0 }],
    );
    const rooms = layout.nodes.filter((n) => n.kind === "space");
    let minX = Infinity;
    let maxX = -Infinity;
    let minY = Infinity;
    let maxY = -Infinity;
    for (const room of rooms) {
      minX = Math.min(minX, room.x);
      maxX = Math.max(maxX, room.x + room.w);
      minY = Math.min(minY, room.y);
      maxY = Math.max(maxY, room.y + room.h);
    }
    const midX = (minX + maxX) / 2;
    const midY = (minY + maxY) / 2;
    const extents = [maxX - midX, midX - minX, maxY - midY, midY - minY];
    const maxE = Math.max(...extents);
    const minE = Math.min(...extents);
    assert.ok(
      minE > maxE * 0.72,
      `one group is not circular: ${extents.map((n) => n.toFixed(0)).join(",")}`,
    );
  });
});
