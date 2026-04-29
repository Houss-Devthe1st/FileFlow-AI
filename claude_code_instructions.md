=============================================================
CLAUDE CODE INSTRUCTIONS — AI Document Agent
Project: Multi-file RAG Agent (PDF + Excel) with Tool Calling
=============================================================

---

## SECTION 1 — PROJECT OVERVIEW

Build a web-based AI agent that ingests a folder of project
documents (PDFs and Excel/XLSX files), indexes their content,
and answers natural-language questions about them using
Claude's tool/function-calling API. Answers must cite the
source document and handle errors gracefully.

---

## SECTION 2 — TECH STACK (use exactly these)

- Runtime : Node.js 18+ (or Python 3.11+ — pick one and stay consistent)
- LLM API : Recommend me one as you go (OpenRouter or HuggingFace models)
- PDF parsing : pdf-parse (Node) OR pdfplumber (Python)
- Excel parsing: xlsx (Node) OR openpyxl + pandas (Python)
- Web UI : A single self-contained HTML file served by a lightweight
  Express (Node) or FastAPI (Python) server
- Vector store : In-memory only — no external DB required
  (use simple cosine similarity over text chunks)

---

## SECTION 3 — FOLDER & FILE STRUCTURE TO CREATE

/project-root
/documents ← user drops PDF/XLSX files here
/src
server.(js|py) ← HTTP server + API routes
ingest.(js|py) ← file reading, chunking, indexing
agent.(js|py) ← Claude tool-calling loop
tools.(js|py) ← tool definitions (search_docs, list_files, etc.)
utils.(js|py) ← error handling, sanitisation helpers
/public
index.html ← single-page chat UI
.env.example ← API_KEY placeholder
package.json / requirements.txt
README.md

---

## SECTION 4 — CORE FEATURES TO IMPLEMENT (in this order)

1. DOCUMENT INGESTION (src/ingest)
   - On server start, scan /documents for _.pdf and _.xlsx/\*.xls
   - For each PDF : extract full text page-by-page using pdf-parse/pdfplumber
   - For each XLSX : extract every sheet as a markdown-style table string
   - Chunk text to ~500 tokens with 50-token overlap
   - Store chunks as objects: { id, sourceFile, pageOrSheet, text }
   - Log a warning (do NOT crash) for corrupt or unreadable files
   - Log a friendly message if /documents is empty

2. TOOL DEFINITIONS (src/tools)
   Define these tools for Claude to call:

   a) search_documents
   Input : { query: string, top_k?: number }
   Action: Keyword + simple TF-IDF or token-overlap search over chunks
   Output: Array of { sourceFile, pageOrSheet, excerpt, score }

   b) list_source_files
   Input : {}
   Output: Array of filenames currently indexed

   c) extract_table_data
   Input : { filename: string, sheet?: string }
   Output: Raw table text for that file/sheet — useful for numeric queries

   d) summarise_document
   Input : { filename: string }
   Output: First N chunks of that file concatenated (agent then summarises)

3. AGENT LOOP (src/agent)
   - Accept a user question string
   - Send to Claude with all 4 tool definitions and a system prompt (see Section 5)
   - Execute whichever tools Claude calls; feed results back
   - Continue loop until Claude returns a final text response (stop_reason = "end_turn")
   - Return: { answer: string, citations: [{ file, page }] }

4. WEB UI (public/index.html)
   - Single HTML file, no framework, vanilla JS + fetch()
   - Chat-style layout: message history + input box + Send button
   - Show a "Sources" section under each answer listing cited files
   - Show a loading spinner while waiting
   - Display a document list sidebar (calls GET /api/files on load)
   - Allow user to re-index by clicking a "Reload Documents" button

5. API ROUTES (src/server)
   POST /api/chat body: { question: string } → { answer, citations }
   GET /api/files → { files: string[] }
   POST /api/reindex → { status, filesIndexed: number }

---

## SECTION 5 — SYSTEM PROMPT FOR THE AGENT

Use this exact system prompt when calling Claude:

"""
You are a precise document analysis assistant. You have access
to a set of tools to search and extract content from a folder
of project documents (PDFs and Excel files).

Rules:

1. Always call search_documents before answering any question.
2. Every factual claim in your answer MUST be followed by a
   citation in the format: [source: <filename>, page/sheet: <X>]
3. For questions involving numbers or cost items, call
   extract_table_data to get raw figures — do not estimate.
4. If no relevant content is found, say so clearly. Never fabricate.
5. For summaries, be concise but complete. Use bullet points.
6. Structure answers with headers when the response is long.
   """

---

## SECTION 6 — EDGE CASES TO HANDLE

- Corrupt PDF / unreadable XLSX : catch error, log warning, skip file,
  include filename in a /api/files "failed" array
- Empty /documents folder : return a friendly message from /api/chat
  telling the user to add files
- Very large document (>50 pages / >10k rows): chunk normally but cap
  search results at top_k=10 to avoid context overflow
- Question with no matching docs : agent replies "I could not find relevant
  information in the available documents."
- Missing API key : server should fail fast on startup with a
  clear error message — do NOT silently ignore

---

## SECTION 7 — README REQUIREMENTS

The README.md must include:

1. One-command setup : npm install / pip install -r requirements.txt
2. How to set the API key in .env
3. How to add documents to /documents
4. How to start the server
5. 3 example questions the agent can answer
6. A brief explanation of the architecture (ingest → chunk → tool-call loop)

---

## SECTION 8 — QUALITY REQUIREMENTS

- No placeholder / TODO comments left in final code
- All file I/O wrapped in try/catch
- Console logs must be meaningful (include filename + error message)
- The agent must not return an answer longer than ~800 words unless
  the user explicitly asks for a full summary
- Code must be readable: add a one-line comment above every function

---

## SECTION 9 — SUGGESTED FIRST PROMPT TO CLAUDE CODE

Paste the following as your very first message in Claude Code:

"Using the instructions in claude_code_instructions.txt,
scaffold the full project structure first (all files and
folders, empty), then implement each file one by one
starting with src/ingest, then src/tools, then src/agent,
then src/server, and finally public/index.html. After each
file, confirm what was built and what comes next."

This step-by-step approach prevents Claude Code from rushing
and making inconsistent choices across files.

---

## SECTION 10 — ENHANCEMENT IDEAS (implement after MVP works)

- Add a drag-and-drop file upload to the UI (POST /api/upload)
- Persist chunks to a local SQLite DB so re-indexing is faster
  (give me more database recommendations)
- Add streaming responses (SSE) so the answer types in gradually
- Support .docx files using mammoth.js / python-docx
- Add a "compare documents" feature: "What are the differences
  between Contract_A.pdf and Contract_B.pdf?"

=============================================================
END OF INSTRUCTIONS
=============================================================
