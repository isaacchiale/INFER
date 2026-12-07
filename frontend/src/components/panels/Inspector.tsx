import { useEffect, useMemo, useRef, useState } from "react";
import { ChevronDown, ChevronRight, Search, SlidersHorizontal, X } from "lucide-react";
import { useModelData, useViewport } from "@/state/infer-store";
import { toDisplayGraph } from "@/lib/graph-layout";
import { doorIdFromVizEdge } from "@/lib/navmesh";
import { toast } from "sonner";
import { toastExclusionToggle, exclusionNodeLabel } from "@/lib/exclusion-toast";
import { LIST_ROW_HOVER } from "@/lib/floating-panel";
import { cn } from "@/lib/utils";
import type { EntitiesExtract } from "@/api/models";
import type { FootprintsDocument, SpaceFootprint } from "@/types/footprints";
import type { ConnectivityGraph } from "@/types/graph";

const TRAY_W = 300;

type BrowseSection =
  | "all"
  | "region"
  | "ifc_door"
  | "door_heal"
  | "space_heal"
  | "exit"
  | "stair";

type SpaceItem = {
  kind: "space";
  rawId: string;
  globalId: string;
  footprint: SpaceFootprint | null;
  entity: EntitiesExtract["spaces"][number] | null;
  connectedLinkNames: string[];
};

type PortalItem = {
  kind: "portal";
  rawId: string;
  portalId: string;
  portalKind: "door" | "space" | "exit" | "vertical";
  inferred: boolean;
  doorName: string | null;
  doorGlobalId: string | null;
  spaceAName: string;
  spaceBName: string | null;
  connectedSpaceNames: string[];
  storeyName: string | null;
};

type ConnectorItem = {
  kind: "connector";
  rawId: string;
  connectorKind: "stair" | "lift";
  globalId: string;
  name: string;
  storeyIds: string[];
  storeyNames: string[];
  connectedSpaceNames: string[];
};

type SelectableItem = SpaceItem | PortalItem | ConnectorItem;

type CatalogRow = {
  rawId: string;
  title: string;
  subtitle: string;
  kindLabel: string;
  removed: boolean;
};

function spaceLabel(footprints: FootprintsDocument | null, spaceId: string): string {
  const gid = spaceId.startsWith("space:") ? spaceId.slice("space:".length) : spaceId;
  const space = footprints?.spaces.find((s) => s.global_id === gid);
  return space?.name || gid;
}

function storeyNameForSpace(
  footprints: FootprintsDocument | null,
  spaceId: string,
): string | null {
  const gid = spaceId.startsWith("space:") ? spaceId.slice("space:".length) : spaceId;
  const space = footprints?.spaces.find((s) => s.global_id === gid);
  const storeyId = space?.storey_global_id;
  if (!storeyId) return null;
  return footprints?.storeys?.find((s) => s.global_id === storeyId)?.name ?? null;
}

function spaceIdsTouchingDoor(graph: ConnectivityGraph, doorId: string): string[] {
  const ids: string[] = [];
  for (const edge of graph.edges) {
    const door =
      edge.source.startsWith("door:")
        ? edge.source
        : edge.target.startsWith("door:")
          ? edge.target
          : null;
    const space =
      edge.source.startsWith("space:")
        ? edge.source
        : edge.target.startsWith("space:")
          ? edge.target
          : null;
    if (door === doorId && space && !ids.includes(space)) ids.push(space);
  }
  return ids;
}

type DisplayEdge = ReturnType<typeof toDisplayGraph>["edges"][number];

/**
 * Built once per catalog pass. Without it, every link called `toDisplayGraph`
 * and then scanned every space — on LOWZONE that is the whole building,
 * once per link, on the remove click.
 */
type PortalResolveCache = {
  edgeById: Map<string, DisplayEdge>;
  spaceNameById: Map<string, string>;
  storeyNameBySpaceId: Map<string, string | null>;
  storeyIdBySpaceId: Map<string, string | null>;
  doorByGid: Map<string, NonNullable<FootprintsDocument["doors"]>[number]>;
  spacesByDoor: Map<string, string[]>;
};

function portalResolveCache(
  footprints: FootprintsDocument | null,
  graph: ConnectivityGraph | null,
  display: ReturnType<typeof toDisplayGraph> | null,
): PortalResolveCache {
  const storeyNames = new Map<string, string>();
  for (const storey of footprints?.storeys ?? []) {
    storeyNames.set(storey.global_id, storey.name || "Unknown level");
  }
  const spaceNameById = new Map<string, string>();
  const storeyNameBySpaceId = new Map<string, string | null>();
  const storeyIdBySpaceId = new Map<string, string | null>();
  for (const space of footprints?.spaces ?? []) {
    const id = `space:${space.global_id}`;
    spaceNameById.set(id, space.name || space.global_id);
    storeyIdBySpaceId.set(id, space.storey_global_id ?? null);
    storeyNameBySpaceId.set(
      id,
      space.storey_global_id ? (storeyNames.get(space.storey_global_id) ?? null) : null,
    );
  }
  const doorByGid = new Map<string, NonNullable<FootprintsDocument["doors"]>[number]>();
  for (const door of footprints?.doors ?? []) doorByGid.set(door.global_id, door);
  const edgeById = new Map<string, DisplayEdge>();
  for (const edge of display?.edges ?? []) edgeById.set(edge.id, edge);
  const spacesByDoor = new Map<string, string[]>();
  if (graph) {
    for (const edge of graph.edges) {
      const doorId = edge.source.startsWith("door:")
        ? edge.source
        : edge.target.startsWith("door:")
          ? edge.target
          : null;
      const spaceId = edge.source.startsWith("space:")
        ? edge.source
        : edge.target.startsWith("space:")
          ? edge.target
          : null;
      if (!doorId || !spaceId) continue;
      const list = spacesByDoor.get(doorId);
      if (list) {
        if (!list.includes(spaceId)) list.push(spaceId);
      } else {
        spacesByDoor.set(doorId, [spaceId]);
      }
    }
  }
  return {
    edgeById,
    spaceNameById,
    storeyNameBySpaceId,
    storeyIdBySpaceId,
    doorByGid,
    spacesByDoor,
  };
}

