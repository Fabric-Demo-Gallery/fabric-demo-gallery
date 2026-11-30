import argparse
import asyncio
import hashlib
import io
import json
import sys
import tempfile
from pathlib import Path
from zipfile import ZipFile

import httpx
from azure.identity.aio import AzureCliCredential


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from app.auth import _verify_token
from app.routers.fabby import verified_user_hash


BRIEFS = {
    "notebook": (
        "Create a parcel dispatch demo for an operations manager, using exactly one Lakehouse and one PySpark Notebook. "
        "Use a synthetic shipments table with 12 rows, shipment_id string, promised_minutes long, actual_minutes long. "
        "Use seed 47 and fixed values: promised_minutes is 60 in all 12 rows; actual_minutes is 80 for the first three "
        "and 45 for the other nine. Shipment IDs are S01 to S12. The notebook loads the JSONL data as typed columns, "
        "writes the shipments Delta table and displays late shipments. Exactly two expected results: 12 persisted "
        "shipments; exactly 3 have actual_minutes greater than promised_minutes. No extra items, reports, external "
        "sources or Azure resources. Use simple single-table scalar queries for independent verification. "
        "The late count is directly computed from the table, not a hardcoded output."
    ),
    "rti": (
        "Create an operational smart-meter RTI demo. Include one Eventhouse, one KQLDatabase, one custom-endpoint "
        "Eventstream, one KQLQueryset and one KQLDashboard. Replay a finite batch of synthetic meter_readings through "
        "the Eventstream into the database. Exactly 20 readings with reading_id string, meter string, usage long, "
        "observed_at datetime. Fixed time origin 2026-01-01T00:00:00Z and seed 47. IDs R01 to R20; meter M1 for first "
        "10, M2 for last 10. usage=120 for first 4 and usage=40 for remaining 16. Exactly two expected results: "
        "20 ingested events and exactly 4 readings with usage>100. Dashboard shows count and high-usage events. "
        "Use single-table KQL, no joins, no functions or time-relative filters. No continuous background emitter, "
        "external services, Lakehouse, Notebook, alert messages or extra items."
    ),
}


async def headers(tenant, *, deploying=False):
    async with AzureCliCredential(tenant_id=tenant, process_timeout=15) as credential:
        fabric = (await credential.get_token("https://api.fabric.microsoft.com/.default")).token
        auth = {"Authorization": f"Bearer {fabric}"}
        if deploying:
            auth["X-Storage-Token"] = (await credential.get_token("https://storage.azure.com/.default")).token
            auth["X-Kusto-Token"] = (await credential.get_token("https://kusto.kusto.windows.net/.default")).token
    owner = verified_user_hash(await asyncio.to_thread(_verify_token, fabric))
    return auth, owner


async def wait_project(client, project_id, target):
    previous = None
    async with asyncio.timeout(2400):
        while True:
            response = await client.get(f"/api/authoring/projects/{project_id}")
            response.raise_for_status()
            project = response.json()
            progress = project["progress"][-1] if project["progress"] else {}
            state = (project["status"], progress.get("role"), progress.get("status"), progress.get("detail"))
            if state != previous:
                print(json.dumps({"project": project_id, "status": project["status"], "progress": progress}), flush=True)
                previous = state
            if project["status"] in target:
                return project
            if project["status"] in {"failed", "blocked", "cancelled", "interrupted"}:
                print(json.dumps({"error": project.get("error"), "checks": (project.get("build") or {}).get("checks", [])}), flush=True)
                raise RuntimeError("The live workflow stopped before its required state.")
            await asyncio.sleep(2)


