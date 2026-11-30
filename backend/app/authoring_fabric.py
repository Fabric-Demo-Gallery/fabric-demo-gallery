import ast
import asyncio
import base64
import binascii
import copy
import csv
import io
import json
import math
import re
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from graphlib import TopologicalSorter
from pathlib import Path
from typing import get_args
from urllib.parse import urlsplit, urlunsplit
from uuid import NAMESPACE_URL, UUID, uuid5

import httpx

from app.authoring import (
    Architecture,
    AuthoringError,
    DemoPackage,
    KqlVisual,
    fingerprint,
    sanitize_authoring,
)
from app.fabric_client import FABRIC_API, ONELAKE_API, FabricClient, FabricError

__all__ = ["FabricPackageExecutor", "validate_package_definition"]


_SUPPORTED = frozenset({"Lakehouse", "Notebook", "Eventhouse", "KQLDatabase", "KQLQueryset", "KQLDashboard", "Eventstream"})
_PARENTS = {"Notebook": "Lakehouse", "KQLDatabase": "Eventhouse", "KQLQueryset": "KQLDatabase", "KQLDashboard": "KQLDatabase", "Eventstream": "KQLDatabase"}
_VISUALS = frozenset(get_args(KqlVisual))
_WAIT_ATTEMPTS = 60
_WAIT_SECONDS = 2
_KQL_DATETIME = re.compile(r"datetime\(\s*(?P<value>\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d{1,7})?)?(?:Z|[+-]\d{2}:\d{2})?)?)\s*\)")
_TOKEN = re.compile(r"\s+|(?P<string>'(?:''|[^'\\])*'|\"(?:\"\"|[^\"\\])*\")|(?P<duration>\d+(?:ms|us|ns|s|m|h|d)\b)|(?P<number>(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)|(?P<name>[A-Za-z_][A-Za-z0-9_]*)|(?P<quoted>`[A-Za-z_][A-Za-z0-9_]*`)|(?P<symbol>==|!=|<>|<=|>=|[(),.+*/%<>=|!-])")
_AGGREGATES = {"count", "countif", "count_if", "sum", "sumif", "avg", "min", "max", "dcount", "stdev", "variance", "percentile"}
_FUNCTIONS = {
    "count": (0, 1), "countif": (1, 1), "count_if": (1, 1), "sum": (1, 1), "sumif": (2, 2),
    "avg": (1, 1), "min": (1, 1), "max": (1, 1), "dcount": (1, 2), "stdev": (1, 1),
    "variance": (1, 1), "percentile": (2, 2), "abs": (1, 1), "round": (1, 2),
    "coalesce": (1, 20), "iff": (3, 3), "iif": (3, 3), "bin": (2, 2),
    "tolong": (1, 1), "toint": (1, 1), "toreal": (1, 1), "todouble": (1, 1),
    "tostring": (1, 1), "tobool": (1, 1), "todatetime": (1, 1), "datetime": (1, 1),
    "long": (1, 1), "real": (1, 1), "bool": (1, 1), "isnull": (1, 1), "isnotnull": (1, 1),
    "isempty": (1, 1), "isnotempty": (1, 1), "strlen": (1, 1), "tolower": (1, 1),
    "toupper": (1, 1), "strcat": (1, 20), "length": (1, 1), "lower": (1, 1), "upper": (1, 1),
}
_SQL_FUNCTIONS = {"count", "count_if", "sum", "avg", "min", "max", "abs", "round", "coalesce", "length", "lower", "upper", "isnull"}
_PRECEDENCE = {"or": 1, "and": 2, "=": 3, "==": 3, "!=": 3, "<>": 3, "<": 3, ">": 3, "<=": 3, ">=": 3,
               "in": 3, "is": 3, "has": 3, "contains": 3, "startswith": 3, "endswith": 3, "like": 3,
               "+": 4, "-": 4, "*": 5, "/": 5, "%": 5}


def _fail(detail):
    raise AuthoringError(422, detail)


def _json(content, label):
    def pairs(entries):
        result = {}
        for name, value in entries:
            if name in result:
                raise ValueError(f"Duplicate field {name}")
            result[name] = value
        return result

    def constant(value):
        raise ValueError(f"Non-JSON number {value}")

    try:
        result = json.loads(content, object_pairs_hook=pairs, parse_constant=constant)
        json.dumps(result, allow_nan=False)
        return result
    except (ValueError, TypeError, RecursionError):
        _fail(f"{label}: invalid JSON, duplicate fields, or non-finite numbers.")


def _fields(value, required, label, optional=frozenset()):
    if not isinstance(value, dict) or not required <= value.keys() or value.keys() - required - optional:
        _fail(f"{label}: expected fields {', '.join(sorted(required))}; unsupported or missing fields.")


def _text(value, label):
    if not isinstance(value, str) or not value.strip():
        _fail(f"{label}: a nonempty string is required.")


def _ancestors(items, logical_id):
    result = set()
    pending = list(items[logical_id].depends_on)
    while pending:
        dependency = pending.pop()
        if dependency not in result:
            result.add(dependency)
            pending.extend(items[dependency].depends_on)
    return result


def _parent(items, logical_id, item_type):
    candidates = {identifier for identifier in items[logical_id].depends_on if items[identifier].item_type == item_type}
    if not candidates:
        candidates = {identifier for identifier in _ancestors(items, logical_id) if items[identifier].item_type == item_type}
    if len(candidates) != 1:
        _fail(f"{logical_id}: dependencies must identify exactly one {item_type}; found {len(candidates)}.")
    return next(iter(candidates))


