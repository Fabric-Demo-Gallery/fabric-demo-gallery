import asyncio
import copy
import io
import json
import logging
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from uuid import UUID, uuid4
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import httpx
from azure.core.exceptions import ClientAuthenticationError
from azure.identity.aio import AzureCliCredential, ManagedIdentityCredential

from app.auth import is_production
from app.authoring import (
    AuthoringError,
    DemoPackage,
    DemoProject,
    ExecutionRun,
    ValidationCheck,
    fingerprint,
    sanitize_authoring,
    timestamp,
)
from app.authoring_fabric import FabricPackageExecutor, validate_package_definition
from app.authoring_store import ProjectStore
from app.fabric_client import FabricClient, FabricError
from app.job_store import job_store

logger = logging.getLogger(__name__)
EXECUTION_TIMEOUT = 1800
CLEANUP_TIMEOUT = 120
CLOSE_TIMEOUT = 10
FABRIC_SCOPE = "https://api.fabric.microsoft.com/.default"
STORAGE_SCOPE = "https://storage.azure.com/.default"
KUSTO_SCOPE = "https://kusto.kusto.windows.net/.default"
ClientFactory = Callable[[], Awaitable[tuple[FabricClient, str | None]]]


def _uuid(value: str, label: str) -> str:
    try:
        return str(UUID(value))
    except (ValueError, TypeError, AttributeError):
        raise AuthoringError(422, f"{label} must be a UUID.") from None


async def _cli_client(tenant_id: str) -> tuple[FabricClient, str]:
    try:
        async with AzureCliCredential(tenant_id=tenant_id, process_timeout=10) as credential:
            fabric = await credential.get_token(FABRIC_SCOPE)
            storage = await credential.get_token(STORAGE_SCOPE)
            kusto = await credential.get_token(KUSTO_SCOPE)
    except (ClientAuthenticationError, OSError, ValueError, TimeoutError):
        raise AuthoringError(503, "Local Azure CLI credentials are unavailable. Sign in to the configured tenant with az login.") from None
    return FabricClient(fabric.token, storage_token=storage.token), kusto.token


async def _managed_client(client_id: str) -> tuple[FabricClient, str]:
    client_id = _uuid(client_id, "Validation managed identity")
    try:
        async with ManagedIdentityCredential(client_id=client_id, connection_timeout=5, read_timeout=10, retry_total=0) as credential:
            fabric = await credential.get_token(FABRIC_SCOPE)
            storage = await credential.get_token(STORAGE_SCOPE)
            kusto = await credential.get_token(KUSTO_SCOPE)
    except (ClientAuthenticationError, OSError, ValueError, TimeoutError):
        raise AuthoringError(503, "The configured validation identity is unavailable. No developer credentials were used.") from None
    return FabricClient(fabric.token, storage_token=storage.token), kusto.token


def _error(error: BaseException, client=None, kusto_token=None) -> str:
    if isinstance(error, (AuthoringError, FabricError)):
        detail = error.detail
    elif isinstance(error, TimeoutError):
        detail = "Execution exceeded its time limit. In-flight Fabric work may still be running."
    elif isinstance(error, asyncio.CancelledError):
        detail = "Execution was cancelled. In-flight Fabric work may still be running."
    else:
        detail = f"{type(error).__name__}: execution stopped. Check the recorded resources before retrying."
    for secret in (kusto_token, getattr(client, "_token", None), getattr(client, "_storage_token", None)):
        if isinstance(secret, str) and secret:
            detail = detail.replace(secret, "[REDACTED]")
    return sanitize_authoring(detail)[:1400]


def _run(project: DemoProject, run_id: str) -> ExecutionRun:
    run = next((candidate for candidate in project.executions if candidate.id == run_id), None)
    if not run:
        raise AuthoringError(409, "The tracked execution is missing. No further resources were created.")
    return run


def _record(store: ProjectStore, project: DemoProject, run_id: str, **changes) -> ExecutionRun:
    def update(current):
        run = _run(current, run_id)
        for name, value in changes.items():
            setattr(run, name, copy.deepcopy(value))
    updated = store.update(project.owner, project.id, update)
    return _run(updated, run_id)


