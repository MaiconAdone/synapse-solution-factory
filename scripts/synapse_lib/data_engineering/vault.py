"""Data Vault 2.0 next to silver: hubs (business keys), links (relationships) and satellites (history).

Hash keys are SHA-256 over the normalized business keys (trim + upper, parts joined with ||),
computed in Python while silver is written, so every dialect stores the same keys. A null
business key becomes the zero key (ghost record). The vault is insert-only: hubs and links
get only new keys and a satellite gets a new row only when its hashdiff changes.
"""

from __future__ import annotations

import hashlib
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from scripts.synapse_lib.data_engineering.dialects import column_text

NULL_KEY = "0" * 64
VAULT_META = [("load_dts", "timestamp"), ("record_source", "text")]


def normalize(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, Decimal):
        text = format(value.normalize(), "f")
    elif isinstance(value, float):
        text = format(Decimal(str(value)).normalize(), "f")
    elif isinstance(value, (datetime, date)):
        text = value.isoformat()
    else:
        text = str(value)
    return " ".join(text.split()).upper()


def hash_key(values: list[Any]) -> str:
    if all(value is None or normalize(value) == "" for value in values):
        return NULL_KEY
    return hashlib.sha256("||".join(normalize(v) for v in values).encode("utf-8")).hexdigest()


def hashdiff(values: list[Any]) -> str:
    return hashlib.sha256("||".join(normalize(v) for v in values).encode("utf-8")).hexdigest()


def _q(name: str) -> str:
    return f'"{name}"'


def enabled(model: dict[str, Any]) -> bool:
    return bool((model.get("vault") or {}).get("enabled"))


def _hubs_in(model: dict[str, Any], table: dict[str, Any], live: list[str]) -> list[dict[str, Any]]:
    return sorted((h for h in model["vault"]["hubs"] if h["column"] in live), key=lambda h: h["name"])


def silver_extra(model: dict[str, Any], table: dict[str, Any], live: list[str]) -> list[tuple[str, str]]:
    """Hash columns staged in silver for the vault (empty when the vault is off)."""
    if not enabled(model):
        return []
    vault = model["vault"]
    out = [(f"_hk_{hub['column']}", "key") for hub in _hubs_in(model, table, live)]
    out += [(f"_lk_{link['name']}", "key") for link in vault["links"] if link["table"] == table["name"]]
    out += [(f"_hd_{sat['name']}", "key") for sat in vault["satellites"] if sat["table"] == table["name"]]
    return out


def extra_values(model: dict[str, Any], table: dict[str, Any], live: list[str], row: dict[str, Any]) -> list[str]:
    """Values for silver_extra, from the transformed silver row (by silver column name)."""
    if not enabled(model):
        return []
    vault = model["vault"]
    hubs = {h["name"]: h for h in vault["hubs"]}
    out = [hash_key([row.get(hub["column"])]) for hub in _hubs_in(model, table, live)]
    out += [hash_key([row.get(hubs[name]["column"]) for name in link["hubs"]]) for link in vault["links"] if link["table"] == table["name"]]
    out += [hashdiff([row.get(a) for a in sat["attributes"]]) for sat in vault["satellites"] if sat["table"] == table["name"]]
    return out


def vault_objects(names: Any, model: dict[str, Any], live_by_table: dict[str, list[tuple[str, str]]], load_ts: Any,
                  batch_id: str) -> list[dict[str, Any]]:
    """Tables and insert-only loads of the vault, in order: hubs, links, satellites."""
    if not enabled(model):
        return []
    d = names.dialect
    p = d.param
    vault = model["vault"]
    source = model["source"]
    stamp = d.adapt("timestamp", load_ts)
    hubs = {h["name"]: h for h in vault["hubs"]}
    out: list[dict[str, Any]] = []
    for hub in sorted(vault["hubs"], key=lambda h: h["name"]):
        col, table_q = hub["column"], names.q("vault", hub["name"])
        loads = []
        for table_name, live in sorted(live_by_table.items()):
            if col not in {name for name, _ in live}:
                continue
            silver = names.q("silver", table_name)
            loads.append((
                f'INSERT INTO {table_q} ("hk_{col}", "{col}", "load_dts", "record_source") '
                f'SELECT s."_hk_{col}", MIN({column_text(d, model, table_name, col, "s.")}), {p}, {p} FROM {silver} s '
                f'WHERE s."_batch_id" = {p} AND NOT EXISTS (SELECT 1 FROM {table_q} h WHERE h."hk_{col}" = s."_hk_{col}") GROUP BY s."_hk_{col}"',
                [stamp, f"{source}.{table_name}", batch_id]))
        out.append({"name": hub["name"], "columns": [(f"hk_{col}", "key"), (col, "text"), *VAULT_META], "loads": loads})
    for link in sorted(vault["links"], key=lambda item: item["name"]):
        table_q, silver = names.q("vault", link["name"]), names.q("silver", link["table"])
        keys = [f'hk_{hubs[name]["column"]}' for name in link["hubs"]]
        load = (f'INSERT INTO {table_q} ("lk_{link["name"]}", {", ".join(_q(k) for k in keys)}, "load_dts", "record_source") '
                f'SELECT s."_lk_{link["name"]}", {", ".join("MIN(s." + _q("_" + k) + ")" for k in keys)}, {p}, {p} FROM {silver} s '
                f'WHERE s."_batch_id" = {p} AND NOT EXISTS (SELECT 1 FROM {table_q} l WHERE l."lk_{link["name"]}" = s."_lk_{link["name"]}") '
                f'GROUP BY s."_lk_{link["name"]}"')
        out.append({"name": link["name"], "columns": [(f"lk_{link['name']}", "key"), *((k, "key") for k in keys), *VAULT_META],
                    "loads": [(load, [stamp, f"{source}.{link['table']}", batch_id])]})
    for sat in sorted(vault["satellites"], key=lambda item: item["name"]):
        table_q, silver = names.q("vault", sat["name"]), names.q("silver", sat["table"])
        hk = f'hk_{hubs[sat["hub"]]["column"]}'
        types = dict(live_by_table.get(sat["table"], []))
        attrs = sat["attributes"]
        quoted = ", ".join(f'"{a}"' for a in attrs)
        load = (f'INSERT INTO {table_q} ("{hk}", "load_dts", "hashdiff", "record_source"{", " + quoted if attrs else ""}) '
                f'SELECT s."_{hk}", {p}, s."_hd_{sat["name"]}", {p}{"".join(", MIN(s." + _q(a) + ")" for a in attrs)} FROM {silver} s '
                f'WHERE s."_batch_id" = {p} AND NOT EXISTS (SELECT 1 FROM {table_q} x WHERE x."{hk}" = s."_{hk}" '
                f'AND x."hashdiff" = s."_hd_{sat["name"]}" AND x."load_dts" = (SELECT MAX(y."load_dts") FROM {table_q} y WHERE y."{hk}" = s."_{hk}")) '
                f'GROUP BY s."_{hk}", s."_hd_{sat["name"]}"')
        out.append({"name": sat["name"], "columns": [(hk, "key"), ("load_dts", "timestamp"), ("hashdiff", "key"), ("record_source", "text"),
                                                     *((a, types.get(a, "text")) for a in attrs)],
                    "loads": [(load, [stamp, f"{source}.{sat['table']}", batch_id])]})
    return out


