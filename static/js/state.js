/** The single mutable state of the page. */

export const state = {
  connections: [],
  connId: null,
  database: null,
  tables: [],
  selected: new Set(),
  openTables: new Set(),
  mode: 'generate',
  pendingRewrite: null,
  controller: null,
  timer: null,
  startedAt: 0,
};