function resolvePortalItem(
  rawId: string,
  footprints: FootprintsDocument | null,
  graph: ConnectivityGraph | null,
  cache?: PortalResolveCache,
): PortalItem | null {
  if (!rawId.startsWith("portal:")) return null;
  const portalId = rawId.slice("portal:".length);

  const exitMatch = /^viz-exit:door:([^:]+):space:(.+)$/.exec(portalId);
  if (exitMatch) {
    const doorGid = exitMatch[1]!;
    const spaceId = `space:${exitMatch[2]!}`;
    const door = cache
      ? (cache.doorByGid.get(doorGid) ?? null)
      : (footprints?.doors.find((d) => d.global_id === doorGid) ?? null);
    const spaceAName = cache
      ? (cache.spaceNameById.get(spaceId) ?? spaceId.slice("space:".length))
      : spaceLabel(footprints, spaceId);
    return {
      kind: "portal",
      rawId,
      portalId,
      portalKind: "exit",
      inferred: false,
      doorName: door?.name || null,
      doorGlobalId: doorGid,
      spaceAName,
      spaceBName: null,
      connectedSpaceNames: [spaceAName, "Exterior"],
      storeyName: cache
        ? (cache.storeyNameBySpaceId.get(spaceId) ?? null)
        : storeyNameForSpace(footprints, spaceId),
    };
  }

  if (!graph && !cache) return null;
  const edge = cache
    ? cache.edgeById.get(portalId)
    : graph
      ? toDisplayGraph(graph).edges.find((e) => e.id === portalId)
      : undefined;
  if (!edge) return null;

  const nameOf = (spaceId: string) =>
    cache
      ? (cache.spaceNameById.get(spaceId) ?? spaceId.replace(/^space:/, ""))
      : spaceLabel(footprints, spaceId);
  const storeyOf = (spaceId: string) =>
    cache
      ? (cache.storeyNameBySpaceId.get(spaceId) ?? null)
      : storeyNameForSpace(footprints, spaceId);

  if (edge.kind === "vertical") {
    const spaceAName = nameOf(edge.source);
    const spaceBName = nameOf(edge.target);
    return {
      kind: "portal",
      rawId,
      portalId,
      portalKind: "vertical",
      inferred: Boolean(edge.inferred),
      doorName: null,
      doorGlobalId: null,
      spaceAName,
      spaceBName,
      connectedSpaceNames: [spaceAName, spaceBName],
      storeyName: storeyOf(edge.source),
    };
  }

  const portalKind: PortalItem["portalKind"] =
    edge.kind === "space_door" || edge.id.startsWith("viz-door:") || Boolean(edge.collapsed)
      ? "door"
      : "space";
  const doorNodeId = doorIdFromVizEdge(edge.id);
  const doorGid = doorNodeId?.slice("door:".length) ?? null;
  const door = doorGid
    ? cache
      ? (cache.doorByGid.get(doorGid) ?? null)
      : (footprints?.doors.find((d) => d.global_id === doorGid) ?? null)
    : null;
  const inferred =
    Boolean(edge.inferred) ||
    edge.method === "geom_door_space" ||
    edge.method === "geom_opening_space" ||
    (portalKind === "door" && edge.method !== "ifc_rel_space_boundary");

  const spaceAName = nameOf(edge.source);
  const spaceBName = nameOf(edge.target);
  const doorSpaceIds =
    doorNodeId == null
      ? []
      : cache
        ? (cache.spacesByDoor.get(doorNodeId) ?? [])
        : graph
          ? spaceIdsTouchingDoor(graph, doorNodeId)
          : [];
  const doorSpaceNames = doorSpaceIds.map((id) => nameOf(id));
  const connectedSpaceNames = (doorSpaceNames.length ? doorSpaceNames : [spaceAName, spaceBName])
    .filter(Boolean)
    .filter((name, i, all) => all.indexOf(name) === i)
    .sort((a, b) => a.localeCompare(b));

  return {
    kind: "portal",
    rawId,
    portalId,
    portalKind,
    inferred,
    doorName: door?.name || null,
    doorGlobalId: doorGid,
    spaceAName,
    spaceBName,
    connectedSpaceNames,
    storeyName: storeyOf(edge.source),
  };
}

function portalTitle(item: PortalItem): string {
  if (item.doorName) return item.doorName;
  if (item.portalKind === "exit") return "Exit portal";
  if (item.portalKind === "space") return "Space portal";
  if (item.portalKind === "vertical") return "Vertical link";
  return "Door portal";
}

function portalKindLabel(item: PortalItem): string {
  if (item.portalKind === "exit") return "Exit";
  if (item.portalKind === "space") return "Space heal";
  if (item.portalKind === "vertical") return "Stair / lift";
  return item.inferred ? "Door heal" : "IFC door";
}

function portalBrowseSection(item: PortalItem): BrowseSection | "vertical" {
  if (item.portalKind === "exit") return "exit";
  if (item.portalKind === "space") return "space_heal";
  if (item.portalKind === "vertical") return "vertical";
  return item.inferred ? "door_heal" : "ifc_door";
}

function listExitPortalIds(graph: ConnectivityGraph | null): string[] {
  if (!graph) return [];
  const spacesByDoor = new Map<string, string[]>();
  for (const edge of graph.edges) {
    if (edge.kind !== "space_door") continue;
    const doorId = edge.source.startsWith("door:")
      ? edge.source
      : edge.target.startsWith("door:")
        ? edge.target
        : null;
    const spaceId = edge.source.startsWith("space:")
      ? edge.source
      : edge.target.startsWith("space:")
        ? edge.target
        : null;
    if (!doorId || !spaceId) continue;
    const list = spacesByDoor.get(doorId) ?? [];
    if (!list.includes(spaceId)) list.push(spaceId);
    spacesByDoor.set(doorId, list);
  }
  const out: string[] = [];
  for (const [doorId, spaces] of spacesByDoor) {
    if (spaces.length !== 1) continue;
    out.push(`viz-exit:${doorId}:${spaces[0]!}`);
  }
  return out;
}

function matchesQuery(q: string, ...parts: Array<string | null | undefined>): boolean {
  if (!q) return true;
  const hay = parts.filter(Boolean).join(" ").toLowerCase();
  return hay.includes(q);
}

