import { FABBY_MESSAGE_LIMIT } from "./fabby";
import type { FabbyMessage, FabbyReply } from "./fabby";
import { readDeploymentError } from "./deploymentErrors";

const API_BASE = process.env.NEXT_PUBLIC_BACKEND_URL || "http://localhost:8000";

export async function chatWithFabby(
  token: string,
  messages: FabbyMessage[],
  page: string,
  signal: AbortSignal,
): Promise<FabbyReply> {
  const res = await fetch(`${API_BASE}/api/fabby/chat`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: JSON.stringify({ messages, page }),
    signal,
    cache: "no-store",
  });
  if (!res.ok) {
    const fallback = res.status === 401
      ? "Your session needs attention. Sign out and sign in again, then retry."
      : res.status === 429
      ? "Fabby is receiving too many requests. Wait a minute, then retry."
      : "Fabby couldn't answer right now. Please try again.";
    const body: unknown = await res.json().catch(() => null);
    const detail = body && typeof body === "object" && "detail" in body ? body.detail : null;
    throw new Error(typeof detail === "string" ? detail : fallback);
  }
  const body: unknown = await res.json();
  if (
    !body || typeof body !== "object" ||
    !("reply" in body) || typeof body.reply !== "string" || !body.reply.trim() || body.reply.length > FABBY_MESSAGE_LIMIT ||
    !("sources" in body) || !Array.isArray(body.sources) ||
    !body.sources.every((source: unknown) =>
      source !== null && typeof source === "object" &&
      "title" in source && typeof source.title === "string" &&
      "url" in source && typeof source.url === "string"
    )
  ) {
    throw new Error("Fabby returned an unreadable answer. Please try again.");
  }
  return { reply: body.reply, sources: body.sources };
}

// The public Usage dashboard reads aggregate-only stats (no PII). Deployment
// history lives in a per-backend JSONL on each App Service's disk, so the dev
// site points its stats fetch at a dedicated backend (defaults to API_BASE)
// to surface the real, pre-existing aggregates instead of an empty dev store.
const STATS_API_BASE = process.env.NEXT_PUBLIC_STATS_BACKEND_URL || API_BASE;

export interface Demo {
  id: string;
  industry: string;
  title: string;
  description: string;
  estimatedTime: string;
  icon: string;
  items: { type: string; name: string }[];
}

export interface DemoDetail {
  id: string;
  industry: string;
  title: string;
  description: string;
  longDescription: string;
  icon: string;
  estimatedTime: string;
  prerequisites: string[];
  architecture: { pattern: string; layers: string[] };
  sampleData: { fileName: string; description: string; format: string; rows: number }[];
  fabricItems: {
    type: string;
    name: string;
    description: string;
    definitionPath?: string;
    order?: number;
  }[];
}

export interface DatasetPreview {
  fileName: string;
  columns: string[];
  rows: Record<string, string>[];
  shownRows: number;
  totalRows?: number;
}

export interface Workspace {
  id: string;
  displayName: string;
  capacityId: string | null;
}

export interface DeploymentStep {
  name: string;
  description: string;
  status: "pending" | "running" | "completed" | "failed";
  detail: string | null;
  itemId: string | null;
}

export async function fetchDemos(): Promise<Demo[]> {
  const res = await fetch(`${API_BASE}/api/demos`);
  if (!res.ok) throw new Error("Failed to fetch demos");
  return res.json();
}

export async function fetchDemo(id: string): Promise<DemoDetail> {
  const res = await fetch(`${API_BASE}/api/demos/${id}`);
  if (!res.ok) throw new Error("Failed to fetch demo");
  return res.json();
}

export async function fetchDatasetPreview(
  demoId: string,
  fileName: string
): Promise<DatasetPreview> {
  const res = await fetch(
    `${API_BASE}/api/demos/${encodeURIComponent(demoId)}/data/${encodeURIComponent(fileName)}/preview`
  );
  if (!res.ok) {
    let message = "Failed to fetch dataset preview";
    try {
      const body = await res.json();
      if (body?.detail) message = body.detail;
    } catch {
      // Keep the generic message if the backend did not return JSON.
    }
    throw new Error(message);
  }
  return res.json();
}

export interface UsageOutcomeDetail {
  started: number;
  completed: number;
  failed: number;
  cancelled: number;
  success_rate: number | null;
  median_duration_s: number | null;
}