def _source(current: DemoProject, project: DemoProject, package: DemoPackage) -> None:
    current.require_operation(project.operation_id, "prepare")
    if current.status != "preparing" or not project.current or not current.approval:
        raise AuthoringError(409, "Validation requires the current approved preparation operation.")
    revision = current.require_revision(project.current.number, project.current.fingerprint)
    if (current.approval.revision, current.approval.fingerprint) != (revision.number, revision.fingerprint):
        raise AuthoringError(409, "The architecture approval changed before validation.")
    if package.architecture_fingerprint != revision.fingerprint:
        raise AuthoringError(409, "The package does not belong to the approved architecture.")


async def _preflight(client: FabricClient, run: ExecutionRun) -> set[str]:
    _uuid(run.capacity_id, "Chosen capacity")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _()-]{0,99}", run.workspace_name) or run.workspace_name != run.workspace_name.strip():
        raise AuthoringError(422, "The recorded workspace name is invalid.")
    capacities = await client.list_capacities()
    if not any(str(capacity.get("id", "")).lower() == run.capacity_id and str(capacity.get("state", "")).lower() == "active" for capacity in capacities):
        raise AuthoringError(409, "The chosen capacity is not active and available to this identity.")
    workspaces = await client.list_workspaces()
    if any(str(workspace.get("displayName", "")).casefold() == run.workspace_name.casefold() for workspace in workspaces):
        raise AuthoringError(409, "The workspace name already exists. Choose a new name; existing workspaces are never adopted.")
    return {str(workspace.get("id", "")).lower() for workspace in workspaces}


def _created(created: dict, run: ExecutionRun, existing: set[str]) -> tuple[str, bool]:
    if not isinstance(created, dict):
        raise AuthoringError(502, "Workspace creation returned no usable ID; its outcome is uncertain.")
    workspace_id = _uuid(created.get("id"), "Created workspace ID")
    owned = workspace_id not in existing and created.get("displayName") == run.workspace_name
    return workspace_id, owned


async def _assigned(client: FabricClient, run: ExecutionRun) -> None:
    observed = await client.get_workspace(run.workspace_id)
    if not run.workspace_owned or str(observed.get("id", "")).lower() != run.workspace_id or observed.get("displayName") != run.workspace_name:
        raise AuthoringError(409, "Created workspace ownership could not be confirmed. No existing workspace will be adopted or deleted.")
    if str(observed.get("capacityId", "")).lower() != run.capacity_id:
        raise AuthoringError(409, "The new workspace is not assigned to the chosen capacity.")


async def _close(client) -> None:
    if client is not None:
        try:
            async with asyncio.timeout(CLOSE_TIMEOUT):
                await client.close()
        except (httpx.HTTPError, OSError, RuntimeError, TimeoutError) as error:
            logger.warning("Client connection cleanup failed (%s).", type(error).__name__)


async def _settle(awaitable):
    task = asyncio.create_task(awaitable)
    cancelled = False
    while True:
        try:
            return await asyncio.shield(task), cancelled
        except asyncio.CancelledError:
            if task.done() and task.cancelled():
                raise
            cancelled = True