function storeyNameById(
  footprints: FootprintsDocument | null,
  entities: EntitiesExtract | null,
  storeyId: string | null,
): string | null {
  if (!storeyId) return null;
  const storeys = footprints?.storeys ?? entities?.storeys ?? [];
  return storeys.find((s) => s.global_id === storeyId)?.name ?? null;
}

function resolveConnectorItem(
  rawId: string,
  footprints: FootprintsDocument | null,
  graph: ConnectivityGraph | null,
  entities: EntitiesExtract | null,
): ConnectorItem | null {
  const connectorKind: ConnectorItem["connectorKind"] | null = rawId.startsWith("stair:")
    ? "stair"
    : rawId.startsWith("lift:")
      ? "lift"
      : null;
  if (!connectorKind) return null;
  const prefix = `${connectorKind}:`;
  const globalId = rawId.startsWith(prefix) ? rawId.slice(prefix.length) : rawId;
  const nodeId = `${connectorKind}:${globalId}`;
  const node = graph?.nodes.find((n) => n.id === nodeId || n.global_id === globalId) ?? null;
  const fp = (footprints?.stairs ?? []).filter((s) => s.global_id === globalId);
  const entity =
    connectorKind === "stair"
      ? (entities?.stairs.find((s) => s.global_id === globalId) ?? null)
      : (entities?.lifts.find((s) => s.global_id === globalId) ?? null);
  if (!node && !fp.length && !entity) return null;

  const spaceIds: string[] = [];
  if (graph) {
    for (const edge of graph.edges) {
      if (edge.kind !== "vertical") continue;
      const spaceId =
        edge.source === nodeId && edge.target.startsWith("space:")
          ? edge.target
          : edge.target === nodeId && edge.source.startsWith("space:")
            ? edge.source
            : null;
      if (spaceId && !spaceIds.includes(spaceId)) spaceIds.push(spaceId);
    }
  }

  const storeyIds: string[] = [];
  const pushStorey = (id: string | null | undefined) => {
    if (id && !storeyIds.includes(id)) storeyIds.push(id);
  };
  pushStorey(node?.storey_global_id);
  for (const s of fp) pushStorey(s.storey_global_id);
  for (const spaceId of spaceIds) {
    const gid = spaceId.slice("space:".length);
    pushStorey(footprints?.spaces.find((s) => s.global_id === gid)?.storey_global_id);
  }

  const storeyNames = storeyIds
    .map((id) => storeyNameById(footprints, entities, id) ?? id)
    .sort((a, b) => a.localeCompare(b));
  const connectedSpaceNames = spaceIds
    .map((id) => spaceLabel(footprints, id))
    .filter((name, i, all) => all.indexOf(name) === i)
    .sort((a, b) => a.localeCompare(b));

  return {
    kind: "connector",
    rawId: nodeId,
    connectorKind,
    globalId,
    name: node?.name?.trim() || fp[0]?.name?.trim() || entity?.name?.trim() || globalId,
    storeyIds,
    storeyNames,
    connectedSpaceNames,
  };
}

function spaceConnectionLabels(
  spaceId: string,
  footprints: FootprintsDocument | null,
  graph: ConnectivityGraph | null,
  edges: DisplayEdge[],
  cache: PortalResolveCache,
  exitIds: string[],
): string[] {
  if (!graph) return [];
  const labels: string[] = [];
  const seen = new Set<string>();
  const push = (label: string) => {
    if (!label || seen.has(label)) return;
    seen.add(label);
    labels.push(label);
  };

  for (const edge of edges) {
    if (edge.kind === "vertical") {
      const other = edge.source === spaceId ? edge.target : edge.source;
      if (other.startsWith("stair:") || other.startsWith("lift:")) {
        const connector = resolveConnectorItem(other, footprints, graph, null);
        push(
          connector
            ? `${itemKindLabel(connector)} · ${connector.name}`
            : other.startsWith("lift:")
              ? "Lift"
              : "Stair",
        );
        continue;
      }
      push(`Vertical · ${spaceLabel(footprints, other)}`);
      continue;
    }
    const item = resolvePortalItem(`portal:${edge.id}`, footprints, graph, cache);
    const otherId = edge.source === spaceId ? edge.target : edge.source;
    const otherName = spaceLabel(footprints, otherId);
    if (item?.doorName) {
      push(otherName ? `${item.doorName} · ${otherName}` : item.doorName);
    } else if (item) {
      push(otherName ? `${portalKindLabel(item)} · ${otherName}` : portalKindLabel(item));
    } else if (otherName) {
      push(otherName);
    }
  }

  for (const exitId of exitIds) {
    if (!exitId.endsWith(`:${spaceId}`)) continue;
    const item = resolvePortalItem(`portal:${exitId}`, footprints, graph, cache);
    push(item?.doorName ? `${item.doorName} → Exterior` : "Exit → Exterior");
  }

  return labels.sort((a, b) => a.localeCompare(b));
}

function listConnectorIds(
  graph: ConnectivityGraph | null,
  footprints: FootprintsDocument | null,
  entities: EntitiesExtract | null,
): string[] {
  const ids = new Set<string>();
  if (graph) {
    for (const n of graph.nodes) {
      if (n.kind === "stair" || n.kind === "lift") ids.add(n.id);
    }
  }
  for (const s of footprints?.stairs ?? []) ids.add(`stair:${s.global_id}`);
  for (const s of entities?.stairs ?? []) ids.add(`stair:${s.global_id}`);
  for (const s of entities?.lifts ?? []) ids.add(`lift:${s.global_id}`);
  return [...ids];
}

function itemTitle(item: SelectableItem): string {
  if (item.kind === "space") {
    return item.footprint?.name || item.entity?.name || item.globalId;
  }
  if (item.kind === "connector") return item.name;
  return portalTitle(item);
}

function itemKindLabel(item: SelectableItem): string {
  if (item.kind === "space") return "Region";
  if (item.kind === "connector") return item.connectorKind === "lift" ? "Lift" : "Stair";
  return portalKindLabel(item);
}

