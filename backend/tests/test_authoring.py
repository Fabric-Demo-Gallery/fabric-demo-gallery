import asyncio
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from pydantic import ValidationError

from app.authoring import (
    REQUIRED_CHECKS,
    AgentCheckpoint,
    Architecture,
    Artifact,
    AuthoringError,
    DemoPackage,
    DemoProject,
    ValidationCheck,
    fingerprint,
    sanitize_authoring,
)
from app.authoring_agents import (
    DESIGN_RULES,
    ChangeRoute,
    DesignAgents,
    DesignPatch,
    DesignReview,
    ScenarioBrief,
    affected_items,
    apply_design_patch,
    scoped_patch_model,
)
from app.authoring_build import (
    GeneratedArtifacts,
    GeneratedData,
    OutcomeChecks,
    PackageBuilder,
    PresenterSteps,
)
from app.authoring_model import AuthoringModel, authoring_model_token, structured_schema
from app.authoring_store import ProjectStore
from app.config import Settings


def architecture():
    return Architecture.model_validate({
        "title": "Shipment quality", "summary": "Compare synthetic shipment temperatures.",
        "requirements": ["Show shipments outside the approved temperature range."],
        "items": [
            {"id": "shipments", "name": "Shipments", "item_type": "Lakehouse", "purpose": "Store readings", "agent": "architect"},
            {"id": "analysis", "name": "ShipmentAnalysis", "item_type": "Notebook", "purpose": "Analyze temperatures", "agent": "notebook", "depends_on": ["shipments"]},
        ],
        "data_design": "Seeded synthetic shipment readings with five known excursions.",
        "expected_results": ["Exactly five excursions in the seeded data."],
    })


def approved_project():
    project = DemoProject(owner="a" * 64, brief="Show shipment quality")
    project.publish_architecture(project.operation_id, architecture(), "Initial design", ["architect", "data"])
    project.approve(project.current.number, project.current.fingerprint)
    return project


def package_for(project):
    return DemoPackage.model_validate({
        "architecture_fingerprint": project.current.fingerprint,
        "artifacts": [{"path": "data/readings.json", "item_id": "shipments", "kind": "data", "content": "[]"}],
        "presenter_steps": ["Open the shipment analysis."],
    })


def passed_checks():
    return [ValidationCheck(name=name, status="passed", detail="Unit-test evidence") for name in sorted(REQUIRED_CHECKS)]


class AuthoringContractTests(unittest.TestCase):
    def test_frozen_data_uses_package_budget_without_expanding_source_limits(self):
        content = json.dumps({"rows": [{"value": "x" * 650000}]})
        data = Artifact(path="data/generated.json", item_id="", kind="data", content=content)
        self.assertGreater(len(data.content), 200000)
        for kind in ("python", "notebook", "definition", "kql", "presenter"):
            with self.subTest(kind=kind), self.assertRaises(ValidationError):
                Artifact(path="artifacts/source.json", item_id="", kind=kind, content=content)
        with self.assertRaises(ValidationError):
            Artifact(path="data/generated.json", item_id="", kind="data", content="x" * 2000001)
        with self.assertRaises(ValidationError):
            DemoPackage(
                architecture_fingerprint="a" * 64,
                artifacts=[Artifact(path=f"data/part{index}.json", item_id="", kind="data", content="x" * 1000001) for index in range(2)],
                presenter_steps=["Inspect the demo"],
            )

    def test_redaction_preserves_schema_keys_but_removes_credentials(self):
        schema = "Primary key: shipment_id. Foreign key: carrier_id. Code: a notebook."
        self.assertEqual(sanitize_authoring(schema), schema)
        for secret in ("api_key=example-private-key", "Bearer example-private-token", "password=example-password", "client_secret=example-secret"):
            self.assertEqual(sanitize_authoring(secret), "[REDACTED]")

    def test_unapproved_project_cannot_prepare_or_deploy(self):
        project = DemoProject(owner="a" * 64, brief="Show shipment quality")
        with self.assertRaises(AuthoringError):
            project.begin_preparation()
        self.assertFalse(project.can_deploy)
        project.publish_architecture(project.operation_id, architecture(), "Initial", ["architect"])
        with self.assertRaises(AuthoringError):
            project.begin_preparation()

    def test_ready_requires_all_checks_and_matching_approval(self):
        project = approved_project()
        project.begin_preparation()
        project.publish_build(project.operation_id, package_for(project), passed_checks())
        self.assertTrue(project.can_deploy)
        self.assertEqual(project.status, "ready")
        project.approval = None
        self.assertFalse(project.can_deploy)

    def test_missing_failed_unavailable_or_duplicate_checks_block_readiness(self):
        cases = [[], passed_checks()[:-1]]
        for status in ("failed", "unavailable"):
            cases.append([check.model_copy(update={"status": status}) if check.name == "data" else check for check in passed_checks()])
        cases.append(passed_checks() + [passed_checks()[0]])
        for checks in cases:
            with self.subTest(checks=checks):
                project = approved_project()
                project.begin_preparation()
                project.publish_build(project.operation_id, package_for(project), checks)
                self.assertFalse(project.can_deploy)
                self.assertEqual(project.status, "blocked")

    def test_regenerate_ready_package_preserves_approval_and_build_history(self):
        from app.authoring import AgentCheckpoint
        project = approved_project()
        project.begin_preparation()
        project.publish_build(project.operation_id, package_for(project), passed_checks())
        approval = project.approval.model_copy(deep=True)
        build = project.builds[-1].model_copy(deep=True)
        checkpoint = AgentCheckpoint(input_fingerprint="a" * 64, result="{}")
        project.checkpoints = {"architect": checkpoint, "build:rti": checkpoint}
        project.retry()
        self.assertEqual(project.status, "preparing")
        self.assertEqual(project.operation_kind, "prepare")
        self.assertEqual(project.approval, approval)
        self.assertEqual(project.builds, [build])
        self.assertEqual(set(project.checkpoints), {"architect"})
        self.assertFalse(project.can_deploy)
        self.assertEqual(project.executions, [])

    def test_revision_immediately_revokes_approval_and_rejects_late_build(self):
        project = approved_project()
        project.begin_preparation()
        old_operation = project.operation_id
        old_package = package_for(project)
        project.revise(1, project.current.fingerprint, "Change the temperature range")
        self.assertIsNone(project.approval)
        self.assertFalse(project.can_deploy)
        with self.assertRaises(AuthoringError):
            project.publish_build(old_operation, old_package, passed_checks())

    def test_stale_revision_and_stale_worker_cannot_approve_or_publish(self):
        project = approved_project()
        old_fingerprint = project.current.fingerprint
        project.revise(1, old_fingerprint, "Use a different title")
        old_operation = project.operation_id
        project.revise(1, old_fingerprint, "Use the final title")
        changed = architecture().model_copy(update={"title": "Final title"})
        with self.assertRaises(AuthoringError):
            project.publish_architecture(old_operation, changed, "Stale", ["architect"])
        project.publish_architecture(project.operation_id, changed, "Updated title", ["architect"])
        with self.assertRaises(AuthoringError):
            project.approve(1, old_fingerprint)
        self.assertEqual(len(project.revisions), 2)
        self.assertEqual(project.revisions[0].architecture.title, "Shipment quality")

    def test_blockers_cannot_be_approved(self):
        project = DemoProject(owner="a" * 64, brief="Unsupported source")
        blocked = architecture().model_copy(update={"blockers": ["Source is unsupported"]})
        project.publish_architecture(project.operation_id, blocked, "Needs input", ["architect"])
        with self.assertRaises(AuthoringError):
            project.approve(1, project.current.fingerprint)

    def test_package_and_architecture_tampering_fail_closed(self):
        project = approved_project()
        project.begin_preparation()
        package = package_for(project).model_copy(update={"architecture_fingerprint": "f" * 64})
        with self.assertRaises(AuthoringError):
            project.publish_build(project.operation_id, package, passed_checks())
        project.publish_build(project.operation_id, package_for(project), passed_checks())
        project.builds[-1].package.artifacts[0].content = "changed"
        self.assertFalse(project.can_deploy)
        project.current.architecture.title = "Changed after approval"
        with self.assertRaises(AuthoringError):
            project.require_revision(1, project.current.fingerprint)

    def test_cycles_unknown_dependencies_and_duplicate_items_are_rejected(self):
        original = architecture().model_dump()
        for dependency in (["missing"], ["shipments"], ["analysis"]):
            with self.subTest(dependency=dependency):
                payload = architecture().model_dump()
                payload["items"][0]["depends_on"] = dependency
                with self.assertRaises(ValidationError):
                    Architecture.model_validate(payload)
        original["items"].append(original["items"][0])
        with self.assertRaises(ValidationError):
            Architecture.model_validate(original)

    def test_safe_paths_and_package_size_contract(self):
        project = approved_project()
        for path in ("../secret.env", "/absolute.py", "folder\\file.py", "file:stream.py"):
            payload = package_for(project).model_dump()
            payload["artifacts"][0]["path"] = path
            with self.subTest(path=path), self.assertRaises(ValidationError):
                DemoPackage.model_validate(payload)

    def test_cancel_fences_running_agent_and_keeps_history(self):
        project = approved_project()
        project.begin_preparation()
        operation = project.operation_id
        project.cancel()
        with self.assertRaises(AuthoringError):
            project.publish_build(operation, package_for(project), passed_checks())
        self.assertEqual(len(project.revisions), 1)
        project.begin_preparation()
        self.assertNotEqual(project.operation_id, operation)

    def test_fingerprints_are_stable_across_serialization(self):
        original = architecture()
        restored = Architecture.model_validate_json(original.model_dump_json())
        self.assertEqual(fingerprint(original), fingerprint(restored))


class AuthoringStoreTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "authoring.sqlite3"
        self.store = ProjectStore(self.path)
        self.owner = "a" * 64
        self.project = self.store.create(self.owner, "Show shipment quality")

    def publish(self):
        return self.store.update(self.owner, self.project.id, lambda project: project.publish_architecture(
            project.operation_id, architecture(), "Initial", ["architect"],
        ))

    def test_owner_isolation_and_persistent_reload(self):
        published = self.publish()
        reloaded = ProjectStore(self.path).get(self.owner, self.project.id)
        self.assertEqual(published.model_dump(), reloaded.model_dump())
        self.assertEqual(self.store.list("b" * 64), [])
        with self.assertRaises(AuthoringError) as error:
            self.store.get("b" * 64, self.project.id)
        self.assertEqual(error.exception.status_code, 404)
        with self.assertRaises(AuthoringError):
            self.store.update("b" * 64, self.project.id, lambda project: project.cancel())

    def test_concurrent_approvals_are_serialized(self):
        published = self.publish()

        def approve_once():
            try:
                ProjectStore(self.path).update(self.owner, self.project.id, lambda project: project.approve(1, published.current.fingerprint))
                return "approved"
            except AuthoringError as error:
                return error.status_code

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda unused: approve_once(), range(2)))
        self.assertCountEqual(results, ["approved", 409])
        self.assertEqual(self.store.get(self.owner, self.project.id).status, "approved")

    def test_failed_mutation_is_not_saved(self):
        original = self.store.get(self.owner, self.project.id)

        def fail_after_mutation(project):
            project.brief = "Must not persist"
            raise AuthoringError(409, "Rejected")

        with self.assertRaises(AuthoringError):
            self.store.update(self.owner, self.project.id, fail_after_mutation)
        self.assertEqual(original.model_dump(), self.store.get(self.owner, self.project.id).model_dump())

    def test_restart_fences_old_operations(self):
        operation = self.project.operation_id
        self.assertEqual(ProjectStore(self.path).recover_interrupted(), 1)
        self.assertEqual(self.store.recover_interrupted(), 0)
        with self.assertRaises(AuthoringError):
            self.store.update(self.owner, self.project.id, lambda project: project.publish_architecture(operation, architecture(), "Late", ["architect"]))
        self.assertEqual(self.store.get(self.owner, self.project.id).status, "interrupted")

    def test_invalid_owner_and_shared_storage_are_rejected(self):
        with self.assertRaises(AuthoringError):
            self.store.create("unverified-user", "Test")
        with self.assertRaises(ValueError):
            ProjectStore(Path("relative.sqlite3"))


class AuthoringPostgresStoreTests(unittest.TestCase):
    def test_managed_database_token_is_passed_separately_and_refreshed_per_connection(self):
        from app.authoring_store import PostgresProjectStore

        credential = MagicMock()
        credential.get_token.return_value.token = "database-test-token"
        dsn = "postgresql://user@database.example/projects?sslmode=verify-full"
        store = PostgresProjectStore(dsn, credential=credential)
        with patch("psycopg.connect") as connect:
            store._connect()
            store._connect()
        self.assertEqual(credential.get_token.call_count, 2)
        credential.get_token.assert_called_with("https://ossrdbms-aad.database.windows.net/.default")
        self.assertEqual(connect.call_args.args, (dsn,))
        self.assertEqual(connect.call_args.kwargs["password"], "database-test-token")
        with self.assertRaises(ValueError):
            PostgresProjectStore(dsn.replace("user@", "user:static-password@"), credential=credential)

    def test_postgres_requires_encrypted_named_database(self):
        from app.authoring_store import PostgresProjectStore

        for dsn in (
            "sqlite:///projects.sqlite3",
            "postgresql://user@database.example/projects?sslmode=disable",
            "postgresql://user@database.example/?sslmode=verify-full",
        ):
            with self.subTest(dsn=dsn), self.assertRaises(ValueError):
                PostgresProjectStore(dsn)

    def test_postgres_update_locks_the_owned_row_before_mutation(self):
        from app.authoring_store import PostgresProjectStore

        project = approved_project()
        connection = MagicMock()
        connection.__enter__.return_value = connection
        connection.execute.return_value.fetchone.return_value = (project.model_dump_json(),)
        store = PostgresProjectStore(
            "postgresql://user@database.example/projects?sslmode=verify-full",
            connection_factory=lambda: connection,
        )
        updated = store.update(project.owner, project.id, lambda saved: saved.begin_preparation())
        self.assertEqual(updated.status, "preparing")
        statements = connection.execute.call_args_list
        self.assertIn("FOR UPDATE", statements[0].args[0])
        self.assertEqual(statements[0].args[1], (project.id, project.owner))
        self.assertIn("UPDATE authoring_projects", statements[-1].args[0])
        self.assertEqual(statements[-1].args[1][-2:], (project.id, project.owner))