class _Query:
    def __init__(self, source, kind, tables, *, scalar=True):
        self.scalar = scalar
        _text(source, "Query")
        if len(source) > 12000:
            _fail("Query exceeds the supported length.")
        self.tokens = []
        offset = 0
        while offset < len(source):
            if source.startswith(("--", "//", "/*", "*/"), offset):
                _fail("Query comments are unsupported.")
            literal = _KQL_DATETIME.match(source, offset) if kind == "KQLDatabase" else None
            if literal:
                try:
                    datetime.fromisoformat(literal.group("value").replace("Z", "+00:00"))
                except ValueError:
                    _fail("Query datetime literal must contain a valid ISO date and time.")
                self.tokens.append(("datetime", literal.group()))
                offset = literal.end()
                continue
            match = _TOKEN.match(source, offset)
            if not match:
                _fail(f"Query contains unsupported syntax at character {offset + 1}: {source[offset]!r}. Use one local read-only query without comments, declarations, parameters or semicolons.")
            if match.lastgroup:
                self.tokens.append((match.lastgroup, match.group().strip()))
            offset = match.end()
        if len(self.tokens) > 2000:
            _fail("Query exceeds the supported complexity.")
        self.position = 0
        self.sql = kind == "Lakehouse"
        self.tables = tables
        self.columns = None if self.sql else set()
        self.references = set()

    def peek(self):
        return self.tokens[self.position][1].casefold() if self.position < len(self.tokens) else ""

    def accept(self, value):
        if self.peek() == value:
            self.position += 1
            return True
        return False

    def expect(self, value):
        if not self.accept(value):
            _fail(f"Query: expected {value!r}; invalid or unsupported syntax.")

    def identifier(self):
        if self.position >= len(self.tokens) or self.tokens[self.position][0] not in {"name", "quoted"}:
            _fail("Query: expected a local identifier.")
        result = self.tokens[self.position][1].strip("`")
        self.position += 1
        return result

    def expression(self, aggregates=False, minimum=0):
        if self.position >= len(self.tokens):
            _fail("Query: missing expression.")
        aggregate = False
        if self.peek() in {"+", "-", "not"}:
            self.position += 1
            aggregate = self.expression(aggregates, 6)
        elif self.accept("("):
            aggregate = self.expression(aggregates)
            self.expect(")")
        else:
            kind, value = self.tokens[self.position]
            if kind in {"string", "number"} or (kind in {"duration", "datetime"} and not self.sql) or value.casefold() in {"true", "false", "null"}:
                self.position += 1
            else:
                name = self.identifier()
                function = name.casefold()
                if self.accept("("):
                    if self.sql and function == "cast":
                        aggregate = self.expression(aggregates)
                        self.expect("as")
                        if self.identifier().casefold() not in {"string", "bigint", "int", "double", "float", "boolean"}:
                            _fail("Query: unsupported CAST type.")
                        self.expect(")")
                    else:
                        if function not in _FUNCTIONS or (self.sql and function not in _SQL_FUNCTIONS):
                            _fail(f"Query: unsupported function {name}.")
                        aggregate = function in _AGGREGATES
                        if aggregate and not aggregates:
                            _fail("Query: aggregate function is not valid in this expression.")
                        arguments = 0
                        if not self.accept(")"):
                            while True:
                                if self.accept("*"):
                                    if function != "count" or not self.sql:
                                        _fail("Query: wildcard is supported only in SQL COUNT(*).")
                                else:
                                    aggregate = self.expression(aggregates and function not in _AGGREGATES) or aggregate
                                arguments += 1
                                if not self.accept(","):
                                    break
                            self.expect(")")
                        low, high = _FUNCTIONS[function]
                        if function == "count":
                            low = high = 1 if self.sql else 0
                        if not low <= arguments <= high:
                            _fail(f"Query: invalid arguments for {name}.")
                else:
                    if self.accept("."):
                        _fail("Query: qualified columns and external references are unsupported.")
                    if self.columns is not None and name not in self.columns:
                        _fail(f"Query: unknown column {name}.")
                    self.references.add(name)
        while self.peek() in _PRECEDENCE and _PRECEDENCE[self.peek()] >= minimum:
            operator = self.peek()
            if (not self.sql and operator in {"=", "is", "like", "<>"}) or (self.sql and operator in {"has", "contains", "startswith", "endswith"}):
                _fail(f"Query: operator {operator} is unsupported in this language.")
            self.position += 1
            if operator == "is":
                self.accept("not")
                self.expect("null")
            elif operator == "in":
                self.expect("(")
                self.expression(False)
                while self.accept(","):
                    self.expression(False)
                self.expect(")")
            else:
                aggregate = self.expression(aggregates, _PRECEDENCE[operator] + 1) or aggregate
        return aggregate

    def projections(self, aggregates=False):
        names = set()
        while True:
            alias = None
            start = self.position
            if not self.sql and self.position + 1 < len(self.tokens) and self.tokens[self.position + 1][1] == "=":
                alias = self.identifier()
                self.expect("=")
                start = self.position
            has_aggregate = self.expression(aggregates)
            if aggregates and not self.sql and not has_aggregate:
                _fail("Query: summarize expressions must use supported aggregates.")
            if self.sql and self.accept("as"):
                alias = self.identifier()
            expression = self.tokens[start:self.position]
            if alias is None:
                if len(expression) == 1 and expression[0][0] in {"name", "quoted"}:
                    alias = expression[0][1].strip("`")
                elif expression[0][1].casefold() == "count":
                    alias = "count_"
                else:
                    alias = f"expression_{start}"
            if alias in names:
                _fail("Query: duplicate output names.")
            names.add(alias)
            if not self.accept(","):
                return names

    def parse(self):
        if self.sql:
            self.expect("select")
            projected = self.projections(True)
            if self.scalar and len(projected) != 1:
                _fail("Lakehouse checks must select exactly one value.")
            if self.accept("from"):
                table = self.identifier()
                if self.accept("."):
                    table += "." + self.identifier()
                if self.accept("."):
                    _fail("Lakehouse queries cannot reference another lakehouse or workspace.")
                if table not in self.tables and table.removeprefix("dbo.") not in self.tables:
                    _fail(f"Query: undeclared Lakehouse table {table}.")
                if self.accept("where"):
                    self.expression(False)
                if isinstance(self.tables, dict):
                    columns = self.tables.get(table, self.tables.get(table.removeprefix("dbo.")))
                    if columns is not None and self.references - set(columns):
                        _fail("Query: unknown column in a declared Lakehouse input table.")
            elif self.references:
                _fail("Query: column references require a FROM table.")
        else:
            if self.accept("print"):
                self.columns = self.projections()
            else:
                table = self.identifier()
                if table not in self.tables:
                    _fail(f"Query: undeclared KQL table {table}.")
                self.columns = set(self.tables[table])
            while self.accept("|"):
                operator = self.identifier().casefold()
                if operator == "where":
                    self.expression()
                elif operator in {"project", "extend", "distinct"}:
                    names = self.projections()
                    self.columns = self.columns | names if operator == "extend" else names
                elif operator == "summarize":
                    names = set() if self.peek() == "by" else self.projections(True)
                    if self.accept("by"):
                        names |= self.projections()
                    self.columns = names
                elif operator == "count":
                    self.columns = {"Count"}
                elif operator in {"take", "limit", "top"}:
                    if self.position >= len(self.tokens) or not self.tokens[self.position][1].isdigit():
                        _fail("Query: row limit must be a nonnegative integer.")
                    self.position += 1
                    if operator == "top":
                        self.expect("by")
                        self.expression()
                        if self.peek() in {"asc", "desc"}:
                            self.position += 1
                elif operator in {"sort", "order"}:
                    self.expect("by")
                    while True:
                        self.expression()
                        if self.peek() in {"asc", "desc"}:
                            self.position += 1
                        if not self.accept(","):
                            break
                elif operator == "render":
                    if self.identifier().casefold() not in {"table", "barchart", "columnchart", "linechart", "timechart", "piechart"}:
                        _fail("Query: unsupported render visualization.")
                    if self.position != len(self.tokens):
                        _fail("Query: render must be the final operation.")
                else:
                    _fail(f"Query: unsupported KQL operator {operator}.")
        if self.position != len(self.tokens):
            _fail("Query: invalid or unsupported trailing syntax; only local, single-table read-only queries are supported.")


def _query(query, kind, tables, *, scalar=True):
    try:
        _Query(query, kind, tables, scalar=scalar).parse()
    except RecursionError:
        _fail("Query exceeds the supported expression depth.")


def _lakehouse_tables(items, definitions, parents, target, generated):
    tables = {table["name"]: {column["name"] for column in table["columns"]} for table in generated["tables"]}
    for item in items.values():
        if item.item_type != "Notebook" or parents[item.id] != target:
            continue
        for cell in definitions[item.id]["cells"]:
            if cell["cell_type"] != "code":
                continue
            source = cell["source"] if isinstance(cell["source"], str) else "".join(cell["source"])
            for node in ast.walk(ast.parse(source)):
                if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute) or not node.args or not isinstance(node.args[0], ast.Constant) or not isinstance(node.args[0].value, str):
                    continue
                if node.func.attr in {"saveAsTable", "createOrReplaceTempView"}:
                    tables.setdefault(node.args[0].value, None)
                elif node.func.attr == "sql":
                    match = re.match(r"\s*CREATE\s+(?:OR\s+REPLACE\s+)?(?:TABLE|VIEW)\s+(?:IF\s+NOT\s+EXISTS\s+)?([A-Za-z_][A-Za-z0-9_.]*)\b", node.args[0].value, re.IGNORECASE)
                    if match:
                        tables.setdefault(match[1], None)
    return tables


