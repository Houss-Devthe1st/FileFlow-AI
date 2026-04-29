/* ── DOM refs ──────────────────────────────────────── */
const messagesEl = document.getElementById("messages");
const emptyStateEl = document.getElementById("empty-state");
const esNoDocs = document.getElementById("es-no-docs");
const esReady = document.getElementById("es-ready");
const inputEl = document.getElementById("question-input");
const sendBtn = document.getElementById("send-btn");
const fileListEl = document.getElementById("file-list");
const uploadZone = document.getElementById("upload-zone");
const fileInput = document.getElementById("file-input");
const uploadStatus = document.getElementById("upload-status");
const progWrap = document.getElementById("prog-wrap");
const progFill = document.getElementById("prog-fill");
const progLabel = document.getElementById("prog-label");
const progPct = document.getElementById("prog-pct");
const progStep = document.getElementById("prog-step");
const statFiles = document.getElementById("stat-files");
const statChunks = document.getElementById("stat-chunks");
const clearBtn = document.getElementById("clear-btn");

let _hasFiles = false;

/* ── View state ────────────────────────────────────── */
function updateView() {
  const hasMessages = messagesEl.children.length > 0;
  if (hasMessages) {
    emptyStateEl.style.display = "none";
    messagesEl.style.display = "flex";
  } else {
    emptyStateEl.style.display = "flex";
    messagesEl.style.display = "none";
    esNoDocs.style.display = _hasFiles ? "none" : "flex";
    esReady.style.display = _hasFiles ? "flex" : "none";
  }
  clearBtn.disabled = !hasMessages;
}

function clearChat() {
  messagesEl.innerHTML = "";
  updateView();
}

function fillQuestion(el) {
  if (!_hasFiles) return;
  inputEl.value = el.textContent;
  inputEl.style.height = "auto";
  inputEl.style.height = Math.min(inputEl.scrollHeight, 140) + "px";
  inputEl.focus();
}

/* ── Textarea auto-grow ────────────────────────────── */
inputEl.addEventListener("input", () => {
  inputEl.style.height = "auto";
  inputEl.style.height = Math.min(inputEl.scrollHeight, 140) + "px";
});
inputEl.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    sendMessage();
  }
});
sendBtn.addEventListener("click", sendMessage);
document.getElementById("reload-btn").addEventListener("click", loadFileList);

/* ── Drag-and-drop ─────────────────────────────────── */
uploadZone.addEventListener("dragover", (e) => {
  e.preventDefault();
  uploadZone.classList.add("drag-over");
});
uploadZone.addEventListener("dragleave", () =>
  uploadZone.classList.remove("drag-over"),
);
uploadZone.addEventListener("drop", (e) => {
  e.preventDefault();
  uploadZone.classList.remove("drag-over");
  uploadFiles(e.dataTransfer.files);
});
fileInput.addEventListener("change", () => uploadFiles(fileInput.files));

/* ── Progress helpers ──────────────────────────────── */
function showProgress() {
  progWrap.classList.add("visible");
  progFill.style.width = "0%";
  progPct.textContent = "0%";
  progStep.textContent = "";
}
function updateProgress(done, total, text) {
  const pct = total > 0 ? Math.round((done / total) * 100) : 0;
  progFill.style.width = pct + "%";
  progPct.textContent = pct + "%";
  progLabel.textContent = `${done} of ${total} file${total !== 1 ? "s" : ""}`;
  if (text) progStep.textContent = text;
}
function hideProgress() {
  progWrap.classList.remove("visible");
}

/* ── Upload ────────────────────────────────────────── */
async function uploadFiles(fileList) {
  if (!fileList || fileList.length === 0) return;
  const fd = new FormData();
  for (const f of fileList) fd.append("files", f);

  setStatus("Uploading…", "");
  uploadZone.classList.add("busy");
  showProgress();

  let jobId;
  try {
    const res = await fetch("/api/upload", { method: "POST", body: fd });
    const data = await res.json();
    if (!res.ok) {
      hideProgress();
      setStatus(data.detail || "Upload failed.", "error");
      uploadZone.classList.remove("busy");
      return;
    }
    jobId = data.job_id;
    progLabel.textContent = `Indexing ${data.uploaded.length} file${data.uploaded.length !== 1 ? "s" : ""}…`;
    if (data.rejected?.length)
      setStatus(`Skipped: ${data.rejected.join(", ")}`, "error");
  } catch {
    hideProgress();
    setStatus("Upload failed — server not reachable.", "error");
    uploadZone.classList.remove("busy");
    fileInput.value = "";
    return;
  }

  try {
    const es = new EventSource(`/api/index-progress/${jobId}`);
    es.onmessage = async (e) => {
      const evt = JSON.parse(e.data);
      if (evt.type === "progress")
        updateProgress(evt.progress, evt.total, evt.text);
      if (evt.type === "done") {
        es.close();
        hideProgress();
        const failNote = evt.result?.failed?.length
          ? ` (${evt.result.failed.length} failed)`
          : "";
        setStatus(`Indexed successfully${failNote}`, "success");
        await loadFileList();
        uploadZone.classList.remove("busy");
        fileInput.value = "";
      }
      if (evt.type === "error") {
        es.close();
        hideProgress();
        setStatus("Indexing failed — check server logs.", "error");
        uploadZone.classList.remove("busy");
        fileInput.value = "";
      }
    };
    es.onerror = () => {
      es.close();
      hideProgress();
      setStatus("Lost connection to server.", "error");
      uploadZone.classList.remove("busy");
      fileInput.value = "";
    };
  } catch {
    hideProgress();
    setStatus("Could not track indexing progress.", "error");
    uploadZone.classList.remove("busy");
  }
}