class ValidationEnvironment:
    def __init__(
        self, store: ProjectStore, *, capacity_id: str, tenant_id: str, owner: str,
        client_factory: ClientFactory | None = None,
        managed_identity_client_id: str = "",
    ):
        self.store = store
        self.capacity_id = _uuid(capacity_id, "Validation capacity")
        self.tenant_id = _uuid(tenant_id, "Validation tenant")
        if not isinstance(owner, str) or not re.fullmatch(r"[0-9a-f]{64}", owner):
            raise AuthoringError(503, "Validation requires one explicitly configured project owner.")
        self.owner = owner
        self.managed_identity_client_id = _uuid(managed_identity_client_id, "Validation managed identity") if managed_identity_client_id else ""
        self.client_factory = client_factory or (
            (lambda: _managed_client(self.managed_identity_client_id)) if self.managed_identity_client_id
            else (lambda: _cli_client(self.tenant_id))
        )

    async def _cleanup(self, project: DemoProject, run: ExecutionRun, client) -> ExecutionRun:
        if not run.create_attempted:
            return run
        if not run.workspace_id:
            return _record(self.store, project, run.id, status="uncertain", error=(run.error or "") + " Workspace creation outcome is uncertain: no ID was received. No deletion by name was attempted.")
        if not run.workspace_owned:
            return _record(self.store, project, run.id, status="cleanup_failed", error="Workspace ownership could not be confirmed. Automatic cleanup was refused.")
        try:
            _record(self.store, project, run.id, status="cleaning")
            async with asyncio.timeout(CLEANUP_TIMEOUT):
                try:
                    observed = await client.get_workspace(run.workspace_id)
                except FabricError as error:
                    if error.status != 404:
                        raise
                else:
                    if str(observed.get("id", "")).lower() != run.workspace_id or observed.get("displayName") != run.workspace_name:
                        raise AuthoringError(409, "Validation workspace identity changed. Cleanup was refused.")
                    try:
                        await client.delete_workspace(run.workspace_id)
                    except FabricError as error:
                        if error.status != 404:
                            raise
                    delay = 0.25
                    while True:
                        try:
                            await client.get_workspace(run.workspace_id)
                        except FabricError as error:
                            if error.status == 404:
                                break
                            raise
                        await asyncio.sleep(delay)
                        delay = min(delay * 2, 5)
            return _record(self.store, project, run.id, cleaned=True, evidence=[*run.evidence, f"Cleanup confirmed: workspace {run.workspace_id} GET returned 404."])
        except Exception as error:
            logger.exception("Validation workspace cleanup failed (%s).", type(error).__name__, exc_info=False)
            return _record(self.store, project, run.id, status="cleanup_failed", error=f"Validation cleanup failed: {_error(error, client)}")

    async def __call__(self, project: DemoProject, package: DemoPackage) -> ValidationCheck:
        if project.owner != self.owner or (is_production() and not self.managed_identity_client_id):
            return ValidationCheck(name="execution", status="unavailable", detail="Validation requires the configured owner and an explicit managed identity in production.")
        project = project.model_copy(deep=True)
        package = package.model_copy(deep=True)
        client = None
        kusto_token = None
        run = None
        cancelled = False
        verified = False
        failure = None
        try:
            current = self.store.get(project.owner, project.id)
            _source(current, project, package)
            validate_package_definition(current.current.architecture, package)
            run = ExecutionRun(
                kind="validation", revision=current.current.number, architecture=current.current.architecture.model_copy(deep=True),
                architecture_fingerprint=current.current.fingerprint, package_fingerprint=fingerprint(package),
                operation_id=project.operation_id, workspace_name=f"fdg-validation-{uuid4().hex}", capacity_id=self.capacity_id,
            )

            def begin(current):
                _source(current, project, package)
                current.require_execution_slot()
                if any(previous.unresolved_resources and previous.status != "completed" for previous in current.executions):
                    raise AuthoringError(409, "A previous execution has unresolved resources. Reconcile it before validation.")
                current.executions.append(run.model_copy(deep=True))

            self.store.update(project.owner, project.id, begin)
            async with asyncio.timeout(EXECUTION_TIMEOUT):
                client, kusto_token = await self.client_factory()
                existing = await _preflight(client, run)

                def creating(current):
                    _source(current, project, package)
                    tracked = _run(current, run.id)
                    tracked.status = "running"
                    tracked.create_attempted = True

                self.store.update(project.owner, project.id, creating)
                run.create_attempted = True
                created = await client.create_workspace(run.workspace_name, run.capacity_id)
                run.workspace_id, run.workspace_owned = _created(created, run, existing)
                run = _record(self.store, project, run.id, workspace_id=run.workspace_id, workspace_owned=run.workspace_owned)
                await _assigned(client, run)
                _source(self.store.get(project.owner, project.id), project, package)

                async def on_item(logical_id, metadata):
                    run.items[logical_id] = copy.deepcopy(metadata)
                    _record(self.store, project, run.id, items=run.items)
                    _source(self.store.get(project.owner, project.id), project, package)

                executor = FabricPackageExecutor(client, kusto_token)
                items = await executor.deploy(run.architecture, package, run.workspace_id, on_item=on_item)
                run = _record(self.store, project, run.id, items=items, status="verifying")
                _source(self.store.get(project.owner, project.id), project, package)
                evidence = await executor.verify(run.architecture, package, run.workspace_id, items)
                if not evidence:
                    raise AuthoringError(422, "Execution returned no verification evidence.")
                _source(self.store.get(project.owner, project.id), project, package)
                run = _record(self.store, project, run.id, evidence=[f"Package SHA-256: {run.package_fingerprint}", *map(sanitize_authoring, evidence)])
                verified = True
        except asyncio.CancelledError as error:
            cancelled = True
            failure = _error(error, client, kusto_token)
        except Exception as error:
            logger.exception("Validation execution stopped (%s).", type(error).__name__, exc_info=False)
            failure = _error(error, client, kusto_token)
        finally:
            try:
                if run is not None:
                    tracked = self.store.get(project.owner, project.id)
                    if any(candidate.id == run.id for candidate in tracked.executions):
                        run = _record(
                            self.store, project, run.id, error=failure, workspace_id=run.workspace_id,
                            workspace_owned=run.workspace_owned, items=run.items,
                        )
                        run, interrupted = await _settle(self._cleanup(project, run, client))
                        cancelled = cancelled or interrupted
                        if run.status not in {"cleanup_failed", "uncertain"}:
                            try:
                                _source(self.store.get(project.owner, project.id), project, package)
                            except AuthoringError as error:
                                failure = _error(error)
                            status = "cancelled" if cancelled else "completed" if verified and run.cleaned and not failure else "failed"
                            run = _record(self.store, project, run.id, status=status, error=failure or ("Validation cancelled." if cancelled else None), finished_at=timestamp())
                        else:
                            run = _record(self.store, project, run.id, finished_at=timestamp())
            finally:
                _, interrupted = await _settle(_close(client))
                cancelled = cancelled or interrupted
        if cancelled:
            raise asyncio.CancelledError
        if run and run.status == "completed":
            detail = f"Execution {run.id}; package {run.package_fingerprint}; workspace {run.workspace_id}; cleanup confirmed by GET 404. " + " ".join(run.evidence)
            return ValidationCheck(name="execution", status="passed", detail=detail[:2000])
        return ValidationCheck(name="execution", status="failed", detail=(run.error if run and run.error else failure or "Validation did not complete.")[:2000])


