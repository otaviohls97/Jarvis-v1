"""
MARK LIV — one-time setup.

Installs the Python dependencies for THIS operating system only: the OS-specific
packages in requirements.txt carry `sys_platform` markers, so a macOS or Linux
user never pulls Windows-only libraries (and vice-versa). Then it fetches the
local Whisper base model and Playwright browsers needed for web automation.
On Windows it also attempts to provision n8n using an existing Docker Desktop.

Two things it deliberately does NOT install:
  * the optional local wake word ("Hey Jarvis") — one-click, opt-in, from
    ⚙ → WAKE WORD inside the app;
  * anything for the avatar — the holographic head renders in software on the
    PyQt6 and numpy already listed here. No GPU, no OpenGL, no extra packages.
"""
import platform
import os
import shutil
import subprocess
import sys
from pathlib import Path

OS = platform.system()  # "Windows" | "Darwin" | "Linux"
HERE = Path(__file__).resolve().parent

MIN_PY = (3, 11)        # hard floor: below this the syntax used here won't parse
MAX_PY = (3, 13)        # highest version this is actually tested on


def _run(label: str, args: list[str]) -> None:
    print(f"\n▶ {label}")
    subprocess.run(args, check=True)


def _check_python() -> None:
    """Fail immediately and clearly rather than deep inside a pip resolver.

    A wrong interpreter is the single most common way this install goes sideways,
    and the error it produces on its own names a wheel, not the real problem.
    """
    v = sys.version_info[:2]
    if v > MAX_PY:
        # Newer is a warning, not a wall. Turning away someone who installed
        # today's Python is a worse first impression than a version that
        # turns out to work fine, and if a wheel really is missing pip says
        # so plainly.
        print(f"\n⚠️  Python {v[0]}.{v[1]} is newer than the "
              f"{MAX_PY[0]}.{MAX_PY[1]} this is tested on. Continuing — if a "
              f"package has no wheel yet, install Python "
              f"{MAX_PY[0]}.{MAX_PY[1]} and run setup with that.")
        return
    if v < MIN_PY:
        print(f"\n❌ Python {v[0]}.{v[1]} detected — MARK LIV needs at "
              f"least Python {MIN_PY[0]}.{MIN_PY[1]}.")
        print("   Install a supported version and run setup with it, e.g.:")
        print(f"     py -{MIN_PY[0]}.{MIN_PY[1]} setup.py        (Windows)")
        print(f"     python{MIN_PY[0]}.{MIN_PY[1]} setup.py      (macOS / Linux)")
        sys.exit(1)


def _check_assets() -> None:
    """The avatar's face is a shipped file; a truncated clone should say so."""
    face = HERE / "core" / "face_model.obj"
    if not face.exists() or face.stat().st_size < 4096:
        print(
            "\n⚠️  core/face_model.obj is missing or truncated — the avatar will "
            "fall back to the plain glowing core.\n"
            "    Re-clone the repository, or fetch that one file again."
        )


def _install_whisper_model() -> bool:
    """Fetch and verify the small local model used by file/media search."""
    command = (
        "from faster_whisper import WhisperModel; "
        "WhisperModel('base', device='cpu', compute_type='int8', cpu_threads=2)"
    )
    try:
        _run(
            "Downloading/verifying the local Whisper base model (first setup only)…",
            [sys.executable, "-c", command],
        )
        return True
    except (subprocess.CalledProcessError, FileNotFoundError) as exc:
        print(f"\n⚠️  The Whisper model was not ready ({exc}).")
        print("    JARVIS still installs, but local transcription/search needs this model.")
        print("    Retry with:")
        print(f'    "{sys.executable}" -c "{command}"')
        return False


def _install_telegram_calls() -> bool:
    """Attempt call dependencies separately from the cross-platform base."""
    try:
        _run("Installing Telegram group-call dependencies…",
             [sys.executable, "-m", "pip", "install", "-r",
              str(HERE / "requirements-telegram-calls.txt")])
    except (subprocess.CalledProcessError, FileNotFoundError) as exc:
        print(f"\n⚠️ Telegram group-call dependencies were not installed ({exc}).")
        print("    The rest of JARVIS can still run; check PyTgCalls platform support.")
        return False
    missing = [name for name in ("ffmpeg", "ffprobe") if not shutil.which(name)]
    if missing:
        print("\n⚠️ Telegram audio playback also requires ffmpeg and ffprobe on PATH.")
        print("    Missing: " + ", ".join(missing))
        return False
    return True


