"use client";

import { useEffect, useReducer, useRef, useState, type CSSProperties, type ReactElement } from "react";
import {
  Button, Dialog, DialogActions, DialogBody, DialogContent, DialogSurface, DialogTitle,
  Field, Input, Tab, TabList, Textarea, Tooltip,
} from "@fluentui/react-components";
import {
  AddRegular, ArrowClockwiseRegular, ArrowDownloadRegular, ArrowRightRegular,
  BoxRegular, CheckmarkCircleRegular, CheckmarkRegular, ChevronRightRegular, CodeRegular,
  CopyRegular, DatabaseRegular, DismissRegular, DocumentRegular, EditRegular, FolderOpenRegular,
  FullScreenMaximizeRegular, GridRegular, NextRegular, OrganizationRegular, PauseRegular,
  PlayRegular, ShieldCheckmarkRegular, SparkleRegular, SubtractRegular, TableRegular,
} from "@fluentui/react-icons";
import {
  Background, Handle, MarkerType, Panel, Position, ReactFlow, ReactFlowProvider, useNodesInitialized, useReactFlow, useStore,
  type Edge, type Node, type NodeProps,
} from "@xyflow/react";
import {
  initialPresentation, presentationAgents, presentationAgentStatus, presentationExport, presentationItems,
  presentationReducer, presentationScenarios, type PresentationItem, type PresentationScenario,
  type PresentationState,
} from "@/lib/authoringPresentation";
import { ArchitectureItemIcon, architectureItemLabel } from "./ArchitectureDiagram";
import "@xyflow/react/dist/style.css";
import styles from "./PresentationStudio.module.css";

const agentIcons = [SparkleRegular, OrganizationRegular, DatabaseRegular, CodeRegular, ShieldCheckmarkRegular, BoxRegular];
const deploymentSteps = ["Prepare workspace", "Arrange Fabric items", "Load synthetic data", "Open the sample dashboard"];
type StudioView = "architecture" | "data" | "code" | "dashboard";
type StudioNode = Node<{
  item: PresentationItem; revealed: boolean; active: boolean; selected: boolean; prepared: boolean; inspect: (id: string) => void;
}, "studioItem">;

function IconButton({ label, children, onClick, disabled, pressed }: {
  label: string; children: ReactElement; onClick: () => void; disabled?: boolean; pressed?: boolean;
}) {
  return <Tooltip content={label} relationship="label">
    <Button appearance="subtle" icon={children} aria-label={label} aria-pressed={pressed} onClick={onClick} disabled={disabled} />
  </Tooltip>;
}

function FabricNode({ data }: NodeProps<StudioNode>) {
  return <>
    <Handle type="target" position={Position.Left} id="left" isConnectable={false} />
    <Handle type="target" position={Position.Top} id="top" isConnectable={false} />
    <button type="button" className={styles.fabricNode} data-revealed={data.revealed} data-active={data.active} data-item={data.item.itemType}
      aria-pressed={data.selected} onClick={() => data.inspect(data.item.id)} aria-label={`Inspect ${data.item.name}`}>
      <div className={styles.nodeHeading}><ArchitectureItemIcon itemType={data.item.itemType} />
        <span className={styles.nodeState}>{data.prepared ? <CheckmarkCircleRegular /> : data.revealed ? <CheckmarkRegular /> : <span />}</span>
      </div>
      <span className={styles.nodeType}>{architectureItemLabel(data.item.itemType)}</span>
      <strong>{data.item.name}</strong>
      <span className={styles.nodePort}>{data.item.id === "source" ? "Synthetic events" : data.item.id === "database" ? "5 related tables" : data.prepared ? "Example prepared" : "Fabric workload"}</span>
    </button>
    <Handle type="source" position={Position.Right} id="right" isConnectable={false} />
    <Handle type="source" position={Position.Bottom} id="bottom" isConnectable={false} />
  </>;
}

const studioNodeTypes = { studioItem: FabricNode };

