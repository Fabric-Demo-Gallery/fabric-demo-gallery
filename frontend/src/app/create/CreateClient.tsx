"use client";

import { useEffect, useState } from "react";
import NextLink from "next/link";
import {
  Button, Dialog, DialogActions, DialogBody, DialogContent, DialogSurface, DialogTitle,
  Field, Input, MessageBar, MessageBarBody, Select, Spinner, Textarea, Tooltip,
} from "@fluentui/react-components";
import {
  AddRegular, ArrowClockwiseRegular, ArrowDownloadRegular, CheckmarkRegular, DismissRegular,
  EditRegular, OpenRegular, PersonRegular, PlayRegular, SendRegular,
} from "@fluentui/react-icons";
import { useAuth } from "@/lib/AuthProvider";
import { useAuthoringWorkspace } from "@/lib/useAuthoringWorkspace";
import {
  architectureIssues, authoringStatusLabels, canApproveArchitecture, canDeployProject, canDownloadPackage,
  canRetryAuthoring, canReviseArchitecture, hasCurrentBuild, isAuthoringActive, isCurrentRevision, isValidAuthoringWorkspaceName,
  type ArchitectureRevision, type AuthoringProject, type AuthoringTarget,
} from "@/lib/authoring";
import {
  AuthoringApiError, listAuthoringCapacities,
  type AuthoringCapacity, type AuthoringDeployment, type RevisionIdentity,
} from "@/lib/authoringApi";
import ArchitectureDiagram, { ArchitectureItemIcon, architectureItemLabel } from "./ArchitectureDiagram";
import PresentationStudio from "./PresentationStudio";
import styles from "./Create.module.css";

type WorkspaceState = ReturnType<typeof useAuthoringWorkspace>;

function Timestamp({ value }: { value: string }) {
  return <time dateTime={value}>{new Date(value).toLocaleString()}</time>;
}

function Note({ intent = "info", children }: { intent?: "info" | "warning" | "error" | "success"; children: React.ReactNode }) {
  return <MessageBar intent={intent} layout="multiline" className={styles.note}><MessageBarBody>{children}</MessageBarBody></MessageBar>;
}

function TextList({ title, values }: { title: string; values: string[] }) {
  return (
    <section className={styles.detailSection}>
      <h3>{title}</h3>
      {values.length ? <ul>{values.map((value, index) => <li key={index}>{value}</li>)}</ul>
        : <p className={styles.muted}>Not specified.</p>}
    </section>
  );
}

function ArchitectureReview({ revision }: { revision: ArchitectureRevision }) {
  const architecture = revision.architecture;
  const issues = [...architecture.blockers, ...architectureIssues(architecture.items)];
  const itemNames = new Map(architecture.items.map(item => [item.id, item.name]));
  return (
    <>
      <header className={styles.architectureHeader}>
        <span className={styles.muted}>Proposal / Version {revision.number}</span>
        <h2>{architecture.title}</h2>
        <p className={styles.prose}>{architecture.summary}</p>
      </header>
      <div className={styles.detailGrid}>
        <TextList title="Your goals" values={architecture.requirements} />
        <TextList title="What you will see" values={architecture.expected_results} />
      </div>
      <TextList title="Assumptions" values={architecture.assumptions} />
      <TextList title="Costs" values={architecture.cost_notes} />
      <details className={styles.details}>
        <summary>Technical design</summary>
        {issues.length > 0 && <section className={styles.detailSection}>
          <h3>Review findings</h3>
          <ul>{[...new Set(issues)].map((issue, index) => <li key={index}>{issue}</li>)}</ul>
        </section>}
        {architecture.items.length > 0 && <ArchitectureDiagram key={revision.fingerprint} items={architecture.items} />}
        <section className={styles.section} aria-label="Architecture items and dependencies">
          <h3>Fabric items</h3>
          <ul className={styles.items}>
            {architecture.items.map((item, index) => (
              <li key={`${item.id}:${index}`} className={styles.itemRow}>
                <ArchitectureItemIcon itemType={item.item_type} />
                <div className={styles.itemBody}>
                  <div className={styles.itemHeading}><strong>{item.name}</strong><span>{architectureItemLabel(item.item_type)}</span></div>
                  <p>{item.purpose}</p>
                  <div className={styles.itemMeta}>
                    <span>Depends on: {item.depends_on.length ? item.depends_on.map(id => itemNames.get(id) || id).join(", ") : "None"}</span>
                    <span>Agent: {item.agent}</span>
                  </div>
                </div>
              </li>
            ))}
          </ul>
        </section>
        <section className={styles.detailSection}>
          <h3>Data design</h3>
          <p className={styles.prose}>{architecture.data_design || "Not specified."}</p>
        </section>
        <TextList title="Prerequisites" values={architecture.prerequisites} />
      </details>
    </>
  );
}

