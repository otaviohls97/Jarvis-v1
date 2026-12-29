"""Run TradingAgents research through its installed CLI; never place trades."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess

from core import confirm, outcome
from core.local_agent_api import LocalAgentError
from memory.config_manager import load_api_keys

_MODEL = re.compile(r"^[A-Za-z0-9_.:/+-]{1,160}$")
_MAX_OUTPUT = 24_000


def _configuration():
    cfg = load_api_keys().get("trading_agents") or {}
    if not isinstance(cfg, dict):
        raise LocalAgentError("trading_agents configuration must be an object")
    executable = str(cfg.get("executable") or "tradingagents").strip()
    if not executable or len(executable) > 260 or any(c in executable for c in "\r\n"):
        raise LocalAgentError("TradingAgents executable path is invalid")
    path = shutil.which(executable)
    if path is None:
        raise LocalAgentError("TradingAgents CLI is not installed or not on PATH")
    base_url = str(cfg.get("base_url") or "").strip()
    model = str(cfg.get("model") or "").strip()
    env_values = {}
    if base_url:
        from core.integration_ui import local_origin
        try:
            local_origin(base_url)
        except ValueError as exc:
            raise LocalAgentError("TradingAgents base_url must be a local HTTP(S) URL") from exc
        if not model or not _MODEL.fullmatch(model):
            raise LocalAgentError("configure a valid model name with the local base_url")
        env_values = {"TRADINGAGENTS_BASE_URL": base_url,
                      "TRADINGAGENTS_MODEL": model}
    elif model:
        raise LocalAgentError("a TradingAgents model override requires a local base_url")
    return path, env_values


def trading_agents(parameters: dict, player=None) -> str:
    args = parameters or {}
    action = str(args.get("action") or "").strip().lower()
    try:
        executable, env_values = _configuration()
        if action == "status":
            return outcome.done("trading_agents", installed=True,
                                model=env_values.get("TRADINGAGENTS_MODEL"),
                                backend="local" if env_values else "configured CLI default")
        if action != "research":
            raise LocalAgentError("action must be status or research")
        question = args.get("question")
        if not isinstance(question, str) or not question.strip() or len(question) > 1000:
            raise LocalAgentError("question must contain 1–1000 characters")
        if confirm.pending_title():
            return outcome.ask("trading_agents", "another confirmation is already pending")
        command = [executable, "-p", question.strip(), "--json"]

        def run():
            env = dict(os.environ)
            env.update(env_values)
            try:
                proc = subprocess.run(command, capture_output=True, text=True,
                                      encoding="utf-8", errors="replace", timeout=900,
                                      check=False, env=env, shell=False)
            except subprocess.TimeoutExpired:
                return outcome.unverified(
                    "trading_agents", "the CLI timed out; its research may have completed partially")
            except OSError as exc:
                return outcome.failed("trading_agents", f"could not start CLI ({type(exc).__name__})")
            stdout = proc.stdout[-_MAX_OUTPUT:]
            stderr = proc.stderr[-2000:]
            if proc.returncode == 3 and stdout.strip():
                return (outcome.unverified(
                    "trading_agents", "the CLI stopped at a usage limit; its analysis is partial")
                        + "\n" + outcome.untrusted("trading-agents", stdout))
            if proc.returncode:
                return outcome.failed("trading_agents", "research CLI exited with an error",
                                      exit_code=proc.returncode)
            if not stdout.strip():
                return outcome.failed("trading_agents", "research CLI returned no result")
            result = outcome.done("trading_agents", analysis_ready=True)
            if stderr.strip():
                result += "\n" + outcome.untrusted("trading-agents-warning", stderr[-1000:])
            return result + "\n" + outcome.untrusted("trading-agents", stdout)

        detail = (f"Question: {json.dumps(question.strip(), ensure_ascii=True)}\n"
                  f"Backend: {'local configured model' if env_values else 'CLI configuration'}\n"
                  "Market-data providers and the CLI's configured model may receive this question. "
                  "This action is analysis only and cannot place orders.")
        return confirm.request(
            key="trading_agents_research", title="Run TradingAgents analysis",
            detail=detail, run=run, report=_report_callback(player))
    except LocalAgentError as exc:
        return outcome.failed("trading_agents", str(exc))


def _report_callback(player):
    def report(result):
        if player:
            player.show_content("TRADINGAGENTS", result[:12_000])
        else:
            print(f"[TradingAgents] {result}")
    return report


TOOL = {
    "name": "trading_agents",
    "description": (
        "Run the installed TradingAgents command-line research tool for a financial-market "
        "question, or check whether it is installed. Research is not investment advice and "
        "this action cannot place orders. Every analysis needs on-screen approval because "
        "the configured model and market-data providers may receive the question."
    ),
    "brief": "Run TradingAgents market analysis after approval; it cannot place trades.",
    "tier": "extra",
    "behavior": "NON_BLOCKING",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "enum": ["status", "research"]},
            "question": {"type": "STRING"},
        },
        "required": ["action"],
    },
    "handler": trading_agents,
}