async def record_target_cleanup(store: ProjectStore, project: DemoProject, client: FabricClient, job_id: str, workspace_id: str) -> DemoProject:
    run = next((entry for entry in project.executions if entry.kind == "deploy" and entry.job_id == job_id and entry.workspace_id == workspace_id), None)
    if not run or run.active or not run.workspace_owned:
        raise AuthoringError(409, "The stopped deployment's owned workspace must match the cleanup request.")
    try:
        await client.get_workspace(workspace_id)
    except FabricError as error:
        if error.status != 404:
            raise AuthoringError(error.status, "Could not confirm workspace deletion.") from None
    else:
        raise AuthoringError(409, "Workspace deletion is not yet confirmed.")

    def update(current):
        tracked = _run(current, run.id)
        if tracked.active or tracked.workspace_id != workspace_id or tracked.job_id != job_id:
            raise AuthoringError(409, "The deployment changed during cleanup verification.")
        if not tracked.cleaned:
            tracked.cleaned = True
            tracked.evidence.append(f"Cleanup confirmed: workspace {workspace_id} GET returned 404.")

    return await asyncio.to_thread(store.update, project.owner, project.id, update)


async def reconcile_target_cleanup(store: ProjectStore, project: DemoProject, client: FabricClient) -> DemoProject:
    run = next((entry for entry in reversed(project.executions) if entry.kind == "deploy" and entry.job_id == project.deployment_job_id), None)
    if not run or run.active or not run.workspace_owned or not run.workspace_id or project.operation_id:
        raise AuthoringError(409, "The deployment must be stopped and its owned workspace identified before cleanup can be reconciled.")
    try:
        await client.get_workspace(run.workspace_id)
    except FabricError as error:
        if error.status != 404:
            raise AuthoringError(error.status, "Could not confirm target workspace cleanup. No deployment was started.") from None
    else:
        raise AuthoringError(409, "The target workspace still exists. Use Monitoring for explicit cleanup before retrying.")

    def reconciled(current):
        if current.operation_id or current.deployment_job_id != run.job_id:
            raise AuthoringError(409, "The project changed while cleanup was being checked.")
        current.require_revision(project.current.number, project.current.fingerprint)
        tracked = _run(current, run.id)
        tracked.cleaned = True
        tracked.evidence.append(f"Cleanup reconciled: workspace {run.workspace_id} GET returned 404.")
        current.status = "ready"
        current.require_ready_build(current.current.number, current.current.fingerprint, current.builds[-1].id, current.builds[-1].fingerprint)
        current.deployment_job_id = None
        current.error = None

    return await asyncio.to_thread(store.update, project.owner, project.id, reconciled)