function CanvasTools() {
  const { fitView, zoomIn, zoomOut } = useReactFlow();
  const initialized = useNodesInitialized();
  const viewportSize = useStore(state => `${state.width}:${state.height}`);
  useEffect(() => {
    if (initialized) void fitView({ padding: 0.08, maxZoom: 1.1 });
  }, [initialized, viewportSize, fitView]);
  return <Panel position="bottom-left" className={styles.canvasTools}>
    <IconButton label="Zoom in" onClick={() => { void zoomIn({ duration: 200 }); }}><AddRegular /></IconButton>
    <IconButton label="Zoom out" onClick={() => { void zoomOut({ duration: 200 }); }}><SubtractRegular /></IconButton>
    <IconButton label="Fit architecture" onClick={() => { void fitView({ padding: 0.08, duration: 350 }); }}><FullScreenMaximizeRegular /></IconButton>
  </Panel>;
}

function ArchitectureCanvas({ scenario, state, selected, onSelect }: {
  scenario: PresentationScenario; state: PresentationState; selected: string; onSelect: (id: string) => void;
}) {
  const items = presentationItems(scenario);
  const nodes: StudioNode[] = items.map(item => ({
    id: item.id, type: "studioItem", position: item.position,
    data: { item, revealed: state.step >= item.stage, prepared: state.step >= 4,
      active: state.phase === "designing" ? state.step === item.stage : state.phase === "building" && ["source", "dashboard"].includes(item.id),
      selected: selected === item.id, inspect: onSelect },
    style: { width: 224 },
  }));
  const edges: Edge[] = items.flatMap(item => item.dependsOn.map(source => {
    const vertical = (source === "house" && item.id === "database") || item.id === "archive";
    const revealed = state.step >= item.stage;
    return {
      id: `${source}-${item.id}`, source, target: item.id, type: "smoothstep",
      sourceHandle: vertical ? "bottom" : "right", targetHandle: vertical ? "top" : "left",
      animated: revealed && !state.paused && ["designing", "building"].includes(state.phase),
      label: source === "house" ? "contains" : undefined,
      labelStyle: { fill: "var(--cp-text-muted)", fontSize: 12 },
      labelBgStyle: { fill: "var(--cp-bg)" },
      style: { stroke: revealed ? "var(--cp-accent)" : "var(--cp-border-strong)", strokeWidth: 2, opacity: revealed ? 0.85 : 0.5 },
      markerEnd: { type: MarkerType.ArrowClosed, color: revealed ? "var(--cp-accent)" : "var(--cp-border-strong)" },
    };
  }));
  return <>
    <div className={styles.canvas} aria-label="Interactive Fabric architecture">
      <ReactFlowProvider>
        <ReactFlow<StudioNode> key={scenario.id} nodes={nodes} edges={edges} nodeTypes={studioNodeTypes}
          onNodeClick={(_, node) => onSelect(node.id)}
          nodesDraggable={false} nodesConnectable={false} nodesFocusable={false} edgesFocusable={false}
          elementsSelectable={false} deleteKeyCode={null} zoomOnScroll={false} preventScrolling={false}
          minZoom={0.25} maxZoom={1.6} fitView fitViewOptions={{ padding: 0.08, maxZoom: 1.1 }} colorMode="dark">
          <Background color="var(--cp-border)" gap={22} size={1} />
          <Panel position="top-left"><span className={styles.canvasLabel}>Source <ChevronRightRegular /> Ingest <ChevronRightRegular /> Analyze <ChevronRightRegular /> Act</span></Panel>
          <CanvasTools />
        </ReactFlow>
      </ReactFlowProvider>
    </div>
    <div className={styles.mobileArchitecture} aria-label="Fabric architecture components">
      {items.map(item => <button type="button" key={item.id} onClick={() => onSelect(item.id)}
        className={styles.mobileNode} aria-pressed={selected === item.id} data-revealed={state.step >= item.stage}>
        <ArchitectureItemIcon itemType={item.itemType} />
        <span><small>{architectureItemLabel(item.itemType)}</small><strong>{item.name}</strong></span>
        {state.step >= item.stage ? <CheckmarkRegular /> : <ChevronRightRegular />}
      </button>)}
    </div>
  </>;
}