export interface UsageRecentEvent {
  ts: string;
  event: string;
  demo_id: string;
  scenario_id: string;
  user: string;
  duration_s?: number;
  /** deploy_failed only: fault domain classified server-side from the full
   * error text ("user" = input/tenant/quota issue, "app" = product/platform). */
  fault?: "user" | "app";
  /** deploy_failed only: truncated error message + the step that failed. */
  error?: string;
  failed_step?: string;
}

export interface UsageStats {
  total_deployments: number;
  total_views?: number;
  views_by_demo?: Record<string, number>;
  distinct_users: number;
  distinct_users_7d?: number;
  distinct_users_30d?: number;
  by_demo: Record<string, number>;
  by_scenario: Record<string, number>;
  demo_detail?: Record<string, UsageOutcomeDetail>;
  scenario_detail?: Record<string, UsageOutcomeDetail>;
  outcomes: Record<string, number>;
  success_rate: number | null;
  median_duration_s: number | null;
  duration_percentiles_s?: Record<string, number | null>;
  per_day: Record<string, number>;
  by_hour_utc?: Record<string, number>;
  by_weekday?: Record<string, number>;
  recent?: UsageRecentEvent[];
}

export async function fetchStats(): Promise<UsageStats> {
  // The failure-detail secret is baked in ONLY for the internal dev-dashboard
  // build (set at build time, never in .env files) - public builds send no
  // header and the API omits error text entirely.
  const detailSecret = process.env.NEXT_PUBLIC_STATS_DETAIL_SECRET;
  const res = await fetch(`${STATS_API_BASE}/api/stats`, {
    cache: "no-store",
    ...(detailSecret ? { headers: { "X-Stats-Detail": detailSecret } } : {}),
  });
  if (!res.ok) throw new Error("Failed to fetch usage stats");
  return res.json();
}
/** Fire-and-forget anonymous page-view beacon for usage analytics. */
export function recordDemoView(demoId: string): void {
  try {
    void fetch(`${API_BASE}/api/stats/view`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ demo_id: demoId }),
      keepalive: true,
    }).catch(() => { /* analytics must never affect the page */ });
  } catch { /* ignore */ }
}
/** Fire-and-forget auth-failure beacon - anonymous error code only (no PII), so
 * sign-in/consent breakage is visible in analytics instead of silent.
 * opts.detail carries the raw MSAL/AADSTS message (sanitized + truncated
 * server-side, private sinks only); opts.stage "deploy" marks failures that
 * killed a deploy before the backend was ever called - recorded as a distinct
 * deploy_auth_failed event so client-side auth failures are never invisible. */
export function recordAuthError(
  code: string,
  scenarioId?: string,
  opts?: { detail?: string; stage?: "deploy" },
): void {
  try {
    void fetch(`${API_BASE}/api/stats/auth-error`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        code,
        ...(scenarioId ? { scenario_id: scenarioId } : {}),
        ...(opts?.detail ? { detail: opts.detail.slice(0, 1000) } : {}),
        ...(opts?.stage ? { stage: opts.stage } : {}),
      }),
      keepalive: true,
    }).catch(() => { /* analytics must never affect the page */ });
  } catch { /* ignore */ }
}
export async function fetchWorkspaces(token: string): Promise<Workspace[]> {
  const res = await fetch(`${API_BASE}/api/workspaces`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  if (!res.ok) throw new Error("Failed to fetch workspaces");
  return res.json();
}

export function startDeployment(
  token: string,
  demoId: string,
  options: {
    workspaceName?: string;
    workspaceId?: string;
    capacityId?: string;
  },
  onStep: (step: DeploymentStep) => void,
  onPlan: (steps: DeploymentStep[]) => void,
  onError: (message: string) => void,
  onDone: () => void
): () => void {
  const controller = new AbortController();

  (async () => {
    try {
      const res = await fetch(`${API_BASE}/api/deploy/${demoId}`, {
        method: "POST",
        headers: {
          Authorization: `Bearer ${token}`,
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          demo_id: demoId,
          workspace_name: options.workspaceName,
          workspace_id: options.workspaceId,
          capacity_id: options.capacityId,
        }),
        signal: controller.signal,
      });

      if (!res.ok) {
        onError(`Deployment failed: ${res.statusText}`);
        return;
      }

      const reader = res.body?.getReader();
      const decoder = new TextDecoder();
      if (!reader) return;

      let buffer = "";
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });

        const lines = buffer.split("\n");
        buffer = lines.pop() || "";

        for (const line of lines) {
          if (line.startsWith("data: ")) {
            const data = JSON.parse(line.slice(6));
            // Check the event type from the preceding event: line
            onStep(data);
          } else if (line.startsWith("event: plan")) {
            // Next data line will be the plan
          } else if (line.startsWith("event: error")) {
            // Next data line will be the error
          }
        }
      }
      onDone();
    } catch (e: unknown) {
      if (e instanceof Error && e.name !== "AbortError") {
        onError(e.message);
      }
    }
  })();

  return () => controller.abort();
}

