"use client";

import { useParams, useSearchParams, useRouter } from "next/navigation";
import { Fragment, useState, useRef, useEffect, useCallback } from "react";
import { useAuth } from "@/lib/AuthProvider";
import { oneLakeScopes, popupRedirectUri } from "@/lib/msal";
import { Breadcrumbs } from "@/lib/Breadcrumbs";
import { industries } from "@/lib/industryCatalog";
import {
  fetchSubscriptions, fetchResourceGroups, fetchLocations, fetchDatasetPreview,
  startLiveStream, stopLiveStream, getStreamStatus, recordDemoView, recordAuthError,
} from "@/lib/api";
import type { ScenarioInfo, AzureSubscription, AzureResourceGroup, AzureLocation, DatasetPreview, StreamSession } from "@/lib/api";
// import type { DeployStep } from "@/lib/DeploymentContext";
import {
  Button,
  Card,
  Input,
  Select,
  Spinner,
  Text,
  Title2,
  Caption1,
  Divider,
  MessageBar,
  MessageBarBody,
  MessageBarActions,
  MessageBarTitle,
  Checkbox,
  ToggleButton,
  Link as FluentLink,
  Dialog,
  DialogSurface,
  DialogBody,
  DialogTitle,
  DialogContent,
  DialogActions,
  makeStyles,
  tokens,
} from "@fluentui/react-components";
import {
  ArrowLeftRegular,
  CheckmarkCircleFilled,
  DismissCircleFilled,
  CircleRegular,
  SubtractCircleRegular,
  ArrowRightRegular,
  DeleteRegular,
  OpenRegular,
  DatabaseRegular,
  TableRegular,
  DatabaseLink24Regular,
  Pulse24Regular,
  BrainCircuit24Regular,
  Database24Regular,
  DatabaseArrowRight24Regular,
  Sparkle24Regular,
  FlashRegular,
  Bot24Regular,
} from "@fluentui/react-icons";
import type { FluentIcon } from "@fluentui/react-icons";
import { DEMOS } from "@/lib/demoCatalog";
import { PRESENTER } from "@/lib/presenterContent";
import { explainError, classifyAuthError, type AuthError } from "@/lib/errorHelp";
import { AskFabbyButton } from "@/lib/FabbyProvider";
import { readDeploymentError } from "@/lib/deploymentErrors";

// Coerce an SSE error payload's `message` into a readable string. The backend
// usually sends a string, but some failure paths send a nested object (e.g.
// {detail: "..."} or an ARM error), which would otherwise render as
// "[object Object]" in the UI.
function coerceErrorMessage(message: unknown, fallback = "Deployment failed"): string {
  if (typeof message === "string" && message.trim()) return message;
  // FastAPI validation errors arrive as [{loc, msg, type}, ...].
  if (Array.isArray(message)) {
    const msgs = message
      .map((m) =>
        m && typeof m === "object" && typeof (m as Record<string, unknown>).msg === "string"
          ? (m as Record<string, string>).msg
          : typeof m === "string"
          ? m
          : null
      )
      .filter((s): s is string => Boolean(s));
    if (msgs.length) return msgs.join("; ");
  }
  if (message && typeof message === "object") {
    const o = message as Record<string, unknown>;
    const nested = o.message ?? o.detail ?? o.error ?? o.title;
    if (typeof nested === "string" && nested.trim()) return nested;
    if (nested && typeof nested === "object") return coerceErrorMessage(nested, fallback);
    try {
      const j = JSON.stringify(message);
      if (j && j !== "{}") return j;
    } catch { /* fall through */ }
  }
  return fallback;
}

// Build a default workspace name that satisfies the backend validator
// (<=100 chars; letters/numbers/spaces and , & _ - ( ) .). The descriptive
// "<industry> - Custom - <scenario title>" form can exceed 100 chars for long
// industry/scenario names (e.g. "Media, Telecommunications & Entertainment" +
// "Data Virtualization & Batch Analytics (Shortcuts)"), so fall back to a
// compact "<industry> - <feature>" form and hard-cap at 100.
function defaultWorkspaceName(
  industry: string,
  isCustom: boolean,
  scenarioTitle: string,
  feature?: string,
): string {
  const full = isCustom
    ? `${industry} - Custom - ${scenarioTitle}`
    : `${industry} - Standard`;
  if (full.length <= 100) return full;
  const compact = isCustom ? `${industry} - ${feature ?? scenarioTitle}` : full;
  return compact.slice(0, 100);
}

// Universal scenarios - identical across all industries (IDs match backend _scenarios/)
const ALL_SCENARIOS: ScenarioInfo[] = [
  {
    id: "data-virtualization-batch",
    title: "Data Virtualization & Batch Analytics (Shortcuts)",
    description: "Provision ADLS Gen2, connect external data in-place via Fabric Shortcuts, then process through Bronze→Silver→Gold medallion layers orchestrated with Data Factory pipelines.",
    estimatedTime: "20–30 min",
    tags: ["shortcut", "adls", "medallion", "pipeline"],
    enabled: true,
    requiresAzure: true,
    azureParams: [],
    feature: "Shortcuts",
  },
  {
    id: "real-time-intelligence",
    title: "Real-Time Intelligence",
    description: "Eventhouse + Eventstream for live data ingestion, KQL analytics, a Real-Time Dashboard, and an Activator for threshold-based alerts.",
    estimatedTime: "3–5 min",
    tags: ["eventhouse", "kql", "streaming", "activator"],
    enabled: true,
    requiresAzure: false,
    azureParams: [],
    feature: "RTI",
  },
  {
    id: "ai-ml",
    title: "AI & Machine Learning",
    description: "End-to-end ML lifecycle: feature engineering, SynapseML LightGBM model training, evaluation, and batch scoring with risk rankings.",
    estimatedTime: "15–25 min",
    tags: ["ml", "lightgbm", "experiment", "lakehouse"],
    enabled: true,
    requiresAzure: false,
    azureParams: [],
    feature: "Machine Learning",
  },
  {
    id: "data-warehouse",
    title: "Data Warehouse",
    description: "Fabric Warehouse with SQL-native ingestion, T-SQL transformations, semantic model, and Power BI.",
    estimatedTime: "12–18 min",
    tags: ["warehouse", "sql", "power-bi"],
    enabled: false,
    requiresAzure: false,
    azureParams: [],
    feature: "Power BI",
  },
  {
    id: "external-data-integration",
    title: "External Database Integration (Mirroring)",
    description: "Provision an Azure SQL Database, seed it with operational data, then mirror it into Fabric OneLake. Live, zero-ETL replication you can watch happen.",
    estimatedTime: "15–25 min",
    tags: ["mirroring", "azure-sql", "zero-etl", "replication"],
    enabled: true,
    requiresAzure: true,
    azureParams: [],
    feature: "Mirroring",
  },
  {
    id: "genai-applications",
    title: "Fabric IQ",
    description: "Showcase Fabric IQ: build a semantic ontology over this industry's data spanning a Lakehouse and an Eventhouse, bind it to real tables, and expose it through a Fabric Data Agent for natural-language, context-aware analytics over your business entities and relationships.",
    estimatedTime: "15–20 min",
    tags: ["fabric-iq", "ontology", "data-agent", "knowledge-graph"],
    enabled: true,
    requiresAzure: false,
    azureParams: [],
    feature: "Fabric IQ",
    prerequisites: [
      "Tenant setting \"Enable Ontology item (preview)\" turned on (Fabric Admin portal → Tenant settings). Without it the deploy fails at the create-ontology step.",
      "Paid F2+ (or P1+) capacity for the two data agents. Trial (FT1) deploys the ontology, lakehouse and eventhouse but skips the agents.",
      "Copilot tenant setting \"Users can use Copilot and other features powered by Azure OpenAI\" plus the Data agent item type enabled. Capacities outside the US/EU also need the cross-geo Azure OpenAI processing setting.",
    ],
  },
  {
    id: "fabric-foundry-agent",
    title: "Fabric & Foundry AI Agent",
    description: "Deploy a Fabric data foundation, publish a Fabric data agent over it, then provision a Microsoft Foundry agent grounded on that data - data + AI in one click. (Preview: provisions billable Azure Foundry resources in your subscription.)",
    estimatedTime: "20–30 min",
    tags: ["foundry", "ai-agent", "data-agent", "rag", "preview"],
    enabled: true,
    requiresAzure: true,
    azureParams: [],
    feature: "Foundry AI Agent",
  },
];

// Professional Fluent System icons per scenario (replaces emoji).
const SCENARIO_ICON: Record<string, FluentIcon> = {
  "data-virtualization-batch": DatabaseLink24Regular,
  "real-time-intelligence": Pulse24Regular,
  "ai-ml": BrainCircuit24Regular,
  "data-warehouse": Database24Regular,
  "external-data-integration": DatabaseArrowRight24Regular,
  "genai-applications": Sparkle24Regular,
  "fabric-foundry-agent": Bot24Regular,
};

const SCENARIO_FEATURES = [
  "RTI",
  "Fabric IQ",
  "Fabric Data Agents",
  "Foundry AI Agent",
  "Power BI",
  "Machine Learning",
  "Shortcuts",
  "Mirroring",
];

type DeployStep = {
  name: string;
  description: string;
  status: "pending" | "running" | "completed" | "failed" | "skipped";
  detail?: string | null;
  itemId?: string;
};

type SampleDataItem = {
  fileName: string;
  description: string;
  format: string;
  rows: number;
};

/* Item logos - OFFICIAL icons only. Fabric item types use the official Fabric
   item SVGs (@fabric-msft/svg-icons); Azure resources use the official Azure
   architecture icons. No lookalike glyphs - the letter fallback survives only
   for unknown future types. */

// The Fabric REST API still calls the Activator item type "Reflex" - show users
// the current product name while keeping the API type internally.
const TYPE_DISPLAY: Record<string, string> = { Reflex: "Activator" };
const displayType = (t: string) => TYPE_DISPLAY[t] ?? t;

function FabricItemIcon({ type, size = 16 }: { type: string; size?: number }) {
  const FILE_MAP: Record<string, string> = {
    // Fabric items - official Fabric item icons
    Lakehouse: "lakehouse_24_item.svg",
    Notebook: "notebook_24_item.svg",
    SemanticModel: "semantic_model_24_item.svg",
    Report: "report_24_item.svg",
    DataPipeline: "pipeline_24_item.svg",
    Dashboard: "dashboard_24_item.svg",
    Eventhouse: "eventhouse_24_item.svg",
    KQLDatabase: "kql_database_24_item.svg",
    KQLDashboard: "real_time_dashboard_24_item.svg",
    Eventstream: "eventstream_24_item.svg",
    KQLQueryset: "kql_queryset_24_item.svg",
    Reflex: "bolt.svg",
    Connection: "links_24_item.svg",
    Shortcut: "links_24_item.svg",
    Workspace: "group_workspace_24_non-item.svg",
    DataAgent: "data_agent_24_item.svg",
    Ontology: "ontology_24_item.svg",
    SQLDatabase: "sql_database_24_item.svg",
    MirroredDatabase: "mirrored_generic_database_24_item.svg",
    // Azure resources - official Azure architecture icons
    FoundryAccount: "azure_foundry.svg",
    KnowledgeBase: "azure_foundry.svg",
    Agent: "azure_foundry.svg",
    ModelDeployment: "azure_openai.svg",
    SearchService: "azure_ai_search.svg",
    StorageAccount: "azure_storage.svg",
    RBACRole: "azure_managed_identity.svg",
    WorkspaceIdentity: "azure_managed_identity.svg",
  };
  const file = FILE_MAP[type];
  if (file) {
    // eslint-disable-next-line @next/next/no-img-element
    return <img src={`/icons/${file}`} alt={type} width={size} height={size} style={{ objectFit: "contain" }} />;
  }
  return <span style={{ fontSize: size * 0.65, color: "#8b949e", fontWeight: 700, lineHeight: 1 }}>{type.charAt(0)}</span>;
}

// Medallion layers rendered as their namesake metals - tinted, not saturated.
const LAYER_COLORS = ["#db8a5f", "#9ba6b0", "#e3b341"];

// Fabric IQ - verified comparison queries per industry (2 medium-hard + 1 hard).
// Medium-hard = a two-dimension Lakehouse join (the fact filtered through two
// related entities). Hard = relationship traversal + filter + group-by + top-1
// (single-row answer). The Ontology agent traverses the defined relationships;
// the Direct agent must guess the joins and tends to fail. NOTE: sums/averages
// of Eventhouse time-series measures are deliberately NOT used - the data agent
// runtime (Standard AND Preview, checked 2026-07-14) cannot aggregate ontology
// time-series to a grand total (it counts rows or sums a truncated table).
// Answers computed from each demo's ACTUAL deployed (capped) package data.
const FABRICIQ_QUERIES: Record<string, { q: string; expect: string; hint: string; level: "Medium-hard" | "Hard" }[]> = {
  "retail-sales": [
    { level: "Medium-hard", q: "How many point-of-sale transactions were for Electronics products sold at stores in the West region?", expect: "1,001 transactions", hint: "PosTransaction → Product (category=Electronics) AND → Store (region=West)" },
    { level: "Medium-hard", q: "How many transactions were for BrandB products in the Apparel category?", expect: "4,268 transactions", hint: "PosTransaction → Product (brand=BrandB AND category=Apparel)" },
    { level: "Hard", q: "Which product category has the most POS transactions at West-region stores?", expect: "Grocery - 1,438 transactions", hint: "PosTransaction → Store (region=West) AND → Product, group by category, top 1" },
  ],
  "manufacturing-qc": [
    { level: "Medium-hard", q: "How many batches with a failure event ran on Injection Molder machines on Line-B?", expect: "69 batches", hint: "ProductionBatch → Machine (type=Injection Molder) + filter line=Line-B AND failure_event" },
    { level: "Medium-hard", q: "How many batches of product Gear-X ran on Injection Molder machines?", expect: "138 batches", hint: "ProductionBatch → Machine (type=Injection Molder) + filter product=Gear-X" },
    { level: "Hard", q: "Which machine type had the most production batches with a failure event?", expect: "Stamping Press - 225 batches", hint: "ProductionBatch (failure_event) → Machine, group by machine_type, top 1" },
  ],
  "energy-grid": [
    { level: "Medium-hard", q: "How many grid-sensor readings are at North-region substations that had a high-severity power event?", expect: "4,020 readings", hint: "GridSensor → Substation ← PowerEvent (region=North + severity=high)" },
    { level: "Medium-hard", q: "How many renewable readings came from solar plants during overcast weather?", expect: "1,531 readings", hint: "RenewableReading → GenerationPlant (type=solar) + filter weather=overcast" },
    { level: "Hard", q: "Which plant type produced the most renewable readings during overcast weather?", expect: "Solar - 1,531 readings", hint: "RenewableReading (weather=overcast) → GenerationPlant, group by plant_type, top 1" },
  ],
  "healthcare": [
    { level: "Medium-hard", q: "How many clinical records were recorded by Afternoon-shift staff for emergency Oncology admissions?", expect: "293 records", hint: "ClinicalRecord → Staff (shift=Afternoon) AND → Admission → Department (Oncology + Emergency)" },
    { level: "Medium-hard", q: "How many NHS-insured admissions were there in Oncology?", expect: "2,056 admissions", hint: "Admission → Department (Oncology) + filter insurance_type=NHS" },
    { level: "Hard", q: "Which staff shift recorded the most clinical records for Emergency admissions?", expect: "Morning - 3,281 records", hint: "ClinicalRecord → Staff AND → Admission (type=Emergency), group by shift, top 1" },
  ],
  "financial-services": [
    { level: "Medium-hard", q: "How many flagged-fraud transactions were made by High risk-tier customers in the Corporate segment?", expect: "95 fraud-flagged transactions", hint: "Transaction → Customer (risk_tier=High AND segment=Corporate) + filter is_flagged_fraud" },
    { level: "Medium-hard", q: "How many Credit Card accounts are held by High risk-tier customers?", expect: "84 accounts", hint: "Account (type=Credit Card) → Customer (risk_tier=High)" },
    { level: "Hard", q: "Which merchant category has the most flagged-fraud transactions by High risk-tier customers?", expect: "Wire Transfer - 159 transactions", hint: "Transaction (is_flagged_fraud) → Customer (risk_tier=High), group by merchant_category, top 1" },
  ],
  "transportation": [
    { level: "Medium-hard", q: "How many late deliveries by HGV vehicles were on Standard routes?", expect: "636 late deliveries", hint: "Delivery → Vehicle (type=HGV) AND → Route (type=Standard) + filter is_late" },
    { level: "Medium-hard", q: "How many deliveries were made by HGV vehicles based at the Birmingham depot?", expect: "1,572 deliveries", hint: "Delivery → Vehicle (type=HGV AND depot=Birmingham)" },
    { level: "Hard", q: "Which depot's vehicles recorded the most late deliveries?", expect: "London - 1,018 late deliveries", hint: "Delivery (is_late) → Vehicle, group by depot, top 1" },
  ],
  "technology": [
    { level: "Medium-hard", q: "How many High-priority SLA-breached tickets did churned Enterprise accounts have?", expect: "1 ticket", hint: "SupportTicket → Account (is_churned + plan=Enterprise) + filter priority=High AND is_sla_breached" },
    { level: "Medium-hard", q: "How many Admin users are on Enterprise accounts?", expect: "204 users", hint: "User (role=Admin) → Account (plan=Enterprise)" },
    { level: "Hard", q: "Which feature was used most by Enterprise accounts?", expect: "Billing - 329 usage events", hint: "UsageEvent → Account (plan=Enterprise), group by feature, top 1" },
  ],
  "media": [
    { level: "Medium-hard", q: "How many completed views of Action-genre content came from Latin America subscribers?", expect: "210 completed views", hint: "ViewingEvent → Content (genre=Action) AND → Subscriber (region=Latin America) + filter is_completed" },
    { level: "Medium-hard", q: "How many Action-genre titles are Series?", expect: "82 titles", hint: "Content (genre=Action AND content_type=Series)" },
    { level: "Hard", q: "Which genre has the most completed views?", expect: "Comedy - 1,064 completed views", hint: "ViewingEvent (is_completed) → Content, group by genre, top 1" },
  ],
  "hospitality": [
    { level: "Medium-hard", q: "How many bookings at 5-star properties by Platinum-tier guests were cancelled?", expect: "76 cancelled bookings", hint: "Booking → Property (star_rating=5) AND → Guest (loyalty_tier=Platinum) + filter is_cancelled" },
    { level: "Medium-hard", q: "How many bookings were made at 5-star properties in the UK?", expect: "4,076 bookings", hint: "Booking → Property (star_rating=5 AND country=UK)" },
    { level: "Hard", q: "Which city's properties received the most bookings from Platinum-tier guests?", expect: "Manchester - 205 bookings", hint: "Booking → Guest (loyalty_tier=Platinum) AND → Property, group by city, top 1" },
  ],
  "professional-services": [
    { level: "Medium-hard", q: "How many over-budget engagements for Strategic-tier clients were led by Partner-grade consultants?", expect: "5 over-budget engagements", hint: "Engagement → Client (tier=Strategic) AND → Consultant (grade=Partner) + filter is_over_budget" },
    { level: "Medium-hard", q: "How many engagements are there for Strategic-tier clients in the Retail industry?", expect: "203 engagements", hint: "Engagement → Client (tier=Strategic AND industry=Retail)" },
    { level: "Hard", q: "Which client industry has the most over-budget engagements?", expect: "Healthcare - 650 engagements", hint: "Engagement (is_over_budget) → Client, group by industry, top 1" },
  ],
  "construction": [
    { level: "Medium-hard", q: "How many delayed tasks on Commercial projects were assigned to MEP-trade subcontractors?", expect: "99 delayed tasks", hint: "Task → Project (type=Commercial) AND → Subcontractor (trade=MEP) + filter is_delayed" },
    { level: "Medium-hard", q: "How many tasks are on Commercial projects in Scotland?", expect: "370 tasks", hint: "Task → Project (type=Commercial AND region=Scotland)" },
    { level: "Hard", q: "Which subcontractor trade has the most delayed tasks?", expect: "Roofing - 1,048 delayed tasks", hint: "Task (is_delayed) → Subcontractor, group by trade, top 1" },
  ],
  "education": [
    { level: "Medium-hard", q: "How many failed assessments are there for postgraduate enrolments in the Law School?", expect: "67 failed assessments", hint: "Assessment → Enrolment (level=Postgraduate AND department=Law School) + filter not is_pass" },
    { level: "Medium-hard", q: "How many postgraduate enrolments were withdrawn?", expect: "2,115 withdrawn enrolments", hint: "Enrolment (level=Postgraduate + is_withdrawn)" },
    { level: "Hard", q: "Which department has the most failed assessments for postgraduate enrolments?", expect: "Medical School - 99 failed assessments", hint: "Assessment (not is_pass) → Enrolment (level=Postgraduate), group by department, top 1" },
  ],
};

