# FileFlow AI

> **Project Rating: 8.5 / 10**
>
> A well-architected document Q&A agent built on a production-grade stack. Hybrid search (semantic + keyword with RRF fusion), streaming SSE responses, smart OCR, answer caching, and persistent chat history are all present and well-integrated. The main ceiling is the single-container architecture and the absence of multi-turn conversational memory — both are addressable without a full rewrite. The codebase is clean, modular, and ready to extend.

---

## What It Does

FileFlow AI lets you upload business documents (PDFs, Word, PowerPoint, Excel) and ask natural-language questions about their content. An LLM agent searches, cross-references, and synthesises answers with exact source citations, including the extracted text passage for each citation.

---

## Feature Overview

| Feature | Status |
|---|---|
| PDF ingestion (native text) | Implemented |
| PDF ingestion (scanned / image-based, OCR) | Implemented |
| Word (.docx) ingestion | Implemented |
| PowerPoint (.pptx) ingestion | Implemented |
| Excel (.xlsx / .xls) ingestion | Implemented |
| Hybrid keyword + semantic search | Implemented |
| Streaming answers (SSE) | Implemented |
| Source citations with excerpt preview | Implemented |
| Chat history persistence (survives page refresh) | Implemented |
| Answer caching (instant repeat answers) | Implemented |
| Document deletion | Implemented |
| Indexing progress stream | Implemented |
| Multi-turn conversational memory | Deferred |

---

## Stack

### Backend

| Library | Version | Role |
|---|---|---|
| **FastAPI** | ≥ 0.110 | Async HTTP framework; REST endpoints + SSE streaming |
| **Uvicorn** | ≥ 0.27 | ASGI server (with `standard` extras for websocket support) |
| **python-dotenv** | ≥ 1.0 | `.env` loader for API keys and config |
| **python-multipart** | ≥ 0.0.9 | Multipart form parsing for file uploads |
| **openai** | ≥ 1.14 | OpenAI-compatible SDK — used to call OpenRouter |
| **anyio** | ≥ 4.0 | Async primitives; backing library for FastAPI's async I/O |

### Document Parsing

| Library | Version | Role |
|---|---|---|
| **docling** | ≥ 2.5 | IBM layout-aware converter for PDF, DOCX, PPTX → structured Markdown. Uses `HybridChunker` to split on section headings, never mid-sentence or mid-table |
| **easyocr** | ≥ 1.7 | OCR engine for scanned/image-based PDFs; pre-loaded with English weights |
| **opencv-python-headless** | ≥ 4.8 | Image processing dependency for EasyOCR and Docling — headless build (no X11/libGL/Mesa required) |
| **openpyxl** | ≥ 3.1 | Excel parser for `.xlsx` / `.xls` → per-sheet Markdown tables |

### Search and Retrieval

| Library | Version | Role |
|---|---|---|
| **chromadb** | ≥ 0.5 | Embedded vector database (`PersistentClient`); cosine similarity HNSW index |
| **sentence-transformers** | ≥ 2.7 | `all-MiniLM-L6-v2` embedding model (22M parameters, 384-dim vectors); used for semantic search |
| **SQLite FTS5** | Built-in | Full-text keyword search with BM25 ranking; virtual table backed by the `chunks` content table |

### Frontend

- Vanilla JavaScript — no framework, no bundler
- Custom inline Markdown renderer (handles `h1`–`h4`, `ul`/`ol`, fenced code blocks, bold, italic)
- Fetch API with `ReadableStream` for SSE consumption

---

## Architecture

