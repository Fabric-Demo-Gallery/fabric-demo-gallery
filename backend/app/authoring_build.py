import ast
import asyncio
import json
import math
from collections.abc import Awaitable, Callable
from copy import deepcopy
from datetime import datetime
from typing import Literal, Union
from uuid import uuid4

from pydantic import Field, ValidationError, create_model, field_validator

from app.authoring import (
    AgentCheckpoint,
    AgentProgress,
    Artifact,
    AuthoringError,
    Contract,
    DemoPackage,
    DemoProject,
    KqlVisual,
    ValidationCheck,
    fingerprint,
)
from app.authoring_model import AuthoringModel
from app.authoring_store import ProjectStore

GENERATOR_IMPORTS = frozenset({"json", "random", "datetime", "math", "statistics", "decimal", "itertools", "collections", "csv"})
FORBIDDEN_CALLS = frozenset({"eval", "exec", "compile", "__import__", "open", "input", "breakpoint"})
MAX_SANDBOX_OUTPUT = 3_000_000


class GeneratedArtifacts(Contract):
    artifacts: list[Artifact] = Field(min_length=1, max_length=12)


class PresenterSteps(Contract):
    steps: list[str] = Field(min_length=1, max_length=30)


class OutcomeCheck(Contract):
    expectation: int = Field(ge=0)
    item_id: str = Field(pattern=r"^[a-z][a-z0-9_]{0,47}$")
    query: str = Field(min_length=1, max_length=12000)
    expected_json: str = Field(min_length=1, max_length=1000)


class OutcomeChecks(Contract):
    checks: list[OutcomeCheck] = Field(min_length=1, max_length=60)


class DataColumn(Contract):
    name: str = Field(pattern=r"^[a-zA-Z_][a-zA-Z0-9_]{0,63}$")
    type: Literal["string", "long", "real", "bool", "datetime"]


class DataTableSchema(Contract):
    name: str = Field(pattern=r"^[a-zA-Z_][a-zA-Z0-9_]{0,63}$")
    columns: list[DataColumn] = Field(min_length=1, max_length=50)


class DataTable(DataTableSchema):
    rows: list[dict] = Field(min_length=1, max_length=10000)


class GeneratedData(Contract):
    tables: list[DataTable] = Field(min_length=1, max_length=12)


class DatabaseDefinition(Contract):
    tables: list[DataTableSchema] = Field(min_length=1, max_length=12)


class QueryDefinition(Contract):
    title: str = Field(min_length=1, max_length=200)
    query: str = Field(min_length=1, max_length=12000)


class QuerysetDefinition(Contract):
    queries: list[QueryDefinition] = Field(min_length=1, max_length=30)


class DashboardTile(QueryDefinition):
    visual: KqlVisual


class DashboardDefinition(Contract):
    tiles: list[DashboardTile] = Field(min_length=1, max_length=30)


class StreamDefinition(Contract):
    database_id: str = Field(pattern=r"^[a-z][a-z0-9_]{0,47}$")
    table_name: str = Field(pattern=r"^[a-zA-Z_][a-zA-Z0-9_]{0,63}$")


class PythonCellMetadata(Contract):
    language: Literal["python"]


class MarkdownCellMetadata(Contract):
    language: Literal["markdown"]


class NotebookCodeCell(Contract):
    cell_type: Literal["code"]
    metadata: PythonCellMetadata
    source: list[str] = Field(min_length=1, max_length=1000)
    execution_count: None = None
    outputs: list[Contract] = Field(default_factory=list, max_length=0)


class NotebookMarkdownCell(Contract):
    cell_type: Literal["markdown"]
    metadata: MarkdownCellMetadata
    source: list[str] = Field(min_length=1, max_length=1000)


class NotebookDefinition(Contract):
    nbformat: Literal[4]
    nbformat_minor: Literal[5]
    metadata: Contract
    cells: list[NotebookCodeCell | NotebookMarkdownCell] = Field(min_length=1, max_length=100)