def unique_problems(target: Any, model: dict[str, Any]) -> list[str]:
    if not enabled(model):
        return []
    vault, bad = model["vault"], []
    hubs = {h["name"]: h for h in vault["hubs"]}
    for hub in vault["hubs"]:
        total, keys = target.query(f'SELECT COUNT(*), COUNT(DISTINCT "hk_{hub["column"]}") FROM {target.q("vault", hub["name"])}')[0]
        if total != keys:
            bad.append(f"{hub['name']}: {total} rows, {keys} hash keys")
    for link in vault["links"]:
        total, keys = target.query(f'SELECT COUNT(*), COUNT(DISTINCT "lk_{link["name"]}") FROM {target.q("vault", link["name"])}')[0]
        if total != keys:
            bad.append(f"{link['name']}: {total} rows, {keys} hash keys")
    for sat in vault["satellites"]:
        hk = f'hk_{hubs[sat["hub"]]["column"]}'
        dup = target.query(f'SELECT COUNT(*) FROM (SELECT "{hk}" FROM {target.q("vault", sat["name"])} GROUP BY "{hk}", "load_dts", "hashdiff" HAVING COUNT(*) > 1) z')[0][0]
        if dup:
            bad.append(f"{sat['name']}: {dup} duplicated versions")
    return bad


def integrity_problems(target: Any, model: dict[str, Any], batch_id: str, live_by_table: dict[str, list[tuple[str, str]]]) -> list[str]:
    if not enabled(model):
        return []
    vault, bad, p = model["vault"], [], target.dialect.param
    hubs = {h["name"]: h for h in vault["hubs"]}

    def orphans(sql: str, params: list[Any] | None = None) -> int:
        return int(target.query(sql, params)[0][0] or 0)

    for hub in vault["hubs"]:
        col = hub["column"]
        for table_name, live in live_by_table.items():
            if col in {name for name, _ in live}:
                n = orphans(f'SELECT COUNT(*) FROM {target.q("silver", table_name)} s LEFT JOIN {target.q("vault", hub["name"])} h '
                            f'ON h."hk_{col}" = s."_hk_{col}" WHERE s."_batch_id" = {p} AND h."hk_{col}" IS NULL', [batch_id])
                if n:
                    bad.append(f"{table_name}: {n} silver row(s) without {hub['name']}")
    for link in vault["links"]:
        for name in link["hubs"]:
            key = f'hk_{hubs[name]["column"]}'
            n = orphans(f'SELECT COUNT(*) FROM {target.q("vault", link["name"])} l LEFT JOIN {target.q("vault", name)} h ON h."{key}" = l."{key}" WHERE h."{key}" IS NULL')
            if n:
                bad.append(f"{link['name']}: {n} key(s) missing in {name}")
    for sat in vault["satellites"]:
        key = f'hk_{hubs[sat["hub"]]["column"]}'
        n = orphans(f'SELECT COUNT(*) FROM {target.q("vault", sat["name"])} x LEFT JOIN {target.q("vault", sat["hub"])} h ON h."{key}" = x."{key}" WHERE h."{key}" IS NULL')
        if n:
            bad.append(f"{sat['name']}: {n} row(s) without {sat['hub']}")
    return bad


def counts(target: Any, model: dict[str, Any]) -> list[str]:
    if not enabled(model):
        return []
    vault = model["vault"]
    names = [h["name"] for h in vault["hubs"]] + [link["name"] for link in vault["links"]] + [s["name"] for s in vault["satellites"]]
    return [f"{name}={target.query('SELECT COUNT(*) FROM ' + target.q('vault', name))[0][0]}" for name in sorted(names)]
