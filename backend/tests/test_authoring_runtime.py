import asyncio
import io
import json
import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4
from zipfile import ZipFile

from test_authoring_fabric import FakeFabric, lakehouse_package

from app.authoring import (
    REQUIRED_CHECKS,
    Architecture,
    ArchitectureItem,
    Artifact,
    AuthoringError,
    DemoPackage,
    DemoProject,
    ExecutionRun,
    ValidationCheck,
    fingerprint,
)
from app.authoring_runtime import ValidationEnvironment, _managed_client, package_archive, record_target_cleanup, run_deployment
from app.authoring_store import ProjectStore
from app.fabric_client import FabricError
from app.job_store import JobStore

OWNER = "a" * 64
CAPACITY = "11111111-1111-4111-8111-111111111111"
TENANT = "22222222-2222-4222-8222-222222222222"
WORKSPACE = "33333333-3333-4333-8333-333333333333"


def ready_project():
    project = DemoProject(owner=OWNER, brief="A small validated lakehouse demo")
    architecture = Architecture(
        title="Lakehouse demo", summary="Validate a local package in an isolated workspace.",
        requirements=["One lakehouse"], data_design="Synthetic rows", expected_results=["Rows verified"],
        items=[ArchitectureItem(id="lake", name="Lake", item_type="Lakehouse", purpose="Store rows", agent="data")],
    )
    project.publish_architecture(project.operation_id, architecture, "Initial design", ["architect"])
    project.approve(project.current.number, project.current.fingerprint)
    project.begin_preparation()
    package = DemoPackage(
        architecture_fingerprint=project.current.fingerprint,
        artifacts=[Artifact(path="lake.json", item_id="lake", kind="definition", content="{}")],
        presenter_steps=["Inspect the lakehouse."],
    )
    project.executions.append(ExecutionRun(
        kind="validation", revision=1, architecture=architecture.model_copy(deep=True),
        architecture_fingerprint=project.current.fingerprint, package_fingerprint=fingerprint(package),
        operation_id=project.operation_id, workspace_name="fdg-validation-test", workspace_id=WORKSPACE,
        capacity_id=CAPACITY, status="completed", create_attempted=True, workspace_owned=True, cleaned=True,
        evidence=["Lakehouse input rows verified"],
    ))
    project.publish_build(project.operation_id, package, [
        ValidationCheck(name=name, status="passed", detail="Verified") for name in sorted(REQUIRED_CHECKS)
    ])
    return project


def pin(project, **overrides):
    request = {
        "revision": project.current.number, "digest": project.current.fingerprint,
        "build_id": project.builds[-1].id, "package_fingerprint": project.builds[-1].fingerprint,
        "workspace_name": "Customer demo", "capacity_id": CAPACITY, "job_id": str(uuid4()),
    }
    request.update(overrides)
    project.begin_deployment(**request)
    return request


class CleanupRecordTests(unittest.IsolatedAsyncioTestCase):
    async def test_restart_marks_lost_execution_interrupted_without_losing_resources(self):
        with tempfile.TemporaryDirectory() as directory:
            store = ProjectStore(Path(directory) / "projects.sqlite3")
            created = store.create(OWNER, "Test interrupted cleanup")
            prepared = ready_project()
            def save(current):
                for name in ("revisions", "approval", "builds", "executions", "status", "operation_id", "operation_kind"):
                    setattr(current, name, getattr(prepared, name))
                pin(current)
                current.executions[-1].status = "running"
                current.executions[-1].workspace_id = WORKSPACE
                current.executions[-1].workspace_owned = True
                current.executions[-1].create_attempted = True
                current.operation_id = current.operation_kind = None
            store.update(OWNER, created.id, save)
            self.assertEqual(store.recover_interrupted(), 1)
            restored = store.get(OWNER, created.id)
            self.assertEqual(restored.status, "interrupted")
            self.assertEqual(restored.executions[-1].status, "interrupted")
            self.assertEqual(restored.executions[-1].workspace_id, WORKSPACE)
            self.assertTrue(restored.executions[-1].unresolved_resources)
            self.assertFalse(restored.executions[-1].active)

    async def test_confirmed_cleanup_updates_only_the_matching_execution(self):
        with tempfile.TemporaryDirectory() as directory:
            store = ProjectStore(Path(directory) / "projects.sqlite3")
            created = store.create(OWNER, "Test cleanup")
            prepared = ready_project()
            def save(current):
                for name in ("revisions", "approval", "builds", "executions", "status", "operation_id", "operation_kind"):
                    setattr(current, name, getattr(prepared, name))
                pin(current)
                current.executions[-1].workspace_id = WORKSPACE
                current.executions[-1].workspace_owned = True
                current.executions[-1].status = "completed"
                current.status = "deployed"
                current.operation_id = current.operation_kind = None
            project = store.update(OWNER, created.id, save)
            client = SimpleNamespace(get_workspace=AsyncMock(side_effect=FabricError(404, "Not found")))
            result = await record_target_cleanup(store, project, client, project.deployment_job_id, WORKSPACE)
            self.assertTrue(result.executions[-1].cleaned)
            self.assertEqual(result.status, "deployed")
            client.get_workspace.side_effect = None
            with self.assertRaises(AuthoringError):
                await record_target_cleanup(store, project, client, project.deployment_job_id, WORKSPACE)


