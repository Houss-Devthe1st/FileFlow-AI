"""Document ingestion: Docling (PDF/DOCX/PPTX) + openpyxl (Excel) → SQLite FTS5 + ChromaDB."""

import hashlib
import json
import logging
import os
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Callable

logger = logging.getLogger(__name__)

_BASE      = Path(__file__).parent.parent
DOCS_DIR   = Path(os.getenv("DOCS_DIR",   str(_BASE / "documents")))
DB_PATH    = Path(os.getenv("DB_PATH",    str(_BASE / "data" / "fileflow.db")))
CHROMA_DIR = Path(os.getenv("CHROMA_DIR", str(_BASE / "data" / "chromadb")))

SUPPORTED_EXTS = {".pdf", ".docx", ".pptx", ".xlsx", ".xls", ".txt"}

_chroma_collection = None


# ── ChromaDB singleton ────────────────────────────────────────────────────────

def _get_chroma_collection():
    global _chroma_collection
    if _chroma_collection is None:
        import chromadb
        from chromadb.utils.embedding_functions import SentenceTransformerEmbeddingFunction
        CHROMA_DIR.mkdir(parents=True, exist_ok=True)
        client = chromadb.PersistentClient(path=str(CHROMA_DIR))
        ef = SentenceTransformerEmbeddingFunction(model_name="all-MiniLM-L6-v2")
        _chroma_collection = client.get_or_create_collection(
            name="fileflow_chunks",
            embedding_function=ef,
            metadata={"hnsw:space": "cosine"},
        )
        logger.info("[ingest] ChromaDB collection ready (%d vectors)", _chroma_collection.count())
    return _chroma_collection


# ── Database helpers ──────────────────────────────────────────────────────────

