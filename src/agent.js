'use strict';

const OpenAI = require('openai');
const { TOOL_SCHEMAS, executeTool } = require('./tools');

const client = new OpenAI({
  apiKey: process.env.OPENROUTER_API_KEY,
  baseURL: 'https://openrouter.ai/api/v1',
});

const MODEL = process.env.MODEL_NAME || 'anthropic/claude-sonnet-4-5';

const SYSTEM_PROMPT = `You are a thorough document analysis assistant. You have access to tools that search and extract content from a set of indexed project documents (PDFs and Excel files).

Rules:
1. Before answering, call search_documents one or more times using different relevant queries to gather all pertinent content. Do not stop after a single search — if the question has multiple aspects, search for each one separately.
2. For questions involving numbers, costs, or tabular data, always call extract_table_data in addition to search_documents to get the raw figures. Never estimate numeric values.
3. Every factual claim MUST be followed by a citation: [source: <filename>, page/sheet: <X>].
4. If no relevant content is found after searching thoroughly, say so clearly. Never fabricate information.
5. Be comprehensive and detailed. Cover all relevant sections of the documents. Do not truncate or summarise away important details unless the user asks for a brief overview.
6. Structure long answers with headers and bullet points for readability.
7. For document summaries, call summarise_document and cover every major section — scope, dates, costs, parties, obligations, and any other significant content present.`;

// Run the OpenRouter tool-calling loop and return { answer, citations }
async function runAgent(question, indexedData) {
  if (indexedData.files.length === 0) {
    return {
      answer: 'No documents are currently indexed. Please upload PDF or Excel files using the panel on the left.',
      citations: [],
    };
  }

  console.log(`[agent] Question received: "${question.slice(0, 120)}${question.length > 120 ? '…' : ''}"`);

  const messages = [
    { role: 'system', content: SYSTEM_PROMPT },
    { role: 'user', content: question },
  ];
  const citations = [];

  for (let iteration = 0; iteration < 15; iteration++) {
    console.log(`[agent] Iteration ${iteration + 1} — calling ${MODEL}`);

    const response = await client.chat.completions.create({
      model: MODEL,
      max_tokens: 8192,
      tools: TOOL_SCHEMAS,
      messages,
    });

    const choice = response.choices[0];
    const { finish_reason, message } = choice;

    messages.push(message);

    if (finish_reason === 'stop' || finish_reason === 'end_turn') {
      const answer = message.content || '';
      console.log(`[agent] Final answer — ${answer.split(/\s+/).length} words, ${citations.length} citation(s)`);
      return {
        answer,
        citations: citations.map(({ file, page }) => ({ file, page })),
      };
    }

    if (finish_reason === 'tool_calls' && message.tool_calls) {
      for (const toolCall of message.tool_calls) {
        const toolName = toolCall.function.name;
        const toolInput = JSON.parse(toolCall.function.arguments);

        console.log(`[agent]   → tool call: ${toolName}(${JSON.stringify(toolInput)})`);

        const resultStr = executeTool(toolName, toolInput, indexedData);

        if (toolName === 'search_documents') {
          try {
            const parsed = JSON.parse(resultStr);
            if (parsed.results) {
              for (const r of parsed.results) {
                const key = `${r.sourceFile}::${r.pageOrSheet}`;
                if (!citations.find((c) => c.key === key)) {
                  citations.push({ key, file: r.sourceFile, page: r.pageOrSheet });
                }
              }
            }
          } catch (_) {}
        }

        messages.push({
          role: 'tool',
          tool_call_id: toolCall.id,
          content: resultStr,
        });
      }
      continue;
    }

    console.warn(`[agent] Unexpected finish_reason: ${finish_reason} — stopping loop`);
    break;
  }

  const fallback = messages.findLast((m) => m.role === 'assistant')?.content || 'No response generated.';
  return {
    answer: fallback,
    citations: citations.map(({ file, page }) => ({ file, page })),
  };
}

module.exports = { runAgent };