def _deployment_source(current: DemoProject, run: ExecutionRun) -> None:
    current.require_operation(run.operation_id, "deploy")
    if current.status != "deploying" or current.deployment_job_id != run.job_id:
        raise AuthoringError(409, "The pinned deployment is no longer active.")


def _workspace_links(workspace_id: str | None) -> dict:
    return {
        "workspaceId": workspace_id,
        "workspaceUrl": f"https://app.fabric.microsoft.com/groups/{workspace_id}" if workspace_id else None,
    }


def _partial_error(detail: str, run: ExecutionRun) -> str:
    if run.workspace_id:
        return f"{detail} Partial resources may remain in workspace {run.workspace_id}. Use Monitoring for explicit cleanup; the target was not deleted."
    if run.create_attempted:
        return f"{detail} Workspace creation outcome is uncertain: no ID was received. Partial resources may exist. Reconcile in Monitoring; do not retry or delete by name."
    return detail


async def run_deployment(
    store: ProjectStore, project: DemoProject, client: FabricClient, kusto_token: str | None,
    *, jobs=job_store,
) -> None:
    job_id = project.deployment_job_id
    run = None
    claimed = False
    cancelled = False
    step_name = "preflight"

    def event(kind, data):
        jobs.emit_event(job_id, {"event": kind, "data": data})

    def step(name, status, **fields):
        event("step", {"name": name, "status": status, **fields})

    try:
        job = jobs.get_job(job_id) if job_id else None
        if job is None:
            raise AuthoringError(409, "Create and pin a deployment job before starting the runtime.")
        snapshot = store.get(project.owner, project.id)
        run = next((candidate for candidate in snapshot.executions if candidate.kind == "deploy" and candidate.job_id == job_id), None)
        if not run or job.workspace_name != run.workspace_name:
            raise AuthoringError(409, "The job does not match the recorded target workspace.")
        if run.status != "pending":
            return

        def claim(current):
            _deployment_source(current, run)
            tracked = _run(current, run.id)
            if tracked.status != "pending" or any(candidate.id != run.id and candidate.active for candidate in current.executions):
                raise AuthoringError(409, "Another execution is already active for this project.")
            if job.status != "pending":
                raise AuthoringError(409, "This deployment job is no longer pending.")
            tracked.status = "running"

        snapshot = store.update(project.owner, project.id, claim)
        claimed = True
        run = _run(snapshot, run.id)
        plan = [
            {"name": "preflight", "label": "Check package and capacity", "status": "pending"},
            {"name": "workspace", "label": "Create new workspace", "status": "pending"},
            {"name": "artifacts", "label": "Deploy validated package", "status": "pending"},
            *[{"name": f"item:{item.id}", "label": item.name, "status": "pending"} for item in run.architecture.items],
            {"name": "verify", "label": "Verify deployed package", "status": "pending"},
            {"name": "done", "label": "Deployment complete", "status": "pending"},
        ]
        event("plan", plan)
        step("preflight", "running")
        async with asyncio.timeout(EXECUTION_TIMEOUT):
            build = next((candidate for candidate in snapshot.builds if candidate.id == run.build_id), None)
            if (
                not build or not build.passed() or build.revision != run.revision
                or build.fingerprint != run.package_fingerprint
                or build.package.architecture_fingerprint != run.architecture_fingerprint
                or fingerprint(run.architecture) != run.architecture_fingerprint
            ):
                raise AuthoringError(409, "The pinned package or architecture failed its integrity check.")
            package = build.package.model_copy(deep=True)
            validate_package_definition(run.architecture, package)
            existing = await _preflight(client, run)
            step("preflight", "completed")
            step_name = "workspace"

            def creating(current):
                _deployment_source(current, run)
                _run(current, run.id).create_attempted = True

            store.update(project.owner, project.id, creating)
            run.create_attempted = True
            step("workspace", "running", detail=json.dumps({
                "workspaceName": run.workspace_name, "capacityId": run.capacity_id,
                "packageFingerprint": run.package_fingerprint,
            }, sort_keys=True))
            created = await client.create_workspace(run.workspace_name, run.capacity_id)
            run.workspace_id, run.workspace_owned = _created(created, run, existing)
            try:
                run = _record(store, project, run.id, workspace_id=run.workspace_id, workspace_owned=run.workspace_owned)
            finally:
                step("workspace", "running", itemId=run.workspace_id, **_workspace_links(run.workspace_id))
            await _assigned(client, run)
            _deployment_source(store.get(project.owner, project.id), run)
            step("workspace", "completed", itemId=run.workspace_id, **_workspace_links(run.workspace_id))
            step_name = "artifacts"
            step("artifacts", "running")

            async def on_item(logical_id, metadata):
                run.items[logical_id] = copy.deepcopy(metadata)
                try:
                    _record(store, project, run.id, items=run.items)
                finally:
                    step(f"item:{logical_id}", "completed", itemId=metadata["id"], detail=json.dumps(metadata, sort_keys=True), **_workspace_links(run.workspace_id))
                _deployment_source(store.get(project.owner, project.id), run)

            executor = FabricPackageExecutor(client, kusto_token)
            items = await executor.deploy(run.architecture, package, run.workspace_id, on_item=on_item)
            run = _record(store, project, run.id, items=items, status="verifying")
            step("artifacts", "completed")
            step_name = "verify"
            step("verify", "running")
            _deployment_source(store.get(project.owner, project.id), run)
            evidence = await executor.verify(run.architecture, package, run.workspace_id, items)
            if not evidence:
                raise AuthoringError(422, "Deployment returned no verification evidence.")
            evidence = [f"Package SHA-256: {run.package_fingerprint}", *map(sanitize_authoring, evidence)]

            def completed(current):
                _deployment_source(current, run)
                tracked = _run(current, run.id)
                tracked.status = "completed"
                tracked.evidence = evidence
                tracked.error = None
                tracked.finished_at = timestamp()
                current.status = "deployed"
                current.error = None
                current.operation_id = current.operation_kind = None

            store.update(project.owner, project.id, completed)
            step("verify", "completed", detail="\n".join(evidence))
            result = {**_workspace_links(run.workspace_id), "items": items, "packageFingerprint": run.package_fingerprint}
            step("done", "completed", detail=json.dumps(result, sort_keys=True))
            jobs.set_status(job_id, "completed")
            event("done", result)
    except (Exception, asyncio.CancelledError) as error:
        if not claimed:
            raise
        cancelled = isinstance(error, asyncio.CancelledError)
        message = _partial_error(_error(error, client, kusto_token), run)

        def failed(current):
            tracked = _run(current, run.id)
            tracked.workspace_id = run.workspace_id
            tracked.workspace_owned = run.workspace_owned
            tracked.items = copy.deepcopy(run.items)
            tracked.status = "uncertain" if run.create_attempted and not run.workspace_id else "cancelled" if cancelled else "failed"
            tracked.error = message
            tracked.finished_at = timestamp()
            if current.deployment_job_id == job_id and current.operation_id == run.operation_id:
                current.status = "cancelled" if cancelled else "failed"
                current.error = message
                current.operation_id = current.operation_kind = None

        try:
            store.update(project.owner, project.id, failed)
        finally:
            step(step_name, "failed", detail=message, **_workspace_links(run.workspace_id))
            event("error", {"message": message, **_workspace_links(run.workspace_id)})
            jobs.set_status(job_id, "cancelled" if cancelled else "failed")
    finally:
        try:
            _, interrupted = await _settle(_close(client))
            cancelled = cancelled or interrupted
        finally:
            if claimed:
                event("_done", {})
    if cancelled:
        raise asyncio.CancelledError