class DefinitionArtifact(Contract):
    content: Contract

    @field_validator("content", mode="before")
    @classmethod
    def parse_content(cls, value):
        return json.loads(value) if isinstance(value, str) else value

    def to_artifact(self) -> Artifact:
        return Artifact.model_validate({**self.model_dump(), "content": self.content.model_dump_json()})


def workload_response_type(items):
    definitions = {"Notebook": NotebookDefinition, "KQLDatabase": DatabaseDefinition, "KQLQueryset": QuerysetDefinition, "KQLDashboard": DashboardDefinition, "Eventstream": StreamDefinition}
    variants = []
    for kind, definition in definitions.items():
        identifiers = tuple(item.id for item in items if item.item_type == kind)
        if identifiers:
            variants.append(create_model(
                kind + "Artifact", __base__=DefinitionArtifact,
                path=(str, deepcopy(Artifact.model_fields["path"])),
                item_id=(Literal[identifiers], ...), kind=(Literal["notebook"] if kind == "Notebook" else Literal["definition"], ...), content=(definition, ...),
            ))
    return create_model("WorkloadDefinitions", __base__=Contract, artifacts=(list[Union[tuple(variants)]], Field(min_length=len(items), max_length=len(items))))


def generated_artifacts(result):
    return [artifact.to_artifact() if isinstance(artifact, DefinitionArtifact) else Artifact.model_validate(artifact.model_dump()) for artifact in result.artifacts]


def check_python(source: str, generator: bool = False) -> None:
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            modules = [name.name.split(".")[0] for name in node.names] if isinstance(node, ast.Import) else [(node.module or "").split(".")[0]]
            allowed = GENERATOR_IMPORTS if generator else GENERATOR_IMPORTS | {"pyspark", "pandas", "numpy"}
            if any(module not in allowed for module in modules):
                raise ValueError("The code imports a module outside the supported allowlist")
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in FORBIDDEN_CALLS:
            raise ValueError("The code contains a prohibited Python operation")
        if isinstance(node, ast.Attribute) and (node.attr.startswith("__") or node.attr.lower() in {"credentials", "gettoken", "getsecret", "system", "popen"}):
            raise ValueError("The code accesses a prohibited capability")
        if generator and isinstance(node, ast.Attribute) and node.attr in {"now", "utcnow", "today"}:
            raise ValueError("Synthetic generators must use a fixed time origin")
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and any(marker in node.value.lower() for marker in ("https://", "http://", "abfss://", "wasbs://", "bearer ", "accountkey=", "client_secret")):
            raise ValueError("Generated code must not contain credentials or external destinations")


def validate_artifacts(project: DemoProject, package: DemoPackage) -> list[ValidationCheck]:
    problems = {name: [] for name in ("architecture", "structure", "syntax", "safety", "packaging")}
    current = project.current
    if not current or not project.approval or package.architecture_fingerprint != current.fingerprint:
        problems["architecture"].append("The package does not match an approved architecture.")
    identifiers = {item.id for item in current.architecture.items} if current else set()
    for artifact in package.artifacts:
        if artifact.item_id and artifact.item_id not in identifiers:
            problems["structure"].append(f"{artifact.path}: unknown architecture item.")
        try:
            if artifact.kind == "python":
                check_python(artifact.content, generator=True)
            elif artifact.kind == "notebook":
                notebook = json.loads(artifact.content)
                if notebook.get("nbformat") != 4 or not notebook.get("cells"):
                    raise ValueError("Expected a nonempty nbformat 4 notebook")
                for cell in notebook["cells"]:
                    expected_language = "markdown" if cell.get("cell_type") == "markdown" else "python"
                    if cell.get("metadata", {}).get("language") != expected_language:
                        raise ValueError("Notebook cells must declare their language")
                    if cell.get("cell_type") == "code":
                        source = cell["source"]
                        check_python("".join(source) if isinstance(source, list) else source)
            elif artifact.kind in {"definition", "data"}:
                json.loads(artifact.content)
            elif artifact.kind == "kql":
                lowered = artifact.content.lower()
                if any(marker in lowered for marker in (".drop", ".delete", ".clear", "externaldata", "cluster(", "http://", "https://")):
                    raise ValueError("KQL contains unsupported external or destructive operations")
        except (SyntaxError, ValueError, KeyError, TypeError, AttributeError) as error:
            category = "syntax" if isinstance(error, (SyntaxError, json.JSONDecodeError)) else "safety"
            problems[category].append(f"{artifact.path}: {str(error)[:250]}")
    generators = [artifact for artifact in package.artifacts if artifact.path == "data/generate.py" and artifact.kind == "python"]
    if len(generators) != 1:
        problems["structure"].append("Exactly one data/generate.py program is required.")
    if current:
        for item in current.architecture.items:
            expected = "notebook" if item.item_type == "Notebook" else "definition"
            if item.item_type not in {"Lakehouse", "Eventhouse"} and not any(artifact.item_id == item.id and artifact.kind == expected for artifact in package.artifacts):
                problems["structure"].append(f"{item.name}: missing {expected} artifact.")
    return [ValidationCheck(name=name, status="failed" if failures else "passed", detail=" ".join(failures)[:2000] if failures else "Package contract checks passed.") for name, failures in problems.items()]


