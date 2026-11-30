export type PresentationPhase = "idle" | "designing" | "review" | "building" | "ready" | "deploying" | "complete";

export interface PresentationState {
  phase: PresentationPhase;
  step: number;
  paused: boolean;
  deploymentStep: number;
}

export type PresentationAction =
  | { type: "start" | "tick" | "next" | "pause" | "approve" | "deploy" | "deploymentTick" | "reset" };

export const initialPresentation: PresentationState = { phase: "idle", step: -1, paused: false, deploymentStep: 0 };

export const presentationAgents = [
  { id: "scenario", name: "Scenario", role: "Business brief", verb: "Understanding the brief", duration: 3200 },
  { id: "architect", name: "Architect", role: "Solution design", verb: "Connecting the architecture", duration: 4600 },
  { id: "data", name: "Data", role: "Synthetic data", verb: "Shaping the data model", duration: 4000 },
  { id: "builder", name: "Builder", role: "Fabric workloads", verb: "Assembling the workloads", duration: 4600 },
  { id: "reviewer", name: "Reviewer", role: "Quality review", verb: "Reviewing the design", duration: 3600 },
  { id: "packager", name: "Packager", role: "Deployment handoff", verb: "Preparing the handoff", duration: 3200 },
] as const;

export function presentationReducer(state: PresentationState, action: PresentationAction): PresentationState {
  if (action.type === "reset") return { ...initialPresentation };
  if (action.type === "start") return { ...initialPresentation, phase: "designing", step: 0 };
  if (action.type === "approve" && state.phase === "review") return { ...state, phase: "building", step: 3, paused: false };
  if (action.type === "deploy" && state.phase === "ready") return { ...state, phase: "deploying", deploymentStep: 0 };
  if (action.type === "deploymentTick" && state.phase === "deploying") {
    return state.deploymentStep === 3
      ? { ...state, phase: "complete", deploymentStep: 4 }
      : { ...state, deploymentStep: state.deploymentStep + 1 };
  }
  if (state.phase !== "designing" && state.phase !== "building") return state;
  if (action.type === "pause") return { ...state, paused: !state.paused };
  if (action.type !== "next" && (action.type !== "tick" || state.paused)) return state;
  if (state.step === 2) return { ...state, phase: "review", paused: false };
  if (state.step === 5) return { ...state, phase: "ready", paused: false };
  return { ...state, step: state.step + 1 };
}

export function presentationAgentStatus(state: PresentationState, index: number): "waiting" | "active" | "done" {
  if (state.phase === "idle" || index > state.step) return "waiting";
  if (index === state.step && (state.phase === "designing" || state.phase === "building")) return "active";
  return "done";
}

export interface PresentationItem {
  id: string;
  name: string;
  itemType: string;
  description: string;
  stage: number;
  position: { x: number; y: number };
  dependsOn: string[];
}

export interface PresentationScenario {
  id: string;
  label: string;
  title: string;
  category: string;
  brief: string;
  workspace: string;
  source: string;
  event: string;
  outcome: string;
  tables: { name: string; rows: string; columns: string[] }[];
  metrics: { label: string; value: string; detail: string }[];
  messages: string[];
}