def _notebook_surface(sources, table_names):
    modules = {
        "json": {"dumps", "loads"},
        "math": {"abs", "ceil", "floor", "sqrt", "isfinite", "isclose", "pi", "e"},
        "datetime": {"date", "datetime", "timedelta", "timezone"},
        "random": {"Random", "seed", "random", "choice", "choices", "randint", "randrange", "uniform", "gauss"},
        "statistics": {"mean", "median", "stdev", "pstdev", "variance", "pvariance"},
        "decimal": {"Decimal"}, "itertools": {"chain", "product", "repeat", "islice"},
        "collections": {"Counter", "defaultdict", "deque"}, "csv": {"reader", "writer", "DictReader", "DictWriter"},
        "numpy": {"array", "asarray", "where", "mean", "median", "std", "sum", "min", "max", "nan", "int64", "float64"},
        "pandas": {"DataFrame", "Series", "concat", "to_datetime", "to_numeric", "Timestamp"},
        "pyspark.sql": {"functions", "types", "Row"},
        "pyspark.sql.functions": {"col", "lit", "when", "count", "sum", "avg", "min", "max", "round", "abs", "coalesce", "to_timestamp", "to_date", "date_format", "datediff", "year", "month", "dayofmonth", "hour", "upper", "lower", "length", "trim", "concat", "concat_ws", "regexp_replace", "regexp_extract", "isnan", "countDistinct", "count_if", "first", "last", "broadcast"},
        "pyspark.sql.types": {"StructType", "StructField", "StringType", "LongType", "IntegerType", "DoubleType", "FloatType", "BooleanType", "TimestampType", "DateType", "DecimalType"},
    }
    properties = {"read", "write", "columns", "schema", "dtypes", "shape", "empty", "na", "dt", "iloc", "loc", "values", "utc", "functions", "types", "pi", "e", "nan", "date", "datetime", "timedelta", "timezone"}
    methods = {
        "json", "table", "sql", "createDataFrame", "range", "select", "filter", "where", "withColumn", "withColumnRenamed",
        "drop", "dropDuplicates", "distinct", "groupBy", "groupby", "agg", "orderBy", "sort", "limit", "count", "collect", "first",
        "show", "printSchema", "format", "mode", "option", "saveAsTable", "createOrReplaceTempView", "alias", "cast", "otherwise",
        "isNull", "isNotNull", "isin", "between", "asc", "desc", "fill", "fillna", "dropna", "join", "union", "unionByName",
        "toPandas", "to_dict", "tolist", "astype", "reset_index", "sort_values", "rename", "copy", "items", "keys", "get",
        "append", "extend", "update", "pop", "add", "split", "strip", "replace", "lower", "upper", "startswith", "endswith",
        "isoformat", "fromisoformat", "strptime", "strftime", "total_seconds", "now", "date", "mean", "median", "sum", "min", "max",
    } | set().union(*modules.values())
    tree = ast.parse("\n".join(sources))
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    functions = {"abs", "all", "any", "bool", "dict", "enumerate", "float", "int", "len", "list", "max", "min", "print", "range", "repr", "round", "set", "sorted", "str", "sum", "tuple", "zip", "isinstance", "display"}
    symbols = set(functions) | {"spark", "AssertionError", "ValueError"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name not in modules or ("." in alias.name and not alias.asname):
                    _fail("Notebook imports must use an approved public module; dotted imports require an explicit alias.")
                symbols.add(alias.asname or alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level or node.module not in modules or any(alias.name not in modules[node.module] for alias in node.names):
                _fail("Notebook imports must use explicitly supported public symbols; wildcard and internal imports are unsupported.")
            functions.update(alias.asname or alias.name for alias in node.names)
            symbols.update(alias.asname or alias.name for alias in node.names)
        elif isinstance(node, (ast.ClassDef, ast.Global, ast.Nonlocal)):
            _fail("Notebook classes and global runtime mutation are unsupported.")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            functions.add(node.name)
            symbols.add(node.name)
        elif isinstance(node, ast.arg):
            symbols.add(node.arg)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            symbols.add(node.id)
    local_tables = set(table_names)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in {"saveAsTable", "createOrReplaceTempView", "table"}:
            if not node.args or not isinstance(node.args[0], ast.Constant) or not isinstance(node.args[0].value, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", node.args[0].value):
                _fail("Notebook table references must be literal, unqualified local names.")
            local_tables.add(node.args[0].value)
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id not in symbols:
            _fail(f"Notebook access to ambient runtime name {node.id!r} is unsupported.")
        if isinstance(node, ast.Attribute):
            if node.attr.startswith("_") or node.attr not in methods | properties:
                _fail(f"Notebook attribute {node.attr!r} is outside the supported public data API.")
            parent = parents.get(node)
            if node.attr not in properties and not (isinstance(parent, ast.Call) and parent.func is node):
                _fail("Notebook method references cannot be passed or aliased; call supported methods directly.")
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Name):
            if node.func.id not in functions:
                _fail(f"Notebook callable {node.func.id!r} is unsupported.")
            continue
        if not isinstance(node.func, ast.Attribute):
            _fail("Dynamic notebook call targets are unsupported.")
        method = node.func.attr
        if method == "sql":
            if len(node.args) != 1 or node.keywords or not isinstance(node.args[0], ast.Constant) or not isinstance(node.args[0].value, str):
                _fail("Notebook SQL must be one literal supported read-only query.")
            query = node.args[0].value
            names = {match.group() for match in re.finditer(r"[A-Za-z_][A-Za-z0-9_]*", query)}
            _query(query, "Lakehouse", {name: names for name in local_tables}, scalar=False)
        elif method == "json":
            if not node.args or not isinstance(node.args[0], ast.Constant) or node.args[0].value not in {f"Files/data/{name}.jsonl" for name in table_names}:
                _fail("Notebook JSON access must use a literal approved staged data path.")
        elif method == "format":
            if len(node.args) != 1 or node.keywords or not isinstance(node.args[0], ast.Constant) or node.args[0].value not in {"delta", "json"}:
                _fail("Notebook storage formats are limited to literal delta or json.")
        elif method == "option":
            if len(node.args) != 2 or node.keywords or not all(isinstance(argument, ast.Constant) and isinstance(argument.value, str) for argument in node.args) or node.args[0].value not in {"multiLine", "mode", "inferSchema", "header", "dateFormat", "timestampFormat", "mergeSchema", "overwriteSchema"}:
                _fail("Notebook options must be supported literal data-format options, never paths or connections.")
        elif method in {"filter", "where"} and any(isinstance(argument, (ast.Constant, ast.Name, ast.JoinedStr)) for argument in node.args):
            _fail("Notebook predicates must be explicit Column expressions, not SQL strings or indirect variables.")


def _notebook(definition, logical_id, table_names):
    from app.authoring_build import check_python

    _fields(definition, {"nbformat", "nbformat_minor", "metadata", "cells"}, logical_id)
    if type(definition["nbformat"]) is not int or definition["nbformat"] != 4 or type(definition["nbformat_minor"]) is not int or definition["nbformat_minor"] < 0:
        _fail(f"{logical_id}: expected nbformat 4.")
    if not isinstance(definition["metadata"], dict) or not isinstance(definition["cells"], list) or not definition["cells"]:
        _fail(f"{logical_id}: notebook metadata and nonempty cells are required.")
    metadata = definition["metadata"]
    _fields(metadata, set(), logical_id + " metadata", {"kernelspec", "language_info", "kernel_info", "dependencies"})
    if metadata.get("dependencies", {}) != {}:
        _fail(f"{logical_id}: notebook bindings must come from architecture dependencies, not authored metadata.")
    for name, allowed in (("kernelspec", {"name", "display_name", "language"}), ("language_info", {"name", "version", "mimetype", "file_extension", "pygments_lexer", "codemirror_mode", "nbconvert_exporter"}), ("kernel_info", {"name"})):
        if name in metadata:
            _fields(metadata[name], {"name"}, logical_id + " " + name, allowed - {"name"})
            _text(metadata[name]["name"], logical_id + " kernel name")
            if metadata[name]["name"] not in {"python", "python3", "synapse_pyspark"}:
                _fail(f"{logical_id}: only the PySpark notebook kernel is supported.")
    cell_ids = set()
    code_cells = 0
    sources = []
    for cell in definition["cells"]:
        _fields(cell, {"cell_type", "metadata", "source"}, logical_id, {"id", "outputs", "execution_count"})
        _text(cell["cell_type"], logical_id + " cell_type")
        language = {"markdown": "markdown", "code": "python"}.get(cell["cell_type"])
        if not language or not isinstance(cell["metadata"], dict) or cell["metadata"].get("language") != language:
            _fail(f"{logical_id}: each cell must declare its supported language.")
        _fields(cell["metadata"], {"language"}, logical_id + " cell metadata", {"id", "tags"})
        if cell["metadata"].get("tags", []) not in ([], ["parameters"]):
            _fail(f"{logical_id}: unsupported notebook execution tags.")
        for identifier in (cell.get("id"), cell["metadata"].get("id")):
            if identifier is not None and (not isinstance(identifier, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", identifier)):
                _fail(f"{logical_id}: invalid notebook cell identifier.")
        identifier = cell.get("id") or cell["metadata"].get("id")
        if identifier and identifier in cell_ids:
            _fail(f"{logical_id}: duplicate notebook cell identifier.")
        cell_ids.add(identifier)
        source = cell["source"]
        if isinstance(source, list) and all(isinstance(line, str) for line in source):
            source = "".join(source)
        if not isinstance(source, str) or cell.get("outputs", []) != [] or cell.get("execution_count") is not None:
            _fail(f"{logical_id}: invalid cell source or persisted execution output.")
        if language == "python":
            code_cells += 1
            sources.append(source)
            try:
                check_python(source)
                tree = ast.parse(source)
                compile(source, f"{logical_id}.ipynb", "exec")
            except (ValueError, SyntaxError):
                _fail(f"{logical_id}: unsupported or invalid notebook Python.")
            for node in ast.walk(tree):
                declared_name = node.name if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) else node.asname if isinstance(node, ast.alias) else None
                if declared_name and (declared_name.startswith("_fdg_") or declared_name in {"spark", "len", "type", "str", "repr", "int", "float", "AssertionError"}):
                    _fail(f"{logical_id}: declarations cannot replace validation builtins or internals.")
                if isinstance(node, ast.Name) and (node.id.startswith("_fdg_") or node.id in {"__builtins__", "getattr", "setattr", "delattr", "globals", "locals", "vars", "get_ipython", "notebookutils", "mssparkutils", "exit", "quit", "SystemExit"}):
                    _fail(f"{logical_id}: notebook code cannot access execution or validation internals.")
                if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)) and node.id in {"spark", "len", "type", "str", "repr", "int", "float", "AssertionError"}:
                    _fail(f"{logical_id}: notebook code cannot replace validation builtins or the Spark session.")
                if isinstance(node, ast.Attribute) and isinstance(node.ctx, (ast.Store, ast.Del)):
                    _fail(f"{logical_id}: mutation of runtime object attributes is unsupported.")
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "sql"
                        and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)
                        and re.match(r"\s*(USE|SET|ADD|CALL|GRANT|REVOKE|DROP|TRUNCATE|DELETE)\b", node.args[0].value, re.IGNORECASE)):
                    _fail(f"{logical_id}: notebook SQL cannot switch context or manage existing resources.")
                if isinstance(node, ast.JoinedStr) and any(isinstance(value, ast.Constant) and isinstance(value.value, str) and "Files/" in value.value for value in node.values):
                    _fail(f"{logical_id}: use literal declared input paths so they can be validated before deployment.")
                if (isinstance(node, ast.Constant) and isinstance(node.value, str)
                        and (node.value.startswith("Files/") or "authoring-validation" in node.value)
                        and node.value not in {f"Files/data/{name}.jsonl" for name in table_names}):
                    allowed_paths = ", ".join(sorted(f"Files/data/{name}.jsonl" for name in table_names))
                    _fail(f"{logical_id}: notebook input path {node.value[:160]!r} does not match a generated JSONL table. Allowed inputs: {allowed_paths}. Validation receipt paths belong to the deployment compiler and must not appear in authored Python.")
    if not code_cells:
        _fail(f"{logical_id}: a notebook must contain executable Python cells.")
    _notebook_surface(sources, table_names)


@dataclass
class _Plan:
    architecture: Architecture
    package: DemoPackage
    generated: dict
    definitions: dict
    parents: dict
    order: tuple
    checks: list
    validators: dict


