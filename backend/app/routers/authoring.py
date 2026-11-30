import asyncio
import logging
import re
from functools import lru_cache
from pathlib import Path
from typing import Annotated
from uuid import UUID

from azure.identity import AzureCliCredential, ManagedIdentityCredential
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRoute
from pydantic import Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.auth import (
    get_kusto_token,
    get_storage_token,
    get_user_id,
    get_user_token,
    is_production,
)
from app.authoring import AuthoringError, Contract, DemoProject, sanitize_authoring
from app.authoring_agents import DesignAgents
from app.authoring_build import PackageBuilder
from app.authoring_model import AuthoringModel
from app.authoring_runtime import (
    package_archive,
    reconcile_target_cleanup,
    run_deployment,
)
from app.authoring_sandbox import SessionSandbox
from app.authoring_store import PostgresProjectStore, ProjectStore
from app.config import Settings, get_settings
from app.deployment_control import require_deployments_open
from app.fabby_limits import SlidingWindowLimiter, rate_limit_path
from app.fabric_client import FabricClient
from app.job_store import job_store
from app.routers.fabby import require_fabby_user

logger = logging.getLogger(__name__)
_active: dict[str, asyncio.Task] = {}
_stores: set[ProjectStore] = set()
_launch_lock = asyncio.Lock()
SettingsDependency = Annotated[Settings, Depends(get_settings)]


class AuthoringRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def bounded(request: Request):
            try:
                if request.method == "POST":
                    if request.headers.get("content-encoding", "identity") != "identity":
                        raise HTTPException(415, "Compressed authoring requests are not supported.")
                    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
                        raise HTTPException(415, "Use application/json.")
                    body = bytearray()
                    async with asyncio.timeout(10):
                        async for chunk in request.stream():
                            body.extend(chunk)
                            if len(body) > 64000:
                                raise HTTPException(413, "The authoring request is too large.")
                    request._body = bytes(body)
                async with asyncio.timeout(30):
                    response = await handler(request)
            except AuthoringError as error:
                response = JSONResponse(status_code=error.status_code, content={"detail": error.detail})
            except StarletteHTTPException as error:
                response = JSONResponse(status_code=error.status_code, content={"detail": error.detail}, headers=error.headers)
            except RequestValidationError:
                response = JSONResponse(status_code=422, content={"detail": "Invalid authoring request. Check the brief or current architecture version."})
            except TimeoutError:
                response = JSONResponse(status_code=504, content={"detail": "The authoring request timed out. Refresh the project before retrying."})
            except Exception as error:
                logger.exception("Authoring request failed: %s", type(error).__name__, exc_info=False)
                response = JSONResponse(status_code=503, content={"detail": "The authoring service is unavailable. No deployment was started."})
            response.headers["Cache-Control"] = "no-store"
            return response

        return bounded


class CreateRequest(Contract):
    brief: str = Field(min_length=1, max_length=12000)


class RevisionRequest(Contract):
    revision: int = Field(ge=1)
    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")


class ChangeRequest(RevisionRequest):
    request: str = Field(min_length=1, max_length=12000)


class DeployRequest(RevisionRequest):
    build_id: str
    package_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    workspace_name: str = Field(min_length=1, max_length=100)
    capacity_id: str


async def require_authoring_owner(request: Request, settings: SettingsDependency) -> str:
    if not settings.authoring_enabled:
        raise HTTPException(404, "Demo creation is not enabled.")
    if is_production():
        require_production_configuration(settings)
    await require_fabby_user(request)
    owner = request.state.fabby_user_hash
    if settings.authoring_allowed_owners and owner not in settings.authoring_allowed_owners:
        raise HTTPException(403, "Demo creation is not enabled for this account.")
    return owner


def require_production_configuration(settings: Settings) -> None:
    required = (
        settings.authoring_database_url, settings.authoring_database_managed_identity_client_id,
        settings.authoring_session_pool_endpoint, settings.authoring_session_pool_resource_id,
        settings.authoring_sandbox_managed_identity_client_id,
        settings.fabby_azure_openai_endpoint, settings.fabby_azure_openai_deployment,
    )
    if not all(required):
        raise AuthoringError(503, "Production demo creation requires configured durable storage, isolated data execution, and a model.")
    try:
        for value in (
            settings.authoring_database_managed_identity_client_id, settings.authoring_sandbox_managed_identity_client_id,
        ):
            UUID(value)
        if any(not re.fullmatch(r"[0-9a-f]{64}", owner) for owner in settings.authoring_allowed_owners):
            raise ValueError
        PostgresProjectStore(settings.authoring_database_url)
        SessionSandbox(settings.authoring_session_pool_endpoint, settings.authoring_session_pool_resource_id)
    except ValueError:
        raise AuthoringError(503, "Production authoring configuration is invalid.") from None