function setStatus(msg, type) {
  uploadStatus.textContent = msg;
  uploadStatus.className = type;
}

/* ── File list ─────────────────────────────────────── */
async function loadFileList() {
  const reloadBtn = document.getElementById("reload-btn");
  reloadBtn.disabled = true;
  try {
    const [filesRes, healthRes] = await Promise.all([
      fetch("/api/files"),
      fetch("/health"),
    ]);
    const filesData = await filesRes.json();
    const healthData = healthRes.ok ? await healthRes.json() : {};

    _hasFiles = !!filesData.files?.length;
    statFiles.textContent = filesData.files?.length ?? 0;
    statChunks.textContent = healthData.chunks ?? "—";

    fileListEl.innerHTML = "";

    if (_hasFiles) {
      filesData.files.forEach((f) => {
        const ext = f.split(".").pop().toUpperCase();
        const icon =
          {
            PDF: "📄",
            DOCX: "📝",
            DOC: "📝",
            PPTX: "📊",
            PPT: "📊",
            XLSX: "📊",
            XLS: "📊",
            TXT: "📃",
          }[ext] || "📄";
        const card = document.createElement("div");
        card.className = "file-card";
        card.innerHTML = `<div class="fc-icon">${icon}</div>
          <div class="fc-body">
            <div class="fc-name" title="${esc(f)}">${esc(f)}</div>
            <div class="fc-meta">${ext}</div>
          </div>
          <button class="fc-del" title="Remove from index" onclick="deleteFile('${esc(f)}', this)">🗑</button>`;
        fileListEl.appendChild(card);
      });
    } else {
      fileListEl.innerHTML =
        '<div class="file-card empty"><div class="fc-name">No documents yet</div></div>';
    }

    filesData.failed?.forEach((f) => {
      const card = document.createElement("div");
      card.className = "file-card failed";
      card.innerHTML = `<div class="fc-icon">⚠️</div>
        <div class="fc-body">
          <div class="fc-name" title="${esc(f)}">${esc(f)}</div>
          <div class="fc-meta">Failed to index</div>
        </div>`;
      fileListEl.appendChild(card);
    });

    inputEl.disabled = !_hasFiles;
    sendBtn.disabled = !_hasFiles;
    inputEl.placeholder = _hasFiles
      ? "Ask a question… (Shift+Enter for new line)"
      : "Upload documents first…";

    updateView();
  } catch {
    fileListEl.innerHTML =
      '<div class="file-card empty"><div class="fc-name">Could not load file list</div></div>';
  }
  reloadBtn.disabled = false;
}

/* ── Markdown renderer ─────────────────────────────── */
function esc(s) {
  return String(s)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function inlineFmt(text) {
  return text
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\*\*\*(.+?)\*\*\*/g, "<strong><em>$1</em></strong>")
    .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
    .replace(/\*([^*\n]+)\*/g, "<em>$1</em>");
}

