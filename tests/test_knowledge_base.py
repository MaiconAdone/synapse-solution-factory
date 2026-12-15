"""Knowledge base (RAG) workflow: book-based parameters, versioned index, golden questions and approval."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.synapse_lib.knowledge_base import KnowledgeBase, KnowledgeBaseError, read_document, redact
from scripts.synapse_lib.knowledge_base.documents import HttpEmbedder, build_embedder

ROOT = Path(__file__).resolve().parents[1]
TOPICS = {
    "ferias": "Ferias sao de 30 dias por ano, divididas em ate tres periodos.",
    "reembolso": "Reembolso de despesas exige nota fiscal em ate 15 dias.",
    "home_office": "Home office e permitido duas vezes por semana com aprovacao do gestor.",
    "seguranca": "Senhas devem ter 12 caracteres e troca a cada 90 dias.",
    "viagens": "Viagens nacionais usam classe economica e diaria de 300 reais.",
    "beneficios": "Vale refeicao de 40 reais por dia util e plano de saude.",
    "treinamento": "Cada colaborador tem 40 horas anuais de treinamento pago.",
    "ponto": "O ponto e registrado no aplicativo com tolerancia de 10 minutos.",
}
RESTRICTED = {"ferias", "beneficios"}


def knowledge_project(tmp_path: Path, with_docs: bool = True) -> Path:
    work = tmp_path / "kb"
    shutil.copytree(ROOT / "config", work / "config", ignore=shutil.ignore_patterns("data_sources.json", "data_targets.json", "data_models"))
    shutil.copytree(ROOT / "evals", work / "evals")
    KnowledgeBase(work).init()
    if with_docs:
        for name, body in TOPICS.items():
            folder = work / "knowledge" / ("rh" if name in RESTRICTED else "geral")
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f"{name}.md").write_text(f"# Politica de {name}\n\n## Regra de {name}\n\n{body}\n\n## Contato sobre {name}\n\n"
                                               f"Fale com o time pelo email rh@empresa.com.br.\n", encoding="utf-8")
        spec_path = work / "rag" / "rag_spec.json"
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
        spec["folder_permissions"] = {"knowledge/rh": ["rh"]}
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
    return work


def test_parameters_come_from_the_book_based_policies(tmp_path):
    kb = KnowledgeBase(knowledge_project(tmp_path, with_docs=False))
    scale = json.loads((ROOT / "config" / "rag_scalability_policy.json").read_text(encoding="utf-8-sig"))
    assert kb.chunking == scale["chunking"] and kb.retrieval == scale["retrieval"]
    assert kb.gates["k"] == scale["retrieval"]["final_top_k"] == 6  # user decision: measure at the k the agent receives
    assert kb.gates["recall_at_k_min"] == 0.85 and kb.gates["faithfulness_min"] == 0.9
    policy = json.loads((ROOT / "config" / "rag_policy.json").read_text(encoding="utf-8"))
    assert "chunk_size_tokens" not in json.dumps(policy)  # never repeated outside rag_scalability_policy.json


def test_flow_indexes_evaluates_and_waits_for_the_knowledge_owner(tmp_path):
    work = knowledge_project(tmp_path)
    kb = KnowledgeBase(work)
    manifest = kb.index()
    assert manifest["version"].startswith("knowledge__synapse-hashing-v1-384__v1") and manifest["documents"] == 8
    assert manifest["redactions"] == {"pii:email": 8}
    chunks = (work / "artifacts" / "rag" / "index" / manifest["version"] / "chunks.jsonl").read_text(encoding="utf-8")
    assert "rh@empresa" not in chunks  # PII redacted before embedding
    first = json.loads(chunks.splitlines()[0])["metadata"]
    scale = json.loads((ROOT / "config" / "rag_scalability_policy.json").read_text(encoding="utf-8-sig"))
    assert set(scale["chunking"]["required_metadata"]) <= set(first)

    assert kb.draft_questions()["drafted"] == 16
    with pytest.raises(KnowledgeBaseError, match="already exists"):
        kb.draft_questions()
    with pytest.raises(KnowledgeBaseError, match="run evaluate first"):
        kb.confirm("Dona Joana")
    record = kb.evaluate()
    assert record["passed"], record["reasons"]
    assert record["k"] == 6 and record["metrics"]["recall_at_k"] >= 0.85 and record["metrics"]["acl_leaks"] == 0
    assert "faithfulness" in record["not_measured"]

    approval = kb.confirm("Dona Joana")
    assert kb.serving() == approval["index_version"] == manifest["version"]
    anonymous = {hit["source"] for hit in kb.search("quantos dias de ferias")["hits"]}
    assert not any(source.startswith("knowledge/rh/") for source in anonymous)  # ACL in the retrieval layer
    assert kb.search("quantos dias de ferias", {"rh"})["hits"][0]["source"] == "knowledge/rh/ferias.md"

    assert kb.index().get("reused") is True  # nothing changed: same version
    (work / "knowledge" / "geral" / "ponto.md").write_text("# Ponto\n\nO ponto agora e biometrico.\n", encoding="utf-8")
    second = kb.index()
    assert second["version"].endswith("__v2") and second["reused_vectors"] == 7 and second["embedded"] == 1
    assert kb.approval() is None and kb.serving() == manifest["version"]  # new version needs evaluation and approval


def test_gate_failures_block_the_approval(tmp_path):
    work = knowledge_project(tmp_path)
    kb = KnowledgeBase(work)
    kb.index()
    kb.questions_path.parent.mkdir(parents=True, exist_ok=True)
    kb.questions_path.write_text(json.dumps({"id": "q1", "question": "Qual a diaria de viagem?", "relevant_sources": ["knowledge/geral/nao_existe.md"]}) + "\n",
                                 encoding="utf-8")
    record = kb.evaluate()
    assert not record["passed"]
    assert any("minimum is 10" in r for r in record["reasons"]) and any("not in the index" in r for r in record["reasons"])
    with pytest.raises(KnowledgeBaseError, match="must pass"):
        kb.confirm("Dona Joana")


def test_inventory_skips_secrets_and_deferred_formats(tmp_path):
    work = knowledge_project(tmp_path)
    (work / "knowledge" / "geral" / ".env").write_text("TOKEN=x", encoding="utf-8")
    (work / "knowledge" / "geral" / "credentials.json").write_text("{}", encoding="utf-8")
    (work / "knowledge" / "geral" / "manual.docx").write_bytes(b"PK")
    (work / "knowledge" / "geral" / "foto.png").write_bytes(b"x")
    skipped = {Path(s["path"]).name: s["reason"] for s in KnowledgeBase(work).inventory()["skipped"]}
    assert "credentials.json" in skipped and "Word" in skipped["manual.docx"] and "not supported" in skipped["foto.png"]
    assert ".env" not in {Path(d["path"]).name for d in KnowledgeBase(work).inventory()["documents"]}


def test_readers_and_redaction(tmp_path):
    (tmp_path / "a.html").write_text("<html><style>x{}</style><h1>Titulo</h1><p>Corpo do texto</p><script>alert(1)</script></html>", encoding="utf-8")
    (tmp_path / "b.csv").write_text("produto,preco\ncafe,10\n", encoding="utf-8")
    (tmp_path / "c.json").write_text(json.dumps({"faq": [{"q": "horario", "a": "8h"}]}), encoding="utf-8")
    html = read_document(tmp_path / "a.html")
    assert "# Titulo" in html and "Corpo do texto" in html and "alert" not in html
    assert read_document(tmp_path / "b.csv") == "produto: cafe; preco: 10"
    assert "faq.0.a: 8h" in read_document(tmp_path / "c.json")
    text, counts = redact("CPF 123.456.789-09 e senha: abc123")
    assert "123.456" not in text and "abc123" not in text and counts == {"pii:cpf": 1, "secret:password_assignment": 1}
    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    with (tmp_path / "d.pdf").open("wb") as handle:
        writer.write(handle)
    assert read_document(tmp_path / "d.pdf").strip() == ""


def test_http_embedder_uses_only_the_environment_key(monkeypatch):
    policy = json.loads((ROOT / "config" / "rag_policy.json").read_text(encoding="utf-8"))
    monkeypatch.delenv("VOYAGE_API_KEY", raising=False)
    with pytest.raises(KnowledgeBaseError, match="VOYAGE_API_KEY"):
        build_embedder(policy, "voyage")
    monkeypatch.setenv("VOYAGE_API_KEY", "test-key")
    calls = []

    def transport(url, body, headers):
        calls.append((url, headers["Authorization"]))
        return {"data": [{"index": i, "embedding": [1.0, float(i)]} for i, _ in enumerate(body["input"])]}

    embedder = build_embedder(policy, "voyage", transport)
    assert isinstance(embedder, HttpEmbedder) and embedder.model_id == "voyage-voyage-3"
    matrix = embedder.embed(["a", "b"])
    assert matrix.shape == (2, 2) and calls == [("https://api.voyageai.com/v1/embeddings", "Bearer test-key")]
    with pytest.raises(KnowledgeBaseError, match="unknown embedder"):
        build_embedder(policy, "nope")


@pytest.mark.parametrize(("args", "code"), [(["status"], 0), (["evaluate"], 2), (["search"], 2), (["confirm"], 2), (["init"], 0)])
def test_cli(tmp_path, args, code):
    work = knowledge_project(tmp_path, with_docs=False)
    shutil.copytree(ROOT / "scripts", work / "scripts", ignore=shutil.ignore_patterns("__pycache__", "crews"))
    result = subprocess.run([sys.executable, "scripts/synapse_rag.py", *args], cwd=work, capture_output=True, text=True, check=False)
    assert result.returncode == code, result.stdout + result.stderr
