"""DDL guard: every statement the engine sends to the target is checked here first.

Writes happen only inside the project schemas of the run environment and the meta
schema; DROP TABLE only in dev and only on objects the engine created; DROP VIEW (views
hold no data) in any environment, also only on objects the engine created; ALTER TABLE
only to add one empty column to a table the engine created; some verbs
are forbidden everywhere. The guard reads the SQL text itself, so it does not trust the
generator that produced it.
"""

from __future__ import annotations

import re
from typing import Any


class GuardRejected(PermissionError):
    pass


ADD_COLUMN = re.compile(r'ALTER TABLE (?:"[^"]+"\."[^"]+"|"[^"]+"|`[^`]+`(?:\.`[^`]+`)?) ADD "[A-Za-z0-9_]+" [A-Z0-9]+(?: PRECISION)?(?:\((?:MAX|\d+(?:,\d+)?)\))?')
QUOTED = re.compile(r'"[^"]*"|\'(?:[^\']|\'\')*\'')


class DdlGuard:
    def __init__(self, policy: dict[str, Any], dialect: Any, allowed_schemas: set[str], env: str, owned: set[str]) -> None:
        rules = policy["ddl_guard"]
        self.allowed = [verb.upper() for verb in rules["allowed_verbs"]]
        self.dev_only = [verb.upper() for verb in rules["dev_only_verbs"]]
        self.own_only = [verb.upper() for verb in rules.get("own_object_verbs", [])]
        self.forbidden = [verb.upper() for verb in rules["forbidden_everywhere"]]
        self.dialect = dialect
        self.allowed_schemas = allowed_schemas
        self.env = env
        self.owned = owned  # qualified names created by the engine (from the meta schema)

    def check(self, sql: str) -> str:
        text = " ".join(sql.split())
        upper = text.upper()
        bare = " ".join(QUOTED.sub(" ", text).upper().split())  # identifiers and literals removed
        for verb in self.forbidden:
            if re.search(rf"\b{re.escape(verb)}\b", bare):
                raise GuardRejected(f"forbidden statement: {verb}")
        verb = next((v for v in self.dev_only + self.own_only + self.allowed if upper.startswith(v)), None)
        if verb is None and upper.startswith("COPY ") and " FROM STDIN" in upper:
            verb = "COPY FROM STDIN"
        if verb is None:
            raise GuardRejected(f"statement not allowed: {text[:40]}")
        if verb == "ALTER TABLE" and not ADD_COLUMN.fullmatch(text):
            raise GuardRejected("ALTER TABLE only adds one empty column")
        if ";" in QUOTED.sub("", text).rstrip(";"):
            raise GuardRejected("multiple statements are not allowed")
        if verb == "CREATE SCHEMA":
            schema = self.dialect.schema_of_create(text)
            if schema not in self.allowed_schemas:
                raise GuardRejected(f"schema outside the project: {schema}")
            return sql
        objects = self.dialect.referenced_objects(text)
        if not objects:
            raise GuardRejected("statement must reference project objects explicitly")
        for schema, name in objects:
            if schema not in self.allowed_schemas:
                raise GuardRejected(f"object outside the project schemas of {self.env}: {schema}.{name}")
        if verb in self.dev_only or verb in self.own_only:
            if verb in self.dev_only and self.env != "dev":
                raise GuardRejected(f"{verb} is allowed only in dev")
            target = objects[0]
            if f"{target[0]}.{target[1]}" not in self.owned:
                raise GuardRejected(f"{verb} only on objects created by the engine: {target[0]}.{target[1]}")
        return sql