export async function teardownDeployment(
  token: string,
  workspaceId: string
): Promise<void> {
  const res = await fetch(`${API_BASE}/api/deploy/${workspaceId}`, {
    method: "DELETE",
    headers: { Authorization: `Bearer ${token}` },
  });
  if (!res.ok) throw new Error("Failed to teardown deployment");
}

// ── Azure subscription / resource group helpers ──────────────────────────────

export interface AzureSubscription {
  id: string;
  displayName: string;
}

export interface AzureResourceGroup {
  name: string;
  location: string;
}

export async function fetchSubscriptions(
  managementToken: string
): Promise<AzureSubscription[]> {
  const res = await fetch(`${API_BASE}/api/azure/subscriptions`, {
    headers: { "X-Management-Token": managementToken },
  });
  if (!res.ok) throw new Error(`Failed to fetch subscriptions: ${res.statusText}`);
  return res.json();
}

export async function fetchResourceGroups(
  managementToken: string,
  subscriptionId: string
): Promise<AzureResourceGroup[]> {
  const res = await fetch(
    `${API_BASE}/api/azure/resource-groups?subscriptionId=${encodeURIComponent(subscriptionId)}`,
    { headers: { "X-Management-Token": managementToken } }
  );
  if (!res.ok) throw new Error(`Failed to fetch resource groups: ${res.statusText}`);
  return res.json();
}

export interface AzureLocation {
  name: string;
  displayName: string;
}

export async function fetchLocations(
  managementToken: string,
  subscriptionId: string
): Promise<AzureLocation[]> {
  const res = await fetch(
    `${API_BASE}/api/azure/locations?subscriptionId=${encodeURIComponent(subscriptionId)}`,
    { headers: { "X-Management-Token": managementToken } }
  );
  if (!res.ok) throw new Error(`Failed to fetch regions: ${res.statusText}`);
  return res.json();
}

// ── Deployment scenario helpers ──────────────────────────────────────────────

export interface ScenarioAzureParam {
  name: string;
  label: string;
  type: string;
  required: boolean;
  default?: string | boolean;
  description?: string;
  validation?: string;
}

export interface ScenarioInfo {
  id: string;
  title: string;
  description: string;
  estimatedTime: string;
  tags: string[];
  enabled: boolean;
  requiresAzure: boolean;
  azureParams: ScenarioAzureParam[];
  feature?: string;
  /** Scenario-specific "What to show next" pointers shown after a successful
   *  deploy. When set, these override the demo-level post-deploy guidance. */
  postDeploy?: { label: string; detail: string }[];
  /** Tenant/capacity requirements shown in the deploy panel before deploying. */
  prerequisites?: string[];
}

export async function fetchScenarios(demoId: string): Promise<ScenarioInfo[]> {
  const res = await fetch(`${API_BASE}/api/demos/${encodeURIComponent(demoId)}/scenarios`);
  if (!res.ok) return [];
  return res.json();
}
// ── Job-based deployment API ────────────────────────────────────────

export interface JobSummary {
  job_id: string;
  demo_id: string;
  workspace_name: string;
  scenario_id: string | null;
  status: "pending" | "running" | "completed" | "failed" | "cancelled";
  created_at: string;
  updated_at: string;
  workspace_id: string | null;
  /** Azure resources the job owns (AI agent packs: subscription, resource group, portalUrl). */
  azure_resources?: Record<string, string> | null;
  error: string | null;
  step_summary: {
    total: number;
    completed: number;
    failed: number;
    running: number;
  };
}

export interface JobDetail extends JobSummary {
  steps: DeploymentStep[];
}

export async function createJob(
  token: string,
  storageToken: string,
  params: {
    demoId: string;
    workspaceName?: string;
    capacityId?: string;
  }
): Promise<{ job_id: string }> {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    Authorization: `Bearer ${token}`,
  };
  if (storageToken) {
    headers["X-Storage-Token"] = storageToken;
  }
  const res = await fetch(`${API_BASE}/api/jobs`, {
    method: "POST",
    headers,
    body: JSON.stringify({
      demo_id: params.demoId,
      workspace_name: params.workspaceName,
      capacity_id: params.capacityId || undefined,
    }),
  });
  if (!res.ok) {
    throw new Error(await readDeploymentError(res));
  }
  return res.json();
}