// One row of the Fabric IQ query cheat-sheet (shared by the configure + progress
// sidebar blocks). Shows the Qn label, a difficulty badge, the question, and the
// verified expected answer.
function FabricIqQueryRow({ item, i }: { item: { q: string; expect: string; level: "Medium-hard" | "Hard" }; i: number }) {
  const c = item.level === "Hard" ? "#d29922" : "#a371f7";
  return (
    <div style={{ padding: "8px 0", borderTop: i > 0 ? "1px solid #161b22" : undefined }}>
      <div style={{ display: "flex", gap: 6, alignItems: "center", marginBottom: 3 }}>
        <span style={{ color: "#a371f7", fontWeight: 700, fontSize: 11, flexShrink: 0 }}>{`Q${i + 1}`}</span>
        <span style={{ fontSize: 9, fontWeight: 700, letterSpacing: 0.3, textTransform: "uppercase", color: c, border: `1px solid ${c}55`, borderRadius: 4, padding: "1px 5px", whiteSpace: "nowrap" }}>{item.level}</span>
      </div>
      <span style={{ fontSize: 12, color: "#e6edf3", lineHeight: "16px" }}>{item.q}</span>
      <Caption1 style={{ display: "block", color: "#3fb68b", marginTop: 2 }}>✓ {item.expect}</Caption1>
    </div>
  );
}

// ── Fabric IQ: "library way" install (early peek, manufacturing-qc only) ────
// The same deployment this site performs, but run by the Fabric Jumpstart
// library from a notebook in the user's own tenant - under their identity,
// with no permissions granted to this website. Preview build from the
// FabricIQ jumpstart submission (microsoft/fabric-jumpstart, in review).
const JUMPSTART_PIP_SNIPPET =
  "%pip install https://github.com/omerizm47/fabric-jumpstart-fabriciq-ontology/releases/download/v0.4.0/fabric_jumpstart-0.1.9-py3-none-any.whl";
const JUMPSTART_INSTALL_SNIPPET = `import fabric_jumpstart as jumpstart

jumpstart.install(
    "fabricdemogallery-fabriciq",
    install_option="manufacturing-qc",
)`;

function CopyableCode({ code, label }: { code: string; label: string }) {
  const styles = useStyles();
  const [copied, setCopied] = useState(false);
  const copy = useCallback(() => {
    navigator.clipboard.writeText(code).then(() => {
      setCopied(true);
      setTimeout(() => setCopied(false), 1800);
    });
  }, [code]);
  return (
    <div style={{ position: "relative", marginTop: 6 }}>
      <pre
        className={styles.codeBlock}
        style={{
          margin: 0,
          padding: "10px 12px",
          paddingRight: 64,
          background: "#161b22",
          border: "1px solid #21262d",
          borderRadius: 6,
          fontSize: 11.5,
          lineHeight: "17px",
          color: "#e6edf3",
          overflowX: "auto",
          whiteSpace: "pre",
          fontFamily: "ui-monospace, SFMono-Regular, Consolas, monospace",
        }}
      >
        {code}
      </pre>
      <Button
        size="small"
        appearance="secondary"
        onClick={copy}
        aria-label={`Copy code: ${label}`}
        style={{ position: "absolute", top: 6, right: 6, minWidth: 0, height: 22, fontSize: 10, padding: "0 8px" }}
      >
        {copied ? "Copied ✓" : "Copy"}
      </Button>
    </div>
  );
}

function FabricIqLibraryWay() {
  const steps: { text: string; code?: { snippet: string; label: string } }[] = [
    { text: "In Microsoft Fabric, open any workspace and create a new Notebook." },
    {
      text: "Install the Fabric Jumpstart library (preview build) - paste and run:",
      code: { snippet: JUMPSTART_PIP_SNIPPET, label: "pip install" },
    },
    {
      text: "Deploy this demo - paste and run:",
      code: { snippet: JUMPSTART_INSTALL_SNIPPET, label: "jumpstart install" },
    },
    {
      text: "Watch the live progress (~5 min). A new workspace is created with the Lakehouse, Eventhouse, ontology, and both Data Agents - sample data loaded, nothing else to run. Then try the questions above.",
    },
  ];
  return (
    <div style={{ marginTop: 16, padding: 14, border: "1px solid #21262d", borderRadius: 8, background: "#0d1117" }}>
      <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 4, flexWrap: "wrap" }}>
        <div style={{ fontSize: 12, fontWeight: 700, color: "#e6edf3" }}>
          {"Don't want to give permissions to our website? Here is the library way"}
        </div>
        <span
          style={{ fontSize: 9, fontWeight: 700, letterSpacing: 0.3, textTransform: "uppercase", color: "#d29922", border: "1px solid #d2992255", borderRadius: 4, padding: "1px 5px", whiteSpace: "nowrap" }}
        >
          Preview
        </span>
      </div>
      <Caption1 style={{ display: "block", color: "#8b949e", marginBottom: 10 }}>
        The exact same deployment, run by the Fabric Jumpstart library from a notebook in your own
        tenant - everything happens under your identity, and this website never sees your data.
        Two cells, one command.
      </Caption1>
      {steps.map((step, i) => (
        <div key={i} style={{ padding: "8px 0", borderTop: i > 0 ? "1px solid #161b22" : undefined }}>
          <div style={{ display: "flex", gap: 8, alignItems: "baseline" }}>
            <span style={{ color: "#a371f7", fontWeight: 700, fontSize: 11, flexShrink: 0 }}>{i + 1}</span>
            <span style={{ fontSize: 12, color: "#e6edf3", lineHeight: "16px" }}>{step.text}</span>
          </div>
          {step.code && <CopyableCode code={step.code.snippet} label={step.code.label} />}
        </div>
      ))}
      <Caption1 style={{ display: "block", color: "#484f58", marginTop: 8 }}>
        Early peek at the upcoming Fabric Jumpstart flow (submission in review) - preview build,
        manufacturing demo only for now. Requires the Fabric IQ / Ontology preview enabled in your tenant.
      </Caption1>
    </div>
  );
}


// Per-sector AI/ML pipeline details, shown in the "ML Pipeline" section of the
// AI & Machine Learning scenario. Target variables and feature counts are taken
// from each sector's actual ML notebooks (notebooks/ml/02_model_training), so
// every industry shows consistent, accurate detail instead of a sparse section.
const ML_DETAILS: Record<string, { target: string; featureCount: string; features: string; model: string }> = {
  "manufacturing-qc": {
    target: "needs_maintenance: binary flag (1 = daily downtime > 60 min, indicating maintenance required)",
    featureCount: "(25 total)",
    features: "Sensor stats (temp, pressure, vibration, humidity: mean/std/max/range), anomaly ratios, production metrics (units, defects, yield), equipment age, production line, machine type",
    model: "SynapseML LightGBM Classifier: 200 iterations, 0.05 learning rate, class imbalance handling. Outputs probability and risk level (critical/high/medium/low).",
  },
  "retail-sales": {
    target: "daily_quantity: continuous (units sold per store-product per day)",
    featureCount: "(18 total)",
    features: "Transaction count, avg price/discount, calendar (day of week, month, weekend), lag features (1-day, 7-day demand), product category/subcategory, store region/format, margin",
    model: "SynapseML LightGBM Regressor: 200 iterations, 0.05 learning rate. Outputs predicted demand and a demand signal (high/stable/low).",
  },
  "energy-grid": {
    target: "had_outage: binary flag (1 = outage/surge/sag event at substation that day)",
    featureCount: "(19 total)",
    features: "Voltage stats (avg/std/min/max/range/deviation from 230V), frequency (avg/std/deviation from 50Hz), power factor, load, temperature, reading count, calendar (day of week, month), region",
    model: "SynapseML LightGBM Classifier: 200 iterations, 0.05 learning rate, class imbalance handling. Outputs outage probability and risk level (critical/high/medium/low).",
  },
  healthcare: {
    target: "is_readmission: binary flag (1 = patient readmitted)",
    featureCount: "(12 total)",
    features: "Length of stay, prior admissions, admission hour, vital-sign counts/ratios/averages, department, admission type, insurance type, age group, diagnosis chapter",
    model: "LightGBM + RandomForest classifiers (MLflow-tracked). Outputs a readmission probability and risk level (high/medium/low).",
  },
  "financial-services": {
    target: "is_flagged_fraud: binary flag (1 = transaction flagged as fraud)",
    featureCount: "(18 total)",
    features: "Amount (+log), transaction hour, night/international/high-value flags, balance, credit limit & utilisation, transaction type, merchant category, channel, country, account type, age group, segment, region, risk tier",
    model: "LightGBM + RandomForest classifiers (MLflow-tracked). Outputs a fraud probability and risk level (high/medium/low).",
  },
  technology: {
    target: "is_churned: binary flag (1 = account churned)",
    featureCount: "(17 total)",
    features: "MRR, seat count, tenure, health score, user & active-user counts, avg logins (30d), event count, distinct features used, avg session duration, support ticket & SLA-breach counts, avg CSAT & resolution hours, plan, industry, region",
    model: "LightGBM + RandomForest classifiers (MLflow-tracked). Outputs a churn probability and risk level (high/medium/low).",
  },
  transportation: {
    target: "is_late: binary flag (1 = delivery arrived late)",
    featureCount: "(15 total)",
    features: "Planned duration, distance, load tonnes & utilisation, SLA hours, toll cost, vehicle capacity & age, departure hour/day, weekend/rush flags, vehicle type, depot, route type",
    model: "LightGBM + RandomForest classifiers (MLflow-tracked). Outputs a late-delivery probability and risk level (high/medium/low).",
  },
  hospitality: {
    target: "is_cancelled: binary flag (1 = booking cancelled)",
    featureCount: "(15 total)",
    features: "Nights, room rate, lead time, refundable flag, total stays & spend, star rating, room count, room type, channel, meal plan, loyalty tier, region, age group, property type",
    model: "LightGBM + RandomForest classifiers (MLflow-tracked). Outputs a cancellation probability and risk level (high/medium/low).",
  },
  media: {
    target: "is_completed: binary flag (1 = content watched to completion)",
    featureCount: "(14 total)",
    features: "Duration, release year, monthly fee, view hour/day, weekend flag, genre, content type, production-cost bucket, language, plan type, region, age group, device type",
    model: "LightGBM + RandomForest classifiers (MLflow-tracked). Outputs a completion probability and engagement signal (high/medium/low).",
  },
  "professional-services": {
    target: "is_over_budget: binary flag (1 = engagement over budget)",
    featureCount: "(13 total)",
    features: "Budget, headcount, planned duration, contract value, relationship years, NPS, lead consultant experience & daily rate, practice, industry, tier, region, lead grade",
    model: "LightGBM + RandomForest classifiers (MLflow-tracked). Outputs an over-budget probability and risk level (high/medium/low).",
  },
  construction: {
    target: "is_delayed: binary flag (1 = task delayed)",
    featureCount: "(9 total)",
    features: "Planned duration, budget, subcontractor rating/years/accreditation, task name, project type, project region, subcontractor trade",
    model: "LightGBM + RandomForest classifiers (MLflow-tracked). Outputs a delay probability and risk level (high/medium/low).",
  },
  education: {
    target: "is_withdrawn: binary flag (1 = student withdrew)",
    featureCount: "(11 total)",
    features: "Credits, age at enrolment, average score, pass rate, assessment count, cohort year, department, level, programme, gender, region",
    model: "LightGBM + RandomForest classifiers (MLflow-tracked). Outputs a withdrawal probability and risk level (high/medium/low).",
  },
};

// Slim themed scrollbar shared by every scrollable container - the native OS
// bar (bright track + arrow buttons) reads as a broken element on the dark
// theme. NOTE: scrollbar-width/scrollbar-color make Chromium ignore
// ::-webkit-scrollbar styling entirely, so the Firefox-only props are scoped
// behind @supports.
const slimScrollbar = {
  "@supports not selector(::-webkit-scrollbar)": {
    scrollbarWidth: "thin" as const,
    scrollbarColor: "#30363d transparent",
  },
  "::-webkit-scrollbar": { width: "6px", height: "5px" },
  "::-webkit-scrollbar-track": { backgroundColor: "transparent" },
  "::-webkit-scrollbar-thumb": {
    backgroundColor: "#30363d",
    borderRadius: "999px",
  },
  "::-webkit-scrollbar-thumb:hover": { backgroundColor: "#484f58" },
  "::-webkit-scrollbar-button": { display: "none", width: "0px", height: "0px" },
  "::-webkit-scrollbar-corner": { backgroundColor: "transparent" },
};