class AuthoringModelTests(unittest.IsolatedAsyncioTestCase):
    def test_local_model_tenant_does_not_change_production_identity(self):
        settings = Settings(_env_file=None, azure_tenant_id="11111111-1111-1111-1111-111111111111")
        with patch("app.authoring_model.is_production", return_value=False), patch("app.authoring_model.AzureCliCredential") as credential:
            credential.return_value.__enter__.return_value.get_token.return_value.token = "test-model-token"
            self.assertEqual(authoring_model_token(settings), "test-model-token")
            credential.assert_called_once_with(tenant_id=settings.azure_tenant_id, process_timeout=30)
        with patch("app.authoring_model.is_production", return_value=True), patch("app.authoring_model._model_token", return_value="managed-identity-token") as managed:
            self.assertEqual(authoring_model_token(settings), "managed-identity-token")
            managed.assert_called_once_with(settings)

    def model(self, handler):
        settings = Settings(
            _env_file=None, fabby_azure_openai_endpoint="https://test.openai.azure.com/",
            fabby_azure_openai_deployment="test", fabby_reasoning_effort="minimal",
        )
        return AuthoringModel(settings, token_provider=lambda: "model-identity-test", transport=httpx.MockTransport(handler))

    async def test_schema_request_and_untrusted_context_use_only_model_identity(self):
        requests = []

        def respond(request):
            requests.append(request)
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {
                "role": "assistant", "content": architecture().model_dump_json(),
            }}], "usage": {"total_tokens": 100}})

        model = self.model(respond)
        result = await model.complete("architect", "Design only. No code.", {"brief": "token=not-a-real-secret Build a demo"}, Architecture)
        self.assertEqual(result.title, "Shipment quality")
        self.assertEqual(requests[0].headers["authorization"], "Bearer model-identity-test")
        payload = json.loads(requests[0].content)
        self.assertTrue(payload["response_format"]["json_schema"]["strict"])
        self.assertNotIn("not-a-real-secret", payload["messages"][1]["content"])
        self.assertIn("private personal data", payload["messages"][0]["content"])
        self.assertIn("public figures", payload["messages"][0]["content"])
        self.assertIn("clearly described as fictional demo data", payload["messages"][0]["content"])
        self.assertEqual(model.tokens_used, 100)

    async def test_local_cli_deadline_does_not_relax_production_credential_deadline(self):
        def respond(request):
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": architecture().model_dump_json()}}]})

        for production, seconds in ((False, 35), (True, 15)):
            with self.subTest(production=production), patch("app.authoring_model.is_production", return_value=production), patch("app.authoring_model.asyncio.timeout", wraps=asyncio.timeout) as timeout:
                await self.model(respond).complete("architect", "Design", {}, Architecture)
                self.assertEqual(timeout.call_args_list[0].args, (seconds,))

    async def test_invalid_schema_is_retried_once_and_fails_closed(self):
        def respond(request):
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "{}"}}]})

        model = self.model(respond)
        with self.assertRaises(AuthoringError):
            await model.complete("architect", "Design", {}, Architecture)
        self.assertEqual(model.calls, 2)

    async def test_data_and_review_use_deliberate_reasoning_without_changing_other_roles(self):
        efforts = []

        def respond(request):
            efforts.append(json.loads(request.content)["reasoning_effort"])
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": architecture().model_dump_json()}}]})

        model = self.model(respond)
        await model.complete("architect", "Design", {}, Architecture)
        await model.complete("reviewer", "Check consistency", {}, Architecture)
        await model.complete("data", "Design consistent data", {"architecture": {}}, Architecture)
        await model.complete("data", "Generate data code", {"data_design": "Fixed rows"}, Architecture)
        self.assertEqual(efforts, ["minimal", "low", "low", "minimal"])

    async def test_length_repairs_receive_the_actual_limit(self):
        requests = []

        def respond(request):
            payload = json.loads(request.content)
            requests.append(payload)
            result = {"roles": ["data"], "item_ids": [], "fields": ["data_design"], "reason": "x" * 1001 if len(requests) == 1 else "Resolve the conflicting sample counts."}
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": json.dumps(result)}}]})

        model = self.model(respond)
        result = await model.complete("coordinator", "Route the finding.", {}, ChangeRoute)
        self.assertEqual(result.reason, "Resolve the conflicting sample counts.")
        self.assertIn('"max_length": 1000', requests[1]["messages"][-1]["content"])
        self.assertEqual(model.calls, 2)

    async def test_stage_retry_cannot_consume_reserved_review_call(self):
        from app.authoring_model import MAX_MODEL_CALLS
        requests = []

        def respond(request):
            requests.append(request)
            content = "{}" if len(requests) == 1 else architecture().model_dump_json()
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": content}}]})

        model = self.model(respond)
        model.calls = MAX_MODEL_CALLS - 2
        with self.assertRaises(AuthoringError):
            await model.complete("architect", "Repair", {}, Architecture, reserved_calls=1)
        self.assertEqual(len(requests), 1)
        self.assertEqual(model.calls, MAX_MODEL_CALLS - 1)
        result = await model.complete("reviewer", "Review", {}, Architecture)
        self.assertEqual(result.title, architecture().title)
        self.assertEqual(model.calls, MAX_MODEL_CALLS)

    async def test_refusal_truncation_and_service_errors_never_become_results(self):
        for status, finish, refusal in [(403, "stop", None), (429, "stop", None), (200, "length", None), (200, "stop", "No")]:
            with self.subTest(status=status, finish=finish, refusal=refusal):
                model = self.model(lambda request: httpx.Response(status, json={"choices": [{"finish_reason": finish, "message": {
                    "role": "assistant", "content": architecture().model_dump_json(), "refusal": refusal,
                }}]}))
                with self.assertRaises(AuthoringError):
                    await model.complete("architect", "Design", {}, Architecture)

    def test_structured_schema_makes_defaults_required_without_weakening_local_contract(self):
        schema = structured_schema(Architecture)
        self.assertEqual(set(schema["required"]), set(schema["properties"]))
        self.assertFalse(schema["additionalProperties"])
        self.assertNotIn("default", schema["properties"]["blockers"])
        self.assertIn("maxItems", Architecture.model_json_schema()["properties"]["items"])


