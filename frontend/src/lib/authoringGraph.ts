import { Graph, layout } from "@dagrejs/dagre";
import type { ArchitectureItem } from "./authoring";

export const ARCHITECTURE_NODE_WIDTH = 280;

export function layoutArchitecture(
  items: ArchitectureItem[],
  sizes: Record<string, { width: number; height: number }> = {},
) {
  const graph = new Graph();
  graph.setGraph({ rankdir: "TB", nodesep: 52, ranksep: 80, marginx: 24, marginy: 24 });
  graph.setDefaultEdgeLabel(() => ({}));
  const ordered = [...new Map(items.filter(item => item.id).map(item => [item.id, item])).values()]
    .sort((left, right) => left.id.localeCompare(right.id));
  const ids = new Set(ordered.map(item => item.id));
  for (const item of ordered) {
    graph.setNode(item.id, sizes[item.id] || { width: ARCHITECTURE_NODE_WIDTH, height: 96 });
  }
  for (const item of ordered) {
    for (const dependency of [...new Set(item.depends_on)].sort()) {
      if (ids.has(dependency) && dependency !== item.id) graph.setEdge(dependency, item.id);
    }
  }
  if (ordered.length) layout(graph);
  return {
    nodes: ordered.map(item => {
      const node = graph.node(item.id);
      return { id: item.id, item, position: { x: node.x - node.width / 2, y: node.y - node.height / 2 } };
    }),
    edges: graph.edges().map(edge => ({
      id: `${encodeURIComponent(edge.v)}:${encodeURIComponent(edge.w)}`,
      source: edge.v,
      target: edge.w,
      points: graph.edge(edge).points,
    })),
  };
}