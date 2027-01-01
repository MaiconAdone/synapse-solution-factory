"""Demo source in the test database: writes and removes only the demo schemas."""

from __future__ import annotations

from typing import Any

from scripts.synapse_lib.demo.data import TABLES


class DemoDatabaseError(ValueError):
    pass


class DemoDatabase:
    """`connection` is a DB-API connection to the SQL Server test database."""

    def __init__(self, connection: Any, policy: dict[str, Any], owned: set[str]) -> None:
        self.connection = connection
        self.source, self.marker = policy["source_schema"], policy["marker_table"]
        self.owned = {self.source, *owned}  # exact names: no pattern ever decides what is removed

    def _rows(self, sql: str, *params: Any) -> list[Any]:
        cursor = self.connection.cursor()
        cursor.execute(sql, *params)
        return cursor.fetchall() if cursor.description else []

    def present(self) -> list[str]:
        return [row[0] for row in self._rows("SELECT name FROM sys.schemas ORDER BY name") if row[0] in self.owned]

    def marked(self) -> bool:
        return bool(self._rows("SELECT 1 FROM information_schema.tables WHERE table_schema = ? AND table_name = ?", self.source, self.marker))

    def create(self, data: dict[str, list[tuple[Any, ...]]]) -> dict[str, int]:
        if self.present():
            raise DemoDatabaseError(f"these schemas already exist: {', '.join(self.present())}")
        self._rows(f"CREATE SCHEMA [{self.source}]")
        self._rows(f"CREATE TABLE [{self.source}].[{self.marker}] (note VARCHAR(80))")
        self._rows(f"INSERT INTO [{self.source}].[{self.marker}] VALUES ('invented data, created by synapse_demo.py')")
        for table, columns in TABLES.items():
            self._rows(f"CREATE TABLE [{self.source}].[{table}] ({', '.join(f'{name} {kind}' for name, kind in columns)})")
            cursor = self.connection.cursor()
            cursor.fast_executemany = True
            cursor.executemany(f"INSERT INTO [{self.source}].[{table}] VALUES ({','.join('?' * len(columns))})", data[table])
        self.connection.commit()
        return {table: len(data[table]) for table in TABLES}

    def drop(self) -> list[str]:
        present = self.present()
        if present and not self.marked():
            raise DemoDatabaseError(f"{', '.join(present)} exist without the demo marker {self.source}.{self.marker}; nothing was removed")
        for schema in sorted(present, key=lambda name: name == self.source):  # the marker goes last
            for name, table in self._rows("SELECT f.name, t.name FROM sys.foreign_keys f JOIN sys.tables t ON t.object_id = f.parent_object_id "
                                          "WHERE SCHEMA_NAME(t.schema_id) = ?", schema):
                self._rows(f"ALTER TABLE [{schema}].[{table}] DROP CONSTRAINT [{name}]")
            for name, kind in self._rows("SELECT name, type FROM sys.objects WHERE SCHEMA_NAME(schema_id) = ? AND type IN ('U','V') ORDER BY type DESC", schema):
                self._rows(f"DROP {'VIEW' if kind.strip() == 'V' else 'TABLE'} [{schema}].[{name}]")
            self._rows(f"DROP SCHEMA [{schema}]")
        self.connection.commit()
        return present