_ARCHIVE_MODULES = (
    "__init__.py", "authoring.py", "authoring_fabric.py", "fabric_client.py",
    "authoring_build.py", "authoring_model.py", "authoring_store.py", "auth.py",
    "config.py", "fabby.py", "deployer.py", "azure_client.py", "report_builder.py",
    "report_generic.py", "foundry_iq_client.py",
)

_LAUNCHER = r'''import argparse
import asyncio
import json
import os
from pathlib import Path
import re
from uuid import UUID, uuid4

from azure.identity.aio import AzureCliCredential

from app.authoring import (
    Architecture, AuthoringError, DemoPackage, PreparedBuild, fingerprint,
)
from app.authoring_fabric import FabricPackageExecutor, validate_package_definition
from app.fabric_client import FabricClient


ROOT = Path(__file__).resolve().parent


def load_package():
    architecture = Architecture.model_validate_json((ROOT / "architecture.json").read_bytes())
    package = DemoPackage.model_validate_json((ROOT / "package.json").read_bytes())
    validation = json.loads((ROOT / "validation.json").read_bytes())
    build = PreparedBuild(
        id=validation["buildId"], revision=validation["revision"], package=package,
        fingerprint=validation["packageFingerprint"], checks=validation["checks"],
    )
    if (
        validation.get("scope") != "package" or not build.passed()
        or fingerprint(architecture) != validation["architectureFingerprint"]
        or package.architecture_fingerprint != fingerprint(architecture)
    ):
        raise AuthoringError(409, "The package does not match its package validation receipt.")
    validate_package_definition(architecture, package)
    return architecture, package


async def deploy(arguments):
    architecture, package = load_package()
    capacity_id = str(UUID(arguments.capacity_id))
    tenant = str(UUID(arguments.tenant)) if arguments.tenant else ""
    name = arguments.workspace_name
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _()-]{0,99}", name) or name != name.strip():
        raise AuthoringError(422, "Choose a valid new workspace name of 1-100 characters.")
    receipt_path = Path(arguments.receipt).resolve() if arguments.receipt else ROOT / ("deployment-receipt-" + uuid4().hex + ".json")
    receipt = {
        "packageFingerprint": fingerprint(package), "workspaceName": name,
        "capacityId": capacity_id, "workspaceId": None, "items": {},
        "status": "preflight", "createAttempted": False, "evidence": [], "error": None,
    }
    with receipt_path.open("x", encoding="utf-8") as stream:
        json.dump(receipt, stream, sort_keys=True, indent=2)

    def save():
        temporary = receipt_path.with_name(receipt_path.name + ".tmp")
        with temporary.open("x", encoding="utf-8") as stream:
            json.dump(receipt, stream, sort_keys=True, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, receipt_path)

    client = None
    try:
        async with asyncio.timeout(1800):
            async with AzureCliCredential(tenant_id=tenant, process_timeout=10) as credential:
                fabric = await credential.get_token("https://api.fabric.microsoft.com/.default")
                storage = await credential.get_token("https://storage.azure.com/.default")
                kusto = await credential.get_token("https://kusto.kusto.windows.net/.default")
            client = FabricClient(fabric.token, storage_token=storage.token)
            capacities = await client.list_capacities()
            if not any(str(capacity.get("id", "")).lower() == capacity_id and str(capacity.get("state", "")).lower() == "active" for capacity in capacities):
                raise AuthoringError(409, "The selected capacity is not active or accessible.")
            workspaces = await client.list_workspaces()
            if any(str(workspace.get("displayName", "")).casefold() == name.casefold() for workspace in workspaces):
                raise AuthoringError(409, "The workspace name already exists. This launcher never reuses workspaces.")
            existing = {str(workspace.get("id", "")).lower() for workspace in workspaces}
            receipt.update(status="creating", createAttempted=True)
            save()
            created = await client.create_workspace(name, capacity_id)
            workspace_id = str(UUID(created["id"]))
            receipt["workspaceId"] = workspace_id
            save()
            if workspace_id in existing or created.get("displayName") != name:
                raise AuthoringError(409, "The created workspace identity could not be confirmed.")
            observed = await client.get_workspace(workspace_id)
            if str(observed.get("id", "")).lower() != workspace_id or observed.get("displayName") != name or str(observed.get("capacityId", "")).lower() != capacity_id:
                raise AuthoringError(409, "The workspace identity or selected capacity assignment could not be confirmed.")

            async def on_item(logical_id, metadata):
                receipt["items"][logical_id] = dict(metadata)
                save()

            executor = FabricPackageExecutor(client, kusto.token)
            receipt["status"] = "deploying"
            save()
            items = await executor.deploy(architecture, package, workspace_id, on_item=on_item)
            receipt.update(items=items, status="verifying")
            save()
            evidence = await executor.verify(architecture, package, workspace_id, items)
            if not evidence:
                raise AuthoringError(422, "No deployment verification evidence was returned.")
            receipt.update(evidence=evidence, status="completed")
            save()
            print("Verified workspace: https://app.fabric.microsoft.com/groups/" + workspace_id)
            print("Receipt: " + str(receipt_path))
            return 0
    except (Exception, asyncio.CancelledError) as error:
        unknown = receipt["createAttempted"] and not receipt["workspaceId"]
        cancelled = isinstance(error, asyncio.CancelledError)
        message = "Deployment stopped (" + type(error).__name__ + ")."
        if unknown:
            message += " Workspace creation outcome is uncertain: no ID was received. Do not retry or delete by name."
        elif receipt["workspaceId"]:
            message += " Partial resources may remain. Review the workspace and receipt for explicit cleanup."
        receipt.update(status="uncertain" if unknown else "cancelled" if cancelled else "failed", error=message)
        save()
        print(message + " No target workspace was automatically deleted.")
        print("Receipt: " + str(receipt_path))
        return 1
    finally:
        if client is not None:
            try:
                async with asyncio.timeout(10):
                    await client.close()
            except Exception:
                pass


def main():
    parser = argparse.ArgumentParser(description="Deploy this validated package to a new workspace using your local az login credentials (Python 3.11+).")
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("deploy", help="Explicitly create and verify a new workspace; never delete it automatically.")
    command.add_argument("--workspace-name", required=True)
    command.add_argument("--capacity-id", required=True)
    command.add_argument("--tenant", help="Optional Azure tenant UUID for your az login identity.")
    command.add_argument("--receipt", help="New local JSON receipt path; existing files are never overwritten.")
    arguments = parser.parse_args()
    try:
        return asyncio.run(deploy(arguments))
    except Exception as error:
        print("Deployment did not start (" + type(error).__name__ + "). Check arguments and package integrity.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
'''


