import type { AuthoringProject, AuthoringSummary } from "./authoring";

const API_BASE = process.env.NEXT_PUBLIC_BACKEND_URL || "http://localhost:8000";
const PROJECTS = `${API_BASE}/api/authoring/projects`;

export class AuthoringApiError extends Error {
  constructor(message: string, public status: number) {
    super(message);
    this.name = "AuthoringApiError";
  }
}

export type RevisionIdentity = { revision: number; fingerprint: string };
export type AuthoringAction =
  | { kind: "revise"; body: RevisionIdentity & { request: string } }
  | { kind: "approve"; body: RevisionIdentity }
  | { kind: "retry" | "cancel"; body: Record<string, never> };

export interface AuthoringDeployment extends RevisionIdentity {
  build_id: string;
  package_fingerprint: string;
  workspace_name: string;
  capacity_id: string;
}

export interface AuthoringCapacity {
  id: string;
  displayName: string;
  sku: string;
  state: string;
}

export function pollAuthoringState<State>(
  load: (signal: AbortSignal) => Promise<State>,
  onData: (state: State) => void,
  onError: (error: unknown) => void,
  shouldContinue: (state: State) => boolean,
  interval: number,
): AbortController {
  const controller = new AbortController();
  let timer: ReturnType<typeof setTimeout> | undefined;
  controller.signal.addEventListener("abort", () => clearTimeout(timer), { once: true });
  async function poll() {
    if (controller.signal.aborted) return;
    try {
      const state = await load(controller.signal);
      if (controller.signal.aborted) return;
      onData(state);
      if (!controller.signal.aborted && shouldContinue(state)) timer = setTimeout(poll, interval);
    } catch (error) {
      if (!controller.signal.aborted) onError(error);
    }
  }
  void poll();
  return controller;
}

async function request(
  url: string,
  token: string,
  signal: AbortSignal,
  body?: object,
  headers?: Record<string, string>,
): Promise<Response> {
  const response = await fetch(url, {
    method: body === undefined ? "GET" : "POST",
    headers: {
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...(body === undefined ? {} : { "Content-Type": "application/json" }),
      ...headers,
    },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    signal,
    cache: "no-store",
  });
  if (!response.ok) {
    const payload: unknown = await response.json().catch(() => null);
    const detail = payload && typeof payload === "object" && "detail" in payload ? payload.detail : null;
    const fallback = response.status === 404
      ? "This project or the demo creation service is unavailable. Refresh the project list."
      : response.status === 409
      ? "The project changed on the server. Review the latest architecture before continuing."
      : response.status === 401
      ? "Your session needs attention. Sign in again, then retry."
      : `The request failed (HTTP ${response.status}).`;
    throw new AuthoringApiError(typeof detail === "string" ? detail : fallback, response.status);
  }
  return response;
}

function projectUrl(id: string): string {
  return `${PROJECTS}/${encodeURIComponent(id)}`;
}

export async function listAuthoringProjects(token: string, signal: AbortSignal): Promise<AuthoringSummary[]> {
  return (await request(PROJECTS, token, signal)).json();
}

export async function createAuthoringProject(token: string, brief: string, signal: AbortSignal): Promise<AuthoringProject> {
  return (await request(PROJECTS, token, signal, { brief })).json();
}

export async function getAuthoringProject(token: string, id: string, signal: AbortSignal): Promise<AuthoringProject> {
  return (await request(projectUrl(id), token, signal)).json();
}

export async function updateAuthoringProject(
  token: string, id: string, action: AuthoringAction, signal: AbortSignal,
): Promise<AuthoringProject> {
  return (await request(`${projectUrl(id)}/${action.kind}`, token, signal, action.body)).json();
}

export async function downloadAuthoringPackage(token: string, id: string, signal: AbortSignal): Promise<Blob> {
  const response = await request(`${projectUrl(id)}/package`, token, signal);
  if (!response.headers.get("Content-Type")?.includes("application/zip")) {
    throw new Error("The server did not return a validated ZIP package.");
  }
  return response.blob();
}

export async function deployAuthoringProject(
  token: string,
  id: string,
  deployment: AuthoringDeployment,
  tokens: { storage?: string; kusto?: string },
  signal: AbortSignal,
): Promise<{ job_id: string }> {
  const response = await request(`${projectUrl(id)}/deploy`, token, signal, deployment, {
    ...(tokens.storage ? { "X-Storage-Token": tokens.storage } : {}),
    ...(tokens.kusto ? { "X-Kusto-Token": tokens.kusto } : {}),
  });
  const result = await response.json();
  if (typeof result?.job_id !== "string" || !result.job_id) {
    throw new Error("The server did not return a deployment job ID. Check Monitoring before retrying.");
  }
  return result;
}

export async function listAuthoringCapacities(token: string, signal: AbortSignal): Promise<AuthoringCapacity[]> {
  if (!token) throw new Error("Sign in with a Fabric account to load capacities.");
  const response = await fetch("https://api.fabric.microsoft.com/v1/capacities", {
    headers: { Authorization: `Bearer ${token}` }, signal, cache: "no-store",
  });
  if (!response.ok) {
    throw new AuthoringApiError(
      `Could not load Fabric capacities (HTTP ${response.status}). Your account needs capacity access and Capacity.Read.All consent.`,
      response.status,
    );
  }
  const data = await response.json();
  if (!Array.isArray(data.value)) throw new Error("Fabric returned an unreadable capacity list.");
  return data.value.filter((capacity: AuthoringCapacity) => capacity.state === "Active");
}