"""Bounded static contracts for standard reporting/dashboard notebooks and CSV schemas.

Checks known table/view/row/Pandas columns, explicit numeric CSV schemas, and all
standard notebook syntax. Unsupported dynamic SQL/transforms remain unknown;
this does not replace execution in the target Fabric runtime.
"""

import ast
import csv
import json
from pathlib import Path
import re
from dataclasses import dataclass


@dataclass
class Shape:
    columns: frozenset[str] | None
    kind: str = "frame"
    keys: tuple[str, ...] = ()


def split_projection(text: str) -> list[str]:
    result, start, depth = [], 0, 0
    quote = None
    for index, character in enumerate(text):
        if quote:
            if character == quote:
                quote = None
        elif character in "'\"`":
            quote = character
        elif character == "(":
            depth += 1
        elif character == ")":
            depth -= 1
        elif character == "," and depth == 0:
            result.append(text[start:index].strip())
            start = index + 1
    result.append(text[start:].strip())
    return result


def strings(node) -> list[str]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, (ast.List, ast.Tuple)):
        return [value.value for value in node.elts if isinstance(value, ast.Constant) and isinstance(value.value, str)]
    return []


class ReportingAnalyzer:
    def __init__(self, tables, findings):
        self.tables = dict(tables)
        self.findings = findings
        self.notebook = ""
        self.cell = 0
        self._reported = set()

    def fail(self, message):
        key = (self.notebook, self.cell, message)
        if key not in self._reported:
            self._reported.add(key)
            self.findings.append(("FAIL", self.notebook, self.cell, message))

    def check(self, shape, names):
        if shape is not None and shape.columns is not None:
            for name in names:
                if name not in shape.columns:
                    self.fail(f"report/dashboard column '{name}' is not produced by its source")

    def sql(self, query):
        query = re.sub(r"--[^\n]*", "", query).strip().rstrip(";")
        create = re.match(r"CREATE\s+(?:OR\s+REPLACE\s+)?(?:TEMP(?:ORARY)?\s+)?VIEW\s+(\w+)\s+AS\s+(.+)", query, re.I | re.S)
        if create:
            shape = self.sql(create.group(2))
            self.tables[create.group(1)] = shape.columns if shape else None
            return shape
        select = re.match(r"SELECT\s+(.+?)\s+FROM\s+([A-Za-z_]\w*)\b(.*)", query, re.I | re.S)
        if not select or re.search(r"\b(JOIN|UNION|WITH)\b", query, re.I):
            return Shape(None)
        projection, table, _ = select.groups()
        source = Shape(self.tables.get(table))
        if projection.strip() == "*":
            return source
        result = set()
        for expression in split_projection(projection):
            alias = re.search(r"\s+AS\s+([A-Za-z_]\w*)\s*$", expression, re.I)
            if alias:
                result.add(alias.group(1))
            elif re.fullmatch(r"`?\w+`?", expression):
                column = expression.strip("`")
                self.check(source, [column])
                result.add(column)
            else:
                return Shape(None)
        return Shape(frozenset(result))

    def bind(self, target, shape, env):
        if isinstance(target, ast.Name):
            env[target.id] = shape
        elif isinstance(target, (ast.Tuple, ast.List)) and shape and shape.kind == "iterrows":
            if len(target.elts) == 2:
                self.bind(target.elts[1], Shape(shape.columns, "row"), env)

    def expression(self, node, env):
        if node is None:
            return None
        if isinstance(node, ast.Name):
            return env.get(node.id)
        if isinstance(node, (ast.GeneratorExp, ast.ListComp, ast.SetComp, ast.DictComp)):
            local = dict(env)
            for generator in node.generators:
                shape = self.expression(generator.iter, local)
                self.bind(generator.target, shape, local)
                for condition in generator.ifs:
                    self.expression(condition, local)
            for child in ([node.key, node.value] if isinstance(node, ast.DictComp) else [node.elt]):
                self.expression(child, local)
            return None
        if isinstance(node, ast.Subscript):
            base = self.expression(node.value, env)
            names = strings(node.slice)
            self.check(base, names)
            self.expression(node.slice, env)
            if base and base.kind == "rows":
                return Shape(base.columns, "row")
            if base and isinstance(node.slice, (ast.List, ast.Tuple)):
                return Shape(frozenset(names) if base.columns is not None else None)
            if base and not names:
                return base
            return Shape(None, "scalar") if base else None
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            method = node.func.attr
            base = self.expression(node.func.value, env)
            for arg in node.args:
                self.expression(arg, env)
            for keyword in node.keywords:
                self.expression(keyword.value, env)
            names = strings(node.args[0]) if node.args else []
            if method in {"table", "read_table"} and names:
                return Shape(self.tables.get(names[0]))
            if method == "sql" and names:
                return self.sql(names[0])
            if method == "toPandas" and base:
                return Shape(base.columns)
            if method == "collect" and base:
                return Shape(base.columns, "rows")
            if method == "iterrows" and base:
                return Shape(base.columns, "iterrows")
            if method in {"sort_values", "groupby", "groupBy", "orderBy", "sort", "select"} and base:
                columns = [name for arg in node.args for name in strings(arg)]
                self.check(base, columns)
                if method == "select":
                    return Shape(frozenset(columns) if base.columns is not None else None)
                if method in {"groupby", "groupBy"}:
                    return Shape(base.columns, "group", tuple(columns))
                return base
            if method == "agg" and base:
                result = set(base.keys)
                if node.keywords:
                    for keyword in node.keywords:
                        if keyword.arg is None:
                            return Shape(None)
                        columns = strings(keyword.value)
                        if columns:
                            self.check(base, columns[:1])
                        result.add(keyword.arg)
                    return Shape(frozenset(result) if base.columns is not None else None)
                if node.args and isinstance(node.args[0], ast.Dict):
                    columns = [name for key in node.args[0].keys for name in strings(key)]
                    self.check(base, columns)
                    return Shape(frozenset(result | set(columns)) if base.columns is not None else None)
                return Shape(None)
            if method in {"limit", "head", "tail", "copy", "reset_index", "fillna", "dropna", "round"}:
                return base
            if method == "merge" and base and node.args:
                other = self.expression(node.args[0], env)
                keys = next((strings(keyword.value) for keyword in node.keywords if keyword.arg == "on"), [])
                if keys and other and base.columns is not None and other.columns is not None:
                    self.check(base, keys)
                    self.check(other, keys)
                    overlap = (base.columns & other.columns) - set(keys)
                    return Shape(frozenset((base.columns | other.columns) - overlap |
                                          {name + suffix for name in overlap for suffix in ("_x", "_y")}))
                return Shape(None)
            return None
        for child in ast.iter_child_nodes(node):
            self.expression(child, env)
        return None

    def statement(self, node, env):
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            shape = self.expression(node.value, env)
            for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                self.bind(target, shape, env)
        elif isinstance(node, ast.For):
            shape = self.expression(node.iter, env)
            local = dict(env)
            self.bind(node.target, Shape(shape.columns, "row") if shape and shape.kind == "rows" else shape, local)
            for statement in node.body + node.orelse:
                self.statement(statement, local)
        elif isinstance(node, ast.If):
            self.expression(node.test, env)
            for statement in node.body + node.orelse:
                self.statement(statement, env)
        else:
            self.expression(node, env)

    def run(self, path):
        self.notebook = path.name
        env = {}
        notebook = json.loads(path.read_text(encoding="utf-8"))
        for index, cell in enumerate(notebook.get("cells", [])):
            if cell.get("cell_type") != "code":
                continue
            self.cell = index
            source = "".join(cell.get("source", []))
            try:
                tree = ast.parse(source)
            except SyntaxError as error:
                self.fail(f"syntax error: {error.msg} (line {error.lineno})")
                continue
            for statement in tree.body:
                self.statement(statement, env)


