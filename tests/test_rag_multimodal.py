"""Scanned PDFs, images, audio and Word files in the knowledge base, with scripted readers (no OCR or speech model)."""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from pathlib import Path

import pytest

from scripts.synapse_lib.knowledge_base import KnowledgeBase, KnowledgeBaseError, read_document
from scripts.synapse_lib.knowledge_base.media import NO_TEXT, download_audio_model
from scripts.synapse_lib.llm_gateway import LlmGateway, LlmRequest, LlmResponse
from tests.test_knowledge_base import knowledge_project

ROOT = Path(__file__).resolve().parents[1]
POLICY = json.loads((ROOT / "config/rag_policy.json").read_text(encoding="utf-8"))["multimodal"]


def said(start, end, text, confidence=0.86, no_speech=0.0):
    return {"start": start, "end": end, "text": text, "confidence": confidence, "no_speech": no_speech}


class Speech:
    def __init__(self, segments, seconds=90.0):
        self.segments, self.seconds, self.reads = segments, seconds, 0

    def duration(self, path):
        return self.seconds

    def read(self, path):
        self.reads += 1
        return self.segments


class Ocr:
    """One reading per call, the last one repeats; boxes cover the whole page unless told otherwise."""

    def __init__(self, *readings, cover=True):
        self.readings, self.cover, self.calls = list(readings), cover, 0

    def read(self, image):
        text, confidence = self.readings[min(self.calls, len(self.readings) - 1)]
        self.calls += 1
        w, h = image.size
        return {"text": text, "confidence": confidence, "boxes": [[(0, 0), (w, 0), (w, h), (0, h)]] if self.cover and text else []}


MEETING = [said(0, 20, "O estacionamento da matriz abre as seis horas."), said(20, 45, "Visitantes estacionam no segundo subsolo."),
           said(45, 80, "O cracha deve ser devolvido na portaria. Ligue para ana@empresa.com.br."),
           said(80, 88, "Legendas pela comunidade", 0.53, 0.9)]


def media_project(tmp_path: Path, on: bool = True) -> Path:
    work = knowledge_project(tmp_path)
    spec_path = work / "rag" / "rag_spec.json"
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    spec["architecture"]["multimodal"] = on
    spec_path.write_text(json.dumps(spec), encoding="utf-8")
    return work


def decide(kb: KnowledgeBase, **values) -> None:
    path = kb.root / POLICY["review_file"]
    data = json.loads(path.read_text(encoding="utf-8"))
    for item in data["items"]:
        item.update(values)
    path.write_text(json.dumps(data), encoding="utf-8")


def picture(path: Path, dark: bool = True) -> Path:
    image_module = pytest.importorskip("PIL.Image")
    image = image_module.new("RGB", (600, 300), "white")
    if dark:
        image.paste((0, 0, 0), (100, 100, 400, 130))
    image.save(path)
    return path


def test_audio_is_indexed_masked_and_cited_by_time_and_noise_waits_for_a_person(tmp_path):
    work = media_project(tmp_path)
    (work / "knowledge/geral/reuniao.mp3").write_bytes(b"audio")
    speech = Speech(MEETING)
    kb = KnowledgeBase(work, speech=speech)
    first = kb.index()
    assert first["media"] == {"files": 1, "pending_review": ["knowledge/geral/reuniao.mp3#00:01:20-00:01:28"]}
    hit = kb.search("onde visitantes estacionam no subsolo", None)["hits"][0]
    assert hit["where"] == "knowledge/geral/reuniao.mp3, 00:00:00-00:00:45"
    stored = "".join(p.read_text(encoding="utf-8") for p in (work / "artifacts/rag").rglob("*.json*")) + (work / POLICY["review_file"]).read_text(encoding="utf-8")
    assert "ana@empresa" not in stored and "portaria" in stored
    assert not any("comunidade" in h["snippet"] for h in kb.search("legendas comunidade", None)["hits"])

    decide(kb, decision="accept")  # without a name it does not count
    assert kb.index()["media"]["pending_review"]
    decide(kb, corrected_text="O bicicletario fica na entrada lateral.", reviewed_by="Dona Joana")
    second = kb.index()
    assert second["version"] != first["version"] and not second["media"]["pending_review"]
    assert "bicicletario" in kb.search("bicicletario entrada lateral", None)["hits"][0]["snippet"]
    assert speech.reads == 1, "an unchanged file is not read again"

    (work / "knowledge/geral/reuniao.mp3").write_bytes(b"another recording")
    assert kb.index()["media"]["pending_review"], "the old review does not cover the new file"


