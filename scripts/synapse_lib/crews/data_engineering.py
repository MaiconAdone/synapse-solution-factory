"""Data engineering crew: evidence of each step and the specialists' analyses.

Everything here reads artifacts of the project folder (workdir): quality reports,
advice, the data model, runs and gate validations. Analyses carry statistics,
names and decisions only - never row values - so they can feed an LLM briefing.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from scripts.synapse_lib.data_engineering.design import model_hash
from scripts.synapse_lib.data_engineering.structure_watch import advice_changes, redesign_command, review_model


def _json(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows


class Workspace:
    """Paths and artifacts of one project folder, using that folder's own policies."""

    def __init__(self, workdir: Path, params: dict[str, str]) -> None:
        self.workdir = workdir
        self.params = params
        de_policy = _json(workdir / "config" / "data_engineering_policy.json") or {}
        quality_policy = _json(workdir / "config" / "data_quality_policy.json") or {}
        self.models_dir = workdir / de_policy.get("project_files", {}).get("models_dir", "config/data_models")
        outputs = de_policy.get("outputs", {})
        self.de_dir = workdir / outputs.get("dir", "artifacts/data_engineering")
        self.runs_path = workdir / outputs.get("runs", "artifacts/data_engineering/runs.jsonl")
        self.halt_path = workdir / outputs.get("halt", "artifacts/data_engineering/HALT")
        self.served_dir = workdir / outputs.get("served", "artifacts/data_engineering/served")
        self.reports_dir = workdir / quality_policy.get("reports_dir", "artifacts/data_quality")

    # --- artifacts -------------------------------------------------------------------------
    def quality_report(self) -> dict[str, Any] | None:
        source = self.params.get("source")
        if not source:
            return None
        found = sorted((self.reports_dir / source).glob("*/quality_report.json"))
        return _json(found[-1]) if found else None

    def advice(self) -> dict[str, Any] | None:
        source = self.params.get("source")
        return _json(self.de_dir / "advice" / f"{source}.json") if source else None

    def model(self) -> dict[str, Any] | None:
        name = self.params.get("model")
        return _json(self.models_dir / f"{name}.json") if name else None

    def last_validation(self, env: str = "dev") -> dict[str, Any] | None:
        model = self.model()
        if model is None:
            return None
        current = model_hash(model)
        run_ids = {r.get("run_id") for r in _jsonl(self.runs_path) if r.get("project") == model.get("project") and r.get("env") == env}
        validations = [v for v in _jsonl(self.de_dir / "validations.jsonl")
                       if v.get("run_id") in run_ids and v.get("model_hash") == current]
        return validations[-1] if validations else None

    def served(self) -> dict[str, Any] | None:
        """Receipt of the dataset served from the last validated run in dev; an older one is out of date."""
        receipt = _json(self.served_dir / f"{self.params.get('model')}.json")
        validation = self.last_validation() or {}
        return receipt if receipt and validation.get("passed") and receipt.get("run_id") == validation.get("run_id") else None

    def source_changes(self) -> dict[str, list[str]]:
        """What changed in the source since the model was designed or confirmed."""
        return review_model(self.reports_dir, self.model())

    def missing_input(self, kind: str) -> str | None:
        """The crew never overwrites a model a person confirmed: it asks for the new design."""
        model = self.model()
        return redesign_command(model) if kind == "model" and model and self.source_changes()["breaking"] else None

    def halted(self) -> bool:
        return self.halt_path.exists()

    # --- evidence ----------------------------------------------------------------------------
    def evidence(self, kind: str) -> bool:
        if kind == "quality_report":
            return self.quality_report() is not None
        if kind == "structure_profile":
            return "structure" in (self.quality_report() or {})  # reports from before the structural profile run again
        if kind == "advice":
            return self.advice() is not None and not advice_changes(self.quality_report(), self.advice())
        if kind == "model":
            return self.model() is not None and not self.source_changes()["breaking"]
        if kind == "model_confirmed":
            return (self.model() or {}).get("status") == "confirmed" and not any(self.source_changes().values())
        if kind == "dev_validated":
            return bool((self.last_validation() or {}).get("passed")) and not any(self.source_changes().values())
        if kind == "served_dataset":  # a vault without star schema has nothing to serve
            return (self.served() is not None and not any(self.source_changes().values())) or (self.evidence("dev_validated") and not (self.model() or {}).get("star"))
        raise ValueError(f"unknown evidence {kind}")


# --- analyses: one per specialist --------------------------------------------------------------
def analyse(kind: str, ws: Workspace) -> dict[str, Any]:
    return ANALYSES[kind](ws)


