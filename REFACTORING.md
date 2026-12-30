# Phased Refactoring Guide

Mark-LVIII has grown rapidly with new local integrations. Already completed:
- **`dashboard/auth.py`** extracted from `dashboard/server.py` (AES-256-GCM payload crypto, PBKDF2 derivation, pairing code generator, and thread-safe `LoginThrottle`).
- **`memory/config_manager.py`** wired to `core/secretstore.py` so API keys and tokens are encrypted at rest (`DPAPI` on Windows, `AES-256-GCM` + OS key on Linux/macOS) with `0600` POSIX permissions.
- Direct `config/api_keys.json` reads across `core/gemini.py`, `core/llm_client.py`, `dashboard/server.py`, `gui/theme.py`, `gui/window.py`, and 10 `actions/*.py` modules centralized through `memory/config_manager.py` and `core/paths.py`.
- `tools/test_window_control.py` guarded behind `if __name__ == "__main__":` so test runners do not exit during discovery.

## Recommended Next Splits (low-risk, incremental)

| File | Approx. lines | Suggested split |
|---|---:|---|
| `gui/window.py` | ~3,300 | Extract `gui/camera_worker.py` (camera capture loop), `gui/tray.py` (system tray & global shortcuts), and `gui/panels_router.py` (drawer/panel switching). Keep `MainWindow` signals/slots in `gui/window.py`. |
| `main.py` | ~3,257 | Extract `core/session_live.py` (Gemini Live session lifecycle & reconnection), `core/tool_dispatch.py` (tool call execution + logging), and keep `main.py` as the thin CLI/bootstrap entrypoint. |
| `core/screenview.py` | ~3,098 | Split OCR/text extraction (`core/screen_ocr.py`), window/element geometry (`core/screen_tree.py`), and frame diff/caching (`core/screen_cache.py`). |
| `core/cloud.py` | ~2,942 | Split HTTP transport/auth (`core/cloud_client.py`), sync/vault serialization (`core/cloud_vault.py`), and tool wrappers. |
| `dashboard/server.py` | ~1,320 | Next step after `dashboard/auth.py`: split firewall/cert helpers into `dashboard/network.py` and phone routes into a FastAPI `APIRouter` in `dashboard/phone_routes.py`. |

## Guardrails for Every Refactor
1. Preserve existing public imports via re-exports so plugins and tools never break.
2. Respect `AGENTS.md`: never touch Qt widgets outside the main thread; always use `core.gemini` for LLM calls and `memory.config_manager` for config reads/writes.
3. Keep `pytest -q` and `ruff check .` green after each extracted module.
