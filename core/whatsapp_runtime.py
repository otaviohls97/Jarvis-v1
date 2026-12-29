"""Share the desktop task engine with the native WhatsApp panel."""
import threading

_lock = threading.Lock()
_engine = None
_player = None


def configure(engine, player):
    global _engine, _player
    with _lock:
        _engine, _player = engine, player


def get():
    with _lock:
        return _engine, _player
