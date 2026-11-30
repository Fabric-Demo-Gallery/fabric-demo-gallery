export type AuthoringStatus =
  | "designing" | "review" | "approved" | "preparing" | "blocked" | "ready"
  | "deploying" | "deployed" | "failed" | "cancelled" | "interrupted";

export interface ArchitectureItem {
  id: string;
  name: string;
  item_type: string;
  purpose: string;
  depends_on: string[];
  agent: string;
}

export interface Architecture {
  title: string;
  summary: string;
  requirements: string[];
  items: ArchitectureItem[];
  data_design: string;
  expected_results: string[];
  assumptions: string[];
  prerequisites: string[];
  cost_notes: string[];
  blockers: string[];
}

export interface ArchitectureRevision {
  number: number;
  architecture: Architecture;
  fingerprint: string;
  request: string;
  change_summary: string;
  agents: string[];
  created_at: string;
}

export interface AuthoringBuild {
  id: string;
  revision: number;
  package: {
    architecture_fingerprint: string;
    artifacts: {
      path: string;
      item_id: string;
      kind: "notebook" | "python" | "kql" | "definition" | "data" | "presenter";
      content: string;
    }[];
    presenter_steps: string[];
  };
  fingerprint: string;
  checks: { name: string; status: "passed" | "failed" | "unavailable"; detail: string }[];
  created_at: string;
}

export interface AuthoringExecution {
  id: string;
  kind: "validation" | "deploy";
  revision: number;
  architecture: Architecture;
  architecture_fingerprint: string;
  package_fingerprint: string;
  build_id: string | null;
  operation_id: string | null;
  workspace_name: string;
  workspace_id: string | null;
  capacity_id: string;
  items: Record<string, Record<string, unknown>>;
  status: "pending" | "running" | "verifying" | "cleaning" | "completed" | "failed"
    | "cancelled" | "interrupted" | "cleanup_failed" | "uncertain";
  create_attempted: boolean;
  workspace_owned: boolean;
  cleaned: boolean;
  error: string | null;
  evidence: string[];
  job_id: string | null;
  created_at: string;
  finished_at: string | null;
}

export interface AuthoringProject {
  id: string;
  brief: string;
  status: AuthoringStatus;
  revisions: ArchitectureRevision[];
  current_revision: ArchitectureRevision | null;
  approval: { revision: number; fingerprint: string; approved_at: string } | null;
  operation_id: string | null;
  operation_kind: "design" | "prepare" | "deploy" | null;
  progress: { role: string; status: "running" | "completed" | "failed"; detail: string; at: string }[];
  error: string | null;
  model_calls: number;
  model_tokens: number;
  created_at: string;
  updated_at: string;
  build: AuthoringBuild | null;
  executions: AuthoringExecution[];
  deployment_job_id?: string | null;
  can_deploy: boolean;
}

export interface AuthoringSummary {
  id: string;
  title: string;
  brief: string;
  status: AuthoringStatus;
  revision: number;
  created_at: string;
  updated_at: string;
}

export const authoringStatusLabels: Record<AuthoringStatus, string> = {
  designing: "Designing architecture",
  review: "Ready for review",
  approved: "Architecture approved",
  preparing: "Preparing package",
  blocked: "Blocked",
  ready: "Package ready",
  deploying: "Deployment in progress",
  deployed: "Deployed",
  failed: "Failed",
  cancelled: "Cancelled",
  interrupted: "Interrupted",
};

export function isAuthoringActive(project: AuthoringProject): boolean {
  return ["designing", "approved", "preparing", "deploying"].includes(project.status);
}

export function isCurrentRevision(project: AuthoringProject, revision: ArchitectureRevision | null): boolean {
  return !!revision && revision.number === project.current_revision?.number &&
    revision.fingerprint === project.current_revision.fingerprint;
}

export function canReviseArchitecture(project: AuthoringProject, revision: ArchitectureRevision | null): boolean {
  return isCurrentRevision(project, revision) && project.operation_kind !== "deploy" &&
    (["approved", "preparing"].includes(project.status) || (!isAuthoringActive(project) && !project.operation_id));
}

export function canApproveArchitecture(project: AuthoringProject, revision: ArchitectureRevision | null): boolean {
  return canReviseArchitecture(project, revision) && project.status === "review" &&
    revision!.architecture.blockers.length === 0 && architectureIssues(revision!.architecture.items).length === 0;
}

export function hasCurrentBuild(project: AuthoringProject): boolean {
  const revision = project.current_revision;
  const build = project.build;
  return !!revision && !!build && !!project.approval &&
    project.approval.revision === revision.number && project.approval.fingerprint === revision.fingerprint &&
    build.revision === revision.number && build.package.architecture_fingerprint === revision.fingerprint;
}