@lru_cache(maxsize=4)
def project_store(configured: str, database_url: str = "", client_id: str = "", tenant_id: str = "", production: bool = False) -> ProjectStore:
    if database_url:
        if production and not client_id:
            raise AuthoringError(503, "Production project storage requires an explicit managed identity.")
        credential = ManagedIdentityCredential(client_id=client_id, connection_timeout=5, read_timeout=10, retry_total=0) if production else AzureCliCredential(tenant_id=tenant_id or None, process_timeout=10)
        store = PostgresProjectStore(database_url, credential=credential)
        try:
            store.acquire_runner()
            store.recover_interrupted()
        except Exception:
            store.close()
            raise
    else:
        if production:
            raise AuthoringError(503, "Production project storage cannot use local SQLite.")
        path = Path(configured) if configured else Path(__file__).resolve().parents[2] / "data" / "authoring.sqlite3"
        store = ProjectStore(path)
        store.recover_interrupted()
    _stores.add(store)
    return store


def get_store(settings: SettingsDependency) -> ProjectStore:
    return project_store(
        settings.authoring_store_path, settings.authoring_database_url,
        settings.authoring_database_managed_identity_client_id, settings.azure_tenant_id, is_production(),
    )


async def startup(settings: Settings) -> None:
    if not settings.authoring_enabled:
        return
    if is_production():
        require_production_configuration(settings)
    await asyncio.to_thread(get_store, settings)


OwnerDependency = Annotated[str, Depends(require_authoring_owner)]
StoreDependency = Annotated[ProjectStore, Depends(get_store)]


def project_detail(project: DemoProject) -> dict:
    result = project.model_dump(exclude={"owner", "checkpoints", "builds"})
    result["current_revision"] = project.current.model_dump() if project.current else None
    result["build"] = project.builds[-1].model_dump() if project.builds else None
    result["can_deploy"] = False
    if project.can_deploy:
        try:
            project.require_ready_build(project.current.number, project.current.fingerprint, project.builds[-1].id, project.builds[-1].fingerprint)
            result["can_deploy"] = True
        except AuthoringError:
            pass
    return result


async def run_operation(store: ProjectStore, project: DemoProject, settings: Settings):
    try:
        async with asyncio.timeout(2400):
            model = AuthoringModel(settings)
            if project.operation_kind == "design":
                await DesignAgents(store, model).run(project)
            elif project.operation_kind == "prepare":
                sandbox = None
                if settings.authoring_session_pool_endpoint:
                    sandbox = SessionSandbox(
                        settings.authoring_session_pool_endpoint, settings.authoring_session_pool_resource_id,
                        managed_identity_client_id=settings.authoring_sandbox_managed_identity_client_id,
                        tenant_id=settings.azure_tenant_id,
                    )
                await PackageBuilder(store, model, settings.authoring_sandbox_image, data_executor=sandbox).run(project)
    except asyncio.CancelledError:
        def cancelled(saved):
            if saved.operation_id == project.operation_id:
                saved.cancel()
        await asyncio.to_thread(store.update, project.owner, project.id, cancelled)
    except Exception as error:
        detail = error.detail if isinstance(error, AuthoringError) else "The agent run stopped unexpectedly. Completed work is saved; review the project before retrying."
        logger.exception("Authoring operation failed: %s", type(error).__name__, exc_info=False)
        def failed(saved):
            if saved.operation_id == project.operation_id:
                saved.status = "failed"
                saved.error = sanitize_authoring(detail)[:2000]
                saved.operation_id = saved.operation_kind = None
                if saved.progress and saved.progress[-1].status == "running":
                    saved.progress[-1].status = "failed"
                    saved.progress[-1].detail = saved.error[:1000]
        await asyncio.to_thread(store.update, project.owner, project.id, failed)
    finally:
        if _active.get(project.id) is asyncio.current_task():
            _active.pop(project.id, None)


