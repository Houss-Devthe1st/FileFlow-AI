"""FastAPI server with async upload, SSE chat streaming, and indexing progress."""

import asyncio
import json
import logging
import os
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

if not os.environ.get("OPENROUTER_API_KEY"):
    raise RuntimeError(
        "FATAL: OPENROUTER_API_KEY is not set. "
        "Create a .env file with OPENROUTER_API_KEY=sk-or-..."
    )

from fastapi import BackgroundTasks, FastAPI, HTTPException, UploadFile, File
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

from .ingest import (
    CHROMA_DIR, DOCS_DIR, SUPPORTED_EXTS,
    get_index_state, index_documents, index_file, init_db,
    delete_file,
    get_chat_history, save_chat_turn,
    get_cached_answer, save_cached_answer, _clear_answer_cache,
)
from .agent import stream_agent, MODEL

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-8s %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger(__name__)

PUBLIC_DIR = Path(__file__).parent.parent / "public"

_index_jobs: dict[str, dict] = {}


# ── Lifespan ──────────────────────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    CHROMA_DIR.mkdir(parents=True, exist_ok=True)
    init_db()
    result = get_index_state()
    app.state.index_result = result
    logger.info("[server] Ready — %d chunk(s) from %d file(s)",
                result["chunks"], len(result["files"]))
    yield


app = FastAPI(title="FileFlow AI", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(PUBLIC_DIR)), name="static")


# ── Logging middleware ────────────────────────────────────────────────────────

class LoggingMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        logger.info("[server] %s %s", request.method, request.url.path)
        return await call_next(request)

app.add_middleware(LoggingMiddleware)


# ── Models ────────────────────────────────────────────────────────────────────

class ChatRequest(BaseModel):
    question: str


class HistoryRequest(BaseModel):
    question:  str
    answer:    str
    citations: list[dict] = []
    cache:     bool = True


# ── Background indexing job ───────────────────────────────────────────────────

async def _index_job(job_id: str, filenames: list[str]) -> None:
    job = _index_jobs[job_id]
    job["status"] = "running"
    indexed, failed = [], []

    def _progress(msg: str):
        job["messages"].append(msg)

    for i, filename in enumerate(filenames):
        filepath = DOCS_DIR / filename
        _progress(f"Indexing {filename}…")
        job["progress"] = i

        try:
            result = await asyncio.to_thread(index_file, filepath, _progress)
            if result["status"] in ("ok", "skip"):
                indexed.append(filename)
            else:
                failed.append(filename)
                _progress(f"Failed: {filename} — {result.get('error', 'unknown error')}")
        except Exception as e:
            logger.error("[server] index_job error for %s: %s", filename, e)
            failed.append(filename)
            _progress(f"Error: {filename}")

        job["progress"] = i + 1

    app.state.index_result = get_index_state()
    job["status"] = "done"
    job["result"] = {"indexed": indexed, "failed": failed}
    logger.info("[server] Index job %s done — %d indexed, %d failed",
                job_id, len(indexed), len(failed))


# ── SSE helper ────────────────────────────────────────────────────────────────

def _sse(type_: str, **kwargs) -> str:
    return "data: " + json.dumps({"type": type_, **kwargs}) + "\n\n"


# ── Routes ────────────────────────────────────────────────────────────────────

@app.get("/health")
async def health():
    return {
        "status": "ok",
        "chunks": app.state.index_result.get("chunks", 0),
        "model":  MODEL,
    }


@app.get("/")
async def root():
    return FileResponse(str(PUBLIC_DIR / "index.html"))


@app.get("/api/files")
async def list_files():
    result = app.state.index_result
    return JSONResponse({"files": result.get("files", []), "failed": result.get("failed", [])})