function DataModel({ scenario }: { scenario: PresentationScenario }) {
  return <div className={styles.dataModel}>
    <div className={styles.viewHeading}><span><DatabaseRegular /> KQL database</span><span>5 tables / Synthetic records</span></div>
    {scenario.tables.map((table, index) => <section key={table.name} className={styles.tableDefinition}>
      <div className={styles.tableTitle}><TableRegular /><strong>{table.name}</strong><span>{table.rows} sample rows</span></div>
      <div className={styles.columns}>{table.columns.map(column => <span key={column}>
        <span className={styles.columnType}>{column.endsWith("_id") ? "ID" : column.includes("time") || column.includes("minute") ? "TIME" : "COL"}</span>{column}
      </span>)}</div>
      {index > 0 && <span className={styles.tableRelation}>Part of the {scenario.label.toLowerCase()} model</span>}
    </section>)}
  </div>;
}

function exampleArtifacts(scenario: PresentationScenario, brief: string) {
  return [
    { name: "01_sample_events.py", language: "Python", content: `import json\nfrom random import Random\n\nrandom = Random(42)\n\nevents = [\n    {\n        "event_id": index,\n        "entity_id": f"entity_{index % 22 + 1:02d}",\n        "minute": index // 10,\n        "value": round(random.uniform(12, 32), 1),\n    }\n    for index in range(900)\n]\n\nprint(json.dumps(events, indent=2))` },
    { name: "02_event_volume.kql", language: "KQL", content: `${scenario.tables.find(table => table.name.includes("events") || table.name === "telemetry")!.name}\n| where event_time > ago(1h)\n| summarize\n    EventCount = count()\n  by bin(event_time, 1m)\n| order by event_time asc\n| render timechart` },
    { name: "demo.blueprint.json", language: "JSON", content: JSON.stringify(presentationExport(scenario, brief), null, 2) },
  ];
}

function CodePreview({ scenario, brief }: { scenario: PresentationScenario; brief: string }) {
  const [selected, setSelected] = useState(0);
  const [copyState, setCopyState] = useState("Copy example");
  const artifacts = exampleArtifacts(scenario, brief);
  const artifact = artifacts[selected];
  useEffect(() => {
    if (copyState === "Copy example") return;
    const timer = setTimeout(() => setCopyState("Copy example"), 2500);
    return () => clearTimeout(timer);
  }, [copyState]);
  return <div className={styles.codeWorkspace}>
    <TabList className={styles.fileTabs} selectedValue={selected} onTabSelect={(_, data) => setSelected(Number(data.value))} aria-label="Example files">
      {artifacts.map((entry, index) => <Tab key={entry.name} value={index} icon={index === 2 ? <DocumentRegular /> : <CodeRegular />}>{entry.name}</Tab>)}
    </TabList>
    <div className={styles.viewHeading}><span>{artifact.language} / Example artifact</span>
      <IconButton label={copyState} onClick={() => {
        void navigator.clipboard.writeText(artifact.content).then(() => setCopyState("Copied"), () => setCopyState("Select the code to copy"));
      }}>{copyState === "Copied" ? <CheckmarkRegular /> : <CopyRegular />}</IconButton>
    </div>
    <pre className={styles.code} tabIndex={0} aria-label={artifact.name}><code>{artifact.content.split("\n").map((line, index) =>
      <span className={styles.codeLine} key={index}><span aria-hidden className={styles.lineNumber}>{String(index + 1).padStart(2, "0")}</span>
        <span data-keyword={/^(import|from|print|\||\s*"(mode|simulated|deployable)")/.test(line)}>{line || " "}</span></span>)}</code></pre>
  </div>;
}

