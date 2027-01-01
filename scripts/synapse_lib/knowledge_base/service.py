"""Knowledge base (RAG) workflow of a project (config/rag_policy.json).

init -> index (versioned, incremental, blue/green) -> questions (draft golden set)
-> evaluate (recall/MRR/nDCG at k, context precision, ACL probe, latency) ->
confirm (knowledge owner switches the alias). Chunking, retrieval and gates are
read from rag_scalability_policy.json and evals/quality_gates.yaml (book-based).
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

from scripts.synapse_lib.eval_service import EvalService
from scripts.synapse_lib.knowledge_base.documents import KnowledgeBaseError, build_embedder, pdf_page_texts, read_document, redact
from scripts.synapse_lib.knowledge_base.media import MediaLibrary
from scripts.synapse_lib.knowledge_base.strategies import AgenticRetriever, RagPipeline, build_reranker, passage_label, recommend, support_check
from scripts.synapse_lib.rag_retrieval import Chunk, HybridRetriever, chunk_text, mean_reciprocal_rank, ndcg_at_k, recall_at_k
from scripts.synapse_lib.vector_store import InMemoryVectorStore

SYNAPSE_ROOT = Path(__file__).resolve().parents[3]
VERSION = re.compile(r"^(?P<collection>[a-z0-9_]+)__(?P<model>[A-Za-z0-9_.-]+)__v(?P<n>\d+)$")


def _json_file(root: Path, relative: str) -> dict[str, Any]:
    path = root / relative
    if not path.exists():
        path = SYNAPSE_ROOT / relative
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _sha(data: Any) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


class KnowledgeBase:
    def __init__(self, root: Path, transport: Any = None, gateway: Any = None, ocr: Any = None, speech: Any = None) -> None:
        self.gateway = gateway
        self.ocr, self.speech = ocr, speech
        self.root = root.resolve()
        self.policy = _json_file(self.root, "config/rag_policy.json")
        scale = _json_file(self.root, "config/rag_scalability_policy.json")
        self.chunking, self.retrieval, self.lifecycle = scale["chunking"], scale["retrieval"], scale["index_lifecycle"]
        self.required_decisions = scale["required_user_decisions"]
        gates = EvalService(self.root if (self.root / "evals" / "quality_gates.yaml").exists() else SYNAPSE_ROOT).quality_gates()
        self.gates = {**gates.get("rag", {}), **gates.get("retrieval", {})}
        files, outputs = self.policy["project_files"], self.policy["outputs"]
        self.corpus = self.root / files["corpus"]
        self.spec_path = self.root / files["spec"]
        self.questions_path = self.root / files["questions"]
        self.approval_path = self.root / files["approval"]
        self.index_root = self.root / outputs["index_root"]
        self.evaluation_path = self.root / outputs["evaluation"]
        self.transport = transport

    # --- spec and corpus ---------------------------------------------------------------------
    @staticmethod
    def _read(path: Path) -> dict[str, Any] | None:
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    @staticmethod
    def _write(path: Path, data: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

    def spec(self) -> dict[str, Any]:
        spec = self._read(self.spec_path)
        if spec is None:
            raise KnowledgeBaseError(f"missing {self.policy['project_files']['spec']}: run init")
        return spec

    def spec_hash(self) -> str:
        return _sha({k: v for k, v in self.spec().items() if k not in {"instructions", "owner", "audience", "required_user_decisions"}})

    def multimodal(self) -> bool:
        return bool(((self._read(self.spec_path) or {}).get("architecture") or {}).get("multimodal"))

    def media(self) -> MediaLibrary:
        return MediaLibrary(self, self.ocr, self.speech)

    def document_segments(self, relatives: list[str]) -> dict[str, Any]:
        """Text of each document as (locator, text); media files only when multimodal is on, after their reading checks."""
        ready: dict[str, list[tuple[str, str]]] = {}
        failed: list[dict[str, Any]] = []
        media: list[str] = []
        library = self.media() if self.multimodal() else None
        for relative in relatives:
            path = self.root / relative
            try:
                if library is not None and library.handles(relative):
                    media.append(relative)
                    continue
                pages = pdf_page_texts(path) if path.suffix.lower() == ".pdf" else []
                blank = sum(not page.strip() for page in pages)
                if blank:
                    failed.append({"path": relative, "reason": f"{blank} of {len(pages)} page(s) without text (scanned?)", "scanned": True})
                if not pages or blank < len(pages):
                    ready[relative] = [("", "\n\n".join(pages) if pages else read_document(path))]
            except (KnowledgeBaseError, ValueError, OSError) as error:
                failed.append({"path": relative, "reason": str(error)[:200]})
        pending: list[str] = []
        if library is not None and media:
            loaded = library.load(media)
            ready.update(loaded["ready"])
            failed += loaded["failed"]
            pending = loaded["pending"]
        return {"ready": ready, "failed": failed, "media": media, "pending_review": pending}

    def inventory(self) -> dict[str, Any]:
        documents, skipped = [], []
        media = self.policy["multimodal"]
        media_formats = {*media["image"]["extensions"], *media["audio"]["extensions"]}
        multimodal = self.multimodal()
        if self.corpus.is_dir():
            for path in sorted(p for p in self.corpus.rglob("*") if p.is_file()):
                relative = path.relative_to(self.root).as_posix()
                name = path.name.lower()
                if name.startswith(".") or name == "readme.md" and path.parent == self.corpus:
                    continue
                if any(token in name for token in self.policy["never_index"]):
                    skipped.append({"path": relative, "reason": "never indexed (secrets/credentials)"})
                elif path.suffix.lower() in self.policy["deferred_formats"]:
                    skipped.append({"path": relative, "reason": self.policy["deferred_formats"][path.suffix.lower()]})
                elif path.suffix.lower() in media_formats and not multimodal:
                    skipped.append({"path": relative, "reason": "image/audio: confirm and turn on rag_spec.architecture.multimodal"})
                elif path.suffix.lower() not in self.policy["formats"] and path.suffix.lower() not in media_formats:
                    skipped.append({"path": relative, "reason": f"format {path.suffix or '(none)'} not supported"})
                else:
                    documents.append({"path": relative, "bytes": path.stat().st_size})
        return {"documents": documents, "skipped": skipped}

    def init(self) -> dict[str, Any]:
        self.corpus.mkdir(parents=True, exist_ok=True)
        readme = self.corpus / "README.md"
        if not readme.exists():
            readme.write_text("# Base de conhecimento\n\nColoque aqui os documentos confiaveis do cliente "
                              f"({', '.join(self.policy['formats'])}). Subpastas podem ter permissoes proprias em "
                              f"{self.policy['project_files']['spec']} (folder_permissions). Nunca coloque segredos.\n", encoding="utf-8")
        created = False
        if not self.spec_path.exists():
            self._write(self.spec_path, {
                "schema": "synapse-rag-spec.v1",
                "collection": self.policy["collection"],
                "embedder": self.policy["embedders"]["default"],
                "tenant_id": "default",
                "default_permissions": [],
                "folder_permissions": {},
                "owner": None,
                "audience": None,
                "required_user_decisions": {name: None for name in self.required_decisions},
                "architecture": dict(self.policy["architectures"]["spec_defaults"]),
                "instructions": ("Rascunho. Confirme com o dono do conhecimento: quem responde pelos documentos (owner), quem "
                                 "pergunta (audience), permissoes por pasta (folder_permissions: {\"knowledge/rh\": [\"rh\"]}; vazio = "
                                 "publico) e as decisoes de escala (volume, QPS, latencia, multi-tenant, sensibilidade, "
                                 "hospedagem, banco existente) antes de escolher o vector DB de producao. Embedder 'hashing' e "
                                 "offline; provedores reais so com a chave no ambiente e aprovacao para enviar conteudo."),
            })
            created = True
        return {"spec": self.policy["project_files"]["spec"], "created": created, **self.inventory()}

    def define(self, owner: str | None = None, audience: str | None = None) -> dict[str, Any]:
        """Who answers for the documents and who asks, as told in the chat; the index and its approval do not change."""
        spec = self.spec()
        for name, value in (("owner", owner), ("audience", audience)):
            if value is None:
                continue
            if not value.strip() or value.strip().startswith("<") or len(value) > 300:
                raise KnowledgeBaseError(f"{name}: write the answer of the company in up to 300 characters")
            spec[name] = value.strip()
        self._write(self.spec_path, spec)
        return {"owner": spec.get("owner"), "audience": spec.get("audience")}

    def _permissions(self, relative: str, spec: dict[str, Any]) -> list[str]:
        matches = [(folder, perms) for folder, perms in (spec.get("folder_permissions") or {}).items()
                   if relative == folder or relative.startswith(folder.rstrip("/") + "/")]
        if matches:
            return list(max(matches, key=lambda item: len(item[0]))[1])
        return list(spec.get("default_permissions") or [])

    # --- index: versioned, incremental, blue/green ----------------------------------------------
    def versions(self) -> list[str]:
        if not self.index_root.is_dir():
            return []
        found = [(int(m["n"]), p.name) for p in self.index_root.iterdir() if p.is_dir() and (m := VERSION.match(p.name))]
        return [name for _, name in sorted(found)]

    def latest(self) -> str | None:
        versions = self.versions()
        return versions[-1] if versions else None

    def manifest(self, version: str) -> dict[str, Any]:
        manifest = self._read(self.index_root / version / "manifest.json")
        if manifest is None:
            raise KnowledgeBaseError(f"index version {version} has no manifest")
        return manifest

    def _corpus_chunks(self, spec: dict[str, Any], model_id: str, version: str) -> tuple[list[Chunk], dict[str, int], dict[str, Any]]:
        inventory = self.inventory()
        if not inventory["documents"]:
            raise KnowledgeBaseError(f"no supported documents in {self.policy['project_files']['corpus']}/")
        chunks: list[Chunk] = []
        redactions: dict[str, int] = {}
        created = _now().isoformat()
        read = self.document_segments([d["path"] for d in inventory["documents"]])
        for path, segments in read["ready"].items():
            position = 0
            for locator, raw in segments:
                text, counts = redact(raw)
                for name, count in counts.items():
                    redactions[name] = redactions.get(name, 0) + count
                parts = chunk_text(text, path, int(self.chunking["chunk_size_tokens"]), int(self.chunking["chunk_overlap_tokens"]),
                                   metadata={"document_id": path, "tenant_id": spec.get("tenant_id", "default"),
                                             "permissions": self._permissions(path, spec), "embedding_model": model_id,
                                             "index_version": version, "created_at": created, **({"locator": locator} if locator else {})})
                for part in parts:  # equal pages of a file keep different ids
                    chunk_id = hashlib.sha1(f"{part.id}|{locator}".encode("utf-8")).hexdigest()[:16] if locator else part.id
                    chunks.append(Chunk(chunk_id, part.text, {**part.metadata, "chunk_index": position}))
                    position += 1
            if not position:
                waiting = any(item.startswith(f"{path}#") for item in read["pending_review"])
                read["failed"].append({"path": path, "reason": "waiting for review" if waiting else "no text extracted"})
        return chunks, redactions, read

    def index(self) -> dict[str, Any]:
        spec = self.spec()
        embedder = build_embedder(self.policy, spec.get("embedder") or self.policy["embedders"]["default"], self.transport)
        model_slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", embedder.model_id)
        previous = self.latest()
        number = int(VERSION.match(previous)["n"]) + 1 if previous and VERSION.match(previous) else 1  # type: ignore[index]
        version = f"{spec.get('collection') or self.policy['collection']}__{model_slug}__v{number}"
        chunks, redactions, read = self._corpus_chunks(spec, embedder.model_id, version)
        corpus_hash = _sha(sorted((c.metadata["source_id"], c.metadata["content_hash"], c.metadata["permissions"]) for c in chunks))
        chunking = {k: self.chunking[k] for k in ("chunk_size_tokens", "chunk_overlap_tokens")}
        if previous:
            old = self.manifest(previous)
            if (old["corpus_hash"], old["spec_hash"], old["embedding_model"], old["chunking"]) == (corpus_hash, self.spec_hash(), embedder.model_id, chunking):
                return {**old, "failed_documents": read["failed"], "media": {"files": len(read["media"]), "pending_review": read["pending_review"]}, "reused": True, "note": "nothing changed since the last version"}
        cache: dict[str, np.ndarray] = {}
        if previous and self.manifest(previous)["embedding_model"] == embedder.model_id:  # never mix embedding models
            old_chunks, old_vectors = self._load_raw(previous)
            cache = {c.metadata["content_hash"]: v for c, v in zip(old_chunks, old_vectors)}
        pending = [c for c in chunks if c.metadata["content_hash"] not in cache]
        fresh = embedder.embed([c.text for c in pending]) if pending else np.zeros((0, 0), dtype=np.float32)
        for chunk, vector in zip(pending, fresh):
            cache[chunk.metadata["content_hash"]] = vector
        vectors = np.asarray([cache[c.metadata["content_hash"]] for c in chunks], dtype=np.float32)
        folder = self.index_root / version
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / "chunks.jsonl").open("w", encoding="utf-8") as handle:
            for chunk in chunks:
                handle.write(json.dumps({"id": chunk.id, "text": chunk.text, "metadata": chunk.metadata}, ensure_ascii=False) + "\n")
        np.save(folder / "vectors.npy", vectors)
        manifest = {
            "schema": "synapse-rag-index.v1", "version": version, "embedding_model": embedder.model_id,
            "dimension": int(vectors.shape[1]) if vectors.size else 0, "chunking": chunking, "corpus_hash": corpus_hash,
            "spec_hash": self.spec_hash(), "documents": len({c.metadata["source_id"] for c in chunks}), "chunks": len(chunks),
            "embedded": len(pending), "reused_vectors": len(chunks) - len(pending), "redactions": redactions,
            "failed_documents": read["failed"],
            "media": {"files": len(read["media"]), "pending_review": read["pending_review"]}, "previous": previous, "created_at": _now().isoformat(),
        }
        self._write(folder / "manifest.json", manifest)
        return manifest

    def _load_raw(self, version: str) -> tuple[list[Chunk], np.ndarray]:
        folder = self.index_root / version
        rows = [json.loads(line) for line in (folder / "chunks.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
        return [Chunk(r["id"], r["text"], r["metadata"]) for r in rows], np.load(folder / "vectors.npy")

    def retriever(self, version: str | None = None) -> tuple[HybridRetriever, str]:
        version = version or self.serving() or self.latest()
        if not version:
            raise KnowledgeBaseError("no index yet: run index")
        manifest = self.manifest(version)
        spec = self.spec()
        name = spec.get("embedder") or self.policy["embedders"]["default"]
        if self.policy["embedders"][name]["kind"] == "local":
            embedder = build_embedder(self.policy, name)
        else:
            embedder = build_embedder(self.policy, name, self.transport)
            embedder.dimension = manifest["dimension"]
        if embedder.model_id != manifest["embedding_model"]:
            raise KnowledgeBaseError(f"index {version} was built with {manifest['embedding_model']}, spec now uses {embedder.model_id}: run index")
        retriever = HybridRetriever(embedder, InMemoryVectorStore(embedder.model_id, manifest["dimension"], version),
                                    rrf_k=int(self.retrieval["rrf_k"]), dense_candidates=int(self.retrieval["dense_candidates"]),
                                    lexical_candidates=int(self.retrieval["lexical_candidates"]),
                                    low_confidence_below=float(self.retrieval["rerank_only_when_confidence_below"]))
        chunks, vectors = self._load_raw(version)
        retriever.restore(chunks, vectors)
        return retriever, version

    def architecture(self) -> dict[str, Any]:
        return {**self.policy["architectures"]["spec_defaults"], **(self.spec().get("architecture") or {})}

    def model_gateway(self) -> Any:
        """LlmGateway for HyDE, the corrective rewrite and the agentic plan (guardrails, budget, trace)."""
        if self.gateway is None:
            from scripts.synapse_lib.llm_gateway import AnthropicAdapter, LlmGateway

            self.gateway = LlmGateway({"anthropic": AnthropicAdapter()}, root=self.root)
        return self.gateway

    def stopwords(self) -> set[str]:
        return set(self.policy["architectures"]["stopwords"])

    def answer_checker(self) -> Any:
        """Self-RAG check of a generated answer, when architecture.self_check is on."""
        if not self.architecture().get("self_check"):
            return None
        stopwords, overlap = self.stopwords(), float(self.policy["architectures"]["self_rag"]["min_sentence_overlap"])
        return lambda text, passages: support_check(text, passages, stopwords, overlap)

    def pipeline(self, version: str | None = None, gateway: Any = None, rerank_transport: Any = None,
                 k: int | None = None) -> Any:
        """Hybrid retrieval plus the architectures confirmed in rag_spec.json#architecture."""
        retriever, _ = self.retriever(version)
        settings = self.architecture()
        if gateway is None and any(settings.get(flag) for flag in ("hyde", "corrective_llm", "agentic")):
            gateway = self.model_gateway()
        reranker = None if settings.get("rerank", "auto") == "off" else build_reranker(
            self.policy, settings.get("reranker", "lexical"), self.stopwords(), rerank_transport)
        pipeline = RagPipeline(retriever, self.policy, settings, k or int(self.retrieval["final_top_k"]), self.stopwords(),
                               float(self.retrieval["rerank_only_when_confidence_below"]), reranker, gateway)
        if settings.get("agentic"):
            return AgenticRetriever(pipeline, int(self.policy["architectures"]["agentic"]["max_steps"]), int(self.retrieval["rrf_k"]))
        return pipeline

    def signals(self) -> dict[str, Any]:
        questions = self.questions()
        multi = sum(1 for q in questions if len(q.get("relevant_sources") or []) > 1)
        detect = set(self.policy["architectures"]["multimodal"]["detect_extensions"])
        non_text = sum(1 for path in self.corpus.rglob("*") if path.is_file() and path.suffix.lower() in detect) if self.corpus.exists() else 0
        latest = self.latest()
        non_text += sum(1 for f in self.manifest(latest)["failed_documents"] if f.get("scanned")) if latest else 0
        relationship = False
        try:
            from scripts.synapse_lib.knowledge_strategy import QueryRouter

            router = QueryRouter(root=self.root)
            relationship = any(router.route(q["question"], linked_entities=1)["strategy"] == "graph_rag" for q in questions)
        except (OSError, KeyError, ValueError):
            relationship = False
        chatbot_spec = self._read(self.root / "chatbot" / "chatbot_spec.json") or {}
        return {"multi_source_questions_rate": round(multi / len(questions), 4) if questions else 0.0,
                "non_text_files": non_text, "relationship_signals": relationship, "answerer": chatbot_spec.get("answerer"),
                "faithfulness": self._faithfulness()}

    def _faithfulness(self) -> float | None:
        from scripts.synapse_lib.knowledge_base.answer_eval import AnswerEvaluator

        record = AnswerEvaluator(self).current() if self.latest() else None
        return record["metrics"]["faithfulness"] if record else None

    def serving(self) -> str | None:
        alias = self._read(self.index_root / "current.json")
        return alias.get("version") if alias else None

    # --- golden questions ----------------------------------------------------------------------
    def questions(self) -> list[dict[str, Any]]:
        if not self.questions_path.exists():
            return []
        return [json.loads(line) for line in self.questions_path.read_text(encoding="utf-8-sig").splitlines() if line.strip()]

    def questions_hash(self) -> str:
        return _sha([{k: q.get(k) for k in ("question", "relevant_sources")} for q in self.questions()])

    def draft_questions(self, force: bool = False) -> dict[str, Any]:
        if self.questions_path.exists() and not force:
            raise KnowledgeBaseError(f"{self.policy['project_files']['questions']} already exists (use --force to redo the draft)")
        drafted: list[dict[str, Any]] = []
        for path, segments in self.document_segments([d["path"] for d in self.inventory()["documents"]])["ready"].items():
            text, _ = redact("\n".join(part for _, part in segments))
            if not text.strip():
                continue
            headings = [line.lstrip("# ").strip() for line in text.splitlines() if line.startswith("#") and line.lstrip("# ").strip()]
            topics = headings[1:] or headings or [Path(path).stem.replace("_", " ").replace("-", " ")]
            for topic in topics[: int(self.policy["questions"]["draft_per_document"])]:
                drafted.append({"id": f"q{len(drafted) + 1:03d}", "question": f"O que a base diz sobre {topic}?",
                                "relevant_sources": [path], "status": "draft"})
        self.questions_path.parent.mkdir(parents=True, exist_ok=True)
        self.questions_path.write_text("".join(json.dumps(q, ensure_ascii=False) + "\n" for q in drafted), encoding="utf-8")
        return {"questions": self.policy["project_files"]["questions"], "drafted": len(drafted),
                "rule": self.policy["questions"]["rule"]}

    # --- evaluate and approve --------------------------------------------------------------------
    def evaluate(self) -> dict[str, Any]:
        version = self.latest()
        if not version:
            raise KnowledgeBaseError("no index yet: run index")
        questions = self.questions()
        k = int(self.gates.get("k", self.retrieval["final_top_k"]))
        retriever = self.pipeline(version, k=k)
        steps_seen: dict[str, int] = {}
        chunks, _ = self._load_raw(version)
        sources = {c.metadata["source_id"] for c in chunks}
        principals = {p for c in chunks for p in (c.metadata.get("permissions") or [])}
        media_sources = {c.metadata["source_id"] for c in chunks if self.media().kind(Path(c.metadata["source_id"])) in ("image", "audio")
                         or c.metadata.get("locator")}
        rows: list[dict[str, Any]] = []
        latencies: list[float] = []
        unknown: list[str] = []
        leaks = 0
        for q in questions:
            relevant = set(q.get("relevant_sources") or [])
            unknown += sorted(relevant - sources)
            started = time.perf_counter()
            result = retriever.retrieve(q["question"], principals=principals)
            latencies.append((time.perf_counter() - started) * 1000)
            for step in result.diagnostics.get("architecture_steps", []):
                steps_seen[step] = steps_seen.get(step, 0) + 1
            ranked = result.sources()
            precision = sum(1 for c in result.chunks if c.metadata.get("source_id") in relevant) / len(result.chunks) if result.chunks else 0.0
            anonymous = retriever.retrieve(q["question"], principals=None)
            leaks += sum(1 for c in anonymous.chunks if c.metadata.get("permissions"))
            rows.append({"id": q.get("id"), "media": bool(relevant & media_sources), "recall": recall_at_k(ranked, relevant, k), "mrr": mean_reciprocal_rank(ranked, relevant),
                         "ndcg": ndcg_at_k(ranked, relevant, k), "context_precision": precision, "empty": not result.chunks,
                         "low_confidence": result.low_confidence})
        n = len(rows) or 1
        metrics = {
            "questions": len(rows),
            "recall_at_k": round(sum(r["recall"] for r in rows) / n, 4),
            "mrr": round(sum(r["mrr"] for r in rows) / n, 4),
            "ndcg_at_k": round(sum(r["ndcg"] for r in rows) / n, 4),
            "context_precision": round(sum(r["context_precision"] for r in rows) / n, 4),
            "empty_result_rate": round(sum(r["empty"] for r in rows) / n, 4),
            "low_confidence_rate": round(sum(r["low_confidence"] for r in rows) / n, 4),
            "p95_latency_ms": round(sorted(latencies)[max(0, math.ceil(0.95 * len(latencies)) - 1)], 2) if latencies else 0.0,
            "acl_leaks": leaks,
        }
        from_media = [r["recall"] for r in rows if r["media"]]
        if media_sources:
            metrics["media_questions"] = len(from_media)
            metrics["media_recall_at_k"] = round(sum(from_media) / len(from_media), 4) if from_media else None
        reasons = []
        minimum = int(self.policy["questions"]["min_questions"])
        if len(rows) < minimum:
            reasons.append(f"{len(rows)} golden questions; the minimum is {minimum}")
        for metric, gate in (("recall_at_k", "recall_at_k_min"), ("mrr", "mrr_min"), ("ndcg_at_k", "ndcg_at_k_min")):
            if gate in self.gates and metrics[metric] < float(self.gates[gate]):
                reasons.append(f"{metric} {metrics[metric]} < {self.gates[gate]} (k={k})")
        if media_sources and (not from_media or metrics["media_recall_at_k"] < float(self.gates["recall_at_k_min"])):
            reasons.append(f"media_recall_at_k {metrics['media_recall_at_k']} < {self.gates['recall_at_k_min']}" if from_media
                           else "no golden question about the scanned, image or audio files")
        if leaks:
            reasons.append(f"{leaks} restricted chunk(s) returned to a caller without permission (ACL leak)")
        if unknown:
            reasons.append(f"questions cite sources that are not in the index: {', '.join(sorted(set(unknown))[:5])}")
        manifest = self.manifest(version)
        age_hours = (_now() - datetime.fromisoformat(manifest["created_at"])).total_seconds() / 3600
        record = {
            "schema": "synapse-rag-evaluation.v1", "evaluated_at": _now().isoformat(), "index_version": version,
            "embedding_model": manifest["embedding_model"], "spec_hash": self.spec_hash(), "questions_hash": self.questions_hash(),
            "k": k, "gates": {g: self.gates[g] for g in ("recall_at_k_min", "mrr_min", "ndcg_at_k_min") if g in self.gates},
            "metrics": metrics, "failed_questions": [r["id"] for r in rows if r["recall"] < 1.0],
            "freshness": {"index_age_hours": round(age_hours, 2), "sla_hours": self.lifecycle["freshness_sla_hours_default"]},
            "media_pending_review": (manifest.get("media") or {}).get("pending_review", []),
            "not_measured": self.policy["not_measured_here"], "passed": not reasons, "reasons": reasons,
            "architecture": self.architecture(), "architecture_steps": steps_seen,
        }
        record["recommendations"] = recommend(self.policy, metrics, self.gates, record["architecture"], self.signals())
        self._write(self.evaluation_path, record)
        return record

    def evaluation(self) -> dict[str, Any] | None:
        record = self._read(self.evaluation_path)
        if not record or not self.spec_path.exists():
            return None
        current = (record.get("index_version") == self.latest() and record.get("questions_hash") == self.questions_hash()
                   and record.get("spec_hash") == self.spec_hash())
        return record if current else None

    def approval(self) -> dict[str, Any] | None:
        record = self._read(self.approval_path)
        if not record or not self.spec_path.exists():
            return None
        current = (record.get("index_version") == self.latest() == self.serving() and record.get("questions_hash") == self.questions_hash()
                   and record.get("spec_hash") == self.spec_hash())
        return record if current else None

    def confirm(self, approver: str) -> dict[str, Any]:
        approver = (approver or "").strip()
        if not approver:
            raise KnowledgeBaseError("confirm needs --approver (the knowledge owner)")
        evaluation = self.evaluation()
        if evaluation is None:
            raise KnowledgeBaseError("no evaluation for the latest index, questions and spec: run evaluate first")
        if not evaluation["passed"]:
            raise KnowledgeBaseError("the evaluation must pass before the approval: " + "; ".join(evaluation["reasons"]))
        previous = self.serving()
        self._write(self.index_root / "current.json", {"version": evaluation["index_version"], "previous": previous,
                                                        "switched_at": _now().isoformat(), "approved_by": approver})
        record = {"confirmed_by": approver, "confirmed_at": _now().isoformat(), "index_version": evaluation["index_version"],
                  "previous_version": previous, "questions_hash": evaluation["questions_hash"], "spec_hash": evaluation["spec_hash"],
                  "metrics": evaluation["metrics"]}
        self._write(self.approval_path, record)
        return record

    def search(self, query: str, principals: set[str] | None = None) -> dict[str, Any]:
        result = self.pipeline().retrieve(query, principals=principals)
        return {"index_version": result.index_version, "low_confidence": result.low_confidence,
                "architecture_steps": result.diagnostics.get("architecture_steps", []),
                "hits": [{"source": c.metadata.get("source_id"), "where": passage_label(c.metadata), "score": round(c.fused_score, 4), "snippet": c.text[:200]} for c in result.chunks]}
