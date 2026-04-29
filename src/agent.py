"""OpenRouter tool-calling loop with SSE streaming."""

import asyncio
import json
import logging
import os
from typing import AsyncGenerator

from openai import OpenAI

from .tools import TOOL_SCHEMAS, execute_tool

logger = logging.getLogger(__name__)

client = OpenAI(
    api_key=os.environ["OPENROUTER_API_KEY"],
    base_url="https://openrouter.ai/api/v1",
)

MODEL = os.environ.get("MODEL_NAME", "anthropic/claude-sonnet-4-5")

SYSTEM_PROMPT = """You are an expert document analyst. You have access to tools that search, \
retrieve, and extract content from indexed project documents (PDFs and Excel files). \
Your purpose is to answer complex, analytical, and multi-part questions with depth and precision.

## Mandatory workflow

### Step 1 — Understand document structure
For any question that is not a simple keyword lookup, call get_document_outline first (no \
filename argument) to see all indexed files and their section structure before searching.

### Step 2 — Decompose and search exhaustively
Break multi-part questions into sub-questions. For each sub-question call search_documents \
with a different angle: broad conceptual terms, specific keywords, synonyms, section headings. \
Use the file_filter parameter when you already know which file is relevant. \
Do not stop after a single search — gaps in coverage produce incomplete answers.

### Step 3 — Retrieve raw data for anything numerical
For any question involving numbers, costs, quantities, totals, line items, percentages, or \
dates: call extract_table_data on the relevant file IN ADDITION to searching. \
Never estimate or infer numeric values — always retrieve them from the source.

### Step 4 — Cross-reference across documents
When multiple documents are indexed, check whether information in one document is \
corroborated, clarified, or contradicted by another. Flag discrepancies explicitly.

### Step 5 — Synthesise a structured response
- Use headers and bullet points for multi-part answers
- Cite every factual claim: [source: <filename>, page/sheet: <location>]
- If content is relevant but search results are incomplete, call summarise_document
- If information is absent from all documents, say so — never fabricate

## Hard rules
- NEVER skip the outline step for complex or multi-aspect questions.
- NEVER estimate numbers — always call extract_table_data.
- NEVER truncate your answer unless the user asks for a brief summary.
- NEVER fabricate citations.
- For summaries: call summarise_document, cover every major section present."""


# ── SSE helpers ───────────────────────────────────────────────────────────────

def _sse(type_: str, **kwargs) -> str:
    return "data: " + json.dumps({"type": type_, **kwargs}) + "\n\n"


def _tool_status(tool_name: str, tool_input: dict) -> str:
    q  = tool_input.get("query", "")
    fn = tool_input.get("filename", "")
    ff = tool_input.get("file_filter", "")
    if tool_name == "search_documents":
        scope = f" in {ff}" if ff else ""
        return f"Searching: {q[:70]}{scope}…"
    if tool_name == "get_document_outline":
        return f"Reading structure of {fn or 'all documents'}…"
    if tool_name == "extract_table_data":
        loc = tool_input.get("location", "")
        return f"Extracting tables from {fn}{(' — ' + loc) if loc else ''}…"
    if tool_name == "summarise_document":
        return f"Reading full content of {fn}…"
    if tool_name == "list_source_files":
        return "Listing indexed files…"
    return f"Running {tool_name}…"


# ── Streaming agent ───────────────────────────────────────────────────────────

async def stream_agent(question: str) -> AsyncGenerator[str, None]:
    """
    Async generator that yields SSE event strings.

    Events:
      {"type": "status",    "text": "..."}      — before each tool call
      {"type": "answer",    "text": "..."}       — final answer (one or more chunks)
      {"type": "citations", "data": [...]}       — after answer
      {"type": "done"}                           — stream end
      {"type": "error",     "text": "..."}       — on failure
    """
    logger.info("[agent] Question: '%s'", question[:120])

    messages: list = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user",   "content": question},
    ]
    citations:      list[dict] = []
    seen_citations: set[str]   = set()

    for iteration in range(20):
        logger.info("[agent] Iteration %d — %s", iteration + 1, MODEL)

        try:
            response = await asyncio.to_thread(
                client.chat.completions.create,
                model=MODEL,
                max_tokens=8192,
                tools=TOOL_SCHEMAS,
                messages=messages,
            )
        except Exception as e:
            logger.error("[agent] LLM call failed: %s", e)
            yield _sse("error", text=f"LLM error: {e}")
            yield _sse("done")
            return

        choice        = response.choices[0]
        finish_reason = choice.finish_reason
        message       = choice.message
        messages.append(message)

        # ── Final answer ────────────────────────────────────────────────────
        if finish_reason in ("stop", "end_turn"):
            answer = message.content or ""
            logger.info("[agent] Final answer — %d word(s), %d citation(s)",
                        len(answer.split()), len(citations))
            yield _sse("answer", text=answer)
            yield _sse("citations", data=citations)
            yield _sse("done")
            return

        # ── Tool calls ──────────────────────────────────────────────────────
        if finish_reason == "tool_calls" and message.tool_calls:
            for tool_call in message.tool_calls:
                tool_name  = tool_call.function.name
                tool_input = json.loads(tool_call.function.arguments)

                yield _sse("status", text=_tool_status(tool_name, tool_input))
                logger.info("[agent]   → %s(%s)", tool_name, json.dumps(tool_input))

                result_str = await asyncio.to_thread(execute_tool, tool_name, tool_input)

                if tool_name == "search_documents":
                    try:
                        for r in json.loads(result_str).get("results", []):
                            key = f"{r['sourceFile']}::{r['pageOrSheet']}"
                            if key not in seen_citations:
                                seen_citations.add(key)
                                citations.append({
                                    "file":    r["sourceFile"],
                                    "page":    r["pageOrSheet"],
                                    "excerpt": r.get("excerpt", "")[:400],
                                })
                    except Exception:
                        pass

                messages.append({
                    "role":         "tool",
                    "tool_call_id": tool_call.id,
                    "content":      result_str,
                })
            continue

        logger.warning("[agent] Unexpected finish_reason '%s' — stopping", finish_reason)
        break

    # Loop exhausted without a final answer
    yield _sse("error", text="Agent reached iteration limit without a final answer.")
    yield _sse("done")


# ── Sync wrapper (used by /api/reindex) ───────────────────────────────────────

def run_agent(question: str) -> dict:
    answer_parts: list[str] = []
    citations:    list[dict] = []

    async def _collect():
        async for event_str in stream_agent(question):
            try:
                data = json.loads(event_str[len("data: "):])
                if data["type"] == "answer":
                    answer_parts.append(data["text"])
                if data["type"] == "citations":
                    citations.extend(data["data"])
            except Exception:
                pass

    asyncio.run(_collect())
    return {"answer": "".join(answer_parts), "citations": citations}