function BuildPreview({ project, current, workspace }: { project: AuthoringProject; current: boolean; workspace: WorkspaceState }) {
  const [selectedArtifact, setSelectedArtifact] = useState("0");
  const build = project.build!;
  const artifact = build.package.artifacts[Number(selectedArtifact)];
  const currentBuild = hasCurrentBuild(project);
  return (
    <section className={styles.section} aria-labelledby="package-heading">
      <div className={styles.sectionHeading}>
        <h3 id="package-heading">Package / Revision {build.revision}</h3>
        {current && workspace.fresh && !workspace.unavailable && !workspace.pending && !workspace.drafts.requests[project.id]?.trim() && canDownloadPackage(project) && (
          <Button size="small" icon={<ArrowDownloadRegular />} onClick={() => { void workspace.download(); }}>Download ZIP</Button>
        )}
      </div>
      {!currentBuild && <Note intent="warning">This package is from a previous approval. It is not eligible for deployment.</Note>}
      <h4>Package checks</h4>
      {build.checks.length ? <ul className={styles.checks}>
        {build.checks.map((check, index) => <li key={index}>
          <div className={styles.checkHeading}><strong>{check.name}</strong><span data-state={check.status} className={styles.status}>{check.status}</span></div>
          <p className={styles.prose}>{check.detail}</p>
        </li>)}
      </ul> : <p className={styles.muted}>No validation results reported.</p>}
      {build.package.artifacts.length ? <>
        <Field label="Artifact preview" className={styles.field}>
          <Select value={selectedArtifact} onChange={event => setSelectedArtifact(event.target.value)}>
            {build.package.artifacts.map((entry, index) => <option key={index} value={String(index)}>{entry.path} ({entry.kind})</option>)}
          </Select>
        </Field>
        {artifact && <pre className={styles.codePreview} tabIndex={0} aria-label={`Read-only preview: ${artifact.path}`}><code>{artifact.content}</code></pre>}
      </> : <p className={styles.muted}>No artifacts returned yet.</p>}
      {build.package.presenter_steps.length > 0 && <details className={styles.details}>
        <summary>Presenter steps</summary>
        <ol>{build.package.presenter_steps.map((step, index) => <li key={index}>{step}</li>)}</ol>
      </details>}
    </section>
  );
}

function ExecutionEvidence({ project }: { project: AuthoringProject }) {
  return (
    <section className={styles.section} aria-labelledby="execution-heading">
      <h3 id="execution-heading">Run evidence</h3>
      <p className={styles.muted}>Fabric results are recorded after deployment.</p>
      {project.executions?.length ? <ul className={styles.checks}>
        {[...project.executions].reverse().map(run => <li key={run.id}>
          <div className={styles.checkHeading}>
            <strong>{run.kind === "validation" ? "Sandbox validation" : "Target deployment"} / revision {run.revision}</strong>
            <span className={styles.status} data-state={run.status}>{run.status.replaceAll("_", " ")}</span>
          </div>
          <p>Workspace: {run.workspace_name}</p>
          <p className={styles.muted}>Started <Timestamp value={run.created_at} />
            {run.finished_at && <> / finished <Timestamp value={run.finished_at} /> / {((Date.parse(run.finished_at) - Date.parse(run.created_at)) / 1000).toFixed(1)} seconds</>}
          </p>
          <p>Recorded items: {Object.keys(run.items).length}.</p>
          {run.kind === "validation" && <p>{run.cleaned ? "Sandbox cleanup confirmed."
            : run.create_attempted || run.workspace_id ? "Sandbox cleanup not confirmed." : "No sandbox resources recorded."}</p>}
          {run.error && <Note intent="error">{run.error}</Note>}
          {run.evidence.length ? <ul>{run.evidence.map((entry, index) => <li key={index}>{entry}</li>)}</ul>
            : <p className={styles.muted}>No measured results reported for this run.</p>}
          {project.build && (run.revision !== project.build.revision || run.package_fingerprint !== project.build.fingerprint ||
            run.architecture_fingerprint !== project.current_revision?.fingerprint) &&
            <p className={styles.muted}>This run belongs to a different architecture or package.</p>}
          <details className={styles.details}>
            <summary>Run identifiers</summary>
            <p>Run: <code>{run.id}</code></p>
            <p>Package: <code>{run.package_fingerprint}</code></p>
            {run.workspace_id && <p>Workspace: <code>{run.workspace_id}</code></p>}
            {run.job_id && <p>Deployment job: <code>{run.job_id}</code></p>}
          </details>
        </li>)}
      </ul> : <p className={styles.muted}>Not yet run in Fabric.</p>}
    </section>
  );
}

