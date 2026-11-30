import hashlib
import json
import re
from datetime import datetime, timezone
from graphlib import CycleError, TopologicalSorter
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

REQUIRED_CHECKS = frozenset({"architecture", "structure", "syntax", "safety", "data", "packaging"})
MAX_SOURCE_ARTIFACT_CHARS = 200_000
MAX_PACKAGE_BYTES = 2_000_000
KqlVisual = Literal["table", "bar", "line", "timechart", "stat", "scatter"]
AGENT_ROLES = ("scenario", "architect", "data", "rti", "notebook", "report", "reviewer")
_SECRET_PATTERNS = (
    re.compile(r"-----BEGIN [^-\r\n]*PRIVATE KEY-----.*?-----END [^-\r\n]*PRIVATE KEY-----", re.DOTALL),
    re.compile(r"(?i)\bbearer\s+[^\s,;\"'<>]+"),
    re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]*"),
    re.compile(r"(?i)\b(?:api[-_ ]?key|accountkey|sharedaccesskey|sharedaccesssignature|client[-_ ]?secret|access[-_ ]?token|refresh[-_ ]?token|authorization|password|pwd|token|secret)[\"']?\s*[:=]\s*(?:\"[^\"]*\"|'[^']*'|[^\s,;&<>]+)"),
    re.compile(r"(?i)\b[a-z][a-z0-9+.-]*://[^\s/@]+:[^\s/@]+@[^\s<>]+"),
    re.compile(r"(?i)\b(?:sk|pk)-(?:proj-)?[A-Za-z0-9_-]{16,}"),
)


def sanitize_authoring(text: str) -> str:
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub("[REDACTED]", text)
    return text


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def fingerprint(value: BaseModel | dict) -> str:
    payload = value.model_dump(mode="json") if isinstance(value, BaseModel) else value
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()).hexdigest()


class AuthoringError(Exception):
    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ArchitectureItem(Contract):
    id: str = Field(pattern=r"^[a-z][a-z0-9_]{0,47}$")
    name: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9][A-Za-z0-9 _()-]*$")
    item_type: Literal[
        "Lakehouse", "Notebook", "Eventhouse", "KQLDatabase", "KQLQueryset",
        "KQLDashboard", "Eventstream", "DataPipeline", "SemanticModel", "Report",
        "Warehouse", "Reflex", "DataAgent", "Ontology", "Shortcut",
    ]
    purpose: str = Field(min_length=1, max_length=2000)
    depends_on: list[str] = Field(default_factory=list, max_length=24)
    agent: Literal["architect", "data", "rti", "notebook", "report"]


class Architecture(Contract):
    title: str = Field(min_length=1, max_length=120)
    summary: str = Field(min_length=1, max_length=4000)
    requirements: list[str] = Field(min_length=1, max_length=30)
    items: list[ArchitectureItem] = Field(min_length=1, max_length=24)
    data_design: str = Field(min_length=1, max_length=12000)
    expected_results: list[str] = Field(min_length=1, max_length=30)
    assumptions: list[str] = Field(default_factory=list, max_length=20)
    prerequisites: list[str] = Field(default_factory=list, max_length=20)
    cost_notes: list[str] = Field(default_factory=list, max_length=20)
    blockers: list[str] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def valid_dependencies(self) -> "Architecture":
        identifiers = {item.id for item in self.items}
        if len(identifiers) != len(self.items):
            raise ValueError("Architecture item identifiers must be unique")
        if len({item.name.casefold() for item in self.items}) != len(self.items):
            raise ValueError("Architecture item names must be unique")
        for item in self.items:
            if not set(item.depends_on) <= identifiers or item.id in item.depends_on:
                raise ValueError("Architecture dependencies must reference other items")
        try:
            tuple(TopologicalSorter({item.id: set(item.depends_on) for item in self.items}).static_order())
        except CycleError:
            raise ValueError("Architecture dependencies cannot contain a cycle") from None
        return self


class AgentProgress(Contract):
    role: str
    status: Literal["running", "completed", "failed"]
    detail: str = Field(max_length=1000)
    at: str = Field(default_factory=timestamp)


