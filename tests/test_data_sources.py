from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from team_harness.data_sources import catalog, read_metric
from team_harness.report import ReportError


class DataSourcesTest(TestCase):
    def test_two_databases_and_unknown_pair(self):
        with TemporaryDirectory() as folder:
            path = Path(folder)
            settings = {}
            env = {"HARNESS_DATA_CATALOG": str(path / "catalog.json")}
            for source, metric, value in (("flights", "tickets", 120), ("hotels", "room_nights", 42)):
                database = path / f"{source}.sqlite"
                with closing(sqlite3.connect(database)) as connection:
                    connection.execute("CREATE TABLE report (day TEXT, metric INTEGER)")
                    connection.execute("INSERT INTO report VALUES (?, ?)", ("2026-12-05", value))
                    connection.commit()
                env[source] = str(database)
                settings[source] = {
                    "driver": "sqlite", "connection_env": source, "description": source,
                    "metrics": {metric: {"relation": "report", "date_column": "day",
                                         "value_column": "metric", "description": metric}},
                }
            (path / "catalog.json").write_text(json.dumps(settings))
            with patch.dict(os.environ, env, clear=True):
                day = "2026-12-05"
                self.assertEqual([entry["source"] for entry in catalog()], ["flights", "hotels"])
                self.assertNotIn("connection_env", json.dumps(catalog()))
                self.assertEqual(read_metric({"source": "flights", "metric": "tickets", "date": day})["value"], 120)
                self.assertEqual(read_metric({"source": "hotels", "metric": "room_nights", "date": day})["value"], 42)
                self.assertEqual(read_metric({"source": "hotels", "metric": "room_nights",
                                              "date": "2026-12-06"})["status"], "no_data")
                with self.assertRaises(ReportError) as error:
                    read_metric({"source": "flights", "metric": "room_nights", "date": day})
                self.assertEqual(error.exception.status, 400)

    def test_sum_uses_compact_dates_and_preserves_no_data(self):
        with TemporaryDirectory() as folder:
            path = Path(folder)
            database = path / "flights.sqlite"
            with closing(sqlite3.connect(database)) as connection:
                connection.execute("CREATE TABLE report (dt TEXT, row_type TEXT, business_type TEXT, n INTEGER)")
                connection.executemany("INSERT INTO report VALUES (?, ?, ?, ?)", [
                    ("20261206", "data", "issue", 15),
                    ("20261206", "data", "issue", 30),
                    ("20261206", "coverage", "issue", 1000),
                    ("20261206", "data", "refund", 99),
                    ("20261205", "data", "issue", 7),
                ])
                connection.commit()
            config_path = path / "catalog.json"
            config_path.write_text(json.dumps({
                "flights": {
                    "driver": "sqlite",
                    "connection_env": "FLIGHTS_DB",
                    "metrics": {
                        "tickets": {
                            "relation": "report", "date_column": "dt", "value_column": "n",
                            "aggregate": "sum", "date_format": "compact",
                            "filters": {"row_type": "data", "business_type": "issue"},
                        },
                    },
                },
            }), encoding="utf-8")
            env = {"HARNESS_DATA_CATALOG": str(config_path), "FLIGHTS_DB": str(database)}
            with patch.dict(os.environ, env):
                arguments = {"source": "flights", "metric": "tickets", "date": "2026-12-06"}
                self.assertEqual(read_metric(arguments)["value"], 45)
                self.assertEqual(read_metric({**arguments, "date": "2026-12-07"})["status"], "no_data")
