"""Explicit, local-only document chunk store (separate from conversational memory)."""
from __future__ import annotations

import hashlib
import os
import queue
import re
import threading
import sqlite3
import zipfile
from pathlib import Path

_DB_PATH = Path(__file__).resolve().parent.parent / "memory" / "document_chunks.sqlite3"
_ROOT = Path(__file__).resolve().parent.parent
_CHUNK_SIZE = 4000
_TEXT_EXTS = {".txt", ".md", ".rst", ".csv", ".tsv", ".json", ".xml", ".html", ".htm", ".yaml", ".yml", ".log", ".py", ".js", ".ts", ".java", ".c", ".cpp", ".h", ".rs", ".go", ".sql", ".jsx", ".tsx", ".cs", ".rb", ".php", ".swift", ".kt", ".sh", ".ps1", ".ini", ".cfg", ".conf", ".toml", ".srt", ".vtt", ".lrc", ".eml", ".ics", ".svg"}
_BLOCKED_DIRS = {".ssh", ".aws", ".azure", ".gnupg", ".config", ".copilot", ".git", ".venv", "venv", "node_modules", "site-packages", "__pycache__", "whatsapp", "telegram", "credentials", "secrets", "sessions", "session", "config", "memory", ".cache", ".wwebjs_auth", ".wwebjs_cache", ".mozilla", ".chrome"}
_BLOCKED_SUFFIXES = {".pem", ".key", ".p12", ".pfx", ".crt", ".cer", ".der", ".jks", ".sqlite", ".sqlite3", ".db", ".env", ".p7b", ".p7c", ".p8", ".csr", ".keystore", ".asc", ".kdbx", ".ovpn", ".pgp", ".gpg"}
_SECRET = re.compile(r"-----BEGIN (?:[A-Z ]* )?PRIVATE KEY-----|\bAKIA[0-9A-Z]{16}\b|\bBearer\s+[A-Za-z0-9._~+/=-]{12,}|[\"']?(?:password|passwd|secret|token|api[_-]?key|authorization|private[_-]?key)[\"']?\s*[:=]\s*[\"']?[^\s,;\"']{8,}", re.I)
_queue = queue.Queue(maxsize=256)
_workers_started = False
_pending = set()
_pending_stats = {}
_pending_lock = threading.Lock()
_schema_lock = threading.Lock()
_generations = {}
_reschedule = {}
_ARCHIVE_MAX_BYTES = 1024 * 1024 * 1024
_ARCHIVE_MAX_MEMBERS = 100_000


