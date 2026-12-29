"""Trigger locally configured n8n production webhooks after human approval."""
from __future__ import annotations

import json
import re
from urllib.parse import urlsplit

import requests

from core import confirm, outcome
from memory.config_manager import load_api_keys

_NAME = re.compile(r"^[A-Za-z0-9_-]{1,60}$")
_PATH = re.compile(r"^/webhook/[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*$")
_MAX_PAYLOAD = 400


def _configuration() -> tuple[str, dict, str]:
    cfg = load_api_keys().get("n8n") or {}
    if not isinstance(cfg, dict):
        raise ValueError("n8n configuration must be an object")
    base = str(cfg.get("base_url") or "http://127.0.0.1:5678").strip().rstrip("/")
    url = urlsplit(base)
    if (len(base) > 150 or url.scheme not in ("http", "https")
            or url.hostname not in ("localhost", "127.0.0.1", "::1")
            or url.username or url.password or url.path or url.query or url.fragment):
        raise ValueError("n8n base_url must be a loopback HTTP(S) URL without a path")
    try:
        _ = url.port
    except ValueError as exc:
        raise ValueError("n8n base_url has an invalid port") from exc
    workflows = cfg.get("workflows") or {}
    if not isinstance(workflows, dict):
        raise ValueError("n8n workflows must be an object")
    if any(not isinstance(name, str) or not _NAME.fullmatch(name)
           or not isinstance(path, str) or len(path) > 160 or not _PATH.fullmatch(path)
           for name, path in workflows.items()):
        raise ValueError("each n8n workflow must have a valid name and production webhook path")
    token = cfg.get("bearer_token") or ""
    if not isinstance(token, str) or "\n" in token or "\r" in token:
        raise ValueError("n8n bearer_token is invalid")
    return base, workflows, token


def _submit(base: str, path: str, token: str, payload: dict, name: str) -> str:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        with requests.Session() as session:
            session.trust_env = False
            response = session.post(base + path, json=payload, headers=headers,
                                    timeout=(3, 30), allow_redirects=False)
    except requests.RequestException as exc:
        print(f"[n8n] Request failed: {type(exc).__name__}")
        return outcome.unverified("n8n_workflow", "the webhook request failed or timed out; "
                                  "the workflow may already have started, so do not retry automatically",
                                  workflow=name)
    if not 200 <= response.status_code < 300:
        return outcome.unverified("n8n_workflow", "the webhook returned an error or redirect; "
                                  "the workflow may already have started, so do not retry automatically",
                                  workflow=name, http_status=response.status_code)
    return outcome.unverified("n8n_workflow", "n8n accepted the request; workflow completion "
                              "and its effects have not been verified", workflow=name)


def n8n_workflow(parameters: dict, player=None) -> str:
    try:
        base, workflows, token = _configuration()
    except (TypeError, ValueError) as exc:
        return outcome.failed("n8n_workflow", str(exc))
    args = parameters or {}
    action = str(args.get("action") or "list").strip().lower()
    if action == "list":
        names = sorted(workflows)
        if not names:
            return outcome.failed("n8n_workflow", "no valid n8n workflows are configured")
        return outcome.done("n8n_workflow", configured=", ".join(names),
                            note="configured only; connection and workflow state not checked")
    if action != "run":
        return outcome.failed("n8n_workflow", "unknown action")
    name = str(args.get("workflow") or "").strip()
    path = workflows.get(name)
    if not _NAME.fullmatch(name) or not isinstance(path, str) or not _PATH.fullmatch(path):
        return outcome.failed("n8n_workflow", "workflow is not configured with a valid production webhook")
    raw = args.get("payload") or "{}"
    if not isinstance(raw, str) or len(raw) > _MAX_PAYLOAD:
        return outcome.failed("n8n_workflow", "payload must be a JSON object of at most 400 characters")
    try:
        def reject_constant(value):
            raise ValueError(f"invalid JSON number: {value}")

        payload = json.loads(raw, parse_constant=reject_constant)
        if not isinstance(payload, dict):
            raise ValueError("payload must be a JSON object")
    except (ValueError, RecursionError) as exc:
        return outcome.failed("n8n_workflow", f"invalid payload: {exc}")
    shown_payload = json.dumps(payload, ensure_ascii=True, separators=(",", ":"))
    if len(shown_payload) > _MAX_PAYLOAD:
        return outcome.failed("n8n_workflow", "payload is too large to display for approval")
    if confirm.pending_title():
        return outcome.ask("n8n_workflow", "another confirmation is already pending")
    detail = f"Workflow: {name}\nWebhook: {base}{path}\nPayload: {shown_payload}"
    def report(result):
        if player:
            player.write_log(f"SYS: {result}")
        else:
            print(f"[n8n] {result}")

    return confirm.request(
        key="n8n_workflow", title="Run n8n workflow", detail=detail,
        run=lambda: _submit(base, path, token, payload, name),
        report=report,
    )


TOOL = {
    "name": "n8n_workflow",
    "description": (
        "List configured local n8n workflows or request one by name with a JSON object payload. "
        "Every run requires the person to approve it on the HUD. A webhook response does not "
        "prove the workflow completed. Never claim an approval or a completed workflow."
    ),
    "brief": "List or request a configured local n8n workflow; runs require HUD approval.",
    "tier": "extra",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "enum": ["list", "run"]},
            "workflow": {"type": "STRING", "description": "Locally configured workflow name"},
            "payload": {"type": "STRING", "description": "JSON object to send to the webhook"},
        },
        "required": ["action"],
    },
    "handler": n8n_workflow,
}