export async function getJobs(token: string): Promise<JobSummary[]> {
  const res = await fetch(`${API_BASE}/api/jobs`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  if (!res.ok) throw new Error(await readDeploymentError(res));
  return res.json();
}

export async function getJob(
  token: string,
  jobId: string
): Promise<JobDetail> {
  const res = await fetch(`${API_BASE}/api/jobs/${jobId}`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  if (!res.ok) throw new Error(await readDeploymentError(res));
  return res.json();
}

export async function deleteJobWorkspace(
  token: string,
  jobId: string,
  managementToken?: string
): Promise<void> {
  const headers: Record<string, string> = { Authorization: `Bearer ${token}` };
  // Lets the backend also delete Azure resources the deploy provisioned
  // (mirroring SQL server, Foundry account, AI Search service).
  if (managementToken) headers["X-Management-Token"] = managementToken;
  const res = await fetch(`${API_BASE}/api/jobs/${jobId}/workspace`, {
    method: "DELETE",
    headers,
  });
  if (!res.ok) {
    const text = await res.text();
    throw new Error(`Failed to delete workspace: ${text.slice(0, 200)}`);
  }
}

// Cancel a running/pending job (clears a stuck deployment from the list). Does
// NOT delete any workspace - use deleteJobWorkspace for that.
export async function cancelJob(token: string, jobId: string): Promise<void> {
  const res = await fetch(`${API_BASE}/api/jobs/${jobId}`, {
    method: "DELETE",
    headers: { Authorization: `Bearer ${token}` },
  });
  if (!res.ok) {
    const text = await res.text();
    throw new Error(`Failed to cancel deployment: ${text.slice(0, 200)}`);
  }
}

// ── AI agent packs (Foundry agents in the user's subscription) ─────────────

export const AI_AGENTS_SCENARIO = "ai-agents";

export interface AgentPackInfo {
  id: string;
  industry: string;
  title: string;
  regions: string[];
  defaultRegion: string;
  agents: { id: string; title: string }[];
}

async function apiError(res: Response): Promise<string> {
  const body: unknown = await res.json().catch(() => null);
  const detail = body && typeof body === "object" && "detail" in body ? body.detail : null;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) return detail.map((d) => (d && typeof d === "object" && "msg" in d ? String(d.msg) : String(d))).join("; ");
  return `Request failed (${res.status})`;
}

export async function fetchAgentPacks(): Promise<AgentPackInfo[]> {
  const res = await fetch(`${API_BASE}/api/agent-packs`);
  if (!res.ok) throw new Error("Failed to load the AI agent catalog");
  return res.json();
}

export async function deployAgentPack(
  token: string,
  tokens: { management: string; agent: string },
  packId: string,
  body: { subscription_id: string; location: string }
): Promise<{ job_id: string; resource_group: string }> {
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (token) headers["Authorization"] = `Bearer ${token}`;
  if (tokens.management) headers["X-Management-Token"] = tokens.management;
  if (tokens.agent) headers["X-Agent-Token"] = tokens.agent;
  const res = await fetch(`${API_BASE}/api/agent-packs/${encodeURIComponent(packId)}/deploy`, {
    method: "POST",
    headers,
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error(await apiError(res));
  return res.json();
}

/** Delete the resource group an agent pack deployment created. */
export async function deleteAgentPackResources(
  token: string,
  jobId: string,
  managementToken?: string
): Promise<void> {
  const headers: Record<string, string> = {};
  if (token) headers["Authorization"] = `Bearer ${token}`;
  if (managementToken) headers["X-Management-Token"] = managementToken;
  const res = await fetch(`${API_BASE}/api/agent-packs/jobs/${encodeURIComponent(jobId)}/resources`, {
    method: "DELETE",
    headers,
  });
  if (!res.ok) throw new Error(await apiError(res));
}

// ── Agent pack live demo: incident workflow, plant system, evaluations ──────

export interface PackTokens {
  /** Gallery sign-in (Fabric) token - identifies the job owner. */
  token: string;
  management?: string;
  agent?: string;
}

export interface IncidentStep {
  id: string;
  title: string;
  agent: string;
  status: "pending" | "running" | "waiting" | "completed" | "failed" | "skipped";
  output?: string | null;
  data?: Record<string, unknown> | null;
  error?: string;
}

export interface WorkOrderDraft {
  machine_id: string;
  priority: string;
  title: string;
  description: string;
}

export interface IncidentReport {
  incident_id: string;
  triage: Record<string, unknown>;
  diagnosis: string;
  inspection: string;
  work_order: string;
  handover: string;
}

export interface IncidentStatus {
  incidentId: string;
  status: string;
  startedAt?: string;
  endedAt?: string;
  steps: IncidentStep[];
  awaitingApproval: boolean;
  draft?: WorkOrderDraft | null;
  report?: IncidentReport | null;
}

export interface PlantBoard {
  workOrders: { id: string; machine_id: string; priority: string; title: string; description: string; status: string; requested_by: string; created_at: string }[];
  qualityHolds: { id: string; batch_id: string; machine_id: string; production_line: string; product: string; reason: string; status: string; requested_by: string; created_at: string }[];
}

export interface EvaluationResult {
  agent: string;
  title: string;
  status: string;
  reportUrl: string;
  queries: number;
  criteria: { name: string; average: number | null; scale: number; passed: number; scored: number }[];
  error?: string;
}

function packHeaders(t: PackTokens, json = false): Record<string, string> {
  const headers: Record<string, string> = {};
  if (json) headers["Content-Type"] = "application/json";
  if (t.token) headers["Authorization"] = `Bearer ${t.token}`;
  if (t.management) headers["X-Management-Token"] = t.management;
  if (t.agent) headers["X-Agent-Token"] = t.agent;
  return headers;
}

async function packRequest<T>(t: PackTokens, jobId: string, path: string, method = "GET", body?: unknown): Promise<T> {
  const res = await fetch(`${API_BASE}/api/agent-packs/jobs/${encodeURIComponent(jobId)}/${path}`, {
    method,
    headers: packHeaders(t, body !== undefined),
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  if (!res.ok) throw new Error(await apiError(res));
  return res.json();
}

export function startIncident(
  t: PackTokens,
  jobId: string,
  body: { line: string; shift: string; date: string; photo: string }
): Promise<{ incidentId: string }> {
  return packRequest(t, jobId, "incidents", "POST", body);
}

export function getIncident(t: PackTokens, jobId: string, incidentId: string): Promise<IncidentStatus> {
  return packRequest(t, jobId, `incidents/${encodeURIComponent(incidentId)}`);
}

export function decideIncident(
  t: PackTokens,
  jobId: string,
  incidentId: string,
  body: { decision: "approved" | "rejected"; comment: string }
): Promise<{ status: string }> {
  return packRequest(t, jobId, `incidents/${encodeURIComponent(incidentId)}/decision`, "POST", body);
}

export function getPlantBoard(t: PackTokens, jobId: string): Promise<PlantBoard> {
  return packRequest(t, jobId, "board");
}

export function getEvaluations(t: PackTokens, jobId: string): Promise<EvaluationResult[]> {
  return packRequest(t, jobId, "evaluations");
}

export function rerunEvaluations(t: PackTokens, jobId: string): Promise<{ started: number }> {
  return packRequest(t, jobId, "evaluations", "POST", {});
}

// ── Live Eventstream replay (Real-Time Intelligence demo) ────────────────────

export interface StreamSession {
  sessionId: string;
  demoId: string;
  tableName: string;
  sent: number;
  running: boolean;
  error: string;
  startedAt: string;
}

export async function startLiveStream(params: {
  demoId: string;
  scenarioId?: string;
  connectionString: string;
  interval?: number;
  batchSize?: number;
}): Promise<StreamSession> {
  const res = await fetch(`${API_BASE}/api/stream/start`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      demoId: params.demoId,
      scenarioId: params.scenarioId || "real-time-intelligence",
      connectionString: params.connectionString,
      interval: params.interval ?? 1.0,
      batchSize: params.batchSize ?? 5,
    }),
  });
  if (!res.ok) {
    const text = await res.text();
    let msg = text.slice(0, 300);
    try {
      msg = JSON.parse(text).detail || msg;
    } catch {
      /* keep raw text */
    }
    throw new Error(msg);
  }
  return res.json();
}

export async function stopLiveStream(sessionId: string): Promise<void> {
  const res = await fetch(`${API_BASE}/api/stream/stop`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ sessionId }),
  });
  if (!res.ok) throw new Error("Failed to stop live stream");
}

export async function getStreamStatus(sessionId: string): Promise<StreamSession> {
  const res = await fetch(`${API_BASE}/api/stream/status/${encodeURIComponent(sessionId)}`);
  if (!res.ok) throw new Error("Failed to get stream status");
  return res.json();
}
