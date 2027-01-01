"""Knowledge base (RAG) command line (config/rag_policy.json).

    python scripts/synapse_rag.py init         # pasta knowledge/ e rascunho rag/rag_spec.json
    python scripts/synapse_rag.py define --owner "..." --audience "..."   # dono dos documentos e quem pergunta
    python scripts/synapse_rag.py index        # nova versao do indice (incremental, sem misturar embeddings)
    python scripts/synapse_rag.py media        # imagem, PDF escaneado e audio: le localmente e lista o que espera revisao
    python scripts/synapse_rag.py media --download-audio-model    # modelo de voz (cerca de 0,5 GB), uma vez por computador
    python scripts/synapse_rag.py media --describe [--file knowledge/x.png]   # so a lista e o custo; envia com --approver
    python scripts/synapse_rag.py questions    # rascunho rag/golden_questions.jsonl (o dono do conhecimento revisa)
    python scripts/synapse_rag.py evaluate     # recall/MRR/nDCG em k, precisao de contexto, ACL e latencia
    python scripts/synapse_rag.py answers      # fidelidade das respostas com o modelo real: mostra so a estimativa de custo
    python scripts/synapse_rag.py answers --approver "<quem autoriza o custo e o envio>" [--sample 5]
    python scripts/synapse_rag.py confirm --approver "<dono do conhecimento>"   # aprova e troca o alias
    python scripts/synapse_rag.py search --query "pergunta" [--principal rh]
    python scripts/synapse_rag.py status
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.synapse_lib.knowledge_base import KnowledgeBase, KnowledgeBaseError  # noqa: E402
from scripts.synapse_lib.knowledge_base.answer_eval import AnswerEvaluator  # noqa: E402
from scripts.synapse_lib.knowledge_base.media import download_audio_model  # noqa: E402


def _print(payload) -> None:
    print(json.dumps(payload, indent=2, ensure_ascii=False, default=str))


def main() -> int:
    parser = argparse.ArgumentParser(description="Synapse knowledge base (RAG).")
    parser.add_argument("command", choices=("init", "define", "index", "media", "questions", "evaluate", "answers", "confirm", "search", "status"))
    parser.add_argument("--force", action="store_true", help="questions: redo the draft")
    parser.add_argument("--approver", default="", help="confirm: knowledge owner; answers and media --describe: who authorizes the cost and the provider")
    parser.add_argument("--download-audio-model", action="store_true", help="media: download the pinned speech model")
    parser.add_argument("--describe", action="store_true", help="media: pictures without text described by the model (external, unmasked)")
    parser.add_argument("--file", action="append", default=[], help="media --describe: also this image (repeatable)")
    parser.add_argument("--sample", type=int, default=0, help="answers: only the first N questions (never counts as a gate)")
    parser.add_argument("--query", default="", help="search: question")
    parser.add_argument("--principal", action="append", default=[], help="search: caller permission (repeatable)")
    parser.add_argument("--owner", help="define: who answers for the documents")
    parser.add_argument("--audience", help="define: who asks")
    args = parser.parse_args()
    try:
        kb = KnowledgeBase(ROOT)
        if args.command == "init":
            _print({**kb.init(), "next": "coloque os documentos em knowledge/, confirme o rag_spec no chat e rode index"})
            return 0
        if args.command == "define":
            if args.owner is None and args.audience is None:
                raise KnowledgeBaseError("define needs --owner or --audience")
            _print(kb.define(args.owner, args.audience))
            return 0
        if args.command == "index":
            _print(kb.index())
            return 0
        if args.command == "media":
            library = kb.media()
            if args.download_audio_model:
                _print(download_audio_model(library.policy["audio"]))
            elif args.describe:
                record = library.describe(args.approver, args.file)
                _print(record if record["sent"] else {**record, "next": "nada foi enviado nem cobrado; as imagens vao SEM mascara: para enviar, repita com --approver"})
                return 1 if record.get("errors") else 0
            else:
                _print(library.status())
            return 0
        if args.command == "questions":
            _print(kb.draft_questions(force=args.force))
            return 0
        if args.command == "evaluate":
            record = kb.evaluate()
            _print({k: record[k] for k in ("index_version", "k", "metrics", "gates", "passed", "reasons", "failed_questions")})
            return 0 if record["passed"] else 1
        if args.command == "answers":
            evaluator = AnswerEvaluator(kb)
            if not args.approver.strip():
                _print({**evaluator.estimate(args.sample), "next": "nada foi enviado nem cobrado; para medir, repita com --approver"})
                return 0
            record = evaluator.run(args.approver, args.sample)
            _print({k: record[k] for k in ("answer_model", "judge_model", "metrics", "gates", "passed", "reasons", "to_review", "cost_usd")})
            return 0 if record["passed"] else 1
        if args.command == "confirm":
            _print({"confirmed": kb.confirm(args.approver)})
            return 0
        if args.command == "search":
            if not args.query.strip():
                raise KnowledgeBaseError("search needs --query")
            _print(kb.search(args.query, set(args.principal) or None))
            return 0
        evaluation = kb.evaluation() if kb.spec_path.exists() else None
        _print({"spec": kb.spec_path.exists(), "documents": len(kb.inventory()["documents"]), "latest": kb.latest(),
                "serving": kb.serving(), "questions": len(kb.questions()), "evaluated": bool(evaluation),
                "passed": bool(evaluation and evaluation["passed"]), "approved": bool(kb.spec_path.exists() and kb.approval())})
        return 0
    except (KnowledgeBaseError, OSError, ValueError) as error:
        _print({"error": str(error)})
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