def _validate_item_definition(item, definition, tables):
    if item.item_type == "Notebook":
        _notebook(definition, item.id, tables)
    elif item.item_type == "KQLDatabase":
        _fields(definition, {"tables"}, item.id)
        if not isinstance(definition["tables"], list) or not definition["tables"]:
            _fail(f"{item.id}: a nonempty table schema is required.")
        seen = set()
        for table in definition["tables"]:
            _fields(table, {"name", "columns"}, item.id)
            name = table["name"]
            if not isinstance(name, str) or name not in tables or name in seen or table["columns"] != tables[name]["columns"]:
                _fail(f"{item.id}: table schema does not match generated data exactly.")
            seen.add(name)
    elif item.item_type == "Eventstream":
        _fields(definition, {"database_id", "table_name"}, item.id)
    else:
        collection = "queries" if item.item_type == "KQLQueryset" else "tiles"
        _fields(definition, {collection}, item.id)
        if not isinstance(definition[collection], list) or not definition[collection]:
            _fail(f"{item.id}: {collection} must be nonempty.")
        for entry in definition[collection]:
            _fields(entry, {"title", "query"} | ({"visual"} if collection == "tiles" else set()), item.id)
            _text(entry["title"], item.id)
            if collection == "tiles" and (not isinstance(entry["visual"], str) or entry["visual"] not in _VISUALS):
                _fail(f"{item.id}: unsupported dashboard visual. Use one of: {', '.join(sorted(_VISUALS))}.")


def _prepare(architecture, package):
    from app.authoring_build import GeneratedData, validate_generated_data

    try:
        architecture = Architecture.model_validate(architecture.model_dump())
        package = DemoPackage.model_validate(package.model_dump())
    except (ValueError, AttributeError):
        _fail("The architecture or package contract is invalid.")
    if package.architecture_fingerprint != fingerprint(architecture):
        _fail("The package fingerprint does not match the architecture.")
    if architecture.blockers:
        _fail("Resolve architecture blockers before Fabric deployment.")
    items = {item.id: item for item in architecture.items}
    for item in items.values():
        if item.item_type not in _SUPPORTED:
            _fail(f"{item.id}: unsupported item type {item.item_type}.")
        if item.item_type == "Lakehouse" and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", item.name):
            _fail(f"{item.id}: Lakehouse names must use letters, digits, and underscores for Spark binding.")
    parents = {item.id: _parent(items, item.id, _PARENTS[item.item_type]) for item in items.values() if item.item_type in _PARENTS}
    special = {"data/generate.py": "python", "data/generated.json": "data", "validation/checks.json": "definition"}
    artifacts = {artifact.path: artifact for artifact in package.artifacts}
    for path, kind in special.items():
        artifact = artifacts.get(path)
        if not artifact or artifact.kind != kind or artifact.item_id:
            _fail(f"{path}: exactly one {kind} artifact with an empty item_id is required.")
    generated = _json(artifacts["data/generated.json"].content, "data/generated.json")
    try:
        data = GeneratedData.model_validate(generated)
        validate_generated_data(data)
    except (ValueError, OverflowError):
        _fail("data/generated.json: rows must match unique declared tables, columns, and types.")
    tables = {table["name"]: table for table in generated["tables"]}
    definitions = {}
    for artifact in package.artifacts:
        if artifact.path in special:
            continue
        item = items.get(artifact.item_id)
        if not item or artifact.item_id in definitions:
            _fail(f"{artifact.path}: unknown item or duplicate item definition.")
        expected_kind = "notebook" if item.item_type == "Notebook" else "definition"
        if artifact.kind != expected_kind:
            _fail(f"{artifact.path}: {item.item_type} requires a {expected_kind} artifact.")
        definitions[item.id] = _json(artifact.content, artifact.path)
    for item in items.values():
        if item.item_type in {"Lakehouse", "Eventhouse"}:
            if definitions.get(item.id, {}) != {}:
                _fail(f"{item.id}: {item.item_type} definitions must be empty.")
            continue
        if item.id not in definitions:
            _fail(f"{item.id}: missing item definition.")
        definition = definitions[item.id]
        _validate_item_definition(item, definition, tables)
    streamed_tables = set()
    consumed_tables = set(tables) if any(item.item_type == "Lakehouse" for item in items.values()) else set()
    for item in items.values():
        if item.item_type == "KQLDatabase":
            for table in definitions[item.id]["tables"]:
                consumed_tables.add(table["name"])
                for column in table["columns"]:
                    if column["type"] == "string" and any(row[column["name"]] is None for row in tables[table["name"]]["rows"]):
                        _fail(f"{item.id}.{table['name']}: Kusto string columns cannot preserve JSON null; use a non-null string.")
        if item.item_type not in {"Eventstream", "KQLQueryset", "KQLDashboard"}:
            continue
        definition = definitions[item.id]
        database_tables = {table["name"]: {column["name"] for column in table["columns"]} for table in definitions[parents[item.id]]["tables"]}
        if item.item_type == "Eventstream":
            if definition["database_id"] != parents[item.id] or not isinstance(definition["table_name"], str) or definition["table_name"] not in database_tables:
                _fail(f"{item.id}: Eventstream must reference its dependency's declared KQL table.")
            destination = (parents[item.id], definition["table_name"])
            if destination in streamed_tables:
                _fail("Multiple Eventstreams cannot replay the same generated table into the same database.")
            streamed_tables.add(destination)
            if any(len(json.dumps(row, ensure_ascii=True).encode()) > 240000 for row in tables[definition["table_name"]]["rows"]):
                _fail(f"{item.id}: a generated event exceeds the supported CustomEndpoint event size.")
        else:
            for entry in definition.get("queries", definition.get("tiles", [])):
                _query(entry["query"], "KQLDatabase", database_tables)
    if consumed_tables != set(tables):
        _fail("Every generated table must have a declared Lakehouse or KQL database destination.")
    validation = _json(artifacts["validation/checks.json"].content, "validation/checks.json")
    _fields(validation, {"checks"}, "validation/checks.json")
    if not isinstance(validation["checks"], list) or not validation["checks"]:
        _fail("validation/checks.json: executable expectation checks are required.")
    checks = []
    validators = {}
    covered = set()
    for check in validation["checks"]:
        _fields(check, {"expectation", "item_id", "query", "expected_json"}, "Validation check")
        index = check["expectation"]
        if type(index) is not int or not 0 <= index < len(architecture.expected_results):
            _fail("Validation check: expectation index is outside the architecture's expected results.")
        target = items.get(check["item_id"]) if isinstance(check["item_id"], str) else None
        if not target or target.item_type not in {"Lakehouse", "KQLDatabase"}:
            _fail("Validation check: target must be a logical Lakehouse or KQLDatabase item.")
        if not isinstance(check["expected_json"], str):
            _fail("Validation check: expected_json must encode a JSON scalar.")
        expected = _json(check["expected_json"], "expected_json")
        if isinstance(expected, (dict, list)):
            _fail("Validation check: expected_json must encode a JSON scalar.")
        target_tables = _lakehouse_tables(items, definitions, parents, target.id, generated) if target.item_type == "Lakehouse" else {table["name"]: {column["name"] for column in table["columns"]} for table in definitions[target.id]["tables"]}
        _query(check["query"], target.item_type, target_tables)
        if target.item_type == "Lakehouse" and target.id not in validators:
            notebooks = {item.id for item in items.values() if item.item_type == "Notebook" and parents[item.id] == target.id}
            final = [identifier for identifier in notebooks if notebooks - {identifier} <= _ancestors(items, identifier)]
            if len(final) != 1:
                _fail(f"{target.id}: checks require one final dependent Notebook; missing or unordered notebooks are unsupported.")
            validators[target.id] = final[0]
        covered.add(index)
        checks.append({**check, "expected": expected})
    if covered != set(range(len(architecture.expected_results))):
        _fail("Validation checks must cover every architecture.expected_results index at least once.")
    plan = _Plan(architecture, package, generated, definitions, parents, tuple(TopologicalSorter({item.id: set(item.depends_on) for item in items.values()}).static_order()), checks, validators)
    for item in items.values():
        if item.item_type == "Notebook":
            _compile_notebook(plan, item.id, "workspace-binding", {"id": "lakehouse-binding", "name": items[parents[item.id]].name})
    return plan


def validate_package_definition(architecture: Architecture, package: DemoPackage) -> None:
    _prepare(architecture, package)


def _part(path, content, format_name=None):
    result = {"parts": [{"path": path, "payloadType": "InlineBase64", "payload": base64.b64encode(json.dumps(content, sort_keys=True, ensure_ascii=True, allow_nan=False).encode()).decode()}]}
    if format_name:
        result["format"] = format_name
    return result


def _result_path(plan, logical_id):
    return f"authoring-validation/{fingerprint(plan.package)}-{logical_id}.json"