const useStyles = makeStyles({
  page: {
    minHeight: "100vh",
    backgroundColor: "#0d1117",
  },
  // Themed slim scrollbar for the copy-pastable code blocks so the native OS
  // horizontal bar (bright/white) doesn't read as a broken element.
  codeBlock: { ...slimScrollbar },
  headerBar: {
    backgroundColor: "#0d1117",
    borderBottom: "1px solid #21262d",
  },
  headerInner: {
    maxWidth: "1200px",
    marginLeft: "auto",
    marginRight: "auto",
    paddingLeft: "40px",
    paddingRight: "40px",
    paddingTop: "28px",
    paddingBottom: "28px",
  },
  backLink: {
    display: "inline-flex",
    alignItems: "center",
    gap: "6px",
    marginBottom: "16px",
    color: "#484f58",
    textDecoration: "none",
    fontSize: "13px",
    ":hover": { color: "#8b949e", textDecoration: "none" },
  },
  titleRow: {
    display: "flex",
    alignItems: "flex-start",
    justifyContent: "space-between",
    gap: "24px",
  },
  titleLeft: {},
  metaRow: {
    display: "flex",
    alignItems: "center",
    gap: "12px",
    marginBottom: "8px",
  },
  title: {
    fontSize: "24px",
    fontWeight: 700,
    color: "#e6edf3",
    lineHeight: "32px",
    marginBottom: "8px",
  },
  longDesc: {
    maxWidth: "680px",
    lineHeight: "21px",
    color: "#8b949e",
    fontSize: "14px",
  },
  contentArea: {
    maxWidth: "1200px",
    marginLeft: "auto",
    marginRight: "auto",
    paddingLeft: "40px",
    paddingRight: "40px",
    paddingTop: "24px",
    paddingBottom: "48px",
  },
  grid: {
    display: "grid",
    // minmax(0, 1fr) lets the content column SHRINK below its intrinsic width
    // (plain 1fr = minmax(auto, 1fr) can't) - otherwise mid-width windows get
    // horizontal overflow and the cards' right edge (item tags) is clipped.
    gridTemplateColumns: "minmax(0, 1fr) 340px",
    gap: "24px",
    "@media (max-width: 960px)": {
      gridTemplateColumns: "minmax(0, 1fr)",
    },
  },
  leftCol: {
    display: "flex",
    flexDirection: "column",
    gap: "16px",
  },
  section: {
    backgroundColor: "#161b22",
    border: "1px solid #30363d",
    borderRadius: "8px",
    overflow: "hidden",
  },
  sectionHeader: {
    display: "flex",
    alignItems: "center",
    gap: "8px",
    padding: "14px 20px",
    borderBottom: "1px solid #21262d",
    fontSize: "12px",
    fontWeight: 600,
    color: "#8b949e",
    textTransform: "uppercase" as const,
    letterSpacing: "0.8px",
  },
  sectionBody: {
    padding: "0",
  },
  /* ---- Presenter section ---- */
  presenterBody: {
    padding: "18px 20px",
    display: "flex",
    flexDirection: "column" as const,
    gap: "18px",
  },
  presenterValue: {
    fontSize: "14px",
    lineHeight: "21px",
    color: "#c9d1d9",
  },
  insightGrid: {
    display: "grid",
    gridTemplateColumns: "repeat(auto-fit, minmax(150px, 1fr))",
    gap: "10px",
  },
  insightCard: {
    backgroundColor: "#0d1117",
    border: "1px solid #21262d",
    borderRadius: "8px",
    padding: "12px 14px",
    display: "flex",
    flexDirection: "column" as const,
    justifyContent: "space-between",
    gap: "8px",
  },
  insightValue: {
    fontSize: "15px",
    fontWeight: 600,
    color: "#3fb68b",
    lineHeight: "20px",
  },
  insightLabel: {
    fontSize: "11px",
    color: "#8b949e",
  },
  presenterSubhead: {
    fontSize: "11px",
    fontWeight: 600,
    color: "#8b949e",
    textTransform: "uppercase" as const,
    letterSpacing: "0.5px",
    marginBottom: "8px",
  },
  pointList: {
    margin: "0",
    paddingLeft: "18px",
    display: "flex",
    flexDirection: "column" as const,
    gap: "6px",
  },
  pointItem: {
    fontSize: "13px",
    lineHeight: "19px",
    color: "#c9d1d9",
  },
  flowList: {
    display: "flex",
    flexDirection: "column" as const,
    gap: "8px",
  },
  flowStep: {
    display: "flex",
    gap: "10px",
    alignItems: "flex-start",
  },
  flowStepNum: {
    flexShrink: 0,
    width: "20px",
    height: "20px",
    borderRadius: "50%",
    backgroundColor: "#132f27",
    color: "#3fb68b",
    fontSize: "11px",
    fontWeight: 700,
    display: "flex",
    alignItems: "center",
    justifyContent: "center",
    marginTop: "1px",
  },
  flowStepText: {
    fontSize: "13px",
    lineHeight: "19px",
    color: "#c9d1d9",
  },
  /* ---- Post-deploy guidance ---- */
  nextList: {
    display: "flex",
    flexDirection: "column" as const,
    gap: "8px",
    marginBottom: "12px",
  },
  nextItem: {
    display: "flex",
    gap: "10px",
    alignItems: "flex-start",
    backgroundColor: "#0d1117",
    border: "1px solid #21262d",
    borderRadius: "8px",
    padding: "10px 12px",
  },
  nextDot: {
    flexShrink: 0,
    width: "6px",
    height: "6px",
    borderRadius: "50%",
    backgroundColor: "#3fb68b",
    marginTop: "6px",
  },
  nextLabel: {
    fontSize: "13px",
    fontWeight: 600,
    color: "#e6edf3",
    lineHeight: "18px",
  },
  nextDetail: {
    fontSize: "12px",
    color: "#8b949e",
    lineHeight: "17px",
    marginTop: "1px",
  },
  flowRow: {
    display: "flex",
    alignItems: "center",
    padding: "20px",
    gap: "0",
    // Single continuous pipeline: never wrap (a wrapped box leaves a connector
    // arrow dangling at a row edge). Scroll horizontally on narrow widths instead.
    flexWrap: "nowrap" as const,
    overflowX: "auto" as const,
    // Slim themed scrollbar - the default OS bar reads as a broken element
    // slicing through the pipeline.
    ...slimScrollbar,
  },
  flowBox: {
    borderRadius: "6px",
    paddingLeft: "16px",
    paddingRight: "16px",
    paddingTop: "12px",
    paddingBottom: "12px",
    minWidth: "132px",
    flexShrink: 0,
  },
  flowLabel: {
    fontSize: "10px",
    fontWeight: 700,
    textTransform: "uppercase" as const,
    letterSpacing: "0.8px",
    marginBottom: "2px",
  },
  flowValue: {
    fontSize: "13px",
    fontWeight: 500,
    color: "#e6edf3",
  },
  flowArrow: {
    marginLeft: "6px",
    marginRight: "6px",
    color: "#30363d",
    flexShrink: 0,
  },
  flowGroupLabel: {
    fontSize: "10px",
    fontWeight: 700,
    color: "#8b949e",
    letterSpacing: "0.8px",
    textTransform: "uppercase" as const,
    marginBottom: "8px",
  },
  flowSubRow: {
    display: "flex",
    alignItems: "center",
    // Single continuous pipeline row - scroll instead of wrapping so connector
    // arrows never dangle at a row edge.
    flexWrap: "nowrap" as const,
    overflowX: "auto" as const,
    // Room between chips and the scrollbar so the thumb doesn't hug the boxes.
    paddingBottom: "6px",
    ...slimScrollbar,
  },
  itemRow: {
    display: "flex",
    alignItems: "center",
    justifyContent: "space-between",
    paddingTop: "10px",
    paddingBottom: "10px",
    paddingLeft: "20px",
    paddingRight: "20px",
    borderBottom: "1px solid #21262d",
    ":hover": {
      backgroundColor: "#1c2128",
    },
  },
  itemRowLast: {
    display: "flex",
    alignItems: "center",
    justifyContent: "space-between",
    paddingTop: "10px",
    paddingBottom: "10px",
    paddingLeft: "20px",
    paddingRight: "20px",
    ":hover": {
      backgroundColor: "#1c2128",
    },
  },
  itemLeft: {
    display: "flex",
    alignItems: "center",
    gap: "12px",
    // Shrink + wrap long unbroken names (professional_services_realtime_dashboard…)
    // instead of pushing the right-edge tag out of the card.
    flexGrow: 1,
    flexShrink: 1,
    flexBasis: "0%",
    minWidth: 0,
    overflowWrap: "anywhere" as const,
    paddingRight: "12px",
  },
  itemIconWrap: {
    width: "28px",
    height: "28px",
    borderRadius: "6px",
    backgroundColor: "#21262d",
    border: "1px solid #30363d",
    display: "flex",
    alignItems: "center",
    justifyContent: "center",
    flexShrink: 0,
  },
  dataRow: {
    display: "flex",
    alignItems: "center",
    justifyContent: "space-between",
    paddingTop: "10px",
    paddingBottom: "10px",
    paddingLeft: "20px",
    paddingRight: "20px",
    borderBottom: "1px solid #21262d",
  },
  dataLeft: {
    display: "flex",
    alignItems: "center",
    gap: "12px",
    flex: 1,
    minWidth: 0,
  },
  dataRight: {
    display: "flex",
    alignItems: "center",
    justifyContent: "flex-end",
    gap: "12px",
    flexShrink: 0,
  },
  previewPanel: {
    paddingLeft: "20px",
    paddingRight: "20px",
    paddingBottom: "18px",
    backgroundColor: "#0d1117",
  },
  previewStatus: {
    display: "flex",
    alignItems: "center",
    gap: "8px",
    paddingTop: "14px",
    color: "#8b949e",
  },
  previewMeta: {
    paddingTop: "12px",
    paddingBottom: "8px",
    color: "#8b949e",
  },
  previewTableWrap: {
    maxHeight: "360px",
    overflow: "auto",
    border: "1px solid #30363d",
    borderRadius: "6px",
    backgroundColor: "#161b22",
    ...slimScrollbar,
  },
  previewTable: {
    width: "100%",
    minWidth: "640px",
    borderCollapse: "collapse" as const,
    fontSize: "12px",
  },
  previewTh: {
    position: "sticky" as const,
    top: 0,
    backgroundColor: "#21262d",
    color: "#e6edf3",
    fontWeight: 600,
    textAlign: "left" as const,
    padding: "8px 10px",
    borderBottom: "1px solid #30363d",
    whiteSpace: "nowrap" as const,
  },
  previewTd: {
    color: "#c9d1d9",
    padding: "8px 10px",
    borderBottom: "1px solid #21262d",
    maxWidth: "260px",
    overflow: "hidden",
    textOverflow: "ellipsis",
    whiteSpace: "nowrap" as const,
  },
  previewEmpty: {
    padding: "14px 0 0",
    color: "#8b949e",
  },
  // ── Fullscreen preview modal ──────────────────────────────────────────────
  modalBackdrop: {
    position: "fixed" as const,
    inset: 0,
    backgroundColor: "rgba(0,0,0,0.72)",
    zIndex: 9000,
    display: "flex",
    alignItems: "center",
    justifyContent: "center",
  },
  modalPanel: {
    width: "92vw",
    height: "88vh",
    maxWidth: "1400px",
    backgroundColor: "#0d1117",
    border: "1px solid #30363d",
    borderRadius: "10px",
    display: "flex",
    flexDirection: "column" as const,
    overflow: "hidden",
  },
  modalHeader: {
    display: "flex",
    alignItems: "center",
    justifyContent: "space-between",
    padding: "14px 20px",
    borderBottom: "1px solid #30363d",
    backgroundColor: "#161b22",
    flexShrink: 0,
  },
  modalHeaderLeft: {
    display: "flex",
    alignItems: "center",
    gap: "10px",
    minWidth: 0,
  },
  modalBody: {
    display: "flex",
    flex: 1,
    overflow: "hidden",
  },
  modalSidebar: {
    width: "220px",
    flexShrink: 0,
    borderRight: "1px solid #30363d",
    overflowY: "auto" as const,
    backgroundColor: "#0d1117",
    padding: "8px 0",
    ...slimScrollbar,
  },
  modalSidebarItem: {
    padding: "8px 16px",
    cursor: "pointer",
    display: "flex",
    flexDirection: "column" as const,
    gap: "2px",
    ":hover": { backgroundColor: "#161b22" },
  },
  modalSidebarItemActive: {
    backgroundColor: "#1c2128",
    borderLeft: "3px solid #388bfd",
    paddingLeft: "13px",
  },
  modalMain: {
    flex: 1,
    display: "flex",
    flexDirection: "column" as const,
    overflow: "hidden",
  },
  modalMeta: {
    padding: "10px 20px",
    borderBottom: "1px solid #21262d",
    color: "#8b949e",
    flexShrink: 0,
  },
  modalTableWrap: {
    flex: 1,
    overflow: "auto",
    backgroundColor: "#161b22",
    ...slimScrollbar,
  },
  modalTable: {
    width: "100%",
    minWidth: "640px",
    borderCollapse: "collapse" as const,
    fontSize: "12px",
  },
  modalTh: {
    position: "sticky" as const,
    top: 0,
    backgroundColor: "#21262d",
    color: "#e6edf3",
    fontWeight: 600,
    textAlign: "left" as const,
    padding: "10px 12px",
    borderBottom: "1px solid #30363d",
    whiteSpace: "nowrap" as const,
    zIndex: 1,
  },
  modalTd: {
    color: "#c9d1d9",
    padding: "8px 12px",
    borderBottom: "1px solid #21262d",
    maxWidth: "300px",
    overflow: "hidden",
    textOverflow: "ellipsis",
    whiteSpace: "nowrap" as const,
  },
  sidebar: {
    position: "sticky" as const,
    top: "64px",
    alignSelf: "start" as const,
  },
  sidebarCard: {
    backgroundColor: "#161b22",
    border: "1px solid #30363d",
    borderRadius: "8px",
    overflow: "hidden",
  },
  sidebarHeader: {
    padding: "14px 20px",
    borderBottom: "1px solid #21262d",
    fontSize: "13px",
    fontWeight: 600,
    color: "#e6edf3",
    textTransform: "uppercase" as const,
    letterSpacing: "0.5px",
  },
  sidebarBody: {
    padding: "20px",
  },
  prereq: {
    fontSize: "12px",
    color: "#484f58",
    lineHeight: "18px",
    marginBottom: "4px",
  },
  formField: {
    marginBottom: "16px",
  },
  formLabel: {
    display: "block",
    fontSize: "12px",
    fontWeight: 600,
    color: "#e6edf3",
    marginBottom: "6px",
  },
  stepRow: {
    display: "flex",
    alignItems: "center",
    gap: "10px",
    paddingTop: "4px",
    paddingBottom: "4px",
  },
  stepIcon: {
    flexShrink: 0,
    display: "flex",
    alignItems: "center",
  },
  stepCompleted: {
    fontSize: "13px",
    color: "#484f58",
  },
  stepRunning: {
    fontSize: "13px",
    fontWeight: 500,
    color: "#e6edf3",
  },
  stepPending: {
    fontSize: "13px",
    color: "#30363d",
  },
  stepFailed: {
    fontSize: "13px",
    color: "#f85149",
  },
  buttonRow: {
    display: "flex",
    gap: "8px",
    marginTop: "4px",
  },
  scenarioPicker: {
    display: "flex",
    flexDirection: "column",
    gap: "4px",
  },
  scenarioItem: {
    display: "flex",
    alignItems: "center",
    gap: "8px",
    padding: "8px 10px",
    borderRadius: "6px",
    border: "1px solid #21262d",
    backgroundColor: "#0d1117",
    transition: "border-color 0.1s",
  },
  scenarioItemActive: {
    cursor: "pointer",
    ":hover": {
      borderTopColor: "#388bfd",
      borderRightColor: "#388bfd",
      borderBottomColor: "#388bfd",
      borderLeftColor: "#388bfd",
      backgroundColor: "#1c2128",
    },
  },
  scenarioItemSelected: {
    borderTopColor: "#238636",
    borderRightColor: "#238636",
    borderBottomColor: "#238636",
    borderLeftColor: "#238636",
    backgroundColor: "#0d2310",
  },
  scenarioItemDisabled: {
    opacity: 0.45,
    cursor: "not-allowed",
  },
  azureSection: {
    border: "1px solid #30363d",
    borderRadius: "6px",
    padding: "12px",
    marginBottom: "16px",
    backgroundColor: "#0d1117",
  },
  azureSectionTitle: {
    fontSize: "10px",
    fontWeight: 700,
    color: "#8b949e",
    textTransform: "uppercase" as const,
    letterSpacing: "0.8px",
    marginBottom: "12px",
  },
  scenarioGrid: {
    display: "grid",
    gridTemplateColumns: "minmax(0, 1fr) minmax(0, 1fr)",
    gap: "12px",
    "@media (max-width: 700px)": {
      gridTemplateColumns: "minmax(0, 1fr)",
    },
  },
  scenarioCard: {
    borderRadius: "8px",
    padding: "16px",
    border: "1px solid #30363d",
    backgroundColor: "#161b22",
    display: "flex",
    flexDirection: "column" as const,
    gap: "8px",
  },
  scenarioCardActive: {
    cursor: "pointer",
    ":hover": {
      borderTopColor: "#388bfd",
      borderRightColor: "#388bfd",
      borderBottomColor: "#388bfd",
      borderLeftColor: "#388bfd",
      backgroundColor: "#1c2128",
    },
  },
  scenarioCardDisabled: {
    opacity: 0.45,
    cursor: "default",
  },
  groupLabel: {
    padding: "8px 20px 6px",
    fontSize: "10px",
    fontWeight: 700,
    color: "#8b949e",
    textTransform: "uppercase" as const,
    letterSpacing: "0.8px",
    backgroundColor: "#0d1117",
    borderBottom: "1px solid #21262d",
  },
});

// Renders a horizontal pipeline of labeled boxes connected by arrows. The arrow
// LEADS each box (rendered before it) and is grouped with that box, so when the
// row wraps to a new line the arrow wraps with its box - never left dangling at
// the end of a row (the old trailing-arrow layout broke on wrap).
// Chips are tinted (accent at low alpha + hairline border) rather than solid
// saturated fills - calmer, and the accent still color-codes each stage.
function FlowSteps({ steps }: { steps: { label?: string; value: string; color: string }[] }) {
  const styles = useStyles();
  return (
    <>
      {steps.map((step, i) => (
        <div key={i} style={{ display: "flex", alignItems: "center", flexShrink: 0 }}>
          {i > 0 && <ArrowRightRegular className={styles.flowArrow} fontSize={18} />}
          <div className={styles.flowBox} style={{ backgroundColor: `${step.color}14`, border: `1px solid ${step.color}59` }}>
            {step.label && (
              <div className={styles.flowLabel} style={{ color: step.color }}>{step.label}</div>
            )}
            <div className={styles.flowValue}>{step.value}</div>
          </div>
        </div>
      ))}
    </>
  );
}

// Quiet pill markers for the right edge of item rows - same tinted language as
// the flow chips. Shared site-wide component (also used by Monitoring).
import { TagBadge } from "@/lib/TagBadge";

