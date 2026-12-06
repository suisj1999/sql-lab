/** Rendering the model's markdown, and the partial rendering while it streams. */

import { escapeHtml } from './dom.js';

/**
 * Render a markdown subset: code fences, headings, lists and paragraphs.
 *
 * @param {string} text The markdown.
 * @returns {string} The HTML.
 */
export function renderMarkdown(text) {
  const blocks = [];
  let rest = String(text || '');

  // Pull out code blocks first so inline rules cannot mangle them.
  // While streaming, the last block may still be unclosed; append a fence so
  // the whole tail does not collapse into prose.
  if ((rest.match(/```/g) || []).length % 2 === 1) rest += '\n```';
  rest = rest.replace(/```(\w*)\n([\s\S]*?)```/g, (_, lang, code) => {
    blocks.push(`<pre><code>${escapeHtml(code.replace(/\n$/, ''))}</code></pre>`);
    return `\n%%BLOCK${blocks.length - 1}%%\n`;
  });

  const lines = rest.split('\n');
  const out = [];
  let listType = null;

  const closeList = () => {
    if (listType) { out.push(`</${listType}>`); listType = null; }
  };

  for (const line of lines) {
    const text = line.trimEnd();
    const placeholder = text.trim().match(/^%%BLOCK(\d+)%%$/);
    // Models tend to write `**Tables used**:` — treat it as a heading when it
    // occupies a whole line.
    const heading = text.match(/^\*\*(.+?)\*\*\s*[：:]?\s*$/);
    const ordered = text.match(/^(\d+)\.\s+(.*)$/);
    const bullet = text.match(/^[-*]\s+(.*)$/);

    if (placeholder) {
      closeList();
      out.push(blocks[Number(placeholder[1])]);
    } else if (heading) {
      closeList();
      out.push(`<h4>${escapeHtml(heading[1].replace(/[：:]\s*$/, ''))}</h4>`);
    } else if (ordered) {
      if (listType !== 'ol') { closeList(); out.push('<ol>'); listType = 'ol'; }
      out.push(`<li>${inline(ordered[2])}</li>`);
    } else if (bullet) {
      if (listType !== 'ul') { closeList(); out.push('<ul>'); listType = 'ul'; }
      out.push(`<li>${inline(bullet[1])}</li>`);
    } else if (text.trim() === '') {
      closeList();
    } else {
      closeList();
      out.push(`<p>${inline(text)}</p>`);
    }
  }
  closeList();

  return out.join('\n');
}

function inline(text) {
  return escapeHtml(text)
    .replace(/`([^`]+)`/g, '<code>$1</code>')
    .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
}

/**
 * Pull the SQL block out of a partial model response.
 *
 * The fence may not be closed yet while the stream is still running.
 *
 * @param {string} text The text so far.
 * @returns {string} The SQL, or an empty string.
 */
export function partialSql(text) {
  const fenced = text.match(/```(?:sql)?[ \t]*\n([\s\S]*?)(?:```|$)/i);
  return fenced ? fenced[1].trim() : '';
}

/**
 * Build a throttled renderer: no need to reflow the DOM for every token.
 *
 * @param {HTMLElement} target The element to write into.
 * @param {function(string): void} onTick Called with the text on each flush.
 * @returns {function(string): void} The renderer.
 */
export function makeRenderer(target, onTick) {
  let last = 0;
  let pending = null;
  const flush = () => {
    if (pending === null) return;
    target.innerHTML = renderMarkdown(pending);
    if (onTick) onTick(pending);
    pending = null;
    last = Date.now();
  };
  return (text) => {
    pending = text;
    if (Date.now() - last > 120) flush();
  };
}