def _compile_notebook(plan, logical_id, workspace_id, lakehouse):
    notebook = copy.deepcopy(plan.definitions[logical_id])
    notebook["metadata"]["dependencies"] = {"lakehouse": {
        "default_lakehouse": lakehouse["id"], "default_lakehouse_name": lakehouse["name"],
        "default_lakehouse_workspace_id": workspace_id, "known_lakehouses": [{"id": lakehouse["id"]}],
    }}
    notebook["metadata"]["kernelspec"] = {"name": "synapse_pyspark", "display_name": "Synapse PySpark", "language": "python"}
    notebook["metadata"]["language_info"] = {"name": "python"}
    selected = [{"check": index, **check} for index, check in enumerate(plan.checks) if plan.validators.get(check["item_id"]) == logical_id]
    receipt = {"package_fingerprint": fingerprint(plan.package), "notebook_id": logical_id, "workspace_id": workspace_id, "lakehouse_id": lakehouse["id"]}
    source = f'''import json as _fdg_json
import math as _fdg_math
import notebookutils as _fdg_utils
from datetime import datetime as _fdg_datetime, timezone as _fdg_timezone
from pyspark.sql import SparkSession as _fdg_SparkSession
_fdg_spark = _fdg_SparkSession.getActiveSession()
if _fdg_spark is None:
    raise AssertionError("No active Spark session for package validation")
_fdg_checks = _fdg_json.loads({json.dumps(selected, ensure_ascii=True, allow_nan=False)!r})
_fdg_receipt = _fdg_json.loads({json.dumps(receipt, ensure_ascii=True)!r})
_fdg_context = _fdg_utils.runtime.context
if _fdg_context["currentWorkspaceId"] != _fdg_receipt["workspace_id"] or _fdg_context["defaultLakehouseId"] != _fdg_receipt["lakehouse_id"]:
    raise AssertionError("Validation is running outside the compiled workspace or Lakehouse")
_fdg_receipt["notebook_item_id"] = _fdg_context["currentNotebookId"]
_fdg_receipt["results"] = []
for _fdg_check in _fdg_checks:
    _fdg_frame = _fdg_spark.sql(_fdg_check["query"])
    _fdg_rows = _fdg_frame.limit(2).collect()
    if len(_fdg_frame.columns) != 1 or len(_fdg_rows) != 1 or len(_fdg_rows[0]) != 1:
        raise AssertionError("Expected exactly one row and one value: " + _fdg_check["query"])
    _fdg_actual = _fdg_rows[0][0]
    _fdg_expected = _fdg_check["expected"]
    _fdg_numeric = type(_fdg_expected) in (int, float)
    _fdg_same_type = (type(_fdg_actual) in (int, float) and _fdg_math.isfinite(_fdg_actual)) if _fdg_numeric else type(_fdg_actual) is type(_fdg_expected)
    if not _fdg_same_type or _fdg_actual != _fdg_expected:
        raise AssertionError("Expectation " + str(_fdg_check["expectation"]) + ": expected " + repr(_fdg_expected) + ", got " + repr(_fdg_actual))
    _fdg_receipt["results"].append({{"check": _fdg_check["check"], "actual": _fdg_actual}})
_fdg_receipt["validated_at"] = _fdg_datetime.now(_fdg_timezone.utc).isoformat()
if not _fdg_utils.fs.mkdirs("Files/authoring-validation"):
    raise AssertionError("Could not create the validation result directory")
if not _fdg_utils.fs.put({('Files/' + _result_path(plan, logical_id))!r}, _fdg_json.dumps(_fdg_receipt, allow_nan=False), True):
    raise AssertionError("Could not persist validation results")
'''
    compile(source, "<authoring-validation>", "exec")
    notebook["cells"].append({"cell_type": "code", "metadata": {"language": "python"}, "execution_count": None, "outputs": [], "source": source.splitlines(keepends=True)})
    return _part("artifact.content.ipynb", notebook, "ipynb")


def _queryset(plan, logical_id, database):
    source_id = str(uuid5(NAMESPACE_URL, f"fdg-authoring/{fingerprint(plan.package)}/{logical_id}/source"))
    return _part("RealTimeQueryset.json", {"queryset": {
        "version": "1.0.0", "dataSources": [{"id": source_id, "clusterUri": database["query_uri"], "type": "AzureDataExplorer", "databaseName": database["database_name"]}],
        "tabs": [{"id": str(uuid5(NAMESPACE_URL, f"fdg-authoring/{fingerprint(plan.package)}/{logical_id}/{index}")), "title": entry["title"], "content": entry["query"], "dataSourceId": source_id}
                 for index, entry in enumerate(plan.definitions[logical_id]["queries"])],
    }})


def _dashboard(plan, logical_id, workspace_id, database):
    item = next(item for item in plan.architecture.items if item.id == logical_id)
    def stable_id(name):
        return str(uuid5(NAMESPACE_URL, f"fdg-authoring/{fingerprint(plan.package)}/{logical_id}/{name}"))
    source_id, page_id = stable_id("source"), stable_id("page")
    tiles = []
    for index, tile in enumerate(plan.definitions[logical_id]["tiles"]):
        options = {}
        if tile["visual"] in {"bar", "line", "timechart", "scatter"}:
            options = {"xColumn": {"type": "infer"}, "yColumns": {"type": "infer"}, "seriesColumns": {"type": "infer"}, "hideLegend": False,
                       "xColumnTitle": "", "yColumnTitle": "", "xAxisScale": "linear", "yAxisScale": "linear", "crossFilterDisabled": False, "hideTileTitle": False,
                       "multipleYAxes": {"base": {"id": "-1", "columns": [], "label": "", "yAxisMinimumValue": None, "yAxisMaximumValue": None, "yAxisScale": "linear", "horizontalLines": []}, "additional": []}}
        tiles.append({"id": stable_id(str(index)), "title": tile["title"], "query": tile["query"], "visualType": tile["visual"], "dataSourceId": source_id, "pageId": page_id,
                      "layout": {"x": 0, "y": index * 7, "width": 12, "height": 7}, "usedParamVariables": [], "visualOptions": options})
    return _part("RealTimeDashboard.json", {
        "$schema": "https://dataexplorer.azure.com/static/d/schema/20/dashboard.json", "schema_version": "20", "title": item.name,
        "autoRefresh": {"enabled": False}, "parameters": [], "pages": [{"id": page_id, "name": "Overview"}], "tiles": tiles,
        "dataSources": [{"id": source_id, "name": database["database_name"], "clusterUri": database["query_uri"], "database": database["id"], "kind": "kusto-trident", "scopeId": "kusto", "workspace": workspace_id}],
    })


def _runtime_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", value):
        _fail("Fabric returned an invalid runtime identifier.")
    return value


def _eventhub_producer():
    try:
        from azure.eventhub.aio import EventHubProducerClient
    except ImportError:
        raise AuthoringError(503, "CustomEndpoint replay requires the existing azure-eventhub dependency; no inline-ingestion fallback is supported.") from None
    return EventHubProducerClient


def _engine_uri(value):
    if not isinstance(value, str):
        _fail("The Eventhouse has no queryServiceUri.")
    parsed = urlsplit(value)
    if parsed.scheme != "https" or not parsed.hostname or not parsed.hostname.endswith((".kusto.fabric.microsoft.com", ".kusto.windows.net", ".kusto.data.microsoft.com")) or parsed.netloc != parsed.hostname or parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
        _fail("The Eventhouse queryServiceUri is not a supported public-cloud Kusto endpoint.")
    return value.rstrip("/")


def _completed(job, label):
    if not isinstance(job, dict) or str(job.get("status", "")).casefold() not in {"completed", "succeeded"} or job.get("failureReason") or job.get("error"):
        raise AuthoringError(422, f"{label}: execution did not complete successfully.")


def _scalar(actual, expected, label):
    if type(expected) in {int, float}:
        same_type = type(actual) is int or (type(actual) is float and math.isfinite(actual))
    else:
        same_type = type(actual) is type(expected)
    if not same_type or actual != expected:
        raise AuthoringError(422, f"{label}: expected {json.dumps(expected)} ({type(expected).__name__}), got {actual!r} ({type(actual).__name__}).")


def _kusto_table(body):
    if not isinstance(body, dict) or body.get("error") or body.get("errors") or body.get("Exceptions") or not isinstance(body.get("Tables"), list) or not body["Tables"]:
        raise AuthoringError(502, "Kusto returned an error or an invalid result envelope.")
    for table in body["Tables"]:
        if not isinstance(table, dict) or not isinstance(table.get("Columns"), list) or not isinstance(table.get("Rows"), list) or any(not isinstance(column, dict) or not isinstance(column.get("ColumnName"), str) for column in table.get("Columns", [])):
            raise AuthoringError(502, "Kusto returned a malformed result table.")
        if any(not isinstance(row, list) or len(row) != len(table["Columns"]) for row in table["Rows"]):
            raise AuthoringError(502, "Kusto returned malformed rows or a partial query failure.")
    contents = [(index, table) for index, table in enumerate(body["Tables"]) if [column["ColumnName"] for column in table["Columns"]] == ["Ordinal", "Kind", "Name", "Id", "PrettyName"]]
    kinds = {}
    if contents:
        if len(contents) != 1:
            raise AuthoringError(502, "Kusto returned ambiguous table metadata.")
        metadata_index, metadata = contents[0]
        for row in metadata["Rows"]:
            ordinal, kind = row[:2]
            if type(ordinal) is not int or ordinal in kinds or not 0 <= ordinal < len(body["Tables"]) or ordinal == metadata_index or kind not in {"QueryResult", "QueryProperties", "QueryStatus"}:
                raise AuthoringError(502, "Kusto returned invalid table metadata.")
            kinds[ordinal] = kind
        if set(kinds) != set(range(len(body["Tables"]))) - {metadata_index}:
            raise AuthoringError(502, "Kusto table metadata did not describe every response table.")
        kinds[metadata_index] = "TableOfContents"
    results = []
    for index, table in enumerate(body["Tables"]):
        kind = kinds.get(index, table.get("TableName"))
        if kind == "QueryStatus":
            columns = [column.get("ColumnName") for column in table["Columns"]]
            if "Severity" not in columns:
                raise AuthoringError(502, "Kusto returned a malformed query status.")
            for row in table["Rows"]:
                severity = row[columns.index("Severity")]
                if type(severity) is not int or severity <= 2:
                    raise AuthoringError(422, "Kusto reported a partial query failure.")
        elif kind not in {"QueryProperties", "@ExtendedProperties", "TableOfContents"}:
            results.append(table)
    if len(results) != 1:
        raise AuthoringError(422, "Kusto must return exactly one primary result table.")
    return results[0]


