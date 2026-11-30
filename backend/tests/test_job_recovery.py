import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app import job_store as module
from app.deployment_control import require_deployments_open
from app.auth import get_user_token
from app.routers import deploy, jobs


class JobRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "jobs.json"
        patcher = patch.object(module, "PERSIST_PATH", self.path)
        patcher.start()
        self.addCleanup(patcher.stop)

    def record(self, status="running", steps=None):
        return {
            "job_id": "11111111-1111-1111-1111-111111111111",
            "demo_id": "technology", "workspace_name": "test-workspace", "user_id": "test-user",
            "status": status, "created_at": "2026-09-18T10:00:00+00:00",
            "updated_at": "2026-09-18T10:01:00+00:00",
            "workspace_id": "22222222-2222-2222-2222-222222222222",
            "steps": steps if steps is not None else [
                {"name": "workspace", "status": "completed"},
                {"name": "run:05_dashboard", "status": "running", "detail": "Old progress"},
            ],
        }

    def test_recovery_persists_terminal_status_steps_and_analytics_once(self):
        self.path.write_text(json.dumps([self.record()]), encoding="utf-8")
        store = module.JobStore()
        with patch("app.analytics.record_deployment_event") as record:
            self.assertTrue(store.persist_recovered_jobs())
            self.assertTrue(store.persist_recovered_jobs())
            restarted = module.JobStore()
            self.assertTrue(restarted.persist_recovered_jobs())
        record.assert_called_once()
        self.assertEqual(record.call_args.args[0], "deploy_failed")
        self.assertEqual(record.call_args.kwargs["failed_step"], "run:05_dashboard")
        saved = json.loads(self.path.read_text())[0]
        self.assertEqual(saved["status"], "failed")
        self.assertEqual(saved["steps"][0]["status"], "completed")
        self.assertEqual(saved["steps"][1]["status"], "failed")
        self.assertIn("service restart", saved["error"])
        self.assertIn("Fabric work may still be running", saved["error"])
        self.assertEqual(saved["workspace_id"], self.record()["workspace_id"])
        self.assertNotEqual(saved["updated_at"], self.record()["updated_at"])

    def test_failure_before_plan_is_replayed(self):
        self.path.write_text(json.dumps([self.record(status="pending", steps=[])]), encoding="utf-8")
        store = module.JobStore()
        events = store.get_events(self.record()["job_id"])
        self.assertEqual([event["event"] for event in events], ["error"])
        self.assertIn("service restart", events[0]["data"]["message"])

    def test_recovery_storage_failure_blocks_new_deployments_and_does_not_emit_success(self):
        self.path.write_text(json.dumps([self.record()]), encoding="utf-8")
        original = self.path.read_text()
        store = module.JobStore()
        with patch.object(module.os, "replace", side_effect=OSError("disk unavailable")):
            with patch("app.analytics.record_deployment_event") as record:
                self.assertFalse(store.persist_recovered_jobs())
                with self.assertRaises(module.JobPersistenceError):
                    store.create_job("technology", "new-workspace", "test-user")
                record.assert_not_called()
        self.assertEqual(self.path.read_text(), original)
        self.assertEqual(list(Path(self.temp.name).glob("*.tmp")), [])
        self.assertEqual(len(store._jobs), 1)

    def test_initial_job_save_failure_does_not_start_or_keep_job(self):
        store = module.JobStore()
        with patch.object(module.os, "replace", side_effect=OSError("disk unavailable")):
            with patch("app.analytics.record_deployment_event") as record:
                with self.assertRaises(module.JobPersistenceError):
                    store.create_job("technology", "new-workspace", "test-user")
                record.assert_not_called()
        self.assertEqual(store._jobs, {})

    def test_corrupt_snapshot_is_not_silently_overwritten(self):
        for text in ["not-json", json.dumps([self.record(), {"invalid": True}])]:
            with self.subTest(text=text[:10]):
                self.path.write_text(text, encoding="utf-8")
                store = module.JobStore()
                self.assertFalse(store.persist_recovered_jobs())
                with self.assertRaises(module.JobPersistenceError):
                    store.create_job("technology", "new-workspace", "test-user")
                self.assertEqual(self.path.read_text(), text)

    def test_cleanup_explicitly_clears_workspace_but_omitted_field_preserves_it(self):
        self.path.write_text(json.dumps([self.record(status="completed")]), encoding="utf-8")
        store = module.JobStore()
        identifier = self.record()["job_id"]
        store.emit_event(identifier, {"event": "error", "data": {"message": "Error without cleanup"}})
        self.assertIsNotNone(store.get_job(identifier).workspace_id)
        store.emit_event(identifier, {"event": "error", "data": {
            "message": "Workspace cleanup completed", "workspaceId": "",
        }})
        self.assertIsNone(store.get_job(identifier).workspace_id)
        self.assertIsNone(json.loads(self.path.read_text())[0]["workspace_id"])

    def test_drain_marker_blocks_new_deployments_and_disappearing_marker_reopens(self):
        marker = Path(self.temp.name) / "deployments-paused"
        with patch.dict("os.environ", {"DEPLOYMENT_DRAIN_FILE": str(marker)}):
            require_deployments_open()
            marker.write_text("maintenance", encoding="utf-8")
            with self.assertRaises(HTTPException) as error:
                require_deployments_open()
            self.assertEqual(error.exception.status_code, 503)
            self.assertEqual(error.exception.headers["Retry-After"], "60")
            marker.unlink()
            require_deployments_open()

    def test_unreadable_drain_state_fails_closed(self):
        with patch("app.deployment_control.Path.stat", side_effect=PermissionError()):
            with self.assertRaises(HTTPException) as error:
                require_deployments_open()
        self.assertEqual(error.exception.status_code, 503)

    def test_startup_runs_one_worker_for_process_local_jobs(self):
        startup = (Path(__file__).resolve().parents[1] / "startup.sh").read_text()
        self.assertIn("--workers 1", startup)
        self.assertNotIn("--preload", startup)

    def test_job_and_legacy_deploy_honor_drain_before_creating_resources(self):
        marker = Path(self.temp.name) / "deployments-paused"
        marker.write_text("maintenance", encoding="utf-8")
        app = FastAPI()
        app.include_router(jobs.router)
        app.include_router(deploy.router)
        app.dependency_overrides[get_user_token] = lambda: "test-only-token"
        with patch.dict("os.environ", {"DEPLOYMENT_DRAIN_FILE": str(marker)}):
            with patch("app.routers.jobs.FabricClient") as job_client, patch("app.routers.deploy.FabricClient") as legacy_client:
                with TestClient(app) as client:
                    for path, body in [
                        ("/api/jobs", {"demo_id": "technology", "workspace_name": "test"}),
                        ("/api/deploy/technology", {"demo_id": "technology", "workspace_name": "test"}),
                    ]:
                        response = client.post(path, json=body)
                        self.assertEqual(response.status_code, 503, (path, response.text))
                        self.assertIn("maintenance", response.json()["detail"])
                job_client.assert_not_called()
                legacy_client.assert_not_called()


if __name__ == "__main__":
    unittest.main()
