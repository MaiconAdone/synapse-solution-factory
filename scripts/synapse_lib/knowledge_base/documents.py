"""Document readers, redaction and embedders of the knowledge base (config/rag_policy.json)."""

from __future__ import annotations

import csv
import io
import json
import os
import re
import urllib.request
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable
from xml.etree import ElementTree

import numpy as np

from scripts.synapse_lib.guardrails_runtime import PII_PATTERNS, SECRET_PATTERNS
from scripts.synapse_lib.vector_store import HashingEmbedder


class KnowledgeBaseError(ValueError):
    pass


class _TextOnly(HTMLParser):
    SKIP = {"script", "style", "noscript"}

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag in self.SKIP:
            self._skip += 1
        elif tag in {"h1", "h2", "h3", "h4"}:
            self.parts.append("\n\n# ")
        elif tag in {"p", "li", "tr", "br", "div"}:
            self.parts.append("\n\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIP and self._skip:
            self._skip -= 1

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)


def _flatten(value: Any, prefix: str = "") -> list[str]:
    if isinstance(value, dict):
        return [line for key, item in value.items() for line in _flatten(item, f"{prefix}{key}.")]
    if isinstance(value, list):
        return [line for index, item in enumerate(value) for line in _flatten(item, f"{prefix}{index}.")]
    return [f"{prefix.rstrip('.')}: {value}"]


def pdf_page_texts(path: Path) -> list[str]:
    try:
        from pypdf import PdfReader  # noqa: PLC0415 - optional dependency, only for PDFs
        from pypdf.errors import PyPdfError  # noqa: PLC0415
    except ImportError as error:  # pragma: no cover - pypdf is in requirements.txt
        raise KnowledgeBaseError("PDF needs pypdf: pip install pypdf") from error
    try:
        return [page.extract_text() or "" for page in PdfReader(str(path)).pages]
    except PyPdfError as error:
        raise KnowledgeBaseError(f"PDF could not be read: {error}") from error


WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
DOCX_XML_LIMIT = 100_000_000


def _read_docx(path: Path) -> str:
    """Paragraphs, headings and tables of a Word file, in order (standard library only)."""
    try:
        with zipfile.ZipFile(path) as archive:
            if archive.getinfo("word/document.xml").file_size > DOCX_XML_LIMIT:
                raise KnowledgeBaseError("Word file too large")
            body = ElementTree.fromstring(archive.read("word/document.xml")).find(f"{WORD}body")
    except (zipfile.BadZipFile, KeyError, ElementTree.ParseError) as error:
        raise KnowledgeBaseError("not a valid Word file") from error

    def text(node: Any) -> str:
        parts = {f"{WORD}tab": " ", f"{WORD}br": " "}
        return "".join(n.text or "" if n.tag == f"{WORD}t" else parts.get(n.tag, "") for n in node.iter()).strip()

    def blocks(parent: Any) -> list[str]:
        out: list[str] = []
        for node in parent:
            if node.tag == f"{WORD}p":
                style = node.find(f"{WORD}pPr/{WORD}pStyle")
                heading = style is not None and re.match(r"(?i)(heading|t[ií]?tulo|title)", style.get(f"{WORD}val", ""))
                out.append(f"# {text(node)}" if heading and text(node) else text(node))
            elif node.tag == f"{WORD}tbl":
                out += ["; ".join(c for c in (text(cell) for cell in row.findall(f"{WORD}tc")) if c) for row in node.iter(f"{WORD}tr")]
            elif node.tag == f"{WORD}sdt":
                content = node.find(f"{WORD}sdtContent")
                out += blocks(content) if content is not None else []
        return out

    return "\n\n".join(b for b in (blocks(body) if body is not None else []) if b)


def read_document(path: Path) -> str:
    """Plain text of a supported document. PDF needs pypdf (already in requirements)."""
    suffix = path.suffix.lower()
    if suffix in {".md", ".txt"}:
        return path.read_text(encoding="utf-8-sig", errors="replace")
    if suffix in {".html", ".htm"}:
        parser = _TextOnly()
        parser.feed(path.read_text(encoding="utf-8-sig", errors="replace"))
        return re.sub(r"[ \t]+", " ", "".join(parser.parts)).strip()
    if suffix == ".csv":
        reader = csv.DictReader(io.StringIO(path.read_text(encoding="utf-8-sig", errors="replace")))
        return "\n\n".join("; ".join(f"{k}: {v}" for k, v in row.items() if v not in (None, "")) for row in reader)
    if suffix == ".json":
        return "\n".join(_flatten(json.loads(path.read_text(encoding="utf-8-sig"))))
    if suffix == ".pdf":
        return "\n\n".join(pdf_page_texts(path))
    if suffix == ".docx":
        return _read_docx(path)
    raise KnowledgeBaseError(f"unsupported format: {suffix}")


def redact(text: str) -> tuple[str, dict[str, int]]:
    """PII and secrets never reach the embedder or the index (counts only, no values)."""
    counts: dict[str, int] = {}
    for kind, patterns in (("secret", SECRET_PATTERNS), ("pii", PII_PATTERNS)):
        for name, pattern in patterns.items():
            text, found = pattern.subn(f"[{kind.upper()}:{name}]", text)
            if found:
                counts[f"{kind}:{name}"] = counts.get(f"{kind}:{name}", 0) + found
    return text, counts


class HttpEmbedder:
    """OpenAI-compatible /embeddings endpoint (OpenAI, Voyage). The key comes only from an environment variable."""

    def __init__(self, name: str, url: str, model: str, api_key_env: str,
                 transport: Callable[[str, dict[str, Any], dict[str, str]], dict[str, Any]] | None = None) -> None:
        key = os.environ.get(api_key_env, "")
        if not key:
            raise KnowledgeBaseError(f"embedder {name} needs the environment variable {api_key_env}")
        self.url, self.model, self._key = url, model, key
        self.model_id = f"{name}-{model}"
        self.dimension = 0
        self._transport = transport or self._post

    @staticmethod
    def _post(url: str, body: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
        request = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
        with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310 - fixed https URL from the policy
            return json.loads(response.read().decode("utf-8"))

    def embed(self, texts: list[str]) -> np.ndarray:
        rows: list[list[float]] = []
        for start in range(0, len(texts), 64):
            reply = self._transport(self.url, {"model": self.model, "input": texts[start:start + 64]},
                                    {"Authorization": f"Bearer {self._key}", "Content-Type": "application/json"})
            rows += [item["embedding"] for item in sorted(reply["data"], key=lambda item: item["index"])]
        matrix = np.asarray(rows, dtype=np.float32)
        self.dimension = int(matrix.shape[1]) if matrix.size else self.dimension
        norms = np.linalg.norm(matrix, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        return matrix / norms


def build_embedder(policy: dict[str, Any], name: str, transport: Any = None) -> Any:
    config = policy["embedders"].get(name)
    if not isinstance(config, dict):
        raise KnowledgeBaseError(f"unknown embedder {name}; options: {', '.join(k for k in policy['embedders'] if k != 'default')}")
    if config["kind"] == "local":
        return HashingEmbedder(int(config["dimension"]))
    return HttpEmbedder(name, config["url"], config["model"], config["api_key_env"], transport)
