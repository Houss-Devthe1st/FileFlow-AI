'use strict';

// Score a chunk against a query using token overlap (simple TF-IDF approximation)
function scoreChunk(chunk, queryTokens) {
  const chunkTokens = new Set(chunk.text.toLowerCase().split(/\W+/).filter(Boolean));
  let hits = 0;
  for (const token of queryTokens) {
    if (chunkTokens.has(token)) hits++;
  }
  return hits / Math.sqrt(chunkTokens.size + 1);
}

// Tool schemas in OpenAI function-calling format (used by OpenRouter)
const TOOL_SCHEMAS = [
  {
    type: 'function',
    function: {
      name: 'search_documents',
      description:
        'Search the indexed documents for content relevant to a query. Call this first — and call it multiple times with different queries to get full coverage of a topic.',
      parameters: {
        type: 'object',
        properties: {
          query: { type: 'string', description: 'Natural-language search query' },
          top_k: { type: 'number', description: 'Maximum results to return (default 10, max 20)' },
        },
        required: ['query'],
      },
    },
  },
  {
    type: 'function',
    function: {
      name: 'list_source_files',
      description: 'List all document filenames currently indexed.',
      parameters: { type: 'object', properties: {}, required: [] },
    },
  },
  {
    type: 'function',
    function: {
      name: 'extract_table_data',
      description:
        'Retrieve the full raw table content from an Excel file or a specific sheet. Use this for any question involving numbers, costs, quantities, or dates in spreadsheets.',
      parameters: {
        type: 'object',
        properties: {
          filename: { type: 'string', description: 'Exact filename of the Excel file' },
          sheet: { type: 'string', description: 'Sheet name (optional — omit to get all sheets)' },
        },
        required: ['filename'],
      },
    },
  },
  {
    type: 'function',
    function: {
      name: 'summarise_document',
      description:
        'Retrieve a large portion of a document\'s content so you can produce a thorough summary. Use this when the user asks to summarise or explain a whole document.',
      parameters: {
        type: 'object',
        properties: {
          filename: { type: 'string', description: 'Exact filename to summarise' },
        },
        required: ['filename'],
      },
    },
  },
];

// Tool executor — takes a tool name + input and returns a result string
function executeTool(toolName, toolInput, indexedData) {
  const { chunks, files, rawTables } = indexedData;

  if (toolName === 'search_documents') {
    const { query, top_k = 10 } = toolInput;
    const k = Math.min(top_k, 20);
    const queryTokens = new Set(query.toLowerCase().split(/\W+/).filter(Boolean));

    const scored = chunks
      .map((chunk) => ({ chunk, score: scoreChunk(chunk, queryTokens) }))
      .filter((r) => r.score > 0)
      .sort((a, b) => b.score - a.score)
      .slice(0, k);

    if (scored.length === 0) {
      console.log(`[tools] search_documents("${query}") → 0 results`);
      return JSON.stringify({ results: [], message: 'No matching content found.' });
    }

    console.log(`[tools] search_documents("${query}") → ${scored.length} result(s)`);

    const results = scored.map(({ chunk, score }) => ({
      sourceFile: chunk.sourceFile,
      pageOrSheet: chunk.pageOrSheet,
      excerpt: chunk.text.slice(0, 600),
      score: Math.round(score * 1000) / 1000,
    }));

    return JSON.stringify({ results });
  }

  if (toolName === 'list_source_files') {
    console.log(`[tools] list_source_files → ${files.length} file(s)`);
    return JSON.stringify({ files });
  }

  if (toolName === 'extract_table_data') {
    const { filename, sheet } = toolInput;
    const tableData = rawTables[filename];

    if (!tableData) {
      console.warn(`[tools] extract_table_data: no table data for "${filename}"`);
      return JSON.stringify({ error: `No table data found for "${filename}". Is it an Excel file that was indexed?` });
    }

    if (sheet) {
      const key = `sheet:${sheet}`;
      const content = tableData[key];
      if (!content) {
        console.warn(`[tools] extract_table_data: sheet "${sheet}" not found in "${filename}"`);
        return JSON.stringify({ error: `Sheet "${sheet}" not found in "${filename}".` });
      }
      console.log(`[tools] extract_table_data("${filename}", sheet="${sheet}") → ${content.length} chars`);
      return JSON.stringify({ filename, sheet, content });
    }

    const allContent = Object.entries(tableData)
      .map(([s, c]) => `=== ${s} ===\n${c}`)
      .join('\n\n');
    console.log(`[tools] extract_table_data("${filename}", all sheets) → ${allContent.length} chars`);
    return JSON.stringify({ filename, content: allContent });
  }

  if (toolName === 'summarise_document') {
    const { filename } = toolInput;
    const fileChunks = chunks.filter((c) => c.sourceFile === filename);

    if (fileChunks.length === 0) {
      console.warn(`[tools] summarise_document: no chunks for "${filename}"`);
      return JSON.stringify({ error: `No indexed content found for "${filename}".` });
    }

    // Return up to 25 chunks (~12 500 tokens) for a thorough summary
    const limit = Math.min(fileChunks.length, 25);
    const excerpt = fileChunks.slice(0, limit).map((c) => c.text).join('\n\n');
    console.log(`[tools] summarise_document("${filename}") → ${limit}/${fileChunks.length} chunks`);
    return JSON.stringify({ filename, chunksReturned: limit, totalChunks: fileChunks.length, excerpt });
  }

  console.warn(`[tools] Unknown tool called: ${toolName}`);
  return JSON.stringify({ error: `Unknown tool: ${toolName}` });
}

module.exports = { TOOL_SCHEMAS, executeTool };
