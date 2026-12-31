"""Scanned PDFs, images and audio as text for the knowledge base (config/rag_policy.json#multimodal).

Everything becomes text on this computer (OCR by rapidocr, speech by faster-whisper) and then
follows the normal RAG path: masking, permissions, golden questions, approval and faithfulness.

A page or stretch of audio enters the index only when it passes the reading checks:
- OCR confidence, share of the ink that no detected line covers (a skipped line does not
  lower the confidence) and the same numbers in a second reading of the enlarged page;
- speech confidence and no-speech probability (noise makes the model invent sentences).
The rest goes to rag/media_review.json, where a person accepts (or corrects) or rejects it.

An image cannot be masked, so describing one with the model is off by default: it needs the
approver's name, and the description also waits for the person's review.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import math
import os
import re
import urllib.request
from pathlib import Path
from typing import Any, Callable

from scripts.synapse_lib.knowledge_base.documents import KnowledgeBaseError, pdf_page_texts, redact

INSTALL = "pip install -r requirements-multimodal.txt"
NO_TEXT = "no readable text: a picture, or a page the OCR could not read"


def _digits(text: str) -> list[str]:
    return sorted(re.sub(r"\D", "", n) for n in re.findall(r"\d[\d.,]*\d|\d", text))


def _clock(seconds: float) -> str:
    total = int(seconds)
    return f"{total // 3600:02d}:{total % 3600 // 60:02d}:{total % 60:02d}"


def missed_ink(image: Any, boxes: Any) -> float:
    """Share of the dark ink of the page that no detected line covers."""
    import numpy as np
    from PIL import Image, ImageDraw, ImageFilter

    scale = 1000 / image.width
    gray = image.convert("L").resize((1000, max(1, round(image.height * scale))), Image.Resampling.BOX).filter(ImageFilter.MedianFilter(3))
    pixels = np.asarray(gray).astype(float)
    ink = pixels < np.median(pixels) - 45
    mask = Image.new("L", gray.size, 0)
    draw = ImageDraw.Draw(mask)
    for box in boxes if boxes is not None else []:
        draw.polygon([(float(x) * scale, float(y) * scale) for x, y in box], fill=255)
    covered = np.asarray(mask.filter(ImageFilter.MaxFilter(9))) > 0
    return round(float((ink & ~covered).sum() / max(1, ink.sum())), 4)


class RapidOcrReader:
    """Local OCR (models inside the package, no download). read(image) -> text, confidence, boxes."""

    def __init__(self) -> None:
        try:
            from rapidocr import RapidOCR
        except ImportError as error:
            raise KnowledgeBaseError(f"images and scanned PDFs need the OCR libraries: {INSTALL}") from error
        self.engine = RapidOCR(params={"Global.log_level": "error"})

    def read(self, image: Any) -> dict[str, Any]:
        import numpy as np

        result = self.engine(np.asarray(image.convert("RGB"))[:, :, ::-1])
        scores = [float(s) for s in (result.scores or [])]
        return {"text": " ".join(result.txts or []), "confidence": sum(scores) / len(scores) if scores else 0.0, "boxes": result.boxes}


class WhisperReader:
    """Local speech to text. The model is downloaded only by `media --download-audio-model`."""

    def __init__(self, settings: dict[str, Any]) -> None:
        self.settings = settings
        folder = audio_model_folder(settings)
        if any(not (folder / name).is_file() for name in settings["model_files_sha256"]):
            raise KnowledgeBaseError(f"the audio model is not on this computer (about {settings['model_size_mb']} MB): "
                                     "run synapse_rag.py media --download-audio-model")
        try:
            from faster_whisper import WhisperModel
        except ImportError as error:
            raise KnowledgeBaseError(f"audio needs the speech libraries: {INSTALL}") from error
        self.model = WhisperModel(str(folder), device="cpu", compute_type="int8", local_files_only=True)

    def duration(self, path: Path) -> float:
        import av

        with av.open(str(path)) as container:
            return float(container.duration or 0) / 1_000_000

    def read(self, path: Path) -> list[dict[str, Any]]:
        segments, _ = self.model.transcribe(str(path), language=self.settings["language"], vad_filter=True, condition_on_previous_text=False)
        return [{"start": s.start, "end": s.end, "text": s.text.strip(), "confidence": math.exp(s.avg_logprob), "no_speech": s.no_speech_prob}
                for s in segments]


def audio_model_folder(settings: dict[str, Any]) -> Path:
    base = os.environ.get("SYNAPSE_MODELS_DIR") or str(Path.home() / ".synapse" / "models")
    return Path(base) / f"{settings['model']}-{settings['model_revision'][:12]}"


def download_audio_model(settings: dict[str, Any], opener: Callable[..., Any] = urllib.request.urlopen) -> dict[str, Any]:
    """Pinned revision, each file checked by SHA-256 before it takes its final name."""
    folder = audio_model_folder(settings)
    folder.mkdir(parents=True, exist_ok=True)
    fetched = []
    for name, expected in settings["model_files_sha256"].items():
        if (folder / name).is_file():
            continue
        digest, partial = hashlib.sha256(), folder / f"{name}.part"
        with opener(f"{settings['model_url']}/resolve/{settings['model_revision']}/{name}", timeout=60) as reply, partial.open("wb") as handle:
            while block := reply.read(1 << 20):
                digest.update(block)
                handle.write(block)
        if digest.hexdigest() != expected:
            partial.unlink()
            raise KnowledgeBaseError(f"{name}: the downloaded file does not match the expected hash; nothing was installed")
        partial.replace(folder / name)
        fetched.append(name)
    return {"folder": str(folder), "downloaded": fetched, "ready": True}


class MediaLibrary:
    def __init__(self, kb: Any, ocr: Any = None, speech: Any = None) -> None:
        self.kb = kb
        self.policy = kb.policy["multimodal"]
        self.review_path = kb.root / self.policy["review_file"]
        self.cache_root = kb.root / self.policy["cache"]
        self._ocr, self._speech = ocr, speech

    # --- which files -------------------------------------------------------------------------
    def kind(self, path: Path) -> str | None:
        suffix = path.suffix.lower()
        return next((name for name in ("image", "audio") if suffix in self.policy[name]["extensions"]), "pdf" if suffix == ".pdf" else None)

    def handles(self, relative: str) -> bool:
        path = self.kb.root / relative
        kind = self.kind(path)
        return kind in ("image", "audio") or (kind == "pdf" and any(self._without_text(t) for t in pdf_page_texts(path)))

    def _without_text(self, text: str) -> bool:
        return len(text.strip()) < int(self.policy["pdf"]["min_page_text_chars"])

    # --- reading -------------------------------------------------------------------------------
    def _images(self, path: Path) -> list[Any]:
        from PIL import Image, ImageOps, ImageSequence

        limit = int(self.policy["image"]["max_megapixels"]) * 1_000_000
        try:
            image_file = Image.open(path)
        except Image.DecompressionBombError as error:
            raise KnowledgeBaseError(f"image above {self.policy['image']['max_megapixels']} megapixels") from error
        with image_file as opened:
            if opened.width * opened.height > limit:
                raise KnowledgeBaseError(f"image above {self.policy['image']['max_megapixels']} megapixels")
            frames = [ImageOps.exif_transpose(frame.copy()) for frame in ImageSequence.Iterator(opened)] if path.suffix.lower() in {".tif", ".tiff"} \
                else [ImageOps.exif_transpose(opened)]
            pages = []
            for frame in frames:  # transparent background becomes white, not black
                layer = frame.convert("RGBA")
                page = Image.new("RGB", layer.size, "white")
                page.paste(layer, mask=layer.getchannel("A"))
                pages.append(page)
            return pages

    def _page_image(self, path: Path, number: int) -> Any:
        try:
            import pypdfium2
        except ImportError as error:
            raise KnowledgeBaseError(f"scanned PDFs need the OCR libraries: {INSTALL}") from error
        try:
            document = pypdfium2.PdfDocument(str(path))
        except pypdfium2.PdfiumError as error:
            raise KnowledgeBaseError(f"PDF could not be opened: {error}") from error
        try:
            page = document[number - 1]
            scale = min(int(self.policy["pdf"]["render_dpi"]) / 72, int(self.policy["pdf"]["max_side_pixels"]) / max(page.get_size()))
            return page.render(scale=scale).to_pil().convert("RGB")
        finally:
            document.close()

    def _read_image(self, image: Any, locator: str) -> dict[str, Any] | None:
        from PIL import Image

        gates = self.policy["gates"]
        if self._ocr is None:
            self._ocr = RapidOcrReader()
        first = self._ocr.read(image)
        text, confidence = " ".join(first["text"].split()), round(first["confidence"], 4)
        if len(re.findall(r"\w", text)) < 3:  # a mark read from a drawing is not text
            text = ""
        missed = missed_ink(image, first["boxes"])
        reasons = []
        if not text:
            extremes = image.convert("L").getextrema()
            if extremes[1] - extremes[0] < 40:
                return None  # blank page
            reasons.append(NO_TEXT)
        else:
            if confidence < float(gates["ocr_confidence_min"]):
                reasons.append(f"OCR confidence {confidence} < {gates['ocr_confidence_min']}")
            if missed > float(gates["missed_ink_max"]):
                reasons.append(f"{missed:.0%} of the ink was not read (maximum {float(gates['missed_ink_max']):.0%})")
            if not reasons and re.search(r"\d", text):
                factor = float(self.policy["second_reading_scale"])
                larger = image.resize((round(image.width * factor), round(image.height * factor)), Image.Resampling.LANCZOS)
                if set(_digits(text)) != set(_digits(self._ocr.read(larger)["text"])):
                    reasons.append("the numbers changed in a second reading")
        return {"locator": locator, "text": text, "confidence": confidence, "missed_ink": missed, "reasons": reasons}

    def _read_audio(self, path: Path) -> list[dict[str, Any]]:
        audio, gates = self.policy["audio"], self.policy["gates"]
        if self._speech is None:
            self._speech = WhisperReader(audio)
        minutes = self._speech.duration(path) / 60
        if minutes > float(audio["max_minutes"]):
            raise KnowledgeBaseError(f"audio of {minutes:.0f} minutes; the maximum is {audio['max_minutes']}")
        out: list[dict[str, Any]] = []
        window: list[dict[str, Any]] = []

        def close() -> None:
            if window:
                out.append({"locator": f"{_clock(window[0]['start'])}-{_clock(window[-1]['end'])}", "text": " ".join(s["text"] for s in window),
                            "confidence": round(min(s["confidence"] for s in window), 4), "reasons": []})
                window.clear()

        for segment in self._speech.read(path):
            reasons = []
            if segment["confidence"] < float(gates["speech_confidence_min"]):
                reasons.append(f"speech confidence {segment['confidence']:.2f} < {gates['speech_confidence_min']}")
            if segment["no_speech"] > float(gates["no_speech_max"]):
                reasons.append("probably noise, not speech")
            if reasons:
                close()
                out.append({"locator": f"{_clock(segment['start'])}-{_clock(segment['end'])}", "text": segment["text"],
                            "confidence": round(segment["confidence"], 4), "reasons": reasons})
                continue
            if window and segment["end"] - window[0]["start"] > float(audio["window_seconds"]):
                close()
            window.append(segment)
        close()
        if not out:
            raise KnowledgeBaseError("no speech found")
        return out

    def _extract(self, path: Path) -> list[dict[str, Any]]:
        kind = self.kind(path)
        if kind == "audio":
            return self._read_audio(path)
        if kind == "image":
            images = self._images(path)
            rows = [self._read_image(image, f"pagina {i}" if len(images) > 1 else "") for i, image in enumerate(images, 1)]
            return [row for row in rows if row]
        pages = pdf_page_texts(path)
        if len(pages) > int(self.policy["pdf"]["max_pages"]):
            raise KnowledgeBaseError(f"PDF with {len(pages)} pages; the maximum is {self.policy['pdf']['max_pages']}")
        found = []
        for number, text in enumerate(pages, 1):
            row = self._read_image(self._page_image(path, number), f"pagina {number}") if self._without_text(text) \
                else {"locator": f"pagina {number}", "text": text, "confidence": 1.0, "reasons": []}
            if row:
                found.append(row)
        return found

    def read(self, relative: str) -> dict[str, Any]:
        """Segments of a file, from the cache when neither the file nor the settings changed. Text is masked before it is stored."""
        path = self.kb.root / relative
        file_hash = hashlib.sha256(path.read_bytes()).hexdigest()
        settings = {k: self.policy[k] for k in ("image", "pdf", "audio", "gates", "second_reading_scale")}
        key = hashlib.sha256((file_hash + json.dumps(settings, sort_keys=True)).encode()).hexdigest()[:32]
        cache = self.cache_root / f"{key}.json"
        cached = self.kb._read(cache)
        if cached:
            return cached
        segments = self._extract(path)
        for segment in segments:
            segment["text"], segment["masked"] = redact(segment["text"])
        record = {"file_hash": file_hash, "kind": self.kind(path), "segments": segments}
        self.kb._write(cache, record)
        return record

    # --- review ----------------------------------------------------------------------------------
    def review_items(self) -> list[dict[str, Any]]:
        return list((self.kb._read(self.review_path) or {}).get("items", []))

    def _save_review(self, items: list[dict[str, Any]]) -> None:
        if items or self.review_path.exists():
            self.kb._write(self.review_path, {"instructions": self.policy["review_instructions"], "items": items})

    @staticmethod
    def accepted(item: dict[str, Any]) -> bool:
        return item.get("decision") == "accept" and bool(str(item.get("reviewed_by") or "").strip()) \
            and bool(str(item.get("corrected_text") or item.get("text") or "").strip())

    @classmethod
    def pending(cls, item: dict[str, Any]) -> bool:
        return not cls.accepted(item) and not (item.get("decision") == "reject" and str(item.get("reviewed_by") or "").strip())

    def load(self, relatives: list[str]) -> dict[str, Any]:
        """Text that may be indexed for each file, and the review file brought up to date."""
        previous = {item["id"]: item for item in self.review_items()}
        ready: dict[str, list[tuple[str, str]]] = {}
        failed, items, current = [], [], {}
        for relative in relatives:
            try:
                record = self.read(relative)
            except (KnowledgeBaseError, ValueError, OSError) as error:
                if INSTALL in str(error) or "audio model" in str(error):
                    raise  # a missing library is not a bad document
                failed.append({"path": relative, "reason": str(error)[:200]})
                continue
            current[relative] = record["file_hash"]
            ready[relative] = [(s["locator"], s["text"]) for s in record["segments"] if not s["reasons"]]
            for segment in (s for s in record["segments"] if s["reasons"]):
                item_id = f"{relative}#{segment['locator']}"
                old = previous.pop(item_id, None)
                items.append(old if old and old["file_hash"] == record["file_hash"] else {
                    "id": item_id, "path": relative, "locator": segment["locator"], "file_hash": record["file_hash"], "reasons": segment["reasons"],
                    "text": segment["text"], "corrected_text": "", "decision": "", "reviewed_by": ""})
        # descriptions, and files not read this time, keep what the person decided while the file is the same
        items += [item for item in previous.values() if current.get(item["path"], item["file_hash"]) == item["file_hash"]
                  and (item.get("description") or item["path"] not in current)]
        self._save_review(items)
        for item in items:
            if item["path"] in ready and self.accepted(item):
                ready[item["path"]].append((item["locator"], str(item.get("corrected_text") or item["text"])))
        return {"ready": ready, "failed": failed, "pending": [i["id"] for i in items if i["path"] in current and self.pending(i)]}

    def status(self) -> dict[str, Any]:
        """Reads the media files and lists what waits for a person."""
        if not self.kb.multimodal():
            raise KnowledgeBaseError("turn on rag_spec.architecture.multimodal first (rag/rag_spec.json), after confirming with the user")
        files = [d["path"] for d in self.kb.inventory()["documents"] if self.handles(d["path"])]
        loaded = self.load(files)
        waiting = [i for i in self.review_items() if i["id"] in loaded["pending"]]
        return {"files": len(files), "failed": loaded["failed"], "review_file": self.policy["review_file"],
                "pending_review": [{"id": i["id"], "reasons": i["reasons"]} for i in waiting],
                "next": "review the pending items and run index" if waiting else "run index"}

    # --- describing pictures with the model (external, never by default) ---------------------------
    def _picture(self, relative: str, locator: str) -> tuple[str, int]:
        path = self.kb.root / relative
        number = int(locator.split()[-1]) if locator.startswith("pagina") else 1
        image = self._page_image(path, number) if self.kind(path) == "pdf" else self._images(path)[number - 1]
        side = int(self.policy["description"]["max_side_pixels"])
        image.thumbnail((side, side))
        buffer = io.BytesIO()
        image.save(buffer, "PNG")  # re-encoded: no EXIF or location leaves the computer
        return base64.b64encode(buffer.getvalue()).decode("ascii"), math.ceil(image.width / 28) * math.ceil(image.height / 28)

    def describe(self, approver: str = "", files: list[str] | None = None, gateway: Any = None) -> dict[str, Any]:
        from scripts.synapse_lib.llm_gateway import LlmRequest, ModelRouter, estimate_tokens

        if not self.kb.multimodal():
            raise KnowledgeBaseError("turn on rag_spec.architecture.multimodal first")
        settings = self.policy["description"]
        documents = [d["path"] for d in self.kb.inventory()["documents"] if self.handles(d["path"])]
        self.load(documents)
        items = self.review_items()
        targets = [i for i in items if not i["decision"] and not i.get("description") and NO_TEXT in i["reasons"]]
        for name in files or []:
            relative = name.replace("\\", "/")
            if relative not in documents or self.kind(self.kb.root / relative) != "image":
                raise KnowledgeBaseError(f"{name}: not an image of the knowledge base")
            if not any(i["path"] == relative for i in targets):
                targets.append({"id": f"{relative}#descricao", "path": relative, "locator": "descricao da imagem", "file_hash": self.read(relative)["file_hash"],
                                "reasons": ["description asked by the person"], "text": "", "corrected_text": "", "decision": "", "reviewed_by": ""})
        router = ModelRouter(self.kb.root)
        config = router.providers["llm_gateway"]
        provider = getattr(gateway, "provider", None) or os.getenv(config["default_provider_env"]) or config["default_provider"]
        route = router.route(provider, settings["task_type"], settings["profile"])
        price = config["pricing_usd_per_million_tokens"].get(route["model"])
        pictures = [(item, *self._picture(item["path"], item["locator"])) for item in targets]
        fixed, output = estimate_tokens(settings["instruction"]) * 2, int(settings["max_output_tokens"])
        plan = {"images": [i["id"] for i in targets], "model": route["model"], "sends_to_provider": f"{provider}: the images themselves, WITHOUT masking",
                "max_cost_usd": round(sum((tokens + fixed) * price["input"] + output * price["output"] for _, _, tokens in pictures) / 1e6, 4) if price else None}
        if not approver.strip() or not targets:
            return {**plan, "sent": False}
        gateway = gateway or self.kb.model_gateway()
        errors = []
        for item, data, tokens in pictures:
            try:
                result = gateway.complete(LlmRequest(
                    task_type=settings["task_type"], profile=settings["profile"], stable_context=settings["instruction"],
                    user_message="Descreva esta imagem.", agent_id="media-description", prompt_id="media_description", max_output_tokens=output,
                    images=[{"media_type": "image/png", "data": data, "tokens": tokens}], images_approved_by=approver.strip()))
            except Exception as error:  # noqa: BLE001 - the images already described must not be lost
                errors.append({"id": item["id"], "reason": f"{type(error).__name__}: {str(error)[:160]}"})
                continue
            if result.get("outcome") != "answered":
                errors.append({"id": item["id"], "reason": str(result.get("outcome"))})
                continue
            item.update({"text": redact(str(result["text"]))[0], "description": {"model": route["model"], "sent_with_approval_of": approver.strip()}})
            if item["id"] not in {i["id"] for i in items}:
                items.append(item)
        self._save_review(items)
        if getattr(gateway, "trace", None):
            gateway.export_trace()
        return {**plan, "sent": True, "described": len(pictures) - len(errors), "errors": errors,
                "next": f"review the descriptions in {self.policy['review_file']} and run index"}