def test_media_files_need_their_own_golden_question(tmp_path):
    work = media_project(tmp_path)
    kb = KnowledgeBase(work, speech=Speech(MEETING[:3]))
    kb.index()
    kb.draft_questions()
    (work / "knowledge/geral/reuniao.mp3").write_bytes(b"audio")
    kb.index()
    record = kb.evaluate()
    assert not record["passed"] and any("no golden question about" in r for r in record["reasons"])
    kb.draft_questions(force=True)
    record = kb.evaluate()
    assert record["metrics"]["media_questions"] == 1 and record["metrics"]["media_recall_at_k"] == 1.0


def test_limits_missing_model_and_off_by_default(tmp_path, monkeypatch):
    work = media_project(tmp_path, on=False)
    (work / "knowledge/geral/reuniao.mp3").write_bytes(b"audio")
    kb = KnowledgeBase(work, speech=Speech(MEETING, seconds=3 * 3600))
    assert any("multimodal" in s["reason"] for s in kb.inventory()["skipped"])
    with pytest.raises(KnowledgeBaseError, match="multimodal"):
        kb.media().status()
    media_spec = work / "rag/rag_spec.json"
    media_spec.write_text(media_spec.read_text(encoding="utf-8").replace('"multimodal": false', '"multimodal": true'), encoding="utf-8")
    assert "maximum is 120" in kb.media().status()["failed"][0]["reason"]
    monkeypatch.setenv("SYNAPSE_MODELS_DIR", str(tmp_path / "models"))
    with pytest.raises(KnowledgeBaseError, match="download-audio-model"):
        KnowledgeBase(work).index()


def test_the_audio_model_is_checked_by_hash(tmp_path, monkeypatch):
    monkeypatch.setenv("SYNAPSE_MODELS_DIR", str(tmp_path))
    settings = {**POLICY["audio"], "model_files_sha256": {"model.bin": hashlib.sha256(b"good").hexdigest()}}
    urls = []

    def opener(body):
        return lambda url, timeout: (urls.append(url), io.BytesIO(body))[1]

    with pytest.raises(KnowledgeBaseError, match="hash"):
        download_audio_model(settings, opener(b"tampered"))
    assert not [p for p in tmp_path.rglob("*") if p.is_file()]
    assert download_audio_model(settings, opener(b"good"))["downloaded"] == ["model.bin"]
    assert download_audio_model(settings, opener(b"never called"))["downloaded"] == []
    assert POLICY["audio"]["model_revision"] in urls[0] and len(urls) == 2


def test_word_files_are_read_without_a_library(tmp_path):
    ns = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    body = ('<w:p><w:pPr><w:pStyle w:val="Ttulo1"/></w:pPr><w:r><w:t>Política</w:t></w:r></w:p><w:p><w:r><w:t>Limite de </w:t></w:r>'
            '<w:r><w:t>R$ 300</w:t></w:r></w:p><w:tbl><w:tr><w:tc><w:p><w:r><w:t>Capital</w:t></w:r></w:p></w:tc>'
            '<w:tc><w:p><w:r><w:t>420</w:t></w:r></w:p></w:tc></w:tr></w:tbl>')
    with zipfile.ZipFile(tmp_path / "a.docx", "w") as archive:
        archive.writestr("word/document.xml", f'<?xml version="1.0" encoding="UTF-8"?><w:document {ns}><w:body>{body}</w:body></w:document>')
    assert read_document(tmp_path / "a.docx") == "# Política\n\nLimite de R$ 300\n\nCapital; 420"
    (tmp_path / "b.docx").write_bytes(b"PK")
    with pytest.raises(KnowledgeBaseError, match="Word"):
        read_document(tmp_path / "b.docx")


