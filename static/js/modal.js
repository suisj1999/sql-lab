/** The connection manager: the stored connections, and the form that adds one. */

import { $, $$, els, escapeHtml, toast } from './dom.js';
import { api } from './http.js';
import { state } from './state.js';

let returnFocus = null;

/** Load the stored connections and fill the connection selector. */
export async function loadConnections() {
  const data = await api('/api/connections');
  state.connections = data.connections || [];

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

/** Open the connection manager. */
export async function openModal() {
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
  if (wasHidden) returnFocus = document.activeElement;
  els.modal.classList.remove('is-hidden');
  if (wasHidden) els.modalClose.focus();
}

/** Close the connection manager and give the focus back. */
export function closeModal() {
  if (els.modal.classList.contains('is-hidden')) return;
  els.modal.classList.add('is-hidden');
  if (returnFocus && document.contains(returnFocus)) returnFocus.focus();
  returnFocus = null;
}

/** Keep Tab inside the dialog while it is open. */
function trapFocus(event) {
  const focusable = $$(
    'button, input, select, textarea, a[href], [tabindex]:not([tabindex="-1"])',
    els.modal);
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

/** Show only the fields that the chosen database kind uses. */
export function syncFormFields() {
  const isSqlite = $('f-kind').value === 'sqlite';
  $$('[data-for="server"]').forEach((el) => {
    el.classList.toggle('is-hidden', isSqlite);
  });
  $$('[data-for="sqlite"]').forEach((el) => {
    el.classList.toggle('is-hidden', !isSqlite);
  });
}

/** Save the connection described by the form. */
export async function saveConnection(event) {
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
}

/** Delete the connection the delete button belongs to. */
export async function deleteConnection(event) {
  const id = event.target.dataset.delete;
  if (!id) return;
  await api('/api/connections/delete', { method: 'POST', body: { conn_id: id } });
  await loadConnections();
  await openModal();
}

/** Wire the dialog's own events. */
export function wireModal() {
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
  els.connForm.addEventListener('submit', saveConnection);
  els.connList.addEventListener('click', deleteConnection);
}