class StubDesignModel:
    def __init__(self, responses):
        self.responses = responses
        self.roles = []
        self.calls = 0
        self.tokens_used = 0

    async def complete(self, role, instructions, context, response_model, *, reserved_calls=0):
        self.roles.append(role)
        self.calls += 1
        response = self.responses[role]
        if isinstance(response, list):
            response = response.pop(0)
        if isinstance(response, Exception):
            raise response
        return response_model.model_validate({key: value for key, value in response.model_dump().items() if key in response_model.model_fields})


class DesignAgentTests(unittest.IsolatedAsyncioTestCase):
    def test_internal_patch_schema_excludes_unassigned_components(self):
        from app import authoring_agents
        original = architecture()
        response_type = authoring_agents.scoped_component_patch_model("architect", original, {"analysis"})
        with self.assertRaises(ValidationError):
            response_type.model_validate({"change_summary": "Wrong component", "items": [original.items[0].model_dump()]})
        result = response_type.model_validate({"change_summary": "Updated notebook", "items": [original.items[1].model_dump()]})
        self.assertEqual(result.items[0].id, "analysis")
        self.assertNotIn("remove_item_ids", response_type.model_fields)
        field_only = authoring_agents.scoped_component_patch_model("architect", original, set())
        self.assertNotIn("items", field_only.model_fields)

    def test_routing_schema_only_accepts_actual_component_ids(self):
        from app import authoring_agents
        response_type = authoring_agents.scoped_route_model(architecture())
        schema = structured_schema(response_type)
        self.assertEqual(set(schema["properties"]["item_ids"]["items"]["enum"]), {"shipments", "analysis"})
        with self.assertRaises(ValidationError):
            response_type.model_validate({"roles": ["data"], "item_ids": ["readings_table"], "fields": ["data_design"], "reason": "Fix a missing data column"})
        route = response_type.model_validate({"roles": ["data"], "item_ids": [], "fields": ["data_design"], "reason": "Fix a missing data column"})
        self.assertEqual(route.item_ids, [])

    def test_design_roles_receive_actual_deployment_contracts(self):
        self.assertIn("Eventstream MUST depend on its destination KQLDatabase", DESIGN_RULES)
        self.assertIn("Files/data/<table>.jsonl", DESIGN_RULES)
        self.assertIn("There is no custom HTTP POST ingest URL", DESIGN_RULES)
        self.assertIn("not a blocker", DESIGN_RULES)
        self.assertIn("plain business language", DESIGN_RULES)
        self.assertIn("never an internal file path", DESIGN_RULES)

    def test_specialist_schema_excludes_unowned_fields(self):
        self.assertEqual(set(scoped_patch_model("data").model_fields), {"change_summary", "data_design", "expected_results"})
        schema = structured_schema(scoped_patch_model("data"))
        self.assertIn("COMPLETE replacement data design", schema["properties"]["data_design"]["description"])
        self.assertIn("COMPLETE replacement list", schema["properties"]["expected_results"]["description"])
        self.assertNotIn("data_design", scoped_patch_model("notebook").model_fields)
        self.assertNotIn("items", scoped_patch_model("scenario").model_fields)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = ProjectStore(Path(temporary.name) / "projects.sqlite3")
        self.project = self.store.create("a" * 64, "Show shipment quality")

    async def test_initial_chain_produces_design_only(self):
        model = StubDesignModel({
            "scenario": ScenarioBrief(outcome="Shipment quality", requirements=["Count excursions"], demonstration=["Show the result"]),
            "architect": architecture(), "data": DesignPatch(change_summary="Checked data"),
            "notebook": DesignPatch(change_summary="Checked notebook"),
            "reviewer": DesignReview(summary="Requirements covered"),
        })
        await DesignAgents(self.store, model).run(self.project)
        saved = self.store.get(self.project.owner, self.project.id)
        self.assertEqual(model.roles, ["scenario", "architect", "data", "notebook", "reviewer"])
        self.assertEqual(saved.status, "review")
        self.assertEqual(saved.builds, [])
        self.assertIsNone(saved.approval)
        self.assertFalse(saved.can_deploy)
        self.assertEqual(len(saved.checkpoints), 5)

    async def test_two_full_repairs_leave_budget_for_final_review(self):
        from app.authoring_model import MAX_MODEL_CALLS
        proposed = architecture()
        proposed.items.append(proposed.items[0].model_copy(update={"id": "events", "name": "Events", "item_type": "Eventhouse", "agent": "rti"}))
        model = StubDesignModel({
            "scenario": [ScenarioBrief(outcome="Shipment quality", requirements=["Count excursions"], demonstration=["Show the result"]), DesignPatch(change_summary="Checked business description")],
            "architect": [proposed, DesignPatch(change_summary="Checked descriptions"), DesignPatch(change_summary="Corrected description")],
            "data": DesignPatch(change_summary="Checked data"),
            "notebook": DesignPatch(change_summary="Checked notebook"),
            "rti": DesignPatch(change_summary="Checked events"),
            "reviewer": [DesignReview(summary="First correction", blockers=["Conflicting descriptions"]), DesignReview(summary="Second correction", blockers=["One description still conflicts"]), DesignReview(summary="Consistent proposal")],
            "coordinator": [
                ChangeRoute(roles=["architect", "data", "rti", "notebook"], item_ids=["analysis", "events"], fields=["summary", "data_design"], reason="First scoped repair"),
                ChangeRoute(roles=["scenario", "data", "architect", "notebook", "rti"], item_ids=["analysis", "events"], fields=["summary", "data_design"], reason="Second scoped repair"),
            ],
        })
        complete = model.complete

        async def within_budget(role, instructions, context, response_model, *, reserved_calls=0):
            if model.calls + reserved_calls >= MAX_MODEL_CALLS:
                raise AuthoringError(429, "Generation call budget exhausted")
            return await complete(role, instructions, context, response_model, reserved_calls=reserved_calls)

        with patch.object(model, "complete", new=within_budget):
            await DesignAgents(self.store, model).run(self.project)
        saved = self.store.get(self.project.owner, self.project.id)
        self.assertLessEqual(model.calls, MAX_MODEL_CALLS)
        self.assertEqual(model.roles[-1], "reviewer")
        self.assertEqual(model.roles.count("reviewer"), 3)
        self.assertEqual(saved.status, "review")
        self.assertEqual(saved.current.architecture.blockers, [])
        self.assertEqual(saved.executions, [])

    async def test_real_blockers_are_repaired_before_first_proposal(self):
        proposed = architecture().model_copy(update={"data_design": "Generate both 10 and 20 readings."})
        model = StubDesignModel({
            "scenario": ScenarioBrief(outcome="Shipment quality", requirements=["Count excursions"], demonstration=["Show the result"]),
            "architect": proposed,
            "data": [DesignPatch(change_summary="Reviewed data"), DesignPatch(change_summary="Resolved sample count", data_design="Generate 20 readings with five known excursions.")],
            "notebook": DesignPatch(change_summary="Checked notebook"),
            "reviewer": [DesignReview(summary="Conflicting sample counts", blockers=["The data must have both 10 and 20 rows."]), DesignReview(summary="Consistent proposal")],
            "coordinator": ChangeRoute(roles=["data"], fields=["data_design"], reason="Repair conflicting sample counts"),
        })
        await DesignAgents(self.store, model).run(self.project)
        saved = self.store.get(self.project.owner, self.project.id)
        self.assertEqual(saved.current.architecture.blockers, [])
        self.assertEqual(saved.current.architecture.data_design, "Generate 20 readings with five known excursions.")
        self.assertEqual(saved.current.architecture.items, proposed.items)
        self.assertEqual(model.roles, ["scenario", "architect", "data", "notebook", "reviewer", "coordinator", "data", "reviewer"])
        self.assertEqual(len(saved.revisions), 1)
        self.assertEqual(saved.status, "review")
        self.assertEqual(saved.builds, [])
        self.assertIsNone(saved.approval)

    async def test_unresolved_repairs_never_publish_a_proposal(self):
        model = StubDesignModel({
            "scenario": ScenarioBrief(outcome="Shipment quality", requirements=["Count excursions"], demonstration=["Show the result"]),
            "architect": architecture(), "data": DesignPatch(change_summary="No repair found"),
            "notebook": DesignPatch(change_summary="Checked notebook"),
            "reviewer": DesignReview(summary="Still inconsistent", blockers=["The sample count conflicts with the expected total."]),
            "coordinator": ChangeRoute(roles=["data"], fields=["data_design"], reason="Resolve sample count"),
        })
        complete = model.complete

        async def unpublished(role, instructions, context, response_model, *, reserved_calls=0):
            self.assertIsNone(self.store.get(self.project.owner, self.project.id).current)
            return await complete(role, instructions, context, response_model, reserved_calls=reserved_calls)

        with patch.object(model, "complete", new=unpublished), self.assertRaisesRegex(AuthoringError, "two repair attempts"):
            await DesignAgents(self.store, model).run(self.project)
        saved = self.store.get(self.project.owner, self.project.id)
        self.assertEqual(model.roles.count("reviewer"), 3)
        self.assertEqual(model.roles.count("coordinator"), 2)
        self.assertEqual(saved.revisions, [])
        self.assertEqual(saved.builds, [])
        self.assertEqual(saved.executions, [])
        self.assertFalse(saved.can_deploy)

    async def test_reviewer_fields_include_their_owner_when_coordinator_misses_it(self):
        model = StubDesignModel({
            "scenario": ScenarioBrief(outcome="Shipment quality", requirements=["Count excursions"], demonstration=["Show the result"]),
            "architect": [architecture(), DesignPatch(change_summary="No structural change required")],
            "data": [DesignPatch(change_summary="Checked data"), DesignPatch(change_summary="Fixed the data note", data_design="The data note now matches the structured dependencies.")],
            "notebook": DesignPatch(change_summary="Checked notebook"),
            "reviewer": [DesignReview(summary="Fix dependency note", blockers=["data_design has the inconsistent dependency note."], fields=["data_design"]), DesignReview(summary="Consistent design")],
            "coordinator": ChangeRoute(roles=["architect"], fields=["summary"], reason="Fix the dependency description"),
        })
        await DesignAgents(self.store, model).run(self.project)
        saved = self.store.get(self.project.owner, self.project.id)
        self.assertEqual(model.roles[-4:], ["coordinator", "architect", "data", "reviewer"])
        self.assertEqual(saved.current.architecture.data_design, "The data note now matches the structured dependencies.")
        self.assertEqual(saved.current.architecture.blockers, [])

    async def test_automatic_repair_cannot_replace_proposed_components(self):
        original = architecture()
        replacement = original.items[1].model_copy(update={"name": "Different notebook"})
        changed = DesignPatch(change_summary="Replaced component", items=[replacement])
        model = StubDesignModel({
            "scenario": ScenarioBrief(outcome="Shipment quality", requirements=["Count excursions"], demonstration=["Show the result"]),
            "architect": [original, changed, changed], "data": DesignPatch(change_summary="Checked data"),
            "notebook": DesignPatch(change_summary="Checked notebook"),
            "reviewer": DesignReview(summary="Needs repair", blockers=["A contradictory component description."]),
            "coordinator": ChangeRoute(roles=["architect"], fields=["summary"], reason="Repair description"),
        })
        with self.assertRaises(AuthoringError):
            await DesignAgents(self.store, model).run(self.project)
        saved = self.store.get(self.project.owner, self.project.id)
        self.assertEqual(saved.revisions, [])
        self.assertEqual(saved.builds, [])

    async def test_technical_reviewer_question_is_repaired_without_asking_user(self):
        model = StubDesignModel({
            "scenario": ScenarioBrief(outcome="Shipment quality", requirements=["Count excursions"], demonstration=["Show the result"]),
            "architect": architecture(),
            "data": [DesignPatch(change_summary="Checked data"), DesignPatch(change_summary="Included the needed fields", data_design="Keep display names with the readings for the existing dashboard.")],
            "notebook": DesignPatch(change_summary="Checked notebook"),
            "reviewer": [DesignReview(summary="Dashboard needs local fields", question="Should we copy the player name into KQL or change the dashboard query?"), DesignReview(summary="Dashboard fields are available")],
            "coordinator": ChangeRoute(roles=["data"], fields=["data_design"], reason="The agent-selected storage detail can be repaired internally."),
        })
        await DesignAgents(self.store, model).run(self.project)
        saved = self.store.get(self.project.owner, self.project.id)
        self.assertEqual(saved.status, "review")
        self.assertEqual(saved.current.architecture.blockers, [])
        self.assertEqual(saved.current.architecture.data_design, "Keep display names with the readings for the existing dashboard.")
        self.assertEqual(model.roles, ["scenario", "architect", "data", "notebook", "reviewer", "coordinator", "data", "reviewer"])
        self.assertEqual(saved.executions, [])

    async def test_genuine_user_choice_is_asked_without_publishing_a_draft(self):
        question = "Should the demo contain 10 shipments or 20 shipments?"
        self.project = self.store.create("a" * 64, "Use exactly 10 shipments. Use exactly 20 shipments.")
        model = StubDesignModel({
            "scenario": ScenarioBrief(outcome="Shipment quality", requirements=["Count excursions"], demonstration=["Show the result"]),
            "architect": architecture(), "data": DesignPatch(change_summary="Checked data"),
            "notebook": DesignPatch(change_summary="Checked notebook"),
            "reviewer": DesignReview(summary="A business choice is needed", question=question),
            "coordinator": ChangeRoute(roles=["data"], fields=["data_design"], reason="The user gave two incompatible counts.", user_question=question,
                conflicting_requirements=["Use exactly 10 shipments.", "Use exactly 20 shipments."]),
        })
        with self.assertRaisesRegex(AuthoringError, "One choice is needed") as caught:
            await DesignAgents(self.store, model).run(self.project)
        self.assertIn(question, caught.exception.detail)
        self.assertEqual(self.store.get(self.project.owner, self.project.id).revisions, [])
        self.assertEqual(model.roles.count("coordinator"), 1)

    async def test_agent_invented_constraints_cannot_be_escalated_to_user(self):
        model = StubDesignModel({
            "scenario": ScenarioBrief(outcome="Shipment quality", requirements=["Count excursions"], demonstration=["Show the result"]),
            "architect": architecture(), "data": DesignPatch(change_summary="Checked data"),
            "notebook": DesignPatch(change_summary="Checked notebook"),
            "reviewer": DesignReview(summary="Technical mismatch", question="Which KQL table should hold the name?"),
            "coordinator": ChangeRoute(roles=["data"], fields=["data_design"], reason="Claimed conflict.", user_question="Should the name be copied to KQL?",
                conflicting_requirements=["Only KQL dashboards are allowed.", "Names must remain in the Lakehouse."]),
        })
        with self.assertRaises(AuthoringError) as caught:
            await DesignAgents(self.store, model).run(self.project)
        self.assertNotIn("One choice is needed", caught.exception.detail)
        self.assertNotIn("Should the name", caught.exception.detail)
        self.assertEqual(model.roles.count("coordinator"), 2)
        self.assertEqual(self.store.get(self.project.owner, self.project.id).revisions, [])

    async def test_localized_revision_preserves_other_items_and_skips_other_agents(self):
        published = self.store.update(self.project.owner, self.project.id, lambda saved: saved.publish_architecture(saved.operation_id, architecture(), "Initial", ["architect"]))
        revision = self.store.update(self.project.owner, self.project.id, lambda saved: saved.revise(1, published.current.fingerprint, "Explain the late-delivery calculation in the notebook"))
        changed = architecture().items[1].model_copy(update={"purpose": "Explain the late-delivery calculation"})
        model = StubDesignModel({
            "coordinator": ChangeRoute(roles=["notebook"], item_ids=["analysis"], reason="Notebook-only change"),
            "notebook": DesignPatch(change_summary="Updated notebook purpose", items=[changed]),
            "reviewer": DesignReview(summary="Dependencies still valid"),
        })
        await DesignAgents(self.store, model).run(revision)
        saved = self.store.get(self.project.owner, self.project.id)
        self.assertEqual(model.roles, ["coordinator", "notebook", "reviewer"])
        self.assertEqual(saved.current.architecture.items[0], published.current.architecture.items[0])
        self.assertEqual(saved.current.architecture.items[1].purpose, changed.purpose)
        self.assertEqual(saved.current.number, 2)

    async def test_revision_routes_data_fields_and_does_not_reuse_old_blockers(self):
        original = architecture().model_copy(update={"blockers": ["Old resolved finding"]})
        published = self.store.update(self.project.owner, self.project.id, lambda saved: saved.publish_architecture(saved.operation_id, original, "Initial", ["architect"]))
        revision = self.store.update(self.project.owner, self.project.id, lambda saved: saved.revise(1, published.current.fingerprint, "Correct the data source description"))
        model = StubDesignModel({
            "coordinator": ChangeRoute(roles=["notebook"], fields=["data_design"], item_ids=["analysis"], reason="Update data source"),
            "notebook": DesignPatch(change_summary="Preserved notebook"),
            "data": DesignPatch(change_summary="Corrected source", data_design="Gallery-staged JSONL inputs."),
            "reviewer": DesignReview(summary="Consistent design"),
        })
        await DesignAgents(self.store, model).run(revision)
        saved = self.store.get(self.project.owner, self.project.id)
        self.assertEqual(model.roles, ["coordinator", "notebook", "data", "reviewer"])
        self.assertEqual(saved.current.architecture.blockers, [])
        self.assertEqual(saved.current.architecture.data_design, "Gallery-staged JSONL inputs.")

    def test_patch_cannot_change_unrelated_item_or_field(self):
        changed = architecture().items[0].model_copy(update={"purpose": "Unrelated mutation"})
        with self.assertRaises(ValueError):
            apply_design_patch(architecture(), DesignPatch(change_summary="Bad", items=[changed]), "notebook", {"analysis"})
        with self.assertRaises(ValueError):
            apply_design_patch(architecture(), DesignPatch(change_summary="Bad", data_design="Unrelated mutation"), "notebook", {"analysis"})
        self.assertEqual(affected_items(architecture(), ["shipments"]), {"shipments", "analysis"})

    async def test_completed_stages_are_reused_after_interruption(self):
        responses = {
            "scenario": ScenarioBrief(outcome="Shipment quality", requirements=["Count excursions"], demonstration=["Show result"]),
            "architect": architecture(), "data": AuthoringError(503, "Temporary failure"),
            "notebook": DesignPatch(change_summary="Checked notebook"),
            "reviewer": DesignReview(summary="Requirements covered"),
        }
        with self.assertRaises(AuthoringError):
            await DesignAgents(self.store, StubDesignModel(responses)).run(self.project)
        self.store.recover_interrupted()
        resumed = self.store.update(self.project.owner, self.project.id, lambda saved: saved.retry())
        responses["data"] = DesignPatch(change_summary="Checked data")
        model = StubDesignModel(responses)
        await DesignAgents(self.store, model).run(resumed)
        self.assertEqual(model.roles, ["data", "notebook", "reviewer"])


