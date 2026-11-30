import ast
import base64
import copy
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from azure.eventhub.exceptions import EventHubError

from app.authoring import (
    Architecture,
    Artifact,
    AuthoringError,
    DemoPackage,
    fingerprint,
)
from app.authoring_fabric import (
    FabricPackageExecutor,
    _compile_notebook,
    _kusto_table,
    _prepare,
    _query,
    _scalar,
    validate_package_definition,
)
from app.fabric_client import FABRIC_API, ONELAKE_API, FabricClient, FabricError


def lakehouse_package():
    architecture = Architecture.model_validate({
        "title": "Readings", "summary": "Synthetic readings", "requirements": ["Count readings"],
        "items": [
            {"id": "lake", "name": "Readings", "item_type": "Lakehouse", "purpose": "Store data", "agent": "architect"},
            {"id": "load", "name": "Load", "item_type": "Notebook", "purpose": "Load data", "agent": "notebook", "depends_on": ["lake"]},
        ],
        "data_design": "Two typed rows", "expected_results": ["Two readings"],
    })
    notebook = {"nbformat": 4, "nbformat_minor": 5, "metadata": {}, "cells": [{
        "cell_type": "code", "metadata": {"language": "python", "id": "load-data"}, "outputs": [], "execution_count": None,
        "source": ['spark.read.json("Files/data/readings.jsonl").write.format("delta").saveAsTable("readings")\n'],
    }]}
    generated = {"tables": [{"name": "readings", "columns": [{"name": "value", "type": "long"}], "rows": [{"value": 1}, {"value": 2}]}]}
    checks = {"checks": [{"expectation": 0, "item_id": "lake", "query": "SELECT COUNT(*) FROM readings", "expected_json": "2"}]}
    package = DemoPackage(architecture_fingerprint=fingerprint(architecture), artifacts=[
        Artifact(path="data/generate.py", item_id="", kind="python", content="raise RuntimeError('must never execute')"),
        Artifact(path="data/generated.json", item_id="", kind="data", content=json.dumps(generated)),
        Artifact(path="notebooks/load.ipynb", item_id="load", kind="notebook", content=json.dumps(notebook)),
        Artifact(path="validation/checks.json", item_id="", kind="definition", content=json.dumps(checks)),
    ], presenter_steps=["Inspect the readings."])
    return architecture, package


def replace_json(package, path, transform):
    artifact = next(artifact for artifact in package.artifacts if artifact.path == path)
    value = json.loads(artifact.content)
    transform(value)
    artifact.content = json.dumps(value)


def realtime_package(stream=False):
    original, package = lakehouse_package()
    definitions = [
        {"id": "house", "name": "Telemetry", "item_type": "Eventhouse", "purpose": "Host database", "agent": "architect"},
        {"id": "database", "name": "ReadingsDB", "item_type": "KQLDatabase", "purpose": "Store events", "agent": "rti", "depends_on": ["house"]},
        {"id": "queries", "name": "Queries", "item_type": "KQLQueryset", "purpose": "Query events", "agent": "rti", "depends_on": ["database"]},
        {"id": "dashboard", "name": "Dashboard", "item_type": "KQLDashboard", "purpose": "Inspect events", "agent": "rti", "depends_on": ["queries"]},
    ]
    if stream:
        definitions.insert(2, {"id": "stream", "name": "EventFeed", "item_type": "Eventstream", "purpose": "Replay frozen events", "agent": "rti", "depends_on": ["database"]})
    architecture = Architecture.model_validate({**original.model_dump(), "items": list(reversed(definitions))})
    package.artifacts = [artifact for artifact in package.artifacts if artifact.item_id != "load"]
    for logical_id, content in (
        ("database", {"tables": [{"name": "readings", "columns": [{"name": "value", "type": "long"}]}]}),
        ("queries", {"queries": [{"title": "Count", "query": "readings | count"}]}),
        ("dashboard", {"tiles": [{"title": "Count", "query": "readings | count", "visual": "stat"}]}),
    ):
        package.artifacts.append(Artifact(path=f"definitions/{logical_id}.json", item_id=logical_id, kind="definition", content=json.dumps(content)))
    if stream:
        package.artifacts.append(Artifact(path="definitions/stream.json", item_id="stream", kind="definition", content=json.dumps({"database_id": "database", "table_name": "readings"})))
    replace_json(package, "validation/checks.json", lambda value: value["checks"][0].update(item_id="database", query="readings | summarize Total = count()"))
    package.architecture_fingerprint = fingerprint(architecture)
    return architecture, package


def kusto_result(value=2):
    return {"Tables": [{"TableName": "PrimaryResult", "Columns": [{"ColumnName": "Total", "ColumnType": "long"}], "Rows": [[value]]}]}


def decode_definition(definition):
    return json.loads(base64.b64decode(definition["parts"][0]["payload"]))


