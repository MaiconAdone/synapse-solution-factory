"""Doctor: what each target needs installed before building at a client, checked here and now.

Reads config/data_engineering_policy.json -> install: Python modules, the pip command, the
system pieces (ODBC driver, MySQL 8+, the DuckDB delta extension) and, for one declared
target, whether its credential variables are set (names only, never values). Nothing is
installed or downloaded by the doctor: it prints the commands for the person to run.
"""

from __future__ import annotations

import importlib.metadata
import importlib.util
from typing import Any, Callable

ODBC_DRIVER = "ODBC Driver 18 for SQL Server"


def _module(name: str) -> dict[str, Any]:
    found = importlib.util.find_spec(name) is not None
    version = None
    if found:
        try:
            version = importlib.metadata.version({"psycopg": "psycopg", "pymysql": "PyMySQL"}.get(name, name))
        except importlib.metadata.PackageNotFoundError:
            version = "builtin"
    return {"module": name, "installed": found, "version": version}


def _odbc_driver() -> dict[str, Any]:
    try:
        import pyodbc  # noqa: PLC0415
    except ImportError:
        return {"piece": ODBC_DRIVER, "ok": False, "detail": "pyodbc missing, driver not checked"}
    drivers = list(pyodbc.drivers())
    return {"piece": ODBC_DRIVER, "ok": ODBC_DRIVER in drivers, "detail": f"installed drivers: {drivers}"}


def _delta_extension() -> dict[str, Any]:
    try:
        import duckdb  # noqa: PLC0415
    except ImportError:
        return {"piece": "duckdb delta extension", "ok": False, "detail": "duckdb missing, extension not checked"}
    connection = duckdb.connect()
    try:
        connection.execute("LOAD delta")
        return {"piece": "duckdb delta extension", "ok": True, "detail": "loaded from the local extension cache"}
    except Exception:  # noqa: BLE001
        return {"piece": "duckdb delta extension", "ok": False,
                "detail": "not in the local cache: it is downloaded on first catalog publish (INSTALL delta); offline, INSTALL delta FROM '<file>'"}
    finally:
        connection.close()


SYSTEM_CHECKS: dict[str, Callable[[], dict[str, Any]]] = {"sqlserver": _odbc_driver, "lakehouse": _delta_extension}


def check_engine(policy: dict[str, Any], engine: str) -> dict[str, Any]:
    spec = policy["install"].get(engine)
    if spec is None:
        return {"engine": engine, "ok": False, "missing": [f"no install reference for {engine}"]}
    modules = [_module(name) for name in spec["modules"]]
    system = [SYSTEM_CHECKS[engine]()] if engine in SYSTEM_CHECKS else []
    missing = [m["module"] for m in modules if not m["installed"]]
    return {
        "engine": engine,
        "ok": not missing,  # system pieces are reported; the catalog extension is optional to build
        "modules": modules,
        "missing_modules": missing,
        "pip": spec["pip"],
        "system_requirements": spec["system"],
        "system_checks": system,
        "install_now": spec["pip"] if missing else None,
    }


def doctor(policy: dict[str, Any], target: dict[str, Any] | None = None, environ: dict[str, str] | None = None) -> dict[str, Any]:
    engines = [target["engine"]] if target else [e for e in policy["build_engines"]]
    checks = [check_engine(policy, engine) for engine in engines]
    out: dict[str, Any] = {"rule": policy["install"]["rule"], "engines": checks, "ok": all(c["ok"] for c in checks)}
    if target:
        env = environ or {}
        names = [target[key] for key in ("user_env", "password_env") if target.get(key)]
        out["target"] = {"id": target["id"], "engine": target["engine"],
                         "credential_variables": {name: ("set" if env.get(name) else "missing") for name in names}}
        out["ok"] = out["ok"] and all(env.get(name) for name in names)
    return out