function itemStorey(item: SelectableItem, footprints: FootprintsDocument | null, entities: EntitiesExtract | null): string {
  if (item.kind === "portal") return item.storeyName ?? "Unknown level";
  if (item.kind === "connector") {
    return item.storeyNames.length ? item.storeyNames.join(" · ") : "Unknown level";
  }
  const storeyId = item.footprint?.storey_global_id ?? item.entity?.storey_global_id ?? null;
  return storeyNameById(footprints, entities, storeyId) ?? "Unknown level";
}

function portalPairLabel(item: PortalItem): string {
  return item.spaceBName
    ? `${item.spaceAName} ↔ ${item.spaceBName}`
    : `${item.spaceAName} → Exterior`;
}

function itemRowSubtitle(
  item: SelectableItem,
  footprints: FootprintsDocument | null,
  entities: EntitiesExtract | null,
): string {
  const storey = itemStorey(item, footprints, entities);
  if (item.kind !== "portal") return storey;
  return `${storey} · ${portalPairLabel(item)}`;
}

function itemExcluded(
  item: SelectableItem,
  excludedNodeIds: ReadonlySet<string>,
  excludedEdgeIds: ReadonlySet<string>,
): boolean {
  if (item.kind === "space") {
    const nodeId = item.rawId.startsWith("space:") ? item.rawId : `space:${item.globalId}`;
    return excludedNodeIds.has(nodeId);
  }
  if (item.kind === "connector") return excludedNodeIds.has(item.rawId);
  return excludedEdgeIds.has(item.portalId);
}

function itemBlocked(
  item: SelectableItem,
  blockedPortalIds: ReadonlySet<string>,
  blockedSpaceIds: ReadonlySet<string>,
): boolean {
  if (item.kind === "space") {
    const nodeId = item.rawId.startsWith("space:") ? item.rawId : `space:${item.globalId}`;
    return blockedSpaceIds.has(nodeId);
  }
  if (item.kind === "portal") return blockedPortalIds.has(item.portalId);
  return blockedPortalIds.has(item.rawId);
}

/** Live stays listed when the entity is only session-blocked (still in the model). */
function routingStatusLabel(removed: boolean, blocked: boolean): string {
  if (removed && blocked) return "Removed · Blocked";
  if (removed) return "Removed";
  if (blocked) return "Live · Blocked";
  return "Live";
}

function DetailNameList({ names }: { names: string[] }) {
  if (!names.length) {
    return <span className="text-muted-foreground">None linked</span>;
  }
  return (
    <>
      {names.map((name) => (
        <span key={name} className="block min-w-0 truncate" title={name}>
          {name}
        </span>
      ))}
    </>
  );
}

function routingActionLabel(item: SelectableItem, removed: boolean): string {
  if (item.kind === "space") return removed ? "Restore space" : "Remove space";
  if (item.kind === "connector") {
    const noun = item.connectorKind === "lift" ? "lift" : "stair";
    return removed ? `Restore ${noun}` : `Remove ${noun}`;
  }
  return removed ? "Restore connection" : "Remove connection";
}

/**
 * Docked Control tray: search to add, a list of everything selected,
 * inline details on the expanded row, restore for removed items.
 */