def _profile(ws: Workspace) -> dict[str, Any]:
    report = ws.quality_report()
    if report is None:
        return {"summary": ["Sem relatorio de QA da fonte ainda."], "facts": {}, "decisions": []}
    summary = report.get("summary", {})
    tables = [{"table": t.get("table"), "rows": t.get("row_count"), "score": t.get("score"), "band": t.get("band"),
               "issues": len(t.get("issues", []))} for t in report.get("tables", [])]
    worst = sorted((t for t in tables if t["score"] is not None), key=lambda t: t["score"])[:5]
    lines = [f"{summary.get('tables', len(tables))} tabelas, nota media {summary.get('average_score')}, "
             f"{summary.get('critical_issues', 0)} problemas criticos e {summary.get('high_issues', 0)} altos."]
    lines += [f"{t['table']}: nota {t['score']} ({t['band']}), {t['rows']} linhas, {t['issues']} problemas" for t in worst]
    decisions = [f"Tratar ou aceitar os problemas de {name} antes de construir." for name in summary.get("tables_needing_attention", [])]
    return {"summary": lines, "facts": {"summary": summary, "tables": tables}, "decisions": decisions}


def _structure(ws: Workspace) -> dict[str, Any]:
    structure = (ws.quality_report() or {}).get("structure")
    if not structure:
        return {"summary": ["Sem perfil da estrutura ainda."], "facts": {}, "decisions": []}
    tables = structure["tables"]
    unknown = [t["table"] for t in tables if not t["grain"]["columns"]]
    lines = [f"{len(tables)} tabelas; granularidade identificada em {len(tables) - len(unknown)}."]
    lines += [f"{t['table']} ({t['role']}): {t['grain']['text']}" for t in tables[:20]]
    lines += [f"{t['table']}: {d['from']} determina {d['to']}" for t in tables for d in t["dependencies"]][:10]
    lines += structure["notes"][:5]
    decisions = [f"Confirmar a granularidade de {t['table']}: {t['grain']['text']}." for t in tables if t["grain"]["confidence"] == "medium"][:10]
    decisions += [f"{t['table']}: a chave {' + '.join(k['columns'])} tem {k['repeated']} linhas repetidas ou vazias; decidir qual vale." for t in tables for k in t["near_keys"]][:10]
    decisions += [f"Informar o que identifica uma linha de {name}." for name in unknown[:10]]
    declared = {name: key for name, key in structure["declare"]["primary_keys"].items()}
    if declared:
        decisions.append("Declarar as chaves confirmadas em primary_keys da fonte (config/data_sources.json).")
    return {"summary": lines, "facts": {"tables": [{k: t[k] for k in ("table", "role", "grain", "keys", "near_keys")} for t in tables], "primary_keys": declared},
            "decisions": decisions}


def _relationships(ws: Workspace) -> dict[str, Any]:
    report = ws.quality_report()
    if report is None:
        return {"summary": ["Sem relatorio de QA: os relacionamentos saem do perfil."], "facts": {}, "decisions": []}
    relations = report.get("catalog", {}).get("relationships", [])
    declared = [r for r in relations if r.get("origin") in {"declared", "database"}]
    inferred = [r for r in relations if r.get("origin") not in {"declared", "database"}]
    measured = {(r["from"], r["to"]): r for r in (report.get("structure") or {}).get("relationships", [])}
    rejected = [r for r in measured.values() if r["confidence"] == "rejected"]
    chance = [r for r in measured.values() if r["confidence"] == "low"]

    def proof(relation: dict[str, Any]) -> str:
        found = measured.get((relation["from"], relation["to"]))
        if not found or found["match_rate"] is None:
            return "valores nao conferidos"
        return f"{found['match_rate']:.1%} dos valores existem no pai, {found['cardinality']}, {found['rows_per_parent']} linhas por pai"

    orphans = [{"table": t.get("table"), "column": i.get("column"), "detail": i.get("detail")}
               for t in report.get("tables", []) for i in t.get("issues", []) if i.get("code") == "orphan_foreign_keys"]
    related = {r["from"].rsplit(".", 1)[0] for r in relations} | {r["to"].rsplit(".", 1)[0] for r in relations}
    isolated = sorted(str(t.get("table")) for t in report.get("tables", []) if t.get("table") not in related)
    lines = [f"{len(declared)} relacionamentos declarados e {len(inferred)} encontrados no perfil; {len(orphans)} com orfaos."]
    lines += [f"inferido: {r['from']} -> {r['to']} ({proof(r)})" for r in inferred[:10]]
    lines += [f"descartado: {r['from']} -> {r['to']} (o nome sugere, mas so {r['match_rate']:.1%} dos valores existem no pai)" for r in rejected[:5]]
    lines += [f"possivel coincidencia: {r['from']} -> {r['to']} (valores batem, o nome nao)" for r in chance[:5]]
    lines += [f"orfaos: {o['table']}.{o['column']} ({o['detail']})" for o in orphans[:5]]
    if isolated:
        lines.append(f"tabelas sem relacionamento: {', '.join(isolated[:10])}")
    decisions = [f"Confirmar {r['from']} -> {r['to']} e declarar em relationships da fonte." for r in inferred[:10]]
    decisions += [f"Decidir o tratamento dos orfaos de {o['table']}.{o['column']} (a carga usa a chave -1)." for o in orphans[:5]]
    return {"summary": lines, "facts": {"declared": declared, "inferred": inferred, "orphans": orphans, "isolated": isolated},
            "decisions": decisions}