async def main(arguments):
    auth, owner = await headers(arguments.tenant, deploying=arguments.action == "deploy")
    if arguments.action == "identity":
        print(json.dumps({"owner": owner, "authentication": "verified"}))
        return
    async with httpx.AsyncClient(base_url=arguments.url, headers=auth, timeout=40) as client:
        if arguments.action == "design":
            response = await client.post("/api/authoring/projects", json={"brief": BRIEFS[arguments.scenario]})
            response.raise_for_status()
            identifier = response.json()["id"]
            print("PROJECT_ID=" + identifier, flush=True)
            project = await wait_project(client, identifier, {"review"})
            assert not project["can_deploy"] and project["approval"] is None and project["build"] is None
            print(json.dumps(project["current_revision"], indent=2))
            return
        identifier = arguments.project
        if not identifier:
            raise ValueError("--project is required for this action")
        response = await client.get(f"/api/authoring/projects/{identifier}")
        response.raise_for_status()
        project = response.json()
        revision = project["current_revision"]
        identity = {"revision": revision["number"], "fingerprint": revision["fingerprint"]} if revision else {}
        if arguments.action == "revise":
            untouched = {item["id"]: item for item in revision["architecture"]["items"]}
            response = await client.post(f"/api/authoring/projects/{identifier}/revise", json={**identity, "request": arguments.change})
            response.raise_for_status()
            assert response.json()["approval"] is None and not response.json()["can_deploy"]
            revised = await wait_project(client, identifier, {"review"})
            print(json.dumps({"revision": revised["current_revision"], "preserved_items": sum(untouched.get(item["id"]) == item for item in revised["current_revision"]["architecture"]["items"])}))
        elif arguments.action in {"prepare", "retry"}:
            response = await client.post(f"/api/authoring/projects/{identifier}/{'approve' if arguments.action == 'prepare' else 'retry'}", json=identity if arguments.action == "prepare" else {})
            response.raise_for_status()
            ready = await wait_project(client, identifier, {"ready"})
            assert ready["can_deploy"]
            print(json.dumps({"checks": ready["build"]["checks"], "build_id": ready["build"]["id"]}, indent=2))
        elif arguments.action in {"fresh", "journey"}:
            from app.authoring import Approval, Revision
            from app.authoring_agents import DesignAgents
            from app.authoring_build import PackageBuilder
            from app.authoring_model import AuthoringModel
            from app.authoring_runtime import package_archive
            from app.authoring_store import ProjectStore
            from app.config import Settings

            if arguments.action == "fresh" and not project["approval"]:
                raise ValueError("Fresh generation requires an already approved architecture")
            settings = Settings(azure_tenant_id=arguments.tenant)
            if not settings.authoring_sandbox_image:
                raise ValueError("Fresh generation requires the local isolated data runner")
            with tempfile.TemporaryDirectory(prefix="fdg-fresh-generation-") as temporary:
                store = ProjectStore(Path(temporary) / "projects.sqlite3")
                created = store.create(owner, project["brief"])
                design_model = None
                if arguments.action == "journey":
                    design_model = AuthoringModel(settings)
                    print(json.dumps({"source_project": identifier, "cached_design": False, "status": "designing"}), flush=True)
                    try:
                        await DesignAgents(store, design_model).run(created)
                    except Exception:
                        stopped = store.get(owner, created.id)
                        print(json.dumps({"status": "design_failed", "model_calls": design_model.calls,
                            "findings": {role: json.loads(stopped.checkpoints[role].result) for role in ("reviewer", "coordinator") if role in stopped.checkpoints}}, indent=2), flush=True)
                        raise
                    created = store.get(owner, created.id)
                    assert created.status == "review" and not created.current.architecture.blockers
                    assert not created.approval and not created.builds and not created.executions
                    revision = created.current.model_dump()

                def prepare(saved):
                    if arguments.action == "journey":
                        saved.approve(saved.current.number, saved.current.fingerprint)
                    else:
                        saved.revisions = [Revision.model_validate(revision)]
                        saved.approval = Approval.model_validate(project["approval"])
                        saved.status = "approved"
                    saved.begin_preparation()

                fresh = store.update(owner, created.id, prepare)
                assert not any(key.startswith("build:") for key in fresh.checkpoints) and not fresh.builds and not fresh.executions
                model = AuthoringModel(settings)
                print(json.dumps({"source_project": identifier, "revision": revision["number"], "cached_artifacts": 0, "status": "preparing"}), flush=True)
                await PackageBuilder(store, model, settings.authoring_sandbox_image).run(fresh)
                result = store.get(owner, fresh.id)
                checks = [check.model_dump() for check in result.builds[-1].checks]
                if not result.can_deploy or result.executions:
                    print(json.dumps({"status": result.status, "checks": checks}), flush=True)
                    raise RuntimeError("Fresh generation did not produce a ready tenant-free package")
                archive_bytes = package_archive(result)
                with ZipFile(io.BytesIO(archive_bytes)) as archive:
                    assert archive.testzip() is None
                    compile(archive.read("deploy.py"), "deploy.py", "exec")
                    entry_count = len(archive.namelist())
                visuals = {
                    artifact.item_id: [tile["visual"] for tile in json.loads(artifact.content)["tiles"]]
                    for artifact in result.builds[-1].package.artifacts
                    if any(item.id == artifact.item_id and item.item_type == "KQLDashboard" for item in result.current.architecture.items)
                }
                print(json.dumps({"status": result.status, "checks": checks, "design_calls": design_model.calls if design_model else 0, "model_calls": model.calls,
                    "model_tokens": model.tokens_used, "dashboard_visuals": visuals, "fabric_executions": len(result.executions),
                    "zip_entries": entry_count, "zip_bytes": len(archive_bytes), "sha256": hashlib.sha256(archive_bytes).hexdigest()}, indent=2))
        elif arguments.action == "export":
            response = await client.get(f"/api/authoring/projects/{identifier}/package")
            response.raise_for_status()
            assert "application/zip" in response.headers["content-type"]
            with ZipFile(io.BytesIO(response.content)) as archive:
                assert archive.testzip() is None
                assert {"deploy.py", "requirements.txt", "architecture.json", "package.json", "validation.json"} <= set(archive.namelist())
                compile(archive.read("deploy.py"), "deploy.py", "exec")
                print(json.dumps({"zip_entries": len(archive.namelist()), "sha256": hashlib.sha256(response.content).hexdigest(), "bytes": len(response.content)}))
        elif arguments.action == "deploy":
            if not arguments.allow_cloud or not arguments.capacity or not arguments.workspace:
                raise ValueError("Deployment requires --allow-cloud, --capacity, and --workspace")
            body = {**identity, "build_id": project["build"]["id"], "package_fingerprint": project["build"]["fingerprint"], "capacity_id": arguments.capacity, "workspace_name": arguments.workspace}
            response = await client.post(f"/api/authoring/projects/{identifier}/deploy", json=body)
            response.raise_for_status()
            job_id = response.json()["job_id"]
            repeated = await client.post(f"/api/authoring/projects/{identifier}/deploy", json=body)
            repeated.raise_for_status()
            assert repeated.json()["job_id"] == job_id
            completed = await wait_project(client, identifier, {"deployed"})
            print(json.dumps({"job_id": job_id, "execution": completed["executions"][-1]}, indent=2))
        elif arguments.action == "cleanup":
            if not arguments.allow_cloud:
                raise ValueError("Cleanup requires --allow-cloud and prior explicit user authorization")
            run = next(run for run in reversed(project["executions"]) if run["kind"] == "deploy")
            if not run["workspace_owned"] or not run["workspace_id"]:
                raise ValueError("No explicitly owned workspace to clean up")
            response = await client.delete(f"/api/jobs/{run['job_id']}/workspace")
            response.raise_for_status()
            verified = await client.get(f"https://api.fabric.microsoft.com/v1/workspaces/{run['workspace_id']}")
            assert verified.status_code == 404, "Cleanup must be confirmed by GET 404"
            print(json.dumps({"workspace_id": run["workspace_id"], "cleanup": "GET 404 confirmed"}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["identity", "design", "revise", "prepare", "retry", "fresh", "journey", "export", "deploy", "cleanup"])
    parser.add_argument("--url", default="http://127.0.0.1:8020")
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--scenario", choices=list(BRIEFS), default="notebook")
    parser.add_argument("--project")
    parser.add_argument("--change", default="Keep the schema, items and expected results. Make the notebook's purpose explicitly mention a dispatcher comparing promised versus actual delivery times.")
    parser.add_argument("--capacity")
    parser.add_argument("--workspace")
    parser.add_argument("--allow-cloud", action="store_true")
    asyncio.run(main(parser.parse_args()))