```
Upload (.pdf / .docx / .pptx / .xlsx / .xls)
        │
        ▼
src/ingest.py — document pipeline
  ├─ Docling  → layout-aware Markdown + OCR (PDF/DOCX/PPTX)
  │              HybridChunker: max 384 tokens/chunk, split on headings
  └─ openpyxl → per-sheet Markdown tables (XLSX/XLS)
        │
        ├─── SQLite (fileflow.db)
        │      chunks          — text chunks with page/heading metadata
        │      file_tables     — raw Markdown table content
        │      doc_outlines    — section heading structure per file
        │      indexed_files   — mtime-based change detection
        │      chunks_fts      — FTS5 virtual table (BM25)
        │      chat_history    — persistent conversation log
        │      answer_cache    — SHA-256 keyed answer cache
        │
        └─── ChromaDB (chromadb/)
               fileflow_chunks — 384-dim cosine vectors (all-MiniLM-L6-v2)

Question
        │
        ▼
src/server.py — FastAPI
  ├─ Cache check  → SHA-256(normalised question) → instant return if hit
  └─ stream_agent → SSE stream
        │
        ▼
src/agent.py — OpenRouter tool-calling loop (up to 20 iterations)
  └─ src/tools.py — 5 tools
       ├─ search_documents   — FTS5 + ChromaDB merged via RRF (k=60)
       ├─ get_document_outline — heading structure for planning
       ├─ extract_table_data — raw table Markdown per file
       ├─ summarise_document — full chunk text for summarisation
       └─ list_source_files  — filenames currently indexed
        │
        ▼
SSE events → public/index.html
  status   → "Searching: …" tool call indicators
  answer   → streamed final text
  citations → [{file, page, excerpt}] array
  done     → stream end signal
```

---

## Database Schema

All state lives in a single SQLite file (`fileflow.db` by default, configurable via `DB_PATH`). WAL journal mode is enabled for concurrent read performance.

```sql
-- One row per text chunk
CREATE TABLE chunks (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    source_file TEXT NOT NULL,
    page_ref    TEXT,          -- "page 3" or "sheet: Sheet1"
    headings    TEXT,          -- "Section > Subsection" breadcrumb
    chunk_text  TEXT NOT NULL
);

-- FTS5 virtual table backed by chunks
CREATE VIRTUAL TABLE chunks_fts USING fts5(
    chunk_text,
    content=chunks,
    content_rowid=id
);

-- Raw Markdown tables extracted per document
CREATE TABLE file_tables (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    source_file TEXT NOT NULL,
    location    TEXT,          -- page ref or sheet name
    table_text  TEXT NOT NULL  -- full Markdown table
);

-- Section heading outline per file
CREATE TABLE doc_outlines (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    source_file TEXT NOT NULL UNIQUE,
    outline     TEXT NOT NULL, -- newline-separated heading list
    chunk_count INTEGER DEFAULT 0,
    table_count INTEGER DEFAULT 0
);

-- mtime-based change detection (skip unchanged files on re-index)
CREATE TABLE indexed_files (
    filename    TEXT PRIMARY KEY,
    mtime       REAL NOT NULL,
    chunk_count INTEGER DEFAULT 0,
    table_count INTEGER DEFAULT 0
);

-- Persistent conversation log (loaded on page refresh)
CREATE TABLE chat_history (
    id        TEXT PRIMARY KEY,   -- UUID
    ts        REAL NOT NULL,      -- Unix timestamp
    question  TEXT NOT NULL,
    answer    TEXT NOT NULL,
    citations TEXT NOT NULL DEFAULT '[]'  -- JSON array
);

-- Exact-match answer cache (cleared on index/delete)
CREATE TABLE answer_cache (
    question_hash TEXT PRIMARY KEY,  -- SHA-256(lower().strip())
    question      TEXT NOT NULL,
    answer        TEXT NOT NULL,
    citations     TEXT NOT NULL DEFAULT '[]',
    created_at    REAL NOT NULL
);
```

---

## LLM / API

| Setting | Default | Description |
|---|---|---|
| **Provider** | OpenRouter | OpenAI-compatible API gateway supporting 200+ models |
| **Default model** | `anthropic/claude-sonnet-4-5` | Overridable via `MODEL_NAME` in `.env` |
| **Tool-calling iterations** | Up to 20 | Agent loops until `finish_reason = "stop"` |
| **Max tokens per response** | 8,192 | Applied to every LLM call |

OpenRouter is used so you can swap any supported model (GPT-4o, Gemini, Llama 3, Mistral, etc.) by changing one environment variable, with no code changes.

---

## Hybrid Search — How It Works

Every question triggers two parallel searches, merged by Reciprocal Rank Fusion:

```
FTS5 (BM25 keyword ranking)   ChromaDB (cosine semantic search)
         │                               │
         └──────────────┬────────────────┘
                        ▼
            RRF score = Σ 1 / (60 + rank)
                        ▼
            Top-k chunks re-ranked by combined score
```

**Why RRF?** Keyword search dominates for exact terms (product codes, names, numbers). Semantic search dominates for concept matching ("what is the project timeline?" without the word "timeline" in the document). RRF with k=60 is a proven parameter-free fusion formula that consistently outperforms either method alone.