function DeploymentForm({ project, target, onTarget, onDeploy }: {
  project: AuthoringProject;
  target: AuthoringTarget;
  onTarget: (target: AuthoringTarget) => void;
  onDeploy: (body: AuthoringDeployment) => Promise<void>;
}) {
  const { getFabricToken } = useAuth();
  const { workspaceName, capacityId } = target;
  const [capacities, setCapacities] = useState<AuthoringCapacity[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [reload, setReload] = useState(0);
  const [confirmation, setConfirmation] = useState<AuthoringDeployment | null>(null);
  const validName = isValidAuthoringWorkspaceName(workspaceName);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    async function load() {
      try {
        let token = await getFabricToken({ interactive: false, allowRedirect: false });
        if (controller.signal.aborted) return;
        let result: AuthoringCapacity[];
        try {
          result = await listAuthoringCapacities(token, controller.signal);
        } catch (failure) {
          if (!(failure instanceof AuthoringApiError) || ![401, 403].includes(failure.status) || controller.signal.aborted) throw failure;
          token = await getFabricToken({ interactive: false, allowRedirect: false, forceRefresh: true });
          if (controller.signal.aborted) return;
          result = await listAuthoringCapacities(token, controller.signal);
        }
        if (controller.signal.aborted) return;
        setCapacities(result);
      } catch (failure) {
        if (!controller.signal.aborted) setError(failure instanceof Error ? failure.message : "Could not load capacities.");
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    }
    void load();
    return () => controller.abort();
  }, [getFabricToken, reload]);

  return (
    <section className={styles.section} aria-labelledby="deployment-heading">
      <h3 id="deployment-heading">New isolated workspace</h3>
      <p>Deployment creates a new workspace on the selected capacity. Capacity charges may apply.</p>
      <form className={styles.form} onSubmit={event => {
        event.preventDefault();
        if (!validName || !capacities.some(capacity => capacity.id === capacityId) || error || loading) return;
        setConfirmation({
          revision: project.current_revision!.number, fingerprint: project.current_revision!.fingerprint,
          build_id: project.build!.id, package_fingerprint: project.build!.fingerprint,
          workspace_name: workspaceName.trim(), capacity_id: capacityId,
        });
      }}>
        <Field label="New workspace name" required className={styles.field}
          validationState={workspaceName && !validName ? "error" : "none"}
          validationMessage={workspaceName && !validName ? "Use 1-100 letters, numbers, spaces, underscores, parentheses, or hyphens. Start with a letter or number." : undefined}>
          <Input value={workspaceName} onChange={(_, data) => onTarget({ ...target, workspaceName: data.value })} required maxLength={100} autoComplete="off" />
        </Field>
        <div className={styles.capacityRow}>
          <Field label="Fabric capacity" required className={styles.field}>
            <Select value={capacities.some(capacity => capacity.id === capacityId) ? capacityId : ""}
              onChange={event => onTarget({ ...target, capacityId: event.target.value })} disabled={loading || !!error} required>
              <option value="">{loading ? "Loading capacities..." : "Select a capacity"}</option>
              {capacities.map(capacity => <option key={capacity.id} value={capacity.id}>{capacity.displayName} ({capacity.sku})</option>)}
            </Select>
          </Field>
          <Tooltip content="Reload capacities" relationship="label">
            <Button icon={<ArrowClockwiseRegular />} aria-label="Reload capacities" disabled={loading} onClick={() => setReload(value => value + 1)} />
          </Tooltip>
        </div>
        {error && <Note intent="error">{error}</Note>}
        {!loading && !error && !capacities.length && <Note intent="warning">No active capacities are available to this account.</Note>}
        <Button data-authoring-primary="true" appearance="primary" type="submit" icon={<PlayRegular />}
          disabled={!validName || !capacities.some(capacity => capacity.id === capacityId) || loading || !!error}>Deploy</Button>
      </form>
      <Dialog open={!!confirmation} onOpenChange={(_, data) => { if (!data.open) setConfirmation(null); }}>
        <DialogSurface className={styles.dialog}>
          <DialogBody>
            <DialogTitle>Deploy to a new workspace?</DialogTitle>
            <DialogContent>
              <p>Workspace: <strong>{confirmation?.workspace_name}</strong></p>
              <p>Architecture revision {confirmation?.revision}, validated package {confirmation?.build_id}.</p>
              <p>This starts cloud deployment. Existing workspace items will not be selected or overwritten.</p>
            </DialogContent>
            <DialogActions>
              <Button onClick={() => setConfirmation(null)}>Cancel</Button>
              <Button appearance="primary" icon={<PlayRegular />} onClick={() => {
                if (confirmation) { void onDeploy(confirmation); setConfirmation(null); }
              }}>Deploy</Button>
            </DialogActions>
          </DialogBody>
        </DialogSurface>
      </Dialog>
    </section>
  );
}