class DeploymentContractTests(unittest.TestCase):
    def test_existing_projects_have_runtime_defaults(self):
        payload = ready_project().model_dump(mode="json")
        del payload["executions"], payload["deployment_job_id"]
        restored = DemoProject.model_validate(payload)
        self.assertEqual(restored.executions, [])
        self.assertIsNone(restored.deployment_job_id)

    def test_deployment_pins_build_and_is_idempotent_for_same_target(self):
        project = ready_project()
        request = pin(project)
        before = project.model_dump()
        project.begin_deployment(**{**request, "job_id": str(uuid4())})
        self.assertEqual(project.model_dump(), before)
        self.assertEqual(project.status, "deploying")
        self.assertEqual(project.deployment_job_id, request["job_id"])
        self.assertEqual(project.executions[-1].build_id, request["build_id"])
        self.assertIsNot(project.executions[-1].architecture, project.current.architecture)

    def test_incompatible_request_is_conflict_without_mutation(self):
        project = ready_project()
        request = pin(project)
        before = project.model_dump()
        with self.assertRaises(AuthoringError) as caught:
            project.begin_deployment(**{**request, "workspace_name": "Another target"})
        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(project.model_dump(), before)

    def test_deployment_requires_package_checks_but_no_prior_fabric_execution(self):
        project = ready_project()
        project.executions.clear()
        pin(project)
        self.assertEqual(len(project.executions), 1)
        self.assertEqual(project.executions[0].kind, "deploy")
        self.assertFalse(project.executions[0].create_attempted)
        for mutation in ("approval", "package", "checks"):
            with self.subTest(mutation=mutation):
                project = ready_project()
                project.executions.clear()
                if mutation == "approval":
                    project.approval = None
                elif mutation == "package":
                    project.builds[-1].package.presenter_steps.append("Unchecked change")
                else:
                    project.builds[-1].checks.clear()
                with self.assertRaises(AuthoringError):
                    pin(project)

    def test_interrupted_deploy_with_unknown_or_known_resources_cannot_retry(self):
        for workspace_id in (None, WORKSPACE):
            with self.subTest(workspace_id=workspace_id):
                project = ready_project()
                pin(project)
                project.status = "interrupted"
                project.operation_id = project.operation_kind = None
                run = project.executions[-1]
                run.create_attempted = True
                run.workspace_id = workspace_id
                run.status = "interrupted"
                before = project.model_dump()
                with self.assertRaisesRegex(AuthoringError, "Monitoring"):
                    project.retry()
                self.assertEqual(project.model_dump(), before)

    def test_active_validation_blocks_deployment(self):
        project = ready_project()
        project.executions[-1].status = "cleaning"
        with self.assertRaisesRegex(AuthoringError, "already active"):
            pin(project)

    def test_failed_validation_cleanup_blocks_preparation_and_download(self):
        project = ready_project()
        project.executions[-1].status = "cleanup_failed"
        project.executions[-1].cleaned = False
        project.status = "blocked"
        with self.assertRaisesRegex(AuthoringError, "cleanup"):
            project.retry()
        with self.assertRaises(AuthoringError):
            package_archive(project)

    def test_preflight_failure_can_retry_without_forgetting_old_job(self):
        project = ready_project()
        request = pin(project)
        project.executions[-1].status = "failed"
        project.status = "failed"
        project.operation_id = project.operation_kind = None
        project.retry()
        self.assertEqual(project.status, "preparing")
        self.assertIsNone(project.deployment_job_id)
        self.assertEqual(project.executions[-1].job_id, request["job_id"])


