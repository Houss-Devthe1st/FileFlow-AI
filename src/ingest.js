'use strict';

const fs = require('fs');
const path = require('path');
const { sanitiseText, estimateTokens } = require('./utils');

const CHUNK_TOKENS = 500;
const OVERLAP_TOKENS = 50;
const DOCS_DIR = path.join(__dirname, '..', 'documents');

// Split text into overlapping chunks of ~CHUNK_TOKENS tokens
function chunkText(text, sourceFile, pageOrSheet) {
  const words = text.split(/\s+/).filter(Boolean);
  const chunks = [];
  let start = 0;
  let id = 0;

  while (start < words.length) {
    const slice = words.slice(start, start + CHUNK_TOKENS * 4);
    let chunkWords = [];
    let tokens = 0;

    for (const word of slice) {
      tokens += Math.ceil(word.length / 4);
      if (tokens > CHUNK_TOKENS) break;
      chunkWords.push(word);
    }

    if (chunkWords.length === 0) break;

    chunks.push({
      id: `${sourceFile}::${pageOrSheet}::${id++}`,
      sourceFile,
      pageOrSheet,
      text: chunkWords.join(' '),
    });

    const overlapWords = Math.floor(OVERLAP_TOKENS * 4);
    start += Math.max(1, chunkWords.length - overlapWords);
  }

  return chunks;
}

// Parse a PDF file and return chunks across all pages
async function parsePDF(filepath) {
  const pdfParse = require('pdf-parse');
  const filename = path.basename(filepath);
  const buffer = fs.readFileSync(filepath);
  const data = await pdfParse(buffer);
  const chunks = [];

  // pdf-parse gives full text; split by form-feed to approximate pages
  const pages = data.text.split(/\f/);
  console.log(`[ingest]   PDF has ${pages.length} page segment(s), ${data.numpages} reported page(s)`);

  pages.forEach((pageText, idx) => {
    const clean = sanitiseText(pageText);
    if (!clean) return;
    const pageChunks = chunkText(clean, filename, `page ${idx + 1}`);
    chunks.push(...pageChunks);
  });

  // If no form-feed separators, treat entire text as one block
  if (chunks.length === 0 && data.text) {
    console.log(`[ingest]   No page separators found — treating as single block`);
    const clean = sanitiseText(data.text);
    chunks.push(...chunkText(clean, filename, 'page 1'));
  }

  return chunks;
}

// Extract a readable string from an exceljs cell value (handles formulas, rich text, dates, etc.)
function extractCellValue(v) {
  if (v === null || v === undefined) return '';
  if (v instanceof Date) return v.toLocaleDateString('en-GB');
  if (typeof v === 'object') {
    if (v.result !== undefined) return String(v.result);              // formula — use computed result
    if (Array.isArray(v.richText)) return v.richText.map((r) => r.text || '').join(''); // rich text
    if (v.text !== undefined) return String(v.text);                  // hyperlink
    if (v.error !== undefined) return '';                             // formula error — skip
    return String(v);
  }
  return String(v);
}

// Parse an Excel file and return chunks per sheet
async function parseExcel(filepath) {
  const ExcelJS = require('exceljs');
  const filename = path.basename(filepath);
  const workbook = new ExcelJS.Workbook();
  await workbook.xlsx.readFile(filepath);
  const chunks = [];

  workbook.eachSheet((worksheet) => {
    const sheetName = worksheet.name;
    const rows = [];

    worksheet.eachRow({ includeEmpty: false }, (row) => {
      // row.values is 1-indexed and sparse — slice(1) removes the leading undefined
      const cells = row.values.slice(1).map(extractCellValue);
      rows.push(cells);
    });

    if (rows.length === 0) {
      console.log(`[ingest]   Sheet "${sheetName}" — empty, skipped`);
      return;
    }

    // Convert rows to a markdown-style table string
    const header    = rows[0].join(' | ');
    const separator = rows[0].map(() => '---').join(' | ');
    const body      = rows.slice(1).map((r) => r.join(' | ')).join('\n');

    const tableText = `Sheet: ${sheetName}\n${header}\n${separator}\n${body}`;
    const clean = sanitiseText(tableText);
    const sheetChunks = chunkText(clean, filename, `sheet:${sheetName}`);
    console.log(`[ingest]   Sheet "${sheetName}" — ${rows.length} rows → ${sheetChunks.length} chunk(s)`);
    chunks.push(...sheetChunks);
  });

  return chunks;
}

// Scan /documents, parse all supported files, return indexed data
async function indexDocuments() {
  const result = { chunks: [], files: [], failed: [], rawTables: {} };

  if (!fs.existsSync(DOCS_DIR)) {
    fs.mkdirSync(DOCS_DIR, { recursive: true });
  }

  const entries = fs.readdirSync(DOCS_DIR);
  const supported = entries.filter((f) =>
    /\.(pdf|xlsx|xls)$/i.test(f) && !f.startsWith('.')
  );

  if (supported.length === 0) {
    console.log('[ingest] No documents found in /documents — add PDF or Excel files to get started.');
    return result;
  }

  for (const filename of supported) {
    const filepath = path.join(DOCS_DIR, filename);
    const ext = path.extname(filename).toLowerCase();

    try {
      let fileChunks = [];

      if (ext === '.pdf') {
        fileChunks = await parsePDF(filepath);
      } else {
        fileChunks = await parseExcel(filepath);
        // Store full raw table text for extract_table_data tool
        result.rawTables[filename] = fileChunks.reduce((acc, c) => {
          const sheet = c.pageOrSheet;
          acc[sheet] = (acc[sheet] || '') + c.text + '\n';
          return acc;
        }, {});
      }

      result.chunks.push(...fileChunks);
      result.files.push(filename);
      console.log(`[ingest] Indexed ${filename} → ${fileChunks.length} chunks`);
    } catch (err) {
      console.warn(`[ingest] WARNING: Could not read "${filename}": ${err.message}`);
      result.failed.push(filename);
    }
  }

  console.log(`[ingest] Total: ${result.chunks.length} chunks from ${result.files.length} file(s)`);
  return result;
}

module.exports = { indexDocuments, DOCS_DIR };