def validate_generated_data(generated: GeneratedData, *, require_non_null_strings: bool = False) -> None:
    names = [table.name.casefold() for table in generated.tables]
    if len(names) != len(set(names)):
        raise ValueError("Table names must be unique")
    for table in generated.tables:
        columns = {column.name for column in table.columns}
        if len({name.casefold() for name in columns}) != len(table.columns):
            raise ValueError(f"{table.name}: column names must be unique, ignoring letter case")
        for row_index, row in enumerate(table.rows, 1):
            missing = sorted(columns - row.keys())
            extra = sorted(row.keys() - columns)
            if missing or extra:
                raise ValueError(f"{table.name} row {row_index}: missing columns {missing}; extra columns {extra}. Every row must include every declared column, using explicit null for inapplicable nullable values.")
            for column in table.columns:
                value = row[column.name]
                if value is None:
                    if require_non_null_strings and column.type == "string":
                        raise ValueError(f"{table.name}.{column.name}: this KQL-backed demo requires non-null text; use an empty string for missing text")
                    continue
                valid = (
                    (column.type == "string" and isinstance(value, str))
                    or (column.type == "long" and type(value) is int and -(2 ** 63) <= value < 2 ** 63)
                    or (column.type == "real" and type(value) in {int, float} and math.isfinite(value))
                    or (column.type == "bool" and type(value) is bool)
                )
                if column.type == "datetime" and isinstance(value, str):
                    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
                    valid = parsed.tzinfo is not None
                if not valid:
                    raise ValueError(f"{table.name}.{column.name} does not match its declared {column.type} type")


def parse_generated_data(output: str | bytes) -> GeneratedData:
    try:
        generated = GeneratedData.model_validate_json(output)
        validate_generated_data(generated)
        return generated
    except ValidationError as error:
        problems = [{"field": ".".join(map(str, entry["loc"])), "error": entry["type"]} for entry in error.errors()[:8]]
        raise AuthoringError(422, "The data generator output does not match its schema: " + json.dumps(problems)) from None
    except ValueError as error:
        raise AuthoringError(422, "Generated data validation failed: " + str(error)[:800]) from None


