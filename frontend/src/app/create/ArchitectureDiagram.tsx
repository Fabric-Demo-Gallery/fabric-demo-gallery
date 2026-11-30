"use client";

import { useEffect, useState } from "react";
import Image from "next/image";
import { Button, Tooltip } from "@fluentui/react-components";
import { AddRegular, SubtractRegular, FullScreenMaximizeRegular, DocumentRegular } from "@fluentui/react-icons";
import {
  BaseEdge, Background, Handle, MarkerType, Panel, Position, ReactFlow, ReactFlowProvider,
  useNodesInitialized, useNodesState, useReactFlow, useStore,
  type Edge, type EdgeProps, type Node, type NodeProps,
} from "@xyflow/react";
import { ARCHITECTURE_NODE_WIDTH, layoutArchitecture } from "@/lib/authoringGraph";
import type { ArchitectureItem } from "@/lib/authoring";
import "@xyflow/react/dist/style.css";
import styles from "./Create.module.css";

const itemIcons: Record<string, string> = {
  Lakehouse: "lakehouse_24_item.svg", Notebook: "notebook_24_item.svg",
  Eventhouse: "eventhouse_24_item.svg", KQLDatabase: "kql_database_24_item.svg",
  KQLQueryset: "kql_queryset_24_item.svg", KQLDashboard: "real_time_dashboard_24_item.svg",
  Eventstream: "eventstream_24_item.svg", DataPipeline: "pipeline_24_item.svg",
  SemanticModel: "semantic_model_24_item.svg", Report: "report_24_item.svg",
  Warehouse: "data_warehouse_24_item.svg", Reflex: "bolt.svg", DataAgent: "data_agent_24_item.svg",
  Ontology: "ontology_24_item.svg", Shortcut: "links_24_item.svg",
};

export function architectureItemLabel(itemType: string): string {
  return ({ Reflex: "Activator", DataPipeline: "Data pipeline", SemanticModel: "Semantic model",
    KQLDatabase: "KQL database", KQLQueryset: "KQL queryset", KQLDashboard: "Real-time dashboard",
    DataAgent: "Data agent" } as Record<string, string>)[itemType] || itemType;
}

export function ArchitectureItemIcon({ itemType }: { itemType: string }) {
  const file = itemIcons[itemType];
  return file
    ? <Image src={`/icons/${file}`} width={28} height={28} alt="" unoptimized className={styles.itemIcon} />
    : <DocumentRegular fontSize={28} aria-hidden className={styles.itemIcon} />;
}

type ItemNode = Node<{ item: ArchitectureItem }, "fabricItem">;
type DependencyEdgeType = Edge<{ points: { x: number; y: number }[] }, "dependency">;

function FabricItemNode({ data }: NodeProps<ItemNode>) {
  return (
    <div className={styles.graphNode}>
      <Handle type="target" position={Position.Top} isConnectable={false} />
      <ArchitectureItemIcon itemType={data.item.item_type} />
      <div className={styles.nodeText}>
        <span className={styles.nodeType}>{architectureItemLabel(data.item.item_type)}</span>
        <strong>{data.item.name}</strong>
      </div>
      <Handle type="source" position={Position.Bottom} isConnectable={false} />
    </div>
  );
}

function DependencyEdge({ id, data, markerEnd }: EdgeProps<DependencyEdgeType>) {
  if (!data?.points.length) return null;
  const path = data.points.map((point, index) => `${index ? "L" : "M"} ${point.x} ${point.y}`).join(" ");
  return <BaseEdge id={id} path={path} markerEnd={markerEnd} style={{ stroke: "#8b949e", strokeWidth: 1.7 }} />;
}

const nodeTypes = { fabricItem: FabricItemNode };
const edgeTypes = { dependency: DependencyEdge };