def _single_value(table, label):
    if len(table["Columns"]) != 1 or len(table["Rows"]) != 1 or len(table["Rows"][0]) != 1:
        raise AuthoringError(422, f"{label}: expected exactly one row and one value.")
    return table["Rows"][0][0]


class FabricPackageExecutor:
    def __init__(self, client: FabricClient, kusto_token: str | None = None):
        self.client = client
        self.kusto_token = kusto_token

    def _runtime(self, plan, workspace_id):
        _runtime_id(workspace_id)
        if any(item.item_type == "KQLDatabase" for item in plan.architecture.items) and not self.kusto_token:
            raise AuthoringError(503, "A Kusto token is required to ingest and independently verify KQL data.")
        if any(item.item_type == "Eventstream" for item in plan.architecture.items):
            _eventhub_producer()

    async def _get(self, url):
        response = await self.client._request("GET", url)
        if response.status_code != 200:
            raise AuthoringError(502, "Fabric did not return a successful read response.")
        body = _json(response.content, "Fabric response")
        if not isinstance(body, dict):
            raise AuthoringError(502, "Fabric returned a non-object response.")
        return body

    async def _definition(self, workspace_id, item_id, path, format_name=None):
        suffix = f"?format={format_name}" if format_name else ""
        response = await self.client._request("POST", f"{FABRIC_API}/workspaces/{workspace_id}/items/{item_id}/getDefinition{suffix}", json={})
        if response.status_code == 202:
            location = response.headers.get("Location", "")
            operation_id = response.headers.get("x-ms-operation-id")
            if operation_id:
                try:
                    location = f"{FABRIC_API}/operations/{UUID(operation_id)}"
                except ValueError:
                    raise AuthoringError(502, "Fabric returned an invalid operation identifier.") from None
            parsed = urlsplit(location)
            base = urlsplit(FABRIC_API)
            if parsed.scheme != base.scheme or parsed.netloc != base.netloc or parsed.fragment or not re.fullmatch(re.escape(base.path) + r"/operations/[A-Za-z0-9_%=.-]+", parsed.path):
                raise AuthoringError(502, "Fabric definition read returned no valid LRO location.")
            operation = await self.client._poll_lro(location)
            _completed(operation, "Definition read")
            body = await self._get(urlunsplit((parsed.scheme, parsed.netloc, parsed.path + "/result", parsed.query, "")))
        elif response.status_code == 200:
            body = _json(response.content, "Fabric definition")
        else:
            raise AuthoringError(502, "Fabric definition read did not succeed.")
        if not isinstance(body, dict) or not isinstance(body.get("definition"), dict) or not isinstance(body["definition"].get("parts"), list):
            raise AuthoringError(502, "Fabric returned an invalid item definition.")
        parts = [part for part in body["definition"]["parts"] if isinstance(part, dict) and (part.get("path") == path or (format_name == "ipynb" and str(part.get("path", "")).endswith(".ipynb")))]
        if len(parts) != 1 or parts[0].get("payloadType") != "InlineBase64":
            raise AuthoringError(502, "Fabric returned no unique inline item definition.")
        try:
            content = base64.b64decode(parts[0]["payload"], validate=True)
        except (KeyError, ValueError, TypeError, binascii.Error):
            raise AuthoringError(502, "Fabric returned an invalid base64 item definition.") from None
        definition = _json(content, "Fabric definition payload")
        if not isinstance(definition, dict):
            raise AuthoringError(502, "Fabric returned a non-object definition payload.")
        return definition

    async def _kql(self, database, query):
        if not self.kusto_token:
            raise AuthoringError(503, "A Kusto token is required for query verification.")
        for attempt in range(3):
            response = await self.client._client.post(
                _engine_uri(database["query_uri"]) + "/v1/rest/query",
                headers={"Authorization": f"Bearer {self.kusto_token}", "Accept": "application/json", "Content-Type": "application/json"},
                json={"db": database["database_name"], "csl": query, "properties": {"Options": {
                    "request_readonly": True, "request_readonly_hardline": True, "request_remote_entities_disabled": True,
                    "request_external_data_disabled": True, "request_callout_disabled": True, "request_sandboxed_execution_disabled": True,
                    "deferpartialqueryfailures": False, "query_results_cache_max_age": "00:00:00", "servertimeout": "00:01:00",
                }}}, timeout=70.0,
            )
            if response.status_code == 200:
                return _kusto_table(_json(response.content, "Kusto response"))
            if attempt < 2 and response.status_code in {429, 500, 502, 503, 504, 520}:
                try:
                    delay = int(response.headers.get("Retry-After", str(2 ** (attempt + 1))))
                except ValueError:
                    delay = 2 ** (attempt + 1)
                if 0 <= delay <= 60:
                    await asyncio.sleep(delay)
                    continue
            raise AuthoringError(response.status_code if response.status_code >= 400 else 502, f"Kusto query failed with HTTP {response.status_code}.")

    async def _wait_rows(self, database, table, expected):
        for attempt in range(_WAIT_ATTEMPTS):
            actual = _single_value(await self._kql(database, f"{table} | count"), f"{table} ingestion")
            if type(actual) is not int or actual > expected:
                _scalar(actual, expected, f"{table} ingestion")
            if actual == expected:
                return
            if attempt + 1 < _WAIT_ATTEMPTS:
                await asyncio.sleep(_WAIT_SECONDS)
        raise AuthoringError(422, f"{table}: ingestion did not settle; expected {expected} rows, observed {actual}.")

    async def _topology(self, workspace_id, stream, database, table_name, wait=False):
        for attempt in range(_WAIT_ATTEMPTS if wait else 1):
            topology = await self._get(f"{FABRIC_API}/workspaces/{workspace_id}/eventstreams/{stream['id']}/topology")
            sources, streams, destinations = (topology.get(name, []) for name in ("sources", "streams", "destinations"))
            if any(not isinstance(nodes, list) or len(nodes) != 1 or not isinstance(nodes[0], dict) for nodes in (sources, streams, destinations)) or topology.get("operators"):
                _fail("Eventstream topology does not match the declared CustomEndpoint route.")
            source, channel, destination = sources[0], streams[0], destinations[0]
            properties = destination.get("properties", {})
            if not isinstance(properties, dict) or any(not isinstance(node.get("inputNodes"), list) or any(not isinstance(upstream, dict) for upstream in node["inputNodes"]) for node in (channel, destination)):
                _fail("Eventstream has malformed destination properties or input nodes.")
            expected = {"workspaceId": workspace_id, "itemId": database["id"], "databaseName": database["database_name"], "tableName": table_name, "dataIngestionMode": "ProcessedIngestion"}
            if source.get("type") != "CustomEndpoint" or channel.get("type") != "DefaultStream" or destination.get("type") != "Eventhouse" or any(properties.get(name) != value for name, value in expected.items()):
                _fail("Eventstream source or destination binding does not match the approved package.")
            if [node.get("name") for node in channel.get("inputNodes", [])] != [source.get("name")] or [node.get("name") for node in destination.get("inputNodes", [])] != [channel.get("name")]:
                _fail("Eventstream nodes are not connected through the declared default stream.")
            if all(node.get("status") == "Running" for node in (source, channel, destination)):
                return _runtime_id(source.get("id"))
            if any(node.get("status") in {"Failed", "Error", "Stopped", "Disabled"} for node in (source, channel, destination)):
                _fail("Eventstream contains a failed, stopped, or disabled node; replay is blocked.")
            if wait and attempt + 1 < _WAIT_ATTEMPTS:
                await asyncio.sleep(_WAIT_SECONDS)
        raise AuthoringError(503, "Eventstream CustomEndpoint route is not running; live replay cannot be verified.")

    async def _send_events(self, connection, rows):
        from azure.eventhub import EventData
        from azure.eventhub.exceptions import EventHubError

        if connection.get("type") != "CustomEndpoint" or not isinstance(connection.get("accessKeys"), dict):
            raise AuthoringError(503, "Fabric did not expose CustomEndpoint replay credentials; no inline-ingestion fallback is supported.")
        connection_string = connection["accessKeys"].get("primaryConnectionString")
        if not isinstance(connection_string, str) or not connection_string or not isinstance(connection.get("eventHubName"), str) or not connection["eventHubName"]:
            raise AuthoringError(503, "Fabric did not return a usable CustomEndpoint connection string.")
        sent = 0
        try:
            async with asyncio.timeout(180):
                async with _eventhub_producer().from_connection_string(connection_string, eventhub_name=connection["eventHubName"], retry_total=0) as producer:
                    batch = await producer.create_batch()
                    for row in rows:
                        event = EventData(json.dumps(row, sort_keys=True, ensure_ascii=True, allow_nan=False))
                        try:
                            batch.add(event)
                        except ValueError:
                            if not len(batch):
                                raise AuthoringError(422, "A generated event does not fit in an Eventstream batch.") from None
                            await producer.send_batch(batch)
                            sent += len(batch)
                            batch = await producer.create_batch()
                            batch.add(event)
                    if len(batch):
                        await producer.send_batch(batch)
                        sent += len(batch)
        except (EventHubError, ValueError, TypeError, TimeoutError, OSError):
            raise AuthoringError(502, "CustomEndpoint replay failed or timed out; sends were not retried and no inline-ingestion fallback was used.") from None
        return sent

    async def deploy(self, architecture: Architecture, package: DemoPackage, workspace_id: str, on_item=None) -> dict[str, dict]:
        plan = _prepare(architecture, package)
        self._runtime(plan, workspace_id)
        by_id = {item.id: item for item in plan.architecture.items}
        data = {table["name"]: table for table in plan.generated["tables"]}
        streamed = {(definition["database_id"], definition["table_name"]) for identifier, definition in plan.definitions.items() if by_id[identifier].item_type == "Eventstream"}
        items = {}

        async def record(item, created, **bindings):
            if not isinstance(created, dict):
                raise AuthoringError(502, f"{item.id}: Fabric returned no created item metadata.")
            identifier = _runtime_id(created.get("id"))
            metadata = {"id": identifier, "name": item.name, "type": item.item_type, "workspace_id": workspace_id, **bindings}
            items[item.id] = metadata
            if on_item is not None:
                await on_item(item.id, metadata)
            if created.get("displayName", item.name) != item.name or created.get("type", item.item_type) != item.item_type:
                _fail(f"{item.id}: Fabric returned a different item name or type.")
            return metadata

        try:
            existing = await self.client.list_items(workspace_id)
            names = {item.name.casefold() for item in plan.architecture.items}
            if any(str(item.get("displayName", "")).casefold() in names for item in existing):
                raise AuthoringError(409, "The target workspace already contains an approved item name; deployment will not adopt or overwrite it.")
            for logical_id in plan.order:
                item = by_id[logical_id]
                parent = items.get(plan.parents.get(logical_id))
                if item.item_type == "Lakehouse":
                    created = await self.client.create_lakehouse(workspace_id, item.name)
                    metadata = await record(item, created, lakehouse_id=created.get("id"), lakehouse_name=item.name)
                    with tempfile.TemporaryDirectory(prefix="fdg-package-") as directory:
                        for table in data.values():
                            path = Path(directory) / f"{table['name']}.jsonl"
                            path.write_text("".join(json.dumps(row, sort_keys=True, ensure_ascii=True, allow_nan=False) + "\n" for row in table["rows"]), encoding="utf-8", newline="\n")
                            await self.client.upload_file_to_lakehouse(workspace_id, metadata["id"], f"data/{path.name}", path)
                elif item.item_type == "Eventhouse":
                    created = await self.client.create_eventhouse(workspace_id, item.name)
                    metadata = await record(item, created, query_uri=created.get("properties", {}).get("queryServiceUri"))
                    details = await self.client.get_eventhouse(workspace_id, metadata["id"])
                    metadata["query_uri"] = _engine_uri(details.get("properties", {}).get("queryServiceUri"))
                elif item.item_type == "KQLDatabase":
                    created = await self.client.create_kql_database(workspace_id, item.name, parent["id"])
                    metadata = await record(item, created, eventhouse_id=parent["id"], query_uri=parent["query_uri"], database_name=created.get("properties", {}).get("databaseName") or item.name)
                    schema = "\n".join(f".create-merge table {table['name']} (" + ", ".join(f"{column['name']}:{column['type']}" for column in table["columns"]) + ")" for table in plan.definitions[logical_id]["tables"])
                    await self.client.add_table_schema_to_database(workspace_id, metadata["id"], parent["id"], schema)
                    for table in plan.definitions[logical_id]["tables"]:
                        if (logical_id, table["name"]) in streamed:
                            continue
                        buffer = io.StringIO(newline="")
                        writer = csv.writer(buffer, lineterminator="\n")
                        for row in data[table["name"]]["rows"]:
                            writer.writerow("" if row[column["name"]] is None else str(row[column["name"]]).lower() if column["type"] == "bool" else row[column["name"]] for column in table["columns"])
                        result = await self.client.kusto_ingest_inline(metadata["query_uri"], metadata["database_name"], table["name"], buffer.getvalue(), self.kusto_token)
                        _kusto_table(result)
                elif item.item_type == "Notebook":
                    created = await self.client.create_item(workspace_id, "Notebook", item.name)
                    metadata = await record(item, created, lakehouse_id=parent["id"], lakehouse_name=parent["name"], lakehouse_logical_id=plan.parents[logical_id], validation_path=_result_path(plan, logical_id))
                    await self.client.update_item_definition(workspace_id, metadata["id"], _compile_notebook(plan, logical_id, workspace_id, parent))
                    job = await self.client.run_notebook(workspace_id, metadata["id"], parent["id"], parent["name"])
                    _completed(job, item.name)
                    metadata["job_id"] = _runtime_id(job.get("id"))
                elif item.item_type == "KQLQueryset":
                    created = await self.client.create_item(workspace_id, item.item_type, item.name, _queryset(plan, logical_id, parent))
                    await record(item, created, database_id=parent["id"], query_uri=parent["query_uri"], database_name=parent["database_name"])
                elif item.item_type == "KQLDashboard":
                    created = await self.client.create_item(workspace_id, item.item_type, item.name, _dashboard(plan, logical_id, workspace_id, parent))
                    await record(item, created, database_id=parent["id"], query_uri=parent["query_uri"], database_name=parent["database_name"])
                elif item.item_type == "Eventstream":
                    definition = plan.definitions[logical_id]
                    created = await self.client.create_eventstream_with_topology(workspace_id, item.name, parent["id"], parent["database_name"], definition["table_name"])
                    metadata = await record(item, created, database_id=parent["id"], database_name=parent["database_name"], table_name=definition["table_name"])
                    try:
                        source_id = await self._topology(workspace_id, metadata, parent, definition["table_name"], wait=True)
                        connection = await self._get(f"{FABRIC_API}/workspaces/{workspace_id}/eventstreams/{metadata['id']}/sources/{source_id}/connection")
                    except FabricError as error:
                        raise AuthoringError(error.status, "CustomEndpoint replay connection is unavailable; require Eventstream.ReadWrite.All or Item.ReadWrite.All. No inline-ingestion fallback was used.") from None
                    metadata["replayed_rows"] = await self._send_events(connection, data[definition["table_name"]]["rows"])
                    metadata["source_id"] = source_id
            for item in plan.architecture.items:
                if item.item_type == "KQLDatabase":
                    for table in plan.definitions[item.id]["tables"]:
                        await self._wait_rows(items[item.id], table["name"], len(data[table["name"]]["rows"]))
        except FabricError as error:
            raise AuthoringError(error.status, sanitize_authoring(error.detail)) from None
        except httpx.HTTPError:
            raise AuthoringError(502, "Fabric transport failed; deployment stopped without retrying writes.") from None
        return items

    async def verify(self, architecture: Architecture, package: DemoPackage, workspace_id: str, items: dict[str, dict]) -> list[str]:
        plan = _prepare(architecture, package)
        self._runtime(plan, workspace_id)
        by_id = {item.id: item for item in plan.architecture.items}
        if not isinstance(items, dict) or set(items) != set(by_id) or any(not isinstance(metadata, dict) for metadata in items.values()):
            _fail("Runtime items must cover exactly the approved architecture.")
        if len({_runtime_id(metadata.get("id")) for metadata in items.values()}) != len(items):
            _fail("Runtime items cannot alias the same Fabric item.")
        evidence = []
        observations = {}
        try:
            live = {item["id"]: item for item in await self.client.list_items(workspace_id)}
            for logical_id in plan.order:
                item, metadata = by_id[logical_id], items[logical_id]
                observed = live.get(metadata["id"], {})
                if metadata.get("name") != item.name or metadata.get("type") != item.item_type or metadata.get("workspace_id", workspace_id) != workspace_id or observed.get("displayName") != item.name or observed.get("type") != item.item_type:
                    _fail(f"{logical_id}: Fabric item identity, name, or type does not match the architecture.")
                evidence.append(f"{logical_id}: observed {item.item_type} {metadata['id']} in workspace {workspace_id}.")
                if item.item_type == "Lakehouse":
                    for table in plan.generated["tables"]:
                        response = await self.client._storage_client.get(f"{ONELAKE_API}/{workspace_id}/{metadata['id']}/Files/data/{table['name']}.jsonl")
                        expected_bytes = "".join(json.dumps(row, sort_keys=True, ensure_ascii=True, allow_nan=False) + "\n" for row in table["rows"]).encode()
                        if response.status_code != 200 or response.content != expected_bytes:
                            _fail(f"{logical_id}.{table['name']}: uploaded JSONL data differs from the immutable package.")
                    evidence.append(f"{logical_id}: {len(plan.generated['tables'])} frozen JSONL input tables matched byte for byte.")
                elif item.item_type == "Eventhouse":
                    details = await self.client.get_eventhouse(workspace_id, metadata["id"])
                    uri = _engine_uri(details.get("properties", {}).get("queryServiceUri"))
                    if metadata.get("query_uri") != uri:
                        _fail(f"{logical_id}: Eventhouse engine binding changed.")
                elif item.item_type == "KQLDatabase":
                    parent = items[plan.parents[logical_id]]
                    if metadata.get("eventhouse_id") != parent["id"] or metadata.get("query_uri") != parent["query_uri"]:
                        _fail(f"{logical_id}: KQL database parent binding does not match.")
                    details = await self._get(f"{FABRIC_API}/workspaces/{workspace_id}/kqlDatabases/{metadata['id']}")
                    properties = details.get("properties", {})
                    if properties.get("parentEventhouseItemId") != parent["id"] or properties.get("databaseType") != "ReadWrite" or _engine_uri(properties.get("queryServiceUri")) != metadata["query_uri"] or metadata.get("database_name") != item.name:
                        _fail(f"{logical_id}: live KQL database parent or engine differs from the declared binding.")
                    for table in plan.definitions[logical_id]["tables"]:
                        schema = await self._kql(metadata, table["name"] + " | getschema")
                        columns = [column.get("ColumnName") for column in schema["Columns"]]
                        if "ColumnName" not in columns or "ColumnType" not in columns:
                            _fail(f"{logical_id}: Kusto did not return a table schema.")
                        actual = [{"name": row[columns.index("ColumnName")], "type": row[columns.index("ColumnType")]} for row in schema["Rows"]]
                        if actual != table["columns"]:
                            _fail(f"{logical_id}.{table['name']}: live schema differs from the package.")
                        count = _single_value(await self._kql(metadata, table["name"] + " | count"), table["name"])
                        expected = len(next(data["rows"] for data in plan.generated["tables"] if data["name"] == table["name"]))
                        _scalar(count, expected, f"{logical_id}.{table['name']} row count")
                        evidence.append(f"{logical_id}.{table['name']}: schema matched; observed {count} rows.")
                elif item.item_type == "Notebook":
                    parent = items[plan.parents[logical_id]]
                    if metadata.get("lakehouse_id") != parent["id"] or metadata.get("lakehouse_name") != parent["name"]:
                        _fail(f"{logical_id}: Notebook Lakehouse binding does not match.")
                    definition = await self._definition(workspace_id, metadata["id"], "artifact.content.ipynb", "ipynb")
                    compiled = _compile_notebook(plan, logical_id, workspace_id, parent)
                    expected_notebook = _json(base64.b64decode(compiled["parts"][0]["payload"]), "Compiled notebook")
                    def cells(notebook):
                        return [(cell.get("cell_type"), "".join(cell.get("source", [])).replace("\r\n", "\n").rstrip()) for cell in notebook.get("cells", [])]
                    binding = definition.get("metadata", {}).get("dependencies", {}).get("lakehouse", {})
                    expected_binding = expected_notebook["metadata"]["dependencies"]["lakehouse"]
                    if cells(definition) != cells(expected_notebook) or any(binding.get(name) != expected_binding[name] for name in ("default_lakehouse", "default_lakehouse_name", "default_lakehouse_workspace_id")):
                        _fail(f"{logical_id}: live notebook code or Lakehouse binding differs from the compiled package.")
                    job_id = _runtime_id(metadata.get("job_id"))
                    job = await self._get(f"{FABRIC_API}/workspaces/{workspace_id}/items/{metadata['id']}/jobs/instances/{job_id}")
                    _completed(job, item.name)
                    if job.get("id") != job_id or job.get("itemId") != metadata["id"] or job.get("jobType") != "RunNotebook":
                        _fail(f"{logical_id}: recorded execution belongs to another item or job type.")
                    response = await self.client._storage_client.get(f"{ONELAKE_API}/{workspace_id}/{parent['id']}/Files/{_result_path(plan, logical_id)}")
                    if response.status_code != 200:
                        raise AuthoringError(422, f"{logical_id}: independent validation output is missing or unreadable (HTTP {response.status_code}).")
                    receipt = _json(response.content, "Notebook validation output")
                    _fields(receipt, {"package_fingerprint", "notebook_id", "workspace_id", "lakehouse_id", "notebook_item_id", "validated_at", "results"}, "Notebook validation output")
                    expected_header = {"package_fingerprint": fingerprint(plan.package), "notebook_id": logical_id, "workspace_id": workspace_id, "lakehouse_id": parent["id"], "notebook_item_id": metadata["id"]}
                    if any(receipt.get(name) != value for name, value in expected_header.items()) or not isinstance(receipt["results"], list):
                        _fail(f"{logical_id}: validation output does not belong to this immutable package and Lakehouse.")
                    try:
                        validated = datetime.fromisoformat(receipt["validated_at"].replace("Z", "+00:00"))
                        started = datetime.fromisoformat(job["startTimeUtc"].replace("Z", "+00:00"))
                        ended = datetime.fromisoformat(job["endTimeUtc"].replace("Z", "+00:00"))
                        started = started.replace(tzinfo=timezone.utc) if started.tzinfo is None else started
                        ended = ended.replace(tzinfo=timezone.utc) if ended.tzinfo is None else ended
                        if validated.tzinfo is None or not started <= validated <= ended:
                            _fail(f"{logical_id}: validation output is stale or outside the completed job interval.")
                    except (KeyError, ValueError, TypeError, AttributeError):
                        _fail(f"{logical_id}: validation output or job timestamps are invalid.")
                    needed = {index for index, check in enumerate(plan.checks) if plan.validators.get(check["item_id"]) == logical_id}
                    seen = set()
                    for result in receipt["results"]:
                        _fields(result, {"check", "actual"}, "Notebook check result")
                        index = result["check"]
                        if type(index) is not int or index not in needed or index in seen:
                            _fail(f"{logical_id}: duplicate or unexpected validation result.")
                        seen.add(index)
                        observations[index] = result["actual"]
                    if seen != needed:
                        _fail(f"{logical_id}: notebook omitted required independent checks.")
                    evidence.append(f"{logical_id}: notebook job {job_id} completed and its package-bound validation output was read.")
                elif item.item_type in {"KQLQueryset", "KQLDashboard"}:
                    parent = items[plan.parents[logical_id]]
                    if metadata.get("database_id") != parent["id"] or metadata.get("query_uri") != parent["query_uri"] or metadata.get("database_name") != parent["database_name"]:
                        _fail(f"{logical_id}: query artifact database binding does not match.")
                    expected_definition = _queryset(plan, logical_id, parent) if item.item_type == "KQLQueryset" else _dashboard(plan, logical_id, workspace_id, parent)
                    part = expected_definition["parts"][0]
                    observed_definition = await self._definition(workspace_id, metadata["id"], part["path"])
                    if observed_definition != _json(base64.b64decode(part["payload"]), "Compiled query definition"):
                        _fail(f"{logical_id}: live queries, visuals, or database bindings differ from the compiled package.")
                    for entry in plan.definitions[logical_id].get("queries", plan.definitions[logical_id].get("tiles", [])):
                        await self._kql(parent, entry["query"])
                        evidence.append(f"{logical_id}: executed saved query {entry['title']!r}.")
                elif item.item_type == "Eventstream":
                    definition = plan.definitions[logical_id]
                    parent = items[plan.parents[logical_id]]
                    source_id = await self._topology(workspace_id, metadata, parent, definition["table_name"])
                    expected = len(next(table["rows"] for table in plan.generated["tables"] if table["name"] == definition["table_name"]))
                    if metadata.get("source_id") != source_id or type(metadata.get("replayed_rows")) is not int or metadata["replayed_rows"] != expected or metadata.get("database_id") != parent["id"]:
                        _fail(f"{logical_id}: no complete CustomEndpoint replay receipt for the declared route.")
                    evidence.append(f"{logical_id}: CustomEndpoint route is running; producer acknowledged {expected} frozen events.")
            for index, check in enumerate(plan.checks):
                if by_id[check["item_id"]].item_type == "KQLDatabase":
                    observations[index] = _single_value(await self._kql(items[check["item_id"]], check["query"]), f"Expectation {check['expectation']}")
                _scalar(observations[index], check["expected"], f"Expectation {check['expectation']} ({check['item_id']})")
                evidence.append(f"Expectation {check['expectation']} ({check['item_id']}): {check['query']} returned {json.dumps(observations[index], allow_nan=False)}; expected {check['expected_json']}.")
        except FabricError as error:
            raise AuthoringError(error.status, sanitize_authoring(error.detail)) from None
        except httpx.HTTPError:
            raise AuthoringError(502, "Fabric transport failed during independent verification.") from None
        return evidence