def get_db() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db() -> None:
    conn = get_db()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS chunks (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            source_file TEXT NOT NULL,
            page_ref    TEXT,
            headings    TEXT,
            chunk_text  TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS file_tables (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            source_file TEXT NOT NULL,
            location    TEXT,
            table_text  TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS doc_outlines (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            source_file TEXT NOT NULL UNIQUE,
            outline     TEXT NOT NULL,
            chunk_count INTEGER DEFAULT 0,
            table_count INTEGER DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS indexed_files (
            filename    TEXT PRIMARY KEY,
            mtime       REAL NOT NULL,
            chunk_count INTEGER DEFAULT 0,
            table_count INTEGER DEFAULT 0
        );

        CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
            chunk_text,
            content=chunks,
            content_rowid=id
        );

        CREATE TABLE IF NOT EXISTS chat_history (
            id        TEXT PRIMARY KEY,
            ts        REAL NOT NULL,
            question  TEXT NOT NULL,
            answer    TEXT NOT NULL,
            citations TEXT NOT NULL DEFAULT '[]'
        );

        CREATE TABLE IF NOT EXISTS answer_cache (
            question_hash TEXT PRIMARY KEY,
            question      TEXT NOT NULL,
            answer        TEXT NOT NULL,
            citations     TEXT NOT NULL DEFAULT '[]',
            created_at    REAL NOT NULL
        );
    """)
    conn.commit()
    conn.close()
    logger.info("[ingest] Database ready at %s", DB_PATH)


def get_index_state() -> dict:
    """Read current indexed state from DB — no re-indexing."""
    conn = get_db()
    rows = conn.execute(
        "SELECT source_file, chunk_count FROM doc_outlines ORDER BY source_file"
    ).fetchall()
    conn.close()
    files  = [r["source_file"] for r in rows]
    chunks = sum(r["chunk_count"] for r in rows)
    logger.info("[ingest] DB state: %d chunk(s) from %d file(s)", chunks, len(files))
    return {"chunks": chunks, "files": files, "failed": []}


# ── Cache helpers ─────────────────────────────────────────────────────────────

def _question_hash(question: str) -> str:
    return hashlib.sha256(question.lower().strip().encode()).hexdigest()


def get_cached_answer(question: str) -> dict | None:
    conn = get_db()
    row  = conn.execute(
        "SELECT answer, citations FROM answer_cache WHERE question_hash = ?",
        (_question_hash(question),),
    ).fetchone()
    conn.close()
    if row:
        return {"answer": row["answer"], "citations": json.loads(row["citations"])}
    return None


def save_cached_answer(question: str, answer: str, citations: list) -> None:
    conn = get_db()
    conn.execute(
        "INSERT OR REPLACE INTO answer_cache (question_hash, question, answer, citations, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (_question_hash(question), question, answer, json.dumps(citations), time.time()),
    )
    conn.commit()
    conn.close()


def _clear_answer_cache() -> None:
    conn = get_db()
    conn.execute("DELETE FROM answer_cache")
    conn.commit()
    conn.close()
    logger.info("[ingest] Answer cache cleared")


# ── Chat history helpers ──────────────────────────────────────────────────────

def save_chat_turn(question: str, answer: str, citations: list) -> None:
    conn = get_db()
    conn.execute(
        "INSERT INTO chat_history (id, ts, question, answer, citations) VALUES (?, ?, ?, ?, ?)",
        (str(uuid.uuid4()), time.time(), question, answer, json.dumps(citations)),
    )
    conn.commit()
    conn.close()


def get_chat_history(limit: int = 30) -> list[dict]:
    conn = get_db()
    rows = conn.execute(
        "SELECT id, ts, question, answer, citations FROM chat_history ORDER BY ts DESC LIMIT ?",
        (limit,),
    ).fetchall()
    conn.close()
    result = [
        {
            "id":        r["id"],
            "ts":        r["ts"],
            "question":  r["question"],
            "answer":    r["answer"],
            "citations": json.loads(r["citations"]),
        }
        for r in rows
    ]
    result.reverse()  # oldest first for display
    return result


# ── Docling parsing (PDF / DOCX / PPTX) ──────────────────────────────────────

def _page_ref_from_item(item) -> str:
    try:
        if hasattr(item, "prov") and item.prov:
            p = item.prov[0]
            if hasattr(p, "page_no") and p.page_no:
                return f"page {p.page_no}"
    except Exception:
        pass
    return ""


def _parse_docling(
    filepath: Path,
    progress_fn: Callable[[str], None] | None = None,
) -> tuple[list[dict], list[tuple[str, str]], str]:
    from docling.document_converter import DocumentConverter, PdfFormatOption
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import PdfPipelineOptions
    from docling.chunking import HybridChunker

    def _log(msg: str):
        logger.info("[ingest] %s", msg)
        if progress_fn:
            progress_fn(msg)

    # Enable OCR for PDFs — Docling applies it only to pages where native
    # text extraction is sparse, so regular PDFs stay fast.
    pipeline_options = PdfPipelineOptions(do_ocr=True)
    converter = DocumentConverter(
        format_options={
            InputFormat.PDF: PdfFormatOption(pipeline_options=pipeline_options)
        }
    )

    _log(f"Converting {filepath.name}…")
    result = converter.convert(str(filepath))
    doc    = result.document

    _log(f"Chunking {filepath.name}…")
    chunker    = HybridChunker(
        tokenizer="sentence-transformers/all-MiniLM-L6-v2",
        max_tokens=384,
    )
    raw_chunks = list(chunker.chunk(dl_doc=doc))
    _log(f"  {len(raw_chunks)} chunk(s) produced")

    seen_headings: set[str] = set()
    outline_parts: list[str] = []
    file_chunks: list[dict] = []

    for chunk in raw_chunks:
        page_ref = ""
        try:
            for item in chunk.meta.doc_items:
                page_ref = _page_ref_from_item(item)
                if page_ref:
                    break
        except Exception:
            pass

        headings = chunk.meta.headings or []
        for h in headings:
            h = h.strip()
            if h and h not in seen_headings:
                seen_headings.add(h)
                outline_parts.append(h)

        file_chunks.append({
            "page_ref": page_ref,
            "headings": " > ".join(headings),
            "text":     chunk.text,
        })

    # Extract tables
    file_tables: list[tuple[str, str]] = []
    try:
        for item, _ in doc.iterate_items():
            if hasattr(item, "export_to_markdown"):
                md = item.export_to_markdown()
                if md and md.strip():
                    file_tables.append((_page_ref_from_item(item), md))
    except Exception as e:
        logger.warning("[ingest] Table extraction warning: %s", e)

    _log(f"  {len(file_tables)} table(s) extracted")
    return file_chunks, file_tables, "\n".join(outline_parts)


# ── Plain text parsing ────────────────────────────────────────────────────────

def _parse_text(
    filepath: Path,
) -> tuple[list[dict], list[tuple[str, str]], str]:
    text = filepath.read_text(encoding="utf-8", errors="replace")

    MAX_CHARS = 1500
    paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]

    chunks: list[str] = []
    buffer = ""
    for para in paragraphs:
        if len(buffer) + len(para) + 2 <= MAX_CHARS:
            buffer = (buffer + "\n\n" + para).strip()
        else:
            if buffer:
                chunks.append(buffer)
            if len(para) > MAX_CHARS:
                for i in range(0, len(para), MAX_CHARS):
                    chunks.append(para[i:i + MAX_CHARS])
                buffer = ""
            else:
                buffer = para
    if buffer:
        chunks.append(buffer)

    file_chunks = [{"page_ref": "", "headings": "", "text": c} for c in chunks]
    outline = text.split("\n")[0].strip()[:120] if text.strip() else ""
    return file_chunks, [], outline


# ── Excel parsing (openpyxl) ──────────────────────────────────────────────────

def _cell_str(val) -> str:
    if val is None:
        return ""
    if isinstance(val, float):
        return "" if val != val else f"{val:g}"
    return str(val)


def _parse_excel(
    filepath: Path,
) -> tuple[list[dict], list[tuple[str, str]], str]:
    from openpyxl import load_workbook

    wb = load_workbook(str(filepath), read_only=True, data_only=True)
    file_chunks:   list[dict] = []
    file_tables:   list[tuple[str, str]] = []
    outline_parts: list[str] = []

    for sheet_name in wb.sheetnames:
        ws = wb[sheet_name]
        rows = [
            [_cell_str(cell) for cell in row]
            for row in ws.iter_rows(values_only=True)
            if any(cell is not None for cell in row)
        ]
        if not rows:
            continue

        header    = rows[0]
        col_count = len(header)

        def md_row(r: list[str]) -> str:
            padded = (r + [""] * col_count)[:col_count]
            return "| " + " | ".join(padded) + " |"

        table_md = "\n".join(
            [md_row(header), "| " + " | ".join(["---"] * col_count) + " |"]
            + [md_row(r) for r in rows[1:]]
        )
        sheet_ref = f"sheet: {sheet_name}"
        file_tables.append((sheet_ref, table_md))
        outline_parts.append(sheet_name)
        file_chunks.append({
            "page_ref": sheet_ref,
            "headings": sheet_name,
            "text":     f"Sheet: {sheet_name}\n\n{table_md}",
        })

    wb.close()
    return file_chunks, file_tables, "\n".join(outline_parts)


# ── Per-file indexing ─────────────────────────────────────────────────────────

def index_file(
    filepath: Path,
    progress_cb: Callable[[str], None] | None = None,
) -> dict:
    """Parse and index a single file into SQLite + ChromaDB. Skips unchanged files."""
    filename = filepath.name
    ext      = filepath.suffix.lower()

    def _log(msg: str):
        logger.info("[ingest] %s", msg)
        if progress_cb:
            progress_cb(msg)

    try:
        current_mtime = filepath.stat().st_mtime
    except FileNotFoundError:
        return {"status": "error", "chunks": 0, "tables": 0, "error": "File not found"}

    conn = get_db()
    row  = conn.execute(
        "SELECT mtime FROM indexed_files WHERE filename = ?", (filename,)
    ).fetchone()
    if row and abs(row["mtime"] - current_mtime) < 0.001:
        conn.close()
        _log(f"Skipping {filename} (unchanged)")
        return {"status": "skip", "chunks": 0, "tables": 0}

    try:
        if ext in {".pdf", ".docx", ".pptx"}:
            file_chunks, file_tables, outline = _parse_docling(filepath, _log)
        elif ext in {".xlsx", ".xls"}:
            file_chunks, file_tables, outline = _parse_excel(filepath)
        elif ext == ".txt":
            file_chunks, file_tables, outline = _parse_text(filepath)
        else:
            conn.close()
            return {"status": "error", "chunks": 0, "tables": 0, "error": f"Unsupported: {ext}"}
    except Exception as e:
        conn.close()
        logger.error("[ingest] Parse failed for %s: %s", filename, e)
        return {"status": "error", "chunks": 0, "tables": 0, "error": str(e)}

    _log(f"Storing {len(file_chunks)} chunk(s) for {filename}…")

    conn.execute("DELETE FROM chunks       WHERE source_file = ?", (filename,))
    conn.execute("DELETE FROM file_tables  WHERE source_file = ?", (filename,))
    conn.execute("DELETE FROM doc_outlines WHERE source_file = ?", (filename,))

    try:
        col = _get_chroma_collection()
        col.delete(where={"source_file": filename})
    except Exception as e:
        logger.warning("[ingest] ChromaDB delete warning: %s", e)

    sqlite_ids: list[int] = []
    for chunk in file_chunks:
        cur = conn.execute(
            "INSERT INTO chunks (source_file, page_ref, headings, chunk_text) VALUES (?, ?, ?, ?)",
            (filename, chunk["page_ref"], chunk["headings"], chunk["text"]),
        )
        sqlite_ids.append(cur.lastrowid)

    conn.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('rebuild')")

    for loc, table_md in file_tables:
        conn.execute(
            "INSERT INTO file_tables (source_file, location, table_text) VALUES (?, ?, ?)",
            (filename, loc, table_md),
        )
    conn.execute(
        "INSERT OR REPLACE INTO doc_outlines (source_file, outline, chunk_count, table_count) VALUES (?, ?, ?, ?)",
        (filename, outline, len(file_chunks), len(file_tables)),
    )
    conn.execute(
        "INSERT OR REPLACE INTO indexed_files (filename, mtime, chunk_count, table_count) VALUES (?, ?, ?, ?)",
        (filename, current_mtime, len(file_chunks), len(file_tables)),
    )
    conn.commit()
    conn.close()

    if sqlite_ids:
        _log(f"Generating embeddings for {filename}…")
        try:
            col   = _get_chroma_collection()
            BATCH = 100
            for i in range(0, len(file_chunks), BATCH):
                batch_slice = file_chunks[i:i + BATCH]
                col.upsert(
                    ids=[str(sid) for sid in sqlite_ids[i:i + BATCH]],
                    documents=[c["text"] for c in batch_slice],
                    metadatas=[
                        {
                            "source_file": filename,
                            "page_ref":    c["page_ref"] or "",
                            "headings":    c["headings"] or "",
                            "sqlite_id":   sqlite_ids[i + j],
                        }
                        for j, c in enumerate(batch_slice)
                    ],
                )
        except Exception as e:
            logger.error("[ingest] ChromaDB upsert failed: %s — FTS5 search still works", e)

    _clear_answer_cache()
    _log(f"Done: {filename} ({len(file_chunks)} chunks, {len(file_tables)} tables)")
    return {"status": "ok", "chunks": len(file_chunks), "tables": len(file_tables)}


# ── Per-file deletion ─────────────────────────────────────────────────────────

def delete_file(filename: str) -> dict:
    """Remove a file from SQLite, ChromaDB, and disk."""
    conn = get_db()
    conn.execute("DELETE FROM chunks       WHERE source_file = ?", (filename,))
    conn.execute("DELETE FROM file_tables  WHERE source_file = ?", (filename,))
    conn.execute("DELETE FROM doc_outlines WHERE source_file = ?", (filename,))
    conn.execute("DELETE FROM indexed_files WHERE filename   = ?", (filename,))
    conn.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('rebuild')")
    conn.commit()
    conn.close()

    try:
        _get_chroma_collection().delete(where={"source_file": filename})
    except Exception as e:
        logger.warning("[ingest] ChromaDB delete warning for %s: %s", filename, e)

    filepath = DOCS_DIR / filename
    if filepath.exists():
        filepath.unlink()

    _clear_answer_cache()
    logger.info("[ingest] Deleted: %s", filename)
    return {"status": "ok"}


# ── Bulk indexing (used by /api/reindex) ──────────────────────────────────────

def index_documents() -> dict:
    DOCS_DIR.mkdir(exist_ok=True)

    files = sorted([
        f for f in DOCS_DIR.iterdir()
        if f.suffix.lower() in SUPPORTED_EXTS and not f.name.startswith(".")
    ])

    if not files:
        logger.info("[ingest] No documents found.")
        return {"chunks": 0, "files": [], "failed": []}

    indexed, failed, total_chunks = [], [], 0

    for filepath in files:
        result = index_file(filepath)
        if result["status"] in ("ok", "skip"):
            indexed.append(filepath.name)
            total_chunks += result["chunks"]
        else:
            logger.warning("[ingest] Failed: %s — %s", filepath.name, result.get("error"))
            failed.append(filepath.name)

    logger.info("[ingest] Complete — %d chunks from %d file(s), %d failed",
                total_chunks, len(indexed), len(failed))
    return {"chunks": total_chunks, "files": indexed, "failed": failed}
