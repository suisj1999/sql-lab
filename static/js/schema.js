/** Rendering the schema tree and the result table, and loading the schema. */

import { empty, els, escapeHtml, toast } from './dom.js';
import { api } from './http.js';
import { state } from './state.js';

/** Load the databases of the current connection and the schema of the chosen one. */
export async function loadDatabases() {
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

/** Load the tables of the current database. */
export async function loadSchema() {
  if (!state.connId || !state.database) return;
  els.schemaTree.innerHTML = empty('Reading schema…');
  try {
    const data = await api('/api/schema', {
      method: 'POST',
      body: { conn_id: state.connId, database: state.database },
    });
    state.tables = data.tables || [];
    renderSchema();
  } catch (error) {
    els.schemaTree.innerHTML = empty(error.message);
    toast(error.message, 'error');
  }
}

/** Render the schema tree, keeping the tables that are expanded open. */
export function renderSchema() {
  renderSelectionHint();
  const keyword = els.schemaSearch.value.trim().toLowerCase();
  const visible = state.tables.filter((table) => {
    if (!keyword) return true;
    if (table.qualified.toLowerCase().includes(keyword)) return true;
    return table.columns.some((c) => c.name.toLowerCase().includes(keyword));
  });

  if (!visible.length) {
    els.schemaTree.innerHTML = empty(
      keyword ? 'No matching tables or columns.' : 'This database has no readable tables.');
    els.schemaMeta.textContent = state.tables.length ? `${visible.length}/${state.tables.length}` : '';
    return;
  }

  els.schemaMeta.textContent = `${visible.length} / ${state.tables.length} tables`;

  const html = visible.map((table) => {
    const checked = state.selected.has(table.qualified) ? ' checked' : '';
    const open = state.openTables.has(table.qualified);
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

    return `<div class="schema-table${open ? ' is-open' : ''}" data-qualified="${escapeHtml(table.qualified)}">
      <div class="schema-table-head">
        <input type="checkbox" class="table-check"${checked}
               data-qualified="${escapeHtml(table.qualified)}"
               aria-label="Include table ${escapeHtml(table.qualified)} in the model context">
        <button type="button" class="table-toggle" aria-expanded="${open ? 'true' : 'false'}"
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

/** Report how many tables are ticked for the model context. */
export function renderSelectionHint() {
  const count = state.selected.size;
  if (!count) {
    els.selectionHint.textContent = '';
    return;
  }
  els.selectionHint.textContent = count > 3
    ? `${count} tables selected — columns will be trimmed if there are too many`
    : `${count} tables selected`;
}

/** Format a row estimate for the schema tree. */
function formatCount(value) {
  if (value >= 1000000) return (value / 1000000).toFixed(1) + 'M';
  if (value >= 1000) return Math.round(value / 1000) + 'k';
  return String(value);
}

/**
 * Render the result set of a statement.
 *
 * @param {object} data The payload of the `/api/run` endpoint.
 */
export function renderResult(data) {
  els.resultMeta.innerHTML = '';
  const add = (label, value, cls) => {
    const span = document.createElement('span');
    span.className = cls || '';
    span.textContent = `${label} ${value}`;
    els.resultMeta.appendChild(span);
  };

  if (data.error) {
    add('Failed', data.error, 'danger');
    els.resultBody.innerHTML = empty(data.error);
    return;
  }

  add('Rows', data.row_count ?? 0, 'ok');
  add('Elapsed', `${data.elapsed_ms} ms`);
  if (data.truncated) add('Truncated', `showing first ${data.row_count} rows`, 'warn');
  if (data.sql && data.sql !== (els.editor.value || '').trim()) {
    add('Executed', 'LIMIT appended automatically', 'warn');
  }

  if (!data.columns || !data.columns.length) {
    els.resultBody.innerHTML = empty('The statement returned no result set.');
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