class RuntimeFabric(FakeFabric):
    def __init__(self, architecture, package):
        super().__init__(architecture, package)
        self.workspaces = {}
        self.capacity_state = "Active"
        self.create_error = None
        self.delete_error = None
        self.after_create = None
        self.after_upload = None
        self.closed = False

    async def list_capacities(self):
        return [{"id": CAPACITY, "state": self.capacity_state}]

    async def list_workspaces(self):
        return list(self.workspaces.values())

    async def create_workspace(self, name, capacity_id=None):
        self.events.append(("workspace-create", name, capacity_id))
        if self.create_error:
            raise self.create_error
        created = {"id": WORKSPACE, "displayName": name, "capacityId": capacity_id}
        self.workspaces[WORKSPACE] = created
        if self.after_create:
            self.after_create()
        return dict(created)

    async def get_workspace(self, workspace_id):
        self.events.append(("workspace-get", workspace_id))
        if workspace_id not in self.workspaces:
            raise FabricError(404, "Not found")
        return dict(self.workspaces[workspace_id])

    async def delete_workspace(self, workspace_id):
        self.events.append(("workspace-delete", workspace_id))
        if self.delete_error:
            raise self.delete_error
        self.workspaces.pop(workspace_id, None)

    async def upload_file_to_lakehouse(self, *arguments):
        await super().upload_file_to_lakehouse(*arguments)
        if self.after_upload:
            self.after_upload()

    async def close(self):
        self.closed = True


class RuntimeTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.store = ProjectStore(Path(self.directory.name) / "projects.sqlite3")
        architecture, self.package = lakehouse_package()
        project = self.store.create(OWNER, "Validate a frozen package")
        self.store.update(OWNER, project.id, lambda current: current.publish_architecture(current.operation_id, architecture, "Initial design", ["architect"]))
        self.store.update(OWNER, project.id, lambda current: current.approve(current.current.number, current.current.fingerprint))
        self.project = self.store.update(OWNER, project.id, lambda current: current.begin_preparation())
        self.client = RuntimeFabric(architecture, self.package)
        self.production = patch("app.authoring_runtime.is_production", return_value=False)
        self.production.start()
        self.addCleanup(self.production.stop)

        async def factory():
            return self.client, None

        self.environment = ValidationEnvironment(self.store, capacity_id=CAPACITY, tenant_id=TENANT, owner=OWNER, client_factory=factory)

    def saved(self):
        return self.store.get(OWNER, self.project.id)


