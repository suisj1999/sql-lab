/** The element registry and the small DOM helpers the modules share. */

export const $ = (id) => document.getElementById(id);

export const $$ = (selector, root = document) =>
  Array.from(root.querySelectorAll(selector));

export const els = {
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

export function escapeHtml(text) {
  return String(text)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

/** Return the markup for an empty-state message. */
export function empty(message) {
  return `<div class="empty">${escapeHtml(message)}</div>`;
}

/** Insert text into a text field at the caret, replacing the selection. */
export function insertAtCursor(field, text) {
  const start = field.selectionStart ?? field.value.length;
  const end = field.selectionEnd ?? field.value.length;
  field.value = field.value.slice(0, start) + text + field.value.slice(end);
  field.selectionStart = field.selectionEnd = start + text.length;
  field.focus();
}

let toastTimer = null;

/** Show a transient message at the bottom of the page. */
export function toast(message, kind = '') {
  els.toast.textContent = message;
  els.toast.className = `toast ${kind ? 'is-' + kind : ''}`;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => els.toast.classList.add('is-hidden'), 4200);
}