function renderMarkdown(raw) {
  const lines = raw.split("\n");
  let html = "",
    inList = false,
    listTag = "",
    inCode = false,
    codeLines = [];

  const closeList = () => {
    if (inList) {
      html += `</${listTag}>`;
      inList = false;
      listTag = "";
    }
  };

  for (const line of lines) {
    if (line.startsWith("```")) {
      if (!inCode) {
        closeList();
        inCode = true;
        codeLines = [];
      } else {
        inCode = false;
        const c = codeLines
          .join("\n")
          .replace(/&/g, "&amp;")
          .replace(/</g, "&lt;")
          .replace(/>/g, "&gt;");
        html += `<pre><code>${c}</code></pre>`;
      }
      continue;
    }
    if (inCode) {
      codeLines.push(line);
      continue;
    }

    const h3 = line.match(/^### (.+)/),
      h2 = line.match(/^## (.+)/),
      h1 = line.match(/^# (.+)/);
    if (h3 || h2 || h1) {
      closeList();
      html += `<h4>${inlineFmt((h3 || h2 || h1)[1])}</h4>`;
      continue;
    }

    if (/^---+$/.test(line.trim())) {
      closeList();
      html += "<hr>";
      continue;
    }

    const ul = line.match(/^[ \t]*[-*+] (.+)/);
    if (ul) {
      if (!inList || listTag !== "ul") {
        closeList();
        html += "<ul>";
        inList = true;
        listTag = "ul";
      }
      html += `<li>${inlineFmt(ul[1])}</li>`;
      continue;
    }
    const ol = line.match(/^[ \t]*\d+\. (.+)/);
    if (ol) {
      if (!inList || listTag !== "ol") {
        closeList();
        html += "<ol>";
        inList = true;
        listTag = "ol";
      }
      html += `<li>${inlineFmt(ol[1])}</li>`;
      continue;
    }
    if (line.trim() === "") {
      closeList();
      html += "<p></p>";
      continue;
    }
    closeList();
    html += `<p>${inlineFmt(line)}</p>`;
  }
  closeList();
  return html;
}

/* ── Chat helpers ──────────────────────────────────── */
function buildCitations(citations) {
  const seen = new Set();
  const wrap = document.createElement("div");
  wrap.className = "citations";
  const lbl = document.createElement("div");
  lbl.className = "cit-label";
  lbl.textContent = "Sources";
  wrap.appendChild(lbl);

  const chipsRow = document.createElement("div");
  chipsRow.style.cssText = "display:flex;flex-wrap:wrap;gap:5px;width:100%";
  wrap.appendChild(chipsRow);

  const preview = document.createElement("div");
  preview.className = "cit-preview";
  wrap.appendChild(preview);

  citations.forEach((c) => {
    const key = `${c.file}::${c.page}`;
    if (seen.has(key)) return;
    seen.add(key);
    const ext = c.file.split(".").pop().toUpperCase();
    const icon =
      {
        PDF: "📄",
        DOCX: "📝",
        DOC: "📝",
        PPTX: "📊",
        PPT: "📊",
        XLSX: "📊",
        XLS: "📊",
        TXT: "📃",
      }[ext] || "📄";
    const chip = document.createElement("div");
    chip.className = "cit-chip";
    chip.innerHTML =
      `${icon} <span class="cit-file">${esc(c.file)}</span>` +
      (c.page && c.page !== "—"
        ? `<span class="cit-sep">·</span><span class="cit-loc">${esc(c.page)}</span>`
        : "");

    if (c.excerpt) {
      chip.title = "Click to preview excerpt";
      chip.addEventListener("click", () => {
        const isOpen = chip.classList.toggle("active");
        preview.textContent = c.excerpt;
        preview.classList.toggle("open", isOpen);
        chipsRow.querySelectorAll(".cit-chip").forEach((ch) => {
          if (ch !== chip) ch.classList.remove("active");
        });
        if (!isOpen) preview.classList.remove("open");
      });
    }
    chipsRow.appendChild(chip);
  });
  return wrap;
}

function makeCopyBtn(getTextFn) {
  const btn = document.createElement("button");
  btn.className = "act-btn";
  btn.textContent = "Copy";
  btn.onclick = () => {
    navigator.clipboard.writeText(getTextFn()).then(() => {
      btn.textContent = "✓ Copied";
      setTimeout(() => (btn.textContent = "Copy"), 2000);
    });
  };
  return btn;
}

function appendMessage(role, content, citations) {
  const wrap = document.createElement("div");
  wrap.className = `message ${role}`;
  const bubble = document.createElement("div");
  bubble.className = "bubble";
  if (role === "assistant") bubble.innerHTML = renderMarkdown(content);
  else bubble.textContent = content;
  wrap.appendChild(bubble);
  if (role === "assistant") {
    if (citations?.length) wrap.appendChild(buildCitations(citations));
    const actions = document.createElement("div");
    actions.className = "msg-actions";
    actions.appendChild(makeCopyBtn(() => bubble.innerText));
    wrap.appendChild(actions);
  }
  messagesEl.appendChild(wrap);
  messagesEl.scrollTop = messagesEl.scrollHeight;
  updateView();
  return wrap;
}

function appendStreamingBubble() {
  const wrap = document.createElement("div");
  wrap.className = "message assistant";
  const pill = document.createElement("div");
  pill.className = "tool-pill";
  pill.innerHTML =
    '<div class="tool-dot"></div><span class="pill-text">Thinking…</span>';
  const bubble = document.createElement("div");
  bubble.className = "bubble";
  bubble.style.display = "none";
  wrap.appendChild(pill);
  wrap.appendChild(bubble);
  messagesEl.appendChild(wrap);
  messagesEl.scrollTop = messagesEl.scrollHeight;
  updateView();
  return {
    wrap,
    bubble,
    statusEl: pill.querySelector(".pill-text"),
    pill,
  };
}

/* ── Send message ──────────────────────────────────── */
async function sendMessage() {
  const q = inputEl.value.trim();
  if (!q || sendBtn.disabled) return;
  inputEl.value = "";
  inputEl.style.height = "auto";
  sendBtn.disabled = true;
  inputEl.disabled = true;
  appendMessage("user", q);

  const { wrap, bubble, statusEl, pill } = appendStreamingBubble();
  let rawAnswer = "",
    answered = false,
    finalCitations = [];

  try {
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question: q }),
    });
    if (!res.ok) {
      pill.remove();
      bubble.style.display = "";
      bubble.textContent = `Error ${res.status} — please try again.`;
      sendBtn.disabled = false;
      inputEl.disabled = false;
      inputEl.focus();
      return;
    }

    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";

    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const parts = buffer.split("\n\n");
      buffer = parts.pop();

      for (const part of parts) {
        for (const line of part.split("\n")) {
          if (!line.startsWith("data: ")) continue;
          let evt;
          try {
            evt = JSON.parse(line.slice(6));
          } catch {
            continue;
          }

          if (evt.type === "status") statusEl.textContent = evt.text;

          if (evt.type === "answer") {
            if (!answered) {
              pill.style.display = "none";
              bubble.style.display = "";
              answered = true;
              if (evt.cached) {
                const badge = document.createElement("span");
                badge.className = "cached-badge";
                badge.textContent = "cached";
                bubble.parentNode.insertBefore(badge, bubble);
              }
            }
            rawAnswer += evt.text;
            bubble.innerHTML = renderMarkdown(rawAnswer);
            messagesEl.scrollTop = messagesEl.scrollHeight;
          }

          if (evt.type === "citations" && evt.data?.length) {
            finalCitations = evt.data;
            wrap.appendChild(buildCitations(evt.data));
            const actions = document.createElement("div");
            actions.className = "msg-actions";
            actions.appendChild(makeCopyBtn(() => bubble.innerText));
            wrap.appendChild(actions);
            messagesEl.scrollTop = messagesEl.scrollHeight;
          }

          if (evt.type === "error") {
            pill.style.display = "none";
            bubble.style.display = "";
            bubble.textContent = `Error: ${evt.text}`;
            answered = true;
          }
          if (evt.type === "done" && !answered) {
            pill.style.display = "none";
            bubble.style.display = "";
            bubble.textContent = "(No response received)";
          }
        }
      }
    }
  } catch {
    pill.style.display = "none";
    bubble.style.display = "";
    bubble.textContent = "Network error — is the server running?";
  }

  sendBtn.disabled = false;
  inputEl.disabled = false;
  inputEl.focus();

  // Persist to history + cache (fire-and-forget)
  if (rawAnswer) {
    fetch("/api/history", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        question: q,
        answer: rawAnswer,
        citations: finalCitations,
        cache: true,
      }),
    }).catch(() => {});
  }
}