class ValidationRuntimeTests(RuntimeTestCase):
    async def test_async_managed_identity_transport_is_installed(self):
        from azure.identity.aio import ManagedIdentityCredential

        async with ManagedIdentityCredential(client_id=TENANT) as credential:
            self.assertIsNotNone(credential)

    async def test_production_validation_uses_the_existing_gates_with_explicit_identity(self):
        self.environment.managed_identity_client_id = TENANT
        with patch("app.authoring_runtime.is_production", return_value=True):
            check = await self.environment(self.project, self.package)
        self.assertEqual(check.status, "passed")
        self.assertTrue(self.saved().executions[-1].cleaned)

    async def test_managed_identity_acquires_all_scopes_without_cli_fallback(self):
        credential = AsyncMock()
        credential.__aenter__.return_value = credential
        credential.get_token.side_effect = [SimpleNamespace(token=value) for value in ("managed-fabric", "managed-storage", "managed-kusto")]
        with patch("app.authoring_runtime.ManagedIdentityCredential", return_value=credential) as managed, patch("app.authoring_runtime.AzureCliCredential") as cli:
            client, kusto = await _managed_client(TENANT)
            await client.close()
        self.assertEqual(kusto, "managed-kusto")
        self.assertEqual(managed.call_args.kwargs["client_id"], TENANT)
        self.assertEqual([call.args[0] for call in credential.get_token.call_args_list], [
            "https://api.fabric.microsoft.com/.default", "https://storage.azure.com/.default", "https://kusto.kusto.windows.net/.default",
        ])
        cli.assert_not_called()

    async def test_real_executor_verifies_frozen_package_and_confirms_cleanup(self):
        check = await self.environment(self.project, self.package)
        run = self.saved().executions[-1]
        self.assertEqual(check.status, "passed")
        self.assertEqual(run.status, "completed")
        self.assertEqual(run.package_fingerprint, fingerprint(self.package))
        self.assertEqual(set(run.items), {"lake", "load"})
        self.assertTrue(any("observed" in evidence for evidence in run.evidence))
        self.assertTrue(run.cleaned)
        self.assertTrue(run.workspace_owned)
        self.assertEqual(self.client.events[-1], ("workspace-get", WORKSPACE))
        self.assertTrue(self.client.closed)

    async def test_stale_operation_is_rejected_before_any_writes(self):
        self.store.update(OWNER, self.project.id, lambda current: current.cancel())
        check = await self.environment(self.project, self.package)
        self.assertEqual(check.status, "failed")
        self.assertEqual(self.saved().executions, [])
        self.assertEqual(self.client.events, [])

    async def test_owner_and_production_gates(self):
        with patch("app.authoring_runtime.is_production", return_value=True):
            check = await self.environment(self.project, self.package)
        self.assertEqual(check.status, "unavailable")
        self.environment.owner = "b" * 64
        check = await self.environment(self.project, self.package)
        self.assertEqual(check.status, "unavailable")
        self.assertEqual(self.saved().executions, [])

    async def test_inactive_capacity_stops_before_create(self):
        self.client.capacity_state = "Paused"
        check = await self.environment(self.project, self.package)
        self.assertEqual(check.status, "failed")
        self.assertFalse(self.saved().executions[-1].create_attempted)
        self.assertFalse(any(event[0] == "workspace-create" for event in self.client.events))
        self.assertTrue(self.client.closed)

    async def test_cancelled_source_after_create_keeps_id_and_cleans_owned_workspace(self):
        self.client.after_create = lambda: self.store.update(OWNER, self.project.id, lambda current: current.cancel())
        check = await self.environment(self.project, self.package)
        saved = self.saved()
        self.assertEqual(check.status, "failed")
        self.assertEqual(saved.status, "cancelled")
        self.assertEqual(saved.executions[-1].workspace_id, WORKSPACE)
        self.assertTrue(saved.executions[-1].cleaned)
        self.assertFalse(any(event[0] == "create" for event in self.client.events))

    async def test_cleanup_failure_blocks_execution_pass(self):
        self.client.delete_error = FabricError(403, "Deletion denied")
        check = await self.environment(self.project, self.package)
        self.assertEqual(check.status, "failed")
        run = self.saved().executions[-1]
        self.assertEqual(run.status, "cleanup_failed")
        self.assertFalse(run.cleaned)
        self.assertTrue(run.evidence)

    async def test_wrong_observed_result_fails_validation_even_after_cleanup(self):
        self.client.notebook_values[0] = 999
        check = await self.environment(self.project, self.package)
        run = self.saved().executions[-1]
        self.assertEqual(check.status, "failed")
        self.assertEqual(run.status, "failed")
        self.assertTrue(run.cleaned)
        self.assertIn("999", run.error)

    async def test_unknown_create_outcome_never_deletes_by_name_or_retries(self):
        self.client.create_error = TimeoutError()
        check = await self.environment(self.project, self.package)
        self.assertEqual(check.status, "failed")
        self.assertIn("uncertain", check.detail)
        self.assertEqual(self.saved().executions[-1].status, "uncertain")
        self.assertEqual(sum(event[0] == "workspace-create" for event in self.client.events), 1)
        self.assertFalse(any(event[0] == "workspace-delete" for event in self.client.events))

    async def test_task_cancellation_keeps_items_and_cleans_then_propagates(self):
        def cancel():
            raise asyncio.CancelledError

        self.client.after_upload = cancel
        with self.assertRaises(asyncio.CancelledError):
            await self.environment(self.project, self.package)
        run = self.saved().executions[-1]
        self.assertEqual(run.status, "cancelled")
        self.assertIn("lake", run.items)
        self.assertTrue(run.cleaned)
        self.assertTrue(self.client.closed)

    async def test_default_factory_uses_only_configured_tenant_cli_scopes(self):
        credential = AsyncMock()
        credential.__aenter__.return_value = credential
        credential.get_token.side_effect = [SimpleNamespace(token=value) for value in ("fabric-private", "storage-private", "kusto-private")]
        with (
            patch("app.authoring_runtime.AzureCliCredential", return_value=credential) as credential_type,
            patch("app.authoring_runtime.FabricClient", return_value=self.client) as client_type,
        ):
            environment = ValidationEnvironment(self.store, capacity_id=CAPACITY, tenant_id=TENANT, owner=OWNER)
            check = await environment(self.project, self.package)
        self.assertEqual(check.status, "passed")
        credential_type.assert_called_once_with(tenant_id=TENANT, process_timeout=10)
        client_type.assert_called_once_with("fabric-private", storage_token="storage-private")
        self.assertEqual([call.args[0] for call in credential.get_token.await_args_list], [
            "https://api.fabric.microsoft.com/.default", "https://storage.azure.com/.default",
            "https://kusto.kusto.windows.net/.default",
        ])
        serialized = self.saved().model_dump_json()
        for secret in ("fabric-private", "storage-private", "kusto-private"):
            self.assertNotIn(secret, serialized)

    async def test_configuration_requires_uuid_and_explicit_owner(self):
        for changes in ({"capacity_id": "invalid"}, {"tenant_id": ""}, {"owner": ""}):
            with self.subTest(changes=changes):
                arguments = {"capacity_id": CAPACITY, "tenant_id": TENANT, "owner": OWNER, **changes}
                with self.assertRaises(AuthoringError):
                    ValidationEnvironment(self.store, **arguments)
        self.assertEqual(self.saved().executions, [])

    async def test_intent_and_returned_id_are_saved_before_next_remote_call(self):
        original_create = self.client.create_workspace
        original_get = self.client.get_workspace

        async def create(name, capacity_id):
            run = self.saved().executions[-1]
            self.assertEqual(run.workspace_name, name)
            self.assertTrue(run.create_attempted)
            self.assertIsNone(run.workspace_id)
            return await original_create(name, capacity_id)

        async def observe(workspace_id):
            self.assertEqual(self.saved().executions[-1].workspace_id, workspace_id)
            return await original_get(workspace_id)

        with patch.object(self.client, "create_workspace", side_effect=create), patch.object(self.client, "get_workspace", side_effect=observe):
            check = await self.environment(self.project, self.package)
        self.assertEqual(check.status, "passed")

    async def test_cancellation_during_unknown_create_is_recorded_without_deletion(self):
        self.client.create_error = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await self.environment(self.project, self.package)
        run = self.saved().executions[-1]
        self.assertEqual(run.status, "uncertain")
        self.assertIsNone(run.workspace_id)
        self.assertFalse(any(event[0] == "workspace-delete" for event in self.client.events))
        self.assertTrue(self.client.closed)

    async def test_unconfirmed_delete_is_bounded_and_blocks_readiness(self):
        with patch.object(self.client, "delete_workspace", new=AsyncMock()), patch("app.authoring_runtime.CLEANUP_TIMEOUT", 0.01):
            check = await self.environment(self.project, self.package)
        self.assertEqual(check.status, "failed")
        self.assertEqual(self.saved().executions[-1].status, "cleanup_failed")
        self.assertFalse(self.saved().executions[-1].cleaned)
        self.assertIn(WORKSPACE, self.client.workspaces)

    async def test_create_returning_preexisting_id_never_adopts_or_deletes_it(self):
        self.client.workspaces[WORKSPACE] = {"id": WORKSPACE, "displayName": "Unrelated workspace", "capacityId": CAPACITY}

        async def create(name, capacity_id):
            return {"id": WORKSPACE, "displayName": name, "capacityId": capacity_id}

        with patch.object(self.client, "create_workspace", side_effect=create):
            check = await self.environment(self.project, self.package)
        run = self.saved().executions[-1]
        self.assertEqual(check.status, "failed")
        self.assertEqual(run.workspace_id, WORKSPACE)
        self.assertFalse(run.workspace_owned)
        self.assertEqual(run.status, "cleanup_failed")
        self.assertFalse(any(event[0] == "workspace-delete" for event in self.client.events))
        self.assertFalse(any(event[0] == "create" for event in self.client.events))

    async def test_cancellation_during_cleanup_waits_for_404_and_never_passes(self):
        deleting = asyncio.Event()
        release = asyncio.Event()
        original = self.client.delete_workspace

        async def delete(workspace_id):
            deleting.set()
            await release.wait()
            await original(workspace_id)

        with patch.object(self.client, "delete_workspace", side_effect=delete):
            task = asyncio.create_task(self.environment(self.project, self.package))
            await asyncio.wait_for(deleting.wait(), 2)
            task.cancel()
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(task, 2)
        run = self.saved().executions[-1]
        self.assertEqual(run.status, "cancelled")
        self.assertTrue(run.cleaned)
        self.assertTrue(self.client.closed)