def _install_meowcaller() -> bool:
    """Build the optional linked-device sidecar when Go and a C compiler exist."""
    go = shutil.which("go")
    if not go:
        print("\n⚠️ WhatsApp sidecar not built: Go 1.25+ and a C compiler are required.")
        return False
    if OS == "Windows":
        root = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    elif OS == "Darwin":
        root = Path.home() / "Library" / "Application Support"
    else:
        root = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    binary = root / "Jarvis" / "meowcaller" / "bin" / (
        "jarvis-meowcaller.exe" if OS == "Windows" else "jarvis-meowcaller")
    try:
        binary.parent.mkdir(parents=True, exist_ok=True)
        print("\n▶ Building optional WhatsApp sidecar (Go modules may be downloaded)…")
        subprocess.run([go, "build", "-mod=readonly", "-o", str(binary), "."],
                       cwd=HERE / "integrations" / "meowcaller", check=True, timeout=600)
        return binary.is_file()
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"\n⚠️ WhatsApp sidecar not built ({exc}); JARVIS still works.")
        print("    Install Go 1.25+ and a C compiler, then rerun setup.py.")
        return False


def _install_n8n() -> bool:
    from core import n8n_service
    try:
        print("\n▶ Installing and starting the local n8n service…")
        print(f"   {n8n_service.start(install=True)}")
        return True
    except n8n_service.ServiceError as exc:
        print(f"\n⚠️  n8n is not ready: {exc}")
        print("    Install/start Docker Desktop with WSL 2, then rerun setup.py.")
        return False


def main() -> None:
    print(f"⚙  MARK LIV setup — detected OS: {OS or 'unknown'}, "
          f"Python {sys.version_info[0]}.{sys.version_info[1]}")
    _check_python()

    # requirements.txt filters OS-specific extras by itself via pip markers.
    _run("Installing Python dependencies (OS-specific extras auto-filtered)…",
         [sys.executable, "-m", "pip", "install", "-r", "requirements.txt"])

    whisper_ready = _install_whisper_model()
    telegram_calls_ready = _install_telegram_calls()
    meowcaller_ready = _install_meowcaller()

    # Chromium covers Chrome/Edge/Opera/Brave/Vivaldi; Firefox for Firefox.
    # (Safari automation additionally needs: python -m playwright install webkit)
    # Not fatal: these are a few hundred megabytes from a CDN that a corporate
    # network or a flaky connection can refuse, and everything except browser
    # automation works without them. Failing the whole install there would send
    # a user away from a working app.
    try:
        _run("Installing Playwright browsers (chromium + firefox)…",
             [sys.executable, "-m", "playwright", "install", "chromium", "firefox"])
    except (subprocess.CalledProcessError, FileNotFoundError) as e:
        print(f"\n⚠️  Playwright browsers were not installed ({e}).")
        print("    Everything except browser automation works. Retry later with:")
        print(f'    {sys.executable} -m playwright install chromium firefox')

    _check_assets()

    # ── OS-specific post-install notes ────────────────────────────────────────
    n8n_ready = None
    if OS == "Windows":
        n8n_ready = _install_n8n()
        try:
            import win32com.client  # noqa: F401
        except ImportError:
            postinstall = Path(sys.executable).parent / "Scripts" / "pywin32_postinstall.py"
            print(
                "\n⚠️  pywin32 did not register correctly — desktop-shortcut "
                "creation will use a slower fallback. To fix it, run:\n"
                f'    "{sys.executable}" -m pip install --force-reinstall pywin32\n'
                f'    "{sys.executable}" "{postinstall}" -install'
            )
    elif OS == "Linux":
        print(
            "\nℹ️  Linux note — a few voice-controlled OS actions shell out to "
            "native tools. Install the ones you'll use via your package manager:\n"
            "    • volume      → pulseaudio-utils   (pactl)\n"
            "    • brightness  → brightnessctl\n"
            "    • reminders   → systemd (systemd-run) or 'at'\n"
            "    • open URLs   → xdg-utils          (xdg-open)"
        )
    elif OS == "Darwin":
        print(
            "\nℹ️  macOS note — volume, brightness and reminders use the built-in "
            "'osascript' / LaunchAgents, so no extra tools are required.\n"
            "    For Safari automation only: python -m playwright install webkit"
        )

    if whisper_ready and telegram_calls_ready and meowcaller_ready and n8n_ready is not False:
        print("\n✅ JARVIS base setup complete!")
    else:
        print("\n⚠️ Setup completed with missing components. See the messages above.")
    if OS == "Windows":
        print("   WhatsApp group and outbound calls are not integrated.")
    print("   1) Launch it:  python main.py")
    print("   2) Paste your free Gemini API key when the setup screen appears.")
    print("   3) (Optional) Enable 'Hey Jarvis' from ⚙ → WAKE WORD.")


if __name__ == "__main__":
    main()