class Revision(Contract):
    number: int
    architecture: Architecture
    fingerprint: str
    request: str
    change_summary: str
    agents: list[str]
    created_at: str = Field(default_factory=timestamp)


class Approval(Contract):
    revision: int
    fingerprint: str
    approved_at: str = Field(default_factory=timestamp)


class AgentCheckpoint(Contract):
    input_fingerprint: str
    result: str


class Artifact(Contract):
    path: str = Field(pattern=r"^[a-zA-Z0-9_-]+(?:/[a-zA-Z0-9_-]+)*\.[a-zA-Z0-9]+$", max_length=160)
    item_id: str = Field(max_length=48)
    kind: Literal["notebook", "python", "kql", "definition", "data", "presenter"]
    content: str = Field(min_length=1, max_length=MAX_PACKAGE_BYTES)

    @model_validator(mode="after")
    def source_size(self) -> "Artifact":
        if self.kind != "data" and len(self.content) > MAX_SOURCE_ARTIFACT_CHARS:
            raise ValueError("Source artifacts must not exceed 200000 characters")
        return self


class DemoPackage(Contract):
    architecture_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    artifacts: list[Artifact] = Field(min_length=1, max_length=80)
    presenter_steps: list[str] = Field(min_length=1, max_length=30)

    @model_validator(mode="after")
    def unique_paths(self) -> "DemoPackage":
        if len({artifact.path.casefold() for artifact in self.artifacts}) != len(self.artifacts):
            raise ValueError("Artifact paths must be unique")
        if sum(len(artifact.content.encode()) for artifact in self.artifacts) > MAX_PACKAGE_BYTES:
            raise ValueError("The generated package exceeds the size limit")
        return self


class ValidationCheck(Contract):
    name: str
    status: Literal["passed", "failed", "unavailable"]
    detail: str = Field(min_length=1, max_length=2000)


class PreparedBuild(Contract):
    id: str = Field(default_factory=lambda: str(uuid4()))
    revision: int
    package: DemoPackage
    fingerprint: str
    checks: list[ValidationCheck]
    created_at: str = Field(default_factory=timestamp)

    def passed(self) -> bool:
        names = [check.name for check in self.checks]
        return (
            len(names) == len(set(names))
            and REQUIRED_CHECKS <= set(names)
            and all(check.status == "passed" for check in self.checks)
            and self.fingerprint == fingerprint(self.package)
        )


class ExecutionRun(Contract):
    id: str = Field(default_factory=lambda: str(uuid4()))
    kind: Literal["validation", "deploy"]
    revision: int
    architecture: Architecture
    architecture_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    package_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    build_id: str | None = None
    operation_id: str | None = None
    workspace_name: str
    workspace_id: str | None = None
    capacity_id: str
    items: dict[str, dict] = Field(default_factory=dict)
    status: Literal[
        "pending", "running", "verifying", "cleaning", "completed", "failed",
        "cancelled", "interrupted", "cleanup_failed", "uncertain",
    ] = "pending"
    create_attempted: bool = False
    workspace_owned: bool = False
    cleaned: bool = False
    error: str | None = None
    evidence: list[str] = Field(default_factory=list)
    job_id: str | None = None
    created_at: str = Field(default_factory=timestamp)
    finished_at: str | None = None

    @property
    def active(self) -> bool:
        return self.status in {"pending", "running", "verifying", "cleaning"}

    @property
    def unresolved_resources(self) -> bool:
        return (self.create_attempted or self.workspace_id is not None) and not self.cleaned


