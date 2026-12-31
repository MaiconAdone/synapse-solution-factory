"""Structural profile of a client database: keys, grain, relationships, cardinality and dependencies.

Reads only: constraints come from the database catalog and every guess is checked with
aggregate queries over the whole table (guarded SELECTs). Names suggest, values decide:
a relationship is trusted only when the child values exist in the parent. The result
carries names and counts, never row values, and stays a proposal until the data owner
declares it in config/data_sources.json. Limits: config/data_quality_policy.json#structure.
"""

from __future__ import annotations

import itertools
import re
from datetime import date, datetime
from typing import Any

LOB_TYPES = ("ntext", "clob", "blob", "image", "xml", "json", "binary", "bytea", "lob")
REAL_TYPES = ("float", "real", "double", "money")
DECIMAL = re.compile(r"(?:decimal|numeric|number)\s*\(\s*\d+\s*,\s*[1-9]")


def tokens(name: str) -> list[str]:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name)
    return [part for part in re.split(r"[^a-z0-9]+", spaced.lower()) if part]


class StructureProfiler:
    """Fed table by table by DataQualityProfiler (rows stay in memory only during the call)."""

    def __init__(self, connector: Any, policy: dict[str, Any], constraints: list[dict[str, Any]]) -> None:
        self.connector, self.engine = connector, connector.engine
        self.rules = policy["structure"]
        self.id_words = set(self.rules["id_words"])
        self.declared: dict[str, list[str]] = connector.source.get("primary_keys", {})
        self.constraints = constraints
        self.tables: dict[str, dict[str, Any]] = {}
        self.queries = 0
        self.notes: list[str] = []

    # --- helpers ---------------------------------------------------------------------------
    def _count(self, sql: str, what: str) -> int | None:
        """One aggregate; None when the budget ended or the database refused (the note says which)."""
        if self.queries >= self.rules["max_queries"]:
            note = f"limite de {self.rules['max_queries']} consultas atingido: parte das verificacoes nao rodou"
            if note not in self.notes:
                self.notes.append(note)
            return None
        self.queries += 1
        try:
            rows = self.connector.run_query(sql).rows
            return int(rows[0][0] or 0) if rows else None
        except Exception as error:  # noqa: BLE001 - driver errors differ per engine; a failed check must not stop the profile
            self.notes.append(f"nao verificado ({type(error).__name__}): {what}")
            try:
                self.connector.close()  # a timeout can leave the connection unusable; the next query reopens it
            except Exception:  # noqa: BLE001
                self.connector._connection = None
            return None

    def _distinct(self, table: str, columns: list[str]) -> int | None:
        names = ", ".join(self.engine.quote(c) for c in columns)
        return self._count(f"SELECT COUNT(*) AS n FROM (SELECT DISTINCT {names} FROM {self.engine.quote_table(table)}) q", f"{table}: {' + '.join(columns)}")

    def _id_like(self, name: str) -> bool:
        parts = tokens(name)
        return bool(parts) and bool({parts[0], parts[-1]} & self.id_words)

    def _sequence(self, name: str) -> bool:
        """Line numbers inside a parent (item, parcela): part of a key, never a measure."""
        return bool(set(tokens(name)) & set(self.rules["sequence_words"]))

    @staticmethod
    def _date_step(values: list[Any]) -> str:
        parsed = []
        for value in values:
            try:
                parsed.append(value if isinstance(value, (date, datetime)) else datetime.fromisoformat(str(value).replace("Z", "+00:00")))
            except ValueError:
                return "dia"
        if any(isinstance(v, datetime) and (v.hour or v.minute or v.second) for v in parsed):
            return "instante"
        return "mes" if len(parsed) > 1 and all(v.day == 1 for v in parsed) else "dia"

    # --- one table: keys, grain, dependencies ------------------------------------------------
    def add_table(self, table: str, columns: list[dict[str, Any]], stats: dict[str, dict[str, Any]], row_count: int,
                  rows: list[list[Any]], index: dict[str, int], conventional: list[str]) -> dict[str, Any]:
        info: dict[str, Any] = {"table": table, "rows": row_count, "keys": [], "near_keys": [], "dependencies": [], "columns": {}}
        self.tables[table] = info
        for column in columns:
            name, kind = column["column"], stats[column["column"]]
            declared_type = str(column.get("type", "")).lower()
            values = [row[index[name]] for row in rows if name in index and row[index[name]] is not None]
            is_date = kind["kind"] == "date" or kind.get("parsed_as") == "date"
            real = any(t in declared_type for t in REAL_TYPES) or bool(DECIMAL.search(declared_type)) or (
                kind["kind"] == "numeric" and any(float(v) % 1 for v in values if isinstance(v, (int, float)) or type(v).__name__ == "Decimal"))
            info["columns"][name] = {
                "family": "date" if is_date else "number" if kind["kind"] == "numeric" else "text",
                "distinct": kind.get("distinct"), "null_rate": kind.get("null_rate"), "sensitive": bool(column.get("sensitive")),
                "id_like": self._id_like(name), "measure": real or (kind["kind"] == "numeric" and not self._id_like(name) and not self._sequence(name)),
                "lob": any(t in declared_type for t in LOB_TYPES) or (declared_type == "text" and self.engine.name == "sqlserver") or (kind.get("avg_length") or 0) > self.rules["max_key_text_length"],
                **({"step": self._date_step(values)} if is_date and values else {}),
            }
        self._short_texts(info)
        self._keys(info, rows, index, conventional)
        self._dependencies(info, rows, index)
        info["grain"] = self._grain(info)
        return info

    def _short_texts(self, info: dict[str, Any]) -> None:
        """Codes are often TEXT columns, which the quality step does not count: one aggregate per table for the short ones."""
        names = [c for c, s in info["columns"].items() if s["distinct"] is None and s["family"] == "text" and not s["lob"]]
        if not names or self.queries >= self.rules["max_queries"]:
            return
        self.queries += 1
        parts = ", ".join(f"COUNT(DISTINCT {self.engine.quote(c)}) AS d_{i}" for i, c in enumerate(names))
        try:
            row = self.connector.run_query(f"SELECT {parts} FROM {self.engine.quote_table(info['table'])}").rows[0]
        except Exception as error:  # noqa: BLE001 - see _count
            self.notes.append(f"nao verificado ({type(error).__name__}): textos curtos de {info['table']}")
            return
        for name, value in zip(names, row):
            info["columns"][name]["distinct"] = int(value)

    def _keys(self, info: dict[str, Any], rows: list[list[Any]], index: dict[str, int], conventional: list[str]) -> None:
        table, total, columns = info["table"], info["rows"], info["columns"]

        def add(names: list[str], origin: str, repeated: int = 0) -> None:
            known = [set(k["columns"]) for k in info["keys"]]
            if set(names) not in known:
                entry = {"columns": names, "origin": origin, "repeated": repeated}
                info["near_keys" if repeated else "keys"].append(entry)

        def verified(names: list[str], origin: str) -> None:
            found = columns[names[0]]["distinct"] if len(names) == 1 else self._distinct(table, names)
            add(names, origin, max(0, total - found) if found is not None else 0)

        if self.declared.get(table) and all(c in columns for c in self.declared[table]):
            verified(list(self.declared[table]), "declared")
        for item in self.constraints:
            if item["table"] == table and item["kind"] in {"PK", "UQ"} and all(c in columns for c in item["columns"]):
                nullable = item["kind"] == "UQ" and any(columns[c]["null_rate"] for c in item["columns"])
                if not nullable:
                    add(item["columns"], "database_primary_key" if item["kind"] == "PK" else "database_unique")
        if total < self.rules["min_rows"]:
            return
        singles = [c for c, s in columns.items() if s["distinct"] == total and not s["lob"] and s["family"] != "date" and (not s["measure"] or c in conventional)]
        for name in sorted(singles, key=lambda c: (c not in conventional, not columns[c]["id_like"])):
            if len(info["keys"]) < self.rules["max_keys"] and (columns[name]["id_like"] or name in conventional or not info["keys"]):
                add([name], "data")
        if info["keys"] or info["near_keys"]:
            return
        tolerance = 1 - self.rules["near_key_repeated_rate"]
        likely = [c for c, s in columns.items() if (c in conventional or s["id_like"]) and s["family"] != "date" and (s["distinct"] or 0) >= total * tolerance]
        if likely:  # the key exists and has repeated or empty values: a defect, not a composite grain
            name = max(likely, key=lambda c: (c in conventional, columns[c]["distinct"]))
            add([name], "data", total - columns[name]["distinct"])
            return
        if total > self.rules["max_rows_composite"]:
            self.notes.append(f"{table}: {total} linhas, acima do limite para procurar chave composta")
            return
        self._composite(info, rows, index, add, tolerance)

    def _composite(self, info: dict[str, Any], rows: list[list[Any]], index: dict[str, int], add: Any, tolerance: float) -> None:
        total, columns = info["rows"], info["columns"]
        usable = [c for c, s in columns.items() if c in index and not s["sensitive"] and not s["lob"] and not s["measure"] and (s["distinct"] or 0) > 1]
        usable.sort(key=lambda c: (not (columns[c]["id_like"] or self._sequence(c)), columns[c]["family"] != "date", -(columns[c]["distinct"] or 0)))
        usable = usable[: self.rules["max_key_candidates"]]
        for size in range(2, self.rules["max_key_columns"] + 1):
            found = False
            for combo in itertools.combinations(usable, size):
                possible = 1
                for name in combo:
                    possible *= columns[name]["distinct"]
                if possible < total * tolerance:
                    continue
                sample = {tuple(str(row[index[c]]) for c in combo) for row in rows}
                if len(sample) < len(rows) * tolerance:
                    continue  # already repeats in the sample: no need to ask the database
                distinct = self._distinct(info["table"], list(combo))
                if distinct is not None and distinct >= total * tolerance:
                    add(list(combo), "data", total - distinct)
                    found = found or distinct == total
            del info["near_keys"][1:]
            if found:
                info["near_keys"].clear()
                info["keys"].sort(key=lambda k: not any(self._sequence(c) for c in k["columns"]))  # pedido + item is a better grain than pedido + produto
                del info["keys"][self.rules["max_keys"]:]
                return  # smallest size wins: a bigger key would only repeat it
            if info["near_keys"]:
                return

    def _dependencies(self, info: dict[str, Any], rows: list[list[Any]], index: dict[str, int]) -> None:
        """A -> B: each value of A always has the same B (hierarchy, or attribute that belongs to another table)."""
        columns, limit = info["columns"], self.rules["max_dependencies"]
        if len(rows) < self.rules["min_rows"]:
            return
        repeated = self.rules["min_rows_per_value"]
        left = [c for c, s in columns.items() if c in index and not s["sensitive"] and not s["lob"] and s["family"] != "date" and (s["id_like"] or s["family"] == "text")
                and 1 < (s["distinct"] or 0) <= info["rows"] / repeated]
        right = [c for c, s in columns.items() if c in index and not s["sensitive"] and not s["lob"] and s["family"] == "text" and (s["distinct"] or 0) > 1 and not s["null_rate"]]
        for a in sorted(left, key=lambda c: not columns[c]["id_like"]):
            for b in right:
                if len(info["dependencies"]) >= limit:
                    return
                if a == b or columns[b]["distinct"] > columns[a]["distinct"]:
                    continue
                seen: dict[str, str] = {}
                if any(seen.setdefault(str(r[index[a]]), str(r[index[b]])) != str(r[index[b]]) for r in rows if r[index[a]] is not None):
                    continue
                extra = 1 if columns[a]["null_rate"] else 0
                distinct = self._distinct(info["table"], [a, b])
                if distinct is not None and distinct <= columns[a]["distinct"] + extra:
                    info["dependencies"].append({"from": a, "to": b, "kind": "attribute_of_entity" if columns[a]["id_like"] else "hierarchy"})

    def _grain(self, info: dict[str, Any]) -> dict[str, Any]:
        best = (info["keys"] or info["near_keys"] or [None])[0]
        if best is None:
            return {"columns": [], "text": "granularidade nao identificada: nenhuma combinacao de colunas identifica a linha", "confidence": "none"}
        dates = [c for c in best["columns"] if info["columns"][c]["family"] == "date"]
        text = "uma linha por " + " + ".join(best["columns"])
        if dates:
            text += f" (historico: repete por {info['columns'][dates[0]].get('step', 'dia')})"
        if len(best["columns"]) > 1 and best["origin"] == "data" and len(info["keys"]) > 1:
            text += " (tambem unica: " + "; ".join(" + ".join(k["columns"]) for k in info["keys"][1:]) + ")"
        if best["repeated"]:
            text += f", com {best['repeated']} linhas repetidas ou sem chave"
        confidence = "high" if best["origin"].startswith("database") or best["origin"] == "declared" or len(best["columns"]) == 1 else "medium"
        return {"columns": best["columns"], "text": text, "confidence": "low" if best["repeated"] else confidence}

    # --- between tables -----------------------------------------------------------------------
    def _name_match(self, child: str, parent: str, key: str) -> bool:
        from scripts.synapse_lib.data_quality.profiler import plurals  # noqa: PLC0415 - profiler imports this module

        parts = tokens(child)
        base = "_".join(p for p in parts if p not in self.id_words)
        table = "_".join(tokens(parent.split(".")[-1]))
        table = re.sub(r"^(?:tb|tbl|tab|dim|cad)_", "", table)
        generic = not [p for p in tokens(key) if p not in self.id_words]
        return bool(base) and (table in plurals(base) or base in plurals(table) or (not generic and child.lower() == key.lower()))

    def relationships(self) -> list[dict[str, Any]]:
        """Database foreign keys, then candidates by name and by value, each measured on the whole table."""
        found: list[dict[str, Any]] = []
        fixed = {(i["table"], i["columns"][0]) for i in self.constraints if i["kind"] == "FK" and len(i["columns"]) == 1}
        for item in self.constraints:
            if item["kind"] == "FK" and len(item["columns"]) == 1 and item["table"] in self.tables and item["ref_table"] in self.tables:
                measured = self._measure(item["table"], item["columns"][0], item["ref_table"], item["ref_columns"][0])
                found.append({**measured, "origin": "database", "confidence": "high"})
        parents = [(t, k["columns"][0]) for t, info in self.tables.items() for k in [*info["keys"], *info["near_keys"]] if len(k["columns"]) == 1]
        for table, info in self.tables.items():
            for name, column in info["columns"].items():
                if (table, name) in fixed or column["family"] == "date" or column["lob"] or not column["distinct"]:
                    continue
                options = [(p, k) for p, k in parents if p != table and self.tables[p]["columns"][k]["family"] == column["family"]]
                named = [(p, k) for p, k in options if self._name_match(name, p, k)]
                own_key = info["keys"] and info["keys"][0]["columns"] == [name]
                if column["measure"] and not named:
                    continue
                tried = [self._measure(table, name, p, k) for p, k in named]
                good = [r for r in tried if (r["match_rate"] or 0) >= self.rules["match_rate_medium"]]
                for relation in good:
                    relation.update(origin="name_and_values", confidence="high" if relation["match_rate"] >= self.rules["match_rate_high"] else "medium")
                for relation in tried:
                    if relation not in good:
                        relation.update(origin="name_only", confidence="rejected" if relation["match_rate"] is not None else "unverified")
                found += tried
                if named or own_key or not column["id_like"] or column["distinct"] < self.rules["min_values_without_name"]:
                    continue
                for parent, key in options[: self.rules["max_parents_by_value"]]:
                    if column["distinct"] <= (self.tables[parent]["columns"][key]["distinct"] or 0):
                        relation = self._measure(table, name, parent, key)
                        if relation["match_rate"] == 1:
                            found.append({**relation, "origin": "values_only", "confidence": "low"})  # small sequential ids match by chance
        return found

    def _measure(self, child: str, fk: str, parent: str, pk: str) -> dict[str, Any]:
        quote, own, other = self.engine.quote, self.tables[child], self.tables[parent]
        column = own["columns"][fk]
        matched = self._count(
            f"SELECT COUNT(DISTINCT c.{quote(fk)}) AS n FROM {self.engine.quote_table(child)} c "
            f"WHERE EXISTS (SELECT 1 FROM {self.engine.quote_table(parent)} p WHERE p.{quote(pk)} = c.{quote(fk)})", f"{child}.{fk} -> {parent}.{pk}")
        distinct, filled = column["distinct"] or 0, round(own["rows"] * (1 - (column["null_rate"] or 0)))
        parents = other["columns"][pk]["distinct"] or 0
        return {
            "from": f"{child}.{fk}", "to": f"{parent}.{pk}",
            "match_rate": None if matched is None or not distinct else round(matched / distinct, 4),
            "cardinality": "1:1" if distinct and distinct == own["rows"] else "N:1",
            "optional": bool(column["null_rate"]),
            "rows_per_parent": round(filled / distinct, 2) if distinct else None,
            "parents_used": None if matched is None or not parents else round(matched / parents, 4),
        }

    def report(self) -> dict[str, Any]:
        relations = self.relationships()
        self.notes += [f"chave estrangeira composta {i['table']} ({' + '.join(i['columns'])}) -> {i['ref_table']}: conferir a mao"
                       for i in self.constraints if i["kind"] == "FK" and len(i["columns"]) > 1]
        trusted = [r for r in relations if r["confidence"] in {"high", "medium"}]
        outgoing: dict[str, set[str]] = {}
        incoming: set[str] = set()
        for relation in trusted:
            table, column = relation["from"].rsplit(".", 1)
            outgoing.setdefault(table, set()).add(column)
            incoming.add(relation["to"].rsplit(".", 1)[0])
        tables = []
        for name, info in self.tables.items():
            key = set(info["grain"]["columns"])
            links = outgoing.get(name, set())
            measures = [c for c, s in info["columns"].items() if s["measure"]]
            dated = any(s["family"] == "date" for s in info["columns"].values())
            if len(links) >= 2 and len(key) >= 2 and key <= links and not measures:
                role = "ponte (N:N)"
            elif links and (name not in incoming or (dated and measures)):
                role = "fato ou evento"
            elif name in incoming:
                role = "cadastro (dimensao)"
            else:
                role = "sem ligacao confirmada"
            tables.append({"table": name, "rows": info["rows"], "role": role, "grain": info["grain"], "keys": info["keys"],
                           "sequence": [c for c in info["columns"] if self._sequence(c)],
                           "near_keys": info["near_keys"], "dependencies": info["dependencies"]})
        return {
            "tables": tables, "relationships": relations,
            "declare": {"primary_keys": {t["table"]: t["keys"][0]["columns"] for t in tables if t["keys"]},
                        "relationships": [{"from": r["from"], "to": r["to"]} for r in trusted]},
            "queries": self.queries, "notes": self.notes,
        }
