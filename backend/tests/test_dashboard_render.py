"""Execute dashboard Python/rendering against small Gold-schema fixtures, not Spark."""

import json
import ast
import csv
from pathlib import Path
import unittest
import sys
from types import ModuleType
from unittest.mock import patch

import pandas as pd

DEMOS = Path(__file__).resolve().parents[2] / "demos"


class GoldTable:
    def __init__(self, frame):
        self.frame = frame

    def limit(self, count):
        return GoldTable(self.frame.head(count))

    def toPandas(self):
        return self.frame.copy()


class GoldReader:
    def __init__(self, tables):
        self.tables = tables

    def format(self, name):
        if name != "delta":
            raise AssertionError(f"Unexpected read format: {name}")
        return self

    def table(self, name):
        return GoldTable(self.tables[name])


class DashboardRenderTests(unittest.TestCase):
    def test_technology_revenue_schema_accepts_the_shipped_decimal_csv_values(self):
        path = DEMOS / "technology" / "notebooks" / "01_bronze_ingest.ipynb"
        notebook = json.loads(path.read_text(encoding="utf-8"))
        schema = {}
        for cell in notebook["cells"]:
            if cell["cell_type"] != "code":
                continue
            tree = ast.parse("".join(cell["source"]))
            for node in ast.walk(tree):
                if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == "accounts_schema" for target in node.targets):
                    for field in node.value.args[0].elts:
                        schema[field.args[0].value] = field.args[1].func.id
        self.assertEqual(schema["mrr_usd"], "DoubleType")
        with (DEMOS / "technology" / "data" / "accounts.csv").open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(len(rows), 2000)
        self.assertTrue(any("." in row["mrr_usd"] for row in rows))
        self.assertEqual(sum(float(row["mrr_usd"]) for row in rows), 2266609.0)

    def test_technology_renders_with_reporting_view_rows(self):
        class Expression:
            def __mul__(self, other):
                return self

            def __truediv__(self, other):
                return self

            def alias(self, name):
                return self

        class Rows:
            def __init__(self, rows):
                self.rows = rows

            def collect(self):
                return self.rows

            def limit(self, count):
                return Rows(self.rows[:count])

            def agg(self, *args):
                return Rows([{"r": 5.0}])

        views = {
            "vw_executive_summary": [{
                "total_accounts": 2, "total_mrr_usd": 1500.0, "avg_health_score": 70.0,
                "churned_accounts": 0, "churn_rate_pct": 0.0, "at_risk_accounts": 1,
            }],
            "vw_churn_risk_accounts": [{
                "account_id": "A1", "plan": "Enterprise", "mrr_usd": 1000.0,
                "region": "West", "industry": "Retail", "health_score": 40.0,
                "days_as_customer": 100, "avg_logins_30d": 3.0,
            }],
            "vw_feature_usage": [{
                "feature": "Billing", "feature_category": "Finance", "total_events": 10,
                "unique_users": 4, "unique_accounts": 2, "avg_duration_secs": 30.0,
                "user_share_pct": 100.0,
            }],
        }
        spark = type("SparkFixture", (), {
            "sql": lambda self, query: Rows(views[query.removeprefix("SELECT * FROM ")]),
            "table": lambda self, name: Rows([]) if name == "gold_support_performance" else None,
        })()
        functions = ModuleType("pyspark.sql.functions")
        functions.sum = lambda name: Expression()
        functions.round = lambda expression, precision: expression
        sql = ModuleType("pyspark.sql")
        sql.functions = functions
        pyspark = ModuleType("pyspark")
        pyspark.sql = sql
        rendered = []
        namespace = {"spark": spark, "displayHTML": rendered.append}
        notebook = json.loads((DEMOS / "technology" / "notebooks" / "05_dashboard.ipynb").read_text(encoding="utf-8"))
        with patch.dict(sys.modules, {"pyspark": pyspark, "pyspark.sql": sql, "pyspark.sql.functions": functions}):
            for index, cell in enumerate(notebook["cells"]):
                if cell["cell_type"] == "code":
                    exec(compile("".join(cell["source"]), f"technology-dashboard-cell-{index}", "exec"), namespace)
        self.assertEqual(len(rendered), 1)
        self.assertIn("Billing", rendered[0])
        self.assertIn("Enterprise", rendered[0])
        self.assertIn("$1,500.0", rendered[0])

    def test_healthcare_renders_using_columns_actually_produced_by_gold(self):
        scorecard = pd.DataFrame([
            {"department": "Ward B", "total_admissions": 100, "total_readmissions": 12,
             "avg_los": 4.0, "high_risk_count": 20, "unique_diagnoses": 3,
             "active_days": 20, "readmission_rate": 12.0, "daily_admissions_avg": 5.0},
            {"department": "Ward A", "total_admissions": 200, "total_readmissions": 8,
             "avg_los": 2.0, "high_risk_count": 10, "unique_diagnoses": 4,
             "active_days": 20, "readmission_rate": 4.0, "daily_admissions_avg": 10.0},
        ])
        tables = {
            "gold_department_scorecard": scorecard,
            "gold_department_daily_summary": pd.DataFrame({"avg_los": [4.0, 2.0]}),
            "gold_readmission_analysis": pd.DataFrame([{
                "primary_dx_code": "D1", "insurance_type": "Public", "age_group": "Adult",
                "total_admissions": 100, "readmission_rate": 12.0, "avg_los": 4.0,
            }]),
            "gold_weekly_trends": pd.DataFrame(),
            "gold_patient_flow": pd.DataFrame(),
        }
        spark = type("SparkFixture", (), {"read": GoldReader(tables)})()
        rendered = []
        namespace = {"spark": spark, "displayHTML": rendered.append}
        notebook = json.loads((DEMOS / "healthcare" / "notebooks" / "05_dashboard.ipynb").read_text(encoding="utf-8"))
        for index, cell in enumerate(notebook["cells"]):
            if cell["cell_type"] == "code":
                exec(compile("".join(cell["source"]), f"healthcare-dashboard-cell-{index}", "exec"), namespace)
        self.assertEqual(len(rendered), 1)
        self.assertIn("Total Admissions", rendered[0])
        self.assertIn("300", rendered[0])
        self.assertIn("Ward A", rendered[0])
        self.assertLess(rendered[0].index("Ward A"), rendered[0].index("Ward B"))
        self.assertNotIn("nan", rendered[0].lower())


if __name__ == "__main__":
    unittest.main()
