"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useAuth } from "./AuthProvider";
import {
  authoringSummary, canApproveArchitecture, canDeployProject, canDownloadPackage, canRetryAuthoring,
  canReviseArchitecture, deploymentTokenNeeds, isAuthoringActive, isValidAuthoringWorkspaceName, readAuthoringDrafts,
  type AuthoringProject, type AuthoringSummary, type AuthoringTarget,
} from "./authoring";
import {
  AuthoringApiError, createAuthoringProject, deployAuthoringProject, downloadAuthoringPackage,
  getAuthoringProject, listAuthoringProjects, pollAuthoringState, updateAuthoringProject,
  type AuthoringDeployment, type RevisionIdentity,
} from "./authoringApi";

export function useAuthoringWorkspace(accountId: string) {
  const { getFabricToken, getStorageToken, getKustoToken } = useAuth();
  const storageKey = `fdg.authoring.${accountId}`;
  const [drafts, setDrafts] = useState(() => readAuthoringDrafts(null));
  const [draftsLoaded, setDraftsLoaded] = useState(false);
  const [storedLocally, setStoredLocally] = useState(true);
  const [projects, setProjects] = useState<AuthoringSummary[]>([]);
  const [listLoading, setListLoading] = useState(true);
  const [listError, setListError] = useState<string | null>(null);
  const [unavailable, setUnavailable] = useState(false);
  const [project, setProject] = useState<AuthoringProject | null>(null);
  const [loading, setLoading] = useState(false);
  const [fresh, setFresh] = useState(false);
  const [refreshError, setRefreshError] = useState<string | null>(null);
  const [notice, setNotice] = useState<{ intent: "error" | "warning" | "success"; text: string } | null>(null);
  const [pending, setPending] = useState<string | null>(null);
  const [refreshVersion, setRefreshVersion] = useState(0);
  const [listVersion, setListVersion] = useState(0);
  const pollController = useRef<AbortController | null>(null);
  const actionController = useRef<AbortController | null>(null);
  const busy = useRef(false);
  const selectedId = drafts.selectedId;

  useEffect(() => {
    try {
      const saved = readAuthoringDrafts(localStorage.getItem(storageKey));
      const projectId = new URLSearchParams(window.location.search).get("project");
      if (projectId && /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(projectId)) saved.selectedId = projectId;
      setDrafts(saved);
    } catch {
      setStoredLocally(false);
    }
    setDraftsLoaded(true);
    return () => {
      pollController.current?.abort();
      actionController.current?.abort();
    };
  }, [storageKey]);

  useEffect(() => {
    if (!draftsLoaded) return;
    try {
      localStorage.setItem(storageKey, JSON.stringify(drafts));
      setStoredLocally(true);
    } catch {
      setStoredLocally(false);
    }
  }, [drafts, draftsLoaded, storageKey]);

  const acceptProject = useCallback((incoming: AuthoringProject) => {
    setProject(incoming);
    setFresh(true);
    setProjects(current => [authoringSummary(incoming), ...current.filter(entry => entry.id !== incoming.id)]);
  }, []);

  useEffect(() => {
    if (!draftsLoaded) return;
    setListLoading(true);
    const controller = pollAuthoringState(
      async signal => {
        const token = await getFabricToken({ interactive: false, allowRedirect: false });
        signal.throwIfAborted();
        return listAuthoringProjects(token, signal);
      },
      summaries => {
        setProjects(summaries);
        setListError(null);
        setUnavailable(false);
        setListLoading(false);
      },
      error => {
        setListError(error instanceof Error ? error.message : "Could not load saved projects.");
        setUnavailable(error instanceof AuthoringApiError && error.status === 404);
        setListLoading(false);
      },
      summaries => summaries.some(summary => ["designing", "approved", "preparing", "deploying"].includes(summary.status)),
      10000,
    );
    return () => controller.abort();
  }, [draftsLoaded, listVersion, getFabricToken]);

  useEffect(() => {
    if (!draftsLoaded || !selectedId || pending) return;
    setLoading(true);
    const controller = pollAuthoringState(
      async signal => {
        const token = await getFabricToken({ interactive: false, allowRedirect: false });
        signal.throwIfAborted();
        return getAuthoringProject(token, selectedId, signal);
      },
      incoming => {
        acceptProject(incoming);
        setRefreshError(null);
        setLoading(false);
      },
      error => {
        setFresh(false);
        setRefreshError(error instanceof Error ? error.message : "Project updates stopped. Refresh to reconnect.");
        setLoading(false);
      },
      isAuthoringActive,
      2500,
    );
    pollController.current = controller;
    return () => controller.abort();
  }, [draftsLoaded, selectedId, pending, refreshVersion, getFabricToken, acceptProject]);

  function selectProject(id: string | null) {
    if (busy.current) return;
    pollController.current?.abort();
    setProject(null);
    setFresh(false);
    setRefreshError(null);
    setNotice(null);
    setLoading(!!id);
    setDrafts(current => ({ ...current, selectedId: id }));
    setRefreshVersion(version => version + 1);
  }

  function refresh() {
    if (busy.current) return;
    pollController.current?.abort();
    setFresh(false);
    setRefreshVersion(version => version + 1);
    setListVersion(version => version + 1);
  }

  async function perform(kind: string, operation: (token: string, signal: AbortSignal) => Promise<void>) {
    if (busy.current) return;
    busy.current = true;
    pollController.current?.abort();
    const controller = new AbortController();
    actionController.current = controller;
    setPending(kind);
    setFresh(false);
    setNotice(null);
    try {
      const token = await getFabricToken({ allowRedirect: false, forceRefresh: kind === "deploy" });
      if (!controller.signal.aborted) await operation(token, controller.signal);
    } catch (error) {
      if (controller.signal.aborted) return;
      if (error instanceof AuthoringApiError && error.status === 409 && selectedId) {
        try {
          const token = await getFabricToken({ interactive: false, allowRedirect: false });
          if (controller.signal.aborted) return;
          const incoming = await getAuthoringProject(token, selectedId, controller.signal);
          if (controller.signal.aborted) return;
          acceptProject(incoming);
          setNotice({ intent: "warning", text: `${error.message} The latest server state is now loaded. Review it before trying again.` });
        } catch (refreshFailure) {
          if (controller.signal.aborted) return;
          setFresh(false);
          setNotice({ intent: "error", text: `${error.message} Refresh failed: ${refreshFailure instanceof Error ? refreshFailure.message : "unavailable"}.` });
        }
      } else {
        const message = error instanceof Error ? error.message : "The request could not be completed.";
        const uncertainty = kind === "deploy" ? " Check Monitoring before retrying; a job may have been accepted."
          : kind === "create" ? " Refresh saved projects before creating another project." : "";
        setNotice({ intent: "error", text: message + uncertainty });
      }
    } finally {
      busy.current = false;
      if (!controller.signal.aborted) {
        setPending(null);
        setListVersion(version => version + 1);
      }
    }
  }

  async function create() {
    const brief = drafts.brief.trim();
    if (!brief || unavailable || listLoading || listError) return;
    await perform("create", async (token, signal) => {
      const incoming = await createAuthoringProject(token, brief, signal);
      if (signal.aborted) return;
      acceptProject(incoming);
      setDrafts(current => ({ ...current, selectedId: incoming.id }));
    });
  }

  async function revise(requestOverride?: string) {
    const revision = project?.current_revision;
    const request = project ? (requestOverride ?? drafts.requests[project.id])?.trim() : "";
    if (!project || !revision || !fresh || !request || !canReviseArchitecture(project, revision)) return;
    await perform("revise", async (token, signal) => {
      const incoming = await updateAuthoringProject(token, project.id, {
        kind: "revise", body: { revision: revision.number, fingerprint: revision.fingerprint, request },
      }, signal);
      if (signal.aborted) return;
      acceptProject(incoming);
      setDrafts(current => ({ ...current, requests: { ...current.requests, [project.id]: "" } }));
    });
  }

  async function approve(identity: RevisionIdentity) {
    const revision = project?.current_revision;
    if (!project || !revision || !fresh || drafts.requests[project.id]?.trim() ||
      !canApproveArchitecture(project, revision) || revision.number !== identity.revision || revision.fingerprint !== identity.fingerprint) return;
    await perform("approve", async (token, signal) => {
      const incoming = await updateAuthoringProject(token, project.id, { kind: "approve", body: identity }, signal);
      if (!signal.aborted) acceptProject(incoming);
    });
  }

  async function stopOrRetry(kind: "cancel" | "retry") {
    if (!project || !fresh || (kind === "retry" ? !canRetryAuthoring(project) : !isAuthoringActive(project))) return;
    await perform(kind, async (token, signal) => {
      const incoming = await updateAuthoringProject(token, project.id, { kind, body: {} }, signal);
      if (!signal.aborted) acceptProject(incoming);
    });
  }

  async function deploy(deployment: AuthoringDeployment) {
    if (!project || !fresh || drafts.requests[project.id]?.trim() || !canDeployProject(project, project.current_revision) ||
      project.current_revision!.number !== deployment.revision || project.current_revision!.fingerprint !== deployment.fingerprint ||
      project.build!.id !== deployment.build_id || project.build!.fingerprint !== deployment.package_fingerprint ||
      !isValidAuthoringWorkspaceName(deployment.workspace_name) || !deployment.capacity_id) return;
    await perform("deploy", async (token, signal) => {
      const needs = deploymentTokenNeeds(project.current_revision!.architecture.items);
      const storage = needs.storage ? await getStorageToken({ allowRedirect: false, forceRefresh: true }) : undefined;
      if (signal.aborted) return;
      const kusto = needs.kusto ? await getKustoToken() : undefined;
      if (signal.aborted) return;
      const result = await deployAuthoringProject(token, project.id, deployment, { storage, kusto }, signal);
      if (signal.aborted) return;
      setDrafts(current => ({ ...current, jobs: { ...current.jobs, [project.id]: result.job_id } }));
      setNotice({ intent: "success", text: `Deployment accepted. Job ${result.job_id} is available in Monitoring.` });
      try {
        const incoming = await getAuthoringProject(token, project.id, signal);
        if (!signal.aborted) acceptProject(incoming);
      } catch (error) {
        if (!signal.aborted) setRefreshError(error instanceof Error ? error.message : "Project status could not be refreshed.");
      }
    });
  }

  async function download() {
    if (!project || !fresh || drafts.requests[project.id]?.trim() || !canDownloadPackage(project)) return;
    await perform("download", async (token, signal) => {
      const blob = await downloadAuthoringPackage(token, project.id, signal);
      if (signal.aborted) return;
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = `demo-${project.id.replace(/[^a-zA-Z0-9_-]/g, "_")}.zip`;
      link.click();
      URL.revokeObjectURL(url);
    });
  }

  return {
    drafts, draftsLoaded, storedLocally, projects, project, selectedId, loading, fresh, pending,
    listLoading, listError, unavailable, refreshError, notice,
    setBrief: (brief: string) => setDrafts(current => ({ ...current, brief })),
    setRequest: (request: string) => {
      if (selectedId) setDrafts(current => ({ ...current, requests: { ...current.requests, [selectedId]: request } }));
    },
    setTarget: (target: AuthoringTarget) => {
      if (selectedId) setDrafts(current => ({ ...current, targets: { ...current.targets, [selectedId]: target } }));
    },
    selectProject, refresh, create, revise, approve, stopOrRetry, deploy, download,
  };
}