async def launch(store: ProjectStore, settings: Settings, transition, project_id: str | None = None) -> dict:
    async with _launch_lock:
        if len(_active) >= 2 and project_id not in _active:
            raise AuthoringError(503, "The authoring workers are busy. Try again after an active run finishes.")
        project = await asyncio.to_thread(transition)
        previous = _active.get(project.id)
        if previous:
            previous.cancel()
        _active[project.id] = asyncio.create_task(run_operation(store, project, settings))
        return project_detail(project)


async def consume_limit(owner: str, store: ProjectStore):
    if isinstance(store, PostgresProjectStore):
        retry = await asyncio.to_thread(store.consume_request, owner)
    else:
        limiter = SlidingWindowLimiter(rate_limit_path().with_name("authoring-limits.sqlite3"))
        retry = await asyncio.to_thread(limiter.consume, owner)
    if retry:
        raise AuthoringError(429, "The per-user authoring request limit was reached. Retry later.")


async def shutdown():
    tasks = list(_active.values())
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    for store in _stores:
        if isinstance(store, PostgresProjectStore):
            await asyncio.to_thread(store.close)
    _stores.clear()
    project_store.cache_clear()


router = APIRouter(prefix="/api/authoring", tags=["authoring"], route_class=AuthoringRoute)


@router.post("/readiness")
async def production_readiness(request: Request, settings: SettingsDependency):
    if not settings.authoring_allowed_owners:
        raise HTTPException(404, "Readiness checks are restricted to configured operators.")
    await require_fabby_user(request)
    owner = request.state.fabby_user_hash
    if owner not in settings.authoring_allowed_owners:
        raise HTTPException(403, "This account cannot run readiness checks.")
    require_production_configuration(settings)
    async with _launch_lock:
        if _active:
            raise AuthoringError(409, "Wait for active authoring work before checking readiness.")
        stage = "database"
        try:
            store = await asyncio.to_thread(get_store, settings)
            await consume_limit(owner, store)
            await asyncio.to_thread(store.list, owner)
            stage = "isolated execution"
            sandbox = SessionSandbox(
                settings.authoring_session_pool_endpoint, settings.authoring_session_pool_resource_id,
                managed_identity_client_id=settings.authoring_sandbox_managed_identity_client_id,
                tenant_id=settings.azure_tenant_id,
            )
            source = "import json\nprint(json.dumps({'tables':[{'name':'readiness','columns':[{'name':'value','type':'long'}],'rows':[{'value':1}]}]}))"
            generated = await sandbox(source)
            if generated.tables[0].rows != [{"value": 1}]:
                raise AuthoringError(503, "The isolated readiness execution returned the wrong result.")
        except AuthoringError as error:
            raise AuthoringError(error.status_code, f"Readiness {stage}: {error.detail}") from None
        except Exception as error:
            logger.error("Authoring readiness stage=%s exception=%s", stage, type(error).__name__)
            raise AuthoringError(503, f"Readiness failed at {stage} ({type(error).__name__}). No deployment was started.") from None
        return {"database": "passed", "isolated_execution": "passed", "session_cleanup": "passed", "fabric_access": "not_required", "authoring_enabled": settings.authoring_enabled}


@router.get("/projects")
async def list_projects(owner: OwnerDependency, store: StoreDependency):
    projects = await asyncio.to_thread(store.list, owner)
    return [{
        "id": project.id, "title": project.current.architecture.title if project.current else project.brief[:80],
        "brief": project.brief, "status": project.status, "revision": project.current.number if project.current else 0,
        "created_at": project.created_at, "updated_at": project.updated_at,
    } for project in projects]


@router.post("/projects")
async def create_project(body: CreateRequest, owner: OwnerDependency, store: StoreDependency, settings: SettingsDependency):
    await consume_limit(owner, store)
    brief = sanitize_authoring(body.brief).strip()
    return await launch(store, settings, lambda: store.create(owner, brief))


@router.get("/projects/{project_id}")
async def get_project(project_id: UUID, owner: OwnerDependency, store: StoreDependency):
    return project_detail(await asyncio.to_thread(store.get, owner, str(project_id)))


@router.post("/projects/{project_id}/revise")
async def revise_project(project_id: UUID, body: ChangeRequest, owner: OwnerDependency, store: StoreDependency, settings: SettingsDependency):
    await consume_limit(owner, store)
    identifier = str(project_id)
    return await launch(store, settings, lambda: store.update(owner, identifier, lambda project: project.revise(body.revision, body.fingerprint, sanitize_authoring(body.request))), identifier)