def package_archive(project: DemoProject) -> bytes:
    project = project.model_copy(deep=True)
    if not project.current or not project.builds:
        raise AuthoringError(409, "Prepare and validate the current approved package before downloading.")
    build = project.require_ready_build(
        project.current.number, project.current.fingerprint,
        project.builds[-1].id, project.builds[-1].fingerprint,
    )
    project.require_execution_slot()
    if any(run.unresolved_resources and (run.kind == "validation" or run.status != "completed") for run in project.executions):
        raise AuthoringError(409, "Resolve outstanding execution resources before downloading.")
    architecture = project.current.architecture
    validate_package_definition(architecture, build.package)
    validation = {
        "scope": "package", "revision": build.revision, "buildId": build.id,
        "architectureFingerprint": project.current.fingerprint, "packageFingerprint": build.fingerprint,
        "checks": [check.model_dump(mode="json") for check in build.checks],
    }
    documents = {
        "architecture.json": json.dumps(architecture.model_dump(mode="json"), sort_keys=True, indent=2) + "\n",
        "package.json": json.dumps(build.package.model_dump(mode="json"), sort_keys=True, indent=2) + "\n",
        "validation.json": json.dumps(validation, sort_keys=True, indent=2) + "\n",
        "presenter.txt": "\n".join(f"{index}. {text}" for index, text in enumerate(build.package.presenter_steps, 1)) + "\n",
        **{f"artifacts/{artifact.path}": artifact.content for artifact in build.package.artifacts},
    }
    if any(sanitize_authoring(content) != content for content in documents.values()):
        raise AuthoringError(422, "The export contains credential-shaped content. Prepare and validate a credential-free package.")
    files = {name: content.encode("utf-8") for name, content in documents.items()}
    app_directory = Path(__file__).resolve().parent
    files.update({f"app/{name}": (app_directory / name).read_bytes() for name in _ARCHIVE_MODULES})
    files["requirements.txt"] = (app_directory.parent / "requirements.txt").read_bytes()
    files["deploy.py"] = _LAUNCHER.encode("utf-8")
    output = io.BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED, compresslevel=9) as archive:
        for name, content in sorted(files.items()):
            entry = ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            entry.compress_type = ZIP_DEFLATED
            archive.writestr(entry, content)
    return output.getvalue()