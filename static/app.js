'use strict';

/* ── State ────────────────────────────────────────── */

const state = {
  connections: [],
  connId: null,
  database: null,
  tables: [],
  selected: new Set(),
  mode: 'generate',
  lastRun: null,
  pendingRewrite: null,
  maxDetailedChars: 6000,
  controller: null,
  timer: null,
  startedAt: 0,
};

const $ = (id) => document.getElementById(id);

const els = {
  connSelect: $('conn-select'),
  dbSelect: $('db-select'),
  btnManage: $('btn-manage'),
  btnRefresh: $('btn-refresh'),
  llmBadge: $('llm-badge'),
  schemaSearch: $('schema-search'),
  selectAll: $('select-all-tables'),
  selectionHint: $('selection-hint'),
  schemaTree: $('schema-tree'),
  schemaMeta: $('schema-meta'),
  question: $('question'),
  notes: $('notes'),
  modeHint: $('mode-hint'),
  editor: $('editor'),
  editorStatus: $('editor-status'),
  btnGenerate: $('btn-generate'),
  btnOptimize: $('btn-optimize'),
  btnExplain: $('btn-explain'),
  btnCopy: $('btn-copy'),
  btnFormat: $('btn-format'),
  btnPlan: $('btn-plan'),
  btnRun: $('btn-run'),
  btnApply: $('btn-apply'),
  resultMeta: $('result-meta'),
  resultBody: $('result-body'),
  diagnosticBody: $('diagnostic-body'),
  planBody: $('plan-body'),
  modal: $('modal'),
  modalClose: $('modal-close'),
  connList: $('conn-list'),
  connForm: $('conn-form'),
  toast: $('toast'),
};

/* ── Utilities ────────────────────────────────────── */

function escapeHtml(text) {
  return String(text)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    headers: { 'Content-Type': 'application/json' },
    ...options,
    body: options.body ? JSON.stringify(options.body) : undefined,
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(data.error || `Request failed (HTTP ${response.status})`);
    error.raw = data.raw || null;
    throw error;
  }
  return data;
}

/* ── SSE streaming ────────────────────────────────── */

function parseSseFrame(frame) {
  let event = 'message';
  const data = [];
  for (const line of frame.split('\n')) {
    if (line.startsWith('event:')) event = line.slice(6).trim();
    else if (line.startsWith('data:')) data.push(line.slice(5).trim());
  }
  if (!data.length) return null;
  try {
    return { event, data: JSON.parse(data.join('\n')) };
  } catch {
    return { event, data: {} };
  }
}

async function streamApi(path, body, onDelta, signal) {
  const response = await fetch(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
    signal,
  });
  if (!response.ok || !response.body) {
    const data = await response.json().catch(() => ({}));
    throw new Error(data.error || `Request failed (HTTP ${response.status})`);
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder('utf-8');
  let buffer = '';
  let text = '';
  let result = null;
  let failure = null;

  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let cut;
    while ((cut = buffer.indexOf('\n\n')) !== -1) {
      const frame = parseSseFrame(buffer.slice(0, cut));
      buffer = buffer.slice(cut + 2);
      if (!frame) continue;
      if (frame.event === 'delta') {
        text += frame.data.text || '';
        if (onDelta) onDelta(text);
      } else if (frame.event === 'done') {
        result = frame.data;
      } else if (frame.event === 'error') {
        failure = new Error(frame.data.error || 'Generation failed');
        failure.raw = frame.data.raw || null;
      }
    }
  }

  if (failure) throw failure;
  if (!result) throw new Error('The connection closed before a complete result arrived.');
  return { data: result, text };
}

// Pull the SQL block out of a partial model response; the fence may not be
// closed yet while the stream is still running.
function partialSql(text) {
  const fenced = text.match(/```(?:sql)?[ \t]*\n([\s\S]*?)(?:```|$)/i);
  return fenced ? fenced[1].trim() : '';
}

// Throttled rendering: no need to reflow the DOM for every streamed token.
function makeRenderer(target, onTick) {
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

let toastTimer = null;
function toast(message, kind = '') {
  els.toast.textContent = message;
  els.toast.className = `toast ${kind ? 'is-' + kind : ''}`;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => els.toast.classList.add('is-hidden'), 4200);
}