def test_a_scanned_pdf_is_reported_and_recommends_multimodal(tmp_path):
    from pypdf import PdfWriter

    work = media_project(tmp_path, on=False)
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    with (work / "knowledge/geral/contrato.pdf").open("wb") as handle:
        writer.write(handle)
    kb = KnowledgeBase(work)
    assert any(f.get("scanned") for f in kb.index()["failed_documents"])
    kb.draft_questions()
    assert "multimodal" in [r["architecture"] for r in kb.evaluate()["recommendations"]]


@pytest.mark.parametrize("ocr, reason", [
    (Ocr(("Diaria de 185,50", 0.99)), None),
    (Ocr(("Diaria de 185,50", 0.90)), "confidence"),
    (Ocr(("Diaria de 185,50", 0.99), cover=False), "ink"),
    (Ocr(("Diaria de 185,50", 0.99), ("Diaria de 186,50", 0.99)), "second reading"),
    (Ocr(("", 0.0)), NO_TEXT),
    (Ocr(("■", 0.99)), NO_TEXT),
])
def test_an_image_enters_only_when_every_reading_check_passes(tmp_path, ocr, reason):
    work = media_project(tmp_path)
    picture(work / "knowledge/geral/aviso.png")
    kb = KnowledgeBase(work, ocr=ocr)
    segment = kb.media().read("knowledge/geral/aviso.png")["segments"][0]
    assert (not segment["reasons"]) if reason is None else reason in segment["reasons"][0]
    assert bool(kb.media().load(["knowledge/geral/aviso.png"])["ready"]["knowledge/geral/aviso.png"]) is (reason is None)


def test_a_blank_page_is_not_sent_to_review(tmp_path):
    work = media_project(tmp_path)
    picture(work / "knowledge/geral/branco.png", dark=False)
    assert KnowledgeBase(work, ocr=Ocr(("", 0.0))).media().read("knowledge/geral/branco.png")["segments"] == []


class Vision:
    provider = "anthropic"

    def __init__(self):
        self.prompts = []

    def complete(self, prompt, model, max_tokens, effort):
        self.prompts.append(prompt)
        return LlmResponse("Grafico de barras com as vendas por regiao.", model, "end_turn", {"input_tokens": 900, "output_tokens": 50})


def test_describing_a_picture_needs_an_approver_and_then_a_review(tmp_path):
    work = media_project(tmp_path)
    picture(work / "knowledge/geral/grafico.png")
    kb, model = KnowledgeBase(work, ocr=Ocr(("", 0.0))), Vision()
    gateway = LlmGateway({"anthropic": model}, root=work, provider="anthropic")
    plan = kb.media().describe(gateway=gateway)
    assert plan["images"] == ["knowledge/geral/grafico.png#"] and plan["max_cost_usd"] > 0 and not plan["sent"] and not model.prompts
    done = kb.media().describe("Maicon Adone", gateway=gateway)
    assert done["described"] == 1 and not done["errors"] and model.prompts[0]["messages"][0]["content"][0]["type"] == "image"
    assert kb.index()["media"]["pending_review"], "the description waits for a person"
    decide(kb, decision="accept", reviewed_by="Dona Joana")
    kb.index()
    assert "vendas por regiao" in kb.search("grafico de vendas por regiao", None)["hits"][0]["snippet"]
    assert kb.media().describe(gateway=gateway)["images"] == []


def test_the_gateway_blocks_an_image_without_approver(tmp_path):
    model = Vision()
    gateway = LlmGateway({"anthropic": model}, root=ROOT, provider="anthropic")
    request = LlmRequest(task_type="image_description", profile="advanced", stable_context="x", user_message="Descreva.",
                         images=[{"media_type": "image/png", "data": "AAAA", "tokens": 10}])
    assert gateway.complete(request)["outcome"] == "blocked_input" and not model.prompts