def check_csv_schemas(path: Path, data_dir: Path, findings: list) -> None:
    """Check only explicit named StructTypes attached to a literal CSV filename."""
    schemas = {}
    reads = []
    notebook = json.loads(path.read_text(encoding="utf-8"))
    for index, cell in enumerate(notebook.get("cells", [])):
        if cell.get("cell_type") != "code":
            continue
        try:
            tree = ast.parse("".join(cell.get("source", [])))
        except SyntaxError as error:
            findings.append(("FAIL", path.name, index, f"syntax error: {error.msg}"))
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call) and getattr(node.value.func, "id", None) == "StructType":
                if not node.value.args or not isinstance(node.value.args[0], (ast.List, ast.Tuple)):
                    continue
                fields = {}
                for field in node.value.args[0].elts:
                    if not isinstance(field, ast.Call) or len(field.args) < 2 or not strings(field.args[0]):
                        continue
                    if isinstance(field.args[1], ast.Call):
                        fields[strings(field.args[0])[0]] = getattr(field.args[1].func, "id", "")
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        schemas[target.id] = fields
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "csv" and node.args:
                value = node.args[0]
                text = strings(value)
                if isinstance(value, ast.JoinedStr) and isinstance(value.values[-1], ast.Constant):
                    text = [value.values[-1].value]
                if not text:
                    continue
                name = text[0].rsplit("/", 1)[-1]
                if not name.endswith(".csv") or Path(name).name != name:
                    continue
                for parent in ast.walk(node.func.value):
                    if isinstance(parent, ast.Call) and isinstance(parent.func, ast.Attribute) and parent.func.attr == "schema" and parent.args and isinstance(parent.args[0], ast.Name):
                        reads.append((index, name, parent.args[0].id))
    for index, name, schema_name in reads:
        csv_path = data_dir / name
        if not csv_path.is_file():
            continue
        invalid = {}
        with csv_path.open(encoding="utf-8-sig", newline="") as stream:
            for row in csv.DictReader(stream):
                for field, kind in schemas.get(schema_name, {}).items():
                    value = row.get(field, "")
                    if not value or kind not in {"IntegerType", "LongType", "ShortType", "ByteType", "DoubleType", "FloatType"}:
                        continue
                    try:
                        (float if kind in {"DoubleType", "FloatType"} else int)(value)
                    except ValueError:
                        invalid[field] = invalid.get(field, 0) + 1
        for field, count in invalid.items():
            findings.append(("FAIL", path.name, index, f"CSV '{name}' has {count} values incompatible with {schema_name}.{field}"))