/* ── Load chat history on startup ──────────────────── */
async function loadHistory() {
  try {
    const res = await fetch("/api/history");
    const data = await res.json();
    if (!data.history?.length) return;
    data.history.forEach((turn) => {
      appendMessage("user", turn.question);
      appendMessage(
        "assistant",
        turn.answer,
        turn.citations?.length ? turn.citations : undefined,
      );
    });
  } catch {
    /* history is non-critical */
  }
}

/* ── Delete file ───────────────────────────────────── */
async function deleteFile(filename, btnEl) {
  if (
    !confirm(
      `Remove "${filename}" from the index?\n\nThis deletes the file and all its indexed content.`,
    )
  )
    return;
  const card = btnEl.closest(".file-card");
  if (card) {
    card.style.opacity = ".4";
    card.style.pointerEvents = "none";
  }
  try {
    const res = await fetch(
      `/api/files/${encodeURIComponent(filename)}`,
      { method: "DELETE" },
    );
    if (!res.ok)
      throw new Error((await res.json()).detail || "Delete failed");
    setStatus(`Removed: ${filename}`, "success");
    await loadFileList();
  } catch (e) {
    if (card) {
      card.style.opacity = "";
      card.style.pointerEvents = "";
    }
    setStatus(`Could not remove: ${e.message}`, "error");
  }
}

/* ── Model badge ───────────────────────────────────── */
async function loadModelInfo() {
  try {
    const res = await fetch("/health");
    const data = await res.json();
    const raw = (data.model || "").split("/").pop().split(":")[0];
    document.getElementById("model-badge").textContent = raw || "AI Agent";
  } catch {
    document.getElementById("model-badge").textContent = "AI Agent";
  }
}

/* ── Init ──────────────────────────────────────────── */
loadFileList().then(loadHistory);
loadModelInfo();