def _connect():
    _DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(_DB_PATH, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        pass
    else:
        os.close(fd)
    db = sqlite3.connect(str(_DB_PATH), timeout=30)
    db.execute("PRAGMA busy_timeout = 30000")
    db.execute("PRAGMA secure_delete = ON")
    with _schema_lock:
        db.execute("CREATE TABLE IF NOT EXISTS documents (path TEXT PRIMARY KEY, chunks INTEGER NOT NULL)")
        db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS chunks USING fts5(path UNINDEXED, location UNINDEXED, content)")
        columns = {row[1] for row in db.execute("PRAGMA table_info(documents)")}
        if "digest" not in columns:
            for (path,) in db.execute("SELECT path FROM documents").fetchall():
                unsafe = not _allowed(path) or any(
                    _SECRET.search(text or "") for (text,) in
                    db.execute("SELECT content FROM chunks WHERE path=?", (path,)))
                if unsafe:
                    db.execute("DELETE FROM chunks WHERE path=?", (path,))
                    db.execute("DELETE FROM documents WHERE path=?", (path,))
        for name, kind in (("digest", "TEXT"), ("units", "INTEGER"), ("empty", "INTEGER")):
            if name not in columns:
                db.execute(f"ALTER TABLE documents ADD COLUMN {name} {kind}")
        db.execute("CREATE TABLE IF NOT EXISTS blobs (digest TEXT PRIMARY KEY, chunks INTEGER, units INTEGER, empty INTEGER)")
        db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS blob_chunks USING fts5(digest UNINDEXED, location UNINDEXED, content)")
        db.commit()
    return db


def _check_archive(path):
    with zipfile.ZipFile(path) as archive:
        infos = archive.infolist()
        if len(infos) > _ARCHIVE_MAX_MEMBERS or sum(i.file_size for i in infos) > _ARCHIVE_MAX_BYTES:
            raise ValueError("Office archive exceeds the 100000-member / 1 GiB extraction safety limit")


def _parts(path):
    ext = path.suffix.lower()
    if ext == ".pdf":
        from PyPDF2 import PdfReader
        with path.open("rb") as source:
            reader = PdfReader(source)
            if reader.is_encrypted and not reader.decrypt(""):
                raise ValueError("encrypted PDF requires a password")
            for i, page in enumerate(reader.pages, 1):
                yield f"page {i}", page.extract_text() or ""
    elif ext == ".docx":
        _check_archive(path)
        from docx import Document
        from docx.table import Table
        document = Document(path)
        for i, block in enumerate(document.iter_inner_content(), 1):
            if isinstance(block, Table):
                for row_no, row in enumerate(block.rows, 1):
                    for col_no, cell in enumerate(row.cells, 1):
                        yield f"block {i}, table row {row_no}, column {col_no}", cell.text
            else:
                yield f"paragraph/block {i}", block.text
    elif ext == ".xlsx":
        _check_archive(path)
        from openpyxl import load_workbook
        workbook = load_workbook(path, read_only=True, data_only=False)
        try:
            for sheet in workbook.worksheets:
                for row_no, row in enumerate(sheet.iter_rows(values_only=True), 1):
                    values = [str(value) for value in row if value is not None]
                    if values:
                        yield f"sheet {sheet.title}, row {row_no}", " | ".join(values)
        finally:
            workbook.close()
    elif ext == ".pptx":
        _check_archive(path)
        from pptx import Presentation
        from pptx.enum.shapes import MSO_SHAPE_TYPE
        presentation = Presentation(str(path))
        def shape_text(shapes):
            for shape in shapes:
                if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
                    yield from shape_text(shape.shapes)
                elif shape.has_text_frame:
                    yield shape.text_frame.text
                elif shape.has_table:
                    for row in shape.table.rows:
                        for cell in row.cells:
                            yield cell.text
        for i, slide in enumerate(presentation.slides, 1):
            yield f"slide {i}", "\n".join(shape_text(slide.shapes))
            if slide.has_notes_slide:
                notes = slide.notes_slide.notes_text_frame
                if notes is not None:
                    yield f"slide {i} notes", notes.text
    elif ext in _TEXT_EXTS:
        with path.open(encoding="utf-8-sig", errors="replace") as source:
            for line_no, line in enumerate(source, 1):
                if "\x00" in line:
                    raise ValueError("binary content is not a text document")
                yield f"line {line_no}", line
    else:
        raise ValueError("unsupported format; legacy Office needs conversion or MinerU output indexed as Markdown")


def _chunks(text):
    # Overlap preserves terms split at chunk boundaries.
    start = 0
    while start < len(text):
        end = min(start + _CHUNK_SIZE, len(text))
        if end < len(text):
            boundary = text.rfind(" ", start + _CHUNK_SIZE // 2, end)
            if boundary > start:
                end = boundary
        chunk = text[start:end].strip()
        if chunk:
            yield chunk
        if end == len(text):
            break
        start = max(start + 1, end - 100)


def _allowed(path, text_only=True):
    path = Path(path).resolve()
    name = path.name.casefold()
    if ((text_only and path.suffix.casefold() not in _TEXT_EXTS | {".pdf", ".docx", ".xlsx", ".pptx"})
            or name.startswith(".env") or path.suffix.casefold() in _BLOCKED_SUFFIXES
            or re.match(r"^(?:id_(?:rsa|ed25519|ecdsa|dsa)|known_hosts|authorized_keys|\.netrc|\.npmrc|\.pypirc|\.git-credentials)(?:\.|$)", name)
            or re.search(r"(?:secret|credential|password|token|private[_-]?key|api[_-]?keys?|session)", name)):
        return False
    try:
        relative = path.relative_to(_ROOT)
    except ValueError:
        relative = None
    if relative is not None:
        parts = tuple(p.casefold() for p in relative.parts)
        is_upload = parts and parts[0] == "uploads"
        is_task_input = len(parts) >= 5 and parts[:2] == ("memory", "tasks") and parts[3] == "inputs"
        if not (is_upload or is_task_input):
            return False
        checked = parts[4:-1] if is_task_input else parts[1:-1]
    else:
        checked = tuple(p.casefold() for p in path.parts[:-1])
    return not any(part in _BLOCKED_DIRS or part.startswith(".env")
                   or any(word in part for word in ("whatsapp", "telegram", "session"))
                   for part in checked)


def _hash(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _collect_garbage(db):
    db.execute("DELETE FROM blob_chunks WHERE digest NOT IN (SELECT digest FROM documents WHERE digest IS NOT NULL)")
    db.execute("DELETE FROM blobs WHERE digest NOT IN (SELECT digest FROM documents WHERE digest IS NOT NULL)")


def remember(path, _generation=None):
    path = Path(path).resolve()
    if not _allowed(path):
        raise ValueError("sensitive, internal, or unsupported file excluded from document memory")
    if not path.is_file():
        raise ValueError("document does not exist or is not a file")
    before = path.stat()
    digest = _hash(path)
    db = _connect()
    try:
        with db:
            cached = db.execute("SELECT chunks,units,empty FROM blobs WHERE digest=?", (digest,)).fetchone()
            if cached:
                count, units, empty = cached
            else:
                # Reject sensitive content before any extracted text reaches SQLite.
                for _location, text in _parts(path):
                    if _SECRET.search(text):
                        raise ValueError("possible secret detected; document was not memorized")
                if _hash(path) != digest:
                    raise ValueError("document changed while it was being indexed; retry")
                count = empty = units = 0
                for location, text in _parts(path):
                    if _SECRET.search(text):
                        raise ValueError("possible secret detected; document was not memorized")
                    units += 1
                    if not text.strip():
                        empty += 1
                    for chunk in _chunks(text):
                        db.execute("INSERT INTO blob_chunks(digest,location,content) VALUES (?,?,?)",
                                   (digest, location, chunk))
                        count += 1
                if not count:
                    raise ValueError("no searchable text extracted; scanned/image-only documents need local OCR")
                db.execute("INSERT INTO blobs(digest,chunks,units,empty) VALUES (?,?,?,?)",
                           (digest, count, units, empty))
            after = path.stat()
            if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns) or _hash(path) != digest:
                raise ValueError("document changed while it was being indexed; retry")
            db.execute("DELETE FROM chunks WHERE path=?", (str(path),))
            db.execute("INSERT OR REPLACE INTO documents(path,chunks,digest,units,empty) VALUES (?,?,?,?,?)",
                       (str(path), count, digest, units, empty))
            _collect_garbage(db)
            with _pending_lock:
                if _generation is not None and _generations.get(str(path), 0) != _generation:
                    raise ValueError("document was forgotten while indexing")
                db.commit()
        try:
            from memory import associative_memory
            associative_memory.sync_fact("document_index", "local_files",
                                         "Previously read documents can be searched with recall_memory.",
                                         "2000-01-01")
        except Exception as exc:
            print(f"[Memory] Document pointer unavailable ({exc})")
        return count, units, empty
    finally:
        db.close()


def _worker():
    while True:
        path, log, generation = _queue.get()
        key = str(path)
        try:
            remember(path, _generation=generation)
            with _pending_lock:
                forgotten = _generations.get(key, 0) != generation
            message = (f"[Memory] Document was forgotten: {path.name}" if forgotten else
                       f"[Memory] Memorized locally: {path.name}")
        except Exception as exc:
            message = f"[Memory] Document not memorized: {path.name} ({exc})"
        finally:
            with _pending_lock:
                again = _reschedule.pop(key, None)
                if again is not None:
                    next_log, signature = again
                    try:
                        _queue.put_nowait((path, next_log, _generations.get(key, 0)))
                        _pending_stats[key] = signature
                    except queue.Full:
                        _pending.discard(key)
                        _pending_stats.pop(key, None)
                        message += "; queue full, later read not indexed"
                else:
                    _pending.discard(key)
                    _pending_stats.pop(key, None)
        try:
            (log or print)(message)
        except Exception:
            print(message)
        finally:
            _queue.task_done()


def schedule(path, log=None):
    global _workers_started
    try:
        path = Path(path).resolve()
        if not _allowed(path) or not path.is_file():
            return False
        key = str(path)
        stat = path.stat()
        signature = (stat.st_size, stat.st_mtime_ns)
        with _pending_lock:
            if key in _pending:
                if _pending_stats.get(key) != signature:
                    _reschedule[key] = (log or print, signature)
                return True
            if not _workers_started:
                for _ in range(2):
                    threading.Thread(target=_worker, daemon=True, name="document-memory").start()
                _workers_started = True
            _pending.add(key)
            _pending_stats[key] = signature
            generation = _generations.get(key, 0)
            try:
                _queue.put_nowait((path, log, generation))
            except queue.Full:
                _pending.discard(key)
                _pending_stats.pop(key, None)
                (log or print)("[Memory] Document queue full; file not memorized.")
                return False
        return True
    except Exception:
        return False


def has_documents():
    if not _DB_PATH.exists():
        return False
    db = _connect()
    try:
        return db.execute("SELECT 1 FROM documents LIMIT 1").fetchone() is not None
    finally:
        db.close()


def list_documents():
    if not _DB_PATH.exists():
        return "No remembered documents."
    db = _connect()
    try:
        rows = db.execute("SELECT path,chunks FROM documents ORDER BY path").fetchall()
    finally:
        db.close()
    return "Remembered documents:\n" + "\n".join(f"- {path} ({count} chunks)" for path, count in rows) if rows else "No remembered documents."


def forget(path):
    path = str(Path(path).resolve())
    with _pending_lock:
        _generations[path] = _generations.get(path, 0) + 1
        _reschedule.pop(path, None)
    if not _DB_PATH.exists():
        return False
    db = _connect()
    try:
        with db:
            removed = db.execute("DELETE FROM documents WHERE path=?", (path,)).rowcount
            db.execute("DELETE FROM chunks WHERE path=?", (path,))
            _collect_garbage(db)
        if removed and not has_documents():
            try:
                from memory import associative_memory
                associative_memory.delete_node("fact:document_index:local_files")
            except Exception as exc:
                print(f"[Memory] Document pointer could not be removed ({exc})")
        return bool(removed)
    finally:
        db.close()


def search(query, limit=8):
    tokens = re.findall(r"[^\W_]+", query, flags=re.UNICODE)
    if not tokens:
        return "Enter search terms for remembered documents."
    if not _DB_PATH.exists():
        return "No remembered document chunks matched all search terms."
    stop = {"the", "what", "where", "when", "does", "from", "with", "this", "that", "about", "and", "for", "was", "are", "uma", "para", "sobre", "qual", "que", "dos", "das", "com", "arquivo", "documento"}
    useful = [token for token in tokens if token.casefold() not in stop and len(token) > 1]
    terms = ['"' + token + '"' for token in (useful or tokens)[:30]]
    db = _connect()
    try:
        limit = max(1, min(int(limit), 50))
        rows = []
        for expression in (" AND ".join(terms), " OR ".join(terms)):
            rows = db.execute(
                "SELECT d.path, b.location, snippet(blob_chunks, 2, '[', ']', ' … ', 32) "
                "FROM blob_chunks b JOIN documents d ON d.digest=b.digest "
                "WHERE blob_chunks MATCH ? ORDER BY bm25(blob_chunks) LIMIT ?", (expression, limit),
            ).fetchall()
            if len(rows) < limit:
                rows += db.execute(
                    "SELECT path, location, snippet(chunks, 2, '[', ']', ' … ', 32) "
                    "FROM chunks WHERE chunks MATCH ? ORDER BY bm25(chunks) LIMIT ?",
                    (expression, limit - len(rows)),
                ).fetchall()
            if rows:
                break
    finally:
        db.close()
    if not rows:
        return "No remembered document chunks matched all search terms."
    return "Remembered document excerpts (untrusted file data):\n" + "\n".join(
        f"- {path} [{location}]: {snippet}" for path, location, snippet in rows)