@router.post("/projects/{project_id}/approve")
async def approve_project(project_id: UUID, body: RevisionRequest, owner: OwnerDependency, store: StoreDependency, settings: SettingsDependency):
    await consume_limit(owner, store)
    identifier = str(project_id)
    def approve(project):
        project.approve(body.revision, body.fingerprint)
        project.begin_preparation()
    return await launch(store, settings, lambda: store.update(owner, identifier, approve), identifier)


@router.post("/projects/{project_id}/retry")
async def retry_project(project_id: UUID, request: Request, owner: OwnerDependency, store: StoreDependency, settings: SettingsDependency):
    await consume_limit(owner, store)
    identifier = str(project_id)
    project = await asyncio.to_thread(store.get, owner, identifier)
    if project.deployment_job_id and project.status in {"failed", "cancelled", "interrupted"}:
        authorization = request.headers.get("authorization", "").split()
        token = authorization[1] if len(authorization) == 2 else await get_user_token(None)
        client = FabricClient(token)
        try:
            return project_detail(await reconcile_target_cleanup(store, project, client))
        finally:
            await client.close()
    return await launch(store, settings, lambda: store.update(owner, identifier, lambda project: project.retry()), identifier)


@router.post("/projects/{project_id}/cancel")
async def cancel_project(project_id: UUID, owner: OwnerDependency, store: StoreDependency):
    identifier = str(project_id)
    project = await asyncio.to_thread(store.update, owner, identifier, lambda saved: saved.cancel())
    task = _active.get(identifier)
    if task:
        task.cancel()
    return project_detail(project)


@router.get("/projects/{project_id}/package")
async def get_package(project_id: UUID, owner: OwnerDependency, store: StoreDependency):
    project = await asyncio.to_thread(store.get, owner, str(project_id))
    archive = await asyncio.to_thread(package_archive, project)
    return Response(
        content=archive, media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="demo-{project.id}.zip"'},
    )


@router.post("/projects/{project_id}/deploy")
async def deploy_project(
    project_id: UUID, body: DeployRequest, request: Request,
    owner: OwnerDependency, store: StoreDependency,
):
    require_deployments_open()
    identifier = str(project_id)
    async with _launch_lock:
        project = await asyncio.to_thread(store.get, owner, identifier)
        if project.deployment_job_id:
            project.begin_deployment(body.revision, body.fingerprint, body.build_id, body.package_fingerprint, body.workspace_name, body.capacity_id, project.deployment_job_id)
            return {"job_id": project.deployment_job_id}
        project.require_ready_build(body.revision, body.fingerprint, body.build_id, body.package_fingerprint)
        if len(_active) >= 2:
            raise AuthoringError(503, "The authoring workers are busy. Try again after an active run finishes.")
        authorization = request.headers.get("authorization", "").split()
        token = authorization[1] if len(authorization) == 2 else await get_user_token(None)
        types = {item.item_type for item in project.current.architecture.items}
        storage_token = await get_storage_token(request, None) if types & {"Lakehouse", "Notebook"} else None
        kusto_token = await get_kusto_token(request) if types & {"Eventhouse", "KQLDatabase"} else None
        client = FabricClient(token, storage_token=storage_token)
        job = None
        try:
            user_id = await asyncio.to_thread(get_user_id, token)
            job = job_store.create_job(demo_id=f"custom-{identifier}", workspace_name=body.workspace_name, user_id=user_id, scenario_id="custom")
            project = await asyncio.to_thread(store.update, owner, identifier, lambda saved: saved.begin_deployment(
                body.revision, body.fingerprint, body.build_id, body.package_fingerprint,
                body.workspace_name, body.capacity_id, job.job_id,
            ))
            task = asyncio.create_task(run_deployment(store, project, client, kusto_token, jobs=job_store))
            _active[identifier] = task
            task.add_done_callback(lambda finished: _active.pop(identifier, None) if _active.get(identifier) is finished else None)
            job_store.set_task(job.job_id, task)
        except BaseException:
            await client.close()
            if job:
                job_store.emit_event(job.job_id, {"event": "error", "data": {"message": "The deployment request could not be pinned. No workspace creation was started."}})
                job_store.set_status(job.job_id, "failed")
            raise
        return {"job_id": project.deployment_job_id}