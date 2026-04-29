# CLAUDE.md — FileFlow AI

## What This Project Is

FileFlow AI is a document Q&A agent. Users upload business documents (PDF, DOCX, PPTX, XLSX, XLS), and an LLM agent searches and synthesises answers with source citations. It runs as a single Docker container. There is no external database — everything is embedded (SQLite + ChromaDB).

The codebase has two parallel implementations: Python (`.py`) under `src/` is the **active** production code. JavaScript (`.js`) files in `src/` are a stale earlier prototype — **ignore them**. Never edit the `.js` files.

---

## File Map

```
src/server.py     — FastAPI app. All HTTP routes + SSE helpers.
src/agent.py      — OpenRouter tool-calling loop. Streams SSE events.
src/tools.py      — 5 tool definitions + hybrid FTS5/ChromaDB search with RRF.
src/ingest.py     — Document parsing, SQLite schema, cache, history helpers.
public/index.html — Single-page UI. Vanilla JS, no framework, no bundler.
Dockerfile        — python:3.11-slim-bullseye. No apt-get — opencv-python-headless
                    eliminates the X11/libGL dependency chain entirely.
docker-compose.yml — Single service. Bind mounts ./documents and ./data to host.
requirements.txt  — Pinned floor versions only (>=). No upper bounds.
```

---

## Architecture Decisions to Preserve

### No apt-get in Dockerfile
`opencv-python-headless` is installed before `docling` in `requirements.txt`. This pre-empts `docling`'s transitive dependency on `opencv-python` (which would pull in X11/Mesa/libGL). Do **not** add an `apt-get` block to the Dockerfile — it is intentionally absent.

### Hybrid search — do not simplify
`tools.py` runs FTS5 (BM25 keyword) and ChromaDB (semantic) in parallel, then merges via Reciprocal Rank Fusion (`RRF_K = 60`). Both legs are necessary. FTS5 handles exact terms (codes, names, numbers); ChromaDB handles concept matching. Do not replace one with the other.

### FTS5 rebuild after per-file delete
SQLite FTS5 content tables require a manual `INSERT INTO chunks_fts(chunks_fts) VALUES('rebuild')` after any `DELETE` on the backing `chunks` table. This is already present in both `index_file()` and `delete_file()` — do not remove it or the FTS index will silently return stale rows.

### Answer cache invalidation
`_clear_answer_cache()` must be called after every successful `index_file()` (status = "ok") and every `delete_file()`. If new documents are indexed or old ones removed, cached answers may no longer be accurate.

### SSE event protocol
All streaming endpoints (`/api/chat`, `/api/index-progress/{job_id}`) emit `data: {json}\n\n` lines. The schema is fixed — the frontend parses these types by name:
- `status` — tool-call indicator text
- `answer` — final LLM answer (may carry `cached: true`)
- `citations` — `[{file, page, excerpt}]` array
- `progress` — indexing progress update
- `done` — stream terminator
- `error` — failure message

Do not rename or add required fields without updating both `agent.py` and `public/index.html`.

---

## Database (SQLite)

File: `./data/fileflow.db` (host-mounted, persists across rebuilds).

| Table | Purpose |
|---|---|
| `chunks` | Text chunks with source_file, page_ref, headings, chunk_text |
| `chunks_fts` | FTS5 virtual table — content=chunks, content_rowid=id |
| `file_tables` | Raw Markdown table content per file/location |
| `doc_outlines` | Section heading structure per file (used by get_document_outline tool) |
| `indexed_files` | mtime per file — skips re-indexing unchanged files |
| `chat_history` | Persistent conversation log (id UUID, ts float, question, answer, citations JSON) |
| `answer_cache` | SHA-256(lower.strip) keyed cache (cleared on index/delete) |

WAL journal mode is enabled on every connection (`PRAGMA journal_mode=WAL`).

---

## Environment Variables

| Variable | Default | Required |
|---|---|---|
| `OPENROUTER_API_KEY` | — | Yes — server refuses to start without it |
| `MODEL_NAME` | `anthropic/claude-sonnet-4-5` | No |
| `DOCS_DIR` | `./documents` | No |
| `DB_PATH` | `./data/fileflow.db` | No |
| `CHROMA_DIR` | `./data/chromadb` | No |

---

## Supported File Types

`SUPPORTED_EXTS = {".pdf", ".docx", ".pptx", ".xlsx", ".xls"}`

- `.pdf`, `.docx`, `.pptx` → `_parse_docling()` — Docling with `do_ocr=True` (smart OCR, only applied to image-heavy pages)
- `.xlsx`, `.xls` → `_parse_excel()` — openpyxl, each sheet becomes one chunk + one table entry

---

## Dependencies — What Each Library Does

| Library | Role |
|---|---|
| `fastapi` | Async HTTP + SSE |
| `uvicorn[standard]` | ASGI server |
| `python-multipart` | File upload form parsing |
| `openai` | OpenAI-compatible SDK used to call OpenRouter |
| `opencv-python-headless` | Image processing for Docling's PDF pipeline — headless prevents X11 pull-in |
| `docling` | PDF/DOCX/PPTX → structured Markdown + HybridChunker |
| `openpyxl` | Excel parsing |
| `chromadb` | Embedded vector DB (PersistentClient, cosine HNSW) |
| `sentence-transformers` | `all-MiniLM-L6-v2` embeddings (384-dim, 22M params) |
| `anyio` | Async primitives backing FastAPI |
| `python-dotenv` | `.env` loader |

`easyocr` was removed — Docling's built-in OCR pipeline handles scanned PDFs without it, and easyocr was adding a redundant PyTorch download.

---

## Running Locally (Without Docker)

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows
pip install -r requirements.txt
# create .env with OPENROUTER_API_KEY=sk-or-...
uvicorn src.server:app --port 3000 --reload
```

First run downloads Docling layout models and the sentence-transformers embedding model (~600 MB total, one-time).

## Running With Docker

```bash
docker compose up --build   # first time or after requirements.txt changes
docker compose up           # subsequent starts (uses cached image)
```

Data survives rebuilds — `./documents` and `./data` are bind-mounted from the host.

---

## What Has Been Deferred

- **Multi-turn conversational memory** — the `chat_history` table exists and is populated, but recent turns are not injected into the LLM `messages` array. This is intentional for now to keep per-request cost predictable.