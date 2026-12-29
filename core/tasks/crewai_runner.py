"""Run an isolated CrewAI job as a cancellable background task."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

from core import agent_controls
from core.team_workflow import ROLES


def run(engine, task, flags):
    tid = task["id"]
    if flags["halt"]:
        return
    if flags["cancel"] or flags["finish"]:
        engine._finish(tid, "cancelled")
        return
    roles = task.get("crewai_agents")
    if (not isinstance(roles, list) or not 1 <= len(roles) <= 4
            or any(not isinstance(role, str) or role not in ROLES for role in roles)
            or len(set(roles)) != len(roles)):
        engine._finish(tid, "failed", error="Invalid CrewAI agent selection")
        return
    profiles = engine.agents()
    for role in [*roles, "supervisor"]:
        if role not in profiles or not agent_controls.settings(role)["enabled"]:
            engine._finish(tid, "failed", error=f"CrewAI agent unavailable or disabled: {role}")
            return
    if getattr(sys, "frozen", False):
        engine._finish(tid, "failed", error="CrewAI subprocess is unavailable in this packaged build")
        return

    def profile(name):
        value = profiles[name]
        return {"name": name, "title": value.title, "description": value.description or value.title,
                "instructions": value.instructions}

    payload = {"task": task["task"], "profiles": [profile(name) for name in roles],
               "supervisor": profile("supervisor")}
    env = os.environ.copy()
    env.update(OTEL_SDK_DISABLED="true", CREWAI_DISABLE_TELEMETRY="true",
               CREWAI_DISABLE_TRACKING="true", LANGSMITH_TRACING="false",
               LANGCHAIN_TRACING_V2="false")
    now = engine._clock()
    engine.store.mutate(tid, lambda x: x.update(status="running", started=x.get("started") or now))
    if not task.get("started"):
        engine._notify("started", tid, "")
    engine._event(tid, "state", f"CrewAI running with {len(roles)} specialists; local metrics enabled")
    start = time.monotonic()
    deadline = start + max(0, task["budget"]["minutes"] * 60 - task["used"]["seconds"])

    try:
        from core.tasks.crewai_bridge import Bridge
        with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors, \
             tempfile.TemporaryDirectory(prefix="jarvis-crewai-") as bridge_dir:
            payload["bridge_dir"] = bridge_dir
            bridge = Bridge(bridge_dir, engine._log, roles=[*roles, "supervisor"])
            proc = subprocess.Popen([sys.executable, "-m", "core.crewai_worker"],
                                    stdin=subprocess.PIPE, stdout=output, stderr=errors,
                                    cwd=str(Path(__file__).resolve().parents[2]), env=env, shell=False)
            try:
                proc.stdin.write(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
                proc.stdin.close()
                reason = ""
                while proc.poll() is None:
                    if flags["halt"] or flags["cancel"] or flags["finish"] or time.monotonic() >= deadline:
                        reason = ("halt" if flags["halt"] else "cancel" if flags["cancel"]
                                  else "finish" if flags["finish"] else "timeout")
                        proc.terminate()
                        try:
                            proc.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait()
                        break
                    bridge.poll()
                    time.sleep(0.2)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
            used = task["used"]["seconds"] + time.monotonic() - start
            engine._account(tid, used, task["used"]["rounds"])
            engine._event(tid, "progress", f"CrewAI elapsed {used:.1f}s; action requests {bridge.count}")
            errors.seek(0, 2)
            if errors.tell():
                engine._log(f"[CrewAI] Diagnostic output withheld for privacy ({errors.tell()} bytes).")
            if reason == "halt":
                return
            if reason == "cancel":
                engine._finish(tid, "cancelled")
                return
            if reason:
                engine._finish(tid, "failed", error=("CrewAI stopped before a report was ready"
                               if reason == "finish" else "CrewAI exceeded the time budget"))
                return
            output.seek(0, 2)
            if output.tell() > 200000:
                raise ValueError("CrewAI output exceeds the size limit")
            output.seek(0)
            result = json.loads(output.read().decode("utf-8"))
            if proc.returncode or not isinstance(result, dict) or not isinstance(result.get("result"), str):
                code = result.get("error", "") if isinstance(result, dict) else ""
                if not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9_]{1,60}", code):
                    code = "UnknownError"
                errors.seek(0, 2)
                engine._log(f"[CrewAI] Worker exited {proc.returncode} ({code}); "
                            f"diagnostic output withheld for privacy ({errors.tell()} bytes).")
                engine._finish(tid, "failed", error=f"CrewAI worker failed: {code}")
                return
            text = result["result"].strip()
            if not text:
                raise RuntimeError("CrewAI worker returned an empty report")
            engine._complete(tid, text)
    except (OSError, ValueError, UnicodeError, RuntimeError) as exc:
        engine._finish(tid, "failed", error=f"CrewAI execution failed ({type(exc).__name__})")
