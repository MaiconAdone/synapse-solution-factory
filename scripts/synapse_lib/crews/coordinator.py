"""Crew coordinator: reads the project state, delegates each step to its specialist.

Rules (config/crews_policy.json):
- one coordinator per task; specialists run only their listed tools (fixed argv, no shell);
- tools with an autonomy outside `auto` never run here: the run stops at that step
  and prints the exact command for the approver;
- the budget caps tool runs, LLM calls, tokens and minutes;
- every decision goes to a redacted trace, a report and the runs log.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from scripts.synapse_lib.agent_harness import redact
from scripts.synapse_lib.crews.policy import ROOT, autonomy_of, crew, crew_module, is_auto, load_policy
from scripts.synapse_lib.llm_gateway import LlmAdapter, LlmGateway, LlmRequest, estimate_tokens

Runner = Callable[[list[str], Path, int], tuple[int, str]]
STATUS_LABEL = {"done": "concluida", "ready": "pronta", "blocked": "bloqueada", "needs_input": "falta parametro",
                "awaiting_approval": "aguarda aprovacao", "failed": "falhou", "skipped_budget": "sem orcamento", "halted": "parada (halt)"}
TASK_TYPE = {"economy": "summarization", "balanced": "data_pipeline_design"}


def run_process(argv: list[str], cwd: Path, timeout: int) -> tuple[int, str]:
    completed = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=timeout, check=False, encoding="utf-8", errors="replace")
    return completed.returncode, (completed.stdout or "") + (completed.stderr or "")


class CrewError(ValueError):
    """Invalid crew request (unknown crew, bad parameter, missing workdir)."""


class Coordinator:
    def __init__(self, root: Path | None = None, policy: dict[str, Any] | None = None, runner: Runner | None = None,
                 adapters: dict[str, LlmAdapter] | None = None, use_llm: bool = True, clock: Callable[[], float] = time.monotonic) -> None:
        self.root = root or ROOT
        self.policy = policy or load_policy(self.root)
        self.runner = runner or run_process
        self.adapters = adapters
        self.use_llm = use_llm
        self.clock = clock

    # --- inputs -------------------------------------------------------------------------------
    def _params(self, spec: dict[str, Any], params: dict[str, str]) -> dict[str, str]:
        clean = {}
        for name, value in params.items():
            if value in (None, ""):
                continue
            pattern = self.policy["parameters"].get(name)
            if pattern is None or name not in spec["params"]:
                raise CrewError(f"parameter {name} is not used by crew {spec['id']}")
            if not re.match(pattern, str(value)):
                raise CrewError(f"invalid {name}")
            clean[name] = str(value)
        return clean

    def _argv(self, tool_id: str, workdir: Path, params: dict[str, str]) -> list[str] | None:
        python = workdir / ".venv" / "Scripts" / "python.exe"
        values = {"python": str(python if python.exists() else Path(sys.executable)), **params}
        tool = self.policy["tools"][tool_id]
        if tool.get("needs_one_of") and not any(params.get(name) for name in tool["needs_one_of"]):
            return None
        argv = []
        for part in tool["argv"]:
            if any(name not in values for name in re.findall(r"\{(\w+)\}", part)):
                return None
            argv.append(part.format(**values))
        for name, group in tool.get("optional_args", {}).items():  # e.g. --label (supervised) or --task (no target)
            if params.get(name):
                argv += [part.format(**values) for part in group]
        return argv

    def _display(self, tool_id: str, params: dict[str, str]) -> str:
        values = {"python": "python", **{k: v for k, v in params.items()}}
        tool = self.policy["tools"][tool_id]
        parts = [re.sub(r"\{(\w+)\}", lambda m: values.get(m.group(1), f"<{m.group(1)}>"), part) for part in tool["argv"]]
        optional = tool.get("optional_args", {})
        given = [name for name in optional if params.get(name)]
        for name in given:
            parts += [re.sub(r"\{(\w+)\}", lambda m: values[m.group(1)], part) for part in optional[name]]
        if optional and not given:
            parts.append("[" + " | ".join(" ".join(g).replace("{", "<").replace("}", ">") for g in optional.values()) + "]")
        return " ".join(parts)

    @staticmethod
    def _missing(ws: Any, kind: str) -> str | None:
        """Command that records answers only the company has (e.g. owner and scope of the chatbot), while they are missing."""
        ask = getattr(ws, "missing_input", None)
        command: str | None = ask(kind) if ask else None
        return command

    # --- state ---------------------------------------------------------------------------------
    def plan(self, crew_id: str, workdir: Path, params: dict[str, str]) -> dict[str, Any]:
        spec = crew(self.policy, crew_id)
        if not workdir.is_dir():
            raise CrewError(f"workdir {workdir} does not exist")
        clean = self._params(spec, params)
        module = crew_module(crew_id)
        defaults: dict[str, str] = {}
        if hasattr(module, "default_params"):  # e.g. the ML task from the project's ADR
            defaults = {k: v for k, v in module.default_params(workdir, clean).items() if k not in clean}
            clean = self._params(spec, {**clean, **defaults})
        ws = module.Workspace(workdir, clean)
        steps: list[dict[str, Any]] = []
        states: dict[str, str] = {}
        for specialist in spec["specialists"]:
            step = specialist["step"]
            tool = step["tool"]
            if ws.evidence(step["done"]):
                status = "done"
            elif any(states.get(dep) != "done" for dep in step["requires"]):
                status = "blocked"
            elif tool and not is_auto(self.policy, tool):
                status = "awaiting_approval"
            elif tool and self._argv(tool, workdir, clean) is None or self._missing(ws, step["done"]):
                status = "needs_input"
            else:
                status = "ready"
            states[specialist["id"]] = status
            steps.append({"specialist": specialist["id"], "label": specialist["label"], "tool": tool, "autonomy": autonomy_of(self.policy, tool),
                          "status": status,
                          "command": (self._missing(ws, step["done"]) if status == "needs_input" else None) or (self._display(tool, clean) if tool else None)})
        return {"crew": crew_id, "workdir": str(workdir), "params": clean, "defaults_from_project": defaults, "halted": ws.halted(), "steps": steps}

    # --- run -----------------------------------------------------------------------------------
    def run(self, crew_id: str, workdir: Path, params: dict[str, str], by: str = "", dry_run: bool = False) -> dict[str, Any]:
        spec = crew(self.policy, crew_id)
        budget = self.policy["budget"]
        run_id = f"{crew_id}-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:6]}"
        started = self.clock()
        trace: list[dict[str, Any]] = []
        usage = {"tool_runs": 0, "llm_calls": 0, "llm_tokens": 0}

        def log(agent: str, event: str, **detail: Any) -> None:
            trace.append(redact({"at": datetime.now(timezone.utc).isoformat(), "agent": agent, "event": event, **detail}))

        coordinator_id = spec["coordinator"]["id"]
        state = self.plan(crew_id, workdir, params)
        clean = state["params"]
        log(coordinator_id, "start", crew=crew_id, workdir=workdir.name, params=clean, by=by, dry_run=dry_run)
        module = crew_module(crew_id)
        ws = module.Workspace(workdir, clean)
        results: list[dict[str, Any]] = []
        failed: set[str] = set()
        statuses: dict[str, str] = {}
        for specialist in spec["specialists"]:
            sid, step = specialist["id"], specialist["step"]
            current = next(item for item in self.plan(crew_id, workdir, clean)["steps"] if item["specialist"] == sid)
            status = current["status"]
            if any(dep in failed or statuses.get(dep) in {"failed", "halted"} for dep in step["requires"]):
                status = "blocked"
            elif status == "ready" and step["tool"]:
                if ws.halted():
                    status = "halted"
                    log(coordinator_id, "halt", specialist=sid, detail="halt is active; resume needs an approver")
                elif usage["tool_runs"] >= int(budget["max_tool_runs"]) or self.clock() - started > 60 * float(budget["max_minutes"]):
                    status = "skipped_budget"
                    log(coordinator_id, "budget_exhausted", specialist=sid, usage=dict(usage))
                elif dry_run:
                    log(coordinator_id, "would_delegate", specialist=sid, tool=step["tool"], command=current["command"])
                else:
                    argv = self._argv(step["tool"], workdir, clean) or []
                    log(coordinator_id, "delegate", specialist=sid, tool=step["tool"], command=current["command"])
                    usage["tool_runs"] += 1
                    clock0 = self.clock()
                    try:
                        code, output = self.runner(argv, workdir, int(budget["tool_timeout_seconds"]))
                    except subprocess.TimeoutExpired:
                        code, output = 124, "timeout"
                    log(sid, "tool_result", tool=step["tool"], exit_code=code, seconds=round(self.clock() - clock0, 2), output_tail=output[-1500:])
                    # findings_exit_codes: the tool ran and reported problems (data QA); the next specialists treat them
                    ran = code == 0 or code in self.policy["tools"][step["tool"]].get("findings_exit_codes", [])
                    status = "done" if ran and ws.evidence(step["done"]) else "failed"  # e.g. build ran but a gate failed
                    if status == "failed" and ran and self._missing(ws, step["done"]):
                        status = "needs_input"  # the draft is ready and waits for the answers of the company
                    if status == "failed":
                        failed.add(sid)
            elif status == "awaiting_approval":
                log(coordinator_id, "awaiting_approval", specialist=sid, tool=step["tool"], command=current["command"],
                    rule=self.policy["autonomy"]["approval_rule"])
            statuses[sid] = status
            # failed steps are analysed too, so the report explains what to fix
            analysis = module.analyse(specialist["analysis"], ws) if status in {"done", "awaiting_approval", "failed"} or status == "needs_input" and self._missing(ws, step["done"]) else None
            briefing = self._briefing(specialist, analysis, usage, log) if analysis else None
            results.append({"specialist": sid, "label": specialist["label"], "status": status, "tool": step["tool"],
                            "command": self._next_command(ws, step["done"], status, analysis) or current["command"], "analysis": analysis, "briefing": briefing,
                            "asks": specialist.get("asks", []) if status != "blocked" else []})
        outcome = ("failed" if failed else "halted" if "halted" in statuses.values()
                   else "awaiting_approval" if "awaiting_approval" in statuses.values()
                   else "complete" if all(s == "done" for s in statuses.values()) else "partial")
        next_step = next((r for r in results if r["status"] != "done"), None)
        log(coordinator_id, "finish", outcome=outcome, usage=dict(usage))
        summary = {"run_id": run_id, "crew": crew_id, "workdir": workdir.name, "params": clean, "by": by, "dry_run": dry_run,
                   "outcome": outcome, "usage": usage, "steps": {r["specialist"]: r["status"] for r in results},
                   "next": ({"specialist": next_step["specialist"], "status": next_step["status"], "command": next_step["command"]}
                            if next_step else None),
                   "finished_at": datetime.now(timezone.utc).isoformat()}
        report = self._write(run_id, summary, results, trace)
        return {**summary, "report": report, "results": results}

    def _next_command(self, ws: Any, kind: str, status: str, analysis: dict[str, Any] | None) -> str | None:
        if status == "needs_input":
            return self._missing(ws, kind)
        return (analysis or {}).get("fix") if status == "failed" else None

    # --- LLM briefing (optional) ----------------------------------------------------------------
    def _gateway(self) -> LlmGateway | None:
        if not self.use_llm:
            return None
        adapters = self.adapters
        if adapters is None:
            try:
                from scripts.synapse_lib.llm_gateway import AnthropicAdapter  # noqa: PLC0415 - optional dependency

                adapters = {"anthropic": AnthropicAdapter()}
            except Exception:  # noqa: BLE001 - no SDK or key: deterministic run
                return None
        return LlmGateway(adapters, root=ROOT)  # model routing and cost policies of the Synapse

    def _briefing(self, specialist: dict[str, Any], analysis: dict[str, Any], usage: dict[str, int],
                  log: Callable[..., None]) -> str | None:
        budget = self.policy["budget"]
        if usage["llm_calls"] >= int(budget["max_llm_calls"]) or usage["llm_tokens"] >= int(budget["max_llm_tokens"]):
            return None
        gateway = self._gateway()
        if gateway is None:
            return None
        payload = json.dumps({"resumo": analysis["summary"], "decisoes": analysis["decisions"]}, ensure_ascii=False, default=str)[:6000]
        stable = (f"Voce e o especialista '{specialist['label']}' da tripulacao do Synapse. Papel: {specialist['does']}. "
                  "Escreva em portugues, no maximo 6 itens curtos, so com os numeros recebidos; diga o que o usuario precisa decidir. "
                  "Nunca invente dados, tabelas ou resultados.")
        try:
            result = gateway.complete(LlmRequest(task_type=TASK_TYPE.get(specialist["tier"], "summarization"), user_message=payload,
                                                 stable_context=stable, agent_id=specialist["id"], prompt_id="crew-briefing",
                                                 prompt_version="1", max_output_tokens=400))
        except Exception as error:  # noqa: BLE001 - briefing is optional; the deterministic run continues
            log(specialist["id"], "briefing_skipped", reason=f"{type(error).__name__}")
            return None
        text = str(result.get("text") or "")
        usage["llm_calls"] += 1
        usage["llm_tokens"] += estimate_tokens(stable + payload + text)
        log(specialist["id"], "briefing", outcome=result.get("outcome"), model=result.get("model"))
        return text or None

    # --- audit ----------------------------------------------------------------------------------
    def _write(self, run_id: str, summary: dict[str, Any], results: list[dict[str, Any]], trace: list[dict[str, Any]]) -> str:
        audit = self.policy["audit"]
        folder = self.root / audit["dir"] / run_id
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "trace.jsonl").write_text("".join(json.dumps(event, ensure_ascii=False, default=str) + "\n" for event in trace), encoding="utf-8")
        (folder / "report.md").write_text(render_report(summary, results), encoding="utf-8")
        runs = self.root / audit["runs"]
        runs.parent.mkdir(parents=True, exist_ok=True)
        with runs.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(redact(summary), ensure_ascii=False, default=str) + "\n")
        return (folder / "report.md").relative_to(self.root).as_posix()


def render_report(summary: dict[str, Any], results: list[dict[str, Any]]) -> str:
    lines = [f"# Tripulacao {summary['crew']} - {summary['workdir']}", "",
             f"- Execucao: {summary['run_id']} ({'simulacao' if summary['dry_run'] else 'real'}), por {summary['by'] or '-'}",
             f"- Resultado: {summary['outcome']}", f"- Uso: {summary['usage']}", ""]
    if summary["next"]:
        nxt = summary["next"]
        lines += [f"**Proximo passo:** {nxt['specialist']} ({STATUS_LABEL.get(nxt['status'], nxt['status'])})"
                  + (f": `{nxt['command']}`" if nxt["command"] else ""), ""]
    for item in results:
        lines += [f"## {item['label']} - {STATUS_LABEL.get(item['status'], item['status'])}", ""]
        if item["status"] == "awaiting_approval" and item["command"]:
            lines += ["Aprovacao humana: rode no chat do Claude Code ou no terminal:", "", f"    {item['command']}", ""]
        if item["analysis"]:
            lines += [f"- {line}" for line in item["analysis"]["summary"]]
            if item["analysis"].get("details"):  # only in the local report: never sent to the optional LLM briefing
                lines += ["", "O que falhou:"] + [f"- {line}" for line in item["analysis"]["details"]]
            if item["analysis"]["decisions"]:
                lines += ["", "Decisoes para o usuario:"] + [f"- {line}" for line in item["analysis"]["decisions"]]
            if item["status"] in {"failed", "needs_input"} and item["command"]:
                lines += ["", "Comando:", "", f"    {item['command']}"]
        if item["briefing"]:
            lines += ["", "Resumo do especialista (IA):", "", item["briefing"]]
        if item["asks"] and item["status"] != "done":
            lines += ["", "Perguntas:"] + [f"- {ask}" for ask in item["asks"]]
        lines.append("")
    return "\n".join(lines)