**LIKE fallback:** If FTS5 returns zero results (e.g. very short query), the engine falls back to a `LIKE` scan on individual terms.

---

## OCR Strategy

Docling's `PdfPipelineOptions(do_ocr=True)` is enabled on all PDF conversions. Docling applies OCR **only to pages where native text extraction is sparse** — regular text PDFs remain fast (no OCR overhead), while scanned pages are processed automatically. EasyOCR provides the underlying OCR engine with pre-loaded English weights.

---

## API Reference

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/` | Serves the single-page UI |
| `GET` | `/health` | Returns `{status, chunks, model}` — used by Docker healthcheck |
| `GET` | `/api/files` | List all indexed filenames and any failed files |
| `POST` | `/api/upload` | Upload one or more files; returns `{job_id, uploaded, rejected}` |
| `GET` | `/api/index-progress/{job_id}` | SSE stream of indexing progress for a background job |
| `POST` | `/api/chat` | SSE stream — takes `{question}`; yields `status`, `answer`, `citations`, `done` events |
| `DELETE` | `/api/files/{filename}` | Remove a file from the index, vector DB, and disk |
| `POST` | `/api/reindex` | Re-scan the documents folder and index any new/changed files |
| `GET` | `/api/history` | Return last 30 conversation turns (for page-load restore) |
| `POST` | `/api/history` | Save a conversation turn; optionally writes to answer cache |

### SSE Event Types

All streaming responses (`/api/chat`, `/api/index-progress`) emit newline-delimited `data: {json}` events:

```
{"type": "status",    "text": "Searching: cost breakdown…"}
{"type": "answer",    "text": "## Summary\n…",  "cached": true}
{"type": "citations", "data": [{"file": "contract.pdf", "page": "page 4", "excerpt": "…"}]}
{"type": "done"}
{"type": "error",     "text": "LLM error: …"}
{"type": "progress",  "text": "Indexing report.pdf…", "progress": 1, "total": 3}
```

---

## Agent Tools

The LLM can call five tools per response cycle. The system prompt enforces a structured workflow: outline → search (multiple angles) → extract tables for any numbers → synthesise.

| Tool | When Used | Key Parameters |
|---|---|---|
| `search_documents` | All questions | `query`, `top_k` (max 25), `file_filter` (scope to one file) |
| `get_document_outline` | Before complex multi-part questions | `filename` (optional; omit for all files) |
| `extract_table_data` | Any question involving numbers, costs, dates | `filename`, `location` (page/sheet filter) |
| `summarise_document` | "Summarise this document" requests | `filename` |
| `list_source_files` | When agent needs to know what's indexed | — |

---

## Deployment

### Docker (recommended)

```bash
# 1. Create a .env file
echo "OPENROUTER_API_KEY=sk-or-..." > .env
echo "MODEL_NAME=anthropic/claude-sonnet-4-5" >> .env

# 2. Build and start
docker compose up --build

# 3. Open the app
# http://localhost:3000
```

**First build:** Downloads ~2 GB of ML models (sentence-transformers, Docling layout models, EasyOCR English weights). These are baked into the image and cached in Docker layers — subsequent builds are fast unless `requirements.txt` changes.

**Data persistence:** Documents and the SQLite/ChromaDB databases mount to `./documents` and `./data` on the host, so all indexed data survives container restarts and rebuilds.

```
./documents/    ← uploaded files (bind mount → /app/documents)
./data/
  fileflow.db   ← SQLite (bind mount → /app/data)
  chromadb/     ← ChromaDB vectors (bind mount → /app/data/chromadb)
```

### Local (development)

```bash
python -m venv .venv
# Windows
.venv\Scripts\activate
# macOS / Linux
source .venv/bin/activate

pip install -r requirements.txt
cp .env.example .env   # fill in OPENROUTER_API_KEY