function SampleDashboard({ scenario }: { scenario: PresentationScenario }) {
  const values = [18, 23, 20, 32, 29, 38, 46, 41, 55, 47, 64, 60, 74, 69, 78, 72, 86, 80, 92, 88];
  const rankings = scenario.id === "football" ? ["Messi", "Alvarez", "Silva", "Santos"]
    : scenario.id === "manufacturing" ? ["Line A", "Line B", "Line C", "Inspection"] : ["Central", "Riverside", "Market square", "West end"];
  return <div className={styles.dashboard}>
    <div className={styles.dashboardHeader}><div><span className={styles.eyebrow}>Real-time dashboard</span><h3>{scenario.title}</h3></div>
      <span className={styles.sampleBadge}>Synthetic preview</span></div>
    <div className={styles.metrics}>{scenario.metrics.map(metric => <div key={metric.label}>
      <span>{metric.label}</span><strong>{metric.value}</strong><small>{metric.detail}</small>
    </div>)}</div>
    <div className={styles.chartGrid}>
      <section className={styles.trendChart}><div className={styles.chartHeading}><h4>Sample event volume</h4><span>Last 20 minutes</span></div>
        <svg viewBox="0 0 600 164" role="img" aria-label="Synthetic event counts increasing from 18 to 88 over twenty minutes">
          {[30, 80, 130].map(height => <line key={height} x1="0" y1={height} x2="600" y2={height} className={styles.chartGridLine} />)}
          <polygon points={`0,156 ${values.map((value, index) => `${index * 600 / 19},${156 - value * 1.4}`).join(" ")} 600,156`} className={styles.chartArea} />
          <polyline points={values.map((value, index) => `${index * 600 / 19},${156 - value * 1.4}`).join(" ")} className={styles.chartLine} />
        </svg><div className={styles.chartAxis}><span>20 min ago</span><span>10 min ago</span><span>Now</span></div>
      </section>
      <section className={styles.rankingChart}><div className={styles.chartHeading}><h4>{scenario.id === "football" ? "Player activity" : "Activity by location"}</h4><span>Sample index</span></div>
        {rankings.map((name, index) => <div className={styles.ranking} key={name}><div><span>{name}</span><strong>{92 - index * 9}</strong></div>
          <div className={styles.barTrack}><span style={{ width: `${92 - index * 9}%` }} /></div></div>)}
      </section>
    </div>
    <div className={styles.dashboardFoot}><span className={styles.statusDot} /> Sample data only<span>No live connection</span></div>
  </div>;
}

