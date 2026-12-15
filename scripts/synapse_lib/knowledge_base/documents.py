"""Document readers, redaction and embedders of the knowledge base (config/rag_policy.json)."""

from __future__ import annotations

import csv
import io
import json
import os
import re
import urllib.request
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable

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
        try:
            from pypdf import PdfReader  # noqa: PLC0415 - optional dependency, only for PDFs
        except ImportError as error:  # pragma: no cover - pypdf is in requirements.txt
            raise KnowledgeBaseError("PDF needs pypdf: pip install pypdf") from error
        return "\n\n".join(page.extract_text() or "" for page in PdfReader(str(path)).pages)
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