uvicorn src.server:app --port 3000 --reload
```

---

## Configuration

All settings are read from environment variables (`.env` file supported via python-dotenv):

| Variable | Default | Description |
|---|---|---|
| `OPENROUTER_API_KEY` | **required** | API key from openrouter.ai |
| `MODEL_NAME` | `anthropic/claude-sonnet-4-5` | Any OpenRouter model string |
| `DOCS_DIR` | `./documents` | Folder where uploaded files are stored |
| `DB_PATH` | `./data/fileflow.db` | SQLite database file path |
| `CHROMA_DIR` | `./data/chromadb` | ChromaDB persistence directory |
| `PORT` | `3000` | HTTP port (used by uvicorn CMD in Docker) |

---

## Supported File Types

| Extension | Parser | Notes |
|---|---|---|
| `.pdf` | Docling | Native text extraction + smart OCR for image pages |
| `.docx` | Docling | Full layout + heading structure |
| `.pptx` | Docling | Slide text and tables |
| `.xlsx` | openpyxl | Each sheet → Markdown table |
| `.xls` | openpyxl | Legacy Excel format |

---

## Project Structure

```
FileFlow AI/
├── Dockerfile              # python:3.11-slim-bullseye, no system libs needed
├── docker-compose.yml      # single-service, bind mounts for data persistence
├── requirements.txt        # all Python dependencies
├── .env                    # secrets (not committed)
│
├── src/
│   ├── server.py           # FastAPI app, all routes, SSE helpers
│   ├── agent.py            # OpenRouter tool-calling loop, SSE streaming
│   ├── tools.py            # 5 tool definitions + RRF hybrid search
│   └── ingest.py           # document parsing, SQLite schema, cache helpers
│
├── public/
│   └── index.html          # single-page UI (vanilla JS, no framework)
│
├── documents/              # uploaded files (created at runtime)
└── data/                   # SQLite + ChromaDB (created at runtime)
    ├── fileflow.db
    └── chromadb/
```

---

## Future Enhancement Recommendations

### High Impact

1. **Multi-turn conversational memory**
   Inject the last N conversation turns into each LLM request as system context. The database table (`chat_history`) already exists — the missing piece is passing recent turns into the `messages` array in `agent.py`. Implement with a sliding window (last 5–10 turns, token-budget trimmed) to avoid context overflow.

2. **Re-ranking with a cross-encoder**
   After the initial RRF retrieval, run a cross-encoder (e.g. `cross-encoder/ms-marco-MiniLM-L-6-v2`) to re-score the top-20 chunks against the actual question. This significantly improves precision for complex questions, at ~50ms latency overhead.

3. **Streaming answer save**
   Currently answers are only cached after the full stream completes (client POST). A server-side collector wrapper around `stream_agent` could buffer and save in the background without blocking the stream, removing the client-side save round-trip.

4. **Per-document question suggestions**
   After indexing, auto-generate 3–5 example questions per document using the outline and first few chunks. Adds immediate discovery value for new users who don't know what to ask.

### Medium Impact

5. **Table-aware chunking for Excel**
   Currently each Excel sheet becomes one giant chunk. Large sheets overflow the embedding model's token limit. Split sheets into row-batches (e.g. 50 rows each) with the header repeated in every batch for better semantic coverage.

6. **Authentication layer**
   Add a simple API-key or JWT gate on all `/api/*` routes. The app currently has no auth — anyone with network access to port 3000 can upload, delete, and query.

7. **Structured output for tabular answers**
   When the question is clearly numeric (e.g. "total cost breakdown"), ask the model to return JSON instead of Markdown and render it as an HTML table in the UI. More readable and copy-friendly than Markdown pipe tables.

8. **Webhook / email delivery**
   For long-running analysis (large document sets), add the option to send the completed answer to an email address or webhook URL instead of waiting on the stream.

### Lower Impact / Nice-to-Have

9. **Dark mode toggle** — CSS custom properties are already defined; adding a `prefers-color-scheme` media query or a toggle button is straightforward.

10. **Conversation export** — "Export this conversation to PDF / Markdown" button, using the already-persisted `chat_history` rows.

11. **Chunk size tuning UI** — Expose `max_tokens` for `HybridChunker` as a settings panel option. Smaller chunks improve precision for factual Q&A; larger chunks improve coherence for summarisation.

12. **Multi-language OCR** — EasyOCR supports 80+ languages. Expose a language selector in the upload panel and pass it to `easyocr.Reader([lang])`.

13. **Incremental FTS5 rebuild** — The current `INSERT INTO chunks_fts(chunks_fts) VALUES('rebuild')` triggers a full FTS5 index rebuild on every file change. For large corpora, switch to incremental insert/delete using `chunks_fts` trigger-based sync.

14. **Rate limit display** — Show the user's remaining OpenRouter credits or rate-limit status in the UI header so they know when they're close to a limit.