class FakeFabric:
    def __init__(self, architecture, package):
        self.architecture = architecture
        self.package = package
        self.events = []
        self.remote = {}
        self.definitions = {}
        self.files = {}
        self.topologies = {}
        self.query_results = {}
        self.notebook_values = {0: 2}
        self.job_status = "Completed"
        self.upload_error = None
        self.schema_error = None
        self.connection_error = None
        self.definition_lro = False
        self._client = SimpleNamespace(post=self.query)
        self._storage_client = SimpleNamespace(get=self.read_file)

    def create(self, kind, name, definition=None):
        logical_id = next(item.id for item in self.architecture.items if item.name == name)
        self.events.append(("create", logical_id))
        result = {"id": f"fabric-{logical_id}", "type": kind, "displayName": name}
        self.remote[result["id"]] = result
        if definition:
            self.definitions[result["id"]] = copy.deepcopy(definition)
        return result

    async def create_lakehouse(self, workspace_id, name):
        return self.create("Lakehouse", name)

    async def upload_file_to_lakehouse(self, workspace_id, lakehouse_id, remote_path, local_path):
        self.events.append(("upload", lakehouse_id, remote_path))
        if self.upload_error:
            raise self.upload_error
        self.files[f"{ONELAKE_API}/{workspace_id}/{lakehouse_id}/Files/{remote_path}"] = Path(local_path).read_bytes()

    async def create_item(self, workspace_id, item_type, display_name, definition=None):
        return self.create(item_type, display_name, definition)

    async def update_item_definition(self, workspace_id, item_id, definition):
        self.events.append(("definition", item_id))
        self.definitions[item_id] = copy.deepcopy(definition)

    async def run_notebook(self, workspace_id, notebook_id, lakehouse_id, lakehouse_name):
        self.events.append(("run", notebook_id, lakehouse_id))
        logical_id = notebook_id.removeprefix("fabric-")
        plan = _prepare(self.architecture, self.package)
        selected = [index for index, check in enumerate(plan.checks) if plan.validators.get(check["item_id"]) == logical_id]
        receipt = {"package_fingerprint": fingerprint(self.package), "notebook_id": logical_id, "workspace_id": workspace_id,
                   "lakehouse_id": lakehouse_id, "notebook_item_id": notebook_id, "validated_at": "2026-10-06T10:01:00+00:00",
                   "results": [{"check": index, "actual": self.notebook_values.get(index, 2)} for index in selected]}
        self.files[f"{ONELAKE_API}/{workspace_id}/{lakehouse_id}/Files/authoring-validation/{fingerprint(self.package)}-{logical_id}.json"] = json.dumps(receipt).encode()
        return {"id": "job-" + notebook_id, "status": self.job_status, "itemId": notebook_id, "jobType": "RunNotebook"}

    async def create_eventhouse(self, workspace_id, name):
        return self.create("Eventhouse", name)

    async def get_eventhouse(self, workspace_id, eventhouse_id):
        self.events.append(("eventhouse", eventhouse_id))
        return {**self.remote[eventhouse_id], "properties": {"queryServiceUri": "https://engine.kusto.fabric.microsoft.com"}}

    async def create_kql_database(self, workspace_id, name, eventhouse_id):
        self.events.append(("database_parent", eventhouse_id))
        return self.create("KQLDatabase", name)

    async def add_table_schema_to_database(self, workspace_id, database_id, eventhouse_id, schema):
        self.events.append(("schema", database_id, eventhouse_id, schema))
        if self.schema_error:
            raise self.schema_error

    async def kusto_ingest_inline(self, query_uri, database_name, table_name, csv_data, token):
        self.events.append(("ingest", query_uri, database_name, table_name, csv_data))
        return {"Tables": [{"TableName": "Ingested", "Columns": [{"ColumnName": "ExtentId"}], "Rows": [["extent"]]}]}

    async def create_kql_queryset_with_queries(self, workspace_id, name, cluster_uri, database_name, queries):
        self.events.append(("queryset", cluster_uri, database_name, queries))
        return self.create("KQLQueryset", name)

    async def create_eventstream_with_topology(self, workspace_id, name, database_item_id, database_name, table_name):
        item = self.create("Eventstream", name)
        self.topologies[item["id"]] = {
            "sources": [{"id": "source-id", "name": "LiveCustomEndpoint", "type": "CustomEndpoint", "properties": {}, "status": "Running"}],
            "streams": [{"name": name + "-stream", "type": "DefaultStream", "inputNodes": [{"name": "LiveCustomEndpoint"}], "status": "Running"}],
            "destinations": [{"name": "ToEventhouse", "type": "Eventhouse", "status": "Running", "inputNodes": [{"name": name + "-stream"}],
                              "properties": {"workspaceId": workspace_id, "itemId": database_item_id, "databaseName": database_name, "tableName": table_name, "dataIngestionMode": "ProcessedIngestion"}}],
            "operators": [],
        }
        return item

    async def list_items(self, workspace_id):
        self.events.append(("list", workspace_id))
        return list(self.remote.values())

    async def _request(self, method, url, **kwargs):
        self.events.append((method, url))
        if "/kqlDatabases/" in url:
            database_id = url.rsplit("/", 1)[1]
            return httpx.Response(200, json={**self.remote[database_id], "properties": {"parentEventhouseItemId": "fabric-house", "databaseType": "ReadWrite", "queryServiceUri": "https://engine.kusto.fabric.microsoft.com"}})
        if "/jobs/instances/" in url:
            notebook_id = url.split("/items/")[1].split("/")[0]
            return httpx.Response(200, json={"id": "job-" + notebook_id, "status": self.job_status, "itemId": notebook_id, "jobType": "RunNotebook",
                                           "startTimeUtc": "2026-10-06T10:00:00", "endTimeUtc": "2026-10-06T10:02:00"})
        if "/getDefinition" in url:
            item_id = url.split("/items/")[1].split("/")[0]
            if self.definition_lro:
                return httpx.Response(202, headers={"Location": f"{FABRIC_API}/operations/{item_id}"})
            return httpx.Response(200, json={"definition": self.definitions[item_id]})
        if "/operations/" in url and url.endswith("/result"):
            return httpx.Response(200, json={"definition": self.definitions[url.split("/operations/")[1].split("/")[0]]})
        if url.endswith("/topology"):
            return httpx.Response(200, json=self.topologies[url.split("/eventstreams/")[1].split("/")[0]])
        if url.endswith("/connection"):
            if self.connection_error:
                raise self.connection_error
            return httpx.Response(200, json={"type": "CustomEndpoint", "eventHubName": "events", "fullyQualifiedNamespace": "fake.servicebus.windows.net",
                                           "accessKeys": {"primaryConnectionString": "Endpoint=sb://fake.servicebus.windows.net/;SharedAccessKeyName=send;SharedAccessKey=fake;EntityPath=events"}})
        raise AssertionError(f"Unexpected Fabric request {method} {url}")

    async def _poll_lro(self, location):
        self.events.append(("poll", location))
        return {"status": "Succeeded"}

    async def query(self, url, **kwargs):
        self.events.append(("query", url, kwargs["json"]))
        query = kwargs["json"]["csl"]
        if query in self.query_results:
            value = self.query_results[query]
            return value if isinstance(value, httpx.Response) else httpx.Response(200, json=value)
        if query.endswith("| getschema"):
            return httpx.Response(200, json={"Tables": [{"TableName": "PrimaryResult", "Columns": [{"ColumnName": "ColumnName"}, {"ColumnName": "ColumnType"}], "Rows": [["value", "long"]]}]})
        return httpx.Response(200, json=kusto_result())

    async def read_file(self, url):
        self.events.append(("read_output", url))
        return httpx.Response(200, content=self.files[url]) if url in self.files else httpx.Response(404)


class FakeBatch:
    def __init__(self):
        self.events = []

    def add(self, event):
        if self.events:
            raise ValueError("batch full")
        self.events.append(event)

    def __len__(self):
        return len(self.events)