async def execute_generator(source: str, image: str) -> GeneratedData:
    check_python(source, generator=True)
    name = "fdg-data-check-" + uuid4().hex
    command = [
        "docker", "run", "--rm", "--name", name, "-i", "--network=none", "--read-only",
        "--cap-drop=ALL", "--security-opt=no-new-privileges:true", "--pids-limit=32",
        "--memory=192m", "--cpus=1", "--user=65534:65534", "--env=PYTHONHASHSEED=0",
        image, "python", "-I", "-",
    ]
    try:
        process = await asyncio.create_subprocess_exec(*command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    except (FileNotFoundError, PermissionError):
        raise AuthoringError(503, "The isolated data-validation runtime is unavailable.") from None

    async def read_bounded(stream):
        content = bytearray()
        while chunk := await stream.read(8192):
            content.extend(chunk)
            if len(content) > MAX_SANDBOX_OUTPUT:
                raise AuthoringError(422, "Generated data exceeded the sandbox output limit.")
        return bytes(content)

    try:
        async with asyncio.timeout(45):
            process.stdin.write(source.encode())
            await process.stdin.drain()
            process.stdin.close()
            output, errors = await asyncio.gather(read_bounded(process.stdout), read_bounded(process.stderr))
            return_code = await process.wait()
            if return_code:
                raise AuthoringError(422, "The isolated data generator failed: " + errors.decode(errors="replace")[-1000:])
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
            cleanup = await asyncio.create_subprocess_exec("docker", "rm", "--force", name, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
            await cleanup.wait()
    return parse_generated_data(output)


class PackageBuilder:
    def __init__(
        self, store: ProjectStore, model: AuthoringModel, sandbox_image: str = "",
        *, data_executor: Callable[[str], Awaitable[GeneratedData]] | None = None,
    ):
        self.store = store
        self.model = model
        self.sandbox_image = sandbox_image
        self.data_executor = data_executor

    async def _save_progress(self, project: DemoProject, role: str, status: str, detail: str) -> None:
        def change(saved):
            saved.require_operation(project.operation_id, "prepare")
            saved.progress.append(AgentProgress(role=role, status=status, detail=detail[:1000]))
            saved.progress = saved.progress[-80:]
        await asyncio.to_thread(self.store.update, project.owner, project.id, change)

    async def _generate(self, project: DemoProject, role: str, instructions: str, context: dict, response_type, validate=None):
        current = await asyncio.to_thread(self.store.get, project.owner, project.id)
        current.require_operation(project.operation_id, "prepare")
        if not current.approval or current.approval.fingerprint != current.current.fingerprint:
            raise AuthoringError(409, "The architecture is no longer approved.")
        key = "build:" + role
        digest = fingerprint({"instructions": instructions, "context": context})
        checkpoint = current.checkpoints.get(key)
        if checkpoint and checkpoint.input_fingerprint == digest:
            try:
                result = response_type.model_validate_json(checkpoint.result)
                if validate:
                    validate(result)
                return result
            except (AuthoringError, ValueError, SyntaxError, TypeError, KeyError) as error:
                context = {**context, "repair": str(error)[:1000], "previous_result": checkpoint.result}
        await self._save_progress(project, role, "running", "Preparing artifacts for the approved architecture.")
        for attempt in range(2):
            result = await self.model.complete(role, instructions, context, response_type)
            try:
                if validate:
                    validate(result)
                break
            except (AuthoringError, ValueError, SyntaxError, TypeError, KeyError) as error:
                if attempt:
                    raise AuthoringError(422, f"The {role} artifacts did not pass validation after repair: {str(error)[:800]}") from None
                await self._save_progress(project, role, "running", "Repairing the failed artifact check without changing the approved architecture.")
                context = {**context, "repair": str(error)[:1000], "previous_result": result.model_dump()}
        def completed(saved):
            saved.require_operation(project.operation_id, "prepare")
            saved.checkpoints[key] = AgentCheckpoint(input_fingerprint=digest, result=result.model_dump_json())
            saved.model_calls = self.model.calls
            saved.model_tokens = self.model.tokens_used
        await asyncio.to_thread(self.store.update, project.owner, project.id, completed)
        await self._save_progress(project, role, "completed", "Generated artifacts saved for validation.")
        return result

    async def run(self, project: DemoProject) -> None:
        project.require_revision(project.approval.revision, project.approval.fingerprint)
        architecture = project.current.architecture
        uses_kql = any(item.item_type == "KQLDatabase" for item in architecture.items)
        common = (
            "Implement ONLY the approved architecture. Do not add items or change schemas, semantics, or expected results. "
            "Do not include credentials, external URLs, hardcoded workspace IDs or API calls. Use logical item IDs. "
            "Python generators may import only json, random, datetime, math, statistics, decimal, itertools, collections, csv. "
            "Notebook code may additionally use pyspark, pandas and numpy. Do not use open, exec, eval, network, shell, or credential APIs. "
            "Do not reassign spark, runtime objects, validation builtins, or names prefixed _fdg_. "
            "Use only public DataFrame operations, explicit imports, bracket access for columns and rows, and literal local table names. "
            "Do not access private attributes, Spark context/configuration, file readers in pandas/numpy, wildcard imports, or runtime introspection. "
            "Use direct Column expressions in filter/where, never SQL-string predicates or callable aliases. spark.sql accepts only literal simple read-only SELECT queries. "
        )
        data_instructions = common + (
            "Return exactly one artifact: path data/generate.py, kind python, item_id empty. "
            "The program prints a single JSON object with tables: a list of {name, columns:[{name,type}], rows:[objects]}. "
            "Every row must include ALL declared column keys, even for fields that do not apply to that event type. Use None for inapplicable nullable numeric values; never omit their keys. "
            "Column types are string,long,real,bool,datetime. Use at most 10000 rows per table and 12 tables. "
            "Printed output must satisfy data_output_schema. Use long for integers and real for floating-point values, never int, double, or float as type names. "
            "Datetime values must be timezone-aware ISO strings, not datetime objects; emit no explanatory text before or after the JSON. "
            "Use fixed timestamps, random.Random with a fixed seed, matching foreign keys and deliberate incidents from the approved design. "
            "No filesystem access. No Markdown fences."
        )
        if uses_kql:
            data_instructions += " This KQL-backed demo requires strings in every string column, including empty strings for missing text. Do not emit JSON null for string fields."
        data_context = {"data_design": architecture.data_design, "expected_results": architecture.expected_results, "data_output_schema": GeneratedData.model_json_schema()}

        def validate_generator(result):
            if len(result.artifacts) != 1 or result.artifacts[0].path != "data/generate.py" or result.artifacts[0].kind != "python" or result.artifacts[0].item_id:
                raise ValueError("Return only the data/generate.py Python artifact with empty item_id.")
            check_python(result.artifacts[0].content, generator=True)

        data = await self._generate(project, "data", data_instructions, data_context, GeneratedArtifacts, validate_generator)
        artifacts = list(data.artifacts)
        data_check = ValidationCheck(name="data", status="unavailable", detail="An isolated data-validation runtime must be configured.")
        generated = None
        if self.sandbox_image or self.data_executor:
            execute = self.data_executor or (lambda source: execute_generator(source, self.sandbox_image))
            for attempt in range(2):
                await self._save_progress(project, "validation", "running", "Executing the synthetic data generator twice in network-isolated environments.")
                try:
                    first = await execute(data.artifacts[0].content)
                    second = await execute(data.artifacts[0].content)
                    if first != second:
                        raise AuthoringError(422, "The data generator is not deterministic across identical runs.")
                    validate_generated_data(first, require_non_null_strings=uses_kql)
                    generated = first
                    data_check = ValidationCheck(name="data", status="passed", detail="Two isolated executions produced identical typed data. Fabric results are verified only after you deploy.")
                    break
                except (AuthoringError, TimeoutError, ValueError) as error:
                    data_check = ValidationCheck(name="data", status="failed", detail=str(error)[:2000] or "Isolated data validation timed out.")
                    if attempt or (isinstance(error, AuthoringError) and error.status_code != 422):
                        break
                    data = await self._generate(project, "data", data_instructions, {
                        **data_context, "repair": data_check.detail, "previous_result": data.model_dump(),
                    }, GeneratedArtifacts, validate_generator)
            artifacts = list(data.artifacts)
        if generated is None:
            raise AuthoringError(503 if data_check.status == "unavailable" else 422, data_check.detail)
        data_summary = [{"name": table.name, "staged_path": f"Files/data/{table.name}.jsonl", "columns": [column.model_dump() for column in table.columns], "row_count": len(table.rows), "sample": table.rows[:3]} for table in generated.tables] if generated else []
        for role in ("notebook", "rti", "report", "architect"):
            items = [item for item in architecture.items if item.agent == role and item.item_type not in {"Lakehouse", "Eventhouse"}]
            if not items:
                continue
            allowed = {item.id: item for item in items}
            query_guidance = (
                "Return each RTI artifact content as a structured JSON object matching its schema, not an escaped JSON string. "
                "Do not use let, declare, dashboard parameters, bracketed identifiers or multiple statements. Use supplied table and column names directly. "
                "Time filters use fixed ISO literals such as datetime(2026-01-01T00:00:00Z) or todatetime('2026-01-01T00:00:00Z'), not time-relative functions. "
                "Use scatter for an approved position scatter chart, projecting its two numeric axes first. Do not replace an explicitly requested chart with another visual. "
            ) if any(item.item_type in {"KQLQueryset", "KQLDashboard"} for item in items) else ""
            notebook_guidance = (
                "Use only the exact staged_path values supplied in generated_tables. Do not invent file paths. "
                "The deployment compiler owns all validation receipts. Do not create, read, print or include authoring-validation paths in Python cells; use assertions and scalar output only. "
            ) if role == "notebook" else ""
            artifact_type = create_model(
                "WorkloadArtifact", __base__=Artifact,
                item_id=(Literal[tuple(allowed)], ...),
            )
            output_type = create_model("WorkloadArtifacts", __base__=Contract, artifacts=(list[artifact_type], Field(min_length=len(items), max_length=len(items))))
            if role in {"rti", "notebook"}:
                output_type = workload_response_type(items)

            def validate_specialist(result, allowed=allowed):
                if len(result.artifacts) != len(allowed) or {artifact.item_id for artifact in result.artifacts} != set(allowed):
                    raise ValueError(f"Return exactly one artifact for each of {sorted(allowed)}. Received {[artifact.item_id for artifact in result.artifacts]}.")
                for artifact in generated_artifacts(result):
                    from app.authoring_fabric import _query, _validate_item_definition
                    item = allowed[artifact.item_id]
                    expected_kind = "notebook" if item.item_type == "Notebook" else "definition"
                    if artifact.kind != expected_kind:
                        raise ValueError(f"{item.item_type} requires a {expected_kind} artifact.")
                    definition = json.loads(artifact.content)
                    _validate_item_definition(item, definition, {table["name"]: table for table in data_summary})
                    if item.item_type in {"KQLQueryset", "KQLDashboard"}:
                        field = "queries" if item.item_type == "KQLQueryset" else "tiles"
                        for index, entry in enumerate(definition[field]):
                            try:
                                _query(entry["query"], "KQLDatabase", {table["name"]: {column["name"] for column in table["columns"]} for table in data_summary})
                            except AuthoringError as error:
                                raise AuthoringError(error.status_code, f"{artifact.path}: {field}[{index}].query: {error.detail}") from None

            output = await self._generate(project, role, common + (
                "Return exactly one artifact for EACH supplied item, no omissions or duplicates. Do not return Lakehouse or Eventhouse artifacts; those are created by the executor. "
                "Artifact paths contain only letters, numbers, underscores, hyphens and folders, followed by one extension, such as definitions/database.json. "
                "Notebooks are kind notebook and contain valid nbformat 4 JSON; "
                "Return notebook content as a structured JSON object matching the schema, not as an escaped JSON string. "
                "include nbformat_minor:5, metadata:{}, and cells. Keep notebook dependencies metadata empty; the executor binds the Lakehouse. "
                "every cell has metadata.language set to python or markdown, source arrays, and empty outputs. "
                "Each source line ends with a newline. Code cells have execution_count:null. "
                f"{notebook_guidance}"
                "Notebook data inputs are JSON lines at Files/data/<table>.jsonl in the default Lakehouse; use Spark readers. "
                "Pass the exact generated_tables.staged_path as the first positional argument to spark.read.schema(schema).json(...). "
                "The path must be a quoted string literal in that call, not a variable, f-string, keyword argument or RDD. "
                "Use literal paths, explicit types, and local unqualified table names. Save Delta tables with saveAsTable. "
                "Use assertions to verify the approved expected results. KQLDatabase uses kind definition containing {tables:[{name,columns:[{name,type}]}]}. "
                "KQLQueryset uses kind definition containing {queries:[{title,query}]}. "
                f"KQLDashboard uses kind definition containing {{tiles:[{{title,query,visual}}]}} where visual is table,bar,line,timechart,stat{',scatter' if role == 'rti' else ''}. "
                "Eventstream uses kind definition containing {database_id,table_name}, referencing a logical KQLDatabase item. "
                "Queries must be single-table read-only expressions: no joins, CTEs, UDFs, comments, semicolons or external references. "
                f"{query_guidance}"
                "KQL supports where, project, extend, summarize, order by, take, count; use simple local scalar functions. "
                "KQL visuals are described by the visual field, not a render clause. "
                "A query title is a display label, NOT a table or callable function. Every dashboard tile query must contain full executable KQL against a generated table; never use a queryset title as its query. "
                "Do not include actual runtime IDs. Produce complete code, never TODOs or illustrative snippets."
            ), {"architecture": architecture.model_dump(), "items": [item.model_dump() for item in items], "generated_tables": data_summary}, output_type, validate_specialist)
            artifacts.extend(generated_artifacts(output))
        generated_artifact = Artifact(path="data/generated.json", item_id="", kind="data", content=generated.model_dump_json()) if generated else None

        def validate_outcomes(result):
            if generated_artifact is None:
                return
            from app.authoring_fabric import validate_package_definition
            candidate = DemoPackage(
                architecture_fingerprint=project.current.fingerprint,
                artifacts=[*artifacts, Artifact(path="validation/checks.json", item_id="", kind="definition", content=result.model_dump_json()), generated_artifact],
                presenter_steps=["Package checks"],
            )
            validate_package_definition(architecture, candidate)

        outcomes = await self._generate(project, "reviewer", (
            "Produce independent executable assertions for EVERY approved architecture.expected_results index (zero-based). "
            "Derive expected values from the approved design, not by copying a builder's claimed results. "
            "Each check has expectation, item_id (logical Lakehouse or KQLDatabase), query, expected_json (JSON-encoded scalar). "
            "Use one read-only query returning exactly one row and one column. Lakehouse checks use Spark SQL against a table "
            "written by the final dependent Notebook; KQLDatabase checks use KQL against its declared tables. "
            "Queries must reference real tables and columns and use a simple single-table count, sum, min, max or filter. "
            "No joins, CTEs, UDFs, comments, semicolons, external references, constant-only queries or management statements. "
            "CASE expressions and DISTINCT aggregates are unsupported; apply conditions in WHERE clauses instead. "
            "Do not claim tests have run. Do not weaken or remove an approved expected result."
        ), {"architecture": architecture.model_dump(), "artifacts": [artifact.model_dump() for artifact in artifacts]}, OutcomeChecks, validate_outcomes)
        artifacts.append(Artifact(path="validation/checks.json", item_id="", kind="definition", content=outcomes.model_dump_json()))
        if generated_artifact:
            artifacts.append(generated_artifact)
        presenter = await self._generate(project, "packager", (
            "Write concise presenter steps for the approved demo and its generated artifacts. "
            "Clearly identify synthetic data. Describe expected results without claiming execution already succeeded."
        ), {"architecture": architecture.model_dump(), "artifact_paths": [artifact.path for artifact in artifacts]}, PresenterSteps)
        package = DemoPackage(architecture_fingerprint=project.current.fingerprint, artifacts=artifacts, presenter_steps=presenter.steps)
        checks = validate_artifacts(project, package)
        if data_check.status == "passed" and all(check.status == "passed" for check in checks):
            from app.authoring_fabric import validate_package_definition
            try:
                validate_package_definition(architecture, package)
            except AuthoringError as error:
                checks = [ValidationCheck(name="structure", status="failed", detail=error.detail[:2000]) if check.name == "structure" else check for check in checks]
        checks.append(data_check)
        await self._save_progress(project, "validation", "completed", "Preparation checks recorded. Unavailable or failed checks block deployment.")
        await asyncio.to_thread(self.store.update, project.owner, project.id, lambda saved: saved.publish_build(project.operation_id, package, checks))