def _advice(ws: Workspace) -> dict[str, Any]:
    advice = ws.advice()
    if advice is None:
        return {"summary": ["Sem orientacao de arquitetura ainda."], "facts": {}, "decisions": []}
    platform = advice.get("platform", {})
    recommended = advice.get("recommended") or []
    patterns = [r.get("pattern") for r in recommended if isinstance(r, dict)] if isinstance(recommended, list) else [recommended]
    lines = [f"Padrao recomendado: {' + '.join(map(str, patterns)) or '-'}; plataforma: {platform.get('recommended')} ({platform.get('target_engine')})."]
    lines += [f"evidencia: {item}" for item in (platform.get("evidence") or [])[:4]] if isinstance(platform.get("evidence"), list) else []
    targets = (_json(ws.workdir / "config" / "data_targets.json") or {}).get("targets", []) if ws.params.get("target") else []
    lines += [f"destino aprovado {t['id']}: {t.get('engine')}" for t in targets if t.get("id") == ws.params.get("target")]
    decisions = [] if ws.params.get("target") else ["Escolher o destino aprovado em config/data_targets.json (parametro --target)."]
    return {"summary": lines, "facts": {"recommended": recommended, "platform": platform, "profile": advice.get("profile")},
            "decisions": decisions}


def _model(ws: Workspace) -> dict[str, Any]:
    model = ws.model()
    if model is None:
        return {"summary": ["Sem modelo de dados ainda."], "facts": {}, "decisions": []}
    star = model.get("star") or {}
    facts = star.get("facts") or ([star["fact"]] if star.get("fact") else [])
    dims = star.get("dimensions", [])
    lines = [f"Modelo {model.get('project')} ({model.get('status')}): {len(model.get('tables', []))} tabelas na Silver, "
             f"{len(facts)} fato(s), {len(dims)} dimensoes, {len(model.get('marts', []))} marts, vault "
             f"{'ligado' if (model.get('vault') or {}).get('enabled') else 'desligado'}."]
    lines += [f"fato {f.get('name')}: medidas {', '.join(map(str, f.get('measures', []))) or '-'}; data {f.get('date') or '-'}" for f in facts[:5]]
    if star.get("grain"):
        lines.append(f"grao: {star['grain']}")
    lines += [f"cabecalho {f['header']['table']}: {f['header']['reason']}" for f in facts[:5] if f.get("header")]
    lines += [f"dimensao {d.get('name')} (SCD {d.get('scd', 1)}): {d.get('reason')}" for d in dims[:12]]
    hierarchies = (model.get("proposals") or {}).get("hierarchies", [])
    decisions = [] if model.get("status") == "confirmed" else [
        "Confirmar o grao de cada fato.", "Confirmar dimensoes, poda de colunas, marts e vault (refine no chat)."]
    decisions += [f"{f.get('name')} ficou sem data: sem ela nao ha analise por periodo; conferir a tabela que tem a data." for f in facts[:5] if not f.get("date")]
    decisions += [f"Hierarquia sugerida: {h.get('child')} -> {h.get('parent')} (refine --snowflake)." for h in hierarchies[:5]]
    changes = ws.source_changes()
    lines[1:1] = [f"a fonte mudou: {c}" for c in [*changes["breaking"], *changes["review"]][:10]]
    if changes["breaking"]:
        decisions.insert(0, f"O modelo usa o que nao existe mais na fonte: desenhar de novo (a versao atual e guardada) com {redesign_command(model)}")
    return {"summary": lines, "facts": {"status": model.get("status"), "fact_tables": facts, "dimensions": dims,
                                        "marts": model.get("marts", []), "hierarchies": hierarchies}, "decisions": decisions}