export function ProjectReview({ project, workspace }: { project: AuthoringProject; workspace: WorkspaceState }) {
  const [viewedNumber, setViewedNumber] = useState<number | null>(null);
  const [approval, setApproval] = useState<RevisionIdentity | null>(null);
  const revision = viewedNumber === null ? project.current_revision : project.revisions.find(entry => entry.number === viewedNumber) || null;
  const current = isCurrentRevision(project, revision);
  const active = isAuthoringActive(project);
  const changes = workspace.drafts.requests[project.id] || "";
  const connected = workspace.fresh && !workspace.unavailable;
  const editable = current && project.status !== "deploying";
  const revisable = connected && !workspace.pending && canReviseArchitecture(project, revision);
  const approvable = connected && !workspace.pending && !changes.trim() && canApproveArchitecture(project, revision);
  const deployable = connected && !workspace.pending && !changes.trim() && canDeployProject(project, revision);
  const reviewIssues = revision ? [...revision.architecture.blockers, ...architectureIssues(revision.architecture.items)] : [];
  const approvalReason = project.status !== "review" || approvable ? null
    : !connected ? "Refresh the project to reconnect before approving."
    : workspace.pending ? "Wait for the current request to finish."
    : changes.trim() ? "Send or clear your requested changes before approving."
    : reviewIssues.length ? "The agents need to resolve inconsistencies before this proposal is ready for approval."
    : "Select the current proposal version before approving.";
  const jobId = project.deployment_job_id === undefined ? workspace.drafts.jobs[project.id] : project.deployment_job_id;

  function viewRevision(number: number | null) {
    setViewedNumber(number);
    setApproval(null);
  }

  return (
    <article className={styles.project}>
      <div className={styles.projectToolbar}>
        <span className={styles.status} data-state={project.status} role="status">
          {active && connected && <Spinner size="extra-tiny" />}{authoringStatusLabels[project.status]}
        </span>
        <div className={styles.actions}>
          {active && project.operation_kind !== "deploy" && <Button size="small" icon={<DismissRegular />}
            disabled={!connected || !!workspace.pending} onClick={() => { void workspace.stopOrRetry("cancel"); }}>Cancel operation</Button>}
          {canRetryAuthoring(project) && <Button size="small" icon={<ArrowClockwiseRegular />}
            disabled={!connected || !!workspace.pending} onClick={() => { void workspace.stopOrRetry("retry"); }}>Retry</Button>}
          <Tooltip content="Refresh project" relationship="label">
            <Button size="small" icon={<ArrowClockwiseRegular />} aria-label="Refresh project"
              disabled={!!workspace.pending || workspace.loading} onClick={workspace.refresh} />
          </Tooltip>
        </div>
      </div>
      {project.error && <Note intent="error">{project.error}</Note>}
      {project.error && !revision && <Button icon={<EditRegular />} disabled={!!workspace.pending} onClick={() => {
        workspace.setBrief(project.brief);
        workspace.selectProject(null);
      }}>Update brief</Button>}
      {project.status === "cancelled" && <Note>Operation cancelled. The brief and previous revisions are retained.</Note>}
      {project.status === "interrupted" && <Note intent="warning">The operation was interrupted. Review the last server state before retrying.</Note>}
      {project.status === "blocked" && !project.error && <Note intent="warning">The demo is not ready yet. The agents could not complete all checks; your work is saved.</Note>}
      {(jobId || project.status === "deploying" || project.status === "deployed") && <Note intent="info">
        {jobId && <p>Deployment job: <code>{jobId}</code></p>}
        <NextLink href="/monitoring/">Open Monitoring</NextLink>
      </Note>}
      <details className={styles.details}>
        <summary>Original brief</summary>
        <p className={styles.prose}>{project.brief}</p>
      </details>
      {project.revisions.length > 0 && <div className={styles.revisionPicker}>
        <Field label="Architecture revision" className={styles.field}>
          <Select value={viewedNumber === null ? "current" : String(viewedNumber)} onChange={event => viewRevision(event.target.value === "current" ? null : Number(event.target.value))}>
            <option value="current">Current{project.current_revision ? ` (revision ${project.current_revision.number})` : ""}</option>
            {[...project.revisions].sort((left, right) => right.number - left.number).map(entry =>
              <option key={entry.number} value={String(entry.number)}>Revision {entry.number} / {new Date(entry.created_at).toLocaleString()}</option>)}
          </Select>
        </Field>
      </div>}
      {!current && revision && <Note intent="info">Historical revision, read-only. <Button appearance="transparent" size="small" onClick={() => viewRevision(null)}>Return to current architecture</Button></Note>}
      {revision ? <ArchitectureReview revision={revision} />
        : <p className={styles.empty}>{active ? "The agents are checking and refining your proposal." : "No proposal is ready for review yet."}</p>}
      {project.approval && current && (project.approval.revision !== revision?.number || project.approval.fingerprint !== revision.fingerprint) &&
        <Note intent="warning">Approval belongs to an earlier architecture. Deployment and export remain blocked.</Note>}
      {project.approval && current && project.approval.revision === revision?.number && project.approval.fingerprint === revision.fingerprint &&
        <p className={styles.approvalRecord}>Approved revision {project.approval.revision} on <Timestamp value={project.approval.approved_at} />.</p>}
      {editable && <section className={styles.section} aria-labelledby="revision-request-heading">
        <h3 id="revision-request-heading">Review proposal</h3>
        <form className={styles.form} onSubmit={event => { event.preventDefault(); if (current) void workspace.revise(); }}>
          <Field label="Requested changes" className={styles.field}>
            <Textarea value={changes} resize="vertical" rows={4} maxLength={12000} onChange={(_, data) => workspace.setRequest(data.value)} disabled={!!workspace.pending}
              placeholder="Describe what the demo should show differently." />
          </Field>
          {project.approval && <p className={styles.muted}>Requesting a revision clears architecture approval and package readiness.</p>}
          {["approved", "preparing"].includes(project.status) && <p className={styles.muted}>A revision stops current preparation.</p>}
          {project.status === "designing" && <p className={styles.muted}>Architecture revision in progress. Your draft changes are retained while it finishes.</p>}
          {changes.trim() && <p className={styles.muted}>Unsent changes. Send or clear them before approval, export, or deployment.</p>}
          {approvalReason && <Note intent="warning"><span id="approval-reason">{approvalReason}</span>
            {reviewIssues.length > 0 && <Button appearance="transparent" icon={<ArrowClockwiseRegular />} disabled={!revisable || !!changes.trim()}
              onClick={() => { void workspace.revise("Resolve the review findings before proposing this demo again. Preserve the business goals and existing components. Correct agent-generated contradictions and recheck mistaken findings without asking me to debug technical details."); }}>Fix proposal</Button>}
          </Note>}
          <div className={styles.actions}>
            <Button type="submit" icon={<EditRegular />} disabled={!revisable || !changes.trim()}>Request revision</Button>
            {project.status === "review" && <Button appearance="primary" data-authoring-primary="true" icon={<CheckmarkRegular />} disabled={!approvable}
              aria-describedby={approvalReason ? "approval-reason" : undefined}
              onClick={() => setApproval({ revision: revision!.number, fingerprint: revision!.fingerprint })}>Approve proposal</Button>}
          </div>
          {project.status === "review" && <p className={styles.muted}>Approval starts code generation and package checks. No Fabric resources are created until you deploy.</p>}
        </form>
      </section>}
      {project.build && <BuildPreview key={`${project.build.id}:${project.build.fingerprint}`} project={project} current={current} workspace={workspace} />}
      <ExecutionEvidence project={project} />
      {deployable && <DeploymentForm project={project} target={workspace.drafts.targets[project.id] || { workspaceName: "", capacityId: "" }}
        onTarget={workspace.setTarget} onDeploy={workspace.deploy} />}
      {project.status === "ready" && !project.can_deploy && <Note intent="warning">The server has not enabled deployment for this project.</Note>}
      <details className={styles.details}>
        <summary>Revision history ({project.revisions.length})</summary>
        <ol className={styles.history}>
          {[...project.revisions].sort((left, right) => right.number - left.number).map(entry => <li key={entry.number}>
            <div className={styles.sectionHeading}>
              <Button appearance="transparent" size="small" onClick={() => viewRevision(entry.number)}>Revision {entry.number}</Button>
              <Timestamp value={entry.created_at} />
            </div>
            <p className={styles.prose}>{entry.change_summary}</p>
            <p className={styles.muted}>Request: {entry.request}</p>
            <p className={styles.muted}>Agents: {entry.agents.join(", ") || "Not reported"}</p>
          </li>)}
        </ol>
      </details>
      <details className={styles.details}>
        <summary>Agent activity ({project.progress.length})</summary>
        <p className={styles.muted}>{project.model_calls} model calls / {project.model_tokens.toLocaleString()} tokens</p>
        <ol className={styles.activity}>
          {project.progress.map((entry, index) => <li key={`${entry.at}:${index}`}>
            <div className={styles.checkHeading}><strong>{entry.role}</strong><span className={styles.status} data-state={entry.status}>{entry.status}</span></div>
            <p className={styles.prose}>{entry.detail}</p>
            <Timestamp value={entry.at} />
          </li>)}
        </ol>
        {!project.progress.length && <p className={styles.muted}>No agent activity reported yet.</p>}
      </details>
      <Dialog open={!!approval && current && approval.revision === revision?.number && approval.fingerprint === revision.fingerprint}
        onOpenChange={(_, data) => { if (!data.open) setApproval(null); }}>
        <DialogSurface className={styles.dialog}>
          <DialogBody>
            <DialogTitle>Approve proposal version {approval?.revision}?</DialogTitle>
            <DialogContent><p>Approval starts code generation and package checks for this revision. The agents do not access your Fabric tenant or capacity. Deployment requires a separate Deploy action using your signed-in account.</p></DialogContent>
            <DialogActions>
              <Button onClick={() => setApproval(null)}>Keep reviewing</Button>
              <Button appearance="primary" icon={<CheckmarkRegular />}
                disabled={!approvable || approval?.fingerprint !== revision?.fingerprint || approval?.revision !== revision?.number}
                onClick={() => { if (approval) { void workspace.approve(approval); setApproval(null); } }}>Approve and prepare</Button>
            </DialogActions>
          </DialogBody>
        </DialogSurface>
      </Dialog>
    </article>
  );
}

function AuthoringWorkspace({ accountId }: { accountId: string }) {
  const workspace = useAuthoringWorkspace(accountId);
  if (!workspace.draftsLoaded) return <Spinner size="small" label="Loading drafts..." />;
  return (
    <div className={styles.workspace}>
      <aside className={styles.sidebar} aria-label="Saved demo projects">
        <div className={styles.sectionHeading}>
          <h2>Projects</h2>
          <Tooltip content="Refresh projects" relationship="label">
            <Button size="small" icon={<ArrowClockwiseRegular />} aria-label="Refresh projects"
              disabled={workspace.listLoading || !!workspace.pending} onClick={workspace.refresh} />
          </Tooltip>
        </div>
        <Button icon={<AddRegular />} onClick={() => workspace.selectProject(null)} disabled={!!workspace.pending}>New brief</Button>
        {workspace.listLoading && !workspace.projects.length && <Spinner size="extra-tiny" label="Loading projects..." />}
        {workspace.listError && <Note intent="error">{workspace.listError}</Note>}
        {!workspace.listLoading && !workspace.listError && !workspace.projects.length && <p className={styles.muted}>No saved projects.</p>}
        <ul className={styles.projectList}>
          {workspace.projects.map(project => <li key={project.id}>
            <button type="button" className={styles.projectLink} aria-current={workspace.selectedId === project.id ? "true" : undefined}
              disabled={!!workspace.pending} onClick={() => workspace.selectProject(project.id)}>
              <strong>{project.title}</strong>
              <span>{authoringStatusLabels[project.status]}{project.revision ? ` / r${project.revision}` : ""}</span>
            </button>
          </li>)}
        </ul>
      </aside>
      <div className={styles.main}>
        {workspace.notice && <Note intent={workspace.notice.intent}>{workspace.notice.text}</Note>}
        {workspace.refreshError && <Note intent="error">Updates paused: {workspace.refreshError} <Button size="small" appearance="transparent"
          disabled={!!workspace.pending} onClick={workspace.refresh}>Refresh project</Button></Note>}
        {workspace.pending && <div className={styles.requestStatus} role="status"><Spinner size="extra-tiny" />{workspace.pending === "download" ? "Downloading package..." : "Sending request..."}</div>}
        {!workspace.selectedId ? <section className={styles.briefSection}>
          <h2>Demo brief</h2>
          <form className={styles.form} onSubmit={event => { event.preventDefault(); void workspace.create(); }}>
            <Field label="What should the demo demonstrate?" className={styles.field} required>
              <Textarea value={workspace.drafts.brief} resize="vertical" rows={9} maxLength={12000} onChange={(_, data) => workspace.setBrief(data.value)}
                disabled={!!workspace.pending} required placeholder="Describe the business goal, available data, and what the audience should see." />
            </Field>
            <p className={styles.muted}>{workspace.storedLocally ? "Draft saved on this device." : "Device storage is unavailable. Keep this tab open to retain your draft."}</p>
            <Button type="submit" appearance="primary" data-authoring-primary="true" icon={<SendRegular />}
              disabled={!workspace.drafts.brief.trim() || !!workspace.pending || workspace.listLoading || !!workspace.listError || workspace.unavailable}>Create architecture</Button>
          </form>
        </section> : workspace.project ? <ProjectReview key={workspace.project.id} project={workspace.project} workspace={workspace} />
          : workspace.loading ? <Spinner size="small" label="Loading project..." /> : <p className={styles.empty}>Project unavailable. Refresh or select another saved project.</p>}
      </div>
    </div>
  );
}