class PackageValidationTests(unittest.IsolatedAsyncioTestCase):
    def test_row_shape_error_identifies_table_row_and_columns_without_values(self):
        from app.authoring_build import validate_generated_data
        data = GeneratedData.model_validate({"tables": [{"name": "player_events", "columns": [
            {"name": "value_num", "type": "real"}, {"name": "value_text", "type": "string"},
        ], "rows": [{"value_text": "private-row-value", "unexpected": "private-extra-value"}]}]})
        with self.assertRaises(ValueError) as caught:
            validate_generated_data(data)
        detail = str(caught.exception)
        self.assertIn("player_events", detail)
        self.assertIn("row 1", detail)
        self.assertIn("value_num", detail)
        self.assertIn("unexpected", detail)
        self.assertNotIn("private-row-value", detail)
        self.assertNotIn("private-extra-value", detail)

    def test_kql_data_rejects_null_text_without_changing_lakehouse_defaults(self):
        from app.authoring_build import validate_generated_data
        data = GeneratedData.model_validate({"tables": [{"name": "events", "columns": [{"name": "outcome", "type": "string"}], "rows": [{"outcome": None}]}]})
        validate_generated_data(data)
        with self.assertRaisesRegex(ValueError, "events.outcome"):
            validate_generated_data(data, require_non_null_strings=True)
        data.tables[0].rows[0]["outcome"] = ""
        validate_generated_data(data, require_non_null_strings=True)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = ProjectStore(Path(temporary.name) / "projects.sqlite3")
        created = self.store.create("a" * 64, "Show shipment quality")

        def prepare(project):
            project.publish_architecture(project.operation_id, architecture(), "Initial", ["architect"])
            project.approve(1, project.current.fingerprint)
            project.begin_preparation()

        self.project = self.store.update(created.owner, created.id, prepare)
        self.generated = GeneratedData.model_validate({"tables": [{
            "name": "readings", "columns": [{"name": "shipment", "type": "string"}],
            "rows": [{"shipment": "shipment-1"}],
        }]})

    def model(self, generator="import json\nprint('{}')"):
        return StubDesignModel({
            "data": GeneratedArtifacts.model_validate({"artifacts": [{
                "path": "data/generate.py", "item_id": "", "kind": "python", "content": generator,
            }]}),
            "notebook": GeneratedArtifacts.model_validate({"artifacts": [{
                "path": "notebooks/analysis.ipynb", "item_id": "analysis", "kind": "notebook",
                "content": json.dumps({"nbformat": 4, "nbformat_minor": 5, "metadata": {}, "cells": [{
                    "cell_type": "code", "metadata": {"language": "python"}, "source": ['spark.read.json("Files/data/readings.jsonl").write.format("delta").saveAsTable("readings")\n'],
                }]}),
            }]}),
            "reviewer": OutcomeChecks.model_validate({"checks": [{
                "expectation": 0, "item_id": "shipments", "query": "SELECT COUNT(*) FROM readings", "expected_json": "1",
            }]}),
            "packager": PresenterSteps(steps=["Open the shipment analysis."]),
        })

    async def test_package_checks_enable_deployment_without_fabric_access(self):
        model = self.model()
        model.complete = AsyncMock(wraps=model.complete)
        with patch("app.authoring_build.execute_generator", new=AsyncMock(return_value=self.generated)), patch("app.authoring_runtime._managed_client", new=AsyncMock(side_effect=AssertionError("No Fabric identity during preparation"))) as managed, patch("app.authoring_runtime._cli_client", new=AsyncMock(side_effect=AssertionError("No Fabric identity during preparation"))) as delegated:
            await PackageBuilder(self.store, model, "test-image").run(self.project)
        saved = self.store.get(self.project.owner, self.project.id)
        self.assertTrue(saved.can_deploy)
        self.assertEqual(saved.executions, [])
        self.assertNotIn("execution", [check.name for check in saved.builds[-1].checks])
        managed.assert_not_awaited()
        delegated.assert_not_awaited()
        data_call = next(call for call in model.complete.await_args_list if call.args[0] == "data")
        self.assertIn("tables", data_call.args[2]["data_output_schema"]["properties"])
        notebook_call = next(call for call in model.complete.await_args_list if call.args[0] == "notebook")
        self.assertIn("first positional argument", notebook_call.args[1])
        self.assertNotIn("Time filters use fixed ISO literals", notebook_call.args[1])
        self.assertEqual(notebook_call.args[2]["generated_tables"][0]["staged_path"], "Files/data/readings.jsonl")
        self.assertIn("data/generated.json", [artifact.path for artifact in saved.builds[-1].package.artifacts])

    async def test_remote_data_executor_never_falls_back_to_local_docker(self):
        execute = AsyncMock(return_value=self.generated)
        with patch("app.authoring_build.execute_generator", new=AsyncMock()) as local:
            await PackageBuilder(self.store, self.model(), data_executor=execute).run(self.project)
        self.assertEqual(execute.await_count, 2)
        local.assert_not_awaited()
        self.assertTrue(self.store.get(self.project.owner, self.project.id).can_deploy)

    async def test_nondeterministic_data_blocks_preparation(self):
        changed = self.generated.model_copy(deep=True)
        changed.tables[0].rows[0]["shipment"] = "different-shipment"
        execute = AsyncMock(side_effect=[self.generated, changed, self.generated, changed])
        with self.assertRaises(AuthoringError):
            await PackageBuilder(self.store, self.model(), data_executor=execute).run(self.project)
        self.assertEqual(execute.await_count, 4)
        self.assertFalse(self.store.get(self.project.owner, self.project.id).can_deploy)

    async def test_unsafe_code_blocks_preparation(self):
        model = self.model("import os")
        with self.assertRaises(AuthoringError):
            await PackageBuilder(self.store, model, "test-image").run(self.project)
        self.assertEqual(model.roles, ["data", "data"])
        self.assertFalse(self.store.get(self.project.owner, self.project.id).can_deploy)

    async def test_failed_data_execution_requests_bounded_data_only_repair(self):
        model = self.model()
        with patch("app.authoring_build.execute_generator", new=AsyncMock(side_effect=[AuthoringError(422, "Wrong column type"), self.generated, self.generated])):
            await PackageBuilder(self.store, model, "test-image").run(self.project)
        self.assertEqual(model.roles, ["data", "data", "notebook", "reviewer", "packager"])
        self.assertTrue(self.store.get(self.project.owner, self.project.id).can_deploy)

    async def test_failed_data_check_stops_before_workload_builders(self):
        model = self.model()
        execute = AsyncMock(side_effect=AuthoringError(422, "Data column type is invalid"))
        with self.assertRaisesRegex(AuthoringError, "Data column type is invalid"):
            await PackageBuilder(self.store, model, data_executor=execute).run(self.project)
        self.assertEqual(model.roles, ["data", "data"])
        self.assertEqual(execute.await_count, 2)
        self.assertFalse(self.store.get(self.project.owner, self.project.id).can_deploy)

    async def test_invalid_outcome_query_gets_bounded_reviewer_only_repair(self):
        model = self.model()
        complete = model.complete

        async def respond(role, instructions, context, response_model):
            result = await complete(role, instructions, context, response_model)
            if role == "reviewer" and model.roles.count("reviewer") == 1:
                result.checks[0].query = "SELECT MIN(CASE WHEN shipment = 'shipment-1' THEN 1 ELSE 0 END) FROM readings"
            return result

        with patch.object(model, "complete", new=respond), patch("app.authoring_build.execute_generator", new=AsyncMock(return_value=self.generated)):
            await PackageBuilder(self.store, model, "test-image").run(self.project)
        self.assertEqual(model.roles, ["data", "notebook", "reviewer", "reviewer", "packager"])
        saved = self.store.get(self.project.owner, self.project.id)
        self.assertTrue(saved.can_deploy)
        self.assertEqual(saved.executions, [])

    async def test_rti_repair_identifies_the_failing_query_without_other_builders(self):
        from test_authoring_fabric import realtime_package
        rti_architecture, rti_package = realtime_package()
        created = self.store.create(self.project.owner, "Show synthetic reading counts")

        def prepare(saved):
            saved.publish_architecture(saved.operation_id, rti_architecture, "Initial", ["architect"])
            saved.approve(1, saved.current.fingerprint)
            saved.begin_preparation()

        project = self.store.update(created.owner, created.id, prepare)
        generated = GeneratedData.model_validate_json(next(artifact.content for artifact in rti_package.artifacts if artifact.path == "data/generated.json"))
        model = self.model()
        model.responses["rti"] = GeneratedArtifacts(artifacts=[artifact for artifact in rti_package.artifacts if artifact.item_id])
        model.responses["reviewer"] = OutcomeChecks.model_validate_json(next(artifact.content for artifact in rti_package.artifacts if artifact.path == "validation/checks.json"))
        complete = model.complete

        async def respond(role, instructions, context, response_model):
            result = await complete(role, instructions, context, response_model)
            if role == "rti":
                self.assertIn("Time filters use fixed ISO literals", instructions)
                if model.roles.count("rti") == 1:
                    artifact = next(artifact for artifact in result.artifacts if artifact.item_id == "queries")
                    artifact.content.queries[0].query += ";"
                else:
                    self.assertIn("definitions/queries.json: queries[0].query", context["repair"])
                    self.assertIn("character", context["repair"])
            return result

        with patch.object(model, "complete", new=respond):
            await PackageBuilder(self.store, model, data_executor=AsyncMock(return_value=generated)).run(project)
        saved = self.store.get(project.owner, project.id)
        self.assertTrue(saved.can_deploy)
        self.assertEqual(model.roles, ["data", "rti", "rti", "reviewer", "packager"])
        self.assertEqual(saved.executions, [])

    async def test_invalid_cached_visual_returns_to_its_builder_for_repair(self):
        from app.authoring_fabric import _validate_item_definition
        from test_authoring_fabric import realtime_package
        rti_architecture, rti_package = realtime_package()
        item = next(item for item in rti_architecture.items if item.id == "dashboard")
        original = next(artifact for artifact in rti_package.artifacts if artifact.item_id == item.id)
        valid = GeneratedArtifacts(artifacts=[original])
        invalid = valid.model_copy(deep=True)
        definition = json.loads(invalid.artifacts[0].content)
        definition["tiles"][0]["visual"] = "unsupported_visual"
        invalid.artifacts[0].content = json.dumps(definition)
        instructions = "Build the dashboard."
        context = {"item_id": item.id}
        checkpoint = AgentCheckpoint(input_fingerprint=fingerprint({"instructions": instructions, "context": context}), result=invalid.model_dump_json())
        self.store.update(self.project.owner, self.project.id, lambda saved: saved.checkpoints.update({"build:rti": checkpoint}))
        model = StubDesignModel({"rti": valid})
        model.complete = AsyncMock(wraps=model.complete)

        def validate(result):
            _validate_item_definition(item, json.loads(result.artifacts[0].content), {})

        result = await PackageBuilder(self.store, model)._generate(self.project, "rti", instructions, context, GeneratedArtifacts, validate)
        self.assertEqual(result, valid)
        self.assertEqual(model.roles, ["rti"])
        self.assertIn("unsupported dashboard visual", model.complete.await_args.args[2]["repair"])
        self.assertEqual(self.store.get(self.project.owner, self.project.id).checkpoints["build:rti"].result, valid.model_dump_json())

    def test_rti_definitions_are_structured_and_visuals_are_enforced(self):
        from app.authoring_build import generated_artifacts, workload_response_type
        from test_authoring_fabric import realtime_package
        rti_architecture, package = realtime_package()
        items = [item for item in rti_architecture.items if item.item_type != "Eventhouse"]
        response_type = workload_response_type(items)
        payload = {"artifacts": [artifact.model_dump() for artifact in package.artifacts if artifact.item_id]}
        response = response_type.model_validate(payload)
        dashboard = next(artifact for artifact in response.artifacts if artifact.item_id == "dashboard")
        dashboard.content.tiles[0].visual = "scatter"
        normalized = generated_artifacts(response)
        self.assertEqual(json.loads(next(artifact.content for artifact in normalized if artifact.item_id == "dashboard"))["tiles"][0]["visual"], "scatter")
        schema = structured_schema(response_type)
        self.assertEqual(set(schema["$defs"]["DashboardTile"]["properties"]["visual"]["enum"]), {"table", "bar", "line", "timechart", "stat", "scatter"})
        self.assertEqual(schema["$defs"]["KQLDashboardArtifact"]["properties"]["content"]["$ref"], "#/$defs/DashboardDefinition")
        invalid = response.model_dump()
        next(artifact for artifact in invalid["artifacts"] if artifact["item_id"] == "dashboard")["content"]["tiles"][0]["visual"] = "unsupported_visual"
        with self.assertRaises(ValidationError):
            response_type.model_validate(invalid)

    def test_notebook_structure_is_constrained_before_python_validation(self):
        from app.authoring_build import generated_artifacts, workload_response_type
        response_type = workload_response_type([architecture().items[1]])
        source = self.model().responses["notebook"]
        response = response_type.model_validate(source.model_dump())
        artifact = generated_artifacts(response)[0]
        notebook = json.loads(artifact.content)
        self.assertEqual(notebook["nbformat"], 4)
        self.assertEqual(notebook["cells"][0]["execution_count"], None)
        self.assertEqual(notebook["cells"][0]["outputs"], [])
        schema = structured_schema(response_type)
        self.assertEqual(schema["$defs"]["NotebookArtifact"]["properties"]["content"]["$ref"], "#/$defs/NotebookDefinition")
        invalid = response.model_dump()
        invalid["artifacts"][0]["content"]["cells"][0]["cell_type"] = "raw"
        with self.assertRaises(ValidationError):
            response_type.model_validate(invalid)


if __name__ == "__main__":
    unittest.main()