class RuntimeJobs:
    def __init__(self, job_id, name):
        self.job = SimpleNamespace(job_id=job_id, workspace_name=name, status="pending", workspace_id=None, error=None)
        self.events = []

    def get_job(self, job_id):
        return self.job if job_id == self.job.job_id else None

    def emit_event(self, job_id, event):
        if job_id != self.job.job_id:
            raise AssertionError("Unexpected job")
        self.events.append(event)
        if event["event"] == "plan":
            self.job.status = "running"
        if event["event"] == "step" and event["data"].get("name") == "workspace" and event["data"].get("itemId"):
            self.job.workspace_id = event["data"]["itemId"]
        if event["event"] == "error":
            self.job.error = event["data"]["message"]

    def set_status(self, job_id, status):
        self.job.status = status


class DeploymentRuntimeTests(RuntimeTestCase):
    async def asyncSetUp(self):
        check = await self.environment(self.project, self.package)
        self.assertEqual(check.status, "passed")
        checks = [ValidationCheck(name=name, status="passed", detail="Static fixture check") for name in sorted(REQUIRED_CHECKS - {"execution"})]
        checks.append(check)
        project = self.store.update(OWNER, self.project.id, lambda current: current.publish_build(self.project.operation_id, self.package, checks))
        request = pin(project)
        self.project = self.store.update(OWNER, project.id, lambda current: current.begin_deployment(
            revision=request["revision"], digest=request["digest"], build_id=request["build_id"],
            package_fingerprint=request["package_fingerprint"], workspace_name=request["workspace_name"],
            capacity_id=request["capacity_id"], job_id=request["job_id"],
        ))
        self.jobs = RuntimeJobs(request["job_id"], request["workspace_name"])
        self.client = RuntimeFabric(self.project.executions[-1].architecture, self.package)

    async def deploy(self):
        await run_deployment(self.store, self.project, self.client, None, jobs=self.jobs)

    async def test_target_verified_and_preserved_with_job_events(self):
        await self.deploy()
        saved = self.saved()
        self.assertEqual(saved.status, "deployed")
        self.assertEqual(saved.executions[-1].status, "completed")
        self.assertEqual(self.jobs.job.status, "completed")
        self.assertEqual(self.jobs.job.workspace_id, WORKSPACE)
        self.assertIn(WORKSPACE, self.client.workspaces)
        self.assertFalse(any(event[0] == "workspace-delete" for event in self.client.events))
        self.assertEqual(self.jobs.events[-1]["event"], "_done")
        self.assertTrue(any(event["event"] == "done" for event in self.jobs.events))
        self.assertTrue(self.client.closed)

    async def test_package_uses_pinned_build_and_architecture(self):
        def change(current):
            current.revisions[-1].architecture.title = "Mutable architecture changed"
            newer = current.builds[-1].model_copy(deep=True)
            newer.id = str(uuid4())
            newer.package.artifacts[0].content = "modified newer build"
            newer.fingerprint = fingerprint(newer.package)
            current.builds.append(newer)

        self.store.update(OWNER, self.project.id, change)
        await self.deploy()
        self.assertEqual(self.saved().status, "deployed")

    async def test_failure_keeps_partial_workspace_and_items(self):
        self.client.upload_error = FabricError(403, "Upload denied")
        await self.deploy()
        saved = self.saved()
        self.assertEqual(saved.status, "failed")
        self.assertIn("lake", saved.executions[-1].items)
        self.assertEqual(saved.executions[-1].workspace_id, WORKSPACE)
        self.assertIn("Partial resources", self.jobs.job.error)
        self.assertIn("Monitoring", self.jobs.job.error)
        self.assertIn(WORKSPACE, self.client.workspaces)
        self.assertEqual(self.jobs.events[-1]["event"], "_done")
        with self.assertRaises(AuthoringError):
            saved.retry()

    async def test_wrong_observed_target_result_is_not_completed(self):
        self.client.notebook_values[0] = 999
        await self.deploy()
        self.assertEqual(self.saved().status, "failed")
        self.assertEqual(self.saved().executions[-1].status, "failed")
        self.assertEqual(self.jobs.job.status, "failed")
        self.assertIn("999", self.jobs.job.error)
        self.assertIn(WORKSPACE, self.client.workspaces)
        self.assertFalse(any(event["event"] == "done" for event in self.jobs.events))
        self.assertEqual(self.jobs.events[-1]["event"], "_done")

    async def test_target_cancellation_keeps_resources(self):
        def cancel():
            raise asyncio.CancelledError

        self.client.after_upload = cancel
        with self.assertRaises(asyncio.CancelledError):
            await self.deploy()
        self.assertEqual(self.jobs.job.status, "cancelled")
        self.assertEqual(self.saved().status, "cancelled")
        self.assertIn(WORKSPACE, self.client.workspaces)
        self.assertEqual(self.jobs.events[-1]["event"], "_done")
        self.assertTrue(self.client.closed)

    async def test_target_create_timeout_is_uncertain_and_not_retried(self):
        self.client.create_error = TimeoutError()
        await self.deploy()
        self.assertEqual(self.saved().executions[-1].status, "uncertain")
        self.assertIn("uncertain", self.jobs.job.error)
        self.assertEqual(sum(event[0] == "workspace-create" for event in self.client.events), 1)
        self.assertFalse(any(event[0] == "workspace-delete" for event in self.client.events))

    async def test_existing_target_name_blocks_creates(self):
        self.client.workspaces[WORKSPACE] = {"id": WORKSPACE, "displayName": self.jobs.job.workspace_name.upper(), "capacityId": CAPACITY}
        await self.deploy()
        self.assertEqual(self.jobs.job.status, "failed")
        self.assertFalse(any(event[0] == "workspace-create" for event in self.client.events))
        self.assertFalse(self.saved().executions[-1].create_attempted)

    async def test_duplicate_worker_never_claims_active_run(self):
        self.store.update(OWNER, self.project.id, lambda current: setattr(current.executions[-1], "status", "running"))
        await self.deploy()
        self.assertEqual(self.jobs.events, [])
        self.assertEqual(self.client.events, [])
        self.assertTrue(self.client.closed)

    async def test_overall_timeout_preserves_target_and_terminates_job(self):
        async def stall(*arguments):
            await asyncio.Event().wait()

        with patch.object(self.client, "upload_file_to_lakehouse", side_effect=stall), patch("app.authoring_runtime.EXECUTION_TIMEOUT", 0.05):
            await self.deploy()
        self.assertEqual(self.jobs.job.status, "failed")
        self.assertEqual(self.saved().executions[-1].workspace_id, WORKSPACE)
        self.assertIn("time limit", self.jobs.job.error)
        self.assertIn(WORKSPACE, self.client.workspaces)
        self.assertEqual(self.jobs.events[-1]["event"], "_done")
        self.assertTrue(self.client.closed)

    async def test_real_job_store_persists_workspace_steps_and_terminal_status(self):
        path = Path(self.directory.name) / "jobs.json"
        with patch("app.job_store.PERSIST_PATH", path), patch("app.analytics.record_deployment_event"):
            jobs = JobStore()
            job = jobs.create_job(self.project.id, self.jobs.job.workspace_name, OWNER)

            def bind(current):
                current.deployment_job_id = job.job_id
                current.executions[-1].job_id = job.job_id

            project = self.store.update(OWNER, self.project.id, bind)
            queue = jobs.subscribe(job.job_id)
            await run_deployment(self.store, project, self.client, None, jobs=jobs)
            restored = JobStore().get_job(job.job_id)
            self.assertEqual(restored.status, "completed")
            self.assertEqual(restored.workspace_id, WORKSPACE)
            self.assertTrue(all(step["status"] == "completed" for step in restored.steps))
            received = []
            while not queue.empty():
                received.append(queue.get_nowait())
            self.assertEqual(received[-1]["event"], "_done")
            self.assertEqual(json.loads(path.read_text())[0]["workspace_id"], WORKSPACE)