function LiveCreateClient({ onOpenPresentation }: { onOpenPresentation: () => void }) {
  const { initialized, account, login, authError } = useAuth();
  return (
    <div className={styles.page}>
      <header className={styles.pageHeader}>
        <h1>Create a demo</h1>
        <div className={styles.actions}>
          <Button onClick={onOpenPresentation} icon={<PlayRegular />}>Presentation</Button>
          {account && <NextLink href="/monitoring/" className={styles.monitoringLink}>Monitoring <OpenRegular aria-hidden /></NextLink>}
        </div>
      </header>
      {authError && <Note intent="error">{authError}</Note>}
      {!initialized ? <Spinner size="small" label="Checking sign-in..." /> : !account ? <section className={styles.signIn}>
        <p>Sign in to create and review demo architectures.</p>
        <Button appearance="primary" icon={<PersonRegular />} onClick={() => { void login(); }}>Sign in</Button>
      </section> : <AuthoringWorkspace key={account.homeAccountId} accountId={account.homeAccountId} />}
    </div>
  );
}

export default function CreateClient() {
  const [presentation, setPresentation] = useState(true);
  return presentation
    ? <PresentationStudio onOpenWorkspace={() => setPresentation(false)} />
    : <LiveCreateClient onOpenPresentation={() => setPresentation(true)} />;
}