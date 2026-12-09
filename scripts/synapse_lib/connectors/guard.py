"""SQL guard for read-only access: one SELECT/WITH statement, no write or admin
keywords, only allowlisted tables, named parameters bound per driver paramstyle.

The guard is the first of three read-only layers (guard -> read-only session ->
read-only database login, see config/data_sources_policy.json). Standard library only.
"""

from __future__ import annotations

import fnmatch
import re
from typing import Any

IDENTIFIER = re.compile(r"^[A-Za-z_][\w$#]*(\.[A-Za-z_][\w$#]*){0,2}$")
NAMED_PARAM = re.compile(r"(?<![:\w]):([A-Za-z_]\w*)")


class QueryRejected(ValueError):
    pass


def _strip_strings_and_comments(sql: str) -> str:
    """Blank out string literals and comments (same length, so positions still match the original)."""
    out, i, n = [], 0, len(sql)
    while i < n:
        two = sql[i:i + 2]
        if two == "--":
            end = sql.find("\n", i)
            stop = n if end < 0 else end
            out.append(" " * (stop - i))
            i = stop
        elif two == "/*":
            end = sql.find("*/", i + 2)
            if end < 0:
                raise QueryRejected("unterminated comment")
            out.append(" " * (end + 2 - i))
            i = end + 2
        elif sql[i] in "'\"`[":
            closing = {"'": "'", '"': '"', "`": "`", "[": "]"}[sql[i]]
            j = i + 1
            while j < n:
                if sql[j] == closing:
                    if closing in "'\"" and j + 1 < n and sql[j + 1] == closing:  # escaped quote
                        j += 2
                        continue
                    break
                j += 1
            if j >= n:
                raise QueryRejected("unterminated literal")
            literal = sql[i:j + 1]
            # Quoted identifiers keep their content (table checks need it); string literals are blanked.
            out.append(literal if closing in '"`]' else "'" + " " * (len(literal) - 2) + "'")
            i = j + 1
        else:
            out.append(sql[i])
            i += 1
    return "".join(out)


def _unquote(identifier: str) -> str:
    return re.sub(r'["`\[\]]', "", identifier)


def referenced_tables(code: str) -> set[str]:
    """Tables after FROM/JOIN (and comma lists), minus CTE names and subqueries."""
    code = re.sub(r"\b(EXTRACT|TRIM|SUBSTRING|OVERLAY|POSITION)\s*\([^()]*\)", " ", code, flags=re.IGNORECASE)
    ctes = {name.lower() for name in re.findall(r"(?:\bWITH\s+|,\s*)([A-Za-z_]\w*)\s+AS\s*\(", code, re.IGNORECASE)}
    tables: set[str] = set()
    for match in re.finditer(r"\b(?:FROM|JOIN)\s+((?:[\w$#\"`\[\]]+(?:\.[\w$#\"`\[\]]+)*)(?:\s*,\s*[\w$#\"`\[\]]+(?:\.[\w$#\"`\[\]]+)*)*)", code, re.IGNORECASE):
        for part in match.group(1).split(","):
            name = _unquote(part.strip())
            if name and name.lower() not in ctes and name.upper() not in {"LATERAL", "DUAL"}:
                tables.add(name)
    return tables


def table_allowed(table: str, allowed: list[str]) -> bool:
    name = _unquote(table).lower()
    return any(fnmatch.fnmatchcase(name, pattern.lower()) for pattern in allowed)


class QueryGuard:
    def __init__(self, rules: dict[str, Any]) -> None:
        self.first = {keyword.upper() for keyword in rules["allowed_first_keywords"]}
        self.forbidden = {keyword.upper() for keyword in rules["forbidden_keywords"]}
        self.require_allowlist = bool(rules.get("tables_must_be_allowlisted", True))

    def check(self, sql: str, allowed_tables: list[str]) -> str:
        """Return the normalized SQL or raise QueryRejected with the reason."""
        if not sql or not sql.strip():
            raise QueryRejected("empty query")
        code = _strip_strings_and_comments(sql).strip()
        statements = [part for part in code.split(";") if part.strip()]
        if len(statements) != 1:
            raise QueryRejected("exactly one statement is allowed")
        code = statements[0].strip()
        first = re.match(r"[A-Za-z]+", code)
        if not first or first.group(0).upper() not in self.first:
            raise QueryRejected(f"query must start with {sorted(self.first)}")
        words = {word.upper() for word in re.findall(r"[A-Za-z_][\w$#]*", code)}
        blocked = sorted(words & self.forbidden)
        if blocked:
            raise QueryRejected(f"forbidden keywords: {', '.join(blocked)}")
        if self.require_allowlist:
            tables = referenced_tables(code)
            if not tables:
                raise QueryRejected("query must read at least one allowlisted table")
            denied = sorted(table for table in tables if not table_allowed(table, allowed_tables))
            if denied:
                raise QueryRejected(f"tables not allowlisted: {', '.join(denied)}")
        return sql.strip().rstrip(";").strip()


def check_identifier(table: str, allowed_tables: list[str]) -> str:
    if not IDENTIFIER.match(table or ""):
        raise QueryRejected(f"invalid table identifier: {table!r}")
    if not table_allowed(table, allowed_tables):
        raise QueryRejected(f"table not allowlisted: {table}")
    return table


def bind_parameters(sql: str, params: dict[str, Any], paramstyle: str) -> tuple[str, Any]:
    """Convert :name placeholders (outside literals) to the driver paramstyle."""
    names: list[str] = []
    code = _strip_strings_and_comments(sql)
    spans = [(m.start(), m.end(), m.group(1)) for m in NAMED_PARAM.finditer(code)]
    missing = sorted({name for _, _, name in spans} - set(params))
    if missing:
        raise QueryRejected(f"missing parameters: {', '.join(missing)}")
    if paramstyle == "named":
        return sql, {name: params[name] for _, _, name in spans}
    marker = "?" if paramstyle == "qmark" else "%s"
    pieces, last = [], 0
    # Format-style drivers treat % as a directive: literal % in the query is doubled.
    escape = (lambda text: text.replace("%", "%%")) if paramstyle == "format" else (lambda text: text)
    for start, end, name in spans:
        pieces.append(escape(sql[last:start]))
        pieces.append(marker)
        names.append(name)
        last = end
    pieces.append(escape(sql[last:]))
    return "".join(pieces), tuple(params[name] for name in names)
