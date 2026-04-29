'use strict';

require('dotenv').config();

if (!process.env.OPENROUTER_API_KEY) {
  console.error('[server] FATAL: OPENROUTER_API_KEY is not set. Copy .env.example to .env and add your key.');
  process.exit(1);
}

const fs = require('fs');
const express = require('express');
const multer = require('multer');
const path = require('path');
const { indexDocuments, DOCS_DIR } = require('./ingest');
const { runAgent } = require('./agent');

const app = express();
const PORT = process.env.PORT || 3000;

// Ensure /documents exists before multer tries to write to it
fs.mkdirSync(DOCS_DIR, { recursive: true });

app.use(express.json());
app.use(express.static(path.join(__dirname, '..', 'public')));

// Log every incoming request
app.use((req, _res, next) => {
  console.log(`[server] ${req.method} ${req.path}`);
  next();
});

// Save uploaded files directly into /documents, keeping original filename
const storage = multer.diskStorage({
  destination: (_req, _file, cb) => cb(null, DOCS_DIR),
  filename: (_req, file, cb) => cb(null, file.originalname),
});

const upload = multer({
  storage,
  fileFilter: (_req, file, cb) => {
    if (/\.(pdf|xlsx|xls)$/i.test(file.originalname)) return cb(null, true);
    cb(new multer.MulterError('LIMIT_UNEXPECTED_FILE', `Unsupported type: ${file.originalname}. Only PDF and Excel files are accepted.`));
  },
});

// Shared in-memory index — replaced on every reindex
let indexedData = { chunks: [], files: [], failed: [], rawTables: {} };

// POST /api/chat — answer a user question
app.post('/api/chat', async (req, res) => {
  const { question } = req.body;
  if (!question || typeof question !== 'string' || !question.trim()) {
    return res.status(400).json({ error: 'Request body must include a non-empty "question" string.' });
  }

  try {
    const result = await runAgent(question.trim(), indexedData);
    res.json(result);
  } catch (err) {
    console.error(`[server] Agent error: ${err.message}`);
    res.status(500).json({ error: 'The agent encountered an error. Please try again.' });
  }
});

// GET /api/files — list indexed and failed files
app.get('/api/files', (_req, res) => {
  res.json({ files: indexedData.files, failed: indexedData.failed });
});

// POST /api/reindex — rescan and reindex /documents
app.post('/api/reindex', async (_req, res) => {
  try {
    indexedData = await indexDocuments();
    res.json({ status: 'ok', filesIndexed: indexedData.files.length, failed: indexedData.failed });
  } catch (err) {
    console.error(`[server] Reindex error: ${err.message}`);
    res.status(500).json({ error: 'Reindexing failed. Check server logs.' });
  }
});

// POST /api/upload — receive files, save to /documents, reindex automatically
app.post('/api/upload', (req, res) => {
  upload.array('files', 20)(req, res, async (err) => {
    if (err) {
      const message = err.field || err.message || 'Upload error';
      console.warn(`[server] Upload rejected: ${message}`);
      return res.status(400).json({ error: message });
    }

    if (!req.files || req.files.length === 0) {
      return res.status(400).json({ error: 'No files were received. Make sure you selected PDF or Excel files.' });
    }

    const uploaded = req.files.map((f) => f.originalname);
    console.log(`[server] Uploaded: ${uploaded.join(', ')} — reindexing…`);

    try {
      indexedData = await indexDocuments();
      res.json({ uploaded, filesIndexed: indexedData.files.length, failed: indexedData.failed });
    } catch (indexErr) {
      console.error(`[server] Reindex after upload failed: ${indexErr.message}`);
      res.status(500).json({ error: 'Files saved but indexing failed. Try reloading.' });
    }
  });
});

// Global error handler — ensures all unhandled Express errors return JSON, not HTML
app.use((err, _req, res, _next) => {
  console.error(`[server] Unhandled error: ${err.message}`);
  res.status(500).json({ error: err.message || 'An unexpected server error occurred.' });
});

// Start server — index any pre-existing documents on boot
(async () => {
  try {
    indexedData = await indexDocuments();
  } catch (err) {
    console.warn(`[server] Initial indexing failed: ${err.message}`);
  }

  app.listen(PORT, () => {
    console.log(`[server] FileFlow AI running at http://localhost:${PORT}`);
  });
})();
