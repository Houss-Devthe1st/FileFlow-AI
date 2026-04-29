"""Tool definitions and executors — hybrid FTS5 + ChromaDB search with RRF."""

import json
import logging

from .ingest import get_db, _get_chroma_collection

logger = logging.getLogger(__name__)

RRF_K = 60

# ── Tool schemas ──────────────────────────────────────────────────────────────

TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "search_documents",
            "description": (
                "Hybrid semantic + keyword search across all indexed documents. "
                "Call multiple times with different query angles for full coverage. "
                "Use broad conceptual terms as well as specific keywords."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query":       {"type": "string", "description": "Natural-language search query"},
                    "top_k":       {"type": "number", "description": "Max results (default 12, max 25)"},
                    "file_filter": {"type": "string", "description": "Restrict search to this exact filename (optional)"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_document_outline",
            "description": (
                "Return the section/heading structure of indexed documents. "
                "Call this first for complex questions to understand document organisation."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "filename": {
                        "type": "string",
                        "description": "Exact filename. Omit to get outlines for all indexed files.",
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_source_files",
            "description": "List all document filenames currently indexed.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "extract_table_data",
            "description": (
                "Retrieve complete raw table content from a document. "
                "Required for any question involving numbers, costs, quantities, line items, "
                "or dates. Never estimate numeric values — always call this tool first."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "filename": {"type": "string", "description": "Exact filename"},
                    "location": {"type": "string", "description": "Page or sheet filter (optional)"},
                },
                "required": ["filename"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "summarise_document",
            "description": (
                "Retrieve the full text of a document for thorough summarisation. "
                "Use when the user asks to summarise or fully explain a document."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "filename": {"type": "string", "description": "Exact filename to summarise"},
                },
                "required": ["filename"],
            },
        },
    },
]


# ── Router ────────────────────────────────────────────────────────────────────

def execute_tool(tool_name: str, tool_input: dict) -> str:
    if tool_name == "search_documents":
        return _search_documents(tool_input)
    if tool_name == "get_document_outline":
        return _get_document_outline(tool_input)
    if tool_name == "list_source_files":
        return _list_source_files()
    if tool_name == "extract_table_data":
        return _extract_table_data(tool_input)
    if tool_name == "summarise_document":
        return _summarise_document(tool_input)
    logger.warning("[tools] Unknown tool: %s", tool_name)
    return json.dumps({"error": f"Unknown tool: {tool_name}"})


# ── Search helpers ────────────────────────────────────────────────────────────

def _fts_search(query: str, limit: int, file_filter: str = "") -> list[dict]:
    """SQLite FTS5 keyword search. Returns rows with 'id' key."""
    conn = get_db()
    rows = []

    base_sql = """
        SELECT c.id, c.source_file, c.page_ref, c.headings, c.chunk_text
        FROM   chunks_fts
        JOIN   chunks c ON chunks_fts.rowid = c.id
        WHERE  chunks_fts MATCH ?{filter}
        ORDER  BY rank
        LIMIT  ?
    """
    filter_clause = " AND c.source_file = ?" if file_filter else ""
    sql    = base_sql.format(filter=filter_clause)
    params = [query] + ([file_filter] if file_filter else []) + [limit]

    try:
        rows = conn.execute(sql, params).fetchall()
    except Exception as e:
        logger.warning("[tools] FTS error: %s — retrying as phrase", e)
        params[0] = f'"{query}"'
        try:
            rows = conn.execute(sql, params).fetchall()
        except Exception as e2:
            logger.error("[tools] FTS phrase retry failed: %s", e2)

    # LIKE fallback when FTS finds nothing
    if not rows:
        terms = [t for t in query.split() if len(t) > 2][:4]
        if terms:
            like_filter  = (" AND source_file = ?" if file_filter else "")
            like_clauses = " OR ".join(["chunk_text LIKE ?" for _ in terms])
            like_params  = [f"%{t}%" for t in terms]
            if file_filter:
                like_params.append(file_filter)
            like_params.append(limit)
            try:
                rows = conn.execute(
                    f"SELECT id, source_file, page_ref, headings, chunk_text FROM chunks WHERE {like_clauses}{like_filter} LIMIT ?",
                    like_params,
                ).fetchall()
            except Exception as e3:
                logger.error("[tools] LIKE fallback failed: %s", e3)

    conn.close()
    return [dict(r) for r in rows]


def _chroma_search(query: str, limit: int, file_filter: str = "") -> list[dict]:
    """ChromaDB semantic search. Returns rows with 'id' key (= sqlite_id)."""
    try:
        col   = _get_chroma_collection()
        count = col.count()
        if count == 0:
            return []

        n     = min(limit, count)
        where = {"source_file": file_filter} if file_filter else None
        res   = col.query(
            query_texts=[query],
            n_results=n,
            where=where,
            include=["metadatas", "documents"],
        )

        rows = []
        metas = res["metadatas"][0] if res["metadatas"] else []
        docs  = res["documents"][0]  if res["documents"]  else []
        for meta, doc in zip(metas, docs):
            rows.append({
                "id":          meta.get("sqlite_id"),
                "source_file": meta.get("source_file", ""),
                "page_ref":    meta.get("page_ref", ""),
                "headings":    meta.get("headings", ""),
                "chunk_text":  doc,
            })
        return rows
    except Exception as e:
        logger.warning("[tools] ChromaDB search failed: %s", e)
        return []


# ── Hybrid search (FTS5 + ChromaDB, merged via RRF) ──────────────────────────

def _search_documents(tool_input: dict) -> str:
    query       = tool_input.get("query", "").strip()
    top_k       = min(int(tool_input.get("top_k", 12)), 25)
    file_filter = tool_input.get("file_filter", "").strip()

    if not query:
        return json.dumps({"error": "Query must not be empty."})

    pool = top_k * 3  # over-fetch before fusion

    fts_rows    = _fts_search(query, pool, file_filter)
    chroma_rows = _chroma_search(query, pool, file_filter)

    # RRF scoring
    scores: dict[int, float] = {}
    for rank, row in enumerate(fts_rows):
        rid = row["id"]
        scores[rid] = scores.get(rid, 0.0) + 1.0 / (RRF_K + rank + 1)
    for rank, row in enumerate(chroma_rows):
        rid = row["id"]
        scores[rid] = scores.get(rid, 0.0) + 1.0 / (RRF_K + rank + 1)

    all_rows = {r["id"]: r for r in fts_rows + chroma_rows}
    ranked   = sorted(all_rows.values(), key=lambda r: scores.get(r["id"], 0.0), reverse=True)[:top_k]

    logger.info("[tools] search_documents('%s') → %d result(s) (fts=%d, semantic=%d)",
                query, len(ranked), len(fts_rows), len(chroma_rows))

    if not ranked:
        return json.dumps({"results": [], "message": "No matching content found."})

    results = [
        {
            "sourceFile":  r["source_file"],
            "pageOrSheet": r["page_ref"] or "—",
            "headings":    r["headings"] or "",
            "excerpt":     r["chunk_text"][:1500],
        }
        for r in ranked
    ]
    return json.dumps({"results": results})


# ── Document outline ──────────────────────────────────────────────────────────

def _get_document_outline(tool_input: dict) -> str:
    filename = tool_input.get("filename", "").strip()
    conn     = get_db()

    if filename:
        rows = conn.execute(
            "SELECT source_file, outline, chunk_count, table_count FROM doc_outlines WHERE source_file = ?",
            (filename,),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT source_file, outline, chunk_count, table_count FROM doc_outlines ORDER BY source_file"
        ).fetchall()
    conn.close()

    if not rows:
        msg = f'No outline found for "{filename}".' if filename else "No documents are indexed."
        return json.dumps({"error": msg})

    outlines = [
        {
            "filename":   r["source_file"],
            "sections":   r["outline"] or "(no section headings detected)",
            "chunkCount": r["chunk_count"],
            "tableCount": r["table_count"],
        }
        for r in rows
    ]
    logger.info("[tools] get_document_outline → %d file(s)", len(outlines))
    return json.dumps({"outlines": outlines})


# ── Other tools (unchanged logic) ────────────────────────────────────────────

def _list_source_files() -> str:
    conn  = get_db()
    rows  = conn.execute(
        "SELECT source_file, chunk_count, table_count FROM doc_outlines ORDER BY source_file"
    ).fetchall()
    conn.close()
    files = [{"filename": r["source_file"], "chunks": r["chunk_count"], "tables": r["table_count"]}
             for r in rows]
    logger.info("[tools] list_source_files → %d file(s)", len(files))
    return json.dumps({"files": files})


def _extract_table_data(tool_input: dict) -> str:
    filename = tool_input.get("filename", "").strip()
    location = tool_input.get("location", "").strip()

    conn = get_db()
    if location:
        rows = conn.execute(
            "SELECT location, table_text FROM file_tables WHERE source_file = ? AND location = ?",
            (filename, location),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT location, table_text FROM file_tables WHERE source_file = ?",
            (filename,),
        ).fetchall()
    conn.close()

    if not rows:
        msg = f'No table data found for "{filename}"'
        if location:
            msg += f' at "{location}"'
        return json.dumps({"error": msg + ". Verify the filename is exact."})

    content = "\n\n".join(f"[{r['location'] or 'table'}]\n{r['table_text']}" for r in rows)
    logger.info("[tools] extract_table_data('%s') → %d table(s), %d chars",
                filename, len(rows), len(content))
    return json.dumps({"filename": filename, "tables": len(rows), "content": content})


def _summarise_document(tool_input: dict) -> str:
    filename = tool_input.get("filename", "").strip()

    conn = get_db()
    rows = conn.execute(
        "SELECT chunk_text FROM chunks WHERE source_file = ? ORDER BY id",
        (filename,),
    ).fetchall()
    conn.close()

    if not rows:
        return json.dumps({"error": f'No indexed content found for "{filename}".'})

    excerpt = "\n\n".join(r["chunk_text"] for r in rows)
    logger.info("[tools] summarise_document('%s') → %d chunks", filename, len(rows))
    return json.dumps({"filename": filename, "totalChunks": len(rows), "fullContent": excerpt})