@app.post("/api/upload")
async def upload(
    background_tasks: BackgroundTasks,
    files: list[UploadFile] = File(...),
):
    if not files:
        raise HTTPException(status_code=400, detail="No files received.")

    uploaded, rejected = [], []

    for file in files:
        ext = Path(file.filename).suffix.lower()
        if ext not in SUPPORTED_EXTS:
            rejected.append(file.filename)
            logger.warning("[server] Rejected: %s", file.filename)
            continue
        dest = DOCS_DIR / file.filename
        try:
            content = await file.read()
            dest.write_bytes(content)
            uploaded.append(file.filename)
            logger.info("[server] Saved: %s (%d bytes)", file.filename, len(content))
        except Exception as e:
            logger.error("[server] Could not save '%s': %s", file.filename, e)
            rejected.append(file.filename)

    if not uploaded:
        raise HTTPException(
            status_code=400,
            detail=f"No valid files uploaded. Rejected: {', '.join(rejected)}. "
                   "Supported formats: PDF, DOCX, PPTX, XLSX, XLS, TXT.",
        )

    job_id = str(uuid.uuid4())
    _index_jobs[job_id] = {
        "status":   "pending",
        "progress": 0,
        "total":    len(uploaded),
        "messages": [],
        "result":   None,
    }
    background_tasks.add_task(_index_job, job_id, uploaded)

    return JSONResponse({"job_id": job_id, "uploaded": uploaded, "rejected": rejected})


@app.get("/api/index-progress/{job_id}")
async def index_progress(job_id: str):
    if job_id not in _index_jobs:
        raise HTTPException(status_code=404, detail="Job not found.")

    async def event_stream():
        sent = 0
        while True:
            job      = _index_jobs[job_id]
            new_msgs = job["messages"][sent:]

            for msg in new_msgs:
                payload = {
                    "type":     "progress",
                    "text":     msg,
                    "progress": job["progress"],
                    "total":    job["total"],
                }
                yield f"data: {json.dumps(payload)}\n\n"
            sent += len(new_msgs)

            if job["status"] == "done":
                yield f"data: {json.dumps({'type': 'done', 'result': job['result']})}\n\n"
                return
            if job["status"] == "error":
                yield f"data: {json.dumps({'type': 'error', 'text': 'Indexing failed'})}\n\n"
                return

            await asyncio.sleep(0.3)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/chat")
async def chat(body: ChatRequest):
    question = body.question.strip()
    if not question:
        raise HTTPException(status_code=400, detail="Question must not be empty.")

    if not app.state.index_result["files"]:
        async def _no_docs():
            yield _sse("answer", text="No documents are currently indexed. Please upload files first.")
            yield _sse("citations", data=[])
            yield _sse("done")
        return StreamingResponse(_no_docs(), media_type="text/event-stream")

    # Check answer cache — return instantly on hit
    cached = await asyncio.to_thread(get_cached_answer, question)
    if cached:
        logger.info("[server] Cache hit for question: %.80s", question)
        async def _cached_stream():
            yield _sse("answer",    text=cached["answer"], cached=True)
            yield _sse("citations", data=cached["citations"])
            yield _sse("done")
        return StreamingResponse(
            _cached_stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return StreamingResponse(
        stream_agent(question),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.delete("/api/files/{filename}")
async def delete_file_endpoint(filename: str):
    try:
        await asyncio.to_thread(delete_file, filename)
        app.state.index_result = get_index_state()
        logger.info("[server] Deleted file: %s", filename)
        return JSONResponse({"status": "ok"})
    except Exception as e:
        logger.error("[server] Delete failed for %s: %s", filename, e)
        raise HTTPException(status_code=500, detail=f"Could not delete {filename}: {e}")


@app.get("/api/history")
async def get_history():
    rows = await asyncio.to_thread(get_chat_history, 30)
    return JSONResponse({"history": rows})


@app.post("/api/history")
async def save_history(body: HistoryRequest):
    await asyncio.to_thread(save_chat_turn, body.question, body.answer, body.citations)
    if body.cache:
        await asyncio.to_thread(save_cached_answer, body.question, body.answer, body.citations)
    return JSONResponse({"status": "ok"})


@app.post("/api/reindex")
async def reindex():
    try:
        result = await asyncio.to_thread(index_documents)
        app.state.index_result = result
        return JSONResponse({
            "status":       "ok",
            "filesIndexed": len(result["files"]),
            "failed":       result["failed"],
        })
    except Exception as e:
        logger.error("[server] Reindex error: %s", e)
        raise HTTPException(status_code=500, detail="Reindexing failed. Check server logs.")