export const presentationScenarios: PresentationScenario[] = [
  {
    id: "football", label: "Match-day intelligence", title: "Match-day intelligence", category: "Sports / Real-Time Intelligence",
    brief: "Create a real-time football demo with player statistics, five data tables, and a match-day dashboard. Include Messi with synthetic match data.",
    workspace: "match-day-demo", source: "Match simulator", event: "Player events", outcome: "Follow every play. See the whole match.",
    tables: [
      { name: "players", rows: "22", columns: ["player_id", "name", "team", "position"] },
      { name: "matches", rows: "1", columns: ["match_id", "home_team", "away_team", "kickoff"] },
      { name: "player_events", rows: "2,700", columns: ["event_time", "player_id", "event_type", "value"] },
      { name: "player_metrics", rows: "180", columns: ["player_id", "minute", "distance_m", "speed_kmh"] },
      { name: "team_summary", rows: "24", columns: ["team", "minute", "possession_pct", "shots"] },
    ],
    metrics: [
      { label: "Match clock", value: "67:24", detail: "Second half" },
      { label: "Events received", value: "2,148", detail: "18 in the last minute" },
      { label: "Top speed", value: "32.4", detail: "km/h / Messi" },
      { label: "Possession", value: "62%", detail: "Azul FC" },
    ],
    messages: [
      "A match-day story built around live player performance. Messi stays in the spotlight, with clearly synthetic statistics.",
      "Stream player events into an Eventhouse, bring the match to life in a real-time dashboard, and retain a replay in a Lakehouse.",
      "Five connected tables: players, matches, events, metrics, and team summaries. Every match event links back to a player.",
      "The simulator, event routing, KQL views, and match-day dashboard are taking shape around the same data model.",
      "Reviewing the story from kickoff to dashboard: connected components, consistent table names, and synthetic data labels.",
      "The architecture and five-table schema are assembled for the presentation. The deployment handoff is ready to preview.",
    ],
  },
  {
    id: "manufacturing", label: "Factory floor", title: "Factory floor intelligence", category: "Manufacturing / Real-Time Intelligence",
    brief: "Build a factory-floor demo that streams machine telemetry, spots temperature anomalies, and shows production quality on a live operations dashboard.",
    workspace: "factory-floor-demo", source: "Sensor simulator", event: "Machine telemetry", outcome: "See the signal before the line stops.",
    tables: [
      { name: "machines", rows: "12", columns: ["machine_id", "line", "machine_type", "status"] },
      { name: "telemetry", rows: "3,600", columns: ["event_time", "machine_id", "temperature", "vibration"] },
      { name: "production", rows: "240", columns: ["batch_id", "machine_id", "units", "defects"] },
      { name: "anomalies", rows: "18", columns: ["event_time", "machine_id", "severity", "reading"] },
      { name: "line_summary", rows: "48", columns: ["line", "minute", "throughput", "quality_pct"] },
    ],
    metrics: [
      { label: "Active machines", value: "12", detail: "Across 3 production lines" },
      { label: "Throughput", value: "864", detail: "units per hour" },
      { label: "Quality rate", value: "98.6%", detail: "Current shift" },
      { label: "Anomalies", value: "3", detail: "Temperature threshold" },
    ],
    messages: [
      "An operations story for the factory floor: spot unusual readings, compare production lines, and explain quality changes.",
      "Connect simulated machine signals to an Eventhouse and an operations dashboard, with historical events retained for replay.",
      "Five related tables cover equipment, sensor readings, production, anomalies, and line performance. All readings are synthetic.",
      "Assembling the sensor simulator, telemetry stream, anomaly queries, and production dashboard.",
      "Reviewing timestamp alignment, machine references, and the distinction between example anomalies and real incidents.",
      "The architecture and data schema are assembled. The factory-floor deployment handoff is ready to preview.",
    ],
  },
  {
    id: "retail", label: "Retail pulse", title: "Retail pulse", category: "Retail / Real-Time Intelligence",
    brief: "Create a retail demo with streaming sales, store performance, and low-stock signals. Give the audience a live view of revenue and the products that need attention.",
    workspace: "retail-pulse-demo", source: "Sales simulator", event: "Sales events", outcome: "A live pulse on every store.",
    tables: [
      { name: "stores", rows: "8", columns: ["store_id", "name", "region", "format"] },
      { name: "products", rows: "120", columns: ["product_id", "name", "category", "unit_price"] },
      { name: "sales_events", rows: "2,400", columns: ["event_time", "store_id", "product_id", "quantity"] },
      { name: "inventory", rows: "960", columns: ["store_id", "product_id", "stock", "reorder_point"] },
      { name: "store_summary", rows: "96", columns: ["store_id", "minute", "revenue", "transactions"] },
    ],
    metrics: [
      { label: "Revenue today", value: "$24,860", detail: "Across 8 stores" },
      { label: "Transactions", value: "1,284", detail: "Current trading day" },
      { label: "Basket value", value: "$19.36", detail: "Average per transaction" },
      { label: "Low-stock items", value: "7", detail: "At the reorder point" },
    ],
    messages: [
      "A trading-day story: follow sales as they arrive, compare stores, and surface the products approaching their reorder point.",
      "Route sales events through an Eventstream into an Eventhouse. A real-time dashboard shows the trading picture alongside a replay archive.",
      "Five tables connect stores, products, sales, inventory, and store summaries. The entire trading day uses synthetic transactions.",
      "Assembling the sales simulator, streaming route, stock queries, and retail operations dashboard.",
      "Reviewing product references, inventory thresholds, and revenue calculations in the example design.",
      "The retail architecture and five-table schema are assembled. The deployment handoff is ready to preview.",
    ],
  },
];

export function presentationItems(scenario: PresentationScenario): PresentationItem[] {
  return [
    { id: "source", name: scenario.source, itemType: "Notebook", description: "Produces repeatable synthetic events for the presentation.", stage: 0,
      position: { x: 0, y: 0 }, dependsOn: [] },
    { id: "stream", name: scenario.event, itemType: "Eventstream", description: "Routes the event feed to the analytics store and replay archive.", stage: 1,
      position: { x: 288, y: 0 }, dependsOn: ["source"] },
    { id: "house", name: "Live analytics", itemType: "Eventhouse", description: "Hosts the KQL database that serves real-time queries.", stage: 1,
      position: { x: 576, y: 0 }, dependsOn: ["stream"] },
    { id: "database", name: "Event data", itemType: "KQLDatabase", description: `Contains the ${scenario.tables.length} related tables used by the dashboard.`, stage: 2,
      position: { x: 576, y: 214 }, dependsOn: ["house"] },
    { id: "dashboard", name: "Live dashboard", itemType: "KQLDashboard", description: scenario.outcome, stage: 1,
      position: { x: 864, y: 214 }, dependsOn: ["database"] },
    { id: "archive", name: "Replay archive", itemType: "Lakehouse", description: "Retains event history for a repeatable, explainable demo.", stage: 1,
      position: { x: 288, y: 214 }, dependsOn: ["stream"] },
  ];
}

export function presentationExport(scenario: PresentationScenario, brief: string) {
  return {
    mode: "presentation", simulated: true, deployable: false,
    title: scenario.title, template: scenario.id, brief,
    items: presentationItems(scenario).map(({ id, name, itemType, description, dependsOn }) => ({ id, name, itemType, description, dependsOn })),
    tables: scenario.tables,
  };
}