export function Inspector() {
  const {
    footprintsDocument,
    entitiesExtract,
    connectivityGraph,
    excludedNodeIds,
    excludedEdgeIds,
    toggleExcludedNode,
    toggleExcludedEdge,
    replaceExcluded,
    blockedPortalIds,
    blockedSpaceIds,
  } = useModelData();
  const {
    selectedElementIds,
    selectElement,
    setSelectedElementIds,
    focusedElementId,
    setFocusedElementId,
    controlPanelOpen,
    setControlPanelOpen,
  } = useViewport();

  const hasModel = Boolean(footprintsDocument || connectivityGraph);
  const expanded = controlPanelOpen;
  const [query, setQuery] = useState("");
  const [browseStoreyId, setBrowseStoreyId] = useState<string | "all">("all");
  const [browseSection, setBrowseSection] = useState<BrowseSection>("all");
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [hoverId, setHoverId] = useState<string | null>(null);
  const [removedOpen, setRemovedOpen] = useState(false);
  const [searchOpen, setSearchOpen] = useState(false);
  const prevLastSel = useRef("");
  const searchWrapRef = useRef<HTMLDivElement | null>(null);

  const storeys = useMemo(() => {
    const fromFp = footprintsDocument?.storeys ?? [];
    if (fromFp.length) return fromFp.map((s) => ({ id: s.global_id, name: s.name || s.global_id }));
    return (entitiesExtract?.storeys ?? []).map((s) => ({
      id: s.global_id,
      name: s.name || s.global_id,
    }));
  }, [footprintsDocument, entitiesExtract]);

  const display = useMemo(
    () => (connectivityGraph ? toDisplayGraph(connectivityGraph) : null),
    [connectivityGraph],
  );

  const selectedItems = useMemo(() => {
    const out: SelectableItem[] = [];
    const cache = portalResolveCache(footprintsDocument, connectivityGraph, display);
    const edgesBySpace = new Map<string, DisplayEdge[]>();
    for (const edge of display?.edges ?? []) {
      const add = (id: string) => {
        const list = edgesBySpace.get(id);
        if (list) list.push(edge);
        else edgesBySpace.set(id, [edge]);
      };
      add(edge.source);
      add(edge.target);
    }
    const exitIds = listExitPortalIds(connectivityGraph);
    for (const rawId of selectedElementIds) {
      if (rawId.startsWith("portal:")) {
        const portal = resolvePortalItem(rawId, footprintsDocument, connectivityGraph);
        if (portal) out.push(portal);
        continue;
      }
      if (rawId.startsWith("stair:") || rawId.startsWith("lift:")) {
        const connector = resolveConnectorItem(
          rawId,
          footprintsDocument,
          connectivityGraph,
          entitiesExtract,
        );
        if (connector) out.push(connector);
        continue;
      }
      const globalId = rawId.startsWith("space:") ? rawId.slice("space:".length) : rawId;
      const footprint = footprintsDocument?.spaces.find((s) => s.global_id === globalId) ?? null;
      const entity = entitiesExtract?.spaces.find((s) => s.global_id === globalId) ?? null;
      if (!footprint && !entity) continue;
      const spaceId = rawId.startsWith("space:") ? rawId : `space:${globalId}`;
      out.push({
        kind: "space",
        rawId,
        globalId,
        footprint,
        entity,
        connectedLinkNames: spaceConnectionLabels(
          spaceId,
          footprintsDocument,
          connectivityGraph,
          edgesBySpace.get(spaceId) ?? [],
          cache,
          exitIds,
        ),
      });
    }
    return out;
  }, [selectedElementIds, footprintsDocument, entitiesExtract, connectivityGraph, display]);

  const liveSelectedCount = useMemo(
    () =>
      selectedItems.filter((item) => !itemExcluded(item, excludedNodeIds, excludedEdgeIds))
        .length,
    [selectedItems, excludedNodeIds, excludedEdgeIds],
  );

  const storeyFilter = browseStoreyId !== "all" ? browseStoreyId : null;

  // Exclusion is applied afterwards. Rebuilding this list on a remove walked
  // every link in LOWZONE, and each link rebuilt the whole link list.
  const catalogBase = useMemo((): CatalogRow[] => {
    const q = query.trim().toLowerCase();
    const rows: CatalogRow[] = [];
    const seen = new Set<string>();
    const cache = portalResolveCache(footprintsDocument, connectivityGraph, display);
    const wantRegions = browseSection === "all" || browseSection === "region";
    const wantPortals = browseSection !== "region" && browseSection !== "stair";
    const wantConnectors = browseSection === "all" || browseSection === "stair";
    const onStorey = (spaceId: string) => {
      if (!storeyFilter) return true;
      const storeyId = cache.storeyIdBySpaceId.get(spaceId);
      return storeyId == null || storeyId === storeyFilter;
    };

    if (wantRegions) for (const s of footprintsDocument?.spaces ?? []) {
      if (s.incomplete || s.polygon.length < 3) continue;
      if (storeyFilter && s.storey_global_id != null && s.storey_global_id !== storeyFilter) continue;
      const rawId = `space:${s.global_id}`;
      const title = s.name || s.global_id;
      const storey = cache.storeyNameBySpaceId.get(rawId) ?? "Unknown level";
      if (!matchesQuery(q, title, s.global_id, storey)) continue;
      seen.add(rawId);
      rows.push({
        rawId,
        title,
        subtitle: storey,
        kindLabel: "Region",
        removed: false,
      });
    }

    if (wantPortals) for (const edge of display?.edges ?? []) {
      const rawId = `portal:${edge.id}`;
      const item = resolvePortalItem(rawId, footprintsDocument, connectivityGraph, cache);
      if (!item) continue;
      const section = portalBrowseSection(item);
      if (browseSection !== "all" && section !== browseSection) continue;
      if (storeyFilter && !onStorey(edge.source) && !onStorey(edge.target)) continue;
      const title = portalTitle(item);
      const subtitle = item.spaceBName
        ? `${item.spaceAName} ↔ ${item.spaceBName}`
        : item.spaceAName;
      if (!matchesQuery(q, title, subtitle, edge.id, portalKindLabel(item))) continue;
      seen.add(rawId);
      rows.push({
        rawId,
        title,
        subtitle,
        kindLabel: portalKindLabel(item),
        removed: false,
      });
    }

    if (browseSection === "all" || browseSection === "exit") for (const exitId of listExitPortalIds(connectivityGraph)) {
      const rawId = `portal:${exitId}`;
      if (seen.has(rawId)) continue;
      const item = resolvePortalItem(rawId, footprintsDocument, connectivityGraph, cache);
      if (!item) continue;
      if (storeyFilter) {
        const spaceMatch = /^viz-exit:door:[^:]+:space:(.+)$/.exec(exitId);
        const spaceId = spaceMatch ? `space:${spaceMatch[1]}` : null;
        if (spaceId && !onStorey(spaceId)) continue;
      }
      const title = portalTitle(item);
      const subtitle = `${item.spaceAName} → Exterior`;
      if (!matchesQuery(q, title, subtitle, exitId)) continue;
      seen.add(rawId);
      rows.push({
        rawId,
        title,
        subtitle,
        kindLabel: "Exit",
        removed: false,
      });
    }

    if (wantConnectors) {
      for (const rawId of listConnectorIds(connectivityGraph, footprintsDocument, entitiesExtract)) {
        const item = resolveConnectorItem(
          rawId,
          footprintsDocument,
          connectivityGraph,
          entitiesExtract,
        );
        if (!item) continue;
        if (storeyFilter && item.storeyIds.length && !item.storeyIds.includes(storeyFilter)) {
          continue;
        }
        const subtitle = item.storeyNames.length
          ? item.storeyNames.join(" · ")
          : "Unknown level";
        if (!matchesQuery(q, item.name, item.globalId, subtitle, itemKindLabel(item))) continue;
        seen.add(item.rawId);
        rows.push({
          rawId: item.rawId,
          title: item.name,
          subtitle,
          kindLabel: itemKindLabel(item),
          removed: false,
        });
      }
    }

    rows.sort((a, b) => a.title.localeCompare(b.title));
    return rows;
  }, [
    browseSection,
    query,
    footprintsDocument,
    entitiesExtract,
    display,
    connectivityGraph,
    storeyFilter,
  ]);

  const catalog = useMemo(() => {
    if (excludedNodeIds.size === 0 && excludedEdgeIds.size === 0) return catalogBase;
    return catalogBase.map((row) => {
      const removed = row.rawId.startsWith("portal:")
        ? excludedEdgeIds.has(row.rawId.slice("portal:".length))
        : excludedNodeIds.has(row.rawId);
      return removed === row.removed ? row : { ...row, removed };
    });
  }, [catalogBase, excludedNodeIds, excludedEdgeIds]);

  const removedRows = useMemo((): CatalogRow[] => {
    const rows: CatalogRow[] = [];
    for (const id of excludedNodeIds) {
      if (id.startsWith("stair:") || id.startsWith("lift:")) {
        const item = resolveConnectorItem(id, footprintsDocument, connectivityGraph, entitiesExtract);
        rows.push({
          rawId: id,
          title: item?.name || id,
          subtitle: item?.storeyNames.length ? item.storeyNames.join(" · ") : "Removed connector",
          kindLabel: item ? itemKindLabel(item) : id.startsWith("lift:") ? "Lift" : "Stair",
          removed: true,
        });
        continue;
      }
      if (!id.startsWith("space:")) continue;
      const gid = id.slice("space:".length);
      const space = footprintsDocument?.spaces.find((s) => s.global_id === gid);
      rows.push({
        rawId: id,
        title: space?.name || gid,
        subtitle:
          footprintsDocument?.storeys?.find((st) => st.global_id === space?.storey_global_id)
            ?.name ?? "Removed space",
        kindLabel: "Region",
        removed: true,
      });
    }
    for (const id of excludedEdgeIds) {
      const rawId = `portal:${id}`;
      const item = resolvePortalItem(rawId, footprintsDocument, connectivityGraph);
      rows.push({
        rawId,
        title: item ? portalTitle(item) : id,
        subtitle: item
          ? item.spaceBName
            ? `${item.spaceAName} ↔ ${item.spaceBName}`
            : `${item.spaceAName} → Exterior`
          : "Removed connection",
        kindLabel: item ? portalKindLabel(item) : "Connection",
        removed: true,
      });
    }
    rows.sort((a, b) => a.title.localeCompare(b.title));
    return rows;
  }, [excludedNodeIds, excludedEdgeIds, footprintsDocument, entitiesExtract, connectivityGraph]);

  // Newest pick (plan / graph / search) becomes the expanded row. Only when
  // something is added — deselect must not jump expand/focus to another row.
  const prevSelLen = useRef(0);
  useEffect(() => {
    const last = selectedElementIds[selectedElementIds.length - 1] ?? "";
    if (selectedElementIds.length > prevSelLen.current && last) {
      setExpandedId(last);
    }
    if (!last) setExpandedId(null);
    prevSelLen.current = selectedElementIds.length;
    prevLastSel.current = last;
  }, [selectedElementIds]);

  // Drop stale expansion when an id leaves the selection — do not pick another.
  useEffect(() => {
    if (expandedId && !selectedElementIds.includes(expandedId)) {
      setExpandedId(null);
    }
  }, [selectedElementIds, expandedId]);

  // Push tray hover / expanded row into plan-graph focus. Only when those
  // change — so a plan click can clear focus without this writing it back.
  useEffect(() => {
    setFocusedElementId(hoverId ?? expandedId);
  }, [hoverId, expandedId, setFocusedElementId]);

  // Clicking empty / un-navigable plan clears focus — collapse the tray row too.
  const prevFocusRef = useRef<string | null>(null);
  useEffect(() => {
    if (prevFocusRef.current && focusedElementId === null) {
      setExpandedId(null);
      setHoverId(null);
    }
    prevFocusRef.current = focusedElementId;
  }, [focusedElementId]);

  useEffect(() => {
    const onDoc = (e: MouseEvent) => {
      if (!searchWrapRef.current?.contains(e.target as Node)) setSearchOpen(false);
    };
    document.addEventListener("mousedown", onDoc);
    return () => document.removeEventListener("mousedown", onDoc);
  }, []);

  const selectRaw = (rawId: string) => {
    setSelectedElementIds((prev) => (prev.includes(rawId) ? prev : [...prev, rawId]));
    setExpandedId(rawId);
  };

  const addFromSearch = (rawId: string) => {
    selectRaw(rawId);
    setQuery("");
    setSearchOpen(false);
  };

  const toggleRow = (rawId: string) => {
    setExpandedId((cur) => (cur === rawId ? null : rawId));
  };

  const toggleRouting = (item: SelectableItem) => {
    if (item.kind === "space" || item.kind === "connector") {
      const nodeId =
        item.kind === "space"
          ? item.rawId.startsWith("space:")
            ? item.rawId
            : `space:${item.globalId}`
          : item.rawId;
      const wasExcluded = excludedNodeIds.has(nodeId);
      toggleExcludedNode(nodeId);
      toastExclusionToggle({
        label: exclusionNodeLabel(nodeId, itemTitle(item)),
        wasExcluded,
        kind: "node",
        onUndo: () => toggleExcludedNode(nodeId),
      });
      return;
    }
    const wasExcluded = excludedEdgeIds.has(item.portalId);
    toggleExcludedEdge(item.portalId);
    toastExclusionToggle({
      label: portalTitle(item),
      wasExcluded,
      kind: "edge",
      onUndo: () => toggleExcludedEdge(item.portalId),
    });
  };

  const restoreRaw = (rawId: string) => {
    if (rawId.startsWith("portal:")) {
      const edgeId = rawId.slice("portal:".length);
      if (!excludedEdgeIds.has(edgeId)) return;
      toggleExcludedEdge(edgeId);
      toastExclusionToggle({
        label: rawId,
        wasExcluded: true,
        kind: "edge",
        onUndo: () => toggleExcludedEdge(edgeId),
      });
      return;
    }
    if (!excludedNodeIds.has(rawId)) return;
    toggleExcludedNode(rawId);
    toastExclusionToggle({
      label: exclusionNodeLabel(rawId),
      wasExcluded: true,
      kind: "node",
      onUndo: () => toggleExcludedNode(rawId),
    });
  };

  const restoreAll = () => {
    const nodeSnap = new Set(excludedNodeIds);
    const edgeSnap = new Set(excludedEdgeIds);
    const count = nodeSnap.size + edgeSnap.size;
    if (!count) return;
    replaceExcluded(new Set(), new Set());
    toast(
      count === 1
        ? "Restored 1 item to routing"
        : `Restored ${count} items to routing`,
      {
        action: {
          label: "Undo",
          onClick: () => replaceExcluded(nodeSnap, edgeSnap),
        },
      },
    );
  };

  const removeAllSelected = () => {
    for (const item of selectedItems) {
      if (itemExcluded(item, excludedNodeIds, excludedEdgeIds)) continue;
      toggleRouting(item);
    }
  };

  const clearSelection = () => {
    selectElement(null);
    setExpandedId(null);
  };

  if (!hasModel) return null;

  if (!expanded) {
    return (
      <aside
        aria-label="Control (collapsed)"
        className="flex h-full w-9 shrink-0 flex-col border-l-2 border-input bg-muted"
      >
        <button
          type="button"
          onClick={() => setControlPanelOpen(true)}
          className="flex h-full flex-col items-center gap-2 py-3 text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
          title="Show control"
        >
          <SlidersHorizontal className="size-3.5" />
          <span
            className="text-[10px] font-medium tracking-wide"
            style={{ writingMode: "vertical-rl" }}
          >
            Control
          </span>
          {liveSelectedCount ? (
            <span className="rounded-full bg-background px-1 text-[10px] tabular-nums text-foreground">
              {liveSelectedCount}
            </span>
          ) : null}
        </button>
      </aside>
    );
  }

  return (
    <aside
      aria-label="Control"
      style={{ width: TRAY_W }}
      className="flex h-full min-w-0 shrink-0 flex-col overflow-hidden border-l-2 border-input bg-muted"
    >
      <div className="flex shrink-0 items-center gap-2 px-3 py-2.5">
        <p className="min-w-0 flex-1 text-[13px] font-semibold text-foreground">Control</p>
        <button
          type="button"
          aria-label="Collapse control"
          onClick={() => setControlPanelOpen(false)}
          className="grid size-6 place-items-center rounded-[4px] text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
          title="Collapse"
        >
          <ChevronRight className="size-3.5" />
        </button>
      </div>

      <div ref={searchWrapRef} className="relative shrink-0 px-3 pb-2">
        <div className="mb-1.5 flex gap-1.5">
          <label className="min-w-0 flex-1">
            <span className="mb-0.5 block text-[10px] font-medium uppercase tracking-wide text-muted-foreground">
              Level
            </span>
            <select
              aria-label="Search level"
              value={browseStoreyId}
              onChange={(e) =>
                setBrowseStoreyId(e.target.value === "all" ? "all" : e.target.value)
              }
              className="h-8 w-full rounded-[4px] border border-border bg-muted/40 px-1.5 text-[11px] text-foreground outline-none focus:border-ring focus:bg-background"
            >
              <option value="all">All levels</option>
              {storeys.map((s) => (
                <option key={s.id} value={s.id}>
                  {s.name}
                </option>
              ))}
            </select>
          </label>
          <label className="min-w-0 flex-1">
            <span className="mb-0.5 block text-[10px] font-medium uppercase tracking-wide text-muted-foreground">
              Category
            </span>
            <select
              aria-label="Search category"
              value={browseSection}
              onChange={(e) => setBrowseSection(e.target.value as BrowseSection)}
              className="h-8 w-full rounded-[4px] border border-border bg-muted/40 px-1.5 text-[11px] text-foreground outline-none focus:border-ring focus:bg-background"
            >
              <option value="all">All types</option>
              <option value="region">Region</option>
              <option value="ifc_door">IFC door</option>
              <option value="door_heal">Door heal</option>
              <option value="space_heal">Space heal</option>
              <option value="exit">Exit</option>
              <option value="stair">Stair / lift</option>
            </select>
          </label>
        </div>
        <label className="relative block">
            <Search
              className="pointer-events-none absolute left-2 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground/70"
              aria-hidden
            />
            <input
              type="search"
              value={query}
              onChange={(e) => {
                setQuery(e.target.value);
                setSearchOpen(true);
              }}
              onFocus={() => setSearchOpen(true)}
              placeholder="Find space, door, stair, exit…"
              className="h-8 w-full rounded-[4px] border border-border bg-muted/40 pl-7 pr-2 text-[12px] text-foreground outline-none placeholder:text-muted-foreground/60 focus:border-ring focus:bg-background"
            />
        </label>
        {searchOpen ? (
          <ul className="absolute left-3 right-3 z-20 mt-1 max-h-56 overflow-y-auto rounded-[5px] border border-border bg-popover py-1 shadow-md">
            {catalog.length === 0 ? (
              <li className="px-3 py-3 text-[12px] text-muted-foreground">No matches</li>
            ) : (
              catalog.map((row) => {
                const already = selectedElementIds.includes(row.rawId);
                return (
                  <li key={row.rawId}>
                    <button
                      type="button"
                      onClick={() => addFromSearch(row.rawId)}
                      className={cn(
                        "flex w-full flex-col gap-0.5 px-3 py-1.5 text-left",
                        already
                          ? "bg-selection/25"
                          : "",
                        LIST_ROW_HOVER,
                      )}
                    >
                      <span className="flex w-full min-w-0 items-center justify-between gap-1.5 text-[12px] font-medium text-foreground">
                        <span className="flex min-w-0 items-center gap-1.5">
                          <span className="truncate">{row.title}</span>
                          <span className="shrink-0 text-[10px] font-normal text-muted-foreground">
                            {row.kindLabel}
                          </span>
                        </span>
                        {already ? (
                          <span className="shrink-0 text-[10px] font-medium text-selection">
                            Selected
                          </span>
                        ) : null}
                      </span>
                      <span className="truncate text-[11px] text-muted-foreground">{row.subtitle}</span>
                    </button>
                  </li>
                );
              })
            )}
          </ul>
        ) : null}
      </div>

      <div className="flex shrink-0 items-center gap-2 px-3 pb-1.5">
        <p className="min-w-0 flex-1 text-[11px] text-muted-foreground">
          {selectedItems.length
            ? `${selectedItems.length} selected`
            : "Nothing selected"}
        </p>
        {selectedItems.length ? (
          <>
            <button
              type="button"
              onClick={removeAllSelected}
              className="text-[11px] text-destructive transition-colors hover:underline"
            >
              Remove all
            </button>
            <button
              type="button"
              onClick={clearSelection}
              className="text-[11px] text-muted-foreground transition-colors hover:text-foreground hover:underline"
            >
              Clear
            </button>
          </>
        ) : null}
      </div>

      <ul className="min-h-0 flex-1 overflow-y-auto px-2 pb-2">
        {selectedItems.length === 0 ? (
          <li className="px-2 py-8 text-center text-[12px] text-muted-foreground">
            Select on the plan or graph, or search above.
          </li>
        ) : (
          selectedItems.map((item) => {
            const open = expandedId === item.rawId;
            const focused = focusedElementId === item.rawId;
            const removed = itemExcluded(item, excludedNodeIds, excludedEdgeIds);
            const blocked = itemBlocked(item, blockedPortalIds, blockedSpaceIds);
            return (
              <li
                key={item.rawId}
                onMouseEnter={() => setHoverId(item.rawId)}
                onMouseLeave={() => setHoverId(null)}
                className={cn(
                  "mb-0.5 min-w-0 overflow-hidden rounded-[5px] border-l-2 transition-colors",
                  LIST_ROW_HOVER,
                  focused
                    ? "border-l-[var(--selection)] bg-selection/25"
                    : "border-l-transparent",
                )}
              >
                <div className="flex items-start gap-0.5">
                  <button
                    type="button"
                    onClick={() => toggleRow(item.rawId)}
                    className="flex min-w-0 flex-1 items-start gap-1.5 px-2 py-1.5 text-left"
                  >
                    {open ? (
                      <ChevronDown className="mt-0.5 size-3.5 shrink-0 text-muted-foreground" />
                    ) : (
                      <ChevronRight className="mt-0.5 size-3.5 shrink-0 text-muted-foreground" />
                    )}
                    <span className="min-w-0 flex-1">
                      <span className="flex items-center gap-1.5">
                        <span className="truncate text-[12px] font-medium text-foreground">
                          {itemTitle(item)}
                        </span>
                        <span className="shrink-0 text-[10px] text-muted-foreground">
                          {itemKindLabel(item)}
                        </span>
                        {removed ? (
                          <span className="shrink-0 text-[10px] text-destructive">Removed</span>
                        ) : null}
                        {blocked ? (
                          <span className="shrink-0 text-[10px] text-muted-foreground">Blocked</span>
                        ) : null}
                      </span>
                      <span className="block truncate text-[11px] text-muted-foreground">
                        {itemRowSubtitle(item, footprintsDocument, entitiesExtract)}
                      </span>
                    </span>
                  </button>
                  <button
                    type="button"
                    aria-label="Deselect"
                    onClick={() => selectElement(item.rawId)}
                    className="mt-1 mr-1 grid size-6 shrink-0 place-items-center rounded-[4px] text-muted-foreground hover:bg-background hover:text-foreground"
                  >
                    <X className="size-3.5" />
                  </button>
                </div>
                {open ? (
                  <div className="min-w-0 px-3 pb-2 pl-8">
                    <dl className="flex min-w-0 flex-col gap-2 text-[12px]">
                      <div className="min-w-0">
                        <dt className="text-muted-foreground">Level</dt>
                        <dd className="min-w-0 truncate text-foreground">
                          {itemStorey(item, footprintsDocument, entitiesExtract)}
                        </dd>
                      </div>
                      <div className="min-w-0">
                        <dt className="text-muted-foreground">Routing</dt>
                        <dd className="text-foreground">{routingStatusLabel(removed, blocked)}</dd>
                      </div>
                      {item.kind === "portal" ? (
                        <div className="min-w-0">
                          <dt className="text-muted-foreground">Connections</dt>
                          <dd className="min-w-0 text-foreground">
                            <DetailNameList names={item.connectedSpaceNames} />
                          </dd>
                        </div>
                      ) : null}
                      {item.kind === "connector" ? (
                        <div className="min-w-0">
                          <dt className="text-muted-foreground">Spaces</dt>
                          <dd className="min-w-0 text-foreground">
                            <DetailNameList names={item.connectedSpaceNames} />
                          </dd>
                        </div>
                      ) : null}
                      {item.kind === "space" ? (
                        <div className="min-w-0">
                          <dt className="text-muted-foreground">Connections</dt>
                          <dd className="min-w-0 text-foreground">
                            <DetailNameList names={item.connectedLinkNames} />
                          </dd>
                        </div>
                      ) : null}
                    </dl>
                    <button
                      type="button"
                      onClick={() => toggleRouting(item)}
                      className="mt-2 text-[12px] font-medium text-destructive hover:underline"
                    >
                      {routingActionLabel(item, removed)}
                    </button>
                  </div>
                ) : null}
              </li>
            );
          })
        )}
      </ul>

      <div className="shrink-0 border-t border-border">
        <div className="flex items-center">
          <button
            type="button"
            onClick={() => setRemovedOpen((v) => !v)}
            className="flex min-w-0 flex-1 items-center gap-1.5 px-3 py-2 text-left text-[12px] text-muted-foreground hover:bg-muted/40 hover:text-foreground"
          >
            {removedOpen ? (
              <ChevronDown className="size-3.5" />
            ) : (
              <ChevronRight className="size-3.5" />
            )}
            Removed{removedRows.length ? ` (${removedRows.length})` : ""}
          </button>
          {removedRows.length ? (
            <button
              type="button"
              onClick={restoreAll}
              className="shrink-0 px-3 py-2 text-[11px] text-foreground transition-colors hover:underline"
            >
              Restore all
            </button>
          ) : null}
        </div>
        {removedOpen ? (
          <ul className="max-h-40 overflow-y-auto px-2 pb-2">
            {removedRows.length === 0 ? (
              <li className="px-2 py-3 text-[12px] text-muted-foreground">Nothing removed</li>
            ) : (
              removedRows.map((row) => {
                const focused = focusedElementId === row.rawId;
                return (
                <li
                  key={row.rawId}
                  onMouseEnter={() => setHoverId(row.rawId)}
                  onMouseLeave={() => setHoverId(null)}
                  className={cn(
                    "flex items-center gap-1 rounded-[4px] border-l-2 px-2 py-1 transition-colors",
                    LIST_ROW_HOVER,
                    focused
                      ? "border-l-[var(--selection)] bg-selection/25"
                      : "border-l-transparent",
                  )}
                >
                  <button
                    type="button"
                    onClick={() => selectRaw(row.rawId)}
                    className="min-w-0 flex-1 truncate text-left text-[12px] text-foreground hover:underline"
                    title="Select this removed entity"
                  >
                    {row.title}
                  </button>
                  <button
                    type="button"
                    onClick={() => restoreRaw(row.rawId)}
                    className="shrink-0 text-[11px] text-foreground hover:underline"
                  >
                    Restore
                  </button>
                </li>
                );
              })
            )}
          </ul>
        ) : null}
      </div>
    </aside>
  );
}