def test_a_pdf_with_text_and_scanned_pages_keeps_the_page_in_the_citation(tmp_path, monkeypatch):
    from scripts.synapse_lib.knowledge_base import media as module

    work = media_project(tmp_path)
    (work / "knowledge/geral/manual.pdf").write_bytes(b"%PDF")
    pages = ["O refeitorio serve almoco das onze as quatorze horas.", "", ""]
    monkeypatch.setattr(module, "pdf_page_texts", lambda path: pages if path.name == "manual.pdf" else [])
    read = {2: {"text": "A garagem fecha as vinte e duas horas.", "confidence": 0.99, "reasons": []}, 3: None}  # page 3 is blank
    monkeypatch.setattr(module.MediaLibrary, "_page_image", lambda self, path, number: number)
    monkeypatch.setattr(module.MediaLibrary, "_read_image", lambda self, image, locator: read[image] and {"locator": locator, **read[image]})
    kb = KnowledgeBase(work)
    assert kb.index()["media"] == {"files": 1, "pending_review": []}
    assert kb.search("garagem fecha", None)["hits"][0]["where"] == "knowledge/geral/manual.pdf, pagina 2"
    assert kb.search("refeitorio almoco", None)["hits"][0]["where"] == "knowledge/geral/manual.pdf, pagina 1"

    pages[:] = [""] * (POLICY["pdf"]["max_pages"] + 1)
    (work / "knowledge/geral/manual.pdf").write_bytes(b"%PDF new")
    assert "maximum is 200" in kb.media().status()["failed"][0]["reason"]


def test_local_reader_adapters(tmp_path, monkeypatch):
    import math
    import sys
    from types import SimpleNamespace

    from scripts.synapse_lib.knowledge_base.media import RapidOcrReader, WhisperReader, audio_model_folder

    class Image:
        def convert(self, mode):
            return [[[1, 2, 3]]]

    result = SimpleNamespace(txts=("Diaria", "300"), scores=(0.9, 1.0), boxes=["a", "b"])
    monkeypatch.setitem(sys.modules, "rapidocr", SimpleNamespace(RapidOCR=lambda params: lambda pixels: result))
    reading = RapidOcrReader().read(Image())
    assert reading["text"] == "Diaria 300" and reading["confidence"] == pytest.approx(0.95)
    monkeypatch.setitem(sys.modules, "rapidocr", None)
    with pytest.raises(KnowledgeBaseError, match="requirements-multimodal"):
        RapidOcrReader()

    monkeypatch.setenv("SYNAPSE_MODELS_DIR", str(tmp_path))
    folder = audio_model_folder(POLICY["audio"])
    folder.mkdir(parents=True)
    for name in POLICY["audio"]["model_files_sha256"]:
        (folder / name).write_bytes(b"x")
    options = {}

    class Model:
        def __init__(self, path, **kwargs):
            options.update(kwargs, path=path)

        def transcribe(self, path, **kwargs):
            options.update(kwargs)
            return iter([SimpleNamespace(start=0.0, end=2.0, text=" Bom dia ", avg_logprob=math.log(0.8), no_speech_prob=0.1)]), None

    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=Model))
    segment = WhisperReader(POLICY["audio"]).read(tmp_path / "a.mp3")[0]
    assert segment["text"] == "Bom dia" and segment["confidence"] == pytest.approx(0.8)
    assert options["local_files_only"] is True and options["language"] == "pt"
    monkeypatch.setitem(sys.modules, "faster_whisper", None)
    with pytest.raises(KnowledgeBaseError, match="requirements-multimodal"):
        WhisperReader(POLICY["audio"])


def test_describing_asks_only_for_pictures_of_the_knowledge_base(tmp_path):
    work = media_project(tmp_path)
    kb = KnowledgeBase(work)
    plan = kb.media().describe("Maicon Adone", gateway=LlmGateway({"anthropic": Vision()}, root=work, provider="anthropic"))
    assert plan["images"] == [] and plan["sent"] is False
    with pytest.raises(KnowledgeBaseError, match="not an image"):
        kb.media().describe(files=["../fora.png"])
