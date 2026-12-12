"""Configured daily metrics from read-only database connections."""

from contextlib import closing
from datetime import date
from decimal import Decimal
import importlib
import json
import os
from pathlib import Path
import re
import sqlite3

from .report import ReportError


QUERY_TOOL = {
    "type": "function",
    "name": "query_daily_metric",
    "description": "Read a daily metric from a configured data source in the server catalog.",
    "strict": True,
    "parameters": {
        "type": "object",
        "properties": {
            "source": {"type": "string"},
            "metric": {"type": "string"},
            "date": {"type": "string"},
        },
        "required": ["source", "metric", "date"],
        "additionalProperties": False,
    },
}


def catalog():
    path = os.getenv("HARNESS_DATA_CATALOG")
    if not path:
        return []
    try:
        sources = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(sources, dict):
            raise ValueError
        result = []
        for source, settings in sources.items():
            metrics = settings["metrics"]
            if not isinstance(metrics, dict) or not isinstance(settings["description"], str):
                raise ValueError
            entry = {"source": source, "description": settings["description"], "metrics": []}
            for metric, config in metrics.items():
                if not isinstance(config["description"], str):
                    raise ValueError
                entry["metrics"].append({"metric": metric, "description": config["description"]})
            result.append(entry)
        return result
    except (AttributeError, KeyError, TypeError, ValueError, OSError) as error:
        raise ReportError(503, "invalid data catalog configuration") from error


def sql_identifier(value, quote, *, qualified=False):
    parts = value.split(".") if qualified else [value]
    if any(not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", part) for part in parts):
        raise ValueError("invalid configured SQL identifier")
    return ".".join(f"{quote}{part}{quote}" for part in parts)


def read_metric(arguments):
    if set(arguments) != {"source", "metric", "date"} or not all(
        isinstance(value, str) for value in arguments.values()
    ):
        raise ReportError(400, "provide source, metric and date as strings")
    day = arguments["date"]
    try:
        if date.fromisoformat(day).isoformat() != day:
            raise ValueError
    except ValueError as error:
        raise ReportError(400, "metric date must be YYYY-MM-DD") from error

    path = os.getenv("HARNESS_DATA_CATALOG")
    if not path:
        raise ReportError(503, "data catalog is not configured")
    try:
        sources = json.loads(Path(path).read_text(encoding="utf-8"))
        settings = sources.get(arguments["source"], {})
        metric = settings.get("metrics", {}).get(arguments["metric"])
        if metric is None:
            raise ReportError(400, "source and metric pair is not registered")
        driver = settings["driver"]
        connection_info = os.getenv(settings["connection_env"])
        if not connection_info:
            raise ReportError(503, "database connection is not configured")
        quote, marker = ("`", "%s") if driver == "mysql" else ('"', "%s")
        if driver == "sqlite":
            marker = "?"
        relation = sql_identifier(metric["relation"], quote, qualified=True)
        day_column = sql_identifier(metric["date_column"], quote)
        value_column = sql_identifier(metric["value_column"], quote)
        select = f"SELECT {value_column}"
        where = [f"{day_column} = {marker}"]
        date_format = metric.get("date_format", "iso")
        if date_format not in ("iso", "compact"):
            raise ValueError("unsupported metric date format")
        values = [day.replace("-", "") if date_format == "compact" else day]
        filters = metric.get("filters", {})
        if not isinstance(filters, dict) or any(not isinstance(value, str) for value in filters.values()):
            raise ValueError("metric filters must be a mapping of columns to strings")
        for field, value in filters.items():
            where.append(f"{sql_identifier(field, quote)} = {marker}")
            values.append(value)
        aggregate = metric.get("aggregate")
        if aggregate is not None:
            if aggregate != "sum":
                raise ValueError("unsupported metric aggregation")
            select = f"SELECT SUM({value_column})"
        sql = f"{select} FROM {relation} WHERE {' AND '.join(where)}"
        # A date with no matches should behave like the grouped report query.
        sql += " HAVING COUNT(*) > 0" if aggregate == "sum" else " LIMIT 2"
    except (AttributeError, KeyError, TypeError, ValueError, OSError) as error:
        raise ReportError(503, "invalid data source configuration") from error

    if driver == "sqlite":
        connect = sqlite3.connect
        parameters = {"database": Path(connection_info).resolve().as_uri() + "?mode=ro", "uri": True, "timeout": 5}
        db_errors = (sqlite3.Error,)
    elif driver in ("postgresql", "mysql"):
        try:
            module = importlib.import_module("psycopg" if driver == "postgresql" else "pymysql")
        except ImportError as error:
            raise ReportError(503, "install the driver for the configured database") from error
        connect = module.connect
        db_errors = (module.Error, ValueError, TypeError)
        if driver == "postgresql":
            parameters = {"conninfo": connection_info, "connect_timeout": 5,
                          "options": "-c statement_timeout=5000 -c default_transaction_read_only=on"}
        else:
            try:
                parameters = json.loads(connection_info)
                if not isinstance(parameters, dict) or set(parameters) - {
                    "host", "port", "user", "password", "database", "ssl_ca", "ssl_disabled"
                }:
                    raise ValueError
                ssl_disabled = parameters.get("ssl_disabled", False)
                if type(ssl_disabled) is not bool or (ssl_disabled and parameters.get("ssl_ca")):
                    raise ValueError
                if parameters.get("ssl_ca"):
                    parameters.update(ssl_verify_cert=True, ssl_verify_identity=True)
                parameters.update(connect_timeout=5, read_timeout=5, write_timeout=5)
            except (ValueError, TypeError) as error:
                raise ReportError(503, "invalid MySQL connection configuration") from error
    else:
        raise ReportError(503, "unsupported database driver")

    try:
        with closing(connect(**parameters)) as connection:
            with closing(connection.cursor()) as cursor:
                if driver == "mysql":
                    cursor.execute("START TRANSACTION READ ONLY")
                cursor.execute(sql, tuple(values))
                rows = cursor.fetchmany(2)
    except db_errors as error:
        raise ReportError(502, "database connection or metric query failed") from error

    if len(rows) > 1:
        raise ReportError(502, "configured metric has multiple rows for that date")
    value = rows[0][0] if rows else None
    if isinstance(value, Decimal):
        value = str(value)
    elif value is not None and type(value) not in (int, float):
        raise ReportError(502, "configured metric must return a number")
    return {**arguments, "status": "found" if rows else "no_data", "value": value}