function flowEdges(layout: ReturnType<typeof layoutArchitecture>): DependencyEdgeType[] {
  return layout.edges.map(edge => ({
    id: edge.id, source: edge.source, target: edge.target, type: "dependency",
    data: { points: edge.points }, markerEnd: { type: MarkerType.ArrowClosed, color: "#8b949e", width: 20, height: 20 },
  }));
}

function DependencyCanvas({ items }: { items: ArchitectureItem[] }) {
  const [sourceItems] = useState(items);
  const [initialLayout] = useState(() => layoutArchitecture(sourceItems));
  const [nodes, setNodes, onNodesChange] = useNodesState<ItemNode>(initialLayout.nodes.map(node => ({
    id: node.id, position: node.position, type: "fabricItem", data: { item: node.item },
    style: { width: ARCHITECTURE_NODE_WIDTH }, ariaLabel: `${node.item.name}, ${architectureItemLabel(node.item.item_type)}`,
  })));
  const [edges, setEdges] = useState(flowEdges(initialLayout));
  const initialized = useNodesInitialized();
  const { getNodes, fitView, zoomIn, zoomOut } = useReactFlow<ItemNode, DependencyEdgeType>();
  const measurements = useStore(state => state.nodes.map(node =>
    `${node.id}:${node.measured?.width || 0}:${node.measured?.height || 0}`).join("|"));
  const viewportSize = useStore(state => `${state.width}:${state.height}`);

  useEffect(() => {
    if (!initialized) return;
    const sizes = Object.fromEntries(getNodes().map(node => [node.id, {
      width: node.measured?.width || ARCHITECTURE_NODE_WIDTH, height: node.measured?.height || 96,
    }]));
    const measuredLayout = layoutArchitecture(sourceItems, sizes);
    const positions = new Map(measuredLayout.nodes.map(node => [node.id, node.position]));
    setNodes(current => current.map(node => ({ ...node, position: positions.get(node.id)! })));
    setEdges(flowEdges(measuredLayout));
    const frame = requestAnimationFrame(() => { void fitView({ padding: 0.2, minZoom: 0.1, maxZoom: 1 }); });
    return () => cancelAnimationFrame(frame);
  }, [initialized, measurements, viewportSize, sourceItems, getNodes, setNodes, fitView]);

  return (
    <ReactFlow<ItemNode, DependencyEdgeType>
      nodes={nodes} edges={edges} nodeTypes={nodeTypes} edgeTypes={edgeTypes} onNodesChange={onNodesChange}
      nodesDraggable={false} nodesConnectable={false} edgesReconnectable={false} elementsSelectable={false}
      deleteKeyCode={null} zoomOnScroll={false} preventScrolling={false} minZoom={0.1} maxZoom={1.5}
      colorMode="dark" fitView fitViewOptions={{ padding: 0.2, minZoom: 0.1, maxZoom: 1 }}
    >
      <Background color="#30363d" gap={24} size={1} />
      <Panel position="top-right">
        <div className={styles.graphToolbar} role="toolbar" aria-label="Architecture diagram view">
          <Tooltip content="Zoom in" relationship="label">
            <Button size="small" icon={<AddRegular />} aria-label="Zoom in" onClick={() => { void zoomIn(); }} />
          </Tooltip>
          <Tooltip content="Zoom out" relationship="label">
            <Button size="small" icon={<SubtractRegular />} aria-label="Zoom out" onClick={() => { void zoomOut(); }} />
          </Tooltip>
          <Tooltip content="Fit architecture" relationship="label">
            <Button size="small" icon={<FullScreenMaximizeRegular />} aria-label="Fit architecture"
              onClick={() => { void fitView({ padding: 0.2, minZoom: 0.1, maxZoom: 1 }); }} />
          </Tooltip>
        </div>
      </Panel>
    </ReactFlow>
  );
}

export default function ArchitectureDiagram({ items }: { items: ArchitectureItem[] }) {
  return (
    <div className={styles.diagram} role="region" aria-label="Architecture dependency diagram">
      <ReactFlowProvider><DependencyCanvas items={items} /></ReactFlowProvider>
    </div>
  );
}