/** The actions the user can start: generate, optimise, explain, run and plan. */

import { els, toast } from './dom.js';
import { api, streamApi } from './http.js';
import { makeRenderer, partialSql, renderMarkdown } from './markdown.js';
import { renderResult } from './schema.js';
import { state } from './state.js';
import { selectTab } from './tabs.js';

/**
 * Start a request, turning the button into a cancel control.
 *
 * Time to first token from the gateway varies wildly (seconds to over a
 * minute), so progress has to be visible and the request cancellable.
 *
 * @param {HTMLElement} button The button that started the request.
 * @param {string} busyLabel What to show while the request runs.
 * @returns {AbortController|null} The controller, or null when the request
 *   was cancelled instead of started.
 */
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

/**
 * Run one of the model-backed actions.
 *
 * The three of them differ in what they send and what they do with the
 * answer; the request lifecycle around them is shared.
 *
 * @param {object} options The action.
 */
async function runModelAction({ button, label, path, body, onDelta, onDone }) {
  const controller = beginRequest(button, label);
  if (!controller) { toast('Cancelled.'); return; }
  selectTab('diagnostic');
  const render = makeRenderer(els.diagnosticBody, onDelta);
  try {
    const { data } = await streamApi(path, body, render, controller.signal);
    onDone(data);
  } catch (error) {
    if (isAbort(error)) { els.editorStatus.textContent = 'Cancelled'; return; }
    els.editorStatus.textContent = '';
    if (error.raw) {
      els.diagnosticBody.innerHTML = renderMarkdown(error.raw);
      selectTab('diagnostic');
    }
    toast(error.message, 'error');
  } finally {
    endRequest(button);
  }
}

/** Turn the business requirement into SQL. */
export async function generate() {
  const question = els.question.value.trim();
  if (!question) { toast('Describe your business requirement first.', 'error'); return; }
  if (!state.connId) { toast('Pick a connection first.', 'error'); return; }

  await runModelAction({
    button: els.btnGenerate,
    label: 'Model is generating',
    path: '/api/generate/stream',
    body: {
      conn_id: state.connId,
      database: state.database,
      question,
      notes: els.notes.value,
      tables: Array.from(state.selected),
    },
    onDelta: (text) => {
      const sql = partialSql(text);
      if (sql) els.editor.value = sql;
    },
    onDone: (data) => {
      els.editor.value = data.sql;
      els.editorStatus.textContent =
        `Tables used: ${(data.used_tables || []).join(', ') || 'not specified'}`;
      els.diagnosticBody.innerHTML = renderMarkdown(data.raw || '');
      toast('SQL generated', 'ok');
    },
  });
}

/** Review and rewrite the SQL in the editor. */
export async function optimize() {
  const sql = els.editor.value.trim();
  if (!sql) { toast('Put the SQL you want to optimise in the editor first.', 'error'); return; }

  await runModelAction({
    button: els.btnOptimize,
    label: 'Analysing the query plan and indexes',
    path: '/api/optimize/stream',
    body: {
      conn_id: state.connId,
      database: state.database,
      sql,
      tables: Array.from(state.selected),
    },
    onDone: (data) => {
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
    },
  });
}

/** Explain the SQL in the editor. */
export async function explain() {
  const sql = els.editor.value.trim();
  if (!sql) { toast('Put the SQL you want explained in the editor first.', 'error'); return; }

  await runModelAction({
    button: els.btnExplain,
    label: 'Explaining',
    path: '/api/explain/stream',
    body: {
      conn_id: state.connId,
      database: state.database,
      sql,
      tables: Array.from(state.selected),
    },
    onDone: (data) => {
      els.diagnosticBody.innerHTML = renderMarkdown(data.report || '');
      toast('Explanation ready', 'ok');
    },
  });
}

/** Run the SQL in the editor, read-only. */
export async function run() {
  const sql = els.editor.value.trim();
  if (!sql) { toast('The editor is empty.', 'error'); return; }
  els.btnRun.disabled = true;
  els.editorStatus.textContent = 'Running…';
  try {
    const data = await api('/api/run', {
      method: 'POST',
      body: { conn_id: state.connId, database: state.database, sql },
    });
    renderResult(data);
    selectTab('result');
    els.editorStatus.textContent = `Returned ${data.row_count} rows / ${data.elapsed_ms} ms`;
  } catch (error) {
    renderResult({ error: error.message });
    selectTab('result');
    els.editorStatus.textContent = 'Run failed';
  } finally {
    els.btnRun.disabled = false;
  }
}

/** Fetch the database's execution plan for the SQL in the editor. */
export async function showPlan() {
  const sql = els.editor.value.trim();
  if (!sql) { toast('The editor is empty.', 'error'); return; }
  els.planBody.textContent = 'Fetching the query plan…';
  selectTab('plan');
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

/** Switch the action the Cmd+Enter shortcut starts. */
export function switchMode(mode) {
  state.mode = mode;
  selectTab(mode);
  els.editorStatus.textContent = '';
}
