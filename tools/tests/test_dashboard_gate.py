import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dashboard_gate import ReportingAnalyzer, check_csv_schemas
import notebook_gate


class DashboardGateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def notebook(self, name, *sources):
        path = self.root / name
        path.write_text(json.dumps({
            "cells": [{"cell_type": "code", "source": source.splitlines(keepends=True)} for source in sources],
        }), encoding="utf-8")
        return path

    def test_catches_missing_pandas_sort_and_row_columns_in_html_generators(self):
        findings = []
        analyzer = ReportingAnalyzer({"gold_scorecard": frozenset({"department", "readmission_rate"})}, findings)
        analyzer.run(self.notebook(
            "05_dashboard.ipynb",
            "df = spark.read.format('delta').table('gold_scorecard').toPandas()",
            "html = ''.join(str(r['absent_metric']) for _, r in df.sort_values('performance_rank').iterrows())",
        ))
        self.assertTrue(any("performance_rank" in finding[3] for finding in findings))
        self.assertTrue(any("absent_metric" in finding[3] for finding in findings))

    def test_tracks_sql_view_and_collected_row_across_notebooks(self):
        findings = []
        analyzer = ReportingAnalyzer({"gold_accounts": frozenset({"account_id", "mrr_usd"})}, findings)
        analyzer.run(self.notebook("04_reporting_views.ipynb",
                                    'spark.sql("CREATE OR REPLACE VIEW summary AS SELECT SUM(mrr_usd) AS total_mrr FROM gold_accounts")'))
        analyzer.run(self.notebook("05_dashboard.ipynb",
                                    'row = spark.sql("SELECT * FROM summary").collect()[0]\nprint(row["wrong_total"])'))
        self.assertTrue(any("wrong_total" in finding[3] for finding in findings))

    def test_reports_direct_missing_column_in_reporting_view(self):
        findings = []
        analyzer = ReportingAnalyzer({"gold_accounts": frozenset({"account_id"})}, findings)
        analyzer.run(self.notebook("04_reporting_views.ipynb",
                                    'spark.sql("CREATE OR REPLACE VIEW summary AS SELECT missing FROM gold_accounts")'))
        self.assertTrue(any("missing" in finding[3] for finding in findings))

    def test_unknown_dynamic_schema_is_not_reported_as_a_proven_failure(self):
        findings = []
        analyzer = ReportingAnalyzer({}, findings)
        analyzer.run(self.notebook("05_dashboard.ipynb",
                                    'df = spark.sql(dynamic_query).toPandas()\nprint(df["runtime_column"])\n'))
        self.assertEqual(findings, [])

    def test_reports_dashboard_syntax_error(self):
        findings = []
        ReportingAnalyzer({}, findings).run(self.notebook("05_dashboard.ipynb", "html = f'{broken'"))
        self.assertEqual(len(findings), 1)
        self.assertIn("syntax error", findings[0][3])

    def test_numeric_csv_contract_catches_decimal_text_in_integer_field(self):
        path = self.notebook("01_bronze_ingest.ipynb",
                             'schema = StructType([StructField("mrr", IntegerType(), True)])\n'
                             'df = spark.read.schema(schema).csv(f"{RAW_PATH}/accounts.csv")')
        (self.root / "accounts.csv").write_text("mrr\n1636.0\n109.5\n42\n", encoding="utf-8")
        findings = []
        check_csv_schemas(path, self.root, findings)
        self.assertEqual(len(findings), 1)
        self.assertIn("2 values incompatible", findings[0][3])
        self.assertIn("schema.mrr", findings[0][3])

    def test_actual_healthcare_source_with_removed_column_fails_gate(self):
        directory = notebook_gate.DEMOS_DIR / "healthcare"
        gold = notebook_gate.Analyzer(notebook_gate.csv_headers(directory / "data"))
        for name in notebook_gate.SHORTCUT_NOTEBOOKS:
            gold.run_notebook(str(directory / name), Path(name).name)
        notebook = json.loads((directory / "notebooks" / "05_dashboard.ipynb").read_text(encoding="utf-8"))
        for cell in notebook["cells"]:
            cell["source"] = [
                line.replace("['readmission_rate', 'department']", "'performance_rank'")
                for line in cell.get("source", [])
            ]
        path = self.root / "05_dashboard.ipynb"
        path.write_text(json.dumps(notebook), encoding="utf-8")
        findings = []
        ReportingAnalyzer(gold.tables, findings).run(path)
        self.assertTrue(any("performance_rank" in finding[3] for finding in findings))

    def test_actual_technology_original_integer_schema_fails_gate(self):
        directory = notebook_gate.DEMOS_DIR / "technology"
        notebook = json.loads((directory / "notebooks" / "01_bronze_ingest.ipynb").read_text(encoding="utf-8"))
        replaced = False
        for cell in notebook["cells"]:
            lines = []
            for line in cell.get("source", []):
                if '"mrr_usd"' in line and "DoubleType()" in line:
                    line = line.replace("DoubleType()", "IntegerType()")
                    replaced = True
                lines.append(line)
            cell["source"] = lines
        self.assertTrue(replaced)
        path = self.root / "01_bronze_ingest.ipynb"
        path.write_text(json.dumps(notebook), encoding="utf-8")
        findings = []
        check_csv_schemas(path, directory / "data", findings)
        self.assertTrue(any("2000 values incompatible" in finding[3] for finding in findings))


if __name__ == "__main__":
    unittest.main()
