'use strict';

// Strip null bytes and normalize whitespace
function sanitiseText(str) {
  if (typeof str !== 'string') return '';
  return str.replace(/\0/g, '').replace(/\s+/g, ' ').trim();
}

// Cap a string to approximately maxWords words
function truncate(str, maxWords = 800) {
  const words = str.split(/\s+/);
  if (words.length <= maxWords) return str;
  return words.slice(0, maxWords).join(' ') + '\n\n[Response truncated for length.]';
}

// Approximate token count (1 token ≈ 4 chars)
function estimateTokens(str) {
  return Math.ceil(str.length / 4);
}

module.exports = { sanitiseText, truncate, estimateTokens };
