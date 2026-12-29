"""Use the installed HotClip CLI for approved, caption-locked local exports."""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

from core import confirm, outcome
from memory.config_manager import load_api_keys


def _cli() -> list[str]:
    cfg = load_api_keys().get("hotclip") or {}
    if not isinstance(cfg, dict):
        raise ValueError("HotClip configuration must be an object")
    entry = cfg.get("cli_path")
    if not isinstance(entry, str) or not entry.strip():
        raise ValueError("configure the installed hotclip-mcp dist/cli.cjs path")
    path = Path(entry).expanduser()
    if (not path.is_absolute() or path.drive.startswith("\\\\")
            or path.suffix.lower() not in (".cjs", ".js", ".mjs") or not path.is_file()):
        raise ValueError("HotClip CLI must be an existing absolute .cjs, .js or .mjs file")
    node = shutil.which("node")
    if not node:
        raise ValueError("Node.js is not installed or not on PATH")
    return [node, str(path)]


def _input(value, label, extensions):
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise ValueError(f"{label} must be an absolute local file path")
    path = Path(value).expanduser()
    if (not path.is_absolute() or path.drive.startswith("\\\\")
            or path.suffix.lower() not in extensions or not path.is_file()):
        raise ValueError(f"{label} must be an existing absolute local file with a supported extension")
    return path.resolve()


def _output(value):
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise ValueError("output must be an absolute, new local directory")
    path = Path(value).expanduser()
    if not path.is_absolute() or path.drive.startswith("\\\\") or path.exists() or not path.parent.is_dir():
        raise ValueError("output must be a new absolute directory with an existing parent")
    return path.parent.resolve() / path.name


def _execute(command, output):
    try:
        with tempfile.TemporaryFile(mode="w+b") as logs:
            proc = subprocess.run(command, stdout=logs, stderr=subprocess.STDOUT,
                                  timeout=1800, check=False, shell=False)
            logs.seek(0, 2)
            logs.seek(max(0, logs.tell() - 8000))
            log = logs.read().decode("utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        return outcome.unverified("hotclip", "export timed out; inspect the output directory before retrying")
    except OSError as exc:
        return outcome.failed("hotclip", f"could not start CLI ({type(exc).__name__})")
    if proc.returncode:
        return outcome.failed("hotclip", "CLI failed", exit_code=proc.returncode) + "\n" + \
            outcome.untrusted("hotclip-log", log)
    if not output.is_dir() or not any(p.is_file() for p in output.rglob("*.mp4")):
        return outcome.unverified("hotclip", "CLI finished but no MP4 was found in the output directory")
    return outcome.done("hotclip", output=str(output)) + "\n" + outcome.untrusted("hotclip-log", log)


def hotclip(parameters: dict, player=None) -> str:
    args = parameters or {}
    try:
        command = _cli()
        action = args.get("action")
        if action == "status":
            return outcome.done("hotclip", cli=str(command[1]), node=str(command[0]),
                                note="files found; CLI and media tools not tested")
        if action != "render":
            raise ValueError("action must be status or render")
        video = _input(args.get("video"), "video", {".mp4", ".mov", ".mkv", ".webm"})
        clips = _input(args.get("clips"), "cuts JSON", {".json"})
        subtitles = _input(args.get("subtitles"), "subtitles", {".srt", ".vtt"})
        output = _output(args.get("output"))
        if confirm.pending_title():
            return outcome.ask("hotclip", "another confirmation is already pending")
        cmd = command + ["clip", str(video), "--captions-only", "--clips", str(clips),
                         "--subtitles", str(subtitles), "--out", str(output)]

        def run():
            if output.exists():
                return outcome.failed("hotclip", "output directory already exists; choose a new directory")
            return _execute(cmd, output)

        def report(result):
            if player:
                player.show_content("HOTCLIP", result[:12000])
            else:
                print(f"[HotClip] {result}")

        detail = ("Render using an existing local cut list and subtitles.\n"
                  f"Video: {json.dumps(str(video), ensure_ascii=True)}\n"
                  f"Cuts: {json.dumps(str(clips), ensure_ascii=True)}\n"
                  f"Subtitles: {json.dumps(str(subtitles), ensure_ascii=True)}\n"
                  f"New output directory: {json.dumps(str(output), ensure_ascii=True)}\n"
                  "Review HotClip settings: its own integrations and network access are not "
                  "controlled by JARVIS. No publishing is requested.")
        return confirm.request(key="hotclip_render", title="Render HotClip video",
                               detail=detail, run=run, report=report)
    except (ValueError, OSError) as exc:
        return outcome.failed("hotclip", str(exc))


TOOL = {
    "name": "hotclip",
    "description": ("Check the configured HotClip CLI or render a local video from an existing "
                    "cuts JSON and subtitles. Rendering requires user confirmation; HotClip is "
                    "installed separately and its network access is not controlled by JARVIS."),
    "brief": "Export a local caption-locked HotClip video with approval.",
    "tier": "extra",
    "behavior": "NON_BLOCKING",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "enum": ["status", "render"]},
            "video": {"type": "STRING"},
            "clips": {"type": "STRING"},
            "subtitles": {"type": "STRING"},
            "output": {"type": "STRING"},
        },
        "required": ["action"],
    },
    "handler": hotclip,
}