export default function PresentationStudio({ onOpenWorkspace }: { onOpenWorkspace: () => void }) {
  const studioRef = useRef<HTMLDivElement>(null);
  const [interactive, setInteractive] = useState(false);
  const [scenarioId, setScenarioId] = useState("football");
  const scenario = presentationScenarios.find(entry => entry.id === scenarioId)!;
  const [brief, setBrief] = useState(scenario.brief);
  const [state, dispatch] = useReducer(presentationReducer, initialPresentation);
  const [view, setView] = useState<StudioView>("architecture");
  const [selectedNode, setSelectedNode] = useState("");
  const [selectedAgent, setSelectedAgent] = useState<number | null>(null);
  const [speed, setSpeed] = useState(1);
  const [focused, setFocused] = useState(false);
  const [deployOpen, setDeployOpen] = useState(false);
  const [workspaceName, setWorkspaceName] = useState(scenario.workspace);
  const [downloaded, setDownloaded] = useState(false);
  const running = state.phase === "designing" || state.phase === "building";
  const ready = ["ready", "deploying", "complete"].includes(state.phase);
  const activeAgent = selectedAgent ?? Math.max(0, state.step);
  const AgentIcon = agentIcons[activeAgent];
  const items = presentationItems(scenario);
  const inspected = items.find(item => item.id === selectedNode);
  const currentAgent = presentationAgents[Math.max(0, state.step)];
  const workspaceValid = /^[A-Za-z0-9][A-Za-z0-9 _()-]{0,99}$/.test(workspaceName.trim());

  useEffect(() => setInteractive(true), []);

  useEffect(() => {
    function measureAvailableSpace() {
      const element = studioRef.current;
      if (!element) return;
      const offset = focused ? 0 : Math.max(0, element.getBoundingClientRect().top + window.scrollY);
      const value = `${Math.round(offset)}px`;
      if (element.style.getPropertyValue("--studio-offset") !== value) element.style.setProperty("--studio-offset", value);
    }
    const observer = new ResizeObserver(measureAvailableSpace);
    observer.observe(document.body);
    window.addEventListener("resize", measureAvailableSpace);
    measureAvailableSpace();
    return () => { observer.disconnect(); window.removeEventListener("resize", measureAvailableSpace); };
  }, [focused]);

  useEffect(() => {
    if ((!running && state.phase !== "deploying") || state.paused) return;
    const timer = setTimeout(() => dispatch({ type: state.phase === "deploying" ? "deploymentTick" : "tick" }),
      (state.phase === "deploying" ? 1100 : presentationAgents[state.step].duration) / speed);
    return () => clearTimeout(timer);
  }, [running, state.phase, state.step, state.paused, state.deploymentStep, speed]);

  useEffect(() => {
    if (!focused) return;
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    function onKey(event: KeyboardEvent) { if (event.key === "Escape" && !deployOpen) setFocused(false); }
    document.addEventListener("keydown", onKey);
    return () => {
      document.body.style.overflow = previousOverflow;
      document.removeEventListener("keydown", onKey);
    };
  }, [focused, deployOpen]);

  useEffect(() => {
    if (!downloaded) return;
    const timer = setTimeout(() => setDownloaded(false), 2600);
    return () => clearTimeout(timer);
  }, [downloaded]);

  function changeScenario(id: string) {
    const next = presentationScenarios.find(entry => entry.id === id)!;
    setScenarioId(id); setBrief(next.brief); setWorkspaceName(next.workspace);
    setSelectedAgent(null); setSelectedNode(""); setView("architecture"); setDeployOpen(false);
    dispatch({ type: "reset" });
  }

  function start() {
    if (!brief.trim()) return;
    setSelectedAgent(null); setSelectedNode(""); setView("architecture"); setDeployOpen(false); dispatch({ type: "start" });
  }

  function downloadBlueprint() {
    const blob = new Blob([JSON.stringify(presentationExport(scenario, brief), null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url; link.download = `${scenario.workspace}.blueprint.json`; link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000); setDownloaded(true);
  }

  const status = state.phase === "idle" ? "Ready for your brief" : state.phase === "review" ? "Your architecture is ready"
    : ready ? state.phase === "complete" ? "Preview complete" : state.phase === "deploying" ? "Deployment preview" : "Ready to present"
    : state.paused ? "Presentation paused" : currentAgent.verb;

  return <div ref={studioRef} className={styles.studio} data-presentation="true" data-focused={focused} data-ready={interactive} data-phase={state.phase}>
    <header className={styles.studioHeader}>
      <div className={styles.studioBrand}><div><h1>Create a demo</h1><span>Agent studio</span></div>
        <Tooltip content="Template-based simulation. No model calls or cloud resources." relationship="description"><span className={styles.presentationBadge}>Presentation</span></Tooltip>
      </div>
      <div className={styles.headerActions}>
        {state.phase !== "idle" && <Button appearance="subtle" icon={<EditRegular />} aria-label="Edit brief" disabled={state.phase === "deploying"} onClick={() => {
          setSelectedAgent(null); setSelectedNode(""); setView("architecture"); dispatch({ type: "reset" });
        }}><span className={styles.editBriefLabel}>Edit brief</span></Button>}
        <Tooltip content="Saved projects" relationship="label"><Button appearance="subtle" icon={<FolderOpenRegular />} aria-label="Saved projects" onClick={onOpenWorkspace}><span className={styles.savedProjectsLabel}>Saved projects</span></Button></Tooltip>
        <IconButton label={focused ? "Exit focus view" : "Focus view"} onClick={() => setFocused(value => !value)} pressed={focused}>
          {focused ? <DismissRegular /> : <FullScreenMaximizeRegular />}
        </IconButton>
      </div>
    </header>

    <div className={styles.workspace} data-brief-open={state.phase === "idle"}>
      {state.phase === "idle" && <aside className={styles.sidebar} aria-label="Presentation brief">
        <div className={styles.sidebarHeading}><span className={styles.sectionNumber}>01</span><h2>The brief</h2></div>
        <label className={styles.selectLabel} htmlFor="presentation-scenario">Scenario template</label>
        <select id="presentation-scenario" className={styles.scenarioSelect} value={scenarioId} onChange={event => changeScenario(event.target.value)} disabled={!interactive}>
          {presentationScenarios.map(entry => <option value={entry.id} key={entry.id}>{entry.label}</option>)}
        </select>
        <form className={styles.briefForm} onSubmit={event => { event.preventDefault(); start(); }}>
          <Field label="What do you want to demonstrate?">
            <Textarea value={brief} onChange={(_, data) => setBrief(data.value)} rows={8} resize="vertical" maxLength={2000} disabled={!interactive}
              placeholder="Describe your audience, your data, and the moment that matters." />
          </Field>
          <div className={styles.briefMeta}><span><span className={styles.statusDot} /> Synthetic data</span><span>{brief.length}/2000</span></div>
          <Button type="submit" className={styles.primaryButton} appearance="primary" icon={<SparkleRegular />} disabled={!interactive || !brief.trim()}>Create architecture</Button>
        </form>

        <section className={styles.scope}>
          <h3>In this demo</h3>
          <p>{scenario.outcome}</p>
          <div><TableRegular /><span>5 connected tables</span><span className={styles.scopeValue}>Data</span></div>
          <div><OrganizationRegular /><span>6 Fabric components</span><span className={styles.scopeValue}>Design</span></div>
          <div><GridRegular /><span>Real-time dashboard</span><span className={styles.scopeValue}>Insight</span></div>
        </section>

        <div className={styles.localNotice}><ShieldCheckmarkRegular /><span>Browser-only presentation.<br />No model or Fabric calls.</span></div>
      </aside>}

      <div className={styles.workbench}>
        <section className={styles.agentSection} aria-label="Agent team">
          <div className={styles.agentRail}>
            {presentationAgents.map((agent, index) => {
              const Icon = agentIcons[index];
              const agentStatus = presentationAgentStatus(state, index);
              return <button type="button" key={agent.id} className={styles.agent} data-agent={agent.id} data-status={agentStatus}
                data-paused={state.paused} aria-label={`${agent.name} agent, ${agentStatus}`} aria-pressed={activeAgent === index && state.phase !== "idle"}
                onClick={() => setSelectedAgent(index)} style={{ "--agent-duration": `${agent.duration / speed}ms` } as CSSProperties}>
                <span className={styles.agentBubble}><Icon /><span className={styles.agentCheck}>{agentStatus === "done" ? <CheckmarkRegular /> : <span />}</span></span>
                <strong>{agent.name}</strong><span className={styles.agentRole}>{agent.role}</span>
              </button>;
            })}
          </div>
          <div className={styles.agentMessage} data-agent={presentationAgents[activeAgent].id} key={`${activeAgent}:${state.phase === "idle"}`}>
            <span className={styles.messageIcon}><AgentIcon /></span>
            <div><div className={styles.messageHeading}><strong>{presentationAgents[activeAgent].name} agent</strong>
              <span>{state.phase === "idle" ? "Ready" : presentationAgentStatus(state, activeAgent) === "active" ? state.paused ? "Paused" : "Working" : presentationAgentStatus(state, activeAgent) === "done" ? "Handoff complete" : "Queued"}</span></div>
              <p>{state.phase === "idle" ? scenario.outcome : presentationAgentStatus(state, activeAgent) === "waiting" ? `Next up: ${presentationAgents[activeAgent].role.toLowerCase()}.` : scenario.messages[activeAgent]}</p>
            </div>
            {state.phase !== "idle" && presentationAgentStatus(state, activeAgent) !== "waiting" && <IconButton label="View agent output" onClick={() => setView(activeAgent === 2 ? "data" : activeAgent === 3 || activeAgent === 5 ? "code" : "architecture")}><ArrowRightRegular /></IconButton>}
          </div>
        </section>

        <section className={styles.designSection} aria-label="Demo design">
          <div className={styles.designHeader}><div><span className={styles.eyebrow}>{scenario.category}</span><h2>{scenario.title}</h2></div>
            <span className={styles.designBadge} data-ready={ready}>{state.phase === "idle" ? "Draft blueprint" : state.phase === "review" ? "Ready for review" : ready ? "Presentation ready" : "Taking shape"}</span>
          </div>
          <TabList selectedValue={view} onTabSelect={(_, data) => setView(data.value as StudioView)} className={styles.viewTabs} aria-label="Demo design views">
            <Tab value="architecture" icon={<OrganizationRegular />}>Architecture</Tab>
            <Tab value="data" icon={<TableRegular />}>Data model</Tab>
            <Tab value="code" icon={<CodeRegular />}>Example code</Tab>
            <Tab value="dashboard" icon={<GridRegular />}>Dashboard</Tab>
          </TabList>
          <div className={styles.viewContent}>
            {view === "architecture" && <>
              <ArchitectureCanvas scenario={scenario} state={state} selected={selectedNode} onSelect={setSelectedNode} />
              {inspected && <div className={styles.inspector} aria-label="Component details"><ArchitectureItemIcon itemType={inspected.itemType} />
                <div><strong>{inspected.name}<span>{architectureItemLabel(inspected.itemType)}</span></strong><p>{inspected.description}</p></div>
                <IconButton label="View component output" onClick={() => setView(inspected.id === "dashboard" ? "dashboard" : inspected.id === "source" ? "code" : "data")}><ArrowRightRegular /></IconButton>
                <IconButton label="Close component details" onClick={() => setSelectedNode("")}><DismissRegular /></IconButton>
              </div>}
            </>}
            {view === "data" && <DataModel scenario={scenario} />}
            {view === "code" && <CodePreview key={scenario.id} scenario={scenario} brief={brief} />}
            {view === "dashboard" && <SampleDashboard scenario={scenario} />}
          </div>
        </section>

        <footer className={styles.handoff} data-ready={ready}>
          <div className={styles.handoffStatus}><span className={styles.handoffIcon} data-running={running && !state.paused}>{ready ? <CheckmarkCircleRegular /> : state.phase === "review" ? <ShieldCheckmarkRegular /> : <SparkleRegular />}</span>
            <div><strong role="status">{status}</strong><span>{state.phase === "idle" ? "Template-based preview / No cloud connection" : state.phase === "review" ? "Your approval starts the next three agents." : ready ? "Simulation only / No resources created" : `Step ${state.step + 1} of 6 / ${state.paused ? "Paused" : "Agent handoff in progress"}`}</span></div>
          </div>
          <div className={styles.handoffActions}>
            <div className={styles.playback} role="toolbar" aria-label="Presentation playback">
              <select aria-label="Playback speed" value={speed} onChange={event => setSpeed(Number(event.target.value))}>
                <option value={1}>1x</option><option value={1.5}>1.5x</option><option value={2}>2x</option>
              </select>
              <IconButton label={state.paused ? "Resume presentation" : "Pause presentation"} onClick={() => dispatch({ type: "pause" })} disabled={!running}>{state.paused ? <PlayRegular /> : <PauseRegular />}</IconButton>
              <IconButton label="Next agent" onClick={() => { setSelectedAgent(null); dispatch({ type: "next" }); }} disabled={!running}><NextRegular /></IconButton>
              <IconButton label="Replay presentation" onClick={start} disabled={state.phase === "idle" || state.phase === "deploying" || !brief.trim()}><ArrowClockwiseRegular /></IconButton>
            </div>
            {ready && <Tooltip content={downloaded ? "Blueprint downloaded" : "Download presentation blueprint"} relationship="label">
              <Button icon={downloaded ? <CheckmarkRegular /> : <ArrowDownloadRegular />} aria-label="Download presentation blueprint" onClick={downloadBlueprint}><span className={styles.blueprintLabel}>Blueprint</span></Button>
            </Tooltip>}
            {state.phase === "review" ? <Button className={styles.primaryButton} appearance="primary" icon={<CheckmarkRegular />} onClick={() => {
              setSelectedAgent(null); dispatch({ type: "approve" });
            }}>Approve architecture</Button>
              : ready && <Button className={styles.primaryButton} appearance="primary" icon={<PlayRegular />} onClick={() => setDeployOpen(true)}>
                {state.phase === "deploying" ? "View deployment" : state.phase === "complete" ? "View preview" : "Deploy"}
              </Button>}
          </div>
        </footer>
      </div>
    </div>

    <Dialog open={deployOpen} onOpenChange={(_, data) => setDeployOpen(data.open)}>
      <DialogSurface className={styles.deploymentDialog}><DialogBody>
        <DialogTitle action={<Button appearance="subtle" icon={<DismissRegular />} aria-label="Close deployment preview" onClick={() => setDeployOpen(false)} />}>
          {state.phase === "complete" ? "Your demo is on stage" : "Deploy your demo"}
        </DialogTitle>
        <DialogContent>
          {state.phase === "ready" ? <>
            <Field label="Workspace name" required validationState={!workspaceValid ? "error" : "none"}
              validationMessage={!workspaceValid ? "Use 1-100 letters, numbers, spaces, underscores, parentheses, or hyphens." : undefined}>
              <Input value={workspaceName} onChange={(_, data) => setWorkspaceName(data.value)} maxLength={100} autoComplete="off" />
            </Field>
            <div className={styles.deploymentSummary}><div><span>Target</span><strong>Presentation sandbox</strong></div><div><span>Blueprint</span><strong>6 components / 5 tables</strong></div><div><span>Data</span><strong>Synthetic</strong></div></div>
          </> : <>
            <div className={styles.deploymentWorkspace}><OrganizationRegular /><div><strong>{workspaceName.trim()}</strong><span>Presentation sandbox</span></div></div>
            <ol className={styles.deploymentProgress}>{deploymentSteps.map((step, index) => <li key={step} data-done={state.deploymentStep > index} data-active={state.deploymentStep === index}>
              <span>{state.deploymentStep > index ? <CheckmarkRegular /> : String(index + 1).padStart(2, "0")}</span>
              <div><strong>{step}</strong><small>{state.deploymentStep > index ? "Previewed" : state.deploymentStep === index ? "Simulating..." : "Queued"}</small></div>
            </li>)}</ol>
            {state.phase === "complete" && <div className={styles.completion}><CheckmarkCircleRegular /><div><strong>Ready for the conversation.</strong><p>The sample dashboard is ready. Nothing was deployed to Fabric.</p></div></div>}
          </>}
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setDeployOpen(false)}>{state.phase === "deploying" ? "Minimize" : "Close"}</Button>
          {state.phase === "ready" && <Button appearance="primary" className={styles.primaryButton} icon={<PlayRegular />} disabled={!workspaceValid} onClick={() => dispatch({ type: "deploy" })}>Run deployment preview</Button>}
          {state.phase === "complete" && <Button appearance="primary" className={styles.primaryButton} icon={<GridRegular />} onClick={() => { setView("dashboard"); setDeployOpen(false); }}>View sample dashboard</Button>}
        </DialogActions>
      </DialogBody></DialogSurface>
    </Dialog>
  </div>;
}