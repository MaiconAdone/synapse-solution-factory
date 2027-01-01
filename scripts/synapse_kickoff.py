"""Kickoff questionnaire (templates/business/kickoff_questionnaire.md): what is missing and the command that creates the project.

    python scripts/synapse_kickoff.py <questionario preenchido>

It creates nothing: the person confirms the briefing in chat and runs the command.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
from pathlib import Path
from typing import Any

MODULES = {"dados": "data_engineering", "engenharia de dados": "data_engineering", "analise": "analytics", "ml": "ml", "ia": "ai", "chatbot": "chatbot"}
RISKS = ("baixo", "medio", "alto", "critico")
QUESTION = re.compile(r"(?m)^### (?P<text>.+?) <!-- (?P<field>\w+)(?P<required>\*?) -->[ \t]*$")


def plain(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text.lower()) if not unicodedata.combining(c)).strip()


def read(text: str) -> list[dict[str, Any]]:
    found = list(QUESTION.finditer(text))
    answers = []
    for index, match in enumerate(found):
        body = text[match.end(): found[index + 1].start() if index + 1 < len(found) else len(text)]
        body = re.split(r"(?m)^## ", body)[0]
        answers.append({"field": match["field"], "question": match["text"], "required": bool(match["required"]), "answer": " ".join(body.split())})
    return answers


def review(answers: list[dict[str, Any]]) -> dict[str, Any]:
    given = {item["field"]: item["answer"] for item in answers}
    problems = []
    if given.get("NomeProjeto") and not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{1,40}", given["NomeProjeto"]):
        problems.append("NomeProjeto: use só letras, números e _")
    wanted = [plain(part) for part in re.split(r",|;|\be\b", given.get("Modulos", "")) if part.strip()]
    unknown = [part for part in wanted if part not in MODULES]
    if unknown:
        problems.append(f"Modulos: não conheço {', '.join(unknown)}; use {', '.join(k for k in MODULES if k != 'engenharia de dados')}")
    if given.get("RiskLevel") and plain(given["RiskLevel"]) not in RISKS:
        problems.append(f"RiskLevel: use {', '.join(RISKS)}")
    missing = [item["question"] for item in answers if item["required"] and not item["answer"]]
    result: dict[str, Any] = {"ready": not missing and not problems, "ask_before_creating": missing, "problems": problems,
                              "ask_later": [item["question"] for item in answers if not item["required"] and not item["answer"]], "command": None}
    if result["ready"]:
        given["Modulos"] = ",".join(dict.fromkeys(MODULES[part] for part in wanted))
        given["RiskLevel"] = plain(given["RiskLevel"])
        quoted = " ".join(f"-{item['field']} '{_quote(given[item['field']])}'" for item in answers if item["required"])
        result["command"] = f"powershell -NoProfile -ExecutionPolicy Bypass -Command \"& .\\scripts\\create_ai_project.ps1 {quoted}\""
    return result


def _quote(text: str) -> str:
    """Safe inside the single quotes of PowerShell, itself inside double quotes."""
    return re.sub(r"[\"`$]", "", text).replace("'", "''").replace("’", "''").replace("‘", "''")


def main() -> int:
    parser = argparse.ArgumentParser(description="Review a filled kickoff questionnaire.")
    parser.add_argument("file", type=Path)
    path = parser.parse_args().file
    try:
        answers = read(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError) as error:
        print(json.dumps({"ready": False, "error": f"could not read {path}: {type(error).__name__}"}, ensure_ascii=False))
        return 2
    if not answers:
        print(json.dumps({"ready": False, "error": "no question of templates/business/kickoff_questionnaire.md was found in this file"}, ensure_ascii=False))
        return 2
    result = review(answers)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result["ready"] else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    raise SystemExit(main())
