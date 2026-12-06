/** Wiring the page together and starting the application. */

import { els, insertAtCursor, toast } from './dom.js';
import { explain, generate, optimize, run, showPlan, switchMode } from './actions.js';
import { loadConnections, openModal, syncFormFields, wireModal } from './modal.js';
import { loadDatabases, loadSchema, renderSchema, renderSelectionHint } from './schema.js';
import { state } from './state.js';
import { wireTablists } from './tabs.js';

// A module that fails to load leaves the page blank and silent, so say so.
window.addEventListener('error', (event) => {
  if (event.message) toast(`Unexpected error: ${event.message}`, 'error');
});

/* ── SQL formatting (good enough, not exhaustive) ─── */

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

/* ── Event wiring ─────────────────────────────────── */

els.connSelect.addEventListener('change', () => {
  state.connId = els.connSelect.value;
  state.selected.clear();
  state.tables = [];
  state.openTables.clear();
  els.schemaTree.innerHTML = '<div class="empty">Switching…</div>';
  loadDatabases();
});

els.dbSelect.addEventListener('change', () => {
  state.database = els.dbSelect.value;
  state.selected.clear();
  state.openTables.clear();
  loadSchema();
});

els.btnRefresh.addEventListener('click', () => { state.selected.clear(); loadSchema(); });
els.btnManage.addEventListener('click', openModal);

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
    const qualified = table.dataset.qualified;
    const open = table.classList.toggle('is-open');
    if (open) state.openTables.add(qualified);
    else state.openTables.delete(qualified);
    toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
    return;
  }

  const column = event.target.closest('.schema-column');
  if (column) {
    insertAtCursor(els.editor, column.dataset.column);
  }
});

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

els.btnGenerate.addEventListener('click', generate);
els.btnOptimize.addEventListener('click', optimize);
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
  wireTablists();
  wireModal();
  syncFormFields();
  switchMode(state.mode);
  try {
    await loadConnections();
    await loadDatabases();
  } catch (error) {
    toast(error.message, 'error');
  }
})();
