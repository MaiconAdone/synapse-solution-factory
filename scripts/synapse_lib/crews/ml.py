"""ML crew: evidence of each step and the specialists' analyses.

Reads only artifacts of the project folder (workdir) through MlProject: curated dataset
manifests, ml/model_spec.json, the evaluation, the approval and the outputs. Analyses
carry metrics and column names - never rows.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from scripts.synapse_lib.ml_workflow import MlError, MlProject
from scripts.synapse_lib.column_names import behavior, series


ADR = "config/business_solution_analysis.json"


def default_params(workdir: Path, params: dict[str, str]) -> dict[str, str]:
    """Fill what the project already decided: the ML task from the ADR and the only curated dataset.

    The target column is never guessed: supervised problems still need --label confirmed in chat.
    """
    defaults: dict[str, str] = {}
    if not params.get("label") and not params.get("task"):
        try:
            adr = json.loads((workdir / ADR).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            adr = {}
        task = (adr.get("ml_task") or {}).get("task")
        if task in ("clustering", "anomaly", "association", "forecasting"):
            defaults["task"] = task
    if not params.get("dataset"):
        found = [d for d in Workspace(workdir, params).curated() if not d["model_output"]]
        customers = [d["dataset"] for d in found if d["per_customer"]]
        periods = sorted((d for d in found if d["per_period"]), key=lambda d: str(d["created_at"]))
        task = params.get("task") or defaults.get("task")
        if task == "clustering" and customers:
            names = customers  # groups of customers need one row per customer
        elif task == "forecasting" and periods:
            names = [periods[-1]["dataset"]]  # the latest: weekly becomes monthly when the history grows
        else:
            names = [d["dataset"] for d in found if not d["per_customer"] and not d["per_period"] and not d["summary"]]
        if len(names) == 1:
            defaults["dataset"] = names[0]
    return defaults


class Workspace:
    def __init__(self, workdir: Path, params: dict[str, str]) -> None:
        self.workdir = workdir
        self.params = params
        self.project = MlProject(workdir)
        self.curated_dir = self.project.store.base / self.project.policy["data"]["layer"]

    # --- artifacts -------------------------------------------------------------------------
    def curated(self) -> list[dict[str, Any]]:
        found = []
        if self.curated_dir.is_dir():
            for folder in sorted(p for p in self.curated_dir.iterdir() if p.is_dir() and not p.name.startswith(".")):
                try:
                    manifest = self.project.store.manifest(self.project.policy["data"]["layer"], folder.name)
                except ValueError:
                    continue
                found.append({"dataset": folder.name, "version": manifest["version"], "rows": manifest.get("rows"),
                              "columns": manifest.get("columns"), "created_at": manifest.get("created_at"), "per_customer": bool(behavior(manifest)), "per_period": bool(series(manifest)),
                              "summary": bool((manifest.get("source") or {}).get("summary")),
                              "published": [(t.get("model_id"), parent.get("version")) for t in manifest.get("transformations") or [] for parent in manifest.get("parents") or []],
                              "model_output": any(str(t.get("step", "")).startswith("ml_") for t in manifest.get("transformations") or [])})
        return found

    def spec(self) -> dict[str, Any] | None:
        try:
            return self.project.spec()
        except MlError:
            return None

    def evaluation(self) -> dict[str, Any] | None:
        try:
            return self.project.evaluation() if self.spec() else None
        except ValueError:
            return None

    def approval(self) -> dict[str, Any] | None:
        try:
            return self.project.approval() if self.spec() else None
        except ValueError:
            return None

    def _newer_than_approval(self, path: Path) -> bool:
        return path.exists() and self.approval() is not None and path.stat().st_mtime >= self.project.approval_path.stat().st_mtime

    def has_output(self) -> bool:
        """Segments, anomalies, rules and forecasts are published; a model with a target answers new rows instead."""
        spec = self.spec() or {}
        return bool(spec.get("frequency")) or spec.get("problem_type") in self.project.policy["unsupervised"]["tasks"]

    def _published(self) -> bool:
        approval = self.approval() or {}
        return (approval.get("model_id"), approval.get("dataset_version")) in [pair for d in self.curated() for pair in d["published"]]

    def halted(self) -> bool:
        return False

    # --- evidence ----------------------------------------------------------------------------
    def evidence(self, kind: str) -> bool:
        if kind == "curated_datasets":
            names = {d["dataset"] for d in self.curated()}
            wanted = self.params.get("dataset") or (self.spec() or {}).get("dataset")
            return wanted in names if wanted else bool(names)
        if kind == "model_spec":
            return self.spec() is not None
        if kind == "model_evaluated":
            return bool((self.evaluation() or {}).get("passed"))
        if kind == "model_approved":
            return self.approval() is not None
        if kind == "model_card":
            return self._newer_than_approval(self.project.card_path)
        if kind == "drift_reference":
            return self._newer_than_approval(self.project.reference_path)
        if kind == "model_published":
            return self.approval() is not None and (not self.has_output() or self._published())
        if kind == "delivered":
            return self.evidence("model_published") and self.evidence("model_card") and self.evidence("drift_reference")
        raise ValueError(f"unknown evidence {kind}")


# --- analyses: one per specialist --------------------------------------------------------------
def analyse(kind: str, ws: Workspace) -> dict[str, Any]:
    return ANALYSES[kind](ws)


def _datasets(ws: Workspace) -> dict[str, Any]:
    found = ws.curated()
    if not found:
        return {"summary": ["Nenhum dataset curado em datasets/curated: o modelo so treina na camada curada."], "facts": {},
                "decisions": ["Escolher fonte e tabela e gerar a camada curada: synapse_data.py extract -> clean -> curate."]}
    lines = [f"{len(found)} dataset(s) curado(s)."]
    lines += [f"{d['dataset']}: versao {d['version']}, {d['rows']} linhas, colunas {', '.join(d['columns'] or [])}" for d in found[:10]]
    decisions = []
    wanted = ws.params.get("dataset")
    if wanted and wanted not in {d["dataset"] for d in found}:
        decisions.append(f"O dataset {wanted} nao existe na camada curada: escolher um dos listados ou cura-lo antes.")
    if not ws.spec() and not (ws.params.get("dataset") and ws.params.get("label")):
        decisions.append("Informar o dataset curado e a coluna alvo (--dataset e --label) para o enquadramento do problema; "
                         "sem alvo, --task clustering (segmentacao), --task anomaly (anomalias, --label opcional com incidentes) "
                         "--task association (itens que aparecem juntos) ou --task forecasting (previsao de vendas por mes ou semana).")
    return {"summary": lines, "facts": {"datasets": found}, "decisions": decisions}


def _framing(ws: Workspace) -> dict[str, Any]:
    spec = ws.spec()
    if spec is None:
        return {"summary": ["Sem ml/model_spec.json ainda."], "facts": {}, "decisions": []}
    missing = [name for name in ("decision", "success_metric", "owner") if not spec.get(name)]
    decisions = [f"Definir com o dono do modelo: {', '.join(missing)} (ml/model_spec.json)."] if missing else []
    if spec["problem_type"] == "association":
        lines = [f"Problema: regras de associacao no dataset {spec['dataset']}: transacao `{spec['transaction_column']}`, item `{spec['item_column']}`.",
                 "Regras mineradas no treino so ficam se tambem valem no teste."]
        decisions.append("Confirmar com o dono as colunas de transacao e de item.")
        return {"summary": lines, "facts": {"problem_type": "association", "missing": missing}, "decisions": decisions}
    if spec.get("frequency"):
        unit = {"month": "meses", "week": "semanas"}[spec["frequency"]]
        lines = [f"Problema: prever `{spec['target']}` dos proximos {spec['horizon']} {unit} no dataset {spec['dataset']}.",
                 f"Candidatos: {', '.join(spec['algorithms'])}; testados em ate {spec['split']['max_folds']} momentos do passado, so com o que se sabia em cada um.",
                 "Referencia: o melhor entre repetir o ultimo valor e repetir o mesmo periodo do ano anterior."]
        decisions.append(f"Confirmar com o dono o horizonte ({spec['horizon']} {unit}) e o erro medio aceitavel (acceptable_error, 0.15 = 15%): acima dele o Synapse avisa.")
        return {"summary": lines, "facts": {"problem_type": "forecasting", "missing": missing}, "decisions": decisions}
    if spec["problem_type"] in ws.project.policy["unsupervised"]["tasks"]:
        lines = [f"Problema: {spec['problem_type']} (sem alvo) no dataset {spec['dataset']}; metrica principal {spec['primary_metric']}.",
                 f"Candidatos: {', '.join(spec['algorithms'])}; avaliacao no dataset inteiro com estabilidade por bootstrap."]
        if any(d["dataset"] == spec["dataset"] and d["per_customer"] for d in ws.curated()):
            lines.append(f"Uma linha por cliente ({spec['id_column']}); os grupos usam so: {', '.join(spec['features'])}.")
            decisions.append("Confirmar que os grupos sao de clientes e que estas medidas descrevem bem a compra.")
        if spec["problem_type"] == "anomaly":
            lines.append(f"Taxa esperada de anomalias: {spec.get('contamination')}; incidentes conhecidos: {spec.get('incident_column') or 'nenhum'}.")
            decisions.append("Confirmar com o dono a taxa esperada de anomalias (contamination).")
        return {"summary": lines, "facts": {"problem_type": spec["problem_type"], "missing": missing}, "decisions": decisions}
    lines = [f"Problema: {spec['problem_type']} de `{spec['target']}` no dataset {spec['dataset']}; metrica principal {spec['primary_metric']}.",
             f"Candidatos: {', '.join(spec['algorithms'])}; divisao {spec['split']['method']} com {spec['split']['test_fraction']:.0%} de teste."]
    return {"summary": lines, "facts": {"problem_type": spec["problem_type"], "missing": missing}, "decisions": decisions}


def _features(ws: Workspace) -> dict[str, Any]:
    spec = ws.spec()
    if spec is None:
        return {"summary": ["Sem especificacao para auditar."], "facts": {}, "decisions": []}
    if spec["problem_type"] == "association":
        excluded = spec.get("excluded_items") or []
        return {"summary": [f"Usa so `{spec['transaction_column']}` e `{spec['item_column']}`; {len(excluded)} item(ns) sensivel(is) fora das regras."],
                "facts": {"features": [], "leaked": [], "excluded_items": len(excluded)},
                "decisions": ["Confirmar com seguranca/LGPD a lista de itens sensiveis fora das regras (excluded_items)."]}
    if spec.get("frequency"):
        return {"summary": [f"Usa so o historico de `{spec['target']}` e o calendario; nenhum dado de fora."], "facts": {"features": [], "leaked": []},
                "decisions": ["Perguntar ao dono por fatos que o historico nao mostra: promocoes, precos, clientes grandes que entram ou saem."]}
    lines = [f"{len(spec['features'])} features: {', '.join(spec['features']) or 'serie temporal (sem features)'}.",
             f"Fora das features: id `{spec.get('id_column')}`, tempo `{spec.get('time_column')}`, "
             f"sensiveis {', '.join(spec.get('sensitive_columns') or []) or 'nenhuma'}.",
             f"Segmento para QA: {spec.get('segment_column') or 'nenhum'}."]
    if spec.get("categorical_features"):
        lines.append(f"Categoricas (indicadores): {', '.join(spec['categorical_features'])}.")
    record, _ = _last_evaluation(ws)
    leaked = record.get("ml_qa", {}).get("checks", {}).get("target_leakage_features") or []
    if leaked:
        lines.append(f"possivel vazamento do alvo: {', '.join(leaked)}")
    decisions = [f"Retirar {', '.join(leaked)} das features ou provar que existe antes do evento previsto."] if leaked else []
    decisions.append("Confirmar que nenhuma feature so e conhecida depois do evento que o modelo preve.")
    if spec.get("sensitive_columns"):
        decisions.append("Confirmar com seguranca/LGPD o uso das colunas sensiveis apenas para medir justica.")
    return {"summary": lines, "facts": {"features": spec["features"], "leaked": leaked}, "decisions": decisions}


def _last_evaluation(ws: Workspace) -> tuple[dict[str, Any], bool]:
    current = ws.evaluation()
    if current:
        return current, True
    path = ws.project.evaluation_path
    return (json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}), False


def _training(ws: Workspace) -> dict[str, Any]:
    record, current = _last_evaluation(ws)
    if not record:
        return {"summary": ["Sem avaliacao ainda."], "facts": {}, "decisions": []}
    if not current:
        return {"summary": ["Avaliacao desatualizada: a especificacao ou o dataset mudaram depois dela."], "facts": {}, "decisions": ["Treinar de novo."]}
    metric, chosen, baseline = record["primary_metric"], record["chosen"], record["baseline"]
    lines = [f"Treino {'aprovado nos portoes' if record['passed'] else 'reprovado'}: {record['split']['train']} linhas de treino, "
             f"{record['split']['test']} de teste ({record['split']['method']}).",
             f"baseline {baseline['name']}: {metric} = {baseline['metrics'][metric]}"]
    lines += [f"{c['algorithm']}: {metric} = {c['metrics'][metric]}" if "metrics" in c else f"{c['algorithm']}: falhou ({c['error']})"
              for c in record["candidates"]]
    if record["problem_type"] == "clustering":
        lines.append(f"escolhido: {chosen['algorithm']} com {chosen['metrics']['segments']} segmentos; silhueta +{chosen['gain_over_baseline']} "
                     f"sobre dados embaralhados; estabilidade (Jaccard) {chosen['jaccard_stability']}.")
    elif record["problem_type"] == "association":
        lines.append(f"{chosen['metrics']['rules']} de {chosen['metrics']['mined']} regras se mantiveram no teste; maior lift {chosen['metrics']['best_lift']}.")
    else:
        lines.append(f"escolhido: {chosen['algorithm']}, ganho de {chosen['gain_over_baseline']:.1%} sobre o baseline.")
    if record.get("forecast"):
        lines.append(f"erro medio nos {record['ml_qa']['checks']['moments_tested']} momentos testados: {chosen['metrics']['wape']:.1%} do valor real.")
        lines += [f"{f['period']}: {f['value']:,.2f} (faixa provavel de {f['low']:,.2f} a {f['high']:,.2f})" for f in record["forecast"]]
    decisions = [f"Resolver: {reason}" for reason in record["reasons"]]
    return {"summary": lines, "facts": {"passed": record["passed"], "chosen": chosen}, "decisions": decisions}


def _qa(ws: Workspace) -> dict[str, Any]:
    record, current = _last_evaluation(ws)
    qa = record.get("ml_qa") if current else None
    if not qa:
        return {"summary": ["Sem QA de ML para a versao atual."], "facts": {}, "decisions": []}
    lines = [f"QA de ML {'passou' if qa['passed'] else 'falhou'}: {len(qa['issues'])} problema(s)."]
    lines += [f"{name}: {round(value, 4) if isinstance(value, float) else value}" for name, value in qa["checks"].items()]
    lines += [f"{i['severity']}: {i['detail']}" for i in qa["issues"]]
    decisions = [f"Tratar ({i['severity']}): {i['detail']}" for i in qa["issues"] if i["severity"] in {"critical", "high", "medium"}]
    return {"summary": lines, "facts": {"passed": qa["passed"], "issues": qa["issues"]}, "decisions": decisions}


def _approval(ws: Workspace) -> dict[str, Any]:
    record = ws.approval()
    if record:
        return {"summary": [f"Modelo {record['model_id']} aprovado por {record['confirmed_by']} em {record['confirmed_at']}."],
                "facts": {"approved": True, "model_id": record["model_id"]}, "decisions": []}
    stale = ws.project.approval_path.exists()
    decisions = ["Revisar metricas no holdout, QA e limitacoes com o dono do modelo e aprovar."]
    spec, evaluation = ws.spec(), ws.evaluation()
    if spec and evaluation and spec["problem_type"] in ws.project.policy["unsupervised"]["tasks"]:
        decisions = [f"Parte do dono antes do confirm: {item}." for item in ws.project.owner_check(spec, evaluation)] or \
                    ["Revisar segmentos, anomalias ou regras, QA e limitacoes com o dono do modelo e aprovar."]
    return {"summary": ["Aprovacao anterior caiu: a especificacao ou o dataset mudaram." if stale else "Modelo aguarda o dono do modelo."],
            "facts": {"approved": False}, "decisions": decisions}


def _outputs(ws: Workspace) -> dict[str, Any]:
    card, reference = ws.evidence("model_card"), ws.evidence("drift_reference")
    rel = ws.project.policy["outputs"]
    return {"summary": [f"Model card: {'gerado' if card else 'pendente'} ({rel['model_card']})",
                        f"Referencia de drift: {'gerada' if reference else 'pendente'} ({rel['reference']})"],
            "facts": {"model_card": card, "drift_reference": reference}, "decisions": []}


def _publication(ws: Workspace) -> dict[str, Any]:
    if not ws.has_output():
        return {"summary": ["Modelo com alvo: nao ha tabela para publicar; ele responde a dados novos."], "facts": {"published": False}, "decisions": []}
    done = ws.evidence("model_published")
    decisions = ["Rodar a tripulacao de Analise: o painel ganhou rascunhos com esse resultado e o dono do negocio aprova de novo."] \
        if done and (ws.workdir / "config" / "analytics_policy.json").exists() else []
    return {"summary": [f"Resultado do modelo na camada curada: {'publicado' if done else 'pendente'}."], "facts": {"published": done}, "decisions": decisions}


def _review(ws: Workspace) -> dict[str, Any]:
    approval, delivered = ws.approval(), ws.evidence("delivered")
    lines = [f"Avaliacao {'ok' if ws.evidence('model_evaluated') else 'pendente'}; aprovacao {'ok' if approval else 'pendente'}; "
             f"entregas {'ok' if delivered else 'pendentes'}."]
    decisions = []
    if delivered:
        decisions = ["Rodar em sombra (shadow) e promover pelo CI/CD com aprovador (synapse_ci.py pipeline).",
                     f"Agendar o drift: {ws.project.policy['monitoring']['drift_command']}",
                     "Fazer o UAT com o dono do modelo e registrar o aceite (synapse_qa.py)."]
        spec = ws.spec() or {}
        if spec.get("problem_type") in ws.project.policy["unsupervised"]["tasks"]:
            decisions.insert(0, "Usar os segmentos, anomalias ou regras publicados nos KPIs (tripulacao de Analise).")
        if spec.get("frequency"):
            decisions = ["Levar a previsao publicada ao painel (tripulacao de Analise).",
                         "Agendar a rotina diaria (synapse_ops.py schedule): quando o periodo fecha, ela publica o DW, compara previsto e vendido e prepara a nova previsao para o dono aprovar.",
                         "Fazer o UAT com o dono do modelo e registrar o aceite (synapse_qa.py)."]
        if spec.get("problem_type") == "association":
            decisions[2] = f"Checar as regras em cada carga nova: {ws.project.association_policy['monitor_command']}"
    return {"summary": lines, "facts": {"ready_for_shadow": delivered, "model_id": (approval or {}).get("model_id")}, "decisions": decisions}


ANALYSES = {
    "datasets": _datasets,
    "framing": _framing,
    "features": _features,
    "training": _training,
    "qa": _qa,
    "approval": _approval,
    "outputs": _outputs,
    "publication": _publication,
    "review": _review,
}
EVIDENCE = {"curated_datasets", "model_spec", "model_evaluated", "model_approved", "model_card", "drift_reference", "model_published", "delivered"}