def _loads(ws: Workspace) -> dict[str, Any]:
    model = ws.model()
    if model is None:
        return {"summary": ["Sem modelo: as propostas de carga saem do desenho."], "facts": {}, "decisions": []}
    rows = []
    for table in model.get("tables", []):
        proposal = table.get("load_proposal") or {}
        rows.append({"table": table.get("name"), "current": (table.get("load") or {"mode": "full"}).get("mode"),
                     "proposal": proposal.get("mode"), "watermark": proposal.get("watermark"), "why": proposal.get("why")})
    pending = [r for r in rows if r["proposal"] and r["proposal"] != r["current"]]
    lines = [f"{len(rows)} tabelas; {len(pending)} com proposta de carga diferente da atual."]
    lines += [f"{r['table']}: {r['current']} -> proposta {r['proposal']}"
              f"{' por ' + str(r['watermark']) if r['watermark'] else ''} ({r['why']})" for r in pending[:10]]
    lines.append("Jobs: o agendador so mostra o comando (synapse_de.py schedule); quem cria a tarefa e o usuario.")
    decisions = [f"Aceitar a carga de {r['table']}: synapse_de.py refine --project {model.get('project')} --load {r['table']}=proposal"
                 for r in pending[:10]]
    return {"summary": lines, "facts": {"loads": rows}, "decisions": decisions}


def _approval(ws: Workspace) -> dict[str, Any]:
    model = ws.model()
    if model is None:
        return {"summary": ["Sem modelo para aprovar."], "facts": {}, "decisions": []}
    changed = ws.source_changes()
    if model.get("status") == "confirmed" and any(changed.values()):
        found = [*changed["breaking"], *changed["review"]]
        return {"summary": ["A confirmacao venceu: a estrutura da fonte mudou.", *found[:10]], "facts": {"status": "review", "source_changes": changed},
                "decisions": ["Ver se a mudanca afeta grao, medidas ou dimensoes e confirmar o modelo de novo (coluna com outro tipo pede novo desenho)."]}
    if model.get("status") == "confirmed":
        return {"summary": [f"Modelo confirmado por {model.get('confirmed_by')}."], "facts": {"status": "confirmed"}, "decisions": []}
    return {"summary": ["Modelo em rascunho: a construcao espera a confirmacao de uma pessoa."], "facts": {"status": model.get("status")},
            "decisions": ["Revisar o modelo e confirmar (aprovacao humana)."]}


def _build(ws: Workspace) -> dict[str, Any]:
    validation = ws.last_validation()
    if validation is None:
        return {"summary": ["Nenhuma construcao em dev validada para a versao atual do modelo."], "facts": {}, "decisions": []}
    failed = [g for g in validation.get("gates", []) if not g.get("passed")]
    lines = [f"Ultima construcao em dev {validation.get('run_id')}: {'passou' if validation.get('passed') else 'falhou'} nos portoes "
             f"({len(validation.get('gates', [])) - len(failed)}/{len(validation.get('gates', []))})."]
    stopped = next((str(g.get("detail")).removeprefix("run not built: ") for g in failed if str(g.get("detail")).startswith("run not built: ")), None)
    if stopped:  # one cause, not one line per gate
        return {"summary": [*lines, f"A carga parou: {stopped}"], "decisions": ["Resolver a causa da parada e construir de novo."],
                "facts": {"run_id": validation.get("run_id"), "passed": False, "failed_gates": [g.get("gate") for g in failed]}}
    lines += [f"falhou {g.get('gate')}: {g.get('detail')}" for g in failed[:6]]
    return {"summary": lines, "facts": {"run_id": validation.get("run_id"), "passed": validation.get("passed"),
                                        "failed_gates": [g.get("gate") for g in failed]},
            "decisions": [f"Corrigir {g.get('gate')} antes de promover." for g in failed[:6]]}


def _served(ws: Workspace) -> dict[str, Any]:
    receipt = ws.served()
    if receipt is None:
        why = "O modelo nao tem fato para publicar." if ws.model() and not (ws.model() or {}).get("star") else "O dataset do DW ainda nao foi publicado na camada curada."
        return {"summary": [why], "facts": {}, "decisions": []}
    period, totals = receipt["period"], receipt["totals"]
    lines = [f"{receipt['dataset']} publicado em datasets/curated (versao {receipt['version']}), igual ao DW: " + ", ".join(f"{k} {v:,.2f}" for k, v in totals.items()) + ".",
             f"colunas: {', '.join(receipt['columns'])}"]
    decisions = [f"{c['rows']} linha(s) concentram {c['share']:.0%} do total de {name}: confirmar com o dono se sao erro de digitacao na origem antes de usar esse total."
                 for name, c in (receipt.get("concentrated") or {}).items()]
    summary = receipt.get("summary") or {}
    if summary.get("dataset"):
        lines.append(f"{summary['dataset']}: todo o historico ({summary['records']} linhas do DW, de {summary['first']} a {summary['last']}) em {summary['rows']} linhas por mes e categoria, igual ao DW (para indicadores e painel).")
        if summary["left_out"]:
            decisions.append(f"Fora do resumo por terem valores demais: {', '.join(summary['left_out'])}. Confirmar com o dono se alguma precisa aparecer no painel.")
        if receipt.get("lines_refused"):
            lines.append("sem dataset linha a linha: um mes sozinho passa do limite da camada curada; modelos que precisam das linhas pedem um mart.")
    if not period["complete"]:
        lines.append(f"periodo: desde {period['since']}, {period['rows_served']} de {period['rows_in_warehouse']} linhas (limite da camada curada).")
        if not summary.get("dataset"):
            decisions.append(f"Os KPIs vao cobrir so desde {period['since']}: confirmar o periodo com o dono do negocio.")
    customers = receipt.get("customers") or {}
    if customers.get("dataset"):
        lines.append(f"{customers['dataset']}: {customers['customers']} clientes, um por linha, com todo o historico ate {customers['last_sale']} (para segmentar clientes).")
        if customers["without_customer"]["rows"]:
            lines.append(f"{customers['without_customer']['rows']} linhas de venda sem cliente ({customers['without_customer']['total']:,.2f}) ficam fora do resumo por cliente.")
        if not customers["orders_by"]:
            decisions.append("O fato nao tem numero de pedido: no resumo por cliente, cada linha do fato conta como um pedido. Confirmar com o dono do negocio.")
    elif customers.get("skipped"):
        lines.append(f"sem resumo por cliente: {customers['skipped']}.")
    periods = receipt.get("periods") or {}
    if periods.get("dataset"):
        unit = "meses completos" if periods["frequency"] == "month" else "semanas completas"
        lines.append(f"{periods['dataset']}: {periods['periods']} {unit}, de {periods['first']} a {periods['last']} (para prever vendas).")
        if periods["open_periods"]["periods"]:
            lines.append(f"{int(periods['open_periods']['periods'])} periodo(s) incompleto(s) fora da serie ({periods['open_periods']['total']:,.2f}).")
        if periods["empty_periods"]:
            decisions.append(f"{periods['empty_periods']} periodo(s) sem nenhuma venda entraram como zero: confirmar se a empresa parou ou se faltam dados.")
        if periods["after_load"]["rows"]:
            decisions.append(f"{int(periods['after_load']['rows'])} linhas de venda com data depois da carga ({periods['after_load']['total']:,.2f}) ficaram fora da serie: corrigir na fonte.")
    elif periods.get("skipped"):
        lines.append(f"sem vendas por periodo: {periods['skipped']}.")
    return {"summary": lines, "facts": {k: receipt.get(k) for k in ("dataset", "version", "totals", "period", "customers", "periods")}, "decisions": decisions}


def _review(ws: Workspace) -> dict[str, Any]:
    model, validation = ws.model(), ws.last_validation()
    report = ws.quality_report() or {}
    critical = (report.get("summary") or {}).get("critical_issues", 0)
    ready = bool(model and model.get("status") == "confirmed" and validation and validation.get("passed")) and not any(ws.source_changes().values())
    lines = [f"Modelo {'confirmado' if model and model.get('status') == 'confirmed' else 'nao confirmado'}; "
             f"dev {'validado' if validation and validation.get('passed') else 'sem validacao aprovada'}; "
             f"{critical} problemas criticos de QA na fonte."]
    lines.append("Pronto para pedir a promocao para staging." if ready else "Ainda nao esta pronto para staging.")
    decisions = ["Pedir ao aprovador a promocao para staging (aprovacao humana)."] if ready else []
    if critical:
        decisions.append("Registrar a decisao sobre os problemas criticos de QA antes de staging.")
    return {"summary": lines, "facts": {"ready_for_staging": ready, "critical_issues": critical}, "decisions": decisions}


EVIDENCE = {"quality_report", "structure_profile", "advice", "model", "model_confirmed", "dev_validated", "served_dataset"}
ANALYSES = {
    "profile": _profile,
    "structure": _structure,
    "relationships": _relationships,
    "advice": _advice,
    "model": _model,
    "loads": _loads,
    "approval": _approval,
    "build": _build,
    "served": _served,
    "review": _review,
}