class FakeProducer:
    def __init__(self):
        self.sent = []
        self.error = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def create_batch(self):
        return FakeBatch()

    async def send_batch(self, batch):
        if self.error:
            raise self.error
        self.sent.extend(json.loads(event.body_as_str()) for event in batch.events)


class FabricExecutorTests(unittest.IsolatedAsyncioTestCase):
    def test_notebooks_cannot_reach_private_runtime_or_indirect_execution(self):
        for source in (
            "spark.sparkContext._jvm.java.lang.Runtime.getRuntime()",
            "from pandas.io.common import os\nos.getenv('HOME')",
            "import pandas as pandas\npandas.read_pickle('/tmp/input')",
            "spark.sql('SELECT java_method(\'java.lang.Runtime\', \'getRuntime\') FROM readings')",
            "query = 'SELECT COUNT(*) FROM readings'\nspark.sql(query)",
            "executor = spark.sql\nexecutor('SELECT COUNT(*) FROM readings')",
            "spark.read.format('jdbc').load()",
            "spark.read.option('path', '/tmp/input').json('Files/data/readings.jsonl')",
        ):
            architecture, package = lakehouse_package()
            replace_json(package, "notebooks/load.ipynb", lambda notebook: notebook["cells"][0].update(source=[source]))
            with self.subTest(source=source), self.assertRaises(AuthoringError):
                validate_package_definition(architecture, package)

    def test_notebook_public_dataframe_transformations_remain_supported(self):
        architecture, package = lakehouse_package()
        source = (
            "from pyspark.sql import functions as functions\n"
            "readings = spark.read.json('Files/data/readings.jsonl')\n"
            "readings = readings.withColumn('doubled', functions.col('value') * 2)\n"
            "readings.filter(functions.col('value') > 0).write.format('delta').mode('overwrite').saveAsTable('readings')\n"
        )
        replace_json(package, "notebooks/load.ipynb", lambda notebook: notebook["cells"][0].update(source=[source]))
        validate_package_definition(architecture, package)

    def test_rejected_notebook_path_reports_the_allowed_inputs(self):
        architecture, package = lakehouse_package()
        replace_json(package, "notebooks/load.ipynb", lambda notebook: notebook["cells"][0].update(source=['spark.read.json("Files/data/missing.jsonl")\n']))
        with self.assertRaises(AuthoringError) as caught:
            validate_package_definition(architecture, package)
        self.assertIn("Files/data/missing.jsonl", caught.exception.detail)
        self.assertIn("Files/data/readings.jsonl", caught.exception.detail)

    def test_notebook_reads_multiple_columns_but_verification_remains_scalar(self):
        architecture, package = lakehouse_package()
        replace_json(package, "notebooks/load.ipynb", lambda notebook: notebook["cells"][0]["source"].append('spark.sql("SELECT value, value * 2 AS doubled FROM readings").show()\n'))
        validate_package_definition(architecture, package)
        replace_json(package, "validation/checks.json", lambda definition: definition["checks"][0].update(query="SELECT value, value * 2 AS doubled FROM readings"))
        with self.assertRaisesRegex(AuthoringError, "exactly one value"):
            validate_package_definition(architecture, package)

    async def test_lakehouse_order_callback_upload_compilation_and_independent_checks(self):
        architecture, package = lakehouse_package()
        before = package.model_dump_json()
        client = FakeFabric(architecture, package)
        callbacks = []

        async def on_item(logical_id, metadata):
            client.events.append(("callback", logical_id))
            callbacks.append((logical_id, dict(metadata)))

        executor = FabricPackageExecutor(client)
        items = await executor.deploy(architecture, package, "sandbox", on_item)
        self.assertEqual(client.events[:5], [("list", "sandbox"), ("create", "lake"), ("callback", "lake"), ("upload", "fabric-lake", "data/readings.jsonl"), ("create", "load")])
        self.assertLess(client.events.index(("callback", "load")), client.events.index(("definition", "fabric-load")))
        self.assertLess(client.events.index(("definition", "fabric-load")), client.events.index(("run", "fabric-load", "fabric-lake")))
        self.assertEqual(callbacks[1][1]["lakehouse_id"], "fabric-lake")
        self.assertEqual([json.loads(line) for line in client.files[f"{ONELAKE_API}/sandbox/fabric-lake/Files/data/readings.jsonl"].splitlines()], [{"value": 1}, {"value": 2}])
        notebook = decode_definition(client.definitions["fabric-load"])
        source_notebook = json.loads(package.artifacts[2].content)
        self.assertEqual(notebook["cells"][:-1], source_notebook["cells"])
        footer = "".join(notebook["cells"][-1]["source"])
        ast.parse(footer)
        self.assertIn(".limit(2).collect()", footer)
        self.assertIn("type(_fdg_actual) is type(_fdg_expected)", footer)
        self.assertEqual(notebook["metadata"]["dependencies"]["lakehouse"]["default_lakehouse_workspace_id"], "sandbox")
        evidence = await executor.verify(architecture, package, "sandbox", items)
        self.assertTrue(any("Expectation 0" in result and "returned 2" in result for result in evidence))
        self.assertTrue(any(event[0] == "read_output" for event in client.events))
        self.assertEqual(package.model_dump_json(), before)

    async def test_invalid_packages_never_reach_a_client_operation(self):
        for change in ({"query": "SELECT nope(1)"}, {"expectation": 1}, {"expected_json": "[]"}, {"item_id": "missing"}):
            with self.subTest(change=change):
                architecture, package = lakehouse_package()
                replace_json(package, "validation/checks.json", lambda value, change=change: value["checks"][0].update(change))
                client = FakeFabric(architecture, package)
                with self.assertRaises(AuthoringError):
                    await FabricPackageExecutor(client).deploy(architecture, package, "sandbox")
                self.assertEqual(client.events, [])

    async def test_created_item_callback_survives_later_upload_or_schema_failure(self):
        for kind in ("lakehouse", "kql"):
            architecture, package = lakehouse_package() if kind == "lakehouse" else realtime_package()
            client = FakeFabric(architecture, package)
            if kind == "lakehouse":
                client.upload_error = FabricError(403, "upload denied")
            else:
                client.schema_error = FabricError(500, "schema failed")
            callbacks = []

            async def on_item(logical_id, metadata, callbacks=callbacks):
                callbacks.append(logical_id)

            with self.assertRaises(AuthoringError):
                await FabricPackageExecutor(client, "test-kusto-token").deploy(architecture, package, "sandbox", on_item)
            self.assertEqual(callbacks, ["lake"] if kind == "lakehouse" else ["house", "database"])

    async def test_unsuccessful_notebook_jobs_never_become_evidence(self):
        for status in ("Failed", "Cancelled", "Running", "", "NotStarted"):
            architecture, package = lakehouse_package()
            client = FakeFabric(architecture, package)
            client.job_status = status
            with self.subTest(status=status), self.assertRaises(AuthoringError):
                await FabricPackageExecutor(client).deploy(architecture, package, "sandbox")

    async def test_missing_wrong_and_tampered_notebook_results_block(self):
        for alteration in ("missing", "value", "fingerprint", "omitted", "duplicate", "failed_job", "stale"):
            architecture, package = lakehouse_package()
            client = FakeFabric(architecture, package)
            executor = FabricPackageExecutor(client)
            items = await executor.deploy(architecture, package, "sandbox")
            path = next(path for path in client.files if "authoring-validation/" in path)
            receipt = json.loads(client.files[path])
            if alteration == "missing":
                del client.files[path]
            elif alteration == "failed_job":
                client.job_status = "Failed"
            else:
                if alteration == "value":
                    receipt["results"][0]["actual"] = "2"
                elif alteration == "fingerprint":
                    receipt["package_fingerprint"] = "f" * 64
                elif alteration == "omitted":
                    receipt["results"] = []
                elif alteration == "stale":
                    receipt["validated_at"] = "2026-10-05T10:01:00+00:00"
                else:
                    receipt["results"].append(receipt["results"][0])
                client.files[path] = json.dumps(receipt).encode()
            with self.subTest(alteration=alteration), self.assertRaises(AuthoringError):
                await executor.verify(architecture, package, "sandbox", items)

    async def test_rti_parent_bindings_data_seed_saved_queries_and_checks(self):
        architecture, package = realtime_package()
        client = FakeFabric(architecture, package)
        executor = FabricPackageExecutor(client, "test-kusto-token")
        items = await executor.deploy(architecture, package, "sandbox")
        self.assertEqual([event[1] for event in client.events if event[0] == "create"], ["house", "database", "queries", "dashboard"])
        self.assertEqual(items["database"]["eventhouse_id"], "fabric-house")
        self.assertEqual(items["dashboard"]["database_id"], "fabric-database")
        self.assertIn(("ingest", "https://engine.kusto.fabric.microsoft.com", "ReadingsDB", "readings", "1\n2\n"), client.events)
        dashboard = decode_definition(client.definitions["fabric-dashboard"])
        self.assertEqual(dashboard["dataSources"][0]["database"], "fabric-database")
        self.assertEqual(dashboard["tiles"][0]["query"], "readings | count")
        evidence = await executor.verify(architecture, package, "sandbox", items)
        self.assertTrue(any("schema matched; observed 2 rows" in result for result in evidence))
        self.assertTrue(any("Expectation 0" in result for result in evidence))
        for event in client.events:
            if event[0] == "query":
                self.assertTrue(event[1].endswith("/v1/rest/query"))
                self.assertTrue(event[2]["properties"]["Options"]["request_readonly_hardline"])

    async def test_kusto_token_is_required_before_any_write(self):
        architecture, package = realtime_package()
        client = FakeFabric(architecture, package)
        with self.assertRaisesRegex(AuthoringError, "Kusto token"):
            await FabricPackageExecutor(client).deploy(architecture, package, "sandbox")
        self.assertEqual(client.events, [])

    async def test_scatter_visual_compiles_with_numeric_axes(self):
        architecture, package = realtime_package()
        replace_json(package, "definitions/dashboard.json", lambda definition: definition["tiles"][0].update(visual="scatter", query="readings | project value, doubled = value * 2"))
        client = FakeFabric(architecture, package)
        await FabricPackageExecutor(client, "test-kusto-token").deploy(architecture, package, "sandbox")
        dashboard = decode_definition(client.definitions["fabric-dashboard"])
        tile = dashboard["tiles"][0]
        self.assertEqual(tile["visualType"], "scatter")
        self.assertEqual(tile["visualOptions"]["xColumn"], {"type": "infer"})
        self.assertEqual(tile["visualOptions"]["yColumns"], {"type": "infer"})

    async def test_all_checks_are_required_even_when_expectations_repeat(self):
        architecture, package = lakehouse_package()
        architecture.expected_results.append("Sum is three")
        package.architecture_fingerprint = fingerprint(architecture)
        replace_json(package, "validation/checks.json", lambda value: value["checks"].extend([
            {"expectation": 1, "item_id": "lake", "query": "SELECT SUM(value) FROM readings", "expected_json": "3"},
            {"expectation": 0, "item_id": "lake", "query": "SELECT COUNT(value) FROM readings", "expected_json": "2"},
        ]))
        client = FakeFabric(architecture, package)
        client.notebook_values = {0: 2, 1: 3, 2: 2}
        executor = FabricPackageExecutor(client)
        items = await executor.deploy(architecture, package, "sandbox")
        evidence = await executor.verify(architecture, package, "sandbox", items)
        self.assertEqual(sum(result.startswith("Expectation ") for result in evidence), 3)
        path = next(path for path in client.files if "authoring-validation/" in path)
        receipt = json.loads(client.files[path])
        receipt["results"].pop()
        client.files[path] = json.dumps(receipt).encode()
        with self.assertRaisesRegex(AuthoringError, "omitted"):
            await executor.verify(architecture, package, "sandbox", items)

    async def test_checks_bind_to_final_notebook_and_ambiguous_chains_block(self):
        architecture, package = lakehouse_package()
        architecture.items.append(architecture.items[1].model_copy(update={"id": "final", "name": "Final", "depends_on": ["load"]}))
        artifact = package.artifacts[2].model_copy(update={"path": "notebooks/final.ipynb", "item_id": "final"})
        notebook = json.loads(artifact.content)
        notebook["cells"][0]["source"] = ['total = spark.table("readings").count()\n']
        artifact.content = json.dumps(notebook)
        package.artifacts.append(artifact)
        package.architecture_fingerprint = fingerprint(architecture)
        client = FakeFabric(architecture, package)
        executor = FabricPackageExecutor(client)
        items = await executor.deploy(architecture, package, "sandbox")
        self.assertEqual(_prepare(architecture, package).validators, {"lake": "final"})
        self.assertLess(client.events.index(("run", "fabric-load", "fabric-lake")), client.events.index(("run", "fabric-final", "fabric-lake")))
        await executor.verify(architecture, package, "sandbox", items)
        architecture.items[-1].depends_on = ["lake"]
        package.architecture_fingerprint = fingerprint(architecture)
        client = FakeFabric(architecture, package)
        with self.assertRaisesRegex(AuthoringError, "final dependent Notebook"):
            await FabricPackageExecutor(client).deploy(architecture, package, "sandbox")
        self.assertEqual(client.events, [])

    async def test_kql_table_schema_and_stream_reference_mismatches_block_before_writes(self):
        for path, mutation in (
            ("definitions/database.json", lambda value: value["tables"][0]["columns"][0].update(type="real")),
            ("definitions/database.json", lambda value: value["tables"][0].update(name="missing")),
            ("definitions/database.json", lambda value: value["tables"].append(copy.deepcopy(value["tables"][0]))),
            ("definitions/stream.json", lambda value: value.update(database_id="house")),
            ("definitions/stream.json", lambda value: value.update(table_name="missing")),
            ("definitions/stream.json", lambda value: value.update(connection_string="not-supported")),
        ):
            architecture, package = realtime_package(stream=True)
            replace_json(package, path, mutation)
            client = FakeFabric(architecture, package)
            with self.subTest(path=path), self.assertRaises(AuthoringError):
                await FabricPackageExecutor(client, "test-kusto-token").deploy(architecture, package, "sandbox")
            self.assertEqual(client.events, [])

    async def test_existing_items_block_without_adoption_or_writes(self):
        architecture, package = lakehouse_package()
        client = FakeFabric(architecture, package)
        client.remote["existing"] = {"id": "existing", "displayName": "readings", "type": "Lakehouse"}
        with self.assertRaisesRegex(AuthoringError, "already contains"):
            await FabricPackageExecutor(client).deploy(architecture, package, "sandbox")
        self.assertEqual(client.events, [("list", "sandbox")])

    async def test_separate_executor_verifies_and_detects_changed_jsonl(self):
        architecture, package = lakehouse_package()
        client = FakeFabric(architecture, package)
        items = await FabricPackageExecutor(client).deploy(architecture, package, "sandbox")
        verifier = FabricPackageExecutor(client)
        await verifier.verify(architecture, package, "sandbox", items)
        client.files[f"{ONELAKE_API}/sandbox/fabric-lake/Files/data/readings.jsonl"] = b'{"value":false}\n'
        with self.assertRaisesRegex(AuthoringError, "JSONL data differs"):
            await verifier.verify(architecture, package, "sandbox", items)

    async def test_real_fabric_client_with_in_memory_http_transport_and_lros(self):
        architecture, package = lakehouse_package()
        fake = FakeFabric(architecture, package)
        requests = []
        pending_jobs = {}

        async def handle(request):
            requests.append((request.method, str(request.url)))
            url = str(request.url)
            path = request.url.path
            body = json.loads(request.content) if request.content and request.headers.get("Content-Type") == "application/json" else {}
            if request.url.host == "onelake.dfs.fabric.microsoft.com":
                key = ONELAKE_API + path
                if request.method == "PUT":
                    fake.files[key] = b""
                elif request.method == "PATCH" and request.url.params.get("action") == "append":
                    fake.files[key] += request.content
                elif request.method == "GET":
                    return await fake.read_file(key)
                return httpx.Response(200)
            self.assertEqual(request.url.host, "api.fabric.microsoft.com")
            if request.method == "GET" and path.endswith("/items"):
                return httpx.Response(200, json={"value": await fake.list_items("sandbox")})
            if request.method == "POST" and path.endswith("/lakehouses"):
                fake.create("Lakehouse", body["displayName"])
                return httpx.Response(202, headers={"Location": FABRIC_API + "/operations/create-lake"})
            if path.endswith(("/operations/create-lake", "/operations/definition")):
                return httpx.Response(200, json={"status": "Succeeded"})
            if request.method == "POST" and path.endswith("/items"):
                return httpx.Response(201, json=fake.create(body["type"], body["displayName"]))
            if path.endswith("/updateDefinition"):
                item_id = path.split("/items/")[1].split("/")[0]
                await fake.update_item_definition("sandbox", item_id, body["definition"])
                return httpx.Response(202, headers={"Location": FABRIC_API + "/operations/definition"})
            if request.method == "POST" and path.endswith("/jobs/instances"):
                item_id = path.split("/items/")[1].split("/")[0]
                await fake.run_notebook("sandbox", item_id, "fabric-lake", "Readings")
                location = f"{FABRIC_API}/workspaces/sandbox/items/{item_id}/jobs/instances/job-{item_id}"
                pending_jobs[location] = {"id": f"job-{item_id}", "itemId": item_id, "jobType": "RunNotebook", "status": "Completed",
                                          "startTimeUtc": "2026-10-06T10:00:00", "endTimeUtc": "2026-10-06T10:02:00"}
                return httpx.Response(202, headers={"Location": location})
            if url in pending_jobs:
                return httpx.Response(200, json=pending_jobs[url])
            return await fake._request(request.method, url)

        real_async_client = httpx.AsyncClient
        def transport_client(*args, **kwargs):
            return real_async_client(*args, transport=httpx.MockTransport(handle), **kwargs)

        with patch("app.fabric_client.httpx.AsyncClient", side_effect=transport_client):
            client = FabricClient("fabric-test-token", "storage-test-token")
        try:
            executor = FabricPackageExecutor(client)
            items = await executor.deploy(architecture, package, "sandbox")
            evidence = await executor.verify(architecture, package, "sandbox", items)
        finally:
            await client.close()
        self.assertTrue(any("Expectation 0" in result for result in evidence))
        self.assertTrue(any("/operations/create-lake" in url for method, url in requests))
        self.assertTrue(any("action=flush" in url for method, url in requests))
        self.assertFalse(any(method == "DELETE" for method, url in requests))
        self.assertFalse(any(url.rstrip("/") == FABRIC_API + "/workspaces" for method, url in requests))

    async def test_kusto_scalar_shape_value_type_and_partial_failure_block(self):
        cases = [kusto_result("2"), kusto_result(True), kusto_result(None), kusto_result(3), {"error": {"message": "failed"}}]
        for rows in ([], [[2], [2]]):
            result = kusto_result()
            result["Tables"][0]["Rows"] = rows
            cases.append(result)
        extra_column = kusto_result()
        extra_column["Tables"][0]["Columns"].append({"ColumnName": "Extra"})
        extra_column["Tables"][0]["Rows"] = [[2, 2]]
        cases.append(extra_column)
        partial = kusto_result()
        partial["Tables"].append({"TableName": "QueryStatus", "Columns": [{"ColumnName": "Severity"}], "Rows": [[2]]})
        cases.append(partial)
        for result in cases:
            architecture, package = realtime_package()
            client = FakeFabric(architecture, package)
            executor = FabricPackageExecutor(client, "test-kusto-token")
            items = await executor.deploy(architecture, package, "sandbox")
            client.query_results["readings | summarize Total = count()"] = result
            with self.subTest(result=result), self.assertRaises(AuthoringError):
                await executor.verify(architecture, package, "sandbox", items)

    async def test_custom_endpoint_replay_sends_frozen_rows_once_without_inline_fallback(self):
        architecture, package = realtime_package(stream=True)
        client = FakeFabric(architecture, package)
        producer = FakeProducer()
        executor = FabricPackageExecutor(client, "test-kusto-token")
        with patch("azure.eventhub.aio.EventHubProducerClient.from_connection_string", return_value=producer) as factory:
            items = await executor.deploy(architecture, package, "sandbox")
        self.assertEqual(producer.sent, [{"value": 1}, {"value": 2}])
        self.assertEqual(factory.call_args.kwargs, {"eventhub_name": "events", "retry_total": 0})
        self.assertEqual(items["stream"]["replayed_rows"], 2)
        self.assertFalse(any(event[0] == "ingest" for event in client.events))
        self.assertNotIn("SharedAccessKey", json.dumps(items))
        evidence = await executor.verify(architecture, package, "sandbox", items)
        self.assertTrue(any("acknowledged 2 frozen events" in result for result in evidence))

    async def test_replay_connection_or_send_failure_is_not_treated_as_success(self):
        for failure in ("connection", "send"):
            architecture, package = realtime_package(stream=True)
            client = FakeFabric(architecture, package)
            producer = FakeProducer()
            if failure == "connection":
                client.connection_error = FabricError(403, "permission denied")
            else:
                producer.error = EventHubError("SharedAccessKey=must-not-leak")
            with (patch("azure.eventhub.aio.EventHubProducerClient.from_connection_string", return_value=producer),
                  self.assertRaisesRegex(AuthoringError, "fallback") as raised):
                await FabricPackageExecutor(client, "test-kusto-token").deploy(architecture, package, "sandbox")
            self.assertNotIn("must-not-leak", str(raised.exception))
            self.assertFalse(any(event[0] == "ingest" for event in client.events))

    def test_json_scalar_type_matching_distinguishes_boolean_and_number(self):
        for actual, expected in ((None, None), (True, True), ("2", "2"), (2.0, 2)):
            _scalar(actual, expected, "test")
        for actual, expected in ((True, 1), (False, 0), ("2", 2), (2, "2"), ([], None), (float("nan"), 2)):
            with self.subTest(actual=actual, expected=expected), self.assertRaises(AuthoringError):
                _scalar(actual, expected, "test")

    def test_kusto_envelope_rejects_malformed_and_multiple_results(self):
        for body in ({}, {"Tables": []}, {"Tables": [None]}, {"Tables": [{"Columns": ["bad"], "Rows": [[1]]}]},
                     {"Tables": kusto_result()["Tables"] * 2}):
            with self.subTest(body=body), self.assertRaises(AuthoringError):
                _kusto_table(body)

    async def test_readonly_query_retries_transient_service_response_only(self):
        post = AsyncMock(side_effect=[httpx.Response(520), httpx.Response(200, json=kusto_result(20))])
        executor = FabricPackageExecutor(SimpleNamespace(_client=SimpleNamespace(post=post)), "test-kusto-token")
        with patch("app.authoring_fabric.asyncio.sleep", new=AsyncMock()):
            result = await executor._kql({"query_uri": "https://engine.kusto.fabric.microsoft.com", "database_name": "readings"}, "readings | count")
        self.assertEqual(result["Rows"], [[20]])
        self.assertEqual(post.await_count, 2)
        for call in post.await_args_list:
            self.assertTrue(call.kwargs["json"]["properties"]["Options"]["request_readonly_hardline"])

    async def test_readonly_query_does_not_retry_permission_or_bad_query_errors(self):
        for status in (400, 401, 403):
            post = AsyncMock(return_value=httpx.Response(status))
            executor = FabricPackageExecutor(SimpleNamespace(_client=SimpleNamespace(post=post)), "test-kusto-token")
            with self.subTest(status=status), self.assertRaises(AuthoringError):
                await executor._kql({"query_uri": "https://engine.kusto.fabric.microsoft.com", "database_name": "readings"}, "readings | count")
            self.assertEqual(post.await_count, 1)

    def test_kusto_v1_metadata_selects_result_and_preserves_error_checks(self):
        result = kusto_result(20)["Tables"][0]
        result["TableName"] = "Table_0"
        body = {"Tables": [
            result,
            {"TableName": "Table_1", "Columns": [{"ColumnName": "Value"}], "Rows": [["properties"]]},
            {"TableName": "Table_2", "Columns": [{"ColumnName": "Severity"}], "Rows": [[4]]},
            {"TableName": "Table_3", "Columns": [{"ColumnName": name} for name in ["Ordinal", "Kind", "Name", "Id", "PrettyName"]],
             "Rows": [[0, "QueryResult", "PrimaryResult", "result", ""], [1, "QueryProperties", "@ExtendedProperties", "properties", ""], [2, "QueryStatus", "QueryStatus", "status", ""]]},
        ]}
        self.assertEqual(_kusto_table(body)["Rows"], [[20]])
        body["Tables"][2]["Rows"] = [[2]]
        with self.assertRaisesRegex(AuthoringError, "partial query failure"):
            _kusto_table(body)

    async def test_regional_definition_location_uses_canonical_operation_identifier(self):
        operation_id = "141e2577-2837-4fd8-bf16-1052d446ca30"
        client = SimpleNamespace(
            _request=AsyncMock(return_value=httpx.Response(202, headers={
                "Location": f"https://wabi-west-us3-a-primary-redirect.analysis.windows.net/v1/operations/{operation_id}",
                "x-ms-operation-id": operation_id,
            })),
            _poll_lro=AsyncMock(return_value={"status": "Succeeded"}),
        )
        executor = FabricPackageExecutor(client)
        body = {"definition": {"parts": [{"path": "definition.json", "payloadType": "InlineBase64", "payload": base64.b64encode(b'{"value":47}').decode()}]}}
        with patch.object(executor, "_get", new=AsyncMock(return_value=body)) as read:
            self.assertEqual(await executor._definition("workspace", "item", "definition.json"), {"value": 47})
            client._poll_lro.assert_awaited_once_with(f"{FABRIC_API}/operations/{operation_id}")
            read.assert_awaited_once_with(f"{FABRIC_API}/operations/{operation_id}/result")

    async def test_definition_lro_preserves_query_parameters_in_result_url(self):
        location = f"{FABRIC_API}/operations/definition-id?workspaceId=workspace"
        client = SimpleNamespace(
            _request=AsyncMock(return_value=httpx.Response(202, headers={"Location": location})),
            _poll_lro=AsyncMock(return_value={"status": "Succeeded"}),
        )
        executor = FabricPackageExecutor(client)
        body = {"definition": {"parts": [{"path": "definition.json", "payloadType": "InlineBase64", "payload": base64.b64encode(b'{"value":47}').decode()}]}}
        with patch.object(executor, "_get", new=AsyncMock(return_value=body)) as read:
            self.assertEqual(await executor._definition("workspace", "item", "definition.json"), {"value": 47})
            read.assert_awaited_once_with(f"{FABRIC_API}/operations/definition-id/result?workspaceId=workspace")

    async def test_definition_reads_handle_lro_and_live_definition_tampering(self):
        for kind in ("Notebook", "KQLDashboard", "KQLQueryset"):
            architecture, package = lakehouse_package() if kind == "Notebook" else realtime_package()
            client = FakeFabric(architecture, package)
            executor = FabricPackageExecutor(client, "test-kusto-token")
            items = await executor.deploy(architecture, package, "sandbox")
            client.definition_lro = True
            await executor.verify(architecture, package, "sandbox", items)
            self.assertTrue(any(event[0] == "poll" for event in client.events))
            logical_id = next(item.id for item in architecture.items if item.item_type == kind)
            definition = client.definitions[items[logical_id]["id"]]
            content = decode_definition(definition)
            if kind == "Notebook":
                content["cells"][0]["source"] = ["print('changed')\n"]
            elif kind == "KQLDashboard":
                content["tiles"][0]["query"] = "print changed = 2"
            else:
                content["queryset"]["tabs"][0]["content"] = "print changed = 2"
            definition["parts"][0]["payload"] = base64.b64encode(json.dumps(content).encode()).decode()
            with self.subTest(kind=kind), self.assertRaisesRegex(AuthoringError, "live"):
                await executor.verify(architecture, package, "sandbox", items)

    async def test_bad_notebook_metadata_paths_and_late_rti_definitions_cause_no_writes(self):
        mutations = [
            lambda notebook: notebook["metadata"].update(environment={"id": "undeclared"}),
            lambda notebook: notebook["metadata"].update(dependencies={"lakehouse": {"default_lakehouse": "other"}}),
            lambda notebook: notebook["cells"][0]["metadata"].update(tags=["skip"]),
            lambda notebook: notebook["cells"][0].update(source=['spark.read.json("Files/data/missing.jsonl")\n']),
            lambda notebook: notebook["cells"][0].update(source=['spark = None\n']),
            lambda notebook: notebook["cells"][0].update(source=['notebookutils.notebook.exit("done")\n']),
            lambda notebook: notebook["cells"][0].update(cell_type=[]),
            lambda notebook: notebook["cells"][0].update(source=["return 2\n"]),
            lambda notebook: notebook["cells"][0].update(source=["break\n"]),
        ]
        for mutate in mutations:
            architecture, package = lakehouse_package()
            replace_json(package, "notebooks/load.ipynb", mutate)
            client = FakeFabric(architecture, package)
            with self.assertRaises(AuthoringError):
                await FabricPackageExecutor(client).deploy(architecture, package, "sandbox")
            self.assertEqual(client.events, [])

    async def test_malformed_live_topology_and_scalar_mismatches_raise_authoring_errors(self):
        architecture, package = realtime_package(stream=True)
        client = FakeFabric(architecture, package)
        executor = FabricPackageExecutor(client, "test-kusto-token")
        producer = FakeProducer()
        with patch("azure.eventhub.aio.EventHubProducerClient.from_connection_string", return_value=producer):
            items = await executor.deploy(architecture, package, "sandbox")
        original = copy.deepcopy(client.topologies["fabric-stream"])
        for sources in (None, {}, [None], []):
            client.topologies["fabric-stream"] = {**original, "sources": sources}
            with self.subTest(sources=sources), self.assertRaises(AuthoringError):
                await executor.verify(architecture, package, "sandbox", items)
        for field, value in (("visual", []), ("visual", "unknown"), ("query", "readings | nonsense"), ("extra", True)):
            architecture, package = realtime_package()
            replace_json(package, "definitions/dashboard.json", lambda content, field=field, value=value: content["tiles"][0].update({field: value}))
            client = FakeFabric(architecture, package)
            with self.assertRaises(AuthoringError):
                await FabricPackageExecutor(client, "test-kusto-token").deploy(architecture, package, "sandbox")
            self.assertEqual(client.events, [])

    def test_compilation_is_deterministic_and_changes_only_environment_bindings(self):
        architecture, package = lakehouse_package()
        plan = _prepare(architecture, package)
        lakehouse = {"id": "lake-id", "name": "Readings"}
        first = _compile_notebook(plan, "load", "sandbox", lakehouse)
        self.assertEqual(decode_definition(first)["metadata"]["language_info"]["name"], "python")
        self.assertEqual(first, _compile_notebook(plan, "load", "sandbox", lakehouse))
        target = decode_definition(_compile_notebook(plan, "load", "target", {**lakehouse, "id": "target-lake"}))
        sandbox = decode_definition(first)
        self.assertEqual(sandbox["cells"][:-1], target["cells"][:-1])
        sandbox_footer = "".join(sandbox["cells"][-1]["source"]).replace("sandbox", "target").replace("lake-id", "target-lake")
        self.assertEqual(sandbox_footer, "".join(target["cells"][-1]["source"]))


