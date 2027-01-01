"""ML workflow command line (config/ml_policy.json): supervised, clustering, anomaly detection and association rules.

    python scripts/synapse_ml.py init --dataset <curado> --label <coluna alvo>   # rascunho ml/model_spec.json
    python scripts/synapse_ml.py init --dataset <curado> --task clustering        # segmentacao, sem alvo
    python scripts/synapse_ml.py init --dataset <curado> --task anomaly [--label <incidente>] [--contamination 0.02]
    python scripts/synapse_ml.py init --dataset <curado> --task association [--transaction <coluna> --item <coluna>]
    python scripts/synapse_ml.py init --dataset <vendas por periodo> --task forecasting   # previsao de vendas (mes ou semana)
    python scripts/synapse_ml.py train      # baseline + candidatos no holdout e QA de ML (artifacts/ml/evaluation.json)
    python scripts/synapse_ml.py confirm --approver "<dono do modelo>"   # aprova e registra o modelo (versao atual)
    python scripts/synapse_ml.py card       # artifacts/ml/model_card.md
    python scripts/synapse_ml.py monitor    # referencia de drift (artifacts/ml/reference.jsonl)
    python scripts/synapse_ml.py monitor --dataset <curado novo>   # associacao: as regras aprovadas ainda valem?
    python scripts/synapse_ml.py export     # segmentos ou anomalias aprovados -> nova versao na camada curada
    python scripts/synapse_ml.py track      # previsao: o que foi previsto x o que aconteceu nos periodos fechados
    python scripts/synapse_ml.py status
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.synapse_lib.data_layers import DataLayerError  # noqa: E402
from scripts.synapse_lib.ml_workflow import MlError, MlProject  # noqa: E402
from scripts.synapse_lib.ml_workflow.unsupervised import UnsupervisedError  # noqa: E402
from scripts.synapse_lib.model_service import ModelServiceError  # noqa: E402


def _print(payload) -> None:
    print(json.dumps(payload, indent=2, ensure_ascii=False, default=str))


def main() -> int:
    parser = argparse.ArgumentParser(description="Synapse predictive ML workflow.")
    parser.add_argument("command", choices=("init", "train", "confirm", "card", "monitor", "export", "track", "status"))
    parser.add_argument("--dataset", default="", help="init: curated dataset name; monitor (association): newer curated dataset to check")
    parser.add_argument("--label", default="", help="init: target column (anomaly: optional column of known incidents)")
    parser.add_argument("--task", default="", help="init: supervised (default), clustering, anomaly, association or forecasting")
    parser.add_argument("--transaction", default="", help="init --task association: transaction column (detected when omitted)")
    parser.add_argument("--item", default="", help="init --task association: item column (detected when omitted)")
    parser.add_argument("--contamination", type=float, default=None, help="init --task anomaly: expected share of anomalies")
    parser.add_argument("--force", action="store_true", help="init: redo the draft spec")
    parser.add_argument("--approver", default="", help="confirm: model owner")
    args = parser.parse_args()
    try:
        project = MlProject(ROOT)
        if args.command == "init":
            if not args.dataset:
                raise MlError("init needs --dataset")
            if args.contamination is not None and not 0 < args.contamination < 0.5:
                raise MlError("--contamination must be between 0 and 0.5")
            _print({"draft": project.init(args.dataset, args.label, force=args.force, task=args.task, contamination=args.contamination,
                                           transaction=args.transaction, item=args.item),
                    "next": "confirme decisao, metrica de sucesso, dono e features no chat; depois rode train"})
            return 0
        if args.command == "train":
            record = project.train()
            _print({"passed": record["passed"], "reasons": record["reasons"], "baseline": record["baseline"],
                    "chosen": record["chosen"], "ml_qa_issues": record["ml_qa"]["issues"],
                    "evidence": project.policy["outputs"]["evaluation"],
                    **({"forecast": record["forecast"], "tested_at": record["split"]["moments"]} if "forecast" in record else {}),
                    **({"owner_part_reset": record["owner_part_reset"]} if "owner_part_reset" in record else {})})
            return 0 if record["passed"] else 1
        if args.command == "confirm":
            _print({"confirmed": project.confirm(args.approver),
                    "next": "gere o model card (card) e a referencia de drift (monitor); sem alvo ou com previsao, export grava segmentos, anomalias, regras ou a previsao"})
            return 0
        if args.command == "card":
            _print({"model_card": project.card().relative_to(ROOT).as_posix()})
            return 0
        if args.command == "monitor":
            result = project.monitor(args.dataset)
            _print(result)
            return 1 if result.get("drift") else 0
        if args.command == "export":
            _print(project.export())
            return 0
        if args.command == "track":
            result = project.track()
            _print(result)
            return 1 if any(a["kind"] != "forecast_expired" for a in result["alerts"]) else 0
        evaluation, approval = (project.evaluation(), project.approval()) if project.spec_path.exists() else (None, None)
        _print({"spec": project.spec_path.exists(), "evaluated": bool(evaluation), "passed": bool(evaluation and evaluation["passed"]),
                "approved": bool(approval), "model_id": (approval or {}).get("model_id")})
        return 0
    except (MlError, UnsupervisedError, DataLayerError, ModelServiceError) as error:
        _print({"error": str(error)})
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