/* ── Request lifecycle: timing + cancel ───────────── */

// Time to first token from the gateway varies wildly (seconds to over a
// minute), so progress has to be visible and the request cancellable.
function beginRequest(button, busyLabel) {
  if (state.controller) {
    state.controller.abort();
    return null;
  }
  const controller = new AbortController();
  state.controller = controller;
  button.dataset.label = button.textContent;
  button.textContent = 'Cancel';
  button.classList.add('is-cancel');
  state.startedAt = Date.now();
  state.timer = setInterval(() => {
    const seconds = ((Date.now() - state.startedAt) / 1000).toFixed(0);
    els.editorStatus.textContent = `${busyLabel} ${seconds}s`;
  }, 500);
  return controller;
}

function endRequest(button) {
  clearInterval(state.timer);
  state.timer = null;
  state.controller = null;
  button.textContent = button.dataset.label || button.textContent;
  button.classList.remove('is-cancel');
}

function isAbort(error) {
  return error && error.name === 'AbortError';
}

/* ── Minimal markdown rendering ───────────────────── */

function renderMarkdown(text) {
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

/* ── Schema rendering ─────────────────────────────── */

function renderSchema() {
  renderSelectionHint();
  const keyword = els.schemaSearch.value.trim().toLowerCase();
  const visible = state.tables.filter((table) => {
    if (!keyword) return true;
    if (table.qualified.toLowerCase().includes(keyword)) return true;
    return table.columns.some((c) => c.name.toLowerCase().includes(keyword));
  });

  if (!visible.length) {
    els.schemaTree.innerHTML = `<div class="empty">${keyword ? 'No matching tables or columns.' : 'This database has no readable tables.'}</div>`;
    els.schemaMeta.textContent = state.tables.length ? `${visible.length}/${state.tables.length}` : '';
    return;
  }

  els.schemaMeta.textContent = `${visible.length} / ${state.tables.length} tables`;

  const html = visible.map((table) => {
    const checked = state.selected.has(table.qualified) ? ' checked' : '';
    const rows = table.row_estimate != null
      ? `<span class="table-rows">~${formatCount(table.row_estimate)}</span>` : '';
    const columns = table.columns.map((column) => {
      const flags = [];
      if (column.is_pk) flags.push('<span class="col-flag pk">PK</span>');
      if (column.is_fk) flags.push('<span class="col-flag">FK</span>');
      return `<button type="button" class="schema-column"
                   data-table="${escapeHtml(table.qualified)}"
                   data-column="${escapeHtml(column.name)}"
                   aria-label="Insert column ${escapeHtml(column.name)} into the editor"
                   title="${escapeHtml(column.fk_ref || column.data_type)}">
        <span class="col-name">${escapeHtml(column.name)}</span>
        <span class="col-type">${escapeHtml(column.data_type)}</span>
        ${flags.join('')}
      </button>`;
    }).join('');

    return `<div class="schema-table" data-qualified="${escapeHtml(table.qualified)}">
      <div class="schema-table-head">
        <input type="checkbox" class="table-check"${checked}
               data-qualified="${escapeHtml(table.qualified)}"
               aria-label="Include table ${escapeHtml(table.qualified)} in the model context">
        <button type="button" class="table-toggle" aria-expanded="false"
                aria-label="Show columns of ${escapeHtml(table.qualified)}">
          <span class="caret" aria-hidden="true">▶</span>
          <span class="table-name" title="${escapeHtml(table.qualified)}">${escapeHtml(table.name)}</span>
        </button>
        ${rows}
      </div>
      <div class="schema-columns">${columns}</div>
    </div>`;
  }).join('');

  els.schemaTree.innerHTML = html;
  renderSelectionHint();
}

function renderSelectionHint() {
  const count = state.selected.size;
  if (!count) {
    els.selectionHint.textContent = '';
    return;
  }
  els.selectionHint.textContent = count > 3
    ? `${count} tables selected — columns will be trimmed if there are too many`
    : `${count} tables selected`;
}

function formatCount(value) {
  if (value >= 1000000) return (value / 1000000).toFixed(1) + 'M';
  if (value >= 1000) return Math.round(value / 1000) + 'k';
  return String(value);
}

/* ── Result rendering ─────────────────────────────── */

function renderResult(data) {
  els.resultMeta.innerHTML = '';
  const add = (label, value, cls) => {
    const span = document.createElement('span');
    span.className = cls || '';
    span.textContent = `${label} ${value}`;
    els.resultMeta.appendChild(span);
  };

  if (data.error) {
    add('Failed', data.error, 'danger');
    els.resultBody.innerHTML = `<div class="empty">${escapeHtml(data.error)}</div>`;
    return;
  }

  add('Rows', data.row_count ?? 0, 'ok');
  add('Elapsed', `${data.elapsed_ms} ms`);
  if (data.truncated) add('Truncated', `showing first ${data.row_count} rows`, 'warn');
  if (data.sql && data.sql !== (els.editor.value || '').trim()) {
    add('Executed', 'LIMIT appended automatically', 'warn');
  }

  if (!data.columns || !data.columns.length) {
    els.resultBody.innerHTML = '<div class="empty">The statement returned no result set.</div>';
    return;
  }

  const head = data.columns.map((c) => `<th scope="col">${escapeHtml(c)}</th>`).join('');
  const body = (data.rows || []).map((row) => {
    const cells = row.map((value) => {
      if (value === null || value === undefined) {
        return '<td class="is-null">NULL</td>';
      }
      return `<td title="${escapeHtml(value)}">${escapeHtml(value)}</td>`;
    }).join('');
    return `<tr>${cells}</tr>`;
  }).join('');

  els.resultBody.innerHTML =
    `<table class="result-table"><caption class="sr-only">Query result</caption>` +
    `<thead><tr>${head}</tr></thead><tbody>${body}</tbody></table>`;
}

/* ── Data loading ─────────────────────────────────── */

async function loadConnections() {
  const data = await api('/api/connections');
  state.connections = data.connections || [];
  state.maxDetailedChars = data.max_detailed_chars || 6000;

  els.connSelect.innerHTML = state.connections.map((conn) =>
    `<option value="${escapeHtml(conn.id)}">${escapeHtml(conn.name)}</option>`).join('');

  const ids = state.connections.map((c) => c.id);
  if (!state.connId || !ids.includes(state.connId)) {
    state.connId = ids[0] || null;
  }
  if (state.connId) els.connSelect.value = state.connId;

  const llm = data.llm || {};
  if (llm.configured) {
    els.llmBadge.textContent = llm.model || 'LLM';
    els.llmBadge.className = 'badge badge-ready';
    els.llmBadge.title = `${llm.model} @ ${llm.base_url}`;
  } else {
    els.llmBadge.textContent = 'LLM not configured';
    els.llmBadge.className = 'badge badge-idle';
  }
}

async function loadDatabases() {
  if (!state.connId) return;
  els.dbSelect.disabled = true;
  try {
    const data = await api(`/api/databases?conn_id=${encodeURIComponent(state.connId)}`);
    const list = data.databases || [];
    els.dbSelect.innerHTML = list.map((db) =>
      `<option value="${escapeHtml(db)}">${escapeHtml(db)}</option>`).join('');
    const conn = state.connections.find((c) => c.id === state.connId);
    if (conn && conn.database && list.includes(conn.database)) {
      els.dbSelect.value = conn.database;
    }
    state.database = els.dbSelect.value || list[0] || null;
    els.dbSelect.disabled = false;
    if (state.database) await loadSchema();
  } catch (error) {
    els.dbSelect.disabled = false;
    toast(error.message, 'error');
  }
}

async function loadSchema() {
  if (!state.connId || !state.database) return;
  els.schemaTree.innerHTML = '<div class="empty">Reading schema…</div>';
  try {
    const data = await api('/api/schema', {
      method: 'POST',
      body: { conn_id: state.connId, database: state.database },
    });
    state.tables = data.tables || [];
    els.schemaMeta.textContent = `${state.tables.length} tables`;
    renderSchema();
  } catch (error) {
    els.schemaTree.innerHTML = `<div class="empty">${escapeHtml(error.message)}</div>`;
    toast(error.message, 'error');
  }
}

/* ── Actions ──────────────────────────────────────── */

async function generate() {
  const question = els.question.value.trim();
  if (!question) { toast('Describe your business requirement first.', 'error'); return; }
  if (!state.connId) { toast('Pick a connection first.', 'error'); return; }

  const controller = beginRequest(els.btnGenerate, 'Model is generating');
  if (!controller) { toast('Cancelled.'); return; }
  switchPanel('diagnostic');
  const render = makeRenderer(els.diagnosticBody, (text) => {
    const sql = partialSql(text);
    if (sql) els.editor.value = sql;
  });
  try {
    const { data } = await streamApi('/api/generate/stream', {
      conn_id: state.connId,
      database: state.database,
      question,
      notes: els.notes.value,
      tables: Array.from(state.selected),
    }, render, controller.signal);
    els.editor.value = data.sql;
    els.editorStatus.textContent = `Tables used: ${(data.used_tables || []).join(', ') || 'not specified'}`;
    els.diagnosticBody.innerHTML = renderMarkdown(data.raw || '');
    toast('SQL generated', 'ok');
  } catch (error) {
    if (isAbort(error)) { els.editorStatus.textContent = 'Cancelled'; return; }
    els.editorStatus.textContent = '';
    if (error.raw) {
      els.diagnosticBody.innerHTML = renderMarkdown(error.raw);
      switchPanel('diagnostic');
    }
    toast(error.message, 'error');
  } finally {
    endRequest(els.btnGenerate);
  }
}

async function optimize() {
  const sql = els.editor.value.trim();
  if (!sql) { toast('Put the SQL you want to optimise in the editor first.', 'error'); return; }
  const controller = beginRequest(els.btnOptimize, 'Analysing the query plan and indexes');
  if (!controller) { toast('Cancelled.'); return; }
  switchPanel('diagnostic');
  const render = makeRenderer(els.diagnosticBody);
  try {
    const { data } = await streamApi('/api/optimize/stream', {
      conn_id: state.connId,
      database: state.database,
      sql,
      tables: Array.from(state.selected),
    }, render, controller.signal);
    els.diagnosticBody.innerHTML = renderMarkdown(data.report || '');
    if (data.rewritten) {
      state.pendingRewrite = data.sql;
      els.btnApply.classList.remove('is-hidden');
      els.editorStatus.textContent = 'Rewrite available — click "Replace with rewrite" to apply';
    } else {
      state.pendingRewrite = null;
      els.btnApply.classList.add('is-hidden');
      els.editorStatus.textContent = 'No rewrite needed';
    }
    toast(data.rewritten ? 'Rewrite ready' : 'No rewrite needed', 'ok');
  } catch (error) {
    if (isAbort(error)) { els.editorStatus.textContent = 'Cancelled'; return; }
    els.editorStatus.textContent = '';
    toast(error.message, 'error');
  } finally {
    endRequest(els.btnOptimize);
  }
}

async function explain() {
  const sql = els.editor.value.trim();
  if (!sql) { toast('Put the SQL you want explained in the editor first.', 'error'); return; }
  const controller = beginRequest(els.btnExplain, 'Explaining');
  if (!controller) { toast('Cancelled.'); return; }
  switchPanel('diagnostic');
  const render = makeRenderer(els.diagnosticBody);
  try {
    const { data } = await streamApi('/api/explain/stream', {
      conn_id: state.connId,
      database: state.database,
      sql,
      tables: Array.from(state.selected),
    }, render, controller.signal);
    els.diagnosticBody.innerHTML = renderMarkdown(data.report || '');
    toast('Explanation ready', 'ok');
  } catch (error) {
    if (isAbort(error)) { els.editorStatus.textContent = 'Cancelled'; return; }
    toast(error.message, 'error');
  } finally {
    endRequest(els.btnExplain);
  }
}

async function run() {
  const sql = els.editor.value.trim();
  if (!sql) { toast('The editor is empty.', 'error'); return; }
  els.btnRun.disabled = true;
  els.editorStatus.textContent = 'Running…';
  try {
    const data = await api('/api/run', {
      method: 'POST',
      body: { conn_id: state.connId, database: state.database, sql },
    });
    state.lastRun = data;
    renderResult(data);
    switchPanel('result');
    els.editorStatus.textContent = `Returned ${data.row_count} rows / ${data.elapsed_ms} ms`;
  } catch (error) {
    renderResult({ error: error.message });
    switchPanel('result');
    els.editorStatus.textContent = 'Run failed';
  } finally {
    els.btnRun.disabled = false;
  }
}

async function showPlan() {
  const sql = els.editor.value.trim();
  if (!sql) { toast('The editor is empty.', 'error'); return; }
  els.planBody.textContent = 'Fetching the query plan…';
  switchPanel('plan');
  try {
    const data = await api('/api/plan', {
      method: 'POST',
      body: { conn_id: state.connId, database: state.database, sql },
    });
    els.planBody.textContent = data.plan || '(no plan output)';
  } catch (error) {
    els.planBody.textContent = `Failed to fetch: ${error.message}`;
  }
}

/* ── SQL formatting (good enough, not exhaustive) ─── */

const SQL_INDENT_TRIGGERS = /^(left\s+|right\s+|inner\s+|full\s+|cross\s+)?(join|from|where|group\s+by|order\s+by|having|limit|offset|union)\b/i;

function formatSql(sql) {
  const lines = sql.split('\n');
  const out = [];
  let depth = 0;

  for (const raw of lines) {
    let line = raw.trim();
    if (!line) continue;

    // Indent the whole block by the current nesting depth (subquery bodies).
    const indent = '  '.repeat(Math.max(0, depth));
    line = line.replace(/\s+/g, ' ');

    if (SQL_INDENT_TRIGGERS.test(line)) {
      out.push(indent + line);
      continue;
    }

    out.push(indent + line);

    depth += (line.match(/\(/g) || []).length;
    depth -= (line.match(/\)/g) || []).length;
    depth = Math.max(0, depth);
  }

  return out.join('\n')
    .replace(/\s+,\s*/g, ', ')
    .replace(/\s+\)/g, ')')
    .replace(/\(\s+/g, '(');
}

/* ── Panel and mode switching ─────────────────────── */

/* Select the active tab and move the roving tabindex with it. */
function selectTab(tab) {
  const list = tab.closest('[role="tablist"]');
  list.querySelectorAll('[role="tab"]').forEach((other) => {
    const active = other === tab;
    other.classList.toggle('is-active', active);
    other.setAttribute('aria-selected', active ? 'true' : 'false');
    other.tabIndex = active ? 0 : -1;
  });
}

function switchPanel(name) {
  const tab = document.querySelector(`.subtab[data-panel="${name}"]`);
  if (tab) selectTab(tab);
  document.querySelectorAll('.panel').forEach((panel) => {
    panel.classList.toggle('is-active', panel.id === `panel-${name}`);
  });
}

const MODE_HINTS = {
  generate: 'Describe the requirement in business terms to generate a single runnable statement.',
  optimize: 'Review and rewrite the SQL in the editor for performance, keeping its business meaning intact.',
  explain: 'Explain the SQL in the editor step by step, and what each result column means.',
};

function switchMode(mode) {
  state.mode = mode;
  const tab = document.querySelector(`.mode-tab[data-mode="${mode}"]`);
  if (tab) selectTab(tab);
  ['generate', 'optimize', 'explain'].forEach((name) => {
    $(`prompt-${name}`).classList.toggle('is-hidden', name !== mode);
  });
  els.modeHint.textContent = MODE_HINTS[mode] || '';
  els.editorStatus.textContent = '';
}

/* Left and right arrows move between tabs, as the ARIA tab pattern expects. */
function wireTablist(list, activate) {
  const tabs = Array.from(list.querySelectorAll('[role="tab"]'));
  list.addEventListener('keydown', (event) => {
    const index = tabs.indexOf(document.activeElement);
    if (index === -1) return;
    let next = null;
    if (event.key === 'ArrowRight' || event.key === 'ArrowDown') next = (index + 1) % tabs.length;
    else if (event.key === 'ArrowLeft' || event.key === 'ArrowUp') next = (index - 1 + tabs.length) % tabs.length;
    else if (event.key === 'Home') next = 0;
    else if (event.key === 'End') next = tabs.length - 1;
    if (next === null) return;
    event.preventDefault();
    activate(tabs[next]);
    tabs[next].focus();
  });
}

/* ── Connection management ────────────────────────── */

let modalReturnFocus = null;

async function openModal() {
  await loadConnections();
  els.connList.innerHTML = state.connections.map((conn) => {
    const meta = conn.kind === 'sqlite'
      ? conn.database || ''
      : `${conn.host}:${conn.port}/${conn.database || ''} · ${conn.user || ''}`;
    return `<li class="conn-item">
      <span>
        <span class="conn-item-name">${escapeHtml(conn.name)}</span><br>
        <span class="conn-item-meta">${escapeHtml(conn.kind)} · ${escapeHtml(meta)}</span>
      </span>
      <button type="button" class="btn btn-ghost btn-sm" data-delete="${escapeHtml(conn.id)}">Delete</button>
    </li>`;
  }).join('') || '<li class="empty">No connections yet.</li>';
  const wasHidden = els.modal.classList.contains('is-hidden');
  if (wasHidden) modalReturnFocus = document.activeElement;
  els.modal.classList.remove('is-hidden');
  if (wasHidden) els.modalClose.focus();
}

function closeModal() {
  if (els.modal.classList.contains('is-hidden')) return;
  els.modal.classList.add('is-hidden');
  if (modalReturnFocus && document.contains(modalReturnFocus)) modalReturnFocus.focus();
  modalReturnFocus = null;
}

/* Keep Tab inside the dialog while it is open. */
function trapFocus(event) {
  const focusable = els.modal.querySelectorAll(
    'button, input, select, textarea, a[href], [tabindex]:not([tabindex="-1"])'
  );
  if (!focusable.length) return;
  const first = focusable[0];
  const last = focusable[focusable.length - 1];
  if (event.shiftKey && document.activeElement === first) {
    event.preventDefault();
    last.focus();
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault();
    first.focus();
  }
}

function syncFormFields() {
  const kind = $('f-kind').value;
  const isSqlite = kind === 'sqlite';
  document.querySelectorAll('[data-for="server"]').forEach((el) => {
    el.classList.toggle('is-hidden', isSqlite);
  });
  document.querySelectorAll('[data-for="sqlite"]').forEach((el) => {
    el.classList.toggle('is-hidden', !isSqlite);
  });
}

/* ── Event wiring ─────────────────────────────────── */

els.connSelect.addEventListener('change', () => {
  state.connId = els.connSelect.value;
  state.selected.clear();
  state.tables = [];
  els.schemaTree.innerHTML = '<div class="empty">Switching…</div>';
  loadDatabases();
});

els.dbSelect.addEventListener('change', () => {
  state.database = els.dbSelect.value;
  state.selected.clear();
  loadSchema();
});

els.btnRefresh.addEventListener('click', () => { state.selected.clear(); loadSchema(); });
els.btnManage.addEventListener('click', openModal);
els.modalClose.addEventListener('click', closeModal);
els.modal.addEventListener('click', (event) => {
  if (event.target === els.modal) closeModal();
});
els.modal.addEventListener('keydown', (event) => {
  if (event.key === 'Tab') trapFocus(event);
});

document.addEventListener('keydown', (event) => {
  if (event.key === 'Escape') closeModal();
});

$('f-kind').addEventListener('change', syncFormFields);

els.connForm.addEventListener('submit', async (event) => {
  event.preventDefault();
  const kind = $('f-kind').value;
  const body = {
    name: $('f-name').value.trim(),
    kind,
    host: $('f-host').value.trim(),
    port: Number($('f-port').value) || (kind === 'mysql' ? 3306 : 5432),
    user: $('f-user').value.trim(),
    password: $('f-password').value,
    database: kind === 'sqlite' ? $('f-file').value.trim() : $('f-database').value.trim(),
  };
  try {
    await api('/api/connections', { method: 'POST', body });
    els.connForm.reset();
    syncFormFields();
    await loadConnections();
    els.connSelect.value = state.connId;
    await openModal();
    toast('Connection saved', 'ok');
  } catch (error) {
    toast(error.message, 'error');
  }
});

els.connList.addEventListener('click', async (event) => {
  const id = event.target.dataset.delete;
  if (!id) return;
  await api('/api/connections/delete', { method: 'POST', body: { conn_id: id } });
  await loadConnections();
  openModal();
});

els.schemaSearch.addEventListener('input', renderSchema);

els.selectAll.addEventListener('change', () => {
  state.selected.clear();
  if (els.selectAll.checked) {
    state.tables.forEach((table) => state.selected.add(table.qualified));
  }
  renderSchema();
});

els.schemaTree.addEventListener('click', (event) => {
  const check = event.target.closest('.table-check');
  if (check) {
    const qualified = check.dataset.qualified;
    if (check.checked) state.selected.add(qualified);
    else state.selected.delete(qualified);
    els.editorStatus.textContent = `Context: ${state.selected.size} tables selected`;
    renderSelectionHint();
    return;
  }

  const toggle = event.target.closest('.table-toggle');
  if (toggle) {
    const table = toggle.closest('.schema-table');
    const open = table.classList.toggle('is-open');
    toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
    return;
  }

  const column = event.target.closest('.schema-column');
  if (column) {
    insertAtCursor(column.dataset.column);
  }
});

function insertAtCursor(text) {
  const editor = els.editor;
  const start = editor.selectionStart ?? editor.value.length;
  const end = editor.selectionEnd ?? editor.value.length;
  editor.value = editor.value.slice(0, start) + text + editor.value.slice(end);
  editor.selectionStart = editor.selectionEnd = start + text.length;
  editor.focus();
}

document.querySelectorAll('.mode-tab').forEach((tab) => {
  tab.addEventListener('click', () => switchMode(tab.dataset.mode));
});

document.querySelectorAll('.subtab').forEach((tab) => {
  tab.addEventListener('click', () => switchPanel(tab.dataset.panel));
});

wireTablist(document.querySelector('.mode-tabs'), (tab) => switchMode(tab.dataset.mode));
wireTablist(document.querySelector('.subtabs'), (tab) => switchPanel(tab.dataset.panel));

els.diagnosticBody.addEventListener('click', async (event) => {
  const block = event.target.closest('pre');
  if (!block) return;
  const code = block.textContent;
  try {
    await navigator.clipboard.writeText(code);
    toast('Code block copied', 'ok');
  } catch {
    toast('Copy failed — select the text and copy manually');
  }
});

els.btnGenerate.addEventListener('click', generate);els.btnOptimize.addEventListener('click', optimize);
els.btnExplain.addEventListener('click', explain);
els.btnRun.addEventListener('click', run);
els.btnPlan.addEventListener('click', showPlan);

els.btnApply.addEventListener('click', () => {
  if (!state.pendingRewrite) return;
  els.editor.value = state.pendingRewrite;
  els.btnApply.classList.add('is-hidden');
  state.pendingRewrite = null;
  els.editorStatus.textContent = 'Rewrite applied';
  toast('Editor contents replaced', 'ok');
});

els.btnCopy.addEventListener('click', async () => {
  try {
    await navigator.clipboard.writeText(els.editor.value);
    toast('Copied to clipboard', 'ok');
  } catch {
    els.editor.select();
    toast('Selected — copy manually (Cmd+C)');
  }
});

els.btnFormat.addEventListener('click', () => {
  const formatted = formatSql(els.editor.value);
  if (formatted.trim()) els.editor.value = formatted;
});

els.editor.addEventListener('keydown', (event) => {
  if (!(event.metaKey || event.ctrlKey)) return;
  if (event.key === 'Enter') {
    event.preventDefault();
    if (event.shiftKey) run();
    else if (state.mode === 'generate') generate();
    else if (state.mode === 'optimize') optimize();
    else explain();
  }
});

els.question.addEventListener('keydown', (event) => {
  if ((event.metaKey || event.ctrlKey) && event.key === 'Enter') {
    event.preventDefault();
    generate();
  }
});

/* ── Startup ──────────────────────────────────────── */

(async function init() {
  syncFormFields();
  try {
    await loadConnections();
    await loadDatabases();
  } catch (error) {
    toast(error.message, 'error');
  }
})();