export default function DemoDetailPage() {
  const params = useParams();
  const searchParams = useSearchParams();
  const router = useRouter();
  const id = params.id as string;
  const demo = DEMOS[id];
  const isCustomMode = searchParams.get("mode") === "custom";
  const { account, authError, login, getFabricToken, getStorageToken, getManagementToken, getSearchToken, getAgentToken, ensureFoundryConsent, resetFoundryConsent } = useAuth();
  const styles = useStyles();

  const [showDeploy, setShowDeploy] = useState(false);
  const [workspaceName, setWorkspaceName] = useState("");
  const [deploying, setDeploying] = useState(false);
  const [steps, setSteps] = useState<DeployStep[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [completed, setCompleted] = useState(false);
  const [capacities, setCapacities] = useState<{id: string; displayName: string; sku: string; isTrial?: boolean}[]>([]);
  const [selectedCapacity, setSelectedCapacity] = useState("");
  const [loadingCapacities, setLoadingCapacities] = useState(false);
  const [deployedWorkspaceId, setDeployedWorkspaceId] = useState("");
  const [cleaning, setCleaning] = useState(false);
  const [cleaned, setCleaned] = useState(false);
  // Which delete is pending confirmation (drives the Fluent confirm dialog).
  const [confirmDelete, setConfirmDelete] = useState<null | "full" | "partial">(null);
  const [authWarning, setAuthWarning] = useState<AuthError | null>(null);
  const [reauthBusy, setReauthBusy] = useState(false);
  const [consentResource, setConsentResource] = useState<string | null>(null);
  const [consentBusy, setConsentBusy] = useState(false);
  const consentMountedRef = useRef(true);
  const consentRequestRef = useRef<{
    authorize: () => Promise<void>;
    resolve: (accepted: boolean) => void;
    reject: (reason: unknown) => void;
    busy: boolean;
  } | null>(null);

  useEffect(() => {
    consentMountedRef.current = true;
    return () => {
      consentMountedRef.current = false;
      consentRequestRef.current?.resolve(false);
      consentRequestRef.current = null;
    };
  }, []);

  const requestFoundryConsent = (resource: string, authorize: () => Promise<void>) =>
    new Promise<boolean>((resolve, reject) => {
      if (!consentMountedRef.current) {
        resolve(false);
        return;
      }
      consentRequestRef.current = { authorize, resolve, reject, busy: false };
      setConsentResource(resource);
      setConsentBusy(false);
    });

  const cancelFoundryConsent = () => {
    consentRequestRef.current?.resolve(false);
    consentRequestRef.current = null;
    setConsentResource(null);
    setConsentBusy(false);
  };

  const handleContinueAuthorization = async () => {
    const request = consentRequestRef.current;
    if (!request || request.busy) return;
    request.busy = true;
    setConsentBusy(true);
    try {
      await request.authorize();
      request.resolve(true);
    } catch (reason) {
      request.reject(reason);
    } finally {
      if (consentRequestRef.current === request) {
        consentRequestRef.current = null;
        setConsentResource(null);
        setConsentBusy(false);
      }
    }
  };

  const handleRetryAuthorization = async () => {
    setReauthBusy(true);
    resetFoundryConsent();
    try {
      const consent = await ensureFoundryConsent(requestFoundryConsent);
      if (consent === "ok") setAuthWarning(null);
    } catch (e) {
      const raw = e instanceof Error ? e.message : String(e);
      const friendly: AuthError = classifyAuthError(raw) ?? {
        code: "foundry_consent_failed",
        title: "Authorization still didn't complete",
        guidance: "The permission popup didn't finish. Allow popups for this site and try again.",
        retryable: true,
      };
      recordAuthError(friendly.code, selectedScenario?.id, { detail: raw });
      setAuthWarning(friendly);
    } finally {
      setReauthBusy(false);
    }
  };
  // ── Live Eventstream replay (RTI demo) ──────────────────────────────────
  const [streamConnStr, setStreamConnStr] = useState("");
  const [streamSession, setStreamSession] = useState<StreamSession | null>(null);
  const [streamStarting, setStreamStarting] = useState(false);
  const [streamError, setStreamError] = useState<string | null>(null);
  const streamPollRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const currentJobIdRef = useRef<string | null>(null);

  // Usage analytics - count one anonymous page view per demo visit. Ref guard
  // stops React StrictMode's double-effect from counting twice in dev.
  const viewRecordedRef = useRef<string | null>(null);
  useEffect(() => {
    if (!demo || viewRecordedRef.current === id) return;
    viewRecordedRef.current = id;
    recordDemoView(id);
  }, [id, demo]);

  // ── Scenario state - derived from URL (?scenario=<id>) ──────────────────
  const selectedScenario = ALL_SCENARIOS.find(s => s.id === searchParams.get("scenario")) ?? null;
  const [scenarioFilter, setScenarioFilter] = useState("All");
  // Azure params (used by the data-virtualization shortcut scenario)
  const [azureSubs, setAzureSubs] = useState<AzureSubscription[]>([]);
  const [azureRGs, setAzureRGs] = useState<AzureResourceGroup[]>([]);
  const [selectedSub, setSelectedSub] = useState("");
  const [selectedRG, setSelectedRG] = useState("");
  const [storAcctName, setStorAcctName] = useState("");
  const [azureRegion, setAzureRegion] = useState("westus2");
  const [createRG, setCreateRG] = useState(false);
  const [loadingSubs, setLoadingSubs] = useState(false);
  const [subscriptionsError, setSubscriptionsError] = useState<string | null>(null);
  const [loadingRGs, setLoadingRGs] = useState(false);
  const [azureLocations, setAzureLocations] = useState<AzureLocation[]>([]);
  const [loadingLocations, setLoadingLocations] = useState(false);
  const FALLBACK_REGIONS: AzureLocation[] = [
    { name: "westus2", displayName: "West US 2" },
    { name: "westus3", displayName: "West US 3" },
    { name: "eastus2", displayName: "East US 2" },
    { name: "westeurope", displayName: "West Europe" },
    { name: "swedencentral", displayName: "Sweden Central" },
    { name: "germanywestcentral", displayName: "Germany West Central" },
    { name: "switzerlandnorth", displayName: "Switzerland North" },
    { name: "centralus", displayName: "Central US" },
    { name: "eastus", displayName: "East US" },
  ];
  const [previewFileName, setPreviewFileName] = useState<string | null>(null);
  const [datasetPreviews, setDatasetPreviews] = useState<Record<string, DatasetPreview>>({});
  const [previewLoadingFile, setPreviewLoadingFile] = useState<string | null>(null);
  const [previewErrors, setPreviewErrors] = useState<Record<string, string>>({});

  // Validate an optional, user-supplied Azure Storage account name against the
  // Azure naming rules (3–24 chars, lowercase letters + digits only, globally
  // unique). Returns an error string, or null when valid/blank (blank = auto-gen).
  const storAcctNameError: string | null = (() => {
    const v = storAcctName.trim();
    if (!v) return null; // blank → backend auto-generates a valid name
    if (v.length < 3 || v.length > 24) return "Must be 3–24 characters.";
    if (!/^[a-z0-9]+$/.test(v)) return "Only lowercase letters (a–z) and numbers (0–9) - no spaces, hyphens, or uppercase.";
    return null;
  })();

  // Auto-open deploy panel when arriving via ?mode=custom
  useEffect(() => {
    if (isCustomMode && !showDeploy) {
      setShowDeploy(true);
    }
  }, [isCustomMode, showDeploy]);

  // Fetch capacities whenever a scenario is selected (including on page refresh)
  const stableGetFabricToken = useCallback(getFabricToken, [getFabricToken]);
  useEffect(() => {
    if (!selectedScenario || !account) return;
    let cancelled = false;
    const fetchCaps = async (forceRefresh: boolean) => {
      const token = await stableGetFabricToken({ forceRefresh });
      return fetch("https://api.fabric.microsoft.com/v1/capacities", {
        headers: { Authorization: `Bearer ${token}` },
      });
    };
    (async () => {
      setLoadingCapacities(true);
      setError(null);
      try {
        let res = await fetchCaps(false);
        if (res.status === 401 || res.status === 403) {
          // A cached token can predate a consent/permission change (e.g. it lacks
          // Capacity.Read.All). One retry with a forced refresh picks up the
          // current grant before we surface an error.
          res = await fetchCaps(true);
        }
        if (cancelled) return;
        if (res.ok) {
          const data = await res.json();
          const caps = (data.value || [])
            .filter((c: { state: string }) => c.state === "Active")
            .map((c: { id: string; displayName: string; sku: string }) => ({
              id: c.id,
              displayName: c.displayName,
              sku: c.sku,
              isTrial: c.sku?.startsWith("FT") || false,
            }));
          setCapacities(caps);
          if (caps.length > 0) setSelectedCapacity((prev) => prev || caps[0].id);
        } else {
          let detail = "";
          try {
            const body = await res.json();
            detail = body?.errorCode || body?.message || "";
          } catch {
            // non-JSON error body - status alone will have to do
          }
          const hint =
            res.status === 401 || res.status === 403
              ? " Your account may not have Microsoft Fabric access, or your organization hasn't granted this app the Capacity.Read.All permission. Try signing out and back in; if it persists, ask your Fabric admin."
              : "";
          setError(
            `Failed to load Fabric capacities (HTTP ${res.status}${detail ? `: ${detail}` : ""}).${hint}`
          );
        }
      } catch (e: unknown) {
        if (!cancelled) {
          setError(`Failed to load capacities: ${e instanceof Error ? e.message : String(e)}`);
        }
      } finally {
        if (!cancelled) setLoadingCapacities(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [selectedScenario, account, stableGetFabricToken]);

  // Fetch Azure subscriptions once a scenario requiring Azure is selected
  const stableGetManagementToken = useCallback(getManagementToken, [getManagementToken]);
  const loadAzureSubscriptions = useCallback(async (interactive: boolean) => {
    if (!selectedScenario?.requiresAzure || !account) return;
    setLoadingSubs(true);
    setSubscriptionsError(null);
    setAzureSubs([]);
    try {
      const tok = await Promise.race<string>([
        stableGetManagementToken({ interactive }),
        new Promise<string>((_, reject) => {
          setTimeout(() => reject(new Error("Timed out while acquiring Azure access token.")), 10000);
        }),
      ]);
      const subs = await fetchSubscriptions(tok);
      setAzureSubs(subs);
      if (!subs.length) {
        setSubscriptionsError("No subscriptions found for this account.");
      }
    } catch (e) {
      const raw = e instanceof Error ? e.message : String(e);
      const msg = /interaction_required|consent_required|login_required/i.test(raw)
        ? "Azure access needs consent. Click retry to sign in for Azure resources."
        : raw || "Could not load Azure subscriptions.";
      setSubscriptionsError(msg);
    } finally {
      setLoadingSubs(false);
    }
  }, [selectedScenario?.requiresAzure, account, stableGetManagementToken]);

  useEffect(() => {
    if (!selectedScenario?.requiresAzure || !account) return;
    void loadAzureSubscriptions(false);
  }, [selectedScenario, account, loadAzureSubscriptions]);

  // Fetch resource groups when subscription changes
  useEffect(() => {
    if (!selectedSub || !account) return;
    setAzureRGs([]);
    setSelectedRG("");
    setLoadingRGs(true);
    stableGetManagementToken({ interactive: false })
      .then((tok) => fetchResourceGroups(tok, selectedSub))
      .then(setAzureRGs)
      .catch(() => {})
      .finally(() => setLoadingRGs(false));
  }, [selectedSub, account, stableGetManagementToken]);

  // Fetch the subscription's available Azure regions for the region picker
  useEffect(() => {
    if (!selectedSub || !account) return;
    setLoadingLocations(true);
    stableGetManagementToken({ interactive: false })
      .then((tok) => fetchLocations(tok, selectedSub))
      .then(setAzureLocations)
      .catch(() => {})
      .finally(() => setLoadingLocations(false));
  }, [selectedSub, account, stableGetManagementToken]);

  // Reconnect to an existing job when ?job_id= is in the URL (e.g. from Monitoring → View)
  const jobIdParam = searchParams.get("job_id");
  useEffect(() => {
    if (!jobIdParam || !account) return;

    const controller = new AbortController();
    abortRef.current = controller;
    currentJobIdRef.current = jobIdParam;
    let cancelled = false;
    setShowDeploy(true);
    setDeploying(true);
    setError(null);
    setCompleted(false);
    setSteps([]);

    const API = process.env.NEXT_PUBLIC_BACKEND_URL || "http://localhost:8000";

    (async () => {
      try {
        const token = await getFabricToken();
        // Same resilience contract as the main deploy stream: the job runs
        // server-side, the stream replays past events on every connect, and
        // ONLY a 'done' step or an 'error' event is terminal. A dropped
        // connection reconnects; a stream that closes without a terminal event
        // (e.g. a cancelled job replays neither) falls back to the job status.
        let sawDone = false;
        let streamHadError = false;
        let reconnectAttempts = 0;
        const MAX_RECONNECTS = 150;

        while (!cancelled && !sawDone && !streamHadError) {
          let streamResp: Response;
          try {
            streamResp = await fetch(`${API}/api/jobs/${jobIdParam}/stream`, {
              headers: { Authorization: `Bearer ${token}` },
              signal: controller.signal,
            });
          } catch {
            if (controller.signal.aborted || cancelled) return;
            if (++reconnectAttempts > MAX_RECONNECTS) break;
            await new Promise((r) => setTimeout(r, 2000));
            continue;
          }
          if (streamResp.status === 404) {
            if (!cancelled) setError("This deployment no longer exists on the server (it may have been cleared by a service restart). Check the Monitoring page.");
            return;
          }
          if (!streamResp.ok || !streamResp.body) {
            if (++reconnectAttempts > MAX_RECONNECTS) break;
            await new Promise((r) => setTimeout(r, 2000));
            continue;
          }

          const reader = streamResp.body.getReader();
          const decoder = new TextDecoder();
          let buffer = "";
          let currentEvent = "";
          let gotData = false;

          try {
            while (true) {
              const { done, value } = await reader.read();
              if (done) break;
              gotData = true;
              buffer += decoder.decode(value, { stream: true });
              const lines = buffer.split("\n");
              buffer = lines.pop() || "";

              for (const line of lines) {
                if (line.startsWith("event: ")) {
                  currentEvent = line.slice(7).trim();
                } else if (line.startsWith("data: ")) {
                  try {
                    const data = JSON.parse(line.slice(6));
                    if (currentEvent === "plan") {
                      setSteps(data as DeployStep[]);
                    } else if (currentEvent === "step") {
                      const step = data as DeployStep;
                      setSteps((prev) =>
                        prev.map((s) => (s.name === step.name ? { ...s, ...step } : s))
                      );
                      if (step.name === "done" && step.status === "completed") {
                        sawDone = true;
                        setCompleted(true);
                        if (step.detail) {
                          try {
                            const info = JSON.parse(step.detail as string);
                            if (info.workspaceId) setDeployedWorkspaceId(info.workspaceId);
                          } catch { /* not JSON */ }
                        }
                      }
                      if (step.name === "workspace" && step.itemId) {
                        setDeployedWorkspaceId(step.itemId);
                      }
                    } else if (currentEvent === "error") {
                      streamHadError = true;
                      setError(coerceErrorMessage(data.message));
                      if (data.workspaceId) setDeployedWorkspaceId(data.workspaceId);
                    }
                  } catch { /* ignore malformed lines */ }
                  currentEvent = "";
                }
              }
              if (sawDone || streamHadError) break;
            }
          } catch {
            // Mid-stream read failure = dropped connection - reconnect below.
            if (controller.signal.aborted || cancelled) return;
          }
          if (sawDone || streamHadError || cancelled) break;

          // Stream closed without a terminal event. Either the job finished in
          // a state that emits none (cancelled), or the connection dropped -
          // ask the job status before deciding.
          try {
            const jr = await fetch(`${API}/api/jobs/${jobIdParam}`, {
              headers: { Authorization: `Bearer ${token}` },
            });
            if (jr.ok) {
              const job = await jr.json();
              const st = (job.status || "").toLowerCase();
              if (st === "completed") {
                sawDone = true;
                if (job.workspace_id) setDeployedWorkspaceId(job.workspace_id);
                break;
              }
              if (st === "failed") {
                streamHadError = true;
                if (!cancelled) setError("Deployment failed - open the Monitoring page for details.");
                break;
              }
              if (st === "cancelled") {
                if (!cancelled) setError("This deployment was cancelled.");
                return;
              }
            }
          } catch { /* transient - fall through to reconnect */ }
          if (gotData) reconnectAttempts = 0;
          if (++reconnectAttempts > MAX_RECONNECTS) break;
          await new Promise((r) => setTimeout(r, 1500));
        }

        if (cancelled) return;
        if (sawDone) {
          setCompleted(true);
        } else if (!streamHadError) {
          setError("Lost connection to the deployment server after several retries. The deploy may still be running - check the Monitoring page.");
        }
      } catch (e: unknown) {
        if (!(e instanceof DOMException && e.name === "AbortError") && !cancelled) {
          setError(e instanceof Error ? e.message : "Connection failed");
        }
      } finally {
        if (!cancelled) {
          abortRef.current = null;
          setDeploying(false);
        }
      }
    })();

    return () => {
      cancelled = true;
      controller.abort();
    };
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [jobIdParam, account]);

  // These hooks must run unconditionally (before the `!demo` early return) to
  // satisfy the rules of hooks. They only depend on top-level state/refs.
  const handleStopStream = useCallback(async () => {
    if (streamPollRef.current) {
      clearInterval(streamPollRef.current);
      streamPollRef.current = null;
    }
    const sid = streamSession?.sessionId;
    if (sid) {
      try {
        await stopLiveStream(sid);
      } catch {
        /* best effort */
      }
      setStreamSession((prev) => (prev ? { ...prev, running: false } : prev));
    }
  }, [streamSession]);

  // Clean up the poll timer on unmount
  useEffect(() => {
    return () => {
      if (streamPollRef.current) clearInterval(streamPollRef.current);
    };
  }, []);

  // Close preview modal on ESC
  useEffect(() => {
    if (!previewFileName) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") setPreviewFileName(null); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [previewFileName]);

  if (!demo) {
    return (
      <div style={{ maxWidth: 1100, margin: "0 auto", padding: "80px 32px", textAlign: "center" }}>
        <Title2>Demo not found</Title2>
        <div style={{ marginTop: 12 }}>
          <FluentLink href="/">
            <ArrowLeftRegular /> Back to gallery
          </FluentLink>
        </div>
      </div>
    );
  }

  const handleSelectScenario = (sc: ScenarioInfo) => {
    // push (not replace): keep the scenario picker in history so the browser
    // Back button returns to "all custom scenarios", not the industry page.
    router.push(`/demos/${id}?mode=custom&scenario=${sc.id}`);
    // Capacities will be fetched by the useEffect watching selectedScenario
  };

  // OS notification when a long deploy finishes and the user has tabbed away.
  // Silent no-op when permission wasn't granted or the tab is visible.
  const notifyDeployOutcome = (ok: boolean, demoTitle: string) => {
    try {
      if (typeof Notification === "undefined") return;
      if (Notification.permission !== "granted") return;
      if (document.visibilityState === "visible") return; // user is watching - no ping needed
      const n = new Notification(
        ok ? "✅ Deployment complete" : "❌ Deployment failed",
        {
          body: ok
            ? `${demoTitle} is ready in your Fabric workspace.`
            : `${demoTitle} hit an error - open the tab for details.`,
          icon: "/pwa-192.png",
          tag: "fdg-deploy",
        }
      );
      n.onclick = () => { window.focus(); n.close(); };
    } catch { /* best-effort */ }
  };

  const handleDeploy = async () => {
    // Guard: never POST a deploy with required fields missing (would send an
    // undefined capacity/subscription to the backend). The Deploy button is
    // also disabled in these cases - this is defense in depth.
    if (!selectedCapacity) {
      setError("Select a Fabric capacity before deploying.");
      return;
    }
    if (selectedScenario?.requiresAzure && (!selectedSub || !selectedRG)) {
      setError("Select an Azure subscription and resource group for this scenario before deploying.");
      return;
    }

    // Deploys run 5–20 min and users tab away - ask for notification permission
    // NOW (inside the click's user activation, later requests are ignored by
    // Chromium) so we can ping them when it finishes. Fire-and-forget: denial
    // changes nothing about the deploy.
    try {
      if (typeof Notification !== "undefined" && Notification.permission === "default") {
        void Notification.requestPermission();
      }
    } catch { /* Notification API unavailable (embedded webview) */ }

    setDeploying(true);
    setError(null);
    setAuthWarning(null);
    setCompleted(false);
    setSteps([]);

    const controller = new AbortController();
    abortRef.current = controller;
    currentJobIdRef.current = null;
    const API = process.env.NEXT_PUBLIC_BACKEND_URL || "http://localhost:8000";

    try {
      if (selectedScenario?.id === "fabric-foundry-agent") {
        setSteps([{
          name: "foundry_consent",
          description: "Authorizing Foundry access",
          status: "running",
        }]);
        const consent = await ensureFoundryConsent((resource, authorize) =>
          controller.signal.aborted ? Promise.resolve(false) : requestFoundryConsent(resource, authorize)
        );
        if (consent === "cancelled" || controller.signal.aborted || !consentMountedRef.current) {
          setSteps([]);
          return;
        }
        if (consent === "cached-skip") {
          // A prior consent exists but silent tokens are blocked (CA policy /
          // guest account). The deploy continues on backend fallbacks - but say
          // so, and offer the re-authorize action; otherwise there is NO visible
          // way out of the degraded mode.
          const friendly: AuthError = {
            code: "foundry_consent_stale",
            title: "Deploying with backend credentials for the AI steps",
            guidance:
              "Your earlier Foundry authorization can't be refreshed silently, so the knowledge-base and agent steps will use the service's own credentials. To use your identity instead, click 'Try authorization again' and approve the popup.",
            retryable: true,
          };
          recordAuthError(friendly.code, selectedScenario.id);
          setAuthWarning(friendly);
        }
        setSteps([]);
      }

      if (selectedScenario?.requiresAzure && selectedScenario.id !== "fabric-foundry-agent" && account) {
        try {
          const { msalInstance, storageScopes, managementScopes, popupRedirectUri: popupUri } = await import("@/lib/msal");
          try {
            await msalInstance.acquireTokenSilent({ scopes: managementScopes, account, redirectUri: popupUri });
          } catch {
            await msalInstance.acquireTokenPopup({
              scopes: storageScopes,
              extraScopesToConsent: managementScopes,
              redirectUri: popupUri,
            });
          }
        } catch (e) {
          const raw = e instanceof Error ? e.message : String(e);
          const friendly = classifyAuthError(raw);
          recordAuthError(friendly?.code ?? "mgmt_consent_failed", selectedScenario.id, { detail: raw, stage: "deploy" });
          setError(
            friendly
              ? `${friendly.title}. ${friendly.guidance}`
              : "Azure authorization didn't complete - this scenario provisions Azure resources. Click Deploy again and approve the permission popup."
          );
          setDeploying(false);
          return;
        }
      }

      let fabricToken = "";
      let storageToken = "";
      let oneLakeToken = "";
      if (account) {
        const { msalInstance } = await import("@/lib/msal");
        // Force-refresh so a long deploy starts with full-lifetime tokens. MSAL
        // returns cached access tokens until they actually expire, so a near-expiry
        // cached token (especially the management token used late for Azure
        // provisioning) would otherwise expire mid-deploy and fail that step.
        // allowRedirect:false - a full-page redirect mid-deploy unloads the app and
        // silently discards the deployment (it looked like a random page refresh).
        // If a token truly needs interaction, fail visibly and let the user retry
        // from a fresh click instead.
        // SEQUENTIAL, not Promise.all: if both tokens need interaction (first-time
        // users), two concurrent acquireTokenPopup calls collide inside MSAL and
        // the second throws interaction_in_progress - killing the deploy with an
        // error that looked like it needed a page refresh.
        fabricToken = await getFabricToken({ forceRefresh: true, allowRedirect: false });
        storageToken = await getStorageToken({ forceRefresh: true, allowRedirect: false });
        try {
          const res = await msalInstance.acquireTokenSilent({ scopes: oneLakeScopes, account, forceRefresh: true, redirectUri: popupRedirectUri });
          oneLakeToken = res.accessToken;
        } catch {
          try {
            const res = await msalInstance.acquireTokenPopup({ scopes: oneLakeScopes, redirectUri: popupRedirectUri });
            oneLakeToken = res.accessToken;
          } catch { /* proceed without OneLake token */ }
        }
      }

      const headers: Record<string, string> = {
        "Content-Type": "application/json",
      };
      if (fabricToken) {
        headers["Authorization"] = `Bearer ${fabricToken}`;
        headers["X-Storage-Token"] = storageToken;
      }
      if (oneLakeToken) {
        headers["X-OneLake-Token"] = oneLakeToken;
      }
      if (selectedScenario?.requiresAzure) {
        // Azure-provisioning scenarios REQUIRE the ARM token - without it the
        // backend fails mid-deploy with a confusing error. Fail fast with clear
        // guidance instead of silently continuing.
        try {
          const mgmtTok = await getManagementToken({ forceRefresh: true, allowRedirect: false });
          if (mgmtTok) headers["X-Management-Token"] = mgmtTok;
        } catch (e) {
          const raw = e instanceof Error ? e.message : String(e);
          recordAuthError(classifyAuthError(raw)?.code ?? "mgmt_token_failed", selectedScenario.id, { detail: raw, stage: "deploy" });
          setError(raw || "Azure authorization failed - this scenario provisions Azure resources and needs management access.");
          setDeploying(false);
          return;
        }
      }
      // Fabric + Foundry scenario also needs Azure AI Search + Foundry agent
      // data-plane tokens so the deploy can build the Foundry IQ knowledge base
      // and the grounded agent. Best-effort: the backend degrades those steps to
      // manual follow-ups if a token is missing.
      if (selectedScenario?.id === "fabric-foundry-agent") {
        try {
          // Best-effort, SILENT only. If the Azure AI Search + Foundry data-plane
          // scopes are already consented (e.g. admin-consented in the tenant), the
          // token resolves and the Foundry IQ steps run. If not, we deliberately do
          // NOT open a consent popup here: some tenants reject these scopes with
          // AADSTS invalid_client, and that errored popup was hanging the whole
          // deploy. The knowledge-base + agent steps then degrade to manual
          // follow-ups (surfaced in the post-deploy guidance).
          const searchTok = await getSearchToken({ interactive: false, forceRefresh: true });
          if (searchTok) headers["X-Search-Token"] = searchTok;
        } catch { /* continue - knowledge base becomes a manual step */ }
        try {
          const agentTok = await getAgentToken({ interactive: false, forceRefresh: true });
          if (agentTok) headers["X-Agent-Token"] = agentTok;
        } catch { /* continue - agent becomes a manual step */ }
      }

      // Note: the historical data seed (optional) uses the Eventhouse/KQL data
      // plane, whose audience (kusto.fabric.microsoft.com) isn't registered in
      // every tenant. We deliberately do NOT request that scope here (it breaks
      // sign-in with AADSTS500011). The table is created via the Fabric API and
      // the live Eventstream is the primary data source; in local dev the backend
      // falls back to an az CLI Kusto token to perform the seed.

      // Step 1: Create the job - returns immediately with a job_id
      const createResp = await fetch(`${API}/api/jobs`, {
        method: "POST",
        headers,
        body: JSON.stringify({
          demo_id: id,
          workspace_name: workspaceName || defaultWorkspaceName(
            demo.industry, isCustomMode, selectedScenario?.title ?? demo.title, selectedScenario?.feature),
          capacity_id: selectedCapacity || undefined,
          ...(selectedScenario && { scenario_id: selectedScenario.id }),
          ...(selectedSub && { subscription_id: selectedSub }),
          ...(selectedRG && { resource_group: selectedRG }),
          ...(storAcctName && { storage_account_name: storAcctName }),
          azure_location: azureRegion || "westus2",
          create_resource_group: createRG,
        }),
        signal: controller.signal,
      });

      if (!createResp.ok) {
        setError(await readDeploymentError(createResp));
        setDeploying(false);
        return;
      }

      const { job_id } = await createResp.json();
      currentJobIdRef.current = job_id;

      // Step 2: Stream progress from the job's SSE endpoint.
      //
      // The deploy runs as a decoupled background job on the server, and the
      // stream endpoint replays all past events before tailing live updates.
      // So if the connection drops mid-deploy (a transient network blip, proxy
      // idle timeout, Wi-Fi/VPN switch, laptop sleep, etc.) we simply reconnect
      // and resume - the replay re-syncs the UI - instead of failing the whole
      // deploy with a scary "network error" while the job is still running.
      // Only a server-sent "error" event or the "done" event is terminal.
      const decoder = new TextDecoder();
      let streamHadError = false;
      let sawDone = false;
      let connectionLost = false;
      let reconnectAttempts = 0;
      const MAX_RECONNECTS = 150; // consecutive failures (reset whenever data arrives)

      while (!sawDone && !streamHadError) {
        let streamResp: Response;
        try {
          streamResp = await fetch(`${API}/api/jobs/${job_id}/stream`, {
            headers: fabricToken ? { Authorization: `Bearer ${fabricToken}` } : {},
            signal: controller.signal,
          });
        } catch {
          if (controller.signal.aborted) throw new DOMException("Aborted", "AbortError");
          if (++reconnectAttempts > MAX_RECONNECTS) { connectionLost = true; break; }
          await new Promise((r) => setTimeout(r, 2000));
          continue;
        }

        if (streamResp.status === 404) {
          // Job no longer exists server-side - nothing left to resume.
          connectionLost = true;
          break;
        }
        if (!streamResp.ok || !streamResp.body) {
          if (++reconnectAttempts > MAX_RECONNECTS) { connectionLost = true; break; }
          await new Promise((r) => setTimeout(r, 2000));
          continue;
        }

        const reader = streamResp.body.getReader();
        let buffer = "";
        let currentEvent = "";
        let gotData = false;

        try {
          while (true) {
            const { done, value } = await reader.read();
            if (done) break;
            gotData = true;
            buffer += decoder.decode(value, { stream: true });

            const lines = buffer.split("\n");
            buffer = lines.pop() || "";

            for (const line of lines) {
              if (line.startsWith("event: ")) {
                currentEvent = line.slice(7).trim();
              } else if (line.startsWith("data: ")) {
                try {
                  const data = JSON.parse(line.slice(6));
                  if (currentEvent === "plan") {
                    setSteps(data as DeployStep[]);
                  } else if (currentEvent === "step") {
                    const step = data as DeployStep;
                    setSteps((prev) =>
                      prev.map((s) => (s.name === step.name ? { ...s, ...step } : s))
                    );
                    if (step.name === "done" && step.status === "completed") {
                      sawDone = true;
                      setCompleted(true);
                      if (step.detail) {
                        try {
                          const info = JSON.parse(step.detail as string);
                          if (info.workspaceId) setDeployedWorkspaceId(info.workspaceId);
                        } catch { /* detail might not be JSON */ }
                      }
                    }
                    if (step.name === "workspace" && step.itemId) {
                      setDeployedWorkspaceId(step.itemId);
                    }
                  } else if (currentEvent === "error") {
                    streamHadError = true;
                    setError(coerceErrorMessage(data.message));
                    if (data.workspaceId) setDeployedWorkspaceId(data.workspaceId);
                  }
                } catch {
                  // ignore malformed data lines
                }
                currentEvent = "";
              }
            }

            if (sawDone || streamHadError) break;
          }
        } catch {
          // Mid-stream read failure = dropped connection. Fall through to
          // reconnect (the server replays past events so the UI re-syncs).
          if (controller.signal.aborted) throw new DOMException("Aborted", "AbortError");
        }

        if (sawDone || streamHadError) break;
        // Stream ended/dropped before the deploy finished. Either the job hit a
        // terminal state that emits no done/error event (cancelled), or the
        // connection dropped - ask the job status before blindly reconnecting.
        try {
          const jr = await fetch(`${API}/api/jobs/${job_id}`, {
            headers: fabricToken ? { Authorization: `Bearer ${fabricToken}` } : {},
          });
          if (jr.ok) {
            const job = await jr.json();
            const st = (job.status || "").toLowerCase();
            if (st === "completed") {
              sawDone = true;
              if (job.workspace_id) setDeployedWorkspaceId(job.workspace_id);
              break;
            }
            if (st === "cancelled") {
              streamHadError = true;
              setError("Deployment was cancelled.");
              break;
            }
          }
        } catch { /* transient - fall through to reconnect */ }
        if (gotData) reconnectAttempts = 0;
        if (++reconnectAttempts > MAX_RECONNECTS) { connectionLost = true; break; }
        await new Promise((r) => setTimeout(r, 1500));
      }

      if (sawDone) {
        setCompleted(true);
        notifyDeployOutcome(true, demo?.title || "Your demo");
      } else if (streamHadError) {
        // Error already surfaced via setError from the "error" event.
        notifyDeployOutcome(false, demo?.title || "Your demo");
      } else if (connectionLost) {
        setError("Lost connection to the deployment server after several retries. The deploy may still be running - check the Monitoring page.");
      }
    } catch (e: unknown) {
      setSteps((previous) => previous.map((step) =>
        step.name === "foundry_consent" && step.status === "running" ? { ...step, status: "failed" as const } : step
      ));
      if (e instanceof DOMException && e.name === "AbortError") {
        setError("Deployment stopped by user. The workspace may be partially created.");
      } else {
        // Auth failures during the token phase read like crashes ("interaction_in_progress",
        // "popup_window_error"). classifyAuthError (via explainError in the error
        // renderer) maps them to plain guidance and keeps the raw message under
        // "Technical details". Beacon the failure so auth breakage shows in
        // analytics - as deploy_auth_failed WITH the raw error, and even when
        // classification fails (the AADSTS650052 incident was invisible exactly
        // because only classified codes were beaconed).
        const raw = e instanceof Error ? e.message : "Connection failed";
        const authInfo = classifyAuthError(raw);
        // NOTE: no bare "token" here - JSON.parse failures throw "Unexpected
        // token ..." and would false-positive as auth failures.
        const looksLikeAuth = !!authInfo || /aadsts|msal|invalid_client|interaction|popup|consent|silent|no_tokens|acquiretoken|login_required|token renewal/i.test(raw);
        if (looksLikeAuth) {
          recordAuthError(authInfo?.code ?? "auth_unclassified", selectedScenario?.id, { detail: raw, stage: "deploy" });
        }
        setError(raw);
      }
    } finally {
      abortRef.current = null;
      setDeploying(false);
    }
  };

  const handleStop = () => {
    cancelFoundryConsent();
    // Cancel the backend job first (fire-and-forget)
    if (currentJobIdRef.current && account) {
      const jobId = currentJobIdRef.current;
      const API = process.env.NEXT_PUBLIC_BACKEND_URL || "http://localhost:8000";
      getFabricToken().then((tok) => {
        fetch(`${API}/api/jobs/${jobId}`, {
          method: "DELETE",
          headers: tok ? { Authorization: `Bearer ${tok}` } : {},
        }).catch(() => { /* best-effort */ });
      }).catch(() => { /* ignore token errors */ });
    }
    if (abortRef.current) {
      abortRef.current.abort();
      // Mark currently running steps as stopped
      setSteps((prev) =>
        prev.map((s) =>
          s.status === "running" ? { ...s, status: "failed" as const, detail: "Stopped by user" } : s
        )
      );
    }
  };

  const deleteWorkspace = async (clearError: boolean) => {
    if (!deployedWorkspaceId) {
      alert("No workspace to delete - the workspace ID is missing.");
      return;
    }
    setCleaning(true);
    try {
      const API = process.env.NEXT_PUBLIC_BACKEND_URL || "http://localhost:8000";
      const headers: Record<string, string> = {};
      try {
        const t = await getFabricToken();
        if (t) headers["Authorization"] = `Bearer ${t}`;
      } catch { /* token fetch failed - backend will report 401 below */ }
      if (!headers["Authorization"]) {
        alert("Could not get a Fabric sign-in token. Please sign in again, then retry the delete.");
        return;
      }
      // Azure-provisioning deployments (mirroring SQL server, Foundry account +
      // AI Search) - the backend deletes those resources too when the request
      // carries a management token.
      if (selectedScenario?.requiresAzure) {
        try {
          const mgmt = await getManagementToken();
          if (mgmt) headers["X-Management-Token"] = mgmt;
        } catch { /* non-fatal - workspace still gets deleted */ }
      }
      const res = await fetch(`${API}/api/deploy/${deployedWorkspaceId}`, { method: "DELETE", headers });
      if (res.ok) {
        setCleaned(true);
        if (clearError) setError(null);
        return;
      }
      // Surface the backend's real error message (detail) instead of an empty statusText
      let msg = res.statusText || `HTTP ${res.status}`;
      try {
        const body = await res.json();
        if (body?.detail) msg = body.detail;
      } catch { /* body wasn't JSON */ }
      if (res.status === 404) {
        // Already gone - treat as success
        setCleaned(true);
        if (clearError) setError(null);
        return;
      }
      alert(`Failed to delete workspace: ${msg}`);
    } catch (e) {
      alert(`Could not reach the backend to delete the workspace: ${e instanceof Error ? e.message : String(e)}`);
    } finally {
      setCleaning(false);
    }
  };

  const handleCleanup = async () => {
    await deleteWorkspace(false);
  };

  const handlePartialCleanup = async () => {
    await deleteWorkspace(true);
  };

  const handleStartStream = async () => {
    const conn = streamConnStr.trim();
    if (!conn) {
      setStreamError("Paste the custom endpoint connection string from the Fabric portal.");
      return;
    }
    setStreamError(null);
    setStreamStarting(true);
    try {
      const session = await startLiveStream({
        demoId: id,
        scenarioId: "real-time-intelligence",
        connectionString: conn,
      });
      setStreamSession(session);
      // Poll status so the UI shows live "events sent" and surfaces errors
      if (streamPollRef.current) clearInterval(streamPollRef.current);
      streamPollRef.current = setInterval(async () => {
        try {
          const s = await getStreamStatus(session.sessionId);
          setStreamSession(s);
          if (!s.running && streamPollRef.current) {
            clearInterval(streamPollRef.current);
            streamPollRef.current = null;
            if (s.error) setStreamError(s.error);
          }
        } catch {
          /* ignore transient poll errors */
        }
      }, 2000);
    } catch (e: unknown) {
      setStreamError(e instanceof Error ? e.message : "Failed to start live stream");
    } finally {
      setStreamStarting(false);
    }
  };

  const resetState = () => {
    setShowDeploy(true);
    setDeploying(false);
    setCompleted(false);
    setSteps([]);
    setError(null);
    setDeployedWorkspaceId("");
    setCleaned(false);
    handleStopStream();
    setStreamConnStr("");
    setStreamSession(null);
    setStreamError(null);
    router.replace(`/demos/${id}?mode=custom`);
    setSelectedSub("");
    setSelectedRG("");
    setStorAcctName("");
    setAzureRegion("westus2");
    setCreateRG(false);
  };

  const loadCapacities = async () => {
    setShowDeploy(true);
    setError(null);
    // In custom mode, a scenario must be chosen first (shown in the main content area)
    if (isCustomMode && !selectedScenario) return;
    setLoadingCapacities(true);
    try {
      if (!account) {
        setError("Please sign in first.");
        setLoadingCapacities(false);
        return;
      }

      // Get Fabric token and call Fabric API directly (no backend needed)
      const token = await getFabricToken();
      const res = await fetch("https://api.fabric.microsoft.com/v1/capacities", {
        headers: { Authorization: `Bearer ${token}` },
      });
      if (res.ok) {
        const data = await res.json();
        const caps = (data.value || [])
          .filter((c: { state: string }) => c.state === "Active")
          .map((c: { id: string; displayName: string; sku: string; state: string }) => ({
            id: c.id,
            displayName: c.displayName,
            sku: c.sku,
            isTrial: c.sku?.startsWith("FT") || false,
          }));
        setCapacities(caps);
        if (caps.length > 0) setSelectedCapacity((prev) => prev || caps[0].id);
      } else {
        const text = await res.text();
        setError(`Fabric API error ${res.status}: ${text.slice(0, 200)}`);
      }
    } catch (e: unknown) {
      const msg = e instanceof Error ? e.message : String(e);
      setError(`Failed to load capacities: ${msg}`);
    } finally {
      setLoadingCapacities(false);
    }
  };

  const handlePreviewDataset = async (fileName: string) => {
    if (previewFileName === fileName) {
      setPreviewFileName(null);
      return;
    }

    setPreviewFileName(fileName);
    if (datasetPreviews[fileName]) return;

    setPreviewLoadingFile(fileName);
    setPreviewErrors((prev) => {
      const next = { ...prev };
      delete next[fileName];
      return next;
    });

    try {
      const preview = await fetchDatasetPreview(id, fileName);
      setDatasetPreviews((prev) => ({ ...prev, [fileName]: preview }));
    } catch (e) {
      setPreviewErrors((prev) => ({
        ...prev,
        [fileName]: e instanceof Error ? e.message : "Could not load preview",
      }));
    } finally {
      setPreviewLoadingFile((current) => (current === fileName ? null : current));
    }
  };

  const renderSampleDataSection = (items: SampleDataItem[] = demo.sampleData) => (
    <div className={styles.section}>
      <div className={styles.sectionHeader}>
        <TableRegular fontSize={16} /> Sample Data
      </div>
      <div className={styles.sectionBody}>
        {items.map((dataset, index) => {
          const loading = previewLoadingFile === dataset.fileName;
          return (
            <div
              key={dataset.fileName}
              className={styles.dataRow}
              style={index === items.length - 1 ? { borderBottom: "none" } : undefined}
            >
              <div className={styles.dataLeft}>
                <TagBadge label={dataset.format} />
                <div style={{ minWidth: 0 }}>
                  <Text weight="medium" size={200}>{dataset.fileName}</Text>
                  <div><Caption1>{dataset.description}</Caption1></div>
                </div>
              </div>
              <div className={styles.dataRight}>
                <Caption1 style={{ fontVariantNumeric: "tabular-nums" }}>{dataset.rows.toLocaleString()} rows</Caption1>
                <Button
                  appearance="subtle"
                  size="small"
                  icon={loading ? <Spinner size="extra-tiny" /> : <TableRegular />}
                  onClick={() => void handlePreviewDataset(dataset.fileName)}
                >
                  Preview
                </Button>
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );

  return (
    <>
    <div className={styles.page}>
      {/* Breadcrumb - rendered client-side so it can read ?mode from URL */}
      {(() => { const ind = industries.find(i => i.demoId === id); return ind ? <Breadcrumbs industrySlug={ind.slug} deploymentType={isCustomMode ? "custom" : "standard"} scenarioTitle={isCustomMode && selectedScenario ? selectedScenario.title : undefined} demoId={id} /> : null; })()}
      {/* Header bar */}
      <div className={styles.headerBar}>
        <div className={styles.headerInner}>
          <div className={styles.titleRow}>
            <div className={styles.titleLeft}>
              <div className={styles.metaRow}>
                <TagBadge label={demo.industry} color="#3fb68b" />
                <Caption1>{isCustomMode && selectedScenario ? selectedScenario.estimatedTime : demo.estimatedTime}</Caption1>
                {isCustomMode && selectedScenario
                  ? (selectedScenario.feature ? <Caption1>{selectedScenario.feature}</Caption1> : null)
                  : <Caption1>{demo.fabricItems.length} Fabric items</Caption1>}
              </div>
              {/* h1 (not div): search engines weight the page's single H1 heavily. */}
              <h1 className={styles.title} style={{ marginTop: 0 }}>{isCustomMode && selectedScenario ? selectedScenario.title : demo.title}</h1>
              <div className={styles.longDesc}>{isCustomMode && selectedScenario ? selectedScenario.description : demo.longDescription}</div>
            </div>
          </div>
        </div>
      </div>

      <div className={styles.contentArea}>
        <div className={styles.grid}>
          {/* Left column */}
          <div className={styles.leftCol}>

            {/* === CUSTOM MODE: No scenario selected → scenario picker grid === */}
            {isCustomMode && !selectedScenario && (
              <>
                <div style={{ marginBottom: 4 }}>
                  <div style={{ fontSize: 17, fontWeight: 700, color: "#e6edf3", marginBottom: 6 }}>Choose a deployment scenario</div>
                  <div style={{ fontSize: 13, color: "#8b949e", marginBottom: 16, lineHeight: "20px" }}>
                    Select how you want to deploy the {demo.title} demo. Scenarios marked <strong style={{ color: "#e6edf3" }}>Active</strong> are available today.
                  </div>
                </div>
                {/* Feature filters */}
                <div style={{ display: "flex", flexWrap: "wrap", gap: 4, marginBottom: 16 }}>
                  {["All", ...SCENARIO_FEATURES].map((feat) => (
                    <ToggleButton
                      key={feat}
                      size="small"
                      appearance={scenarioFilter === feat ? "primary" : "subtle"}
                      checked={scenarioFilter === feat}
                      onClick={() => setScenarioFilter(feat)}
                    >
                      {feat}
                    </ToggleButton>
                  ))}
                </div>
                <div className={styles.scenarioGrid}>
                  {ALL_SCENARIOS
                    .filter((sc) => scenarioFilter === "All" || sc.feature === scenarioFilter)
                    .slice()
                    .sort((a, b) => Number(b.enabled) - Number(a.enabled))
                    .map((sc) => (
                    <div
                      key={sc.id}
                      role="button"
                      tabIndex={sc.enabled ? 0 : -1}
                      aria-disabled={sc.enabled ? undefined : true}
                      aria-label={sc.enabled ? sc.title : `${sc.title} (coming soon)`}
                      onClick={sc.enabled ? () => handleSelectScenario(sc) : undefined}
                      onKeyDown={
                        sc.enabled
                          ? (e) => {
                              if (e.key === "Enter" || e.key === " ") {
                                e.preventDefault();
                                handleSelectScenario(sc);
                              }
                            }
                          : undefined
                      }
                      className={[
                        styles.scenarioCard,
                        sc.enabled ? styles.scenarioCardActive : styles.scenarioCardDisabled,
                      ].join(" ")}
                    >
                      <div style={{ display: "flex", alignItems: "flex-start", gap: 12 }}>
                        {(() => { const Icon = SCENARIO_ICON[sc.id] ?? Sparkle24Regular; return <Icon fontSize={26} color={sc.enabled ? "#3fb68b" : "#484f58"} style={{ flexShrink: 0, marginTop: 2 }} aria-hidden />; })()}
                        <div style={{ flex: 1, minWidth: 0 }}>
                          <div style={{ fontSize: 14, fontWeight: 700, color: sc.enabled ? "#e6edf3" : "#484f58", marginBottom: 4 }}>{sc.title}</div>
                          <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" as const }}>
                            {sc.enabled ? (
                              <TagBadge label="Active" color="#3fb68b" />
                            ) : (
                              <TagBadge label="Coming soon" />
                            )}
                            <Caption1 style={{ color: sc.enabled ? "#8b949e" : "#484f58" }}>{sc.estimatedTime}</Caption1>
                          </div>
                        </div>
                      </div>
                      <div style={{ fontSize: 12, color: sc.enabled ? "#8b949e" : "#3d444d", lineHeight: "18px" }}>{sc.description}</div>
                    </div>
                  ))}
                </div>
              </>
            )}

            {/* === CUSTOM MODE: External Data Integration scenario selected === */}
            {isCustomMode && selectedScenario?.id === "data-virtualization-batch" && (
              <>
                {/* Shortcut-specific data flow - 2-row labeled pipeline */}
                <div className={styles.section}>
                  <div className={styles.sectionHeader}>
                    <ArrowRightRegular fontSize={16} /> Data Flow
                  </div>
                  <div style={{ padding: "20px" }}>
                    {/* Row 1: Ingest layer */}
                    <div className={styles.flowGroupLabel}>Ingest</div>
                    <div className={styles.flowSubRow} style={{ marginBottom: 16 }}>
                      <FlowSteps steps={[
                        { label: "Source", value: "CSV Files", color: "#4493f8" },
                        { label: "Azure", value: "ADLS Gen2", color: "#4493f8" },
                        { label: "Shortcut", value: "Virtual Link", color: "#a371f7" },
                        { label: "Lakehouse", value: "Delta Tables", color: "#3fb68b" },
                      ]} />
                    </div>
                    {/* Row 2: Analyze + Serve layer */}
                    <div className={styles.flowGroupLabel}>Analyze &amp; Serve</div>
                    <div className={styles.flowSubRow}>
                      <FlowSteps steps={[
                        { label: "Notebooks", value: "Bronze→Gold", color: "#56d364" },
                        { label: "Semantic Model", value: "Direct Lake", color: "#d29922" },
                        { label: "Power BI", value: "Reports", color: "#db6d28" },
                      ]} />
                    </div>
                  </div>
                </div>

                {/* What Gets Created - shortcut scenario items */}
                <div className={styles.section}>
                  <div className={styles.sectionHeader}>
                    <DatabaseRegular fontSize={16} /> What Gets Created
                  </div>
                  <div className={styles.sectionBody}>
                    <div className={styles.groupLabel}>Azure Resources</div>
                    {[
                      { type: "StorageAccount", name: "ADLS Gen2 Storage Account", description: "Auto-provisioned container holding demo data files", badge: "Azure" },
                      { type: "RBACRole", name: "Storage Blob Data Contributor", description: "Role assignment granting Fabric read access to the storage account", badge: "RBAC" },
                    ].map((item, i) => (
                      <div key={i} className={styles.itemRow}>
                        <div className={styles.itemLeft}>
                          <span className={styles.itemIconWrap}>
                            <FabricItemIcon type={item.type} size={20} />
                          </span>
                          <div>
                            <Text weight="medium" size={300}>{item.name}</Text>
                            <div><Caption1>{item.description}</Caption1></div>
                          </div>
                        </div>
                        <TagBadge label={item.badge} />
                      </div>
                    ))}
                    <div className={styles.groupLabel}>Fabric Resources</div>
                    {[
                      { type: "Workspace", name: "New Fabric Workspace", description: "Dedicated workspace for this deployment" },
                      { type: "Connection", name: "ADLS Gen2 Connection", description: "Shareable cloud connection using User Delegation SAS credentials" },
                      { type: "Lakehouse", name: demo.fabricItems.find(f => f.type === "Lakehouse")?.name ?? "demo_lakehouse", description: demo.fabricItems.find(f => f.type === "Lakehouse")?.description ?? "Central data lakehouse" },
                      { type: "Shortcut", name: "adls_shortcut", description: "ADLS Gen2 shortcut pointing to the provisioned storage container" },
                      ...demo.fabricItems
                        .filter(f => ["Notebook", "Eventhouse", "KQLDatabase", "SemanticModel", "Report", "DataPipeline", "KQLDashboard"].includes(f.type))
                        .map(f => ({ type: f.type, name: f.name, description: f.description })),
                    ].map((item, i, arr) => (
                      <div key={i} className={i < arr.length - 1 ? styles.itemRow : styles.itemRowLast}>
                        <div className={styles.itemLeft}>
                          <span className={styles.itemIconWrap}>
                            <FabricItemIcon type={item.type} size={20} />
                          </span>
                          <div>
                            <Text weight="medium" size={300}>{item.name}</Text>
                            <div><Caption1>{item.description}</Caption1></div>
                          </div>
                        </div>
                        <TagBadge label={displayType(item.type)} />
                      </div>
                    ))}
                  </div>
                </div>

                {/* Sample Data - industry-specific */}
                {renderSampleDataSection()}
              </>
            )}

            {/* === FABRIC & FOUNDRY AI AGENT === */}
            {isCustomMode && selectedScenario?.id === "fabric-foundry-agent" && (
              <>
                <div className={styles.section}>
                  <div className={styles.sectionHeader}>
                    <ArrowRightRegular fontSize={16} /> Data Flow
                  </div>
                  <div style={{ padding: "20px" }}>
                    <div className={styles.flowGroupLabel}>Data Foundation</div>
                    <div className={styles.flowSubRow} style={{ marginBottom: 16 }}>
                      <FlowSteps steps={[
                        { label: "Source", value: "CSV Files", color: "#4493f8" },
                        { label: "Lakehouse", value: "Delta Tables", color: "#3fb68b" },
                        { label: "Notebooks", value: "Bronze→Gold", color: "#56d364" },
                        { label: "Data Agent", value: "Over Gold", color: "#a371f7" },
                      ]} />
                    </div>
                    <div className={styles.flowGroupLabel}>AI Agent · Microsoft Foundry</div>
                    <div className={styles.flowSubRow}>
                      <FlowSteps steps={[
                        { label: "Foundry", value: "gpt-5-mini", color: "#a371f7" },
                        { label: "AI Search", value: "Knowledge Base", color: "#d29922" },
                        { label: "Agent", value: "Grounded on Data", color: "#db6d28" },
                      ]} />
                    </div>
                  </div>
                </div>

                <div className={styles.section}>
                  <div className={styles.sectionHeader}>
                    <DatabaseRegular fontSize={16} /> What Gets Created
                  </div>
                  <div className={styles.sectionBody}>
                    <div className={styles.groupLabel}>Azure &amp; Foundry Resources</div>
                    {[
                      { type: "FoundryAccount", name: "Microsoft Foundry Account + Project", description: "AI Foundry (AIServices) account with a project and system-assigned identity", badge: "Azure" },
                      { type: "ModelDeployment", name: "gpt-5-mini", description: "OpenAI model deployment that powers the grounded agent", badge: "Azure" },
                      { type: "SearchService", name: "Azure AI Search", description: "Search service backing the Foundry IQ knowledge base", badge: "Azure" },
                      { type: "KnowledgeBase", name: "Foundry IQ Knowledge Base", description: "Knowledge source + base built over the Fabric data agent", badge: "Foundry" },
                      { type: "Agent", name: "Grounded Foundry Agent", description: "Conversational agent grounded on your gold data", badge: "Foundry" },
                      { type: "RBACRole", name: "Managed-identity role assignments", description: "Wires the workspace and Foundry identities together", badge: "RBAC" },
                    ].map((item, i) => (
                      <div key={i} className={styles.itemRow}>
                        <div className={styles.itemLeft}>
                          <span className={styles.itemIconWrap}>
                            <FabricItemIcon type={item.type} size={20} />
                          </span>
                          <div>
                            <Text weight="medium" size={300}>{item.name}</Text>
                            <div><Caption1>{item.description}</Caption1></div>
                          </div>
                        </div>
                        <TagBadge label={item.badge} />
                      </div>
                    ))}
                    <div className={styles.groupLabel}>Fabric Resources</div>
                    {[
                      { type: "Workspace", name: "New Fabric Workspace", description: "Dedicated workspace for this deployment" },
                      { type: "Lakehouse", name: demo.fabricItems.find(f => f.type === "Lakehouse")?.name ?? "analytics_lakehouse", description: "Central data lakehouse (Bronze → Silver → Gold)" },
                      ...demo.fabricItems
                        .filter(f => ["Notebook", "SemanticModel", "Report"].includes(f.type))
                        .map(f => ({ type: f.type, name: f.name, description: f.description })),
                      { type: "DataAgent", name: "analytics_data_agent", description: "Fabric data agent published over the gold tables" },
                    ].map((item, i, arr) => (
                      <div key={i} className={i < arr.length - 1 ? styles.itemRow : styles.itemRowLast}>
                        <div className={styles.itemLeft}>
                          <span className={styles.itemIconWrap}>
                            <FabricItemIcon type={item.type} size={20} />
                          </span>
                          <div>
                            <Text weight="medium" size={300}>{item.name}</Text>
                            <div><Caption1>{item.description}</Caption1></div>
                          </div>
                        </div>
                        <TagBadge label={displayType(item.type)} />
                      </div>
                    ))}
                  </div>
                </div>

                {renderSampleDataSection()}
              </>
            )}

            {/* === FABRIC IQ (Ontology + Data Agent) === */}
            {isCustomMode && selectedScenario?.id === "genai-applications" && (() => {
              const sid = id.replace(/-/g, "_");
              const pascal = id.split("-").map(p => p.charAt(0).toUpperCase() + p.slice(1)).join("");
              return (
              <>
                <div className={styles.section}>
                  <div className={styles.sectionHeader}>
                    <ArrowRightRegular fontSize={16} /> Data Flow
                  </div>
                  <div style={{ padding: "20px" }}>
                    <div className={styles.flowGroupLabel}>Bind Data · Lakehouse + Eventhouse</div>
                    <div className={styles.flowSubRow} style={{ marginBottom: 16 }}>
                      <FlowSteps steps={[
                        { label: "Source", value: "Industry CSVs", color: "#4493f8" },
                        { label: "Lakehouse", value: "Static Entities", color: "#3fb68b" },
                        { label: "Eventhouse", value: "Time-Series", color: "#d29922" },
                      ]} />
                    </div>
                    <div className={styles.flowGroupLabel}>Semantic Layer · Fabric IQ</div>
                    <div className={styles.flowSubRow}>
                      <FlowSteps steps={[
                        { label: "Ontology", value: "Entities + Relations", color: "#a371f7" },
                        { label: "Ontology Agent", value: "NL over Ontology", color: "#3fb68b" },
                        { label: "Direct Agent", value: "NL over LH + EH", color: "#db6d28" },
                      ]} />
                    </div>
                  </div>
                </div>

                <div className={styles.section}>
                  <div className={styles.sectionHeader}>
                    <DatabaseRegular fontSize={16} /> What Gets Created
                  </div>
                  <div className={styles.sectionBody}>
                    {[
                      { type: "Workspace", name: "New Fabric Workspace", description: "Dedicated workspace for this deployment" },
                      { type: "Lakehouse", name: `${sid}_lakehouse`, description: "Static entity data - the non-time-series attributes of every ontology entity (Delta tables)" },
                      { type: "Eventhouse", name: `${sid}_eventhouse`, description: "Time-series data - the streaming/event columns of the time-series entities (KQL tables)" },
                      { type: "Notebook", name: "01_generate_ontology_data", description: "Loads the ontology package's instance data → Lakehouse Delta tables and events → Eventhouse" },
                      { type: "Notebook", name: "02_create_ontology", description: "Builds the ontology, binds entities to the LH/EH tables, and publishes both data agents" },
                      { type: "Ontology", name: `${pascal}Ontology`, description: "Semantic layer: business entities + relationships bound to the lakehouse and eventhouse" },
                      { type: "DataAgent", name: `${pascal}OntologyAgent`, description: "Data agent grounded on the ontology (graph) - answers in business terms with relationship context" },
                      { type: "DataAgent", name: `${pascal}DirectAgent`, description: "Baseline data agent over the raw Lakehouse + Eventhouse tables (no semantic layer) - for comparison" },
                    ].map((item, i, arr) => (
                      <div key={i} className={i < arr.length - 1 ? styles.itemRow : styles.itemRowLast}>
                        <div className={styles.itemLeft}>
                          <span className={styles.itemIconWrap}>
                            <FabricItemIcon type={item.type} size={20} />
                          </span>
                          <div>
                            <Text weight="medium" size={300}>{item.name}</Text>
                            <div><Caption1>{item.description}</Caption1></div>
                          </div>
                        </div>
                        <TagBadge label={displayType(item.type)} />
                      </div>
                    ))}
                  </div>
                </div>

                {renderSampleDataSection()}
              </>
              );
            })()}

            {/* === EXTERNAL DATABASE INTEGRATION (Mirroring) === */}
            {isCustomMode && selectedScenario?.id === "external-data-integration" && (
              <>
                {/* Presenter Guide - talking track for solution engineers */}
                <div className={styles.section}>
                  <div className={styles.sectionHeader}>
                    <CheckmarkCircleFilled fontSize={16} /> Presenter Guide
                  </div>
                  <div className={styles.presenterBody}>
                    <div className={styles.presenterValue}>
                      Zero-ETL: an operational Azure SQL database mirrored live into Fabric OneLake, with no pipeline, schedule, or code. The deploy already set everything up, so your job is to <strong style={{ color: "#e6edf3" }}>show it</strong>.
                    </div>

                    <div>
                      <div className={styles.presenterSubhead}>Talking points</div>
                      <ul className={styles.pointList}>
                        <li className={styles.pointItem}>Azure SQL stands in for an operational POS/ERP system; the data lives outside Fabric.</li>
                        <li className={styles.pointItem}>Mirroring replicates it into OneLake as Delta tables automatically. No copy job to build or maintain.</li>
                        <li className={styles.pointItem}>Replicated tables are queryable instantly with Spark, T-SQL, and Direct Lake.</li>
                        <li className={styles.pointItem}>Entra-only auth (no SQL passwords) via the workspace identity. Enterprise-ready.</li>
                      </ul>
                    </div>

                    <div>
                      <div className={styles.presenterSubhead}>Suggested demo flow</div>
                      <div className={styles.flowList}>
                        {[
                          { step: "Show replication is live", detail: "Open the mirrored database, then Monitor replication. Its tables show Replicating with row counts." },
                          { step: "Query with zero ETL", detail: "Run 01_explore_mirrored. It reads the replicated tables from OneLake and joins them. No copy, no transform." },
                          { step: "The wow moment", detail: "In 02_live_change, UPDATE a price in Azure SQL and watch the Fabric copy catch up in seconds. Then insert a new sale and watch it land." },
                          { step: "Land the message", detail: "Nothing moved that data except Fabric Mirroring itself. No pipeline, no refresh, no code." },
                        ].map((f, i) => (
                          <div key={i} className={styles.flowStep}>
                            <span className={styles.flowStepNum}>{i + 1}</span>
                            <div className={styles.flowStepText}>
                              <strong style={{ color: "#e6edf3" }}>{f.step}</strong>: {f.detail}
                            </div>
                          </div>
                        ))}
                      </div>
                    </div>

                    <div>
                      <div className={styles.presenterSubhead}>Before you start</div>
                      <ul className={styles.pointList}>
                        <li className={styles.pointItem}>Keep the Fabric capacity running; replication stalls if it is paused.</li>
                        <li className={styles.pointItem}>If a table shows 0 rows just after deploy, wait 2-3 minutes for the initial snapshot.</li>
                        <li className={styles.pointItem}>00_seed_sql already ran; 01 and 02 are left for you to run live.</li>
                      </ul>
                    </div>
                  </div>
                </div>

                {/* Mirroring-specific data flow - 2-row labeled pipeline */}
                <div className={styles.section}>
                  <div className={styles.sectionHeader}>
                    <ArrowRightRegular fontSize={16} /> Data Flow
                  </div>
                  <div style={{ padding: "20px" }}>
                    {/* Row 1: Replicate layer */}
                    <div className={styles.flowGroupLabel}>Replicate (zero-ETL)</div>
                    <div className={styles.flowSubRow} style={{ marginBottom: 16 }}>
                      <FlowSteps steps={[
                        { label: "Source", value: "CSV Files", color: "#4493f8" },
                        { label: "Azure SQL", value: "Operational DB", color: "#4493f8" },
                        { label: "Mirroring", value: "Live Replication", color: "#a371f7" },
                        { label: "OneLake", value: "Delta Tables", color: "#3fb68b" },
                      ]} />
                    </div>
                    {/* Row 2: Explore + Prove layer */}
                    <div className={styles.flowGroupLabel}>Explore &amp; Prove</div>
                    <div className={styles.flowSubRow}>
                      <FlowSteps steps={[
                        { label: "Notebooks", value: "Spark on OneLake", color: "#56d364" },
                        { label: "Live Change", value: "Watch It Sync", color: "#d29922" },
                      ]} />
                    </div>
                  </div>
                </div>

                {/* What Gets Created - mirroring scenario items */}
                <div className={styles.section}>
                  <div className={styles.sectionHeader}>
                    <DatabaseRegular fontSize={16} /> What Gets Created
                  </div>
                  <div className={styles.sectionBody}>
                    <div className={styles.groupLabel}>Azure Resources</div>
                    {[
                      { type: "SQLDatabase", name: "Azure SQL Database", description: "Auto-provisioned logical server + database with Microsoft Entra-only auth, seeded with operational tables", badge: "Azure" },
                    ].map((item, i) => (
                      <div key={i} className={styles.itemRow}>
                        <div className={styles.itemLeft}>
                          <span className={styles.itemIconWrap}>
                            <FabricItemIcon type={item.type} size={20} />
                          </span>
                          <div>
                            <Text weight="medium" size={300}>{item.name}</Text>
                            <div><Caption1>{item.description}</Caption1></div>
                          </div>
                        </div>
                        <TagBadge label={item.badge} />
                      </div>
                    ))}
                    <div className={styles.groupLabel}>Fabric Resources</div>
                    {[
                      { type: "Workspace", name: "New Fabric Workspace", description: "Dedicated workspace for this deployment" },
                      { type: "WorkspaceIdentity", name: "Workspace Identity", description: "Secret-less Microsoft Entra identity that authenticates the mirroring connection" },
                      { type: "Lakehouse", name: "staging_lakehouse", description: "Staging area that holds the seed CSVs the notebook loads into Azure SQL" },
                      { type: "Connection", name: "Azure SQL Connection", description: "Workspace-identity authenticated connection to the source database" },
                      { type: "MirroredDatabase", name: "Mirrored database", description: "Live, continuously replicated copy of the Azure SQL database in OneLake" },
                      { type: "Notebook", name: "00_seed_sql", description: "Seeds Azure SQL with primary-key tables and loads the sample data" },
                      { type: "Notebook", name: "01_explore_mirrored", description: "Query the replicated tables directly from OneLake with Spark" },
                      { type: "Notebook", name: "02_live_change", description: "Change a row in Azure SQL and watch it replicate into Fabric in seconds" },
                    ].map((item, i, arr) => (
                      <div key={i} className={i < arr.length - 1 ? styles.itemRow : styles.itemRowLast}>
                        <div className={styles.itemLeft}>
                          <span className={styles.itemIconWrap}>
                            <FabricItemIcon type={item.type} size={20} />
                          </span>
                          <div>
                            <Text weight="medium" size={300}>{item.name}</Text>
                            <div><Caption1>{item.description}</Caption1></div>
                          </div>
                        </div>
                        <TagBadge label={displayType(item.type)} />
                      </div>
                    ))}
                  </div>
                </div>

                {/* Sample Data - industry-specific */}
                {renderSampleDataSection()}
              </>
            )}

            {/* === CUSTOM MODE: Real-Time Intelligence scenario selected === */}
            {isCustomMode && selectedScenario?.id === "real-time-intelligence" && (
              <>
                {/* RTI data flow diagram */}
                <div className={styles.section}>
                  <div className={styles.sectionHeader}>
                    <ArrowRightRegular fontSize={16} /> Data Flow
                  </div>
                  <div style={{ padding: "20px" }}>
                    <div className={styles.flowGroupLabel}>Ingest</div>
                    <div className={styles.flowSubRow} style={{ marginBottom: 16 }}>
                      <FlowSteps steps={[
                        { label: "Source", value: "CSV / Stream", color: "#4493f8" },
                        { label: "Eventstream", value: "Live Ingestion", color: "#39c5cf" },
                        { label: "Eventhouse", value: "KQL Storage", color: "#3fb68b" },
                        { label: "KQL DB", value: "Auto-Created", color: "#a371f7" },
                      ]} />
                    </div>
                    <div className={styles.flowGroupLabel}>Analyze &amp; Act</div>
                    <div className={styles.flowSubRow}>
                      <FlowSteps steps={[
                        { label: "KQL Queryset", value: "Analytics", color: "#3fb68b" },
                        { label: "Dashboard", value: "Live Tiles", color: "#d29922" },
                        { label: "Activator", value: "Alert Rules", color: "#db6d28" },
                      ]} />
                    </div>
                  </div>
                </div>

                {/* What Gets Created - RTI items */}
                <div className={styles.section}>
                  <div className={styles.sectionHeader}>
                    <DatabaseRegular fontSize={16} /> What Gets Created
                  </div>
                  <div className={styles.sectionBody}>
                    {(() => {
                      const sid = id.replace(/-/g, '_');
                      return [
                        { type: "Workspace",    name: "New Fabric Workspace",              description: "Dedicated workspace for this deployment" },
                        { type: "Eventhouse",   name: sid,                                 description: "KQL-native storage engine for real-time analytics" },
                        { type: "KQLDatabase",  name: sid,                                  description: "Default KQL database (auto-created by the Eventhouse), seeded with sample data" },
                        { type: "Eventstream",  name: `${sid}_eventstream`,                description: "Custom endpoint → Eventhouse pipeline for live streaming (push your data after deploy)" },
                        { type: "KQLQueryset",  name: `${sid}_kql_queries`,                description: "Saved KQL queries for analytics and exploration" },
                        { type: "KQLDashboard", name: `${sid}_realtime_dashboard`,         description: "Real-time dashboard with auto-refreshing KQL tiles" },
                        { type: "Reflex",       name: `${sid}_activator`,                  description: "Activator item - add an alert rule yourself via 'Set alert' on a dashboard tile or queryset" },
                      ].map((item, i, arr) => (
                      <div key={i} className={i < arr.length - 1 ? styles.itemRow : styles.itemRowLast}>
                        <div className={styles.itemLeft}>
                          <span className={styles.itemIconWrap}>
                            <FabricItemIcon type={item.type} size={20} />
                          </span>
                          <div>
                            <Text weight="medium" size={300}>{item.name}</Text>
                            <div><Caption1>{item.description}</Caption1></div>
                          </div>
                        </div>
                        <TagBadge label={displayType(item.type)} />
                      </div>
                    ));
                    })()}
                  </div>
                </div>

                {/* Sample Data - with preview support */}
                {renderSampleDataSection()}

              </>
            )}

            {/* === STANDARD MODE: Original demo overview === */}
            {!isCustomMode && (
              <>
                {/* Presenter - talking track for solution engineers */}
                {PRESENTER[id] && (
                  <div className={styles.section}>
                    <div className={styles.sectionHeader}>
                      <CheckmarkCircleFilled fontSize={16} /> Presenter Guide
                    </div>
                    <div className={styles.presenterBody}>
                      <div className={styles.presenterValue}>{PRESENTER[id].businessValue}</div>

                      <div className={styles.insightGrid}>
                        {PRESENTER[id].sampleInsights.map((ins, i) => (
                          <div key={i} className={styles.insightCard}>
                            <div className={styles.insightValue}>{ins.value}</div>
                            <div className={styles.insightLabel}>{ins.label}</div>
                          </div>
                        ))}
                      </div>

                      <div>
                        <div className={styles.presenterSubhead}>Talking points</div>
                        <ul className={styles.pointList}>
                          {PRESENTER[id].talkingPoints.map((pt, i) => (
                            <li key={i} className={styles.pointItem}>{pt}</li>
                          ))}
                        </ul>
                      </div>

                      <div>
                        <div className={styles.presenterSubhead}>Suggested demo flow</div>
                        <div className={styles.flowList}>
                          {PRESENTER[id].demoFlow.map((f, i) => (
                            <div key={i} className={styles.flowStep}>
                              <span className={styles.flowStepNum}>{i + 1}</span>
                              <div className={styles.flowStepText}>
                                <strong style={{ color: "#e6edf3" }}>{f.step}</strong>: {f.detail}
                              </div>
                            </div>
                          ))}
                        </div>
                      </div>
                    </div>
                  </div>
                )}

                {/* Architecture / Data Flow */}
                <div className={styles.section}>
                  <div className={styles.sectionHeader}>
                    <ArrowRightRegular fontSize={16} /> Data Flow
                  </div>
                  <div className={styles.flowRow}>
                    <FlowSteps steps={demo.architecture.layers.map((layer, i) => {
                      const medalLabels = ["Bronze", "Silver", "Gold"];
                      const isMedallion = /^(Bronze|Silver|Gold)\s*\(/.test(layer);
                      const label = isMedallion ? medalLabels[i] : "";
                      const value = isMedallion
                        ? layer.replace(/^(Bronze|Silver|Gold)\s*\(/, "").replace(/\)$/, "")
                        : layer;
                      return { label, value, color: LAYER_COLORS[i] ?? "#3fb68b" };
                    })} />
                  </div>
                </div>

                {/* Fabric Items */}
                <div className={styles.section}>
                  <div className={styles.sectionHeader}>
                    <DatabaseRegular fontSize={16} /> What Gets Created
                  </div>
                  <div className={styles.sectionBody}>
                    {demo.fabricItems.map((item, i) => (
                      <div key={i} className={i < demo.fabricItems.length - 1 ? styles.itemRow : styles.itemRowLast}>
                        <div className={styles.itemLeft}>
                          <span className={styles.itemIconWrap}>
                            <FabricItemIcon type={item.type} size={20} />
                          </span>
                          <div>
                            <Text weight="medium" size={300}>{item.name}</Text>
                            <div><Caption1>{item.description}</Caption1></div>
                          </div>
                        </div>
                        <TagBadge label={displayType(item.type)} />
                      </div>
                    ))}
                  </div>
                </div>

                {/* Sample Data */}
                {renderSampleDataSection()}
              </>
            )}

            {/* === CUSTOM MODE: AI & Machine Learning scenario selected === */}
            {isCustomMode && selectedScenario?.id === "ai-ml" && (
              <>
                {/* Data Flow - 2-row labeled pipeline (single row overflowed and
                    clipped the last chip on typical widths) */}
                <div className={styles.section}>
                  <div className={styles.sectionHeader}>
                    <ArrowRightRegular fontSize={16} /> Data Flow
                  </div>
                  <div style={{ padding: "20px" }}>
                    <div className={styles.flowGroupLabel}>Prepare &amp; Featurize</div>
                    <div className={styles.flowSubRow} style={{ marginBottom: 16 }}>
                      <FlowSteps steps={[
                        { label: "Bronze", value: "Raw Ingest", color: "#db8a5f" },
                        { label: "Silver", value: "Clean & Enrich", color: "#9ba6b0" },
                        { label: "Features", value: "ML Feature Table", color: "#4493f8" },
                      ]} />
                    </div>
                    <div className={styles.flowGroupLabel}>Train &amp; Score</div>
                    <div className={styles.flowSubRow}>
                      <FlowSteps steps={[
                        { label: "Train", value: "LightGBM", color: "#a371f7" },
                        { label: "Evaluate", value: "Metrics & Importance", color: "#d29922" },
                        { label: "Score", value: "Predictions & Risk", color: "#db6d28" },
                      ]} />
                    </div>
                  </div>
                </div>

                {/* What Gets Created */}
                <div className={styles.section}>
                  <div className={styles.sectionHeader}>
                    <DatabaseRegular fontSize={16} /> What Gets Created
                  </div>
                  <div className={styles.sectionBody}>
                    {[
                      { type: "Lakehouse", name: "ml_lakehouse", desc: "Central lakehouse for features, models, and predictions" },
                      { type: "Notebook", name: "01_bronze_ingest", desc: "Ingest raw data into Bronze Delta tables" },
                      { type: "Notebook", name: "02_silver_transform", desc: "Clean, validate, enrich into Silver tables" },
                      { type: "Notebook", name: "03_feature_engineering", desc: "Aggregate data into daily ML feature vectors" },
                      { type: "Notebook", name: "04_model_training", desc: "Train SynapseML LightGBM model" },
                      { type: "Notebook", name: "05_model_evaluation", desc: "Confusion matrix, feature importance, detailed metrics" },
                      { type: "Notebook", name: "06_batch_scoring", desc: "Score all entities with risk levels (critical/high/medium/low)" },
                      { type: "SemanticModel", name: "predictions_model", desc: "Semantic model with prediction measures and risk KPIs" },
                      { type: "Report", name: "predictions_report", desc: "Power BI dashboard: Risk Overview, Drilldown, Feature Importance" },
                    ].map((item, i, arr) => (
                      <div key={i} className={i < arr.length - 1 ? styles.itemRow : styles.itemRowLast}>
                        <div className={styles.itemLeft}>
                          <span className={styles.itemIconWrap}>
                            <FabricItemIcon type={item.type} size={20} />
                          </span>
                          <div>
                            <Text weight="medium" size={300}>{item.name}</Text>
                            <div><Caption1>{item.desc}</Caption1></div>
                          </div>
                        </div>
                        <TagBadge label={displayType(item.type)} />
                      </div>
                    ))}
                  </div>
                </div>

                {/* Sample Data - uses demo's actual data */}
                {renderSampleDataSection()}

                {/* ML Pipeline Details */}
                <div className={styles.section}>
                  <div className={styles.sectionHeader}>
                    <BrainCircuit24Regular fontSize={16} /> ML Pipeline
                  </div>
                  <div className={styles.sectionBody}>
                    {(() => {
                      const ml = ML_DETAILS[id];
                      return (
                        <>
                          {ml && (
                            <>
                              <div style={{ padding: "8px 0" }}>
                                <Text weight="medium" size={300}>Target Variable</Text>
                                <div><Caption1>{ml.target}</Caption1></div>
                              </div>
                              <div style={{ padding: "8px 0", borderTop: "1px solid #21262d" }}>
                                <Text weight="medium" size={300}>Features {ml.featureCount}</Text>
                                <div><Caption1>{ml.features}</Caption1></div>
                              </div>
                              <div style={{ padding: "8px 0", borderTop: "1px solid #21262d" }}>
                                <Text weight="medium" size={300}>Model</Text>
                                <div><Caption1>{ml.model}</Caption1></div>
                              </div>
                            </>
                          )}
                          <div style={{ padding: "8px 0", borderTop: ml ? "1px solid #21262d" : undefined }}>
                            <Text weight="medium" size={300}>Gold Tables</Text>
                            <div><Caption1>gold_ml_features, gold_ml_model_metrics, gold_ml_feature_importance, gold_ml_predictions, gold_ml_summary</Caption1></div>
                          </div>
                        </>
                      );
                    })()}
                  </div>
                </div>
              </>
            )}
          </div>

          {/* Right sidebar - Deploy */}
          <div className={styles.sidebar}>
            <div className={styles.sidebarCard}>
              <div className={styles.sidebarHeader}>Deploy</div>
              <div className={styles.sidebarBody}>

              {!showDeploy && !deploying && !completed && (
                <div>
                  <div style={{ marginBottom: 16 }}>
                    {demo.prerequisites.map((p, i) => (
                      <div key={i} className={styles.prereq}>• {p}</div>
                    ))}
                  </div>
                  {account ? (
                    <div>
                      <Caption1 style={{ display: "block", marginBottom: 12 }}>
                        Signed in as {account.username}
                      </Caption1>
                      <Button
                        appearance="primary"
                        style={{ width: "100%" }}
                        onClick={loadCapacities}
                      >
                        Configure deployment
                      </Button>
                    </div>
                  ) : (
                    <div>
                      <Button
                        appearance="primary"
                        style={{ width: "100%" }}
                        onClick={login}
                      >
                        Sign in to deploy
                      </Button>
                    </div>
                  )}
                  {authError && (
                    <div style={{ marginTop: 8, color: "#f85149", fontSize: 12 }}>
                      Auth error: {authError}
                    </div>
                  )}
                </div>
              )}

              {/* ── Custom mode: waiting for scenario selection ── */}
              {isCustomMode && showDeploy && !selectedScenario && !deploying && !completed && (
                <div>
                  {account ? (
                    <Caption1 style={{ display: "block", color: "#8b949e", marginBottom: 12 }}>
                      Signed in as {account.username}
                    </Caption1>
                  ) : (
                    <Button appearance="primary" style={{ width: "100%", marginBottom: 12 }} onClick={login}>
                      Sign in to deploy
                    </Button>
                  )}
                  <div style={{ padding: "16px", borderRadius: 6, border: "1px dashed #30363d", backgroundColor: "#0d1117", textAlign: "center" }}>
                    <Caption1 style={{ color: "#484f58" }}>← Select a scenario to configure</Caption1>
                  </div>
                  {authError && (
                    <div style={{ marginTop: 8, color: "#f85149", fontSize: 12 }}>Auth error: {authError}</div>
                  )}
                </div>
              )}

              {/* ── Phase 2: Configure (workspace + capacity + Azure params) ── */}
              {showDeploy && (!isCustomMode || !!selectedScenario) && !deploying && !completed && !error && (
                <div>
                  {/* Selected scenario chip */}
                  {selectedScenario && (
                    <div style={{ display: "flex", alignItems: "center", gap: 8, padding: "8px 10px", borderRadius: 6, marginBottom: 16, border: "1px solid #238636", backgroundColor: "#0d2310" }}>
                      {(() => { const Icon = SCENARIO_ICON[selectedScenario.id] ?? Sparkle24Regular; return <Icon fontSize={18} color="#3fb68b" aria-hidden />; })()}
                      <div style={{ flex: 1, minWidth: 0 }}>
                        <div style={{ fontSize: 12, fontWeight: 600, color: "#3fb68b", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{selectedScenario.title}</div>
                        <Caption1 style={{ color: "#238636" }}>{selectedScenario.estimatedTime}</Caption1>
                      </div>
                      <button
                        onClick={() => router.replace(`/demos/${id}?mode=custom`)}
                        style={{ background: "none", border: "none", color: "#484f58", cursor: "pointer", fontSize: 14, padding: "0 2px" }}
                        title="Change scenario"
                      >✕</button>
                    </div>
                  )}

                  <div className={styles.formField}>
                    <label className={styles.formLabel}>Workspace name</label>
                    <Input
                      value={workspaceName}
                      onChange={(_, data) => setWorkspaceName(data.value)}
                      placeholder={defaultWorkspaceName(demo.industry, isCustomMode, selectedScenario?.title ?? demo.title, selectedScenario?.feature)}
                      style={{ width: "100%" }}
                      // Fabric rejects workspace names over 256 chars - cap here so the
                      // failure can't happen mid-deploy after the job already started.
                      maxLength={256}
                    />
                  </div>
                  <div className={styles.formField}>
                    <label className={styles.formLabel}>Capacity</label>
                    {!account ? (
                      <Caption1 style={{ display: "block", color: "#8b949e", padding: "6px 0" }}>
                        Sign in to choose a capacity.
                      </Caption1>
                    ) : loadingCapacities ? (
                      <div style={{ display: "flex", alignItems: "center", gap: 8, padding: "8px 0" }}>
                        <Spinner size="tiny" />
                        <Caption1>Loading capacities…</Caption1>
                      </div>
                    ) : capacities.length > 0 ? (
                      <Select
                        value={selectedCapacity}
                        onChange={(_, data) => setSelectedCapacity(data.value)}
                        style={{ width: "100%" }}
                      >
                        {capacities.map((cap) => (
                          <option key={cap.id} value={cap.id}>
                            {cap.displayName} ({cap.sku}){cap.isTrial ? " · Trial" : ""}
                          </option>
                        ))}
                      </Select>
                    ) : (
                      <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                        <MessageBar intent="error">
                          <MessageBarBody>
                            {error || "No active Fabric capacity found for your account. Start (or get assigned to) an F-SKU or Trial capacity, then retry."}
                          </MessageBarBody>
                        </MessageBar>
                        <Button size="small" appearance="subtle" onClick={() => { void loadCapacities(); }}>
                          Retry
                        </Button>
                      </div>
                    )}
                    {/* Capacity visibility is Fabric data-plane permission (admin or
                        contributor ON the capacity) - Azure RBAC on the resource does
                        NOT grant it. Regularly surprises users whose teammate created
                        the capacity, so explain it for both the populated and empty
                        list states. */}
                    {account && !loadingCapacities && (
                      <details style={{ marginTop: 6 }}>
                        <summary style={{ fontSize: 12, color: "#8b949e", cursor: "pointer" }}>
                          Don&apos;t see your capacity?
                        </summary>
                        <Caption1 style={{ display: "block", color: "#8b949e", marginTop: 4, lineHeight: 1.5 }}>
                          This list only shows capacities where your account is an{" "}
                          <strong>admin or contributor</strong> - owning or managing the Azure resource isn&apos;t
                          enough, and trial capacities are personal (only your own appears). Ask the capacity&apos;s
                          admin (usually whoever created it) to add you: Azure portal → the capacity →{" "}
                          <strong>Settings → Capacity administrators</strong>, or Fabric Admin portal → Capacity
                          settings → <strong>Users with contributor permissions</strong>. Then reselect the scenario
                          to reload this list.
                        </Caption1>
                      </details>
                    )}
                    {/* Scenario prerequisites: tenant/capacity requirements the
                        deploy depends on (e.g. Fabric IQ preview enabled). */}
                    {selectedScenario?.prerequisites && selectedScenario.prerequisites.length > 0 && (
                      <MessageBar intent="info" style={{ marginTop: 8 }}>
                        <MessageBarBody>
                          <strong>Prerequisites.</strong>
                          {selectedScenario.prerequisites.map((p, i) => (
                            <span key={i} style={{ display: "block", marginTop: 3 }}>• {p}</span>
                          ))}
                        </MessageBarBody>
                      </MessageBar>
                    )}
                    {/* Data-agent scenarios: warn when the chosen capacity is Trial
                        (Fabric Data Agents require a paid F2+ SKU; FT1/Trial is rejected). */}
                    {(selectedScenario?.id === "genai-applications" || selectedScenario?.id === "fabric-foundry-agent") &&
                      capacities.find((c) => c.id === selectedCapacity)?.isTrial && (
                      <MessageBar intent="warning" style={{ marginTop: 8 }}>
                        <MessageBarBody>
                          <strong>Trial capacity selected.</strong>{" "}
                          {selectedScenario?.id === "genai-applications" ? (
                            <>The ontology, lakehouse and eventhouse will deploy, but the two Fabric{" "}
                            <strong>Data Agents</strong> need a paid <strong>F2+</strong> capacity and will be skipped
                            on Trial (FT1). Pick a paid capacity to auto-create them.</>
                          ) : (
                            <>The Fabric foundation and Foundry resources will deploy, but the Fabric{" "}
                            <strong>Data Agent</strong> needs a paid <strong>F2+</strong> capacity and will be skipped
                            on Trial (FT1). Pick a paid capacity to auto-create it.</>
                          )}
                        </MessageBarBody>
                      </MessageBar>
                    )}
                  </div>

                  {/* Azure params - only for shortcut scenarios */}
                  {selectedScenario?.requiresAzure && (
                    <div className={styles.azureSection}>
                      <div className={styles.azureSectionTitle}>{
                        selectedScenario?.id === "external-data-integration" ? "Azure Resources (SQL Database)"
                        : selectedScenario?.id === "fabric-foundry-agent" ? "Azure Resources (Foundry + AI Search)"
                        : "Azure Resources (ADLS Gen2)"
                      }</div>

                      {selectedScenario?.id === "fabric-foundry-agent" && (
                        <MessageBar intent="warning" style={{ marginBottom: 10 }}>
                          <MessageBarBody>
                            <strong>Preview · billable.</strong> This provisions a Microsoft Foundry account
                            (gpt-5-mini) and a standing <strong>Azure AI Search</strong> service in your
                            subscription. Both incur Azure cost until deleted - use the cleanup button when done.
                          </MessageBarBody>
                        </MessageBar>
                      )}

                      {/* Subscription */}
                      <div style={{ marginBottom: 10 }}>
                        <label className={styles.formLabel}>Subscription</label>
                        {!account ? (
                          // Signed out - mirror the Capacity field instead of flashing the
                          // "no subscriptions / consent" error, which is misleading pre-auth.
                          <Caption1>Sign in to choose a subscription.</Caption1>
                        ) : loadingSubs ? (
                          <div style={{ display: "flex", alignItems: "center", gap: 6 }}><Spinner size="tiny" /><Caption1>Loading subscriptions…</Caption1></div>
                        ) : azureSubs.length > 0 ? (
                          <Select value={selectedSub} onChange={(_, data) => setSelectedSub(data.value)} style={{ width: "100%" }}>
                            <option value="">Select…</option>
                            {azureSubs.map((s) => (
                              <option key={s.id} value={s.id}>{s.displayName}</option>
                            ))}
                          </Select>
                        ) : (
                          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                            <MessageBar intent="error">
                              <MessageBarBody>
                                {subscriptionsError || "No Azure subscriptions were returned - usually Azure consent wasn't granted. Retry to trigger the Azure sign-in popup."}
                              </MessageBarBody>
                            </MessageBar>
                            <Button size="small" appearance="subtle" onClick={() => { void loadAzureSubscriptions(true); }}>
                              Retry Azure sign-in
                            </Button>
                          </div>
                        )}
                      </div>

                      {/* Resource Group */}
                      {selectedSub && (
                        <div style={{ marginBottom: 10 }}>
                          <label className={styles.formLabel}>Resource Group</label>
                          {loadingRGs ? (
                            <div style={{ display: "flex", alignItems: "center", gap: 6 }}><Spinner size="tiny" /><Caption1>Loading resource groups…</Caption1></div>
                          ) : (
                            <Select value={selectedRG} onChange={(_, data) => setSelectedRG(data.value)} style={{ width: "100%", marginBottom: 4 }}>
                              <option value="">Select or type a name…</option>
                              {azureRGs.map((rg) => (
                                <option key={rg.name} value={rg.name}>{rg.name} ({rg.location})</option>
                              ))}
                            </Select>
                          )}
                          <Input
                            value={selectedRG}
                            onChange={(_, data) => setSelectedRG(data.value)}
                            placeholder="my-resource-group"
                            style={{ width: "100%", marginTop: 4 }}
                            size="small"
                          />
                          <Caption1 style={{ display: "block", marginTop: 4, color: "#484f58" }}>
                            Pick an existing group above, or type a new name here and tick &ldquo;Create resource group&rdquo; below.
                          </Caption1>
                          <div style={{ marginTop: 6 }}>
                            <Checkbox
                              label={<Caption1>Create resource group if not found</Caption1>}
                              checked={createRG}
                              onChange={(_, data) => setCreateRG(data.checked === true)}
                            />
                          </div>
                        </div>
                      )}

                      {/* Storage Account Name (not used by the mirroring scenario) */}
                      {selectedScenario?.id !== "external-data-integration" && (
                      <div style={{ marginBottom: 10 }}>
                        <label className={styles.formLabel}>
                          Storage Account <Caption1 style={{ color: "#484f58" }}>(optional, auto-generated if blank)</Caption1>
                        </label>
                        <Input
                          value={storAcctName}
                          onChange={(_, data) => setStorAcctName(data.value)}
                          placeholder="myaccount"
                          style={{ width: "100%" }}
                        />
                        <Caption1 style={{ display: "block", marginTop: 4, color: storAcctNameError ? "#f85149" : "#484f58" }}>
                          {storAcctNameError ?? "3–24 characters, lowercase letters and numbers only. Must be globally unique."}
                        </Caption1>
                      </div>
                      )}

                      {/* Azure Region */}
                      <div>
                        <label className={styles.formLabel}>Azure Region</label>
                        {loadingLocations ? (
                          <div style={{ display: "flex", alignItems: "center", gap: 6 }}><Spinner size="tiny" /><Caption1>Loading regions…</Caption1></div>
                        ) : (
                          <Select value={azureRegion} onChange={(_, data) => setAzureRegion(data.value)} style={{ width: "100%" }}>
                            {(azureLocations.length > 0 ? azureLocations : FALLBACK_REGIONS).map((loc) => (
                              <option key={loc.name} value={loc.name}>{loc.displayName}</option>
                            ))}
                          </Select>
                        )}
                        <Caption1 style={{ color: "#484f58" }}>
                          Some subscriptions restrict certain Azure services by region - the deploy auto-falls back to an available region if needed.
                        </Caption1>
                        {selectedScenario?.id === "fabric-foundry-agent" && (
                          <MessageBar intent="warning" style={{ marginTop: 8 }}>
                            <MessageBarBody>
                              <strong>Model quota is region-specific and varies by subscription.</strong> East US is
                              usually a safe choice. If the model step is skipped, your subscription has no quota for gpt-5-mini (or its fallbacks)
                              in the selected region - pick another (Azure AI Foundry → Management → Quotas).
                            </MessageBarBody>
                          </MessageBar>
                        )}
                      </div>
                    </div>
                  )}

                  <div className={styles.buttonRow}>
                    {account ? (
                      <Button
                        appearance="primary"
                        onClick={handleDeploy}
                        disabled={
                          loadingCapacities ||
                          !selectedCapacity ||
                          !!storAcctNameError ||
                          (!!selectedScenario?.requiresAzure && (loadingSubs || !selectedSub || !selectedRG))
                        }
                        style={{ flex: 1 }}
                      >
                        Deploy
                      </Button>
                    ) : (
                      <Button appearance="primary" onClick={login} style={{ flex: 1 }}>
                        Sign in to deploy
                      </Button>
                    )}
                    <Button
                      appearance="outline"
                      onClick={() => { if (isCustomMode) router.replace(`/demos/${id}?mode=custom`); else setShowDeploy(false); }}
                    >
                      {isCustomMode ? "← Back" : "Cancel"}
                    </Button>
                  </div>
                  {/* Why-is-Deploy-disabled hint. While capacities load, the Capacity
                      field already shows a spinner + "Loading capacities…" - repeating
                      it here read like two different things were loading. */}
                  {account && !loadingCapacities && (!selectedCapacity || !!storAcctNameError || (!!selectedScenario?.requiresAzure && (!selectedSub || !selectedRG))) && (
                    <Caption1 style={{ display: "block", marginTop: 8, color: storAcctNameError ? "#f85149" : "#8b949e" }}>
                      {!selectedCapacity
                        ? "Select a Fabric capacity to deploy."
                        : storAcctNameError
                        ? `Fix the storage account name: ${storAcctNameError}`
                        : "Select an Azure subscription and resource group to deploy."}
                    </Caption1>
                  )}

                  {/* Usage-tracking disclosure - deployments are attributed to the
                      signed-in account in the internal analytics log. */}
                  {account && (
                    <Caption1 style={{ display: "block", marginTop: 8, color: "#484f58" }}>
                      Deployments are logged with your sign-in name for usage tracking.
                    </Caption1>
                  )}

                  {/* Fabric IQ: query cheat-sheet below the deploy button */}
                  {selectedScenario?.id === "genai-applications" && FABRICIQ_QUERIES[id] && (
                    <div style={{ marginTop: 16, paddingTop: 14, borderTop: "1px solid #21262d" }}>
                      <div style={{ fontSize: 12, fontWeight: 700, color: "#e6edf3", marginBottom: 4 }}>
                        Try after deploy · Ontology Data Agent vs Direct Data Agent
                      </div>
                      <Caption1 style={{ display: "block", color: "#8b949e", marginBottom: 10 }}>
                        Ask both agents the same question. Each filters a Lakehouse attribute, joins the Eventhouse
                        time-series, and aggregates (sum/avg). The Ontology Data Agent knows the Lakehouse↔Eventhouse
                        binding; the Direct Data Agent treats them as two separate sources and usually fails.
                      </Caption1>
                      {FABRICIQ_QUERIES[id].map((item, i) => (
                        <FabricIqQueryRow key={i} item={item} i={i} />
                      ))}
                    </div>
                  )}

                  {/* Fabric IQ: notebook/library install alternative - early peek on the
                      manufacturing page only (jumpstart submission in review).
                      Dev build only until the jumpstart submission is approved. */}
                  {process.env.NEXT_PUBLIC_STATS_ENABLED === "1" &&
                    selectedScenario?.id === "genai-applications" && id === "manufacturing-qc" && (
                    <FabricIqLibraryWay />
                  )}
                </div>
              )}

              {(deploying || completed || !!error) && (
                <div>
                  <div role="list" aria-label="Deployment steps" aria-live="polite" aria-busy={deploying}>
                  {steps.map((step, i) => (
                    <div key={i} className={styles.stepRow} role="listitem">
                      <span
                        className={styles.stepIcon}
                        role="img"
                        aria-label={
                          step.status === "completed" ? "Completed" :
                          step.status === "running" ? "In progress" :
                          step.status === "failed" ? "Failed" :
                          step.status === "skipped" ? "Skipped" : "Pending"
                        }
                      >
                        {step.status === "completed" && (
                          <CheckmarkCircleFilled fontSize={16} style={{ color: tokens.colorPaletteGreenForeground1 }} />
                        )}
                        {step.status === "running" && (
                          <Spinner size="extra-tiny" />
                        )}
                        {step.status === "pending" && (
                          <CircleRegular fontSize={16} style={{ color: tokens.colorNeutralStroke1 }} />
                        )}
                        {step.status === "failed" && (
                          <DismissCircleFilled fontSize={16} style={{ color: tokens.colorPaletteRedForeground1 }} />
                        )}
                        {step.status === "skipped" && (
                          <SubtractCircleRegular fontSize={16} style={{ color: tokens.colorNeutralForeground3 }} />
                        )}
                      </span>
                      <span className={
                        step.status === "completed" ? styles.stepCompleted :
                        step.status === "running" ? styles.stepRunning :
                        step.status === "failed" ? styles.stepFailed :
                        step.status === "skipped" ? styles.stepPending :
                        styles.stepPending
                      }>
                        {step.description}
                        {(step.status === "failed" || step.status === "skipped") && step.detail && (
                          <span style={{ display: "block", fontSize: 12, color: "#8b949e", marginTop: 2 }}>
                            {step.detail}
                          </span>
                        )}
                      </span>
                    </div>
                  ))}
                  </div>

                  {/* Fabric IQ: query cheat-sheet stays BELOW the deployment steps. */}
                  {selectedScenario?.id === "genai-applications" && FABRICIQ_QUERIES[id] && (
                    <div style={{ marginTop: 16, paddingTop: 14, borderTop: "1px solid #21262d" }}>
                      <div style={{ fontSize: 12, fontWeight: 700, color: "#e6edf3", marginBottom: 4 }}>
                        Try after deploy · Ontology Data Agent vs Direct Data Agent
                      </div>
                      <Caption1 style={{ display: "block", color: "#8b949e", marginBottom: 10 }}>
                        Ask both agents the same question. Each filters a Lakehouse attribute, joins the Eventhouse
                        time-series, and aggregates (sum/avg). The Ontology Data Agent knows the Lakehouse↔Eventhouse
                        binding; the Direct Data Agent treats them as two separate sources and usually fails.
                      </Caption1>
                      {FABRICIQ_QUERIES[id].map((item, i) => (
                        <FabricIqQueryRow key={i} item={item} i={i} />
                      ))}
                    </div>
                  )}

                  {deploying && !completed && (
                    <div style={{ marginTop: 12 }}>
                      <Button
                        appearance="outline"
                        style={{ width: "100%", color: "#f85149", borderColor: "#f8514966" }}
                        onClick={handleStop}
                      >
                        Stop deployment
                      </Button>
                    </div>
                  )}

                  {completed && (
                    <div style={{ marginTop: 16 }} role="status" aria-live="polite">
                      <Divider style={{ marginBottom: 16 }} />
                      <MessageBar intent="success" style={{ marginBottom: 12 }}>
                        <MessageBarBody>
                          Deployment complete.{" "}
                          <FluentLink
                            href={deployedWorkspaceId ? `https://app.fabric.microsoft.com/groups/${deployedWorkspaceId}` : "https://app.fabric.microsoft.com"}
                            target="_blank"
                            inline
                          >
                            Open workspace (opens in a new tab) <OpenRegular fontSize={12} />
                          </FluentLink>
                        </MessageBarBody>
                      </MessageBar>
                      {(() => {
                        // Follow-ups the backend attached to the done step (e.g. a
                        // skipped data agent). Previously these were never rendered,
                        // so a partly-degraded deploy looked fully green.
                        const done = steps.find((s) => s.name === "done");
                        if (!done?.detail) return null;
                        try {
                          const info = JSON.parse(done.detail);
                          const ns = info?.fabricIq?.nextSteps ?? info?.foundry?.nextSteps ?? info?.nextSteps;
                          if (!Array.isArray(ns) || ns.length === 0) return null;
                          return (
                            <MessageBar intent="warning" style={{ marginBottom: 12 }}>
                              <MessageBarBody>
                                <strong>Completed with follow-ups.</strong>
                                {ns.map((n, i) => (
                                  <span key={i} style={{ display: "block", marginTop: 4 }}>• {String(n)}</span>
                                ))}
                              </MessageBarBody>
                            </MessageBar>
                          );
                        } catch {
                          return null;
                        }
                      })()}
                      {selectedScenario?.id === "external-data-integration" && (
                        <MessageBar intent="info" style={{ marginBottom: 12 }}>
                          <MessageBarBody>
                            <strong>Next:</strong> open the Mirrored Database in the workspace to watch tables replicate
                            from Azure SQL into OneLake - zero-ETL, no pipeline. The explore &amp; live-change notebooks
                            walk through the sync end to end.
                          </MessageBarBody>
                        </MessageBar>
                      )}
                      {selectedScenario?.id === "fabric-foundry-agent" && (
                        <MessageBar intent="info" style={{ marginBottom: 12 }}>
                          <MessageBarBody>
                            <strong>Next:</strong> open the Foundry portal to chat with your grounded agent, backed by the
                            published Fabric data agent over your gold lakehouse. If the knowledge-base or agent steps were
                            skipped, approve the Azure AI Search consent and redeploy, or finish them in Foundry IQ.
                          </MessageBarBody>
                        </MessageBar>
                      )}
                      {selectedScenario?.id === "real-time-intelligence" && (
                        <Card style={{ marginBottom: 12, padding: 14, background: "#0d1117", border: "1px solid #30363d" }}>
                          <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 6 }}>
                            <FlashRegular fontSize={16} style={{ color: "#3fb68b" }} />
                            <Text weight="semibold" style={{ fontSize: 13 }}>Live Eventstream demo</Text>
                          </div>
                          <Caption1 style={{ display: "block", marginBottom: 10, color: "#8b949e", lineHeight: 1.5 }}>
                            In the workspace, open the Eventstream → select the{" "}
                            <strong>LiveCustomEndpoint</strong> source → <strong>Details → Keys</strong>, and copy the
                            Event Hub <strong>Connection string-primary key</strong>. Paste it below to push live data
                            into the Eventhouse so the dashboard and Activator react in real time.
                          </Caption1>
                          {!streamSession?.running ? (
                            <>
                              <Input
                                value={streamConnStr}
                                onChange={(_, d) => setStreamConnStr(d.value)}
                                placeholder="Endpoint=sb://...;SharedAccessKeyName=...;SharedAccessKey=...;EntityPath=es_..."
                                style={{ width: "100%", marginBottom: 8 }}
                                disabled={streamStarting}
                              />
                              <Button
                                appearance="primary"
                                icon={<FlashRegular />}
                                onClick={handleStartStream}
                                disabled={streamStarting || !streamConnStr.trim()}
                                style={{ width: "100%" }}
                              >
                                {streamStarting ? "Starting..." : "Start live stream"}
                              </Button>
                            </>
                          ) : (
                            <>
                              <MessageBar intent="info" style={{ marginBottom: 8 }}>
                                <MessageBarBody>
                                  Streaming live - {streamSession.sent.toLocaleString()} events sent to{" "}
                                  <strong>{streamSession.tableName}</strong>.
                                </MessageBarBody>
                              </MessageBar>
                              <Button
                                appearance="outline"
                                onClick={handleStopStream}
                                style={{ width: "100%", color: "#f85149", borderColor: "#f8514966" }}
                              >
                                Stop live stream
                              </Button>
                            </>
                          )}
                          {streamError && (
                            <Caption1 style={{ display: "block", marginTop: 8, color: "#f85149" }}>
                              {streamError}
                            </Caption1>
                          )}
                        </Card>
                      )}
                      {selectedScenario?.id === "real-time-intelligence" && (
                        <MessageBar intent="info" style={{ marginBottom: 12 }}>
                          <MessageBarBody>
                            <strong>Set up the Activator alert yourself:</strong> open the
                            real-time dashboard (or the KQL queryset), select <strong>Set alert</strong>{" "}
                            on a tile, choose a metric and threshold, and pick an action (email/Teams).
                            Fabric wires the rule into the <em>{`${id.replace(/-/g, "_")}_activator`}</em> item.
                            Alert rules can&apos;t be created reliably through the API, so this step is done in the Fabric UI.
                          </MessageBarBody>
                        </MessageBar>
                      )}
                      {deployedWorkspaceId && !cleaned && (
                        <Button
                          appearance="outline"
                          icon={<DeleteRegular />}
                          onClick={() => setConfirmDelete("full")}
                          disabled={cleaning}
                          style={{ width: "100%", marginBottom: 8 }}
                        >
                          {cleaning ? "Deleting..." : "Delete workspace"}
                        </Button>
                      )}
                      {deployedWorkspaceId && !cleaned && selectedScenario?.id === "external-data-integration" && (
                        <Caption1 style={{ display: "block", color: "#8b949e", marginBottom: 8 }}>
                          Deleting the workspace also removes the provisioned Azure SQL server.
                        </Caption1>
                      )}
                      {cleaned && <Caption1>Workspace deleted.</Caption1>}
                      {!cleaned && (
                        <Button
                          appearance="subtle"
                          onClick={resetState}
                          style={{ width: "100%" }}
                        >
                          Deploy another
                        </Button>
                      )}
                    </div>
                  )}

                  {authWarning && (
                    <MessageBar intent="warning" style={{ marginTop: 16 }}>
                      <MessageBarBody>
                        <MessageBarTitle>{authWarning.title}</MessageBarTitle>
                        {authWarning.guidance} The deployment continued with backend credentials - if the knowledge-base or agent steps were skipped, re-authorize below and deploy again.
                        <AskFabbyButton error={authWarning.guidance} />
                      </MessageBarBody>
                      <MessageBarActions>
                        <Button size="small" onClick={handleRetryAuthorization} disabled={reauthBusy || deploying}>
                          {reauthBusy ? "Authorizing..." : "Try authorization again"}
                        </Button>
                      </MessageBarActions>
                    </MessageBar>
                  )}

                  {error && (() => {
                    const friendly = explainError(error);
                    return (
                      <div style={{ marginTop: 16 }} role="alert">
                        <Divider style={{ marginBottom: 16 }} />
                        <MessageBar intent="error" style={{ marginBottom: 12 }}>
                          <MessageBarBody>
                            <MessageBarTitle>{friendly.title}</MessageBarTitle>
                            {friendly.guidance}
                          </MessageBarBody>
                        </MessageBar>
                        <AskFabbyButton error={error} />
                        {error && error.trim() !== friendly.guidance.trim() && (
                          <details style={{ marginBottom: 12 }}>
                            <summary style={{ cursor: "pointer", fontSize: 12, color: "#8b949e" }}>
                              Technical details
                            </summary>
                            <pre
                              style={{
                                whiteSpace: "pre-wrap",
                                wordBreak: "break-word",
                                fontSize: 12,
                                margin: "8px 0 0",
                                padding: 8,
                                background: "#0d1117",
                                border: "1px solid #30363d",
                                borderRadius: 4,
                                color: "#e6edf3",
                              }}
                            >
                              {error}
                            </pre>
                          </details>
                        )}
                        {deployedWorkspaceId && !cleaned && (
                          <Button
                            appearance="outline"
                            icon={<DeleteRegular />}
                            onClick={() => setConfirmDelete("partial")}
                            disabled={cleaning}
                            style={{ width: "100%", marginBottom: 8 }}
                          >
                            {cleaning ? "Cleaning up..." : "Delete partial workspace"}
                          </Button>
                        )}
                        {cleaned && <Caption1>Workspace deleted.</Caption1>}
                        {friendly.retryable && !deployedWorkspaceId && (
                          <Button
                            appearance="primary"
                            onClick={handleDeploy}
                            style={{ width: "100%", marginBottom: 8 }}
                          >
                            Retry deployment
                          </Button>
                        )}
                        <Button
                          appearance="subtle"
                          onClick={resetState}
                          style={{ width: "100%" }}
                        >
                          Start over
                        </Button>
                      </div>
                    );
                  })()}
                </div>
              )}
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>

    {/* ── Fullscreen data preview modal ───────────────────────────────── */}
    <Dialog open={consentResource !== null} onOpenChange={(_, data) => { if (!data.open && !consentBusy) cancelFoundryConsent(); }}>
      <DialogSurface style={{ width: "min(480px, calc(100vw - 32px))" }}>
        <DialogBody>
          <DialogTitle>Authorize {consentResource}</DialogTitle>
          <DialogContent>
            {consentBusy
              ? <Spinner size="small" label="Waiting for Microsoft sign-in" />
              : "Account permission is required for this service."}
          </DialogContent>
          <DialogActions>
            <Button appearance="secondary" disabled={consentBusy} onClick={cancelFoundryConsent}>
              Cancel
            </Button>
            <Button appearance="primary" icon={<OpenRegular />} disabled={consentBusy} onClick={handleContinueAuthorization}>
              Continue
            </Button>
          </DialogActions>
        </DialogBody>
      </DialogSurface>
    </Dialog>

    <Dialog open={confirmDelete !== null} onOpenChange={(_, d) => { if (!d.open) setConfirmDelete(null); }}>
      <DialogSurface>
        <DialogBody>
          <DialogTitle>{confirmDelete === "partial" ? "Delete partial workspace?" : "Delete workspace?"}</DialogTitle>
          <DialogContent>
            {confirmDelete === "partial"
              ? "This removes the partially created workspace and everything provisioned so far, so you can start clean. This can't be undone."
              : "This permanently deletes the Fabric workspace and every item in it. This can't be undone."}
          </DialogContent>
          <DialogActions>
            <Button appearance="secondary" disabled={cleaning} onClick={() => setConfirmDelete(null)}>
              Cancel
            </Button>
            <Button
              appearance="primary"
              disabled={cleaning}
              onClick={async () => {
                const which = confirmDelete;
                if (which === "full") await handleCleanup();
                else if (which === "partial") await handlePartialCleanup();
                setConfirmDelete(null);
              }}
            >
              {cleaning ? "Deleting…" : "Delete"}
            </Button>
          </DialogActions>
        </DialogBody>
      </DialogSurface>
    </Dialog>

    {previewFileName && (
      <div
        className={styles.modalBackdrop}
        onClick={(e) => { if (e.target === e.currentTarget) setPreviewFileName(null); }}
      >
        <div className={styles.modalPanel}>
          {/* Header */}
          <div className={styles.modalHeader}>
            <div className={styles.modalHeaderLeft}>
              <TableRegular fontSize={20} style={{ color: "#8b949e", flexShrink: 0 }} />
              <Text weight="semibold" size={400} style={{ color: "#e6edf3", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                {previewFileName}
              </Text>
              {demo.sampleData.find(d => d.fileName === previewFileName) && (
                <Caption1 style={{ color: "#8b949e", whiteSpace: "nowrap" }}>
                  · {demo.sampleData.find(d => d.fileName === previewFileName)!.rows.toLocaleString()} rows
                </Caption1>
              )}
            </div>
            <Button
              appearance="subtle"
              size="small"
              icon={<span style={{ fontSize: 16 }}>✕</span>}
              onClick={() => setPreviewFileName(null)}
              aria-label="Close preview"
            />
          </div>

          {/* Body */}
          <div className={styles.modalBody}>
            {/* Sidebar - file list */}
            <div className={styles.modalSidebar}>
              {demo.sampleData.map((dataset) => {
                const isActive = previewFileName === dataset.fileName;
                return (
                  <div
                    key={dataset.fileName}
                    className={`${styles.modalSidebarItem}${isActive ? ` ${styles.modalSidebarItemActive}` : ""}`}
                    onClick={() => void handlePreviewDataset(dataset.fileName)}
                  >
                    <Text weight={isActive ? "semibold" : "regular"} size={200} style={{ color: isActive ? "#e6edf3" : "#8b949e", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                      {dataset.fileName}
                    </Text>
                    <Caption1 style={{ color: "#484f58" }}>{dataset.rows.toLocaleString()} rows</Caption1>
                  </div>
                );
              })}
            </div>

            {/* Main - table */}
            <div className={styles.modalMain}>
              {(() => {
                const loading = previewLoadingFile === previewFileName;
                const preview = datasetPreviews[previewFileName];
                const previewError = previewErrors[previewFileName];
                const dataset = demo.sampleData.find(d => d.fileName === previewFileName);

                if (loading) return (
                  <div style={{ display: "flex", alignItems: "center", gap: 10, padding: "20px 24px", color: "#8b949e" }}>
                    <Spinner size="tiny" /><Caption1>Loading preview…</Caption1>
                  </div>
                );
                if (previewError) return (
                  <div style={{ padding: "16px 24px" }}>
                    <MessageBar intent="error"><MessageBarBody>{previewError}</MessageBarBody></MessageBar>
                  </div>
                );
                if (!preview) return (
                  <div style={{ padding: "20px 24px", color: "#8b949e" }}>
                    <Caption1>No data loaded yet.</Caption1>
                  </div>
                );
                if (preview.columns.length === 0 || preview.rows.length === 0) return (
                  <div style={{ padding: "20px 24px", color: "#8b949e" }}>
                    <Caption1>No preview rows available for this dataset.</Caption1>
                  </div>
                );
                return (
                  <>
                    <div className={styles.modalMeta}>
                      <Caption1>
                        Showing {preview.shownRows.toLocaleString()} of {(preview.totalRows ?? dataset?.rows ?? 0).toLocaleString()} rows · {preview.columns.length} columns
                      </Caption1>
                    </div>
                    <div className={styles.modalTableWrap}>
                      <table className={styles.modalTable}>
                        <thead>
                          <tr>
                            {preview.columns.map((col) => (
                              <th key={col} className={styles.modalTh} title={col}>{col}</th>
                            ))}
                          </tr>
                        </thead>
                        <tbody>
                          {preview.rows.map((row, i) => (
                            <tr key={i}>
                              {preview.columns.map((col) => {
                                const val = row[col] ?? "";
                                return <td key={col} className={styles.modalTd} title={val}>{val}</td>;
                              })}
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </>
                );
              })()}
            </div>
          </div>
        </div>
      </div>
    )}
    </>
  );
}