export function canDeployProject(project: AuthoringProject, revision: ArchitectureRevision | null): boolean {
  return project.can_deploy === true && project.status === "ready" && !project.operation_id &&
    isCurrentRevision(project, revision) && hasCurrentBuild(project) &&
    revision!.architecture.blockers.length === 0 && architectureIssues(revision!.architecture.items).length === 0 &&
    !!project.build!.id && !!project.build!.fingerprint &&
    project.build!.checks.length > 0 && project.build!.checks.every(check => check.status === "passed") &&
    !hasBlockingExecution(project);
}

function hasBlockingExecution(project: AuthoringProject): boolean {
  return project.executions?.some(run => ["pending", "running", "verifying", "cleaning"].includes(run.status) ||
    ((run.create_attempted || !!run.workspace_id) && !run.cleaned && (run.kind === "validation" || run.status !== "completed"))) ?? false;
}

export function architectureIssues(items: ArchitectureItem[]): string[] {
  const knownTypes = new Set([
    "Lakehouse", "Notebook", "Eventhouse", "KQLDatabase", "KQLQueryset", "KQLDashboard",
    "Eventstream", "DataPipeline", "SemanticModel", "Report", "Warehouse", "Reflex",
    "DataAgent", "Ontology", "Shortcut",
  ]);
  const issues: string[] = [];
  const byId = new Map(items.map(item => [item.id, item]));
  if (!items.length) issues.push("The architecture has no items.");
  if (byId.size !== items.length) issues.push("Architecture item IDs must be unique.");
  for (const item of items) {
    if (!item.id) issues.push("An architecture item has no ID.");
    if (!knownTypes.has(item.item_type)) issues.push(`Unsupported item type: ${item.item_type} (${item.name}).`);
    for (const dependency of item.depends_on) {
      if (!byId.has(dependency)) issues.push(`${item.name} has a missing dependency: ${dependency}.`);
    }
  }
  const visited = new Set<string>();
  const visiting = new Set<string>();
  function hasCycle(id: string): boolean {
    if (visiting.has(id)) return true;
    if (visited.has(id)) return false;
    visiting.add(id);
    for (const dependency of byId.get(id)?.depends_on || []) {
      if (byId.has(dependency) && hasCycle(dependency)) return true;
    }
    visiting.delete(id);
    visited.add(id);
    return false;
  }
  if (items.some(item => hasCycle(item.id))) issues.push("The architecture contains a circular dependency.");
  return issues;
}

export function canRetryAuthoring(project: AuthoringProject): boolean {
  return !project.operation_id && ["blocked", "failed", "cancelled", "interrupted"].includes(project.status);
}

export interface AuthoringTarget {
  workspaceName: string;
  capacityId: string;
}

export function isValidAuthoringWorkspaceName(value: string): boolean {
  return /^[A-Za-z0-9][A-Za-z0-9 _()-]{0,99}$/.test(value.trim());
}

export interface AuthoringDrafts {
  brief: string;
  requests: Record<string, string>;
  selectedId: string | null;
  jobs: Record<string, string>;
  targets: Record<string, AuthoringTarget>;
}

export function readAuthoringDrafts(value: string | null): AuthoringDrafts {
  const empty: AuthoringDrafts = { brief: "", requests: {}, selectedId: null, jobs: {}, targets: {} };
  if (!value) return empty;
  try {
    const parsed = JSON.parse(value);
    if (!parsed || typeof parsed !== "object") return empty;
    const strings = (entries: unknown): Record<string, string> => entries && typeof entries === "object" && !Array.isArray(entries)
      ? Object.fromEntries(Object.entries(entries).filter(([, text]) => typeof text === "string")) : {};
    const targets: [string, AuthoringTarget][] = [];
    if (parsed.targets && typeof parsed.targets === "object") {
      for (const [id, target] of Object.entries(parsed.targets)) {
        if (target && typeof target === "object" && "workspaceName" in target && "capacityId" in target &&
          typeof target.workspaceName === "string" && typeof target.capacityId === "string") {
          targets.push([id, { workspaceName: target.workspaceName, capacityId: target.capacityId }]);
        }
      }
    }
    return {
      brief: typeof parsed.brief === "string" ? parsed.brief : "",
      requests: strings(parsed.requests),
      selectedId: typeof parsed.selectedId === "string" ? parsed.selectedId : null,
      jobs: strings(parsed.jobs),
      targets: Object.fromEntries(targets),
    };
  } catch {
    return empty;
  }
}

export function deploymentTokenNeeds(items: ArchitectureItem[]) {
  return {
    storage: items.some(item => ["Lakehouse", "Notebook", "Shortcut"].includes(item.item_type)),
    kusto: items.some(item => ["Eventhouse", "KQLDatabase", "KQLQueryset", "KQLDashboard"].includes(item.item_type)),
  };
}

export function canDownloadPackage(project: AuthoringProject): boolean {
  return canDeployProject(project, project.current_revision);
}

export function authoringSummary(project: AuthoringProject): AuthoringSummary {
  return {
    id: project.id,
    title: project.current_revision?.architecture.title || project.brief,
    brief: project.brief,
    status: project.status,
    revision: project.current_revision?.number || 0,
    created_at: project.created_at,
    updated_at: project.updated_at,
  };
}