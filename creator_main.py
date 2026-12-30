"""creator_main.py — Standalone entry point for Jarvis Creator (Gemma + L5).

Runs simultaneously alongside ``main.py`` (Jarvis PC), using Gemma instead of
Ollama, keeping full Level 5 permissions and commands, and continuously merging
memory bidirectionally with Jarvis PC.

Examples:
    python creator_main.py --status
    python creator_main.py --sync-now
    python creator_main.py --list-commands
    python creator_main.py --sync-url https://meu-pc.tailnet.ts.net --pairing-key KEY
"""
from __future__ import annotations

import argparse
import json
import sys

from core.jarvis_creator import (
    DEFAULT_GEMMA_MODEL,
    DEFAULT_GEMMA_URL,
    DEFAULT_SYNC_INTERVAL_SECS,
    JarvisCreator,
    list_available_commands,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Jarvis Creator — Gemma-powered Level 5 twin of Jarvis PC")
    parser.add_argument("--gemma-url", default=DEFAULT_GEMMA_URL, help="Local Gemma OpenAI-compatible URL")
    parser.add_argument("--gemma-model", default=DEFAULT_GEMMA_MODEL, help="Local Gemma model identifier")
    parser.add_argument("--sync-url", default="", help="Remote Jarvis PC URL (empty = direct local merge)")
    parser.add_argument("--pairing-key", default="", help="Pairing key for remote Jarvis PC sync")
    parser.add_argument("--interval", type=float, default=DEFAULT_SYNC_INTERVAL_SECS, help="Sync interval (seconds)")
    parser.add_argument("--status", action="store_true", help="Print Jarvis Creator status as JSON and exit")
    parser.add_argument("--sync-now", action="store_true", help="Run a single bidirectional memory merge and exit")
    parser.add_argument("--list-commands", action="store_true", help="List all PC-parity commands and permissions")
    parser.add_argument("--ask", default="", help="Ask a single prompt to the local Gemma model and exit")
    args = parser.parse_args(argv)

    creator = JarvisCreator(
        gemma_url=args.gemma_url,
        gemma_model=args.gemma_model,
        sync_url=args.sync_url,
        pairing_key=args.pairing_key,
    )

    if args.list_commands:
        print(json.dumps(list_available_commands(), indent=2, ensure_ascii=False))
        return 0
    if args.sync_now:
        print(json.dumps(creator.sync_once(), indent=2, ensure_ascii=False))
        return 0
    if args.status:
        print(json.dumps(creator.status(), indent=2, ensure_ascii=False))
        return 0
    if args.ask:
        creator.sync_once()
        print(creator.ask_gemma(args.ask))
        return 0

    creator.start_background_sync(interval_secs=args.interval)
    print(f"[Jarvis Creator] Ativo (Nível 5, motor Gemma: {creator.gemma_model}, sync: {creator.sync_url or 'local'}).")
    print("[Jarvis Creator] Digite um comando ou pergunta ('sair' para encerrar):")
    try:
        for line in sys.stdin:
            text = line.strip()
            if not text:
                continue
            if text.lower() in ("sair", "exit", "quit"):
                break
            try:
                reply = creator.ask_gemma(text)
                print(f"\nJarvis Creator: {reply}\n")
                creator.record_event(f"Prompt: {text}")
            except Exception as exc:
                print(f"[Jarvis Creator] Erro ao consultar Gemma ({type(exc).__name__}): {exc}")
    except KeyboardInterrupt:
        pass
    finally:
        creator.stop_background_sync()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