class DemoProject(Contract):
    id: str = Field(default_factory=lambda: str(uuid4()))
    owner: str = Field(pattern=r"^[0-9a-f]{64}$")
    brief: str = Field(min_length=1, max_length=12000)
    status: Literal[
        "designing", "review", "approved", "preparing", "blocked", "ready",
        "deploying", "deployed", "failed", "cancelled", "interrupted",
    ] = "designing"
    revisions: list[Revision] = Field(default_factory=list)
    approval: Approval | None = None
    builds: list[PreparedBuild] = Field(default_factory=list)
    executions: list[ExecutionRun] = Field(default_factory=list)
    deployment_job_id: str | None = None
    operation_id: str | None = Field(default_factory=lambda: str(uuid4()))
    operation_kind: Literal["design", "prepare", "deploy"] | None = "design"
    request: str = ""
    progress: list[AgentProgress] = Field(default_factory=list)
    checkpoints: dict[str, AgentCheckpoint] = Field(default_factory=dict)
    model_calls: int = 0
    model_tokens: int = 0
    error: str | None = None
    created_at: str = Field(default_factory=timestamp)
    updated_at: str = Field(default_factory=timestamp)

    @property
    def current(self) -> Revision | None:
        return self.revisions[-1] if self.revisions else None

    @property
    def can_deploy(self) -> bool:
        current = self.current
        build = self.builds[-1] if self.builds else None
        return bool(
            self.status == "ready" and current and self.approval and build
            and self.approval.revision == current.number == build.revision
            and self.approval.fingerprint == current.fingerprint == fingerprint(current.architecture)
            and build.package.architecture_fingerprint == current.fingerprint
            and build.passed()
        )

    def require_operation(self, operation_id: str, kind: str) -> None:
        if self.operation_id != operation_id or self.operation_kind != kind:
            raise AuthoringError(409, "This operation belongs to an outdated project revision.")

    def require_revision(self, number: int, digest: str) -> Revision:
        current = self.current
        if not current or current.number != number or current.fingerprint != digest:
            raise AuthoringError(409, "The architecture changed. Review the current version first.")
        if digest != fingerprint(current.architecture):
            raise AuthoringError(409, "The stored architecture failed its integrity check.")
        return current

    def publish_architecture(self, operation_id: str, architecture: Architecture, summary: str, agents: list[str]) -> None:
        self.require_operation(operation_id, "design")
        self.revisions.append(Revision(
            number=len(self.revisions) + 1, architecture=architecture.model_copy(deep=True),
            fingerprint=fingerprint(architecture), request=self.request or self.brief,
            change_summary=summary, agents=agents,
        ))
        self.status = "review"
        self.operation_id = self.operation_kind = None
        self.approval = None
        self.error = None

    def revise(self, number: int, digest: str, request: str) -> None:
        self.require_revision(number, digest)
        if self.status == "deploying":
            raise AuthoringError(409, "Wait for the current deployment before revising its architecture.")
        if not request.strip() or len(request) > 12000:
            raise AuthoringError(422, "Describe the change in 1-12,000 characters.")
        self.approval = None
        self.status = "designing"
        self.request = request.strip()
        self.operation_id = str(uuid4())
        self.operation_kind = "design"
        self.progress = []
        self.error = None

    def approve(self, number: int, digest: str) -> None:
        current = self.require_revision(number, digest)
        if self.status != "review" or current.architecture.blockers:
            raise AuthoringError(409, "Resolve the architecture blockers before approving this version.")
        self.approval = Approval(revision=number, fingerprint=digest)
        self.status = "approved"

    def begin_preparation(self) -> None:
        self.require_resolved_deployment()
        self.require_execution_slot()
        current = self.current
        if self.status not in {"approved", "blocked", "failed", "interrupted", "cancelled"} or not current or not self.approval:
            raise AuthoringError(409, "Approve the current architecture before preparing any code.")
        self.require_revision(self.approval.revision, self.approval.fingerprint)
        self.operation_id = str(uuid4())
        self.operation_kind = "prepare"
        self.status = "preparing"
        self.deployment_job_id = None
        self.progress = []
        self.error = None

    def publish_build(self, operation_id: str, package: DemoPackage, checks: list[ValidationCheck]) -> None:
        self.require_operation(operation_id, "prepare")
        if not self.current or not self.approval:
            raise AuthoringError(409, "The architecture no longer has an approval.")
        self.require_revision(self.approval.revision, self.approval.fingerprint)
        if package.architecture_fingerprint != self.current.fingerprint:
            raise AuthoringError(409, "The package does not match the approved architecture.")
        build = PreparedBuild(
            revision=self.current.number, package=package.model_copy(deep=True),
            fingerprint=fingerprint(package), checks=checks,
        )
        self.builds.append(build)
        self.status = "ready" if build.passed() else "blocked"
        self.operation_id = self.operation_kind = None

    def require_resolved_deployment(self) -> None:
        if any(run.kind == "deploy" and run.unresolved_resources and run.status != "completed" for run in self.executions):
            raise AuthoringError(409, "This deployment has partial or uncertain resources. Reconcile them through Monitoring before retrying.")

    def require_execution_slot(self) -> None:
        if any(run.active for run in self.executions):
            raise AuthoringError(409, "An execution is already active for this project. Wait for it to finish or reconcile its resources.")
        if any(run.kind == "validation" and run.unresolved_resources for run in self.executions):
            raise AuthoringError(409, "Validation workspace cleanup remains unresolved. Reconcile it before starting another execution.")

    def require_ready_build(self, revision: int, digest: str, build_id: str, package_fingerprint: str) -> PreparedBuild:
        self.require_revision(revision, digest)
        if not self.can_deploy:
            raise AuthoringError(409, "The current approved package must pass every validation before deployment or export.")
        build = self.builds[-1]
        if build.id != build_id or build.fingerprint != package_fingerprint:
            raise AuthoringError(409, "The prepared package changed. Review the current validated build first.")
        return build

    def begin_deployment(
        self, revision: int, digest: str, build_id: str, package_fingerprint: str,
        workspace_name: str, capacity_id: str, job_id: str,
    ) -> None:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _()-]{0,99}", workspace_name) or workspace_name != workspace_name.strip():
            raise AuthoringError(422, "Use a workspace name of 1-100 letters, numbers, spaces, underscores, parentheses, or hyphens.")
        try:
            capacity_id = str(UUID(capacity_id))
            UUID(job_id)
        except (ValueError, TypeError, AttributeError):
            raise AuthoringError(422, "A valid capacity UUID and deployment job UUID are required.") from None
        if self.deployment_job_id:
            previous = next((run for run in self.executions if run.job_id == self.deployment_job_id and run.kind == "deploy"), None)
            if previous and (
                previous.revision, previous.architecture_fingerprint, previous.build_id,
                previous.package_fingerprint, previous.workspace_name, previous.capacity_id,
            ) == (revision, digest, build_id, package_fingerprint, workspace_name, capacity_id):
                return
            raise AuthoringError(409, "This project already has a different pinned deployment. Review its job in Monitoring.")
        self.require_execution_slot()
        self.require_resolved_deployment()
        build = self.require_ready_build(revision, digest, build_id, package_fingerprint)
        current = self.require_revision(revision, digest)
        operation_id = str(uuid4())
        self.executions.append(ExecutionRun(
            kind="deploy", revision=revision, architecture=current.architecture.model_copy(deep=True),
            architecture_fingerprint=digest, package_fingerprint=build.fingerprint,
            build_id=build.id, operation_id=operation_id, workspace_name=workspace_name,
            capacity_id=capacity_id, job_id=job_id,
        ))
        self.deployment_job_id = job_id
        self.operation_id = operation_id
        self.operation_kind = "deploy"
        self.status = "deploying"
        self.progress = []
        self.error = None

    def cancel(self) -> None:
        if self.status == "deploying":
            raise AuthoringError(409, "Manage the active deployment through its deployment job.")
        if self.operation_id:
            self.status = "cancelled"
            self.operation_id = self.operation_kind = None

    def retry(self) -> None:
        if self.status not in {"failed", "interrupted", "cancelled", "blocked", "ready"}:
            raise AuthoringError(409, "This project does not have a stopped operation to retry.")
        self.require_resolved_deployment()
        self.require_execution_slot()
        if self.status == "ready":
            if not self.can_deploy:
                raise AuthoringError(409, "Only the current approved package can be regenerated.")
            self.status = "approved"
            self.checkpoints = {key: value for key, value in self.checkpoints.items() if not key.startswith("build:")}
        if self.approval:
            self.begin_preparation()
        else:
            self.status = "designing"
            self.operation_id = str(uuid4())
            self.operation_kind = "design"
            self.progress = []
            self.error = None