class PackageDefinitionTests(unittest.TestCase):
    def test_kql_iso_datetime_literals_are_supported_in_local_time_filters(self):
        tables = {"readings": {"observed_at", "value"}}
        for query in (
            "readings | where observed_at >= datetime(2026-01-01T00:00:00Z) | count",
            "readings | where observed_at < datetime(2026-01-01T00:15:00.1234567Z) | summarize Total = sum(value)",
            "readings | where observed_at >= datetime(2026-01-01) | count",
            "readings | where observed_at >= datetime(2026-01-01 00:00) | count",
            "readings | where observed_at >= datetime(2026-01-01T00:00:00+01:00) | count",
        ):
            with self.subTest(query=query):
                _query(query, "KQLDatabase", tables)

    def test_datetime_support_does_not_allow_invalid_dates_or_unsafe_queries(self):
        for query in (
            "readings | where observed_at >= datetime(2026-02-30T00:00:00Z) | count",
            "readings | where observed_at >= datetime(2026-01-01T25:00:00Z) | count",
            "readings | where observed_at >= datetime(2026-01-01T00:00:00Z); .drop table readings",
            "readings | where observed_at >= datetime(2026-01-01T00:00:00Z) // comment",
            "readings | union cluster('external').database('private').readings",
        ):
            with self.subTest(query=query), self.assertRaises(AuthoringError):
                _query(query, "KQLDatabase", {"readings": {"observed_at", "value"}})

    def test_query_parser_accepts_only_supported_read_only_shapes(self):
        for query in (
            "readings | count",
            "readings | where value > 0 | summarize Total = count()",
            "readings | summarize Total = sum(value) | project Total",
            "readings | summarize Average = round(avg(value), 2) by value | order by Average desc | render barchart",
            "print Result = 'drop table is just text'",
        ):
            with self.subTest(query=query):
                _query(query, "KQLDatabase", {"readings": {"value"}})
        for query in (
            "SELECT COUNT(*) FROM readings WHERE value >= 1",
            "SELECT CAST(SUM(value) AS DOUBLE) AS Total FROM dbo.readings",
            "SELECT 'drop table is just text'",
        ):
            with self.subTest(query=query):
                _query(query, "Lakehouse", {"readings"})

    def test_query_parser_rejects_incomplete_unsafe_and_unknown_queries(self):
        sql = ("SELECT", "SELECT COUNT( FROM readings", "SELECT nonsense(value) FROM readings",
               "SELECT COUNT(*) FROM other", "SELECT COUNT(*) FROM other.lake.readings", "SELECT 1 garbage",
               "SELECT 1 /* comment */", "SELECT COUNT(*) FROM readings WHERE", "SELECT reflect('java.lang.System', 'getenv', 'KEY')")
        kql = ("readings |", "readings | summarize Total = count(", "readings | where missing > 0",
               "readings | invoke other()", "readings | evaluate python(typeof(*), 'code')",
               "readings | summarize count(*)", "readings | where value = 1", "readings | take nope",
               "readings | nonsense", "readings | where value >", "print result = database('other').readings")
        for kind, queries in (("Lakehouse", sql), ("KQLDatabase", kql)):
            for query in queries:
                with self.subTest(query=query), self.assertRaises(AuthoringError):
                    _query(query, kind, {"readings": {"value"}})

    def test_valid_package_is_pure_and_does_not_execute_generator(self):
        architecture, package = lakehouse_package()
        before = package.model_dump_json()
        self.assertIsNone(validate_package_definition(architecture, package))
        self.assertEqual(package.model_dump_json(), before)

    def test_malformed_duplicate_and_nonfinite_json_block(self):
        for content in ('{', '{"tables":[],"tables":[]}', '{"tables":NaN}', '{"tables":1e999}'):
            with self.subTest(content=content):
                architecture, package = lakehouse_package()
                package.artifacts[1].content = content
                with self.assertRaises(AuthoringError):
                    validate_package_definition(architecture, package)

    def test_bad_data_types_and_extra_fields_block(self):
        for change in (
            lambda value: value.update(extra=True),
            lambda value: value["tables"][0]["rows"][0].update(value=True),
            lambda value: value["tables"][0]["rows"][0].update(other=1),
        ):
            architecture, package = lakehouse_package()
            replace_json(package, "data/generated.json", change)
            with self.assertRaises(AuthoringError):
                validate_package_definition(architecture, package)

    def test_unknown_type_and_wrong_fingerprint_block(self):
        architecture, package = lakehouse_package()
        architecture.items[0] = architecture.items[0].model_copy(update={"item_type": "Warehouse"})
        package.architecture_fingerprint = fingerprint(architecture)
        with self.assertRaisesRegex(AuthoringError, "unsupported item type"):
            validate_package_definition(architecture, package)
        architecture, package = lakehouse_package()
        package.architecture_fingerprint = "a" * 64
        with self.assertRaisesRegex(AuthoringError, "fingerprint"):
            validate_package_definition(architecture, package)

    def test_ambiguous_lakehouse_dependency_blocks(self):
        architecture, package = lakehouse_package()
        architecture.items.append(architecture.items[0].model_copy(update={"id": "other", "name": "Other"}))
        architecture.items[1].depends_on.append("other")
        package.architecture_fingerprint = fingerprint(architecture)
        with self.assertRaisesRegex(AuthoringError, "exactly one Lakehouse"):
            validate_package_definition(architecture, package)

    def test_missing_out_of_range_boolean_and_uncovered_expectations_block(self):
        for expectation in (-1, 1, True):
            architecture, package = lakehouse_package()
            replace_json(package, "validation/checks.json", lambda value, expectation=expectation: value["checks"][0].update(expectation=expectation))
            with self.assertRaises(AuthoringError):
                validate_package_definition(architecture, package)
        architecture, package = lakehouse_package()
        architecture.expected_results.append("Another result")
        package.architecture_fingerprint = fingerprint(architecture)
        with self.assertRaisesRegex(AuthoringError, "cover every"):
            validate_package_definition(architecture, package)
        package.artifacts.pop()
        with self.assertRaisesRegex(AuthoringError, "validation/checks.json"):
            validate_package_definition(architecture, package)

    def test_write_queries_non_scalar_values_and_extra_check_fields_block(self):
        for change in (
            {"query": "DROP TABLE readings"},
            {"query": "SELECT 2; DROP TABLE readings"},
            {"query": "SELECT * FROM external_table('readings')"},
            {"expected_json": "[]"},
            {"expected_json": "NaN"},
            {"expected_json": 2},
            {"item_id": "load"},
            {"unexpected": True},
        ):
            with self.subTest(change=change):
                architecture, package = lakehouse_package()
                replace_json(package, "validation/checks.json", lambda value, change=change: value["checks"][0].update(change))
                with self.assertRaises(AuthoringError):
                    validate_package_definition(architecture, package)


if __name__ == "__main__":
    unittest.main()