class ArchiveTests(RuntimeTestCase):
    async def asyncSetUp(self):
        checks = [ValidationCheck(name=name, status="passed", detail="Package fixture check") for name in sorted(REQUIRED_CHECKS)]
        self.project = self.store.update(OWNER, self.project.id, lambda current: current.publish_build(self.project.operation_id, self.package, checks))
        self.assertEqual(self.project.executions, [])

    def extract(self):
        root = Path(self.directory.name) / "export"
        with ZipFile(io.BytesIO(package_archive(self.project))) as archive:
            archive.extractall(root)
        return root

    async def test_archive_deterministic_and_bundles_exact_modules(self):
        first = package_archive(self.project)
        self.assertEqual(first, package_archive(self.project))
        with ZipFile(io.BytesIO(first)) as archive:
            for name in ("architecture.json", "package.json", "validation.json", "presenter.txt", "deploy.py", "requirements.txt"):
                self.assertIn(name, archive.namelist())
            for name in archive.namelist():
                if name.startswith("app/"):
                    self.assertEqual(archive.read(name), (Path(__file__).resolve().parents[1] / name).read_bytes())
                self.assertNotIn(".env", name)
            self.assertEqual(archive.read("requirements.txt"), (Path(__file__).resolve().parents[1] / "requirements.txt").read_bytes())
            for artifact in self.package.artifacts:
                self.assertEqual(archive.read("artifacts/" + artifact.path), artifact.content.encode())
            evidence = json.loads(archive.read("validation.json"))
            self.assertEqual(evidence["packageFingerprint"], fingerprint(self.package))
            self.assertEqual(evidence["scope"], "package")
            self.assertNotIn("execution", evidence)
            self.assertNotIn(OWNER, archive.read("validation.json").decode())

    async def test_archive_requires_ready_current_revision(self):
        for mutation in ("status", "approval", "package", "checks"):
            with self.subTest(mutation=mutation):
                project = self.project.model_copy(deep=True)
                if mutation == "status":
                    project.status = "blocked"
                elif mutation == "approval":
                    project.approval = None
                elif mutation == "package":
                    project.builds[-1].package.presenter_steps.append("Unvalidated change")
                else:
                    project.builds[-1].checks.clear()
                with self.assertRaises(AuthoringError):
                    package_archive(project)

    async def test_cold_archive_import_and_validation_need_no_credentials(self):
        root = self.extract()
        environment = {**os.environ, "PYTHONPATH": "", "PYTHONDONTWRITEBYTECODE": "1"}
        probe = (
            "import socket; from unittest.mock import patch; import deploy; "
            "guard = patch.object(socket.socket, 'connect', side_effect=AssertionError('Network forbidden')); guard.start(); "
            "deploy.load_package(); print('cold validation passed')"
        )
        result = await asyncio.to_thread(subprocess.run, [sys.executable, "-B", "-c", probe], cwd=root, env=environment, capture_output=True, text=True, timeout=30, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("cold validation passed", result.stdout)
        result = await asyncio.to_thread(subprocess.run, [sys.executable, "-B", "deploy.py", "--help"], cwd=root, env=environment, capture_output=True, text=True, timeout=30, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("deploy", result.stdout)
        self.assertEqual(list(root.glob("deployment-receipt-*.json")), [])

    async def test_launcher_uses_executor_and_writes_token_free_receipt(self):
        root = self.extract()
        namespace = runpy.run_path(str(root / "deploy.py"), run_name="archive_test")
        client = RuntimeFabric(self.project.current.architecture, self.package)

        class Credential:
            def __init__(self, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *arguments):
                return False

            async def get_token(self, scope):
                return SimpleNamespace(token="private-test-credential")

        namespace["deploy"].__globals__["AzureCliCredential"] = Credential
        namespace["deploy"].__globals__["FabricClient"] = lambda *arguments, **kwargs: client
        receipt = root / "test-receipt.json"
        result = await namespace["deploy"](SimpleNamespace(
            capacity_id=CAPACITY, workspace_name="Exported target", tenant=TENANT, receipt=str(receipt),
        ))
        self.assertEqual(result, 0)
        saved = json.loads(receipt.read_text())
        self.assertEqual(saved["status"], "completed")
        self.assertEqual(set(saved["items"]), {"lake", "load"})
        self.assertEqual(saved["workspaceId"], WORKSPACE)
        self.assertTrue(saved["evidence"])
        self.assertNotIn("private-test-credential", receipt.read_text())
        self.assertIn(WORKSPACE, client.workspaces)
        self.assertTrue(client.closed)


if __name__ == "__main__":
    